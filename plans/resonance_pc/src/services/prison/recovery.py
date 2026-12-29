"""Read-only evidence checks for an interrupted prison operation.

There is deliberately no retry path here. Two equal screens, a timeout, or a
missing row do not prove that a server request failed.
"""

from __future__ import annotations

from collections import Counter


def periods(snapshot: dict) -> tuple[int | None, int | None]:
    """The CN day starts at 05:00 UTC+8. Monday starts a new week."""
    now = snapshot.get("server_time") or snapshot.get("now")
    if type(now) is not int or now <= 0:
        return None, None
    day = (now + 3 * 3600) // 86400
    return day, (day + 3) // 7


def difference(before: dict, after: dict, key: str) -> int | None:
    old, new = before.get(key), after.get(key)
    return new - old if type(old) is int and type(new) is int else None


def xp_change(before: dict, after: dict) -> int | None:
    delta = difference(before, after, "cumulative_xp")
    if delta is not None:
        return delta
    if any(type(state.get(key)) is not int for state in (before, after) for key in ("level", "xp")):
        return None
    if before.get("version") != after.get("version"):
        return None
    if before["level"] == after["level"]:
        if before["level"] == before.get("level_cap") == after.get("level_cap"):
            return 0
        return after["xp"] - before["xp"]
    from .catalog import cumulative_xp

    try:
        return cumulative_xp(after["level"], after["xp"]) - cumulative_xp(before["level"], before["xp"])
    except (KeyError, ValueError, TypeError, OSError):
        return None


def stock_changes(before: dict, after: dict) -> dict[tuple[str, str], int]:
    """An empty *observed* warehouse proves zero. An omitted one proves nothing."""
    old, new = before.get("stock") or {}, after.get("stock") or {}
    changes = {}
    for warehouse in sorted(old.keys() & new.keys()):
        a, b = old[warehouse], new[warehouse]
        if not isinstance(a, dict) or not isinstance(b, dict):
            continue
        for goods in sorted(a.keys() | b.keys()):
            x, y = a.get(goods, 0), b.get(goods, 0)
            if type(x) is int and type(y) is int and x != y:
                changes[warehouse, str(goods)] = y - x
    return changes


def stock_totals(changes: dict) -> tuple[dict, dict]:
    inputs, outputs = Counter(), Counter()
    for (_, goods), amount in changes.items():
        (outputs if amount > 0 else inputs)[goods] += abs(amount)
    return dict(inputs), dict(outputs)


def arriving_cargo(before, after, changes):
    """Match departures to destination increments, independent of UI actions.

    Once the goods are unloaded the transit cache may drop quantity and goods
    ID while the fleet's identity remains visible until its return.
    """
    prior, current = before.get("transfers"), after.get("transfers")
    if not isinstance(prior, list) or not isinstance(current, list):
        return {}
    result = {}
    pairs = Counter((r.get("destination"), str(r.get("goods_id"))) for r in prior)
    fleets = Counter(r.get("fleet_uid") for r in prior)
    for row in prior:
        fleet = row.get("fleet_uid")
        if not fleet or fleets[fleet] != 1 or row.get("state") not in {"moving", "running"}:
            continue
        due, now = row.get("finish_at"), after.get("now")
        if type(due) is not int or type(now) is not int or not 0 < due <= now:
            continue
        pair = row.get("destination"), str(row.get("goods_id"))
        n = row.get("quantity")
        if type(n) is not int or n <= 0 or pairs[pair] != 1 or changes.get(pair) != n:
            continue
        matches = [r for r in current if r.get("fleet_uid") == fleet]
        if not matches:
            if now < (row.get("return_at") or due):
                continue
        else:
            new = matches[0]
            if len(matches) != 1 or new.get("state") not in {"arrived", "completed", "received"}:
                continue
            if any(row.get(k) != new.get(k) for k in ("route_id", "destination", "uid", "start_ts")):
                continue
            if any(new.get(k) not in (None, row.get(k)) for k in ("goods_id", "quantity", "finish_at", "return_at")):
                continue
        result[fleet] = {"destination": pair[0], "goods_id": pair[1], "quantity": n,
                         "route_id": row.get("route_id"), "uid": row.get("uid")}
    return result


