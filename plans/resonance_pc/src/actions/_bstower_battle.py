"""Choose one visible Winter Tower battle control from the latest native forecasts."""

from __future__ import annotations

from collections import Counter

_TURN_MODES = ("evade", "slash", "break", "defend")


def _safe(row: dict | None) -> bool:
    if not row or row.get("unavailable") or row.get("error"):
        return False
    # Requiem can keep the player in combat at zero HP. The native lethal
    # flag also accounts for its expiry and takes precedence over the HP bar.
    return not row["lethal"] if "lethal" in row else row.get("remainingHp", 0) > 0


def _finishes(row: dict, enemy_hp: int) -> bool:
    # Some enemies concede or change phase before reaching zero HP.
    return row.get("battleEnds", 0 < enemy_hp <= row.get("total", 0))


def _boss(enemy: dict, row: dict) -> bool:
    return bool(enemy.get("guardian") or enemy.get("portalChallenge") or enemy.get("prisonLord")
                or enemy.get("ashTrial") or row.get("moveName") or row.get("stance") in ("ritual", "finale"))


def _damage(row: dict) -> int:
    # Support moves such as soulLight heal the enemy after the displayed
    # hit. Sealing that move can be more valuable than a larger first hit.
    return row.get("total", 0) + row.get("selfLoss", 0) - row.get("selfHeal", 0)


def _owl_encore(enemy: dict) -> bool:
    # The prison lord and its arena rematch both reset to full at half HP.
    return not enemy.get("owlRenewed") and (
        bool(enemy.get("prisonLord")) or bool(enemy.get("ashTrial") and enemy.get("type") == "owl")
    )


def _owl_needs_heal(player: dict, enemy: dict, slash: dict) -> bool:
    # There are no player actions between the 20 hits of the second opening.
    # Keep enough health for this turn's retaliation and that entire sequence.
    hit = enemy.get("opening_hit", 0)
    hp = player.get("hp", 0)
    return (_owl_encore(enemy) and hit > 0 and hp < player.get("max_hp", 0)
            and hp <= 20 * hit + slash.get("loss", 0))


def _supplies(player: dict, enemy: dict, modes: dict) -> list[str]:
    """Combat supplies that could improve a dangerous turn, in preference order."""
    hp = player.get("hp", 0)
    stock = player.get("supplies") or {}
    slash = modes.get("slash", {})
    if not slash or slash.get("error") == "owlActs":
        return []
    # During a wine follow-up the selected spirit has no wineTurn field.
    # The real lock belongs to Mabel and applies to every inventory action.
    if any(row.get("error") == "followupBusy" for row in modes.values()):
        return []
    preheal = _owl_needs_heal(player, enemy, slash)
    if not preheal and _safe(slash) and _finishes(slash, enemy.get("hp", 0)):
        return []
    items = []
    # The watch resets break's cooldown and wine grants an extra action.
    # Both are blocked while the owl is taking its opening actions.
    if (modes.get("break", {}).get("error") == "breakCooling" and
            stock.get("watches") and enemy.get("watchLeft", not enemy.get("watchUses"))):
        items.append("rabbitWatch")
    if (not slash.get("error") and slash.get("stance") != "ritual"
            and 0 < hp <= slash.get("loss", 0) * 2 and stock.get("wines") and
            enemy.get("wineLeft", not enemy.get("wineUses")) and not enemy.get("wineTurn")):
        items.append("wine")
    # Use quiet turns of a long boss fight to top up before the next burst.
    no_escape = not any(_safe(modes.get(k)) for k in _TURN_MODES)
    danger = slash.get("lethal") or slash.get("loss", 0) * 2 >= hp or slash.get("remainingHp") == 0
    boss = _boss(enemy, slash)
    need_heal = preheal or danger or (boss and hp * 3 <= player.get("max_hp", 0))
    tonics = ("largeTonic", "tonic") if hp * 4 < player.get("max_hp", 0) else ("tonic", "largeTonic")
    for item in tonics:
        # Drinking a tonic takes a turn, so include the enemy reply.
        row = modes.get(item, {})
        if _safe(row) and (no_escape or (need_heal and row.get("remainingHp", 0) > hp)):
            if preheal and row.get("remainingHp", 0) > hp:
                return [item]
            items.append(item)
    box = modes.get("starOrbBox", {})
    blocked = slash.get("error") in ("slashSealed", "unbeatable") or slash.get("total") == 0
    refill = (boss and enemy.get("hp", 0) > 3 * slash.get("total", 0)
              and not slash.get("charged") and not slash.get("exposed") and box.get("loss", 0) * 4 < hp)
    if not enemy.get("mirrorsLeft") and not player.get("orbs") and _safe(box) and (danger or blocked or refill):
        items.append("starOrbBox")
    return items


