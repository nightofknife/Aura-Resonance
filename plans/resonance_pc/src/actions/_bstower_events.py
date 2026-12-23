"""Choose one visible Winter Tower interaction. No navigation or turn inputs."""

from __future__ import annotations

from collections import Counter

from ._bstower_gear import gear_score

_BURST_SPELLS = ("heavySoulVolley", "queenMask", "calamityMoon", "soulVolley", "jackMask", "butterflyDance")
_LATE_SPELLS = ("heavySoulArrow", "soulVolley", "natureEcho", "calamityMoon", "queenMask",
                "darkVortex", "iceRain", "jackMask", "butterflyDance", "firePillar")


def _action(row: dict) -> dict:
    action = row.get("action")
    if isinstance(action, str):
        return {"kind": action}
    return action if isinstance(action, dict) else {}


def _choices(ui: dict) -> list[tuple[str, dict]]:
    """Indexes in Session.choices remain absolute across pages and overlays."""
    rows = ui.get("choices")
    if not isinstance(rows, list):
        return []
    return [(f"choice{row.get('index', i)}", row) for i, row in enumerate(rows, 1)
            if isinstance(row, dict) and not row.get("disabled")]


def _pick(rows: list[tuple[str, dict]], *keys: str) -> str | None:
    for key in keys:
        for button, row in rows:
            if row.get("label") == key or _action(row).get("kind") == key:
                return button
    return None


def _field_heal(s: dict, ui: dict, controls: set[str]) -> str | None:
    """Drink between encounters so the enemy does not get a turn."""
    player = s.get("player") or {}
    hp, maximum = player.get("hp") or 0, player.get("max_hp") or 0
    if not 0 < hp <= maximum * 0.4:
        return None
    supplies = player.get("supplies") or {}
    if not (supplies.get("tonics") or supplies.get("largeTonics")):
        return None
    if ui.get("menu") == "inventory":
        if ui.get("inventory_tab") not in (None, "supplies") and "inv.tab.supplies" in controls:
            return "inv.tab.supplies"
        items = ("largeTonic", "tonic") if hp * 4 <= maximum else ("tonic", "largeTonic")
        for item in items:
            for index, row in enumerate(ui.get("inventory") or (), 1):
                button = f"inv.use.{row.get('index', index)}"
                if (button in controls and row.get("id") == item and row.get("use")
                        and not row.get("reason")):
                    return button
        if "inv.scroll" in controls and ui.get("inventory_offset", 0) > 0:
            # Both tonics appear at the top of the supplies tab.
            return "@bagUp"
        return None
    if (s.get("scene") == "map" and "inv.bag" in controls and not ui.get("choices")
            and ui.get("door") is None and ui.get("encounter") is None and not ui.get("confirming")):
        return "inv.bag"
    return None


def _camp(s: dict, ui: dict, controls: set[str]) -> str | None:
    """After a camp revival the first-floor down stair doubles as a warp."""
    destinations = {}
    for button, row in _choices(ui):
        action = _action(row)
        if action.get("kind") == "campTravel" and isinstance(action.get("floor"), int):
            destinations[action["floor"]] = button
    target = s.get("target_floor")
    if target is None and not s.get("sweep") and (s.get("progress") or {}).get("deathCount"):
        target = max((floor for floor in destinations if floor > s.get("floor", 0)), default=None)
    button = destinations.get(target)
    if button in controls:
        return button
    if button:
        visible = [int(key[6:]) for key in destinations.values() if key in controls]
        page = "pagePrev" if visible and int(button[6:]) < min(visible) else "pageNext"
        if page in controls:
            return page
    return None