def action_stock(before, after):
    changes = stock_changes(before, after)
    arrivals = arriving_cargo(before, after, changes)
    for row in arrivals.values():
        del changes[row["destination"], row["goods_id"]]
    return changes, arrivals


def _unique(rows, **target):
    matches = [row for row in rows or () if all(row.get(k) == v for k, v in target.items())]
    return matches[0] if len(matches) == 1 else {}


def _workshop(snapshot, action):
    return _unique(snapshot.get("workshops"), index=action["workshop"]).get("slots") or []


def collectable(row):
    empty = row.get("state") in ("idle", "empty", "running")
    values = (row.get("collectable", 0 if empty else None), row.get("extra", 0), row.get("effect", 0))
    return sum(values) if all(type(v) is int and v >= 0 for v in values) else None


def _quest_replaced(quest, before, after):
    """The game filters received rows. Require their exact catalog successor."""
    from .catalog import load_catalog

    catalog = load_catalog()
    if before["version"] != catalog["version"]:
        return False
    old = Counter(row["id"] for row in before["quests"])
    new = Counter(row["id"] for row in after["quests"])
    successors = catalog["quests"][str(quest)]["next"]
    return (bool(successors) and old[quest] == 1 and new[quest] == 0
            and old - new == Counter([quest]) and new - old == Counter(successors))


def _schedule_changed(pending, after):
    """A single interrupted timer reading cannot identify a running recipe."""
    action, before = pending["action"], pending["before"]
    first = pending.get("last_observation")
    if not first or first.get("account_key") != after["account_key"] or first.get("version") != after["version"]:
        return False
    if not before["now"] < first["now"] < after["now"]:
        return False
    point = {"row": action["row"], "column": action["column"]}
    old, one, two = (_unique(_workshop(state, action), **point) for state in (before, first, after))
    return (old["state"] in {"empty", "idle"} and one["state"] == two["state"] == "running"
            and old.get("uid") in (None, "", action["uid"])
            and str(one["uid"]) == str(two["uid"]) == action["uid"]
            and one["recipe_id"] == two["recipe_id"] == action["recipe_id"]
            and one["finish_at"] == two["finish_at"] > after["now"]
            and one.get("start_ts") == two.get("start_ts")
            and (one.get("start_ts") is None or before["now"] <= one["start_ts"] <= first["now"])
            and action_stock(before, first)[0] == action_stock(before, after)[0])


def _manufactured(action, before, after):
    from .catalog import load_catalog

    data = load_catalog()
    if data["version"] != before["version"] or action["formula_id"] not in before["train_recipes"]:
        return False
    recipe = data["train"][str(action["formula_id"])]
    n = action["batches"]
    gid = str(recipe["goods_id"])
    changes = stock_changes(before, after)
    delivered = changes.get((before["train_output"], gid))
    if "input_split" in action:
        split = action["input_split"]
        if not isinstance(split, dict) or split.keys() != action["inputs"].keys():
            return False
        expected = {}
        for key, locations in split.items():
            if not isinstance(locations, dict) or not locations:
                return False
            for wh, count in locations.items():
                if wh not in ("train", "product", "raw") or type(count) is not int or count <= 0:
                    return False
                expected[wh, key] = -count
            if sum(locations.values()) != action["inputs"][key]:
                return False
        if expected != {key: change for key, change in changes.items() if change < 0}:
            return False
    if (type(n) is not int or not 0 < n <= recipe["batch_limit"]
            or action["inputs"] != {g: qty * n for g, qty in recipe["inputs"].items()}
            or action["cost"]["fatigue"] != recipe["fatigue"] * n):
        return False
    # Some bonuses start at two or more. A value within min/max can still be
    # impossible, e.g. base 5 plus a 2–4 drop can never yield 6 in a single run.
    possible = set(range(recipe["minimum"] * n, recipe["maximum"] * n + 1))
    for drop in recipe["added"]:
        if str(drop["id"]) != gid:
            return False
        for _ in range(n):
            possible |= {v + bonus for v in possible for bonus in range(drop["numMin"], drop["numMax"] + 1)}
    return delivered in possible


