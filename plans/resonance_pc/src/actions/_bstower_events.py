"""Choose one visible Winter Tower interaction. No navigation or turn inputs."""

from __future__ import annotations

from collections import Counter

from ._bstower_gear import gear_score
from ._bstower_reserve import RECOVERY_SPELLS

_BURST_SPELLS = ("heavySoulVolley", "heavySoulArrow", "queenMask", "calamityMoon", "soulVolley",
                 "jackMask", "butterflyDance")
_BOOKS = (*_BURST_SPELLS, "cure", "requiem", "soulArrow", "starRain", "firebreak")
_KEYS = {"brassKey": "gold", "masterKey": "blue", "keyBlood": "blood"}
NERO_SHIELD_PRICE = 49
_BLADE_COSTS = (64, 128, 192, 256, 320)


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


def final_room_cleared(s: dict) -> bool:
    """The Eye's scripted finale leaves little HP but only the rescue and exit remain."""
    board = s.get("map") or {}
    tiles = board.get("tiles") or ()
    return (board.get("terminalRoom") == "blood" and board.get("gate_ready") is True
            and not s.get("battle") and len(tiles) == 64
            and not any(t.get("kind") == "enemy" or t.get("base_kind") == "enemy"
                        or t.get("portalChallenge") == "waiting" for t in tiles))


