import asyncio
from collections import deque

import pytest

from packages.resonance_shared.prison_management import normalize_prison_management
from plans.resonance_pc.src.actions._prison_daily_flow import DailyVisit, OVERVIEW


def receipt(**values):
    return {"success": True, "status": "completed", "returned_to_overview": True, "page_after": OVERVIEW, **values}


def full(room="2号生产车间"):
    return receipt(success=False, status="blocked", reason="warehouse_capacity_blocked", stopped_room=room)


class Calls:
    def __init__(self, **replies):
        self.calls = []
        self.replies = {name: deque(rows) for name, rows in replies.items()}

    async def run_task(self, ref, inputs):
        self.calls.append((ref, inputs))
        if ref == "enter":
            return {"success": True, "page_after": OVERVIEW, "via_city": False}
        if ref == "exit":
            return {"success": True, "page_after": "main"}
        row = self.replies[ref].popleft()
        if isinstance(row, BaseException):
            raise row
        return row


def run(execution, settings):
    refs = {name: name for name in ("enter", "exit", "collect_products", "read_orders", "deliver_orders",
                                    "inventory", "resume_collection")}
    return asyncio.run(DailyVisit(execution, refs, "main", normalize_prison_management(settings)).run())


GOOD = {"product": "牛仔布", "owned": 180, "required": 60, "state": "deliverable"}
DELIVERY = {"allowed_products": ["牛仔布"], "reserve_quantities": {"牛仔布": 100}, "max_deliveries": 1}
def stock(used, limit=50):
    return receipt(product_capacity={"used": used, "limit": limit})


def test_readonly_default_runs_normal_business_tasks_and_restores_main():
    x = Calls(collect_products=[receipt()], read_orders=[receipt(orders=[])], inventory=[stock(20)])
    out = run(x, {})
    assert [k for k,_ in x.calls] == ["enter", "collect_products", "read_orders", "inventory", "exit"]
    assert out["success"] and out["continue_workflow"] and out["returned_to_start"]


@pytest.mark.parametrize("change", [-1, 0, None, "different_limit"])
def test_recover_only_after_confirmed_product_warehouse_space(change):
    original = full()
    after = receipt() if change is None else stock(40, 60) if change == "different_limit" else stock(50+change)
    x = Calls(collect_products=[original], read_orders=[receipt(orders=[GOOD])],
              deliver_orders=[receipt(delivered=[{"product": "牛仔布", "quantity": 60}])],
              inventory=[stock(50), after, stock(50)], resume_collection=[receipt()])
    out = run(x, DELIVERY)
    assert out["continue_workflow"] and out["returned_to_start"]
    if change == -1:
        assert ("resume_collection", {"prior": original}) in x.calls and out["success"]
    else:
        assert [k for k,_ in x.calls].count("resume_collection") == 0
        assert not out["success"] and out["status"] == "partial"


def test_one_retry_only_and_one_delivery_budget():
    x = Calls(collect_products=[full()], read_orders=[receipt(orders=[GOOD, GOOD])],
              deliver_orders=[receipt(delivered=[GOOD])], inventory=[stock(50), stock(0)],
              resume_collection=[full("3号生产车间")])
    result = run(x, {**DELIVERY, "inventory": False})
    names = [k for k,_ in x.calls]
    assert names.count("resume_collection") == names.count("deliver_orders") == 1
    assert result["status"] == "partial" and result["continue_workflow"]
    args = next(v for k,v in x.calls if k == "deliver_orders")
    assert args == DELIVERY


def test_reserve_and_unknown_goods_do_not_trigger_delivery():
    x = Calls(read_orders=[receipt(orders=[{**GOOD, "owned": 140}, {**GOOD, "product":"纯棉T恤"}])])
    result = run(x, {**DELIVERY, "collect_products": False, "inventory": False})
    assert result["success"] and result["decisions"][0]["reason"] == "no_eligible_orders"
    assert [k for k,_ in x.calls] == ["enter", "read_orders", "exit"]


def test_unknown_submission_is_terminal_even_if_overview_restored():
    x = Calls(read_orders=[receipt(orders=[GOOD])],
              deliver_orders=[receipt(success=False, status="failed", reason="submission_unconfirmed")])
    out = run(x, {**DELIVERY, "collect_products": False})
    assert not out["continue_workflow"] and not out["success"] and out["returned_to_start"]
    assert [k for k,_ in x.calls] == ["enter", "read_orders", "deliver_orders", "exit"]


@pytest.mark.parametrize("limit", [0, 1])
def test_pending_delivery_is_visible_and_blocks_new_writes_even_with_no_eligible_order(limit):
    x = Calls(read_orders=[receipt(orders=[], delivery_recovery={"pending": {"record_id": "unresolved"}})],
              inventory=[stock(20)])
    out = run(x, {**DELIVERY, "collect_products": False, "max_deliveries": limit})
    assert out["decisions"] == [{"operation": "deliver_orders", "reason": "normal_delivery_needs_review"}]
    assert out["returned_to_start"] and out["continue_workflow"] == (limit == 0)
    assert [k for k,_ in x.calls] == (["enter", "read_orders", "exit"] if limit
                                       else ["enter", "read_orders", "inventory", "exit"])