def train_material_cost(action, before, after=None):
    """Equipment uses separate inventory. Its unit basis must be measured."""
    needed = action.get("materials")
    stock, prices = before.get("materials"), before.get("material_costs")
    if not needed or not all(isinstance(row, dict) for row in (needed, stock, prices)):
        return None
    total = 0
    for key, n in needed.items():
        price, owned = prices.get(key), stock.get(key)
        if not all(type(v) is int and v >= 0 for v in (price, owned, n)) or not 0 < n <= owned:
            return None
        if after is not None:
            remaining = after.get("materials")
            if not isinstance(remaining, dict) or remaining.get(key, 0) != owned - n:
                return None
        total += n * price
    return total if action.get("material_cost", total) == total else None


def _instance(row):
    """Client order indices move when the sidebar re-sorts. Server slots don't."""
    slot, stamp, uid = row.get("server_index"), row.get("refresh_ts"), row.get("uid")
    if slot is None and stamp is None and isinstance(uid, str) and "/" in uid:
        slot, text = uid.split("/", 1)
        if not text.isascii() or not text.isdecimal():
            raise ValueError("invalid order time")
        stamp = int(text)
    if slot is None and stamp is None:
        return None
    if (not isinstance(slot, str) or not slot.isascii() or not slot.isdecimal()
            or type(stamp) is not int or stamp < 0 or uid not in (None, f"{slot}/{stamp}")):
        raise ValueError("invalid order identity")
    return slot, stamp


def _order_signature(row):
    return row["id"], row.get("goods_id"), row.get("required"), _instance(row), row.get("uid")


def normal_order_target(action, before):
    """Recheck the slot at reservation time as well as during recovery."""
    target = _unique(before.get("orders"), index=action.get("index"))
    try:
        selected = _instance(target)
    except ValueError:
        return None
    uid = target.get("uid") or (f"{selected[0]}/{selected[1]}" if selected else None)
    if type(target.get("required")) is not int or not target.get("goods_id") or target["required"] <= 0:
        return None
    if (target.get("id") != action["order_id"] or action.get("uid") not in (None, uid)
            or target.get("state") not in {None, "available", "ready", "deliverable", "active"}
            or action.get("goods_id", target["goods_id"]) != target["goods_id"]
            or action.get("quantity", target["required"]) != target["required"]
            or action.get("inputs") != {str(target["goods_id"]): target["required"]}):
        return None
    if target.get("owned") is not None:
        if type(target["owned"]) is not int or target["owned"] < target["required"]:
            return None
        inventory = before.get("stock") or {}
        stacks = [inventory.get(name) for name in ("product", "raw", "train")]
        if all(isinstance(stack, dict) for stack in stacks):
            counts = [stack.get(str(target["goods_id"]), 0) for stack in stacks]
            if any(type(n) is not int for n in counts) or sum(counts) != target["owned"]:
                return None
    return target


def _normal_delivered(action, before, after):
    old, new = before["orders"], after["orders"]
    target = normal_order_target(action, before)
    if not target or not isinstance(old, list) or not isinstance(new, list):
        return False
    selected = _instance(target)
    for rows in (old, new):
        slots = [key[0] for row in rows if (key := _instance(row)) is not None]
        if len(slots) != len(set(slots)) or len({r["index"] for r in rows}) != len(rows):
            return False
    previous = Counter(_order_signature(row) for row in old)
    current = Counter(_order_signature(row) for row in new)
    if previous - current != Counter([_order_signature(target)]) or sum((current - previous).values()) > 1:
        return False
    if selected is None:
        # Old journals lack server keys. A refresh to the same specification
        # is ambiguous in those records, even with an exact wallet delta.
        return (sum(row["id"] == target["id"] for row in old) == 1
                and not any(row["id"] == target["id"] for row in new))
    replacements = [r for r in new if (_instance(r) or (None,))[0] == selected[0]]
    if not replacements:
        return not (current - previous)
    replacement = replacements[0]
    identity = _instance(replacement)
    if identity[1] < selected[1] or (replacement["id"] == target["id"] and identity[1] == selected[1]):
        return False
    if replacement["id"] == target["id"] and (
            replacement.get("goods_id") != target["goods_id"] or replacement.get("required") != target["required"]):
        return False
    if (replacement.get("goods_id") == target["goods_id"] and target.get("owned") is not None
            and replacement.get("owned") is not None):
        return replacement["owned"] == target["owned"] - target["required"]
    return True


