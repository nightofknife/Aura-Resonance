"""Re-evaluate owned equipment on the map, one visible equip action at a time."""
from __future__ import annotations


def gear_score(item: dict) -> tuple[float, float]:
    """Favor defense and permanent damage reduction during long fights."""
    stats = item.get("statBonus") or {}
    traits = item.get("traits") or {}
    # CombatVitality defaults this ring's HP cost to 50 percent. Its
    # increased critical chance alone is not worth losing half the HP bar.
    hp_penalty = traits.get("hpCost", 50 if item.get("id") == "polarBearRing" else 0)
    attack = stats.get("atk", item.get("effectiveAtk", item.get("atk", 0)))
    defense = stats.get("def", item.get("def", 0))
    score = (3 * attack + 4 * defense + item.get("maxHp", 0) / 20
             + stats.get("critChance", item.get("critChance", 0))
             + item.get("critDamage", traits.get("criticalPower", 0)) / 5 - 4 * hp_penalty
             + 2.5 * item.get("hitReduction", 0)
             + (item.get("guardBonus", 0) + item.get("evadeBonus", 0)) / 2)
    return score, item.get("qualityStars", 0)


def choose_gear(s: dict) -> str | None:
    player, ui = s.get("player") or {}, s.get("ui") or {}
    controls = set(ui.get("controls") or ())
    tab = ui.get("inventory_tab") if ui.get("menu") == "inventory" else None
    if s.get("battle") or ui.get("choices") or s.get("inventory_truncated"):
        return None
    worn = {row["key"]: row.get("item") or {} for row in player.get("equipped") or ()}
    for slot in ("armor", "weapon", "head", "ring"):
        if tab and slot != tab:
            continue
        candidates = [row["item"] for row in player.get("gear") or ()
                      if (row.get("item") or {}).get("slot") == slot]
        current = worn.get(slot, {})
        best = max(candidates, key=gear_score, default={})
        if not best or gear_score(best) <= gear_score(current):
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
            if "inv.scroll" in controls and ui.get("inventory_offset", 0) < ui.get("inventory_max", 0):
                return "@bagDown"
    return None
