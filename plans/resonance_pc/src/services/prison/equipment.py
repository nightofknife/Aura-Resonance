"""Conditional train equipment investment using attributable materials only."""
from __future__ import annotations

from .catalog import load_catalog
from .model import number, positive
from .observation import Pause

PANEL = "UI/HomeUpgrade/HomeUpgrade"


def track(data, snapshot, entry=None):
    """Recognize a whole known stack, never revalue an old part from a list price.

    Inventory gained in a confirmed, zero-coin sweep or explicit free reward
    has zero incremental *coin* cost. Warrants and clarity are charged at the
    sweep. Unknown opening quantities or external additions remove eligibility.
    """
    if "materials" not in snapshot:
        data.pop("known_parts", None)
        return
    known = data.get("known_parts") or {}
    before = (data.get("observed") or {}).get("materials") or {}
    entry = entry or {}
    move = entry.get("action") or {}
    receipts = entry.get("receipt") or {}
    free = (entry.get("paid") == 0 and not receipts.get("recovered")
            and entry.get("status") == "confirmed")
    next_known = {}
    for gid, n in snapshot["materials"].items():
        qty = number(before.get(gid), None)
        if qty is None or not positive(n) or (qty and known.get(gid) != qty):
            continue
        if n <= qty:
            next_known[gid] = n
        elif free and (move.get("operation") == "capture"
                       or (move.get("reward") or {}).get("items", {}).get(gid) == n - qty):
            next_known[gid] = n
    data["known_parts"] = next_known


def bill(rows):
    charges = {}
    for row in rows or ():
        key, n = row.get("id"), row.get("num")
        if not positive(key) or not positive(n) or str(key) in charges:
            return {}
        charges[str(key)] = n
    return charges


def qualification(snapshot, history):
    """Enable the paid comparison only for a known bill on the actual train."""
    if snapshot["level"] != snapshot["level_cap"] or not snapshot.get("train_recipes"):
        return {}
    tier = number(snapshot.get("train_level"))
    machines = load_catalog()["machines"]["train"]
    target = machines.get(str(tier + 1))
    if tier not in (1, 2) or not target or snapshot.get("sewing_id") != machines[str(tier)]["id"]:
        return {}
    costs = target["materials"]
    if (snapshot.get("next_sewing_id") != target["id"] or target["tickets"]
            or bill(snapshot.get("sewing_prices")) != {**costs, "11400001": target["coins"]}):
        return {}
    inventory = snapshot.get("materials") or {}
    known = history.get("known_parts") or {}
    if any(number(inventory.get(k)) < n or known.get(k) != inventory[k] for k, n in costs.items()):
        return {}
    return {"material_costs": dict.fromkeys(costs, 0),
            "train_upgrade": {"verified": True, "target_level": tier + 1, "materials": costs,
                              "coins": target["coins"], "train_recipes": snapshot["train_recipes"]}}


async def preview(ui, move):
    from .controls import MACHINING, PROFILE
    await ui.navigate(await ui.return_main(), "open_profile")
    await ui.navigate(await ui.wait(PROFILE), "open_machining")
    menu = await ui.wait(MACHINING, test=lambda p: bool(p.get("menu_sewing_id")))
    current = load_catalog()["machines"]["train"][str(move["target_level"] - 1)]["id"]
    if menu["menu_sewing_id"] != current:
        raise Pause("车载缝纫机型号已变化，未升级。")
    await ui.navigate(menu, "view_train_upgrade", index=menu["sewing_index"], sewing_id=current)
    row = await ui.wait(PANEL, test=lambda p: p.get("upgrade_from") == current)
    if (row.get("upgrade_to") != move["machine_id"]
            or bill(row.get("upgrade_prices")) != {**move["materials"], "11400001": move["cost"]["coins"]}):
        raise Pause("实际车载升级费用或材料发生变化。")
    return {"sewing_id": current, "machine_id": move["machine_id"],
            "materials": move["materials"], "coins": move["cost"]["coins"]}