def delivery_stock_matches(action, before, changes):
    """Verify the actual debit from each observed warehouse in client order."""
    inputs = action.get("inputs")
    if not isinstance(inputs, dict) or len(inputs) != 1:
        return False
    goods, count = next(iter(inputs.items()))
    if type(count) is not int or count <= 0:
        return False
    expected = {}
    for warehouse in ("product", "raw", "train"):
        stock = (before.get("stock") or {}).get(warehouse)
        if not isinstance(stock, dict):
            return False
        available = stock.get(goods, 0)
        if type(available) is not int or available < 0:
            return False
        if available:
            used = min(count, available)
            expected[warehouse, goods] = -used
            count -= used
        if not count:
            break
    return not count and changes == expected


def _weekly_delivered(action, before, after, old, new):
    count = old["batch"] * action.get("batches", 1)
    previous, total = old["progress"], old["total"]
    goods = old.get("goods_id", action.get("goods_id"))
    if (old["state"] != "accepted" or action.get("batches", 1) != 1
            or action.get("progress", previous) != previous or not 0 < count <= total - previous
            or action.get("goods_id", goods) != goods or action.get("quantity", count) != count
            or action.get("inputs") != {str(goods): count} or difference(old, new, "progress") != count
            or any(new.get(k) != old.get(k) for k in ("batch", "total", "goods_id"))):
        return False
    final = new["progress"] == total
    combined = before.get("weekly_tail_combined") is True
    if not final:
        return new.get("state") == "accepted"
    if not combined:
        return new.get("state") == "claimable"
    if new.get("state") not in {"complete", "completed", "claimed"}:
        return False
    if before.get("weekly_completed") is not None or after.get("weekly_completed") is not None:
        return difference(before, after, "weekly_completed") == 1
    return True


