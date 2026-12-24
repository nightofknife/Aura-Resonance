"""Re-evaluate owned equipment on the map, one visible equip action at a time."""
from __future__ import annotations


def _counter_savings(s: dict, item: dict, defense: int) -> float:
    """Value the *additional* physical damage blocked against this floor's enemies."""
    player = s.get("player") or {}
    stats = player.get("stats") or {}
    slot = item.get("slot")
    if "def" not in stats or not slot or "def" not in (item.get("statBonus") or {}):
        return 0
    current = next((row.get("item") or {} for row in player.get("equipped") or ()
                    if row.get("key") == slot), {})
    worn = (current.get("statBonus") or {}).get("def")
    if current and worn is None:
        return 0
    before = stats["def"]
    after = before + defense - (worn or 0)
    if before == after:
        return 0
    value = weight = 0
    for pos, enemy in enumerate((s.get("map") or {}).get("tiles") or ()):
        if (enemy.get("kind") != "enemy" or enemy.get("anchor", pos) != pos
                or not enemy.get("atk") or enemy.get("hp") == 0):
            continue
        # CombatMagic.counterBase clamps normal mobs to a difficulty-specific
        # minimum. Reaching it blocks all *avoidable* base damage, but skills
        # and multi-hit attacks still require the live displayPreview.
        minimum = enemy.get("counter_floor", 0 if enemy.get("guardian") else None)
        if minimum is None:
            continue
        cap = enemy["atk"] - minimum
        # Use base ATK so equipping the item cannot change its own weight.
        hits = 6 if enemy.get("guardian") else min(3, max(1, enemy.get("hp", 1) // max(1, player.get("atk", 1))))
        saved = min(cap, after) - min(cap, before)
        crossed = int(after >= cap) - int(before >= cap)
        value += hits * (saved + crossed * (4 if minimum == 0 else 1))
        weight += hits
    return 0 if not weight else value * min(1, 8 / weight)


def gear_score(item: dict, s: dict | None = None) -> tuple[float, float]:
    """Favor defense and permanent damage reduction during long fights."""
    stats = item.get("statBonus") or {}
    traits = item.get("traits") or {}
    perk = item.get("combatPerk") or {}
    kind = perk.get("kind")
    # CombatVitality applies these changes to maximum HP. The HUD stat
    # delta already includes other percentage effects on attack and defense.
    hp_penalty = traits.get("hpCost", 50 if item.get("id") == "polarBearRing" else 0)
    hp_bonus = perk.get("value", 0) if kind == "haloLife" else traits.get("life", 0)
    if kind == "goatPact":
        hp_bonus += perk.get("hpBonus", 0)
    attack = stats.get("atk", item.get("effectiveAtk", item.get("atk", 0)))
    defense = stats.get("def", item.get("def", 0))
    critical = stats.get("critChance", item.get("critChance", 0) + traits.get("crit", 0))
    score = (3 * attack + 6 * defense + item.get("maxHp", 0) / 20
             + critical + (item.get("critDamage", 0) + traits.get("criticalPower", 0)) / 5
             + hp_bonus - 4 * hp_penalty + 3 * item.get("hitReduction", 0)
             + traits.get("refund", 0) / 2
             + (item.get("guardBonus", 0) + item.get("evadeBonus", 0)) / 2)
    if s:
        score += _counter_savings(s, item, defense)
    if item.get("id") == "moonGreatsword":
        # CombatMagic.moonRecovery is a flat heal on the main action.
        score += 8 * traits.get("heal", 0)
    if kind == "nightSky":
        # Long fights routinely last dozens of turns. Passive recovery
        # and the extra action orbs save both potions and turns spent drinking.
        score += 8 * perk.get("regenFlat", 10) + perk.get("value", 0)
    elif kind == "iceStock" and s:
        ice = sum(orb.get("value") == "ice" for orb in (s.get("player") or {}).get("orbs") or ())
        score += 3 * min(ice, perk.get("cap", 0)) * perk.get("value", 0)
    elif kind in ("multiWard", "chargeWard", "multiSpell", "spellBoost"):
        score += perk.get("value", 0) / 2
    elif kind == "bloodTrade":
        # CombatTreasure halves the healing of both tonic sizes.
        score -= 150
    elif kind == "reckless" and "def" not in stats:
        # A stripped-down snapshot does not reflect the defense multiplier.
        score -= 150
    return score, item.get("qualityStars", 0)


def choose_gear(s: dict) -> str | None:
    player, ui = s.get("player") or {}, s.get("ui") or {}
    controls = set(ui.get("controls") or ())
    tab = ui.get("inventory_tab") if ui.get("menu") == "inventory" else None
    if s.get("battle") or ui.get("choices") or s.get("inventory_truncated"):
        return None
    worn = {row["key"]: row for row in player.get("equipped") or ()}
    for slot in ("armor", "weapon", "head", "ring"):
        if tab and slot != tab:
            continue
        candidates = [row["item"] for row in player.get("gear") or ()
                      if (row.get("item") or {}).get("slot") == slot]
        current = worn.get(slot, {}).get("item") or {}
        best = max(candidates, key=lambda item: gear_score(item, s), default={})
        if not best or gear_score(best, s) <= gear_score(current, s):
            continue
        if best.get("id") == worn.get(slot, {}).get("value"):
            continue
        # A freshly restored HUD may briefly omit percentage stat bonuses.
        # Do not downgrade a multiplier weapon or mask during that frame.
        if current.get("id") in ("maryScepter", "abyssAnchor", "igorMask") and not current.get("statBonus"):
            continue
        if not tab:
            return f"gear.{slot}" if f"gear.{slot}" in controls else None
        for row in ui.get("inventory") or ():
            if (row.get("id") != best["id"] or row.get("worn") or row.get("reason")
                    or row.get("use") != "equipAction"):
                continue
            button = f"inv.use.{row['index']}"
            if button in controls:
                return button
            if "inv.scroll" in controls:
                visible = [r["index"] for r in ui.get("inventory") or ()
                           if f"inv.use.{r['index']}" in controls]
                offset = ui.get("inventory_offset", 0)
                if offset > 0 and visible and row["index"] < min(visible):
                    return "@bagUp"
                if offset < ui.get("inventory_max", 0):
                    return "@bagDown"
    return None
