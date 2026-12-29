"""Durable, per-character prison journal and inventory cost accounting.

All monetary amounts are integer coins. A lot with unknown cost keeps its
separately verified component in known_cost, but its total cost stays null.
Inputs leave a warehouse at FIFO cost. Integer remainders stay with the last
units, including when moving a partially consumed lot between warehouses.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
import re
from uuid import uuid4

from packages.aura_core.context.persistence.persistent_data_errors import PersistentDataError
from packages.aura_core.observability.logging.log_session import _FileLock

from .recovery import (
    action_stock, collectable, delivery_stock_matches, difference, normal_order_target,
    periods, recover_receipt, stock_totals, train_material_cost, xp_change,
)


SCHEMA_VERSION = 1
_ARCHIVE_SIZE = 128
_INVESTMENTS = {"upgrade", "upgrade_machine", "expand", "unlock_recipe", "upgrade_train", "unlock_line",
                "work_area", "living_area", "new_workshop", "new_dormitory", "fleet"}
_SALES = {"deliver", "weekly_deliver", "sell"}
_TRANSFERS = {"deposit", "withdraw", "station_load"}
_STARTS = {"procurement_start", "schedule", "dispatch", "transfer"}
_FINISHES = {"procurement_claim", "collect_products", "collect_raw", "receive"}
_CLAIMS = _FINISHES | {
    "claim_task", "claim_level", "weekly_claim", "weekly_bonus", "weekly_deliver", "deliver", "parole",
}
_CHARGES = ("cost_of_goods", "expenses", "daily_fees", "investments", "losses")
_FIELDS = (
    "income", "cost_of_goods", "losses", "expenses", "daily_fees", "investments",
    "wallet_delta", "funds_delta", "external_funds", "external_cost", "known_net",
    "realized_net", "xp_delta", "fatigue_used", "tickets_delta", "warrants_delta", "clarity_delta",
)


class LedgerError(RuntimeError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _amount(value) -> bool:
    return type(value) is int and value >= 0


def _check(condition: bool, reason: str = "prison_ledger_invalid") -> None:
    if not condition:
        raise LedgerError(reason)


def _zero() -> dict:
    return {**dict.fromkeys(_FIELDS, 0), "unverified_costs": []}


def _accumulate(total: dict, entry: dict) -> None:
    for key in _FIELDS:
        total[key] = None if None in (total[key], entry[key]) else total[key] + entry[key]
    for reason in entry["unverified_costs"]:
        if reason not in total["unverified_costs"]:
            total["unverified_costs"].append(reason)


def _blank(account: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION, "revision": 0, "account_key": account,
        "version": None, "catalog_version": None, "last_server_time": None,
        "day": None, "week": None, "observed": {}, "plan": {}, "commitments": [],
        "next_check_at": None, "pending_action": None, "last_action_id": None,
        "lots": [], "batches": {}, "entries": {}, "archives": {}, "totals": _zero(), "phases": {},
        "run": {}, "last_run": {}, "blocked_reason": None,
    }


def _cost(rows) -> tuple[int, bool]:
    rows = list(rows)
    return sum(row["known_cost"] for row in rows), all(row["cost"] is not None for row in rows)


def _value(known: int, verified: bool) -> dict:
    return {"known_cost": known, "cost": known if verified else None}


def _assets(state: dict) -> dict:
    known, verified = _cost([*state["lots"], *state["batches"].values()])
    return _value(known, verified)


def _phase(snapshot):
    if snapshot.get("phase") in {"leveling", "profit"}:
        return snapshot["phase"]
    if not _amount(snapshot.get("level")):
        return None
    cap = snapshot.get("level_cap")
    if not _amount(cap):
        from .catalog import load_catalog

        cap = len(load_catalog()["levels"])
    return "profit" if snapshot["level"] >= cap else "leveling"


def _lot(warehouse, goods, quantity, source, known=0, verified=False):
    return {"lot_id": uuid4().hex, "warehouse": warehouse, "goods_id": int(goods),
            "quantity": quantity, "source": source, **_value(known, verified)}


def _split(row: dict, count: int) -> dict:
    portion = row["known_cost"] * count // row["quantity"]
    verified = row["cost"] is not None
    row.update(quantity=row["quantity"] - count, **_value(row["known_cost"] - portion, verified))
    return {**row, "quantity": count, **_value(portion, verified)}


def _consume(lots: list, changes: dict) -> list:
    consumed = []
    for (warehouse, goods), quantity in changes.items():
        if quantity >= 0:
            continue
        remaining = -quantity
        for lot in lots:
            if lot["warehouse"] == warehouse and str(lot["goods_id"]) == goods:
                count = min(remaining, lot["quantity"])
                consumed.append(_split(lot, count))
                remaining -= count
                if not remaining:
                    break
        _check(not remaining, "prison_unreconciled_stock")
    lots[:] = [lot for lot in lots if lot["quantity"]]
    return consumed


def _move(lots: list, consumed: list, changes: dict, *, external: bool = False) -> list:
    """Keep the source lot across a relocation, even when a stack is split."""
    sources = deepcopy(consumed)
    imported = []
    for (warehouse, goods), quantity in changes.items():
        if quantity <= 0:
            continue
        for source in sources:
            if str(source["goods_id"]) != goods or not source["quantity"]:
                continue
            part = _split(source, min(quantity, source["quantity"]))
            part["warehouse"] = warehouse
            lots.append(part)
            quantity -= part["quantity"]
            if not quantity:
                break
        if quantity:
            _check(external, "prison_transfer_quantity_mismatch")
            imported.append(_lot(warehouse, goods, quantity, "external"))
    lots.extend(imported)
    exported = [lot for lot in sources if lot["quantity"]]
    _check(external or not exported, "prison_transfer_quantity_mismatch")
    return exported


def _align_stock(data: dict, snapshot: dict, entry: dict) -> None:
    # Compare only warehouses actually observed this time. Inventory arriving
    # from outside this workflow has no verified purchase price.
    prior = Counter()
    for lot in data["lots"]:
        prior[lot["warehouse"], str(lot["goods_id"])] += lot["quantity"]
    changes = {}
    for warehouse, stock in (snapshot.get("stock") or {}).items():
        if stock is None:
            continue
        for goods in sorted(stock.keys() | {g for w, g in prior if w == warehouse}):
            count = stock.get(goods, 0)
            if count is not None and count != prior[warehouse, goods]:
                changes[warehouse, goods] = count - prior[warehouse, goods]
    if not changes:
        return
    removed = _consume(data["lots"], changes)
    exported = _move(data["lots"], removed, changes, external=True)
    entry["external_stock"] = [[wh, goods, count] for (wh, goods), count in changes.items()]
    known, verified = _cost(exported)
    entry["external_cost"] = -known if verified else None
    if not verified:
        entry["unverified_costs"].append("external_stock_cost_unknown")


def _batch_key(action: dict) -> str:
    op = action["operation"]
    if op in {"schedule", "collect_products"}:
        return f"workshop:{action['workshop']}:{action.get('row', 0)}:{action.get('column', 0)}"
    if op in {"maintain_raw", "collect_raw"}:
        return "raw:" + str(action["room_id"])
    if op.startswith("procurement_"):
        return "procurement:" + str(action["uid"])
    return "transit:" + str(action["fleet_uid"] if op == "transfer" else action["uid"])


def _opening_raw_batches(data, snapshot):
    """Recognize historical raw charges only with both ends of the statement."""
    for room, row in (snapshot.get("rooms") or {}).items():
        remaining = (snapshot.get("prepaid") or {}).get(room)
        initial, cost = row.get("initial_gold"), row.get("cost")
        if not collectable(row) or not all(_amount(v) for v in (remaining, initial, cost)):
            continue
        if not cost or initial - remaining != cost:
            continue
        data["batches"]["raw:" + str(room)] = {
            "kind": "work", "source": "prepaid_statement", "inputs": [], "finish_at": None,
            "expected_outputs": {}, "initial_gold": initial, "remaining": remaining, **_value(cost, True),
        }


def _unknown_work(data):
    snapshot = data["observed"]
    for room, row in (snapshot.get("rooms") or {}).items():
        if collectable(row) and f"raw:{room}" not in data["batches"]:
            return True
    for shop in snapshot.get("workshops") or ():
        for slot in shop.get("slots") or ():
            key = f"workshop:{shop.get('index')}:{slot.get('row')}:{slot.get('column')}"
            if (collectable(slot) or slot.get("state") in ("ready", "running")) and key not in data["batches"]:
                return True
    for row in snapshot.get("procurement") or ():
        if (row.get("state") in ("ready", "working", "running", "claimable")
                and f"procurement:{row.get('uid')}" not in data["batches"]):
            return True
    return False


def _start_batch(data, action, entry, inputs, paid, verified):
    key = _batch_key(action)
    _check(key not in data["batches"], "prison_batch_already_exists")
    data["batches"][key] = {
        "source": entry["action_id"], "kind": "transit" if key.startswith("transit:") else "work",
        "inputs": inputs, "expected_outputs": deepcopy(action.get("expected_outputs") or {}),
        "finish_at": entry["receipt"].get("finish_at") or action.get("finish_at"),
        **_value(paid, verified),
    }
    if action["operation"] in {"transfer", "dispatch"}:
        data["batches"][key].update({k: action.get(k) for k in ("route_id", "fleet_uid", "destination")})
        data["batches"][key]["auto_arrival"] = action["operation"] == "transfer"
        data["batches"][key]["return_at"] = entry["receipt"].get("return_at")
        data["batches"][key]["journey_uid"] = entry["receipt"].get("journey_uid")
    entry["batch_started"] = key


def _arrivals(data, arrivals, entry):
    """Unload a matched fleet even if the user is claiming a task at that moment."""
    for fleet, row in arrivals.items():
        key = "transit:" + str(fleet)
        batch = data["batches"].get(key)
        goods = {row["goods_id"]: row["quantity"]}
        change = {(row["destination"], row["goods_id"]): row["quantity"]}
        if (batch and batch.get("auto_arrival") and batch.get("route_id") == row["route_id"]
                and batch.get("destination") == row["destination"] and batch.get("expected_outputs") == goods
                and batch.get("journey_uid") in (None, row["uid"])):
            _put_outputs(data, change, entry, batch["known_cost"], batch["cost"] is not None)
            entry.setdefault("arrivals", {})[key] = batch["source"]
            del data["batches"][key]
        else:
            _put_outputs(data, change, entry, 0, False)
            entry.setdefault("arrivals", {})[key] = "unverified"


def _collect_workshop(data, action, before, after, entry, changes):
    """A collect-all can complete unrelated recipes at very different costs."""
    workshop = action["workshop"]

    def counts(snapshot):
        return {(slot["row"], slot["column"]): collectable(slot)
                for room in snapshot.get("workshops") or () if room["index"] == workshop
                for slot in room.get("slots") or ()}

    old, new = counts(before), counts(after)
    available = {key: count for key, count in changes.items() if count > 0}
    _check(available, "prison_output_unverified")
    closed = entry["batches_closed"] = []
    # Only the aggregate bonus by product is observable. Pool matching
    # batches in that case instead of assigning all bonus output to one slot.
    pooled = {gid: [] for gid, maximum in action.get("bonus_allowance", {}).items()
              if maximum and entry["outputs"].get(gid, 0) > action["outputs"][gid]}
    for point, count in old.items():
        if not count or new.get(point) != 0:
            continue
        key = f"workshop:{workshop}:{point[0]}:{point[1]}"
        batch = data["batches"].pop(key, None)
        if batch is None:
            continue
        closed.append(key)
        expected = batch["expected_outputs"] or entry["outputs"]
        _check(len(expected) == 1, "prison_batch_goods_unknown")
        goods = next(iter(expected))
        if goods in pooled:
            pooled[goods].append((batch, count))
            continue
        allocation = {}
        for where, amount in available.items():
            if where[1] == goods and count and amount:
                take = min(amount, count)
                allocation[where] = take
                available[where] -= take
                count -= take
        _check(count == 0, "prison_batch_quantity_mismatch")
        _put_outputs(data, allocation, entry, batch["known_cost"], batch["cost"] is not None)
    for goods, group in pooled.items():
        if not group:
            continue
        allocation = {where: amount for where, amount in available.items() if where[1] == goods}
        verified_base = sum(count for _, count in group) == action["outputs"][goods]
        cost, complete = _cost(batch for batch, _ in group)
        _put_outputs(data, allocation, entry, cost, complete and verified_base)
        for where in allocation:
            available[where] = 0
    if not closed and _batch_key(action) in data["batches"]:
        key = _batch_key(action)
        batch = data["batches"].pop(key)
        closed.append(key)
        _put_outputs(data, available, entry, batch["known_cost"], batch["cost"] is not None)
    elif any(available.values()):
        # Existing ready slots without a recorded start have no cost basis.
        _put_outputs(data, available, entry, 0, False)


def _put_outputs(data, changes, entry, cost, verified):
    # A batch's actual yield, including any bonus pieces, shares its total
    # cost. Allocate by count and conserve the exact integer remainder.
    remaining = sum(count for count in changes.values() if count > 0)
    _check(remaining > 0, "prison_output_unverified")
    for (warehouse, goods), count in changes.items():
        if count <= 0:
            continue
        part = cost * count // remaining
        lot = _lot(warehouse, goods, count, entry["action_id"], part, verified)
        data["lots"].append(lot)
        entry.setdefault("produced", []).append(lot["lot_id"])
        remaining -= count
        cost -= part


def _funds(snapshot):
    prepaid = snapshot.get("prepaid")
    if not isinstance(prepaid, dict):
        return None
    values = [snapshot.get("coins"), snapshot.get("balance"), snapshot.get("refundable", 0), *prepaid.values()]
    return sum(values) if all(_amount(v) for v in values) else None


def _funds_change(before, after):
    a, b = _funds(before), _funds(after)
    if a is None or b is None or before["prepaid"].keys() != after["prepaid"].keys():
        return None
    if ("refundable" in before) != ("refundable" in after):
        return None
    return b - a


def _record_fees(data, before, after, entry, action, paid):
    """Transfers between cash and reserves do not themselves reduce profit."""
    op = action.get("operation")
    wallet, balance = entry["wallet_delta"], difference(before, after, "balance")
    if op == "top_up":
        _check(balance == paid == action["quantity"], "prison_top_up_unverified")
    old = before.get("prepaid") or {}
    new = after.get("prepaid") or {}
    top_ups = difference(before, after, "refundable") or 0
    if top_ups:
        entry["refundable_transfer"] = top_ups
    for room in sorted(old.keys() & new.keys()):
        change = difference(old, new, room)
        if change is None:
            continue
        key = "raw:" + str(room)
        if op == "maintain_raw" and room == str(action["room_id"]):
            _check(change <= paid, "prison_prepaid_unverified")
            change -= paid
        if not change:
            continue
        if change > 0 or (not op and wallet == -change and not balance):
            # An observed top-up or refund remains a balance-sheet movement.
            top_ups += change
            entry.setdefault("prepaid_transfers", {})[room] = change
            continue
        batch = data["batches"].get(key)
        if batch is None:
            # A pre-existing workshop can have expenditures before our first
            # observation. Track the increment, never assume zero initial cost.
            previous = (before.get("rooms") or {}).get(room, {})
            current = (after.get("rooms") or {}).get(room, {})
            clean_start = (collectable(previous) == 0 and bool(collectable(current))
                           and previous.get("recipe_id") and previous["recipe_id"] == current.get("recipe_id"))
            batch = {"source": "external", "kind": "work", "inputs": [],
                     "expected_outputs": {}, "finish_at": None, **_value(0, bool(clean_start))}
            data["batches"][key] = batch
        batch.update(_value(batch["known_cost"] - change, batch["cost"] is not None))
        entry.setdefault("production_fees", {})[room] = -change

    start, end = periods(before)[0], periods(after)[0]
    # Admission debits arrive with the next overview refresh, independently
    # of the 05:00 cutover. A roster delta alone does not spend money.
    if op == "admit":
        expected = action.get("daily_fee")
        if (_amount(expected) and expected > 0 and difference(before, after, "daily_cost") == expected
                and difference(before, after, "population") == action.get("count")):
            data.setdefault("admission_dues", []).append({
                "action_id": entry["action_id"], "amount": expected, "day": end,
            })
    charges = data.get("admission_dues", [])
    daily = before.get("daily_cost")
    due = data.get("unsettled_daily_fees", 0)
    if (_amount(daily) and daily == after.get("daily_cost") and start is not None
            and end is not None and end > start):
        due += daily * (end - start)
    # Several admissions can be confirmed before the overview settles one
    # or more of them. Match an exact chronological prefix. A simultaneous
    # refill can increase the guarantee even though a fee was charged.
    if balance is not None and (due or charges) and op != "top_up":
        possible = {-balance}
        if not op and wallet is not None and wallet + top_ups < 0:
            possible.add(-balance - wallet - top_ups)
        portion = 0
        for i in range(len(charges) + 1):
            combined = portion + due
            if combined > 0 and combined in possible:
                entry["daily_fees"] = combined
                due = 0
            elif portion > 0 and portion in possible:
                entry["daily_fees"] = portion
            else:
                if i < len(charges):
                    portion += charges[i]["amount"]
                continue
            if i:
                entry["admissions_charged"] = [r["action_id"] for r in charges[:i]]
                data["admission_dues"] = charges[i:]
            break
    if due or "unsettled_daily_fees" in data:
        data["unsettled_daily_fees"] = due
    if due and balance is None:
        entry["daily_fees"] = None
        entry["unverified_costs"].append("daily_fees_unverified")
        entry["realized_net"] = None
    if op:
        return
    if balance is not None and balance + entry["daily_fees"]:
        transfer = balance + entry["daily_fees"]
        if wallet is None or wallet + top_ups != -transfer:
            entry["unverified_costs"].append("guarantee_change_unverified")
            entry["realized_net"] = None
        else:
            entry["guarantee_transfer"] = transfer
            top_ups += transfer
    if wallet is not None:
        entry["external_funds"] = wallet + top_ups
    else:
        entry["external_funds"] = None


def _post_action(data, before, after, action, entry):
    receipt = entry["receipt"]
    op = action["operation"]
    wallet = entry["wallet_delta"]
    paid = receipt.get("coins_spent")
    earned = receipt.get("coins_earned")
    for amount in (paid, earned):
        _check(amount is None or _amount(amount), "prison_invalid_receipt")
    if wallet is not None:
        if paid is None:
            paid = max(-wallet, 0) if earned is None else earned - wallet
        earned = wallet + paid if earned is None else earned
        _check(min(paid, earned) >= 0 and earned - paid == wallet, "prison_wallet_mismatch")
    else:
        if paid is None and (action.get("cost") or {}).get("coins") != 0:
            raise LedgerError("prison_payment_unverified")
        if earned is None and (op in _SALES or (action.get("reward") or {}).get("coins")):
            raise LedgerError("prison_income_unverified")
        paid, earned = paid or 0, earned or 0
    budget = (action.get("cost") or {}).get("coins")
    if budget is not None:
        # Older journeys only reserved a departure fee. The arrival debit
        # is an observed expense and must not be hidden from the ledger.
        if op == "travel" and "fuel_unit" not in before and receipt.get("recovered"):
            _check(receipt.get("arrival_debit", 0) <= before.get("fuel_limit", 0) * 500, "prison_coins_over_budget")
            budget += receipt.get("arrival_debit", 0)
        _check(_amount(budget) and paid <= budget, "prison_coins_over_budget")
        if op in _INVESTMENTS | {"top_up", "maintain_raw", "prepay_raw", "buy", "transfer", "dispatch"}:
            _check(paid == budget, "prison_payment_unverified")
    reward = (action.get("reward") or {}).get("coins")
    if reward:
        _check(earned == reward or (op in _CLAIMS and earned > reward and receipt.get("coins_earned") == earned),
               "prison_income_unverified")
    if earned:
        _check(reward == earned or receipt.get("coins_earned") == earned, "prison_income_unverified")
        if earned > (reward or 0):
            entry.setdefault("additional_rewards", {})["coins"] = earned - (reward or 0)
    entry.update(income=earned, paid=paid)
    changes, arrivals = action_stock(before, after)
    _arrivals(data, arrivals, entry)
    if changes:
        entry["stock_changes"] = [[wh, gid, n] for (wh, gid), n in changes.items()]
    inputs, outputs = stock_totals(changes)
    for key, measured in (("inputs", inputs), ("outputs", outputs)):
        if receipt.get(key) is not None:
            _check(receipt[key] == measured, "prison_stock_receipt_mismatch")
        planned = action.get(key) or {}
        if key == "inputs" and not planned:
            _check(not measured, "prison_unexpected_inputs")
        if key == "inputs" or op not in _FINISHES | {"manufacture"}:
            _check(not planned or planned == measured, "prison_stock_mismatch")
        elif planned:
            _check(all(measured.get(goods, 0) >= qty for goods, qty in planned.items()),
                   "prison_stock_mismatch")
    if op in _SALES | _STARTS:
        _check(bool(inputs), "prison_inputs_unverified")
    if op == "collect_products" and action.get("bonus_allowance"):
        _check(outputs.keys() == action["outputs"].keys() and all(
            n <= outputs[gid] <= n + action["bonus_allowance"].get(gid, 0) for gid, n in action["outputs"].items()
        ), "prison_product_bonus_unverified")
    if op in _SALES:
        _check(earned > 0 and not outputs, "prison_income_unverified")
    if op in {"deliver", "weekly_deliver"}:
        _check(delivery_stock_matches(action, before, changes), "prison_delivery_warehouses_mismatch")
    if op in _TRANSFERS:
        _check(bool(inputs) and inputs == outputs, "prison_transfer_quantity_mismatch")
    if op in _TRANSFERS | {"transfer", "dispatch", "receive"}:
        for side, quantities, sign in (("source", inputs, -1), ("destination", outputs, 1)):
            if action.get(side):
                _check(all(changes.get((action[side], gid)) == sign * n for gid, n in quantities.items()),
                       "prison_transfer_source_mismatch")
    consumed = _consume(data["lots"], changes)
    entry.update(consumed=consumed, outputs=outputs)
    known, verified = _cost(consumed)
    if op == "maintain_raw":
        room = str(action["room_id"])
        _check(difference(before.get("prepaid") or {}, after.get("prepaid") or {}, room) is not None,
               "prison_prepaid_unverified")
        if _batch_key(action) not in data["batches"]:
            old = (before.get("rooms") or {}).get(room, {})
            _start_batch(data, action, entry, [], 0, collectable(old) == 0)
    _record_fees(data, before, after, entry, action, paid)
    if op in _TRANSFERS:
        _move(data["lots"], consumed, changes)
        entry["expenses"] = paid
    elif op in _STARTS:
        _check(not outputs, "prison_unexpected_outputs")
        _start_batch(data, action, entry, consumed, known + paid, verified)
    elif op == "collect_products":
        _check(not consumed, "prison_unexpected_inputs")
        _collect_workshop(data, action, before, after, entry, changes)
        entry["expenses"] = paid
    elif op == "travel":
        _check(not consumed and all(wh == "train" for wh, _ in changes)
               and outputs == receipt.get("road_pickups", {}), "prison_travel_cargo_mismatch")
        if outputs:
            # An interrupted journey proves the gain, not necessarily that its cost was zero.
            for key, n in changes.items():
                # A new stack needs a zero post-trip basis. For an existing
                # stack both observations must agree with a zero-cost addition.
                wh, gid = key
                initial = before["stock"][wh].get(gid, 0)
                initial_price = (before.get("train_basis") or {}).get(gid) if initial else 0
                final_price = (after.get("train_basis") or {}).get(gid)
                free = (_amount(final_price) and _amount(initial_price)
                        and abs(initial * initial_price - final_price * (initial + n)) < initial + n)
                entry.setdefault("pickup_basis", {})[gid] = {
                    "before": initial_price, "after": final_price, "quantity_before": initial, "verified_free": free,
                }
                _put_outputs(data, {key: n}, entry, 0, free)
        entry["expenses"] = paid
    elif op in _FINISHES | {"buy", "manufacture"}:
        if op in _FINISHES:
            key = _batch_key(action)
            batch = data["batches"].pop(key, None)
            entry["batches_closed"] = [key] if batch else []
            if batch:
                expected = batch["expected_outputs"]
                _check(not expected or set(expected) == set(outputs), "prison_batch_goods_mismatch")
                if op == "receive":
                    _check(expected == outputs and action.get("route_id") == batch.get("route_id")
                           and action.get("destination") == batch.get("destination"),
                           "prison_transfer_receipt_mismatch")
                known += batch["known_cost"]
            verified = verified and batch is not None and batch["cost"] is not None
            if op == "collect_raw":
                room = str(action["room_id"])
                # Every raw cycle has a positive production charge. An
                # unchanged or unreadable prepayment cannot establish free stock.
                verified = (verified and batch["known_cost"] > 0
                            and _amount((after.get("prepaid") or {}).get(room)))
                if not verified:
                    entry["unverified_costs"].append("raw_production_cost_unknown")
        _put_outputs(data, changes, entry, known + paid, verified)
    else:
        if outputs:
            _check(op in {"claim_task", "claim_level", "weekly_claim"}, "prison_unexpected_outputs")
            expected = (action.get("reward") or {}).get("items") or action.get("outputs") or {}
            _check(all(expected.get(gid) == n for gid, n in outputs.items()), "prison_reward_item_mismatch")
            _put_outputs(data, changes, entry, 0, True)
        category = "investments" if op in _INVESTMENTS else "expenses"
        if op not in {"top_up", "maintain_raw", "prepay_raw"}:
            entry[category] = paid
        if op == "upgrade_train":
            value = train_material_cost(action, before, after)
            _check(value is not None and not consumed, "prison_equipment_materials_unverified")
            # Equipment parts come from the separate character item bag.
            # Record the outside cost basis and consume it exactly once.
            entry["materials"] = deepcopy(action["materials"])
            entry["external_cost"] = value
            entry["investments"] += value
        if consumed:
            if op in _SALES:
                category = "cost_of_goods"
            elif op == "loss":
                category = "losses"
            entry[category] += known
            if not verified:
                entry["known_" + category] = entry[category]
                entry[category] = None
                entry["realized_net"] = None
                entry["unverified_costs"].append("consumed_stock_cost_unknown")


def _resource_changes(entry, action, receipt):
    for resource in ("tickets", "warrants", "clarity"):
        used = receipt.get(resource + "_spent")
        earned = receipt.get(resource + "_earned")
        budget = (action.get("cost") or {}).get(resource)
        delta = entry[resource + "_delta"]
        reward = action.get("reward") or {}
        expected = reward.get(resource, 0)
        if resource == "warrants" and not expected:
            expected = (reward.get("items") or {}).get("11400265", 0)
        if used is not None:
            _check(_amount(used) and (budget is None or used <= budget), "prison_resource_over_budget")
        if earned is not None:
            _check(_amount(earned), "prison_resource_mismatch")
        if delta is None:
            # A planned reward cannot fill in a missing observation. An
            # independent actual receipt can still establish the change.
            if used is not None and earned is not None:
                entry[resource + "_delta"] = earned - used
            elif used and not expected:
                entry[resource + "_delta"] = -used
            continue
        if used is not None and earned is not None:
            _check(earned - used == delta, "prison_resource_mismatch")
        elif used is not None and delta != expected - used:
            credit = not used and delta > expected and (action["operation"] in _CLAIMS or resource == "clarity")
            _check(credit, "prison_resource_mismatch")
        if budget is not None:
            _check(-delta <= budget, "prison_resource_over_budget")
        if delta > expected and action["operation"] in _CLAIMS:
            entry.setdefault("additional_rewards", {})[resource] = delta - expected


def _evidence(action, snapshot):
    """Keep the target and balances after discarding a pending full snapshot."""
    keys = ("now", "version", "level", "xp", "coins", "balance", "tickets", "warrants", "clarity",
            "fatigue", "power_used", "population", "waiting_count", "city")
    result = {k: snapshot[k] for k in keys if k in snapshot}
    op = action["operation"]
    if "quest_id" in action:
        qid = action["quest_id"]
        result["quest"] = next((r for r in snapshot.get("quests") or () if r["id"] == qid), None)
        result["claimed"] = qid in (snapshot.get("claimed_quests") or ())
    if op == "claim_level" and "claimed_levels" in snapshot:
        result["claimed"] = action["level"] in snapshot["claimed_levels"]
    if op == "upgrade_train":
        result["train_level"] = snapshot.get("train_level")
        result["materials"] = {k: (snapshot.get("materials") or {}).get(k, 0) for k in action["materials"]}
    if "room_id" in action:
        key = str(action["room_id"])
        result["room"] = (snapshot.get("rooms") or {}).get(key)
        result["prepaid"] = (snapshot.get("prepaid") or {}).get(key)
    if op in {"work_area", "living_area", "new_workshop", "new_dormitory"}:
        from .areas import layout
        rooms = layout(snapshot, op in ("work_area", "new_workshop"))
        result["room_areas"] = sorted(rooms.get(action["room"], ()))
        result["beds"] = snapshot.get("beds")
    if op == "fleet":
        result["fleet_count"] = snapshot.get("fleet_count")
    if op == "transfer":
        result["transfer"] = [r for r in snapshot.get("transfers") or () if r.get("fleet_uid") == action["fleet_uid"]]
    if "workshop" in action:
        result["slots"] = [slot for shop in snapshot.get("workshops") or () if shop["index"] == action["workshop"]
                           for slot in shop.get("slots") or ()
                           if all(k not in action or slot.get(k) == action[k] for k in ("row", "column"))]
    if "order_id" in action:
        section = "orders" if op == "deliver" else "weekly" if op.startswith("weekly_") else "procurement"
        result["order"] = [r for r in snapshot.get(section) or () if r.get("id") == action["order_id"]]
        if op == "deliver":
            result["sidebar"] = [{k: row[k] for k in ("id", "index", "uid", "server_index", "refresh_ts")
                                  if k in row} for row in snapshot.get("orders") or ()]
        if op == "weekly_deliver":
            result["weekly_completed"] = snapshot.get("weekly_completed")
    if op in {"dispatch", "receive"}:
        result["transfer"] = [r for r in snapshot.get("transfers") or () if r.get("uid") == action["uid"]]
    return deepcopy(result)


def _post(data, before, after, action=None, action_id=None, receipt=None):
    action = action or {}
    receipt = receipt or {}
    run = data["run"]
    action_id = action_id or uuid4().hex
    opening = _assets(data)
    entry = {
        **_zero(), "run_id": run["run_id"], "action_id": action_id, "at": after.get("now"),
        "operation": action.get("operation", "observation"), "receipt": receipt,
        "wallet_delta": difference(before, after, "coins"), "funds_delta": _funds_change(before, after),
        "xp_delta": xp_change(before, after),
    }
    for key in ("tickets", "warrants", "clarity"):
        entry[key + "_delta"] = difference(before, after, key)
    entry["day"], entry["week"] = periods(after)
    if action:
        _resource_changes(entry, action, receipt)
        fatigue = difference(before, after, "fatigue")
        spent = receipt.get("fatigue_spent")
        budget = (action.get("cost") or {}).get("fatigue")
        if budget == 0 and fatigue is not None and fatigue < 0:
            entry["fatigue_recovered"] = -fatigue
            fatigue = 0
        if action.get("operation") == "travel" and receipt.get("fatigue_recovered"):
            recovered = receipt["fatigue_recovered"]
            _check(_amount(recovered) and _amount(fatigue) and _amount(spent)
                   and fatigue + recovered == spent
                   and recovered <= (after["now"] - before["now"] + 359) // 360, "prison_fatigue_mismatch")
            entry["fatigue_recovered"] = recovered
            fatigue = spent
        if spent is not None:
            _check(_amount(spent) and fatigue in (None, spent), "prison_fatigue_mismatch")
        entry["fatigue_used"] = spent if spent is not None else fatigue
        if entry["fatigue_used"] is not None and budget is not None:
            _check(0 <= entry["fatigue_used"] <= budget, "prison_fatigue_mismatch")
        if entry["fatigue_used"] is None and (action.get("cost") or {}).get("fatigue") == 0:
            entry["fatigue_used"] = 0
        _post_action(data, before, after, action, entry)
    else:
        for key in ("population", "waiting_count", "power_used", "fatigue"):
            change = difference(before, after, key)
            if change:
                entry.setdefault("natural_changes", {})[key] = change
        _record_fees(data, before, after, entry, {}, 0)
        _arrivals(data, action_stock(before, after)[1], entry)
        _align_stock(data, after, entry)
    entry["known_net"] = entry["income"] - sum(
        entry[k] if entry[k] is not None else entry.get("known_" + k, 0) for k in _CHARGES
    )
    if entry["realized_net"] is not None:
        entry["realized_net"] = entry["known_net"]
    closing = _assets(data)
    variables = (entry["funds_delta"], closing["cost"], opening["cost"],
                 entry["external_funds"], entry["external_cost"])
    entry["check_net"] = None
    if None not in variables:
        funds, new, old, external, goods = variables
        entry["check_net"] = funds + new - old - external - goods
        if entry["realized_net"] != entry["check_net"]:
            entry["unverified_costs"].append("prison_reconciliation_mismatch")
            data["blocked_reason"] = "prison_reconciliation_mismatch"
            entry["realized_net"] = None
    if not action and not any((entry["wallet_delta"], entry["xp_delta"], entry.get("external_stock"),
                               entry["funds_delta"], entry["daily_fees"], entry.get("production_fees"),
                               entry.get("prepaid_transfers"), entry.get("guarantee_transfer"),
                               entry.get("refundable_transfer"), entry.get("arrivals"), entry.get("natural_changes"),
                               entry["tickets_delta"], entry["warrants_delta"], entry["clarity_delta"],
                               entry["unverified_costs"])):
        return None
    data["entries"][action_id] = entry
    _accumulate(data["totals"], entry)
    _accumulate(run["totals"], entry)
    phase = entry["phase"] = _phase(before) or run.get("phase")
    if phase:
        _accumulate(data["phases"].setdefault(phase, _zero()), entry)
    return entry


def _validate(snapshot: dict, account: str):
    _check(isinstance(snapshot, dict) and snapshot.get("account_key") == account, "prison_account_mismatch")
    for key in ("now", "coins", "balance", "refundable", "fatigue", "xp", "level", "daily_cost",
                "warrants", "tickets", "clarity", "level_cap", "cumulative_xp"):
        _check(snapshot.get(key) is None or _amount(snapshot[key]), "prison_snapshot_invalid")
    for section in ("stock", "prepaid"):
        _check(snapshot.get(section) is None or isinstance(snapshot[section], dict), "prison_snapshot_invalid")
    for stock in (snapshot.get("stock") or {}).values():
        if stock is not None:
            _check(isinstance(stock, dict) and all(
                isinstance(g, str) and g.isascii() and g.isdecimal() and int(g) > 0
                and (qty is None or _amount(qty)) for g, qty in stock.items()), "prison_snapshot_invalid")
    _check(all(value is None or _amount(value) for value in (snapshot.get("prepaid") or {}).values()),
           "prison_snapshot_invalid")
    _check(isinstance(snapshot.get("rooms") or {}, dict)
           and all(isinstance(r, dict) for r in (snapshot.get("rooms") or {}).values()),
           "prison_snapshot_invalid")
    for section in ("workshops", "orders", "weekly", "quests", "transfers", "procurement"):
        rows = snapshot.get(section)
        _check(rows is None or isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
               "prison_snapshot_invalid")


def _validate_document(data, account):
    _check(isinstance(data, dict) and _blank(account).keys() <= data.keys())
    _check(type(data["schema_version"]) is int and data["schema_version"] == SCHEMA_VERSION,
           "prison_ledger_schema_unsupported")
    _check(data["account_key"] == account, "prison_account_mismatch")
    _check(_amount(data["revision"]) and data["revision"] > 0)
    _check(all(isinstance(data[key], dict) for key in (
        "entries", "archives", "batches", "observed", "run", "last_run", "totals", "phases")))
    _check(all(re.fullmatch("[0-9a-f]{32}", key) and isinstance(ids, list)
               and all(isinstance(item, str) and re.fullmatch("[0-9a-f]{32}", item) for item in ids)
               for key, ids in data["archives"].items()))
    _check(isinstance(data.get("admission_dues", []), list)
           and all(isinstance(item, dict) and item.get("action_id") and _amount(item.get("amount"))
                   for item in data.get("admission_dues", ())))
    _check(_amount(data.get("unsettled_daily_fees", 0)))
    if data["observed"]:
        _validate(data["observed"], account)
    _check(isinstance(data["lots"], list))
    for row in data["lots"]:
        _check(isinstance(row, dict) and row.get("warehouse") and row.get("lot_id")
               and _amount(row.get("goods_id")) and row["goods_id"] > 0
               and _amount(row.get("quantity")) and row["quantity"] > 0)
    for row in [*data["lots"], *data["batches"].values()]:
        _check(isinstance(row, dict) and _amount(row.get("known_cost"))
               and "cost" in row and (row["cost"] is None or (
                   _amount(row["cost"]) and row["cost"] == row["known_cost"])))
    for row in [data["totals"], *data["phases"].values()]:
        _check(isinstance(row, dict) and isinstance(row.get("unverified_costs"), list)
               and all(k in row and (row[k] is None or type(row[k]) is int) for k in _FIELDS))
    pending = data["pending_action"]
    if pending is not None:
        _check(isinstance(pending, dict) and pending.get("state") in {"reserved", "possibly_sent"}
               and pending.get("run_id") and pending.get("action_id") and pending["action_id"] not in data["entries"]
               and isinstance(pending.get("action"), dict) and pending["action"].get("operation")
               and isinstance(pending.get("reservation"), dict) and pending.get("reason"))
        _validate(pending.get("before"), account)


def _remember(data, snapshot, entry=None):
    from .equipment import track
    track(data, snapshot, entry)
    data["observed"] = deepcopy(snapshot)
    now = snapshot.get("server_time") or snapshot.get("now")
    if now is not None:
        data["last_server_time"] = now
    data["version"] = snapshot.get("version")
    data["catalog_version"] = snapshot.get("catalog_version", data["version"])
    data["day"], data["week"] = periods(snapshot)


def _observe(data, snapshot):
    previous = data["observed"]
    if previous:
        if previous == snapshot:
            return
        _check((difference(previous, snapshot, "now") or 0) >= 0, "prison_snapshot_stale")
        if (periods(previous) != periods(snapshot)
                or any(previous.get(key) != snapshot.get(key) for key in (
                    "stock", "coins", "rooms", "quests", "level", "version", "catalog_version"))):
            data["plan"] = {}
        _post(data, previous, snapshot)
    else:
        _align_stock(data, snapshot, _zero())
        _opening_raw_batches(data, snapshot)
    _remember(data, snapshot)


class PrisonLedger:
    """The caller must hold locked() from the first read through the last input."""

    def __init__(self, store, account_key: str):
        _check(isinstance(account_key, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", account_key)
               and account_key.lower() not in {"unknown", "anonymous", "none", "guest", "null", "default"},
               "prison_account_unknown")
        self.store = store
        self.account_key = account_key
        self.file = f"prison/{account_key}/state.json"
        self.data = None
        self._locked = False
        self._active = False
        self._legacy = None

    @contextmanager
    def locked(self):
        from ...actions._reforming_center_clicks import CheckedClickError
        from ...actions._reforming_delivery_journal import DeliveryJournal, RESOLVE_TASK

        _check(not self._locked, "prison_ledger_busy")
        self.store.root.mkdir(parents=True, exist_ok=True)
        lock = _FileLock(self.store.root / f".prison-{self.account_key}.lock")
        _check(lock.acquire_bounded(), "prison_ledger_busy")
        try:
            # The old journal has no account key. Never copy a pending order
            # into a character's file or let an old writer race this session.
            with DeliveryJournal(self.store).locked() as legacy:
                self._legacy = None
                if legacy.pending:
                    self._legacy = {"operation": "deliver", "record_id": legacy.pending["record_id"],
                                    "reason": "normal_delivery_pending", "resolution_task": RESOLVE_TASK}
                current = self.store.read(self.file, default=None)
                if current is not None:
                    _validate_document(current, self.account_key)
                self.data = current if current is not None else _blank(self.account_key)
                self._locked = True
                yield self
        except CheckedClickError as exc:
            if self._locked:
                raise
            raise LedgerError(exc.reason) from exc
        except PersistentDataError as exc:
            raise LedgerError(exc.code) from exc
        finally:
            self._locked = self._active = False
            lock.close()

    def _save(self, data):
        _check(self._locked, "prison_ledger_not_locked")
        _check(not self._legacy, "normal_delivery_pending")
        revision = self.data["revision"]
        data["revision"] = revision + 1

        def update(current):
            _check(current == self.data if revision else not current, "prison_ledger_revision_conflict")
            return data

        # Never advance the in-memory revision on a failed fsync or replace.
        try:
            self.store.update(self.file, update)
        except PersistentDataError as exc:
            raise LedgerError(exc.code) from exc
        self.data = data

    def _archive(self, data):
        """Write immutable receipts first. The atomic state file owns their index.

        On a failed state replacement the full entries are still in state.json.
        The next run writes the same page under the same first action ID.
        """
        while len(data["entries"]) >= 2 * _ARCHIVE_SIZE:
            keys = list(data["entries"])[:_ARCHIVE_SIZE]
            page = {"schema_version": SCHEMA_VERSION, "account_key": self.account_key,
                    "entries": {key: data["entries"][key] for key in keys}}
            path = f"prison/{self.account_key}/history/{keys[0]}.json"
            original = self.store.read(path, default=None)
            if original is None:
                self.store.set(path, None, page)
            else:
                _check(original == page, "prison_archive_conflict")
            data["archives"][keys[0]] = keys
            for key in keys:
                del data["entries"][key]

    def _entry(self, action_id):
        if action_id in self.data["entries"]:
            return self.data["entries"][action_id]
        for batch_id, keys in self.data["archives"].items():
            if action_id in keys:
                page = self.store.read(f"prison/{self.account_key}/history/{batch_id}.json")
                _check(page.get("account_key") == self.account_key and page.get("schema_version") == SCHEMA_VERSION
                       and isinstance(page.get("entries"), dict) and list(page["entries"]) == keys,
                       "prison_archive_conflict")
                return page["entries"][action_id]
        return None

    @property
    def pending_action(self):
        return deepcopy(self._legacy or (self.data or {}).get("pending_action"))

    @property
    def blocked_reason(self):
        if self._legacy:
            return self._legacy["reason"]
        if self.data and self.data["pending_action"]:
            return self.data["pending_action"]["reason"]
        return (self.data or {}).get("blocked_reason")

    def unit_costs(self) -> dict[str, int]:
        """Conservative planning prices only. Realized expenses use actual FIFO splits."""
        unknown, costs = set(), {}
        for row in self.data["lots"]:
            key = str(row["goods_id"])
            if row["cost"] is None:
                unknown.add(key)
            else:
                qty = row["quantity"]
                costs[key] = max(costs.get(key, 0), (row["cost"] + qty - 1) // qty)
        return {key: cost for key, cost in costs.items() if key not in unknown}

    def begin_run(self, snapshot):
        _check(self._locked and not self._active, "prison_ledger_run_invalid")
        _validate(snapshot, self.account_key)
        if self._legacy:
            return self.summary()
        data = deepcopy(self.data)
        data["run"] = {"run_id": uuid4().hex, "started_at": snapshot.get("now"), "phase": _phase(snapshot),
                       "totals": _zero(), "opening": _assets(data)}
        pending = data["pending_action"]
        receipt = None
        if pending:
            receipt = recover_receipt(pending, snapshot)
            if receipt is None:
                pending.update(reason="prison_pending_review", last_observation=deepcopy(snapshot))
        else:
            initial = not data["observed"]
            _observe(data, snapshot)
            if initial:
                data["run"]["opening"] = _assets(data)
        self._save(data)
        self._active = True
        if receipt:
            self.confirm(pending["action_id"], snapshot, receipt)
        return self.summary()

    def reconcile_for_plan(self, snapshot):
        """Refresh costs after a manual stock change, late fee or automatic arrival."""
        _check(self._locked and self._active, "prison_ledger_run_invalid")
        if self.blocked_reason:
            raise LedgerError(self.blocked_reason)
        previous = self.data["observed"]
        if all(previous.get(key) == snapshot.get(key) for key in (
                "stock", "materials", "coins", "prepaid", "balance", "population", "transfers", "daily_cost")):
            return
        _validate(snapshot, self.account_key)
        data = deepcopy(self.data)
        _observe(data, snapshot)
        self._save(data)
        if self.blocked_reason:
            raise LedgerError(self.blocked_reason)

    def prepare(self, action, snapshot) -> str:
        _check(self._locked, "prison_ledger_not_locked")
        if self.blocked_reason:
            raise LedgerError(self.blocked_reason)
        _check(self._active and isinstance(action, dict) and action.get("operation"), "prison_ledger_run_invalid")
        _validate(snapshot, self.account_key)
        _check(snapshot.get("version") and snapshot.get("now"), "prison_snapshot_invalid")
        _check(self.data["observed"].get("version") == snapshot["version"], "prison_snapshot_version_changed")
        data = deepcopy(self.data)
        _observe(data, snapshot)
        if data["blocked_reason"]:
            self._save(data)
            raise LedgerError(data["blocked_reason"])
        cost = action.get("cost") or {}
        _check(isinstance(cost, dict) and "coins" in cost
               and cost.keys() <= {"coins", "tickets", "warrants", "clarity", "fatigue"}
               and all(_amount(n) for n in cost.values()), "prison_budget_invalid")
        for key in ("coins", "tickets", "warrants", "clarity"):
            if cost.get(key):
                _check(_amount(snapshot.get(key)) and snapshot[key] >= cost[key], "prison_budget_insufficient")
        if cost.get("fatigue"):
            _check(_amount(snapshot.get("fatigue_max")) and _amount(snapshot.get("fatigue"))
                   and snapshot["fatigue_max"] - snapshot["fatigue"] >= cost["fatigue"],
                   "prison_budget_insufficient")
        if action["operation"] in _STARTS:
            _check(_batch_key(action) not in data["batches"], "prison_batch_already_exists")
        if action["operation"] == "upgrade_train":
            _check(train_material_cost(action, snapshot) is not None, "prison_equipment_materials_unverified")
        if action["operation"] == "deliver" and ("orders" in snapshot or action.get("uid")):
            _check(normal_order_target(action, snapshot), "prison_order_instance_changed")
        for goods, count in (action.get("inputs") or {}).items():
            available = sum((stock.get(goods) or 0) for wh, stock in (snapshot.get("stock") or {}).items()
                            if stock is not None and (not action.get("source") or wh == action["source"]))
            _check(_amount(count) and count and available >= count, "prison_stock_insufficient")
        action_id = uuid4().hex
        data["pending_action"] = {
            "action_id": action_id, "run_id": data["run"]["run_id"], "state": "reserved",
            "reason": "prison_pending_review", "operation": action["operation"], "action": deepcopy(action),
            "reservation": {"cost": deepcopy(cost), "inputs": deepcopy(action.get("inputs") or {}),
                            "materials": deepcopy(action.get("materials") or {}),
                            "quantity": action.get("reserve_quantity", action.get("reserved_quantity")),
                            "power": action.get("power")},
            "before": deepcopy(snapshot), "day": data["day"], "week": data["week"],
        }
        self._save(data)
        data = deepcopy(data)
        data["pending_action"]["state"] = "possibly_sent"
        self._save(data)
        return action_id

    def confirm(self, action_id, after, receipt):
        _check(self._locked and not self._legacy, "prison_ledger_not_locked")
        _validate(after, self.account_key)
        prior = self._entry(action_id)
        if prior is not None:
            _check(prior.get("status") == "confirmed", "prison_action_id_mismatch")
            return deepcopy(prior)
        pending = self.data["pending_action"]
        _check(self._active and pending and pending["action_id"] == action_id
               and pending["state"] == "possibly_sent", "prison_action_id_mismatch")
        action, before = pending["action"], pending["before"]
        _check(isinstance(receipt, dict) and receipt.get("success") is True
               and receipt.get("operation") == action["operation"]
               and receipt.get("status") in {"completed", "building"}, "prison_invalid_receipt")
        _check(before.get("version") == after.get("version")
               and (difference(before, after, "now") or 0) >= 0, "prison_receipt_stale")
        if ((action["operation"] == "deliver" and before.get("orders") is not None)
                or (action["operation"] == "weekly_deliver" and before.get("weekly") is not None)):
            _check(recover_receipt(pending, after) is not None, "prison_delivery_unverified")
        data = deepcopy(self.data)
        entry = _post(data, before, after, action, action_id, deepcopy(receipt))
        entry.update(status="confirmed", action=deepcopy(action), original_run_id=pending["run_id"])
        entry["evidence"] = {"before": _evidence(action, before), "after": _evidence(action, after)}
        data.update(pending_action=None, last_action_id=action_id, plan={})
        _remember(data, after, entry)
        self._save(data)
        return deepcopy(entry)

    def reject(self, action_id, reason):
        """Only for a definitive pre-submission refusal. Never on timeout."""
        _check(self._locked and self._active, "prison_ledger_run_invalid")
        pending = self.data["pending_action"]
        _check(pending and pending["action_id"] == action_id and isinstance(reason, str) and reason.strip(),
               "prison_action_id_mismatch")
        _check(reason.strip().lower() not in {
            "duplicate_request", "cancelled", "canceled", "timeout", "unknown", "response_lost",
            "disconnected", "bridge_lost", "unknown_result", "stopped", "disabled",
        }, "prison_submission_uncertain")
        data = deepcopy(self.data)
        data["entries"][action_id] = {"action_id": action_id, "run_id": pending["run_id"],
                                      "action": pending["action"], "status": "not_sent", "reason": reason}
        data["pending_action"] = None
        self._save(data)

    def finish_run(self, snapshot, result):
        _check(self._locked, "prison_ledger_not_locked")
        if self._legacy:
            return self.summary()
        _check(self._active, "prison_ledger_run_invalid")
        _validate(snapshot, self.account_key)
        data = deepcopy(self.data)
        if data["pending_action"] is None:
            _observe(data, snapshot)
        else:
            data["pending_action"]["last_observation"] = deepcopy(snapshot)
        for key in ("plan", "commitments", "next_check_at", "planning_history"):
            if key in result:
                data[key] = deepcopy(result[key])
        data["last_run"] = {**data["run"], "ended_at": snapshot.get("now"), "closing": _assets(data)}
        for key in ("phase", "reason", "status", "success", "returned_to_start", "page_after"):
            if key in result:
                data["last_run"][key] = result[key]
        self._archive(data)
        self._save(data)
        self._active = False
        return self.summary()

    def summary(self):
        data = self.data
        run = {} if self._legacy else data["run"]
        summary = deepcopy(run.get("totals") or _zero())
        assets = _assets(data)
        observed = data["observed"]
        if _funds(observed) is None:
            summary["funds_delta"] = None
        if (_unknown_work(data) or not observed.get("stock")
                or any(items is None or None in items.values() for items in observed["stock"].values())):
            assets["cost"] = None
        if assets["cost"] is None:
            summary["unverified_costs"].append("outstanding_cost_unknown")
        pending = self.pending_action
        if pending:
            pending.pop("before", None)
            pending.pop("last_observation", None)
            summary["realized_net"] = None
            summary["unverified_costs"].append("pending_action")
        return {
            **summary, "run_id": run.get("run_id"), "revision": data["revision"],
            "pending_action": pending, "blocked_reason": self.blocked_reason,
            "unsettled_admission_fees": sum(r["amount"] for r in data.get("admission_dues", ())),
            "unsettled_daily_fees": data.get("unsettled_daily_fees", 0),
            "commitments": deepcopy(data["commitments"]), "next_check_at": data["next_check_at"],
            "outstanding_cost": assets["cost"], "known_outstanding_cost": assets["known_cost"],
            "estimated_net": ((data.get("plan") or {}).get("metrics") or {}).get("estimated_net"),
            "cumulative": deepcopy(data["totals"]),
        }