def _target_changed(action, before, after):
    op = action["operation"]
    if op == "claim_task":
        quest = action["quest_id"]
        old = _unique(before.get("quests"), id=quest)
        new = _unique(after.get("quests"), id=quest)
        return old.get("state") == "claimable" and (
            new.get("state") == "claimed" or quest in (after.get("claimed_quests") or ())
            or (not new and _quest_replaced(quest, before, after))
        )
    if op == "claim_level":
        return action["level"] not in before["claimed_levels"] and action["level"] in after["claimed_levels"]
    if op == "unlock_recipe":
        item, rid = action.get("item_id"), action["recipe_id"]
        if item and "formulas" in before and "formulas" in after:
            from .catalog import load_catalog
            catalog = load_catalog()
            books = [(r.get("blueprint") or {}).get("item_id") for k, r in catalog["recipes"].items() if int(k) == rid]
            books += [(r.get("blueprint") or {}).get("item_id") for r in catalog["train"].values() if r["recipe_id"] == rid]
            return item in books and item not in before["formulas"] and item in after["formulas"]
        return rid not in before["unlocked_recipes"] and rid in after["unlocked_recipes"]
    if op in {"work_area", "living_area", "new_workshop", "new_dormitory"}:
        from .areas import changed
        return changed(action, before, after)
    if op in {"medical", "resolve_event"}:
        from .incidents import confirmed
        return confirmed(action, before, after)
    if op == "expand":
        return difference(before, after, action["kind"] + "_limit") == action["quantity"]
    if op == "fleet":
        return before.get("fleet_count") == action["target_level"] - 1 and after.get("fleet_count") == action["target_level"]
    if op == "upgrade_train":
        return (before["train_level"] + 1 == after["train_level"] == action["target_level"]
                and (before.get("sewing_id") is None or after.get("sewing_id") == action.get("machine_id"))
                and train_material_cost(action, before, after) is not None)
    if op == "top_up":
        return difference(before, after, "balance") == action["quantity"] == action["cost"]["coins"]
    if op in {"staff_raw", "prepay_raw"}:
        key = str(action["room_id"])
        old, new = before["rooms"][key], after["rooms"][key]
        if op == "staff_raw":
            return (old["workers"] == 0 and new["workers"] == 1
                    and [str(n) for n in new["worker_ids"]] == [action["uid"]])
        return (difference(before["prepaid"], after["prepaid"], key) == action["amount"] == action["cost"]["coins"]
                and old["workers"] == new["workers"] == action["workers"])
    if op in {"upgrade", "maintain_raw", "collect_raw"}:
        room = str(action["room_id"])
        old, new = before["rooms"][room], after["rooms"][room]
        if op == "collect_raw":
            return collectable(old) - collectable(new) == sum(action["outputs"].values()) > 0
        if op == "maintain_raw":
            amount = difference(before["prepaid"], after["prepaid"], room)
            if action["amount"] == 0:
                return (not old.get("start_ts") and new.get("start_ts", 0) >= before["now"]
                        and new["recipe_id"] == action["recipe_id"] and new["workers"] == action["workers"])
            return (amount == action["amount"] == action["cost"]["coins"]
                    and new["recipe_id"] == action["recipe_id"] and new["workers"] == action["workers"])
    elif op == "upgrade_machine":
        target = {"row": action["row"], "column": action["column"]}
        old = _unique(_workshop(before, action), **target)
        new = _unique(_workshop(after, action), **target)
    elif op == "collect_products":
        # A different slot can mature while the receipt is in flight. Compare
        # the original piles by position, never the workshop's aggregate delta.
        def positions(snapshot):
            slots = _workshop(snapshot, action)
            by_position = {(slot["row"], slot["column"]): slot for slot in slots}
            return by_position if len(by_position) == len(slots) else {}

        old, new = positions(before), positions(after)
        if not old or old.keys() != new.keys():
            return False
        total = 0
        for point, slot in old.items():
            count = collectable(slot)
            if count is None:
                if slot.get("state") == "event" and "collectable" not in slot:
                    continue
                return False
            if count:
                emptied = new[point]
                if (collectable(emptied) != 0 or emptied.get("state") not in (None, "empty", "idle")
                        or emptied.get("uid") not in (None, "", slot.get("uid"))):
                    return False
                total += count
        return total == sum(action["outputs"].values()) > 0
    elif op == "staff":
        target = {"row": action["row"], "column": action["column"]}
        old = _unique(_workshop(before, action), **target)
        new = _unique(_workshop(after, action), **target)
        uid = str(action["uid"])

        def occupants(snapshot):
            return sum(str(slot.get("uid")) == uid for room in snapshot["workshops"]
                       for slot in room.get("slots") or ())

        return (old["uid"] in ("", None) and str(new["uid"]) == uid and bool(uid)
                and occupants(before) == 0 and occupants(after) == 1)
    elif op == "capture":
        old = {str(row["uid"]) for row in before["candidates"]}
        new = {str(row["uid"]) for row in after["candidates"]}
        return (before["waiting_count"] == len(old) and after["waiting_count"] == len(new)
                and old <= new and 0 <= len(new - old) <= action["warrants"]
                and difference(before, after, "sweeps_used") == action["sweeps"] == 1
                and before["sweeps_limit"] == after["sweeps_limit"] >= after["sweeps_used"]
                and before.get("population") == after.get("population"))
    elif op == "admit":
        uids = set(action["uids"])
        previous = {str(row["uid"]) for row in before["people"]}
        current = {str(row["uid"]) for row in after["people"]}
        waiting = {str(row["uid"]) for row in before["candidates"]}
        remaining = {str(row["uid"]) for row in after["candidates"]}
        return (len(uids) == action["count"] and uids == current - previous == waiting - remaining
                and difference(before, after, "population") == difference(after, before, "waiting_count")
                == action["count"])
    elif op == "weekly_bonus":
        return before.get("weekly_bonus_claimable") is True and after.get("weekly_bonus_claimable") is False
    elif op == "deliver":
        return _normal_delivered(action, before, after)
    elif op in {"weekly_accept", "weekly_deliver", "weekly_claim"}:
        key = "weekly"
        order_id = action["order_id"]
        old = _unique(before[key], id=order_id, index=action["index"])
        new = _unique(after[key], id=order_id)
        if not old or (old.get("uid") and new and old["uid"] != new.get("uid")):
            return False
        if op == "weekly_accept":
            return (old["state"] == "unaccepted" and new["state"] == "accepted"
                    and old["progress"] == new["progress"] == 0)
        if op == "weekly_claim":
            return (not before.get("weekly_tail_combined") and old["state"] == "claimable"
                    and old["progress"] == old["total"] and new["state"] == "claimed")
        return _weekly_delivered(action, before, after, old, new)
    elif op in {"procurement_start", "procurement_claim"}:
        target = {"id": action["order_id"], "uid": action["uid"]}
        old, new = (_unique(state["procurement"], **target) for state in (before, after))
        if op == "procurement_start":
            return old["state"] == "available" and new["finish_at"] > after["now"]
        return (old["state"] in {"ready", "claimable"} and (new.get("state") == "claimed"
                or not new and all(r.get("uid") != action["uid"] for r in after["procurement"])))
    elif op in {"deposit", "withdraw", "station_load", "buy", "sell"}:
        goods = {str(action["goods_id"]): action["quantity"]}
        changes, _ = action_stock(before, after)
        if op == "station_load" and not (
                before["city_id"] == after["city_id"] == action["station_id"]
                and action["source"] == f"station_{action['station_id']}" and action["destination"] == "train"):
            return False
        for field, sign in (("source", -1), ("destination", 1)):
            if action.get(field) and changes.get((action[field], str(action["goods_id"]))) != sign * action["quantity"]:
                return False
        return ((op == "buy" or action.get("inputs") == goods)
                and (op == "sell" or action.get("outputs") == goods))
    elif op == "manufacture":
        return _manufactured(action, before, after)
    elif op in {"transfer", "dispatch", "receive"}:
        target = {"route_id": action["route_id"]}
        if op != "transfer":
            target["uid"] = action["uid"]
        if op != "receive":
            target["fleet_uid"] = action["fleet_uid"]
        old, new = (_unique(s["transfers"], **target) for s in (before, after))
        if op == "receive":
            return (old["state"] == "claimable" and new["state"] == "claimed"
                    and old["destination"] == action["destination"] and old["quantity"] == action["quantity"])
        if op == "transfer":
            if any(r.get("fleet_uid") == action["fleet_uid"] for r in before["transfers"]):
                return False
            if (new.get("state") != "moving" or new.get("start_ts", before["now"]) < before["now"]
                    or new.get("return_at", new["finish_at"]) < new["finish_at"]):
                return False
        return (not old and new["finish_at"] > after["now"] and new["destination"] == action["destination"]
                and new["goods_id"] == action["goods_id"] and new["quantity"] == action["quantity"])
    elif op == "travel":
        from .supply import city_name
        return (city_name(before["city"]) == city_name(action["origin"])
                and city_name(before["city"]) != city_name(after["city"]) == city_name(action["city"])
                and after.get("arrived") == 2 and after.get("station_status") == -1
                and not after.get("map_open") and not after.get("traveling"))
    else:
        # A timer, a sweep result or a roster can require more evidence than a
        # single post-crash scan provides. Keep these operations for review.
        return False
    target = action["target_level"]
    building = (new["level"] == old["level"] and old.get("finish_at") == 0
                and (new.get("finish_at") or 0) > after["now"])
    return (old["level"] == target - 1 and (old.get("finish_at") or 0) <= before["now"]
            and new.get("target_level", target) == target and (new["level"] == target or building))