def _replace_orb(s: dict, rows: list[tuple[str, dict]]) -> str | None:
    """Only trade a duplicate for an element the player does not hold."""
    orbs = (s.get("player") or {}).get("orbs") or ()
    held = {orb["key"] - 1: orb["value"] for orb in orbs
            if isinstance(orb.get("key"), int) and orb.get("value")}
    elements = list(held.values())
    tiles = (s.get("map") or {}).get("tiles") or ()
    best, copies = None, 1
    for button, row in rows:
        action = _action(row)
        p = action.get("p")
        if action.get("kind") != "replaceGroundOrb" or not isinstance(p, int) or not 0 <= p < len(tiles):
            continue
        incoming = tiles[p].get("element")
        count = elements.count(held.get(action.get("slot")))
        if incoming and incoming not in elements and count > copies:
            best, copies = button, count
    return best


def _missing_keys(s: dict) -> Counter:
    """Reserve the keys needed by route locks, excluding optional prison branches."""
    board = s.get("map") or {}
    route = set(board.get("route") or ())
    needs = Counter()
    for tile in board.get("tiles") or ():
        if tile.get("kind") != "door" or tile.get("prisonGate"):
            continue
        if tile.get("route_lock") or tile.get("p") in route or tile.get("after_gate") is not None:
            needs[tile.get("color")] += 1
    needs.subtract((s.get("player") or {}).get("keys") or {})
    return +needs


def _stock_targets(s: dict) -> tuple[int, int]:
    """Minimum combined tonic stock and separate large-tonic reserve."""
    progress = s.get("progress") or {}
    depth = max(s.get("floor", 0), progress.get("deepest", 0))
    if depth >= 19:
        return 20, 6
    if progress.get("deathCount") or depth >= 12:
        return 10, 6
    return (6, 3) if depth >= 4 else (3, 1)


def _equipped(player: dict, slot: str) -> dict:
    return next((entry for entry in player.get("equipped") or () if entry.get("key") == slot), {})