def _inventory_control(ui: dict, controls: set[str], supplies: list[str]) -> str | None:
    for item in supplies:
        for i, row in enumerate(ui.get("inventory") or (), 1):
            action = f"inv.use.{row.get('index', i)}"
            if (action in controls and row.get("id") == item and row.get("use")
                    and not row.get("reason")):
                return action
    return "inv.close" if "inv.close" in controls else None


def _orb_controls(player: dict, controls: set[str]) -> dict[int, str]:
    # Lua arrays use 1-based keys. The UI and battle.chosen both use 0-based
    # slots, including when multiple orbs have identical elements.
    return {row["key"] - 1: row["value"] for row in player.get("orbs") or ()
            if isinstance(row.get("key"), int) and row.get("value")
            and f"orb{row['key'] - 1}" in controls}


def _aura_gain(book: dict, enemy: dict, player: dict) -> float:
    """Estimate lasting bonuses that the immediate damage display omits."""
    name = book.get("id")
    stats = player.get("stats") or player
    if name == "firebreak":
        base = stats.get("atk", 0)
    elif name == "thornCage":
        base = enemy.get("atk", 0) + enemy.get("def", 0)
    elif name == "soulShield":
        base = stats.get("def", 0)
    elif name in ("iceRain", "rime", "iceLance", "flashCorona"):
        base = max(0, enemy.get("atk", 0) - stats.get("def", 0))
    else:
        return 0
    # Refreshing the same effect only adds its uncovered turns. Limit the
    # estimate to a short horizon because a boss can change stance or phase.
    turns = book.get("auraTurns", 0) - enemy.get(name + "Turns", 0)
    return base * book.get("auraValue", 0) / 100 * min(3, max(0, turns))


def _spare_orbs(orbs: dict, books: dict) -> Counter:
    """Reserve full high-damage casts before spending duplicate elements."""
    free = Counter(orbs.values())
    recipes = {book.get("id"): Counter(seq) for seq, book in books.items()}
    # The upper floors introduce four- and five-orb books. Reserve those
    # casts before splitting them into smaller recipes on ordinary enemies.
    large = sorted((seq for seq in books if len(seq) >= 4), key=len, reverse=True)
    for name in ("queenMask", *(books[seq].get("id") for seq in large),
                 "jackMask", "soulVolley", "calamityMoon", "rollingThunder",
                 "runningThunder", "bloodBloom", "butterflyDance", "frostfall", "rime", "firebreak"):
        needed = recipes.get(name)
        while needed and needed <= free:
            free -= needed
    # The next floor may supply the last missing color.
    partial = free & recipes.get("queenMask", Counter())
    if sum(partial.values()) >= 2:
        free -= partial
    return free