def recover_receipt(pending: dict, after: dict) -> dict | None:
    """Reconstruct only a fully evidenced positive receipt, never a rejection."""
    try:
        return _recover(pending, after)
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        # Missing fields, especially while switching pages or after a game
        # update, are absence of proof. Do not clear the pending reservation.
        return None


def _recover(pending, after):
    before = pending["before"]
    action = pending["action"]
    if (pending["state"] != "possibly_sent" or before.get("account_key") != after.get("account_key")
            or not before.get("version") or before["version"] != after.get("version")
            or before.get("catalog_version", before["version"]) != after.get("catalog_version", after["version"])
            or periods(before) != periods(after) or periods(before)[0] is None
            or (difference(before, after, "now") or 0) <= 0):
        return None
    op = action["operation"]
    cost, reward = action.get("cost") or {}, action.get("reward") or {}
    if op in {"claim_task", "claim_level", "deliver", "weekly_deliver", "weekly_claim", "weekly_bonus", "sell"}:
        if not reward:
            return None
    receipt = {"operation": op, "status": "completed", "success": True, "recovered": True}
    changes, arrivals = action_stock(before, after)
    if arrivals:
        receipt["arrivals"] = arrivals
    inputs, outputs = stock_totals(changes)
    if op in {"weekly_deliver", "deliver"}:
        if not delivery_stock_matches(action, before, changes) or not reward.get("coins"):
            return None
        receipt["input_warehouses"] = {wh: -n for (wh, _), n in changes.items()}
    destination = {"collect_products": "product", "collect_raw": "raw", "buy": "train",
                   "manufacture": before.get("train_output")}.get(op)
    if op == "procurement_claim":
        card = _unique(before["procurement"], id=action["order_id"], uid=action["uid"])
        destination = card.get("warehouse") or before.get("procurement_output")
    if destination and any(wh != destination and n > 0 for (wh, _), n in changes.items()):
        return None
    allowed = (before.get("input_warehouses") or {}).get(op)
    if op == "sell":
        allowed = ["train"]
    if allowed is not None and any(wh not in allowed and n < 0 for (wh, _), n in changes.items()):
        return None
    if action.get("source") and any(wh != action["source"] and n < 0 for (wh, _), n in changes.items()):
        return None
    if op == "weekly_deliver":
        row = _unique(before["weekly"], id=action["order_id"], index=action["index"])
        end = row["progress"] + row["batch"]
        receipt["weekly_progress"] = {"before": row["progress"], "after": end, "total": row["total"]}
        if before.get("weekly_tail_combined") is True and end == row["total"]:
            from .catalog import load_catalog

            data = load_catalog()
            config = data["weekly"][str(row["id"])]
            if (data["version"] != before["version"] or row["batch"] != config["batch"]
                    or row["total"] != config["total"] or action["goods_id"] != config["goods_id"]):
                return None
            combined = {k: config[k] + config["tail"][k] for k in ("coins", "tickets", "xp")}
            if not any(all(reward.get(k, 0) == r[k] for k in combined) for r in (combined, config)):
                return None
            reward = {**reward, **combined}
            receipt["weekly_tail"] = dict(config["tail"])
    items = reward.get("items") or {}
    for item, amount in items.items():
        if item == "11400265" or outputs.get(item) == amount:
            continue  # Accounted for as warrants or in the warehouse.
        measured = difference(before.get("items") or {}, after.get("items") or {}, item)
        if measured is not None:
            if measured != amount:
                return None
        else:
            # An independently proven claim need not be replayed for an unseen
            # bonus. Never invent an inventory credit for the unseen item.
            receipt.setdefault("unverified_items", []).append(item)
    observed = False
    for key in ("coins", "tickets", "fatigue", "warrants", "clarity"):
        spent, earned = cost.get(key, 0), reward.get(key, 0)
        if key == "warrants" and "11400265" in items:
            earned = items["11400265"]
        if type(spent) is not int or type(earned) is not int or min(spent, earned) < 0:
            return None
        expected = spent if key == "fatigue" else earned - spent
        delta = difference(before, after, key)
        if op == "capture" and key == "coins" and delta is not None and delta >= 0:
            receipt.update(coins_earned=delta, coins_spent=0)
            continue
        if op == "capture" and key == "clarity" and delta is not None and spent:
            if not 0 < -delta <= spent or spent + delta > (after["now"] - before["now"] + 359) // 360:
                return None
            receipt.update(clarity_spent=spent, clarity_earned=spent + delta)
            observed = True
            continue
        if op == "travel" and key == "coins":
            from .market import travel_limit
            limit = travel_limit(before)
            # A trip in progress on the first deployment reserved only its
            # departure fee. Reconcile observed station debits separately.
            if limit is None:
                limit = before.get("refuel_cost", 0) + before.get("fuel_limit", 0) * 500
            if delta is None or not 0 <= -delta <= limit or -delta < before.get("refuel_cost", 0):
                return None
            receipt["coins_spent"] = -delta
            receipt["arrival_debit"] = -delta - before.get("refuel_cost", 0)
            observed = True
            continue
        if op == "travel" and key == "fatigue" and delta is not None and spent:
            # Energy is charged at the end of the trip. Recovery during transit
            # may reduce the displayed delta, never the authorized gross cost.
            elapsed = after["now"] - before["now"]
            # Map estimates round a partial 1,000-unit segment up. Settlement
            # can be one unit lower on that segment, even with an empty gauge.
            dist = before.get("travel_distance")
            partial = (type(dist) in (int, float) and dist > 10000
                       and dist % 1000 != 0 and before.get("travel_fatigue") == spent)
            charged = max(delta, spent - int(partial))
            if not 0 < delta <= spent or charged - delta > (elapsed + 359) // 360:
                return None
            receipt["fatigue_reserved"] = spent
            receipt["fatigue_recovered"] = charged - delta
            receipt["fatigue_spent"] = charged
            observed = True
            continue
        if not expected and delta is not None and (
                (key == "fatigue" and delta < 0) or (key == "clarity" and delta > 0)):
            # An idle resource can recover between two reads. Never increase
            # this visit's budget on the strength of passive recovery.
            if abs(delta) > (after["now"] - before["now"] + 359) // 360:
                return None
            continue
        if delta != expected and (expected or delta is not None):
            return None
        if spent or earned:
            observed = True
            receipt[key + "_spent"] = spent
            if earned:
                receipt[key + "_earned"] = earned
    if reward.get("xp"):
        delta = xp_change(before, after)
        capped = before.get("level_cap") and after.get("level") == before["level_cap"]
        if delta != reward["xp"] and not (capped and observed and delta is not None and 0 <= delta < reward["xp"]):
            return None
        observed = observed or not capped
    expected = action.get("outputs") or {}
    if op in {"claim_task", "claim_level"} and outputs and not expected:
        expected = {gid: items.get(gid) for gid in outputs}
    if op == "travel" and outputs:
        if inputs or any(wh != "train" for wh, _ in changes):
            return None
        receipt["road_pickups"] = expected = outputs
    if op == "collect_products" and action.get("bonus_allowance"):
        if outputs.keys() != expected.keys() or any(
                not n <= outputs[k] <= n + action["bonus_allowance"].get(k, 0) for k, n in expected.items()):
            return None
        if any(wh != "product" for wh, _ in changes):
            return None
        expected = outputs
    if op == "manufacture" and outputs.keys() == expected.keys():
        if any(outputs[gid] < n for gid, n in expected.items()):
            return None
        expected = outputs
    if inputs != (action.get("inputs") or {}) or outputs != expected:
        return None
    if not (observed or inputs or outputs or op in {
            "weekly_accept", "staff", "admit", "maintain_raw", "staff_raw", "medical", "resolve_event"}):
        return None
    changed = _schedule_changed(pending, after) if op == "schedule" else _target_changed(action, before, after)
    if not changed:
        return None
    if op == "capture":
        receipt["captured"] = after["waiting_count"] - before["waiting_count"]
    if op == "transfer":
        fleet = _unique(after.get("transfers"), fleet_uid=action["fleet_uid"])
        receipt.update(finish_at=fleet["finish_at"], return_at=fleet.get("return_at"), journey_uid=fleet.get("uid"))
    if op in {"upgrade", "upgrade_machine"}:
        target = (after["rooms"][str(action["room_id"])] if op == "upgrade"
                  else _unique(_workshop(after, action), row=action["row"], column=action["column"]))
        # Some rooms grant the displayed level and task credit on
        # submission while the production lock is still counting down.
        if (target.get("finish_at") or 0) > after["now"]:
            receipt.update(status="building", finish_at=target["finish_at"])
    receipt.update(inputs=inputs, outputs=outputs)
    return receipt