def _field_item(s: dict) -> str | None:
    player = s.get("player") or {}
    if s.get("skip_field_heal") or final_room_cleared(s):
        return None
    hp, maximum = player.get("hp") or 0, player.get("max_hp") or 0
    if not 0 < hp <= maximum:
        return None
    supplies = player.get("supplies") or {}
    # Inventory allows meat and tonics outside a fight. Star orb boxes
    # are also listed in the bag, but have no map use action.
    meat = player.get("meat_bonus") or {}
    gains = [meat.get(key, 0) for key in ("hpGain", "atkGain", "defGain")]
    if supplies.get("mysteryMeats") and min(gains) >= 0 and max(gains) > 0:
        return "mysteryMeat"
    if s.get("field_recovery") and hp * 5 > maximum:
        return None
    preparing = s.get("prepare_guardian")
    if hp > maximum * (0.85 if preparing else 0.40):
        return None
    gap = maximum - hp
    small = player.get("tonic_heal") or max(1, maximum * 30 // 100)
    large = player.get("large_tonic_heal") or max(1, maximum * 60 // 100)
    if supplies.get("largeTonics") and gap >= large:
        return "largeTonic"
    if supplies.get("tonics") and gap * 2 >= small:
        return "tonic"
    if supplies.get("largeTonics") and gap * 2 >= large:
        return "largeTonic"
    return None


def _field_heal(s: dict, ui: dict, controls: set[str]) -> str | None:
    """Drink between encounters so the enemy does not get a turn."""
    item = _field_item(s)
    if not item:
        return None
    if ui.get("menu") == "inventory":
        if ui.get("inventory_tab") not in (None, "supplies") and "inv.tab.supplies" in controls:
            return "inv.tab.supplies"
        for index, row in enumerate(ui.get("inventory") or (), 1):
            if row.get("id") != item or row.get("use") != "itemUse" or row.get("reason"):
                continue
            button = f"inv.use.{row.get('index', index)}"
            if button in controls:
                return button
            if "inv.scroll" in controls:
                offset = ui.get("inventory_offset", 0)
                if item == "mysteryMeat" and offset < ui.get("inventory_max", 0):
                    return "@bagDown"
                if item != "mysteryMeat" and offset > 0:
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


def ground_orb_trade(s: dict) -> tuple[set[str], Counter]:
    """Use the same color deficits when walking to a full-bag pickup and swapping."""
    if final_room_cleared(s):
        return set(), Counter()
    player = s.get("player") or {}
    held = Counter(r["value"] for r in player.get("orbs") or () if r.get("value"))
    plan = Counter(_orb_plan(s))
    # Don't dismantle a working cast to pick up a speculative ingredient.
    # The last copy of each color also remains available for future books.
    keep = plan | Counter({color: 1 for color in held})
    for row in player.get("learned") or ():
        item = row.get("item") or {}
        seq = item.get("sequence") or ()
        if len(seq) >= 4 or item.get("id") in RECOVERY_SPELLS:
            needed = Counter(seq)
            if needed <= held:
                keep |= needed
            elif (item.get("id") == "starRain" and _depth(s) in (3, 4)
                  and (s.get("difficulty_index") or 0) >= 3 and sum((needed - held).values()) == 1):
                # The last free light can complete a five-orb opener for
                # Storm Lord. This exchange never raises the shopping target.
                plan |= needed
                keep |= needed
    colors = {t["element"] for t in (s.get("map") or {}).get("tiles") or () if t.get("element")}
    return {color for color in colors if held[color] < max(1, plan[color])}, held - keep


def _replace_orb(s: dict, rows: list[tuple[str, dict]]) -> str | None:
    """Trade surplus copies only, keeping the ingredients of planned casts."""
    orbs = (s.get("player") or {}).get("orbs") or ()
    held = {orb["key"] - 1: orb["value"] for orb in orbs
            if isinstance(orb.get("key"), int) and orb.get("value")}
    wanted, spare = ground_orb_trade(s)
    tiles = (s.get("map") or {}).get("tiles") or ()
    best, surplus = None, 0
    for button, row in rows:
        action = _action(row)
        p = action.get("p")
        if action.get("kind") != "replaceGroundOrb" or not isinstance(p, int) or not 0 <= p < len(tiles):
            continue
        incoming = tiles[p].get("element")
        outgoing = held.get(action.get("slot"))
        extra = spare[outgoing]
        if incoming in wanted and extra > surplus:
            best, surplus = button, extra
    return best


def _missing_keys(s: dict) -> Counter:
    """Reserve the keys needed by route locks, excluding optional prison branches."""
    board = s.get("map") or {}
    route = set(board.get("route") or ())
    needs = Counter()
    for tile in board.get("tiles") or ():
        if tile.get("kind") != "door" or tile.get("prisonGate") or tile.get("opened"):
            continue
        if tile.get("route_lock") or tile.get("p") in route or tile.get("after_gate") is not None:
            needs[tile.get("color")] += 1
    needs.subtract((s.get("player") or {}).get("keys") or {})
    return +needs


def _depth(s: dict) -> int:
    return s.get("supply_depth") or 1 + max(s.get("floor", 0), (s.get("progress") or {}).get("deepest", 0))


def _equipped(player: dict, slot: str) -> dict:
    return next((entry for entry in player.get("equipped") or () if entry.get("key") == slot), {})


def _fast_high_tier(s: dict) -> bool:
    return s.get("strategy") == "fast" and (s.get("difficulty_index") or 0) >= 3


def _healing(player: dict) -> int:
    """A large tonic heals twice as much as a regular one, even with bloodTrade."""
    stock = player.get("supplies") or {}
    return (stock.get("tonics") or 0) + 2 * (stock.get("largeTonics") or 0)


def needs_nero_shield(player: dict) -> bool:
    return not any(row.get("value") == "neroShield" for row in
                   [*(player.get("equipped") or ()), *(player.get("gear") or ())])


def _past_prison(s: dict) -> bool:
    """The fast route can release prison reserves once the late shield is secured."""
    return (_fast_high_tier(s) and _depth(s) >= 25
            and _equipped(s.get("player") or {}, "armor").get("value") == "neroShield"
            and not (s.get("progress") or {}).get("deathCount"))


def _stock_targets(s: dict) -> tuple[int, int, int]:
    """Target tonic equivalents, large tonics and combat-only orb boxes."""
    depth = _depth(s)
    if depth >= 26 or _past_prison(s):
        return 14, 3, 2
    if depth >= 22:
        return 24, 5, 10
    if depth >= 20:
        return 18, 4, 4
    if depth >= 13:
        return 12, 3, 2
    if depth >= 8:
        return 9, 2, 1
    return (6, 1, 1) if depth >= 5 else (3, 0, 0)


def _orb_plan(s: dict) -> list[str]:
    """Order elements by complete casts. Shops of one kind share an orb quota."""
    player = s.get("player") or {}
    capacity = player.get("orbCapacity") or 0
    depth = _depth(s)
    learned = {book.get("value"): (book.get("item") or {}).get("sequence")
               for book in player.get("learned") or ()}
    if depth <= 4:
        return ["light", "dark"][:capacity]
    if depth <= 9:
        # Dull Eagle is weak to fire. Two Calamity Moons and Butterfly
        # Dance cost five fire, two light, one ice and one lightning.
        spells = ("calamityMoon", "calamityMoon", "butterflyDance", "queenMask", "firebreak")
        fallback = ("light", "fire", "fire", "ice", "lightning", "fire")
        target = 12 if depth >= 8 else 6
    else:
        spells = ("queenMask", "calamityMoon", "butterflyDance", "jackMask", "soulArrow",
                  "soulVolley", "cure")
        if 25 <= depth <= 28 and learned.get("jackMask"):
            # Jack Mask doubles the next two slashes, even against spirits
            # that resist direct spell damage. Protect the healing cycles first.
            spells = ("butterflyDance", "butterflyDance", "jackMask", "jackMask",
                      "banner", "awakening", "cinderRift", "heavySoulArrow", "queenMask",
                      "calamityMoon", "soulArrow", "soulVolley", "cure")
        elif 26 <= depth <= 27 and learned.get("butterflyDance"):
            # The three spirits resist direct spell damage. Prepare a second
            # healing cycle before spending the last ice orb on a burst.
            spells = ("butterflyDance", "butterflyDance", "banner", "awakening", "cinderRift", *spells)
        elif 18 <= depth <= 22 and (s.get("difficulty_index") or 0) >= 3 and learned.get("heavySoulVolley"):
            # On the lake and prison route one Volley uses four lights and
            # one dark. A second five-orb spell saves a long series of weak
            # attacks. Preserve the same shopping limit and a healing cast.
            opening = ("heavySoulVolley", "starRain") if depth >= 20 else ("heavySoulVolley",)
            spells = (*opening, "butterflyDance", "glacier", "dragonAria",
                      "queenMask", "calamityMoon", "jackMask", "soulArrow", "cure")
        elif depth >= 20:
            spells = ("heavySoulArrow", *spells)
        fallback = ("light", "dark", "ice", "light", "fire", "lightning")
        target = 18 if depth >= 22 else 14 if depth >= 20 else 9
    target = min(target, capacity)
    plan = []
    for name in spells:
        sequence = learned.get(name)
        if sequence and len(plan) + len(sequence) <= target:
            plan.extend(sequence)
    while len(plan) < target:
        plan.extend(fallback)
    return plan[:target]


def orb_shortage(s: dict, *, travel: bool = False) -> list[str]:
    """Missing ingredients in cast order, limited by actual empty slots."""
    player = s.get("player") or {}
    held = Counter(orb.get("value") for orb in player.get("orbs") or ())
    plan = _orb_plan(s)
    # A bag of the wrong colors is not an opening cast. Use spare slots
    # for its missing ingredients even after reaching the nominal target.
    stock = sum(held.values())
    depth = _depth(s)
    opening_size = 7 if depth >= 20 else 6
    if 25 <= depth <= 28:
        learned = {book.get("value") for book in player.get("learned") or () if (book.get("item") or {}).get("sequence")}
        if {"butterflyDance", "jackMask"} <= learned:
            # With normal stock, travel for the two heals only. Top up the
            # two masks from the board or a store already being visited.
            opening_size = 6 if travel else 12
            if _past_prison(s):
                # Buying filler competes with the final weapon upgrade.
                # Ordinary battle drops quickly replace the spare colors.
                plan = plan[:opening_size]
    opening = Counter(plan[:opening_size]) - held
    free = min((player.get("orbCapacity") or 0) - stock, max(len(plan) - stock, sum(opening.values())))
    required = []
    for element in plan:
        if free <= 0:
            break
        if held[element]:
            held[element] -= 1
        else:
            required.append(element)
            free -= 1
    # A last optional color once sent a stocked party to a third shop.
    # Still take local pickups and finish the list at an existing stop.
    # Keep full resupply for the prison sequence, where drops run short.
    if travel and 10 <= depth < 22 and not opening and stock >= 6 and len(required) <= 2:
        return []
    return required


def _missing_orbs(s: dict) -> list[str]:
    """At checkout reserve one slot per matching, safely reachable pickup."""
    required = orb_shortage(s)
    for color in s.get("shop_pickups") or ():
        if color in required:
            required.remove(color)
    return required


def _stock_left(offers: dict, item: str) -> int:
    row = offers.get(item)
    if not row or row.get("locked"):
        return 0
    return row.get("remaining", 31)


def _need_rest(s: dict, price: int) -> bool:
    player = s.get("player") or {}
    maximum, hp = player.get("max_hp", 0), player.get("hp", 0)
    if not 0 < hp < maximum or player.get("mabel_heals_left") == 0:
        return False
    gap = maximum - hp
    small = player.get("tonic_heal") or max(1, maximum * 30 // 100)
    # Rest uses a limited, increasingly expensive full heal. Allow a
    # premium when potions are exhausted and another fight is approaching.
    if gap >= small and price * small <= gap * 30:
        return True
    if _healing(player) > 2 or gap * 2 < maximum:
        return False
    shelves = (s.get("map") or {}).get("vendor_stock") or {}
    exhausted = bool(shelves) and not any(_stock_left(offers, item) for offers in shelves.values()
                                           for item in ("tonic", "largeTonic"))
    return price <= 80 or exhausted


def _forge_needed(s: dict) -> bool:
    player = s.get("player") or {}
    weapon = _equipped(player, "weapon").get("item") or {}
    limit = weapon.get("forgeLimit", 0)
    if not limit or not weapon.get("forgeCost"):
        return False
    # Early low-tier weapons are often replaced around the sixth floor.
    # A second +3 costs 128 gold. Reconsider it if still using the same
    # weapon past that point, or if the current run has already stalled.
    depth = _depth(s)
    if weapon.get("qualityStars", 0) <= 2 and depth < 13:
        early = depth <= 6 and not (s.get("progress") or {}).get("deathCount")
        limit = min(limit, 1 if early else 2)
    # The last two Wyvern upgrades cost 576 gold for six attack. Fast routes
    # skip chests and tend to run out of ingredients before the prison.
    # Keep the option to upgrade on a retry or if no replacement appeared.
    if (_fast_high_tier(s) and weapon.get("id") == "wyvernSword" and depth < 20
            and not (s.get("progress") or {}).get("deathCount")):
        limit = min(limit, 3)
    return weapon.get("forged", 0) < limit


def supply_needs(s: dict, *, travel: bool = False) -> dict[str, int]:
    """Outstanding purchases, independent of a particular vendor's stock and cash."""
    player = s.get("player") or {}
    stock, keys = player.get("supplies") or {}, player.get("keys") or {}
    total, large, boxes = _stock_targets(s)
    missing = _missing_keys(s)
    need = Counter()
    depth = _depth(s)
    reserves = {"blue": 2 if depth >= 12 else int(depth >= 8), "gold": 1}
    for item, color in _KEYS.items():
        reserve = reserves.get(color, 0)
        need[item] = max(missing[color], reserve - keys.get(color, reserve))
    # Both sizes are alternatives for the same shortfall. Re-evaluate
    # after each purchase, since only one of them may be stocked here.
    gap = total - _healing(player)
    need["tonic"] = gap
    if large:
        # Several small tonics cannot replace one large dose when the
        # opponent also strikes on the healing turn. Keep a single rescue
        # before the lake and a pair for the later multi-phase guardians.
        rescue = 2 if depth >= 22 else int(depth >= 20)
        need["largeTonic"] = max((gap + 1) // 2, rescue - stock.get("largeTonics", 0))
    need["starOrbBox"] = boxes - stock.get("starOrbBoxes", 0)
    ingredients = orb_shortage(s, travel=True) if travel else _missing_orbs(s)
    for element, quantity in Counter(ingredients).items():
        need["orb-" + element] = quantity
    if _need_rest(s, player.get("mabel_heal_cost") or 40):
        need["rest"] = 1
    if player.get("level_cost"):
        need["level"] = 1
    if _forge_needed(s):
        need["forge"] = 1
    if depth >= 15 and needs_nero_shield(player):
        need["neroShield"] = 1
    return dict(+need)


def supply_budget(s: dict, *, include_boxes: bool = True) -> int:
    """Gold to protect before optional gear, extra keys, training or smithing."""
    player = s.get("player") or {}
    stock = player.get("supplies") or {}
    depth = _depth(s)
    # Protect several turns of recovery and at least two opening casts,
    # even while away from the shops that sell their missing elements.
    reserve = 8 if depth >= 20 else 5 if depth >= 8 else 3
    # Keep gold available for a replacement until the pickup is confirmed.
    missing = Counter("orb-" + element for element in orb_shortage(s))
    orbs = min(6, sum(missing.values()))
    # A full bag just before a guardian fight says nothing about the next
    # trip. Leave gold for a refill instead of spending it all on HP. Price
    # the next recipe as well, so a zero current shortfall can't zero out
    # the reserve when checking the shelves below.
    planned = missing
    # A full bag often goes to zero in one guardian fight. On short routes
    # protect the next two casts before paying for a level or a forge.
    early_refill = _fast_high_tier(s) and 10 <= depth < 18
    if early_refill or 18 <= depth <= 22:
        planned = missing | Counter("orb-" + element for element in _orb_plan(s))
        refill = min(sum(planned.values()), 12 if depth >= 20 else 6)
        orbs = max(orbs, refill)
    if early_refill or 20 <= depth <= 22:
        reserve = _stock_targets(s)[0]
    healing = max(0, reserve - _healing(player))
    # Both Mabel shops disappear on entering depth 23. The last trip uses
    # the *next* depth for its supply target, but the actual deepest floor
    # is still 22. Don't spend the box money on the forge on either visit.
    deepest = 1 + max(s.get("floor", 0), (s.get("progress") or {}).get("deepest", 0))
    last_shop = deepest == 22 and depth in (22, 23)
    box_target = _stock_targets(s)[2] if early_refill or last_shop else (2 if depth >= 20 else 0)
    boxes = max(0, box_target - stock.get("starOrbBoxes", 0)) if include_boxes else 0
    shelves = (s.get("map") or {}).get("vendor_stock") or {}
    if depth >= 18 and shelves:
        # The last shops do not refresh on revival. Do not leave gold
        # stranded for unavailable items when it could still buy permanent HP.
        tonics_left = boxes_left = orbs_left = 0
        for offers in shelves.values():
            tonics_left += _stock_left(offers, "tonic") + 2 * _stock_left(offers, "largeTonic")
            boxes_left += _stock_left(offers, "starOrbBox")
            # Remaining orb stock is shared between colors in each store.
            quota = max((_stock_left(offers, item) for item in planned), default=0)
            orbs_left += min(quota, sum(n for item, n in planned.items() if _stock_left(offers, item)))
        healing = min(healing, tonics_left)
        orbs = min(orbs, orbs_left)
        boxes = min(boxes, boxes_left)
    keys = _missing_keys(s)
    rest = player.get("mabel_heal_cost") or 40
    reserved = max(30 * healing, rest if _need_rest(s, rest) else 0)
    return reserved + 25 * orbs + 40 * boxes + 25 * keys["gold"] + 124 * keys["blue"]


def _forge_budget(s: dict) -> int:
    return ((s.get("player") or {}).get("gold") or 0) - supply_budget(s)


def _saving_for_blade(s: dict) -> bool:
    player = s.get("player") or {}
    return (_fast_high_tier(s) and 18 <= _depth(s) <= 24
            and _healing(player) >= 12 and not (s.get("progress") or {}).get("deathCount")
            and not any(row.get("value") == "kishinBlade" for row in
                        [*(player.get("equipped") or ()), *(player.get("gear") or ())]))


def _remaining_blade_cost(player: dict) -> int | None:
    """None until a blade is found. Once acquired, only reserve unpaid ranks."""
    for group in ("gear", "equipped"):
        for row in player.get(group) or ():
            item = row.get("item") or {}
            if item.get("id") == "uchigatana":
                rank = max(0, item.get("forged") or 0)
                return sum(_BLADE_COSTS[rank:])
    return None


def training_budget(s: dict, price: int) -> int:
    """Protect smithing fees from optional HP upgrades, never from healing or keys."""
    if price <= 168 or not _saving_for_blade(s):
        return price
    # The fifth HP level costs 420 gold for 30 max HP. At this point even
    # reserving the final forge alone can leave the blade stuck at +4.
    remaining = _remaining_blade_cost(s["player"])
    if remaining is None:
        remaining = sum(_BLADE_COSTS)
    return price + (remaining if price >= 420 else min(remaining, _BLADE_COSTS[-1]))


def forge_ready(s: dict, *, spare: int | None = None) -> bool:
    """Use the same cost, rank limit and reserves on the map and at the smith."""
    if not _forge_needed(s):
        return False
    player = s["player"]
    weapon = _equipped(player, "weapon")["item"]
    if spare is None:
        spare = _forge_budget(s)
    # A cheap first upgrade is useful on the way to the worm. Once the
    # blade is in the bag, don't sink the rest of its budget into a weapon
    # that will be replaced. Use the same check when picking a destination.
    if (weapon.get("id") != "uchigatana" and weapon.get("forged", 0) >= 1
            and _saving_for_blade(s)):
        spare -= _remaining_blade_cost(player) or 0
    return weapon["forgeCost"] <= spare


def _supply(s: dict, item: str) -> tuple[float, int]:
    """Return urgency and quantity. Give the first recovery steps precedence."""
    player = s.get("player") or {}
    needs = supply_needs(s)
    want = needs.get(item, 0)
    if not want:
        return 0, 0
    if item in _KEYS:
        missing = _missing_keys(s)[_KEYS[item]]
        if missing:
            return 20, missing
        return (6 if item == "brassKey" else 3), want
    healing = _healing(player)
    if item in ("tonic", "largeTonic"):
        if healing < 3:
            return (18, min(want, 3 - healing)) if item == "tonic" else (17, min(want, (4 - healing) // 2))
        if item == "largeTonic":
            short = _stock_targets(s)[1] - (player.get("supplies") or {}).get("largeTonics", 0)
            return (14, min(short, want)) if short > 0 else (9, want)
        return (14 if _depth(s) >= 20 and healing < 8 else 10), want
    if item.startswith("orb-"):
        # Shop order is unrelated to spell sequences. Rank the ingredient
        # missing from the earliest cast before those needed only later.
        element = item.removeprefix("orb-")
        order = _missing_orbs(s)
        return 13 - order.index(element) * 0.1, want
    if item == "starOrbBox":
        return 8, want
    return 0, 0


def _needs_supplies(s: dict) -> bool:
    needs = supply_needs(s).keys() - {"forge", "neroShield"}
    if needs == {"level"}:
        return training_budget(s, s["player"]["level_cost"]) <= _forge_budget(s)
    return bool(needs)


def _orb_batch(s: dict, item: str, limit: int) -> int:
    # All colors cost the same and share a quota. Take a prefix of the
    # planned casts, then buy identical ingredients in a single transaction.
    available = set()
    for _, row in _choices(s["ui"]):
        product = row.get("product") or {}
        if (isinstance(product, dict) and not row.get("reason") and not product.get("locked")
                and product.get("remaining") != 0):
            available.add(product.get("id"))
    order = ["orb-" + elem for elem in _missing_orbs(s)]
    return [key for key in order if key in available][:limit].count(item)


def _offer(s: dict, row: dict) -> tuple[float, int]:
    """Re-evaluate stock, balance, item and service before every purchase."""
    ui = s.get("ui") or {}
    tab = ui.get("service_tab")
    player = s.get("player") or {}
    action = _action(row)
    kind, item = action.get("kind"), action.get("id")
    product = row.get("product") or {}
    if not isinstance(product, dict) or row.get("disabled") or row.get("reason") or row.get("tab", tab) != tab:
        return 0, 0
    price = row.get("cost", product.get("price"))
    if (not isinstance(price, (int, float)) or price < 0 or product.get("remaining") == 0
            or product.get("locked") or product.get("owned") or product.get("known")):
        return 0, 0
    candy = tab == "candyExchange" and ui.get("vendor") == "whiteCrow"
    stock = player.get("supplies") or {}
    balance = (stock.get("candies") if candy else player.get("gold")) or 0
    if price > balance:
        return 0, 0
    if kind == "trade" and item == "forge" and tab == "forge" and row.get("confirmService"):
        weapon = _equipped(player, "weapon").get("item") or {}
        if price == weapon.get("forgeCost") and forge_ready(s):
            return 10, 1
        return 0, 0
    if tab == "buySupplies" and row.get("confirmService"):
        if kind == "rest" and _need_rest(s, price):
            return 19, 1
        if (kind == "trade" and item == "level" and price == player.get("level_cost", price)
                and training_budget(s, price) <= _forge_budget(s)):
            # HP upgrades also raise the healing of every subsequent tonic.
            return (9 if price <= 168 else 4), 1
    if kind != "buy" or not isinstance(item, str) or product.get("id") != item:
        return 0, 0
    if bool(product.get("candy")) != candy:
        return 0, 0
    if candy and item != "neroShield" and "neroShield" in supply_needs(s) and balance - price < NERO_SHIELD_PRICE:
        return 0, 0
    if not candy and tab in ("shopGear", "magicStudyMenu") and price and price > _forge_budget(s):
        return 0, 0
    if (tab == "shopGear" or candy) and product.get("kind") == "gear":
        gear = product.get("item") or {}
        if gear.get("slot") in ("weapon", "armor", "head", "ring"):
            worn = _equipped(player, gear["slot"]).get("item") or {}
            # Purchased equipment is worn after leaving the shop. Include the
            # bag so another, weaker upgrade for the same slot is not bought.
            owned = [entry["item"] for entry in player.get("gear") or ()
                     if (entry.get("item") or {}).get("slot") == gear["slot"]]
            best = max(gear_score(item, s)[0] for item in [worn, *owned])
            gain = gear_score(gear, s)[0] - best
            if gain > 0:
                return gain, 1
        return 0, 0
    if (tab == "magicStudyMenu" or candy) and product.get("kind") == "magic":
        wanted = item in _BOOKS
        if price == 0 or wanted and price * 2 <= balance:
            return 1, 1
    if tab == "buySupplies" and product.get("kind") == "supply":
        priority, count = _supply(s, item)
        if item in _KEYS and priority < 20:
            balance = max(0, balance - supply_budget(s))
        if item == "starOrbBox":
            minimum = 2 if _depth(s) >= 20 else 1
            short = max(0, minimum - stock.get("starOrbBoxes", 0))
            balance = max(short * price, balance - supply_budget(s, include_boxes=False))
            balance = min(balance, player.get("gold", 0))
        if count and item.startswith("orb-"):
            limit = product.get("remaining", 31)
            if price:
                limit = min(limit, int(balance // price))
            count = _orb_batch(s, item, limit)
        if isinstance(product.get("remaining"), int):
            count = min(count, product["remaining"])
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
        if buy and (_missing_keys(s) or _healing(player) < 3 or "rest" in supply_needs(s)):
            return "buySupplies"
        # Inspect equipment before spending spare gold on HP or smithing.
        # Urgent healing/keys and the reserve above remain protected.
        if "shopGear" in tabs:
            return "shopGear"
        if "forge" in tabs and forge_ready(s):
            return "forge"
        if buy and _needs_supplies(s):
            return "buySupplies"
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
    indices = [r["index"] for _, r in visible if r.get("product") or r.get("confirmService")]
    offers = []
    for button, row in rows:
        if button not in controls:
            if not scroll:
                continue
            # A missing hit inside the visible rows or beyond the last
            # scroll position cannot be recovered by reversing direction.
            if indices:
                above = row["index"] < min(indices) and offset > 0
                below = row["index"] > max(indices) and offset < limit
                if not (above or below):
                    continue
        priority, amount = _offer(s, row)
        if priority > 0 and amount:
            offers.append((priority, button, row))
    if offers:
        _, button, row = max(offers, key=lambda offer: offer[0])
        if button in controls:
            return button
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
        if not forge_ready(s) and _needs_supplies(s):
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
        if isinstance(worn, dict) and isinstance(item, dict) and gear_score(item, s) > gear_score(worn, s):
            return _pick(rows, "gearReplace", "gearEquip", "gearKeep")

    player = s.get("player") or {}
    if ui.get("road"):
        for spell in _BOOKS:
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
        hp, maximum = player.get("hp") or 0, player.get("max_hp") or 0
        tonics = _healing(player)
        if maximum and hp >= maximum * 0.6 and (tonics >= 2 or s.get("altar_recovery")):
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


def _deferred_encounter(s: dict, rows: list[tuple[str, dict]], controls: set[str]) -> str | None:
    """A native interaction can open on the way to a different map target."""
    deferred = s.get("defer_guardians")
    if not deferred or s.get("scene") != "map":
        return None
    ui = s["ui"]
    positions = [ui.get("encounter")] if "fight" in controls else []
    for _, row in rows:
        action = _action(row)
        if action.get("kind") in ("acceptChallenge", "confirmBossChallenge", "fight", "approachChallenge"):
            positions.append(action.get("p", row.get("challenge", ui.get("inspected"))))
    tiles = (s.get("map") or {}).get("tiles") or ()
    for p in positions:
        if type(p) is int and 0 <= p < len(tiles):
            name = deferred.get(tiles[p].get("anchor", p))
            if name:
                return name
    return None


def outsider_soul_status(s: dict) -> str | None:
    """Read the trial gift during Mabel's post-battle dialogue."""
    ui = s.get("ui") or {}
    if (s.get("floor") != 26 or s.get("scene") != "story" or ui.get("dialogId") != "mabelMystery"
            or s.get("battle") or ui.get("choices")):
        return None
    if ui.get("outsider_soul_receipt"):
        return "received"
    count = (s.get("player") or {}).get("outsiderSouls")
    if type(count) is int and count >= 4:
        return "full"
    if ui.get("outsider_soul_claimed"):
        return "claimed"
    # The gift may consist of just a helmet on a repeat clear.
    if not (s.get("progress") or {}).get("mabelGiftOffered"):
        return "pending"
    return None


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
    # skipLast suppresses the gift receipt. Advance to the reward line first.
    if "next" in controls and outsider_soul_status(s) == "pending":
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
    if failed := _deferred_encounter(s, rows, controls):
        # Do not let the confirmation dialog bypass the map's retry limit.
        # Some encounters only expose fight and the unsupported retreat.
        cancel = _pick(rows, "cancel") or next(
            (b for b in ("challengeClose", "dismissEncounter") if b in controls), None)
        if not cancel:
            s["blocked_guardian"] = failed
        return cancel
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