def _attack(
    battle: dict, orbs: dict, chosen: list[int], current: dict, player: dict
) -> tuple[str, dict] | None:
    """Follow the best legal recipe prefix, one visible tap per snapshot."""
    enemy = battle.get("enemy") or {}
    target = enemy.get("hp", 0)
    encore = _owl_encore(enemy)
    if encore:
        target = max(1, target - (enemy.get("maxHp") or target) // 2)
    hp, maximum = player.get("hp", 0), player.get("max_hp", 0)
    action = ("turn.enchanted" if chosen else "turn.slash", current) if current else None
    if not orbs:
        return action
    # Save orbs on easy fights. Exposure lasts one hit, so use a lower
    # estimate for the following attacks and allow for normal retaliation.
    basic = _damage(current)
    boss = _boss(enemy, current)
    conserve = not boss and basic > 0 and hp * 3 > maximum
    if not chosen and target > 0 and conserve:
        following = max(1, basic * 2 // 3) if current.get("exposed") else basic
        replies = max(0, (target - basic + following - 1) // following)
        defense = (player.get("stats") or player).get("def", 0)
        loss = max(current.get("loss", 0), enemy.get("atk", 0) - defense, 1)
        if replies <= 4 and replies * loss <= hp // 6:
            return action
        conserve = replies * loss <= hp // 3
    # The native list also includes maximum-size same-color and mixed casts.
    # A cast may match a book even if a duplicate preview was omitted.
    books = {tuple(row["item"]["sequence"]): row["item"] for row in player.get("learned") or ()
             if (row.get("item") or {}).get("sequence")}
    spare = _spare_orbs(orbs, books) if conserve else None
    if spare is not None and not Counter(orbs.get(slot) for slot in chosen) <= spare:
        # Continue a cast that was started to survive an otherwise costly turn.
        spare = None

    def score(row: dict, slots: list[int]) -> tuple:
        damage = _damage(row)
        finish = damage >= target if encore else _finishes(row, target)
        remaining = row.get("remainingHp", hp - row.get("loss", 0))
        recovery = (0 < maximum and hp * 3 <= maximum and remaining > hp
                    and ((remaining - hp) * 10 >= maximum or hp <= 2 * current.get("loss", 0)))
        if len(slots) > 1 and not finish:
            book = books.get(tuple(orbs.get(slot) for slot in slots), {})
            damage += _aura_gain(book, enemy, player)
        # Ignore overkill and prefer the cheaper recipe for equal outcomes.
        value = remaining + (0 if finish else min(target or damage, damage))
        if boss and not finish and len(slots) > 1 and target > damage:
            # An extra orb is worth part of a future cast. Favor compact
            # high-output spells over a full bar with marginal extra damage.
            value -= (len(slots) - 1) * (player.get("stats") or player).get("atk", 0) // 2
        survives = not (encore and finish and remaining <= 20 * enemy.get("opening_hit", 0))
        return survives, finish, remaining > 0, recovery, value, -len(slots)

    best = score(current, chosen) if current else None
    for row in battle.get("orb_previews") or ():
        slots = row.get("slots") or [row.get("slot")]
        if (not _safe(row) or len(slots) <= len(chosen) or slots[:len(chosen)] != chosen
                or any(slot not in orbs for slot in slots[len(chosen):])):
            continue
        # Only a break removes a mirror. A cooldown turn can still be used
        # to heal, but ordinary spells cannot lower the mirrored HP floor.
        if (current and enemy.get("mirrorsLeft") and _damage(row) <= 0
                and row.get("remainingHp", 0) <= current.get("remainingHp", hp)):
            continue
        if spare is not None and not Counter(orbs.get(slot) for slot in slots) <= spare:
            continue
        candidate = score(row, slots)
        if best is None or candidate > best:
            action = f"orb{slots[len(chosen)]}", row
            best = candidate
    return action


def _last_resort(modes: dict) -> str | None:
    # A displayed lethal evade still has a chance to dodge. If it is on
    # cooldown, prefer an attack that could crit over a guaranteed fatal block.
    for name in _TURN_MODES:
        row = modes.get(name) or {}
        if row.get("lethal") and not row.get("error") and not row.get("unavailable"):
            return name
    return None


def choose_battle(s: dict) -> str | None:
    """Select a single action. Re-read after every tap, including orb selection."""
    ui = s.get("ui") or {}
    battle = s.get("battle") or {}
    if (not battle or ui.get("busy") or ui.get("playback") or ui.get("pending_turn")
            or ui.get("moving") or ui.get("animation")):
        return None
    controls = set(ui.get("controls") or ())
    player = s.get("player") or {}
    enemy = battle.get("enemy") or {}
    progress = s.get("progress") or {}
    modes = (s.get("preview") or {}).get("modes") or {}
    supplies = _supplies(player, enemy, modes)
    if ui.get("confirming") or "confirmTurn" in controls:
        # Session:turn requests confirmation only for a lethal move. Recheck
        # the new snapshot so a dialog left open by a player is safe to resume.
        alternative = (battle.get("chosen") or any(_safe(modes.get(k)) for k in _TURN_MODES)
                       or any(_safe(row) for row in battle.get("orb_previews") or ()))
        if not alternative:
            if supplies and "turnItems" in controls:
                return "turnItems"
            if ("confirmTurn" in controls and not supplies and ui.get("confirm")
                    and ui["confirm"] == _last_resort(modes)):
                return "confirmTurn"
        return next((b for b in ("cancelTurn", "turnClose") if b in controls), None)
    if ui.get("menu") == "inventory":
        return _inventory_control(ui, controls, supplies)
    # Portal challenges and opening dialogue keep rendering the orb slots
    # behind the foreground choices until the fight can actually begin.
    if (s.get("scene") != "battle" or not modes or ui.get("menu") or ui.get("choices")
            or modes.get("slash", {}).get("error") == "owlActs"
            or ui.get("storyBeat") or ui.get("opening") or ui.get("dialogId")
            or not any(button.startswith("turn.") for button in controls)):
        return None
    visible = {name: row for name, row in modes.items() if "turn." + name in controls}
    available = {name: row for name, row in visible.items() if _safe(row)}
    chosen = [row["value"] for row in battle.get("chosen") or () if "value" in row]
    orbs = _orb_controls(player, controls)
    hp = player.get("hp", 0)
    if chosen:
        if progress.get("magicGuidePending") and "enchanted" in available:
            return "turn.enchanted"
        attack = _attack(battle, orbs, chosen, available.get("enchanted", {}), player)
        if attack:
            return attack[0]
        # An invalid or lethal recipe can be undone one slot at a time.
        undo = f"orb{chosen[-1]}"
        return undo if undo in controls else None

    if progress.get("magicGuidePending") and orbs:
        previews = battle.get("orb_previews") or ()
        legal = [r["slot"] for r in previews if r.get("slot") in orbs and _safe(r)]
        if not previews and enemy.get("orbLessonGuard"):
            legal = list(orbs)
        if legal:
            slot = max(legal, key=lambda slot: orbs[slot] == enemy.get("weakness"))
            return f"orb{slot}"

    slash = available.get("slash", {})
    target_hp = enemy.get("hp", 0)
    if (supplies and supplies[0] in ("tonic", "largeTonic") and "inv.battle" in controls
            and _owl_needs_heal(player, enemy, modes.get("slash", {}))):
        return "inv.battle"
    if slash and (_finishes(slash, target_hp) or
                  (progress.get("slashGuidePending") and not progress.get("kills")) or
                  (enemy.get("breakGuideFollowUp") and enemy.get("exposed"))):
        return "turn.slash"

    interrupt = available.get("break", {})
    if interrupt and (enemy.get("mirrorsLeft") or interrupt.get("interrupt")
                      or interrupt.get("stance") in ("guard", "charge")):
        return "turn.break"
    if enemy.get("mirrorsLeft"):
        # The old king locks his last 1% HP until six breaks have landed.
        # Spend the intervening cooldown turns on healing or damage reduction.
        if supplies and "inv.battle" in controls:
            return "inv.battle"
        if "defend" in available and (not slash or available["defend"].get("loss", 0) <= slash.get("loss", 0)):
            return "turn.defend"
        if slash:
            return "turn.slash"

    attack = _attack(battle, orbs, chosen, slash, player)
    if attack and _finishes(attack[1], target_hp):
        return attack[0]

    # The arena only exposes living summons. Removing them suppresses their
    # individual counters and defeating all three makes Mabel concede.
    if enemy.get("type") == "ashMabel":
        for button in ("ash.sleepGod", "ash.lakeGod", "ash.blackGoat"):
            if button in controls:
                return button

    if attack and attack[1].get("remainingHp", 0) > hp:
        return attack[0]
    # Take a low-health refill on a quiet turn before the next boss move.
    # Keep the exposed hit for a spell while the enemy's guard is down.
    free_heal = (supplies and supplies[0] in ("tonic", "largeTonic") and
                 not slash.get("exposed") and not modes[supplies[0]].get("loss", 0))
    if (supplies and "inv.battle" in controls and
            (not attack or attack[0] == "turn.slash" or supplies[0] == "rabbitWatch" or free_heal
             or hp <= 2 * attack[1].get("loss", 0))):
        return "inv.battle"
    if attack:
        action, row = attack
        if (row.get("charged") and row.get("loss", 0) > hp // 3 and "defend" in available
                and available["defend"].get("loss", 0) < row["loss"]):
            return "turn.defend"
        return action
    if available:
        # Sealed attacks or an exhausted ward can leave only defensive turns.
        return "turn." + max(available, key=lambda name: available[name].get("remainingHp", 0))
    desperate = _last_resort(visible)
    return "turn." + desperate if desperate else None