def _spell_stock(s: dict) -> Counter:
    """Plan whole casts, accounting for shared elements, slots and shop stock."""
    player = s.get("player") or {}
    orbs = player.get("orbs") or ()
    free = (player.get("orbCapacity") or 0) - len(orbs)
    if free <= 0:
        return Counter()
    learned = {book.get("value"): (book.get("item") or {}).get("sequence")
               for book in player.get("learned") or ()}
    held = Counter(orb.get("value") for orb in orbs)
    merchant = (s.get("ui") or {}).get("vendor") == "merchant"
    depth = (s.get("progress") or {}).get("deepest", s.get("floor", 0))
    spells, casts = _BURST_SPELLS, 2
    if depth >= 19 and (player.get("gold") or 0) >= 600:
        # The long late-game guardians can outlast two spells. Leave 500
        # gold for tonics and keys, plus room for naturally acquired orbs.
        free = min(max(0, free - 3), (player["gold"] - 500) // 25)
        spells, casts = _LATE_SPELLS, 5
    required = Counter()
    prepared = Counter()
    for _ in range(casts):
        for spell in sorted(spells, key=prepared.__getitem__):
            sequence = learned.get(spell)
            if not sequence:
                continue
            # Livia supplies light/dark in advance, Mabel sells all elements.
            # Other merchants sell ice/fire/lightning only.
            need = required + Counter(sequence) - held
            if merchant and (need["dark"] or need["light"]):
                continue
            if sum(need.values()) <= free:
                required.update(sequence)
                if depth >= 19:
                    prepared[spell] += 1
                break
        else:
            break
    return required - held


def _forge_budget(s: dict) -> int:
    player = s.get("player") or {}
    stock = player.get("supplies") or {}
    healing = (stock.get("tonics") or 0) + (stock.get("largeTonics") or 0)
    # Mabel sells each orb for 25. Keep enough gold for the spell components
    # and three ordinary tonics before committing to another weapon upgrade.
    orbs = sum(_spell_stock(s).values()) if s.get("floor") == 4 else 0
    return (player.get("gold") or 0) - max(0, 3 - healing) * 30 - 25 * orbs


def _supply(s: dict, item: str) -> tuple[int, int]:
    """Return urgency and the maximum number to purchase."""
    player = s.get("player") or {}
    stock = player.get("supplies") or {}
    depth = (s.get("progress") or {}).get("deepest", s.get("floor", 0))
    total, large = _stock_targets(s)
    color = {"brassKey": "gold", "masterKey": "blue", "keyBlood": "blood"}.get(item)
    if color:
        missing = _missing_keys(s)[color]
        if missing:
            return 15, missing
        owned = (player.get("keys") or {}).get(color)
        if color == "blue" and owned is not None:
            # Two blue doors can share a floor without either guard returning
            # a key. From F12 onward allow one more for a sealed chest.
            reserve = 3 if depth >= 11 else 2
            return 3, max(0, reserve - owned)
        if owned == 0:
            return (6 if color == "gold" else 3), 1
    if item in ("largeTonic", "tonic"):
        big = stock.get("largeTonics") or 0
        carried = big + (stock.get("tonics") or 0)
        want = total - carried
        if carried < 2 and want > 0:
            return (14 if item == "largeTonic" else 13), 2 - carried
        if item == "largeTonic" and big < large:
            return 11, large - big
        if item == "tonic" and want > 0:
            return 9, want
    if item == "starOrbBox":
        reserve = 10 if depth >= 21 else 3 if depth >= 19 else 2 if depth >= 12 else 1
        return 7, max(0, reserve - (stock.get("starOrbBoxes") or 0))
    if item in ("wine", "rabbitWatch") and not stock.get("wines" if item == "wine" else "watches"):
        return 5, 1
    orbs = player.get("orbs") or ()
    free = (player.get("orbCapacity") or 0) - len(orbs)
    if free > 0 and item.startswith("orb-"):
        element = item.removeprefix("orb-")
        if depth >= 21:
            vendor = (s.get("ui") or {}).get("vendor")
            targets = {"livia": {"light": 6, "dark": 4},
                       "merchant": {"ice": 3, "lightning": 3, "fire": 3}}
            target = targets.get(vendor, {}).get(element)
            if target:
                have = sum(orb.get("value") == element for orb in orbs)
                return 12, min(free, max(0, target - have))
        if needed := _spell_stock(s)[element]:
            return 12, needed
    if free > 0 and item == "orb-fire" and s.get("floor") == 7 and depth <= 8:
        # The next floor's guardian, dullEagle, is vulnerable to fire.
        return 10, free
    if free > 0 and item in ("orb-light", "orb-dark"):
        element = item.removeprefix("orb-")
        held = sum(orb.get("value") == element for orb in orbs)
        if held < 2:
            return 4, min(2 - held, free)
    return 0, 0


def _needs_supplies(s: dict) -> bool:
    player = s.get("player") or {}
    return bool((player.get("gold") or 0) >= 25 and (
        _supply(s, "tonic")[1] or _supply(s, "largeTonic")[1]
        or _supply(s, "starOrbBox")[1] or _supply(s, "orb-fire")[1] or _spell_stock(s)
        or (player.get("keys") or {}).get("gold") == 0
        or player["gold"] >= 124 and _supply(s, "masterKey")[1]
    ))


def _offer(s: dict, row: dict) -> tuple[float, int]:
    """Re-evaluate stock, balance, item and service before every purchase."""
    ui = s.get("ui") or {}
    tab = ui.get("service_tab")
    player = s.get("player") or {}
    action = _action(row)
    kind, item = action.get("kind"), action.get("id")
    product = row.get("product") or {}
    if not isinstance(product, dict) or row.get("disabled") or row.get("tab", tab) != tab:
        return 0, 0
    price = row.get("cost", product.get("price"))
    if (not isinstance(price, (int, float)) or price < 0 or product.get("remaining") == 0
            or product.get("locked") or product.get("owned")):
        return 0, 0
    candy = tab == "candyExchange" and ui.get("vendor") == "whiteCrow"
    stock = player.get("supplies") or {}
    balance = (stock.get("candies") if candy else player.get("gold")) or 0
    if price > balance:
        return 0, 0
    if kind == "trade" and item == "forge" and tab == "forge" and row.get("confirmService"):
        return (10, 1) if price <= _forge_budget(s) else (0, 0)
    if tab == "buySupplies" and row.get("confirmService"):
        if kind == "rest" and (player.get("hp") or 0) < (player.get("max_hp") or 0) * 0.65:
            return 11, 1
        if kind == "trade" and item == "level" and price * 2 <= balance:
            return 2, 1
    if kind != "buy" or not isinstance(item, str) or product.get("id") != item:
        return 0, 0
    if bool(product.get("candy")) != candy:
        return 0, 0
    if (tab == "shopGear" or candy) and product.get("kind") == "gear":
        gear = product.get("item") or {}
        if gear.get("slot") in ("weapon", "armor", "head", "ring"):
            worn = _equipped(player, gear["slot"]).get("item") or {}
            # Purchased equipment is worn after leaving the shop. Include the
            # bag so another, weaker upgrade for the same slot is not bought.
            owned = [entry["item"] for entry in player.get("gear") or ()
                     if (entry.get("item") or {}).get("slot") == gear["slot"]]
            best = max([worn, *owned], key=gear_score)
            gain = gear_score(gear)[0] - gear_score(best)[0]
            if gain > 0:
                return gain, 1
        return 0, 0
    if (tab == "magicStudyMenu" or candy) and product.get("kind") == "magic":
        wanted = item in (*_BURST_SPELLS, "cure", "soulArrow", "heavySoulArrow")
        if price == 0 or wanted and price * 2 <= balance:
            return 1, 1
    if tab == "buySupplies" and product.get("kind") == "supply":
        priority, count = _supply(s, item)
        if item == "masterKey" and priority == 3:
            # Get the first key, then keep the next two heals affordable.
            if (player.get("keys") or {}).get("blue"):
                balance = max(0, balance - 60)
            else:
                count = min(1, count)
        return priority, min(count, int(balance // price)) if price else count
    return 0, 0


def _next_shop_tab(s: dict, offered: set[str]) -> str | None:
    tabs = offered.difference(s.get("shop_tabs_visited") or ())
    player = s.get("player") or {}
    supplies = player.get("supplies") or {}
    if supplies.get("candies") and "candyExchange" in tabs:
        return "candyExchange"
    study = "magicStudyMenu" in tabs
    if study and s.get("floor") == 0 and not any(
            book.get("value") == "nocturneRed" for book in player.get("learned") or ()):
        return "magicStudyMenu"
    if player.get("gold"):
        buy = "buySupplies" in tabs
        if buy and _missing_keys(s):
            return "buySupplies"
        if "shopGear" in tabs and not _equipped(player, "armor").get("value"):
            return "shopGear"
        weapon = _equipped(player, "weapon")
        stats = weapon.get("item") or {}
        cost = stats.get("forgeCost")
        if "forge" in tabs and weapon.get("value") and cost is not None and cost <= _forge_budget(s):
            return "forge"
        if buy and _needs_supplies(s):
            return "buySupplies"
        if "shopGear" in tabs:
            return "shopGear"
    return "magicStudyMenu" if study else None


def _shop_tab(s: dict, rows: list[tuple[str, dict]]) -> str | None:
    tabs = {}
    for button, row in rows:
        tab = row.get("tab") or row.get("label")
        if tab:
            tabs["forge" if tab == "forgeMenu" else tab] = button
    return tabs.get(_next_shop_tab(s, set(tabs)))


def _shop(s: dict, ui: dict, controls: set[str]) -> str | None:
    rows = _choices(ui)
    visible = [(button, row) for button, row in rows if button in controls]
    offset, limit = ui.get("service_offset") or 0, ui.get("service_max") or 0
    scroll = "service.scroll" in controls and limit > 0
    offers = []
    for button, row in rows:
        priority, amount = _offer(s, row)
        if priority > 0 and amount and (button in controls or scroll):
            offers.append((priority, button, row))
    if offers:
        _, button, row = max(offers, key=lambda offer: offer[0])
        if button in controls:
            return button
        indices = [r["index"] for _, r in visible if r.get("product") or r.get("confirmService")]
        if indices:
            above = row["index"] < min(indices)
        else:
            # Disabled products have no hit target. A sold-out viewport still
            # has a position in the original list, excluding back and leave.
            count = sum(bool(r.get("product") or r.get("confirmService"))
                        for r in ui["choices"] if isinstance(r, dict))
            above = (row["index"] - 1) * limit < offset * max(1, count - 1)
        if offset > 0 and (offset >= limit or above):
            return "@serviceUp"
        if offset < limit:
            return "@serviceDown"
    # Revisit the menu only if another useful service remains in this visit.
    if s.get("shop_tabs"):
        if _next_shop_tab(s, set(s["shop_tabs"]) - {ui.get("service_tab")}):
            return _pick(visible, "back", "leave")
        return _pick(visible, "leave", "back")
    # Resuming a run directly in the forge may omit the preceding menu.
    if ui.get("service_tab") == "forge" and ui.get("vendor") in ("mabelRest", "polarBear"):
        weapon = _equipped(s.get("player") or {}, "weapon").get("item")
        if weapon and (weapon.get("forgeCost") or float("inf")) > _forge_budget(s) and _needs_supplies(s):
            return _pick(visible, "back", "leave")
    return _pick(visible, "leave", "back")


def _purchase(s: dict, ui: dict, controls: set[str]) -> str | None:
    if "purchase.done" in controls:
        return "purchase.done"
    purchase = ui.get("purchase")
    if isinstance(purchase, dict) and not purchase.get("paid") and "purchase.ok" in controls:
        for button, row in _choices(ui):
            if button != f"choice{purchase.get('index')}":
                continue
            _, want = _offer(s, row)
            price = row.get("cost", (row.get("product") or {}).get("price"))
            quantity, limit = purchase.get("quantity", 0), purchase.get("limit", 0)
            if not 1 <= quantity <= min(want, limit) or purchase.get("cost") != quantity * price:
                break
            if quantity < limit <= want and "purchase.max" in controls:
                return "purchase.max"
            if quantity < 5 <= min(want, limit) and "purchase.five" in controls:
                return "purchase.five"
            if 0 < min(want, limit) - quantity <= 3 and "purchase.plus" in controls:
                return "purchase.plus"
            return "purchase.ok"
    return "purchase.cancel" if "purchase.cancel" in controls else None


def _event_choice(s: dict, ui: dict, rows: list[tuple[str, dict]]) -> str | None:
    for button, row in rows:
        action = _action(row)
        if row.get("victoryReceipt") or row.get("learnedBook") or row.get("shopReceipt"):
            return button
        if action.get("kind") == "courtChoice" and action.get("id") == "accept":
            return button
        if action.get("kind") == "finalChoice" and action.get("id") == "hear":
            return button

    reward = ui.get("gear_reward") or ui.get("gearReward")
    if isinstance(reward, dict):
        item, worn = reward.get("item"), reward.get("worn")
        if isinstance(worn, dict) and isinstance(item, dict) and gear_score(item) > gear_score(worn):
            return _pick(rows, "gearReplace", "gearEquip", "gearKeep")

    player = s.get("player") or {}
    if ui.get("road"):
        for spell in (*_BURST_SPELLS, "cure", "soulArrow", "heavySoulArrow", "starRain", "firebreak"):
            for button, row in rows:
                if _action(row).get("id") == spell:
                    return button
    preferred = _pick(
        rows, "gearEquip", "gearKeep", "continue", "confirmBossChallenge", "acceptChallenge",
        "fight", "approachChallenge", "storyNext", "claimChest", "searchCorpse", "openDoor", "useKey",
        "pullLever", "lightCamp", "campLight", "breakMaiden", "breakFixture", "readBook", "openRabbitChest",
        "openChest", "openVault", "inspectClue", "clueInspect", "inspectBear", "takeGear", "takeRabbitDrop",
        "takeBearDrop", "pickup", "cellarDrink", "drinkBeer", "hearMabel", "offerCourt", "tryGate",
    )
    if preferred:
        return preferred
    if _pick(rows, "replaceGroundOrb"):
        return _replace_orb(s, rows) or _pick(rows, "leaveOrb")
    if altar := _pick(rows, "offerAltar", "confirmAltar", "sacrifice"):
        # RunItems halves current HP for a stat bonus. Keep a healing reserve.
        supplies = player.get("supplies") or {}
        hp, maximum = player.get("hp") or 0, player.get("max_hp") or 0
        tonics = (supplies.get("tonics") or 0) + (supplies.get("largeTonics") or 0)
        if maximum and hp >= maximum * 0.6 and tonics >= 2:
            return altar
        if s.get("sweep") and maximum and hp >= maximum * 0.5 and (tonics or (player.get("gold") or 0) >= 90):
            return altar
    if (s.get("map") or {}).get("terminalRoom") == "ash" and (talk := _pick(rows, "talk")):
        return talk
    if tab := _shop_tab(s, rows):
        return tab
    for button, row in rows:
        if row.get("label") == "useSpring" and not row.get("reason"):
            return button
    return _pick(rows, "talk", "leaveOrb", "altarLeave", "leave", "back", "cancel")


def choose_event(s: dict) -> str | None:
    """Choose a visible control or one native scroll of the open service list."""
    ui = s.get("ui") or {}
    controls = set(ui.get("controls") or ())
    scene = s.get("scene")
    if not controls or scene == "home" or any(ui.get(k) for k in (
        "busy", "playback", "moving", "collecting", "pending_turn", "opening_chest", "heal_receipt",
        "animation", "offering", "ending_menu", "completion",
    )):
        return None
    if ui.get("menu") in ("observerExit", "restart", "ending") or ui.get("status") == "newGame":
        return None
    if ui.get("status") == "unsupported" and "dismiss" in controls:
        return "dismiss"
    rows = [(button, row) for button, row in _choices(ui) if button in controls]
    if scene == "death":
        # World:deathPenalty charges only a share of this run's gold.
        for button, row in rows:
            if row.get("label") == "campReturn" and _action(row).get("kind") == "revive":
                return button
        return None
    if ui.get("menu"):
        if ui.get("menu") == "inventory" and not s.get("battle"):
            if button := _field_heal(s, ui, controls):
                return button
        return next((button for button in ("inv.close", "rec.close", "book.return", "book.back",
                                           "language.back", "resume", "menuClose") if button in controls), None)
    enemy = (s.get("battle") or {}).get("enemy") or {}
    if enemy.get("type") == "owl" and "next" in controls:
        return "next"
    for button in ("skipDialogue", "skipVisit", "skipGuest", "skipLast", "skipKaiser", "clueClose", "next"):
        if button in controls:
            return button
    if scene == "ending":
        return _pick(rows, "hearMabel", "storyNext", "continue")
    if scene == "battle" or s.get("battle"):
        # A portal fight is already present when its challenge must be accepted.
        # The same is true of the ash trial when Mabel concedes.
        return _pick(rows, "acceptChallenge", "confirmBossChallenge", "storyNext")
    if ui.get("purchase") or any(button.startswith("purchase.") for button in controls):
        return _purchase(s, ui, controls)
    if ui.get("service_tab"):
        return _shop(s, ui, controls)
    for button in ("road.take", "book.return", "book.back", "openDoor", "fight"):
        if button in controls:
            return button
    if ui.get("choices"):
        if button := _camp(s, ui, controls):
            return button
        if rows and (button := _event_choice(s, ui, rows)):
            return button
    if ui.get("choices") and "pageNext" in controls:
        return "pageNext"
    for button in ("choice0", "dismiss", "leaveDoor", "dismissDoor", "dismissEncounter"):
        if button in controls:
            return button
    return _field_heal(s, ui, controls)
