import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from plans.resonance_pc.src.actions import prison_capture_pc_actions as capture


ROUTE = "gp.action_summary.blade_encirclement.special_order"


def test_zero_budgets_do_not_open_game_or_require_a_route():
    assert asyncio.run(capture.capture_prisoners_visual())["status"] == "skipped"
    assert asyncio.run(capture.capture_prisoners_at_stage_visual(warrant_budget=3))["runs"] == []


def test_reject_other_routes_before_opening_terminal():
    with pytest.raises(ValueError, match="行动汇总"):
        asyncio.run(capture.capture_prisoners_visual("ct.tie_an.shoggolith_city.bounty", 2, 2))


@pytest.mark.parametrize(
    ("results", "quantities", "status", "confirmed", "complete"),
    [([1, 1], [2, 1], "completed", 2, True), ([None], [2], "partial", 0, False),
     (["unavailable"], [2], "partial", 0, True), (["submitted_uncertain"], [2], "failed", 0, False)],
)
def test_round_limits_and_incomplete_results(monkeypatch, results, quantities, status, confirmed, complete):
    requested, outcomes = [], iter(results)
    monkeypatch.setattr(capture, "BattleUi", lambda *_args, **_kwargs: None)

    class Sweep:
        def __init__(self, _ui, *, capture_count, route_id, expected_stage_name):
            assert route_id == ROUTE and expected_stage_name == "特殊订单"
            self.count = capture_count
            requested.append(capture_count)

        async def run(self):
            result = next(outcomes)
            if result == "submitted_uncertain":
                error = RuntimeError("确认已发出，页面失联")
                error.sweep_partial_result = {"capture": {"submitted_count": self.count, "captured": None}}
                raise error
            entered = result != "unavailable"
            return {"outcome": "swept", "ready_for_next": True, "page_after": "battle_preparation",
                    "capture": {"submitted_count": self.count if entered else 0, "captured": result if entered else None}}

    monkeypatch.setattr(capture, "BattleSweepRuntime", Sweep)
    result = asyncio.run(capture.capture_prisoners_at_stage_visual(ROUTE, 5, 3, 2))
    assert requested == quantities
    assert result["status"] == status and result["confirmed_captured"] == confirmed
    assert result["capture_count_complete"] is complete
    assert result["warrants_submitted"] == (0 if results == ["unavailable"] else sum(quantities))


@pytest.mark.parametrize("quota_exhausted", [False, True])
def test_terminal_entry_and_confirmed_return(monkeypatch, quota_exhausted):
    detail = {"success": True, "status": "completed", "page_after": "battle_preparation",
              "confirmed_captured": 2}
    execution = SimpleNamespace(run_task=AsyncMock(return_value=detail), call_action=AsyncMock(side_effect=[
        True, {"success": not quota_exhausted, "error_code": "stage_attempts_exhausted" if quota_exhausted else None}
    ]))
    enter, leave = AsyncMock(), AsyncMock()
    monkeypatch.setattr(capture, "_enter_route", enter)
    monkeypatch.setattr(capture, "_return_to_main", leave)
    monkeypatch.setattr(capture, "_require_train_main", AsyncMock(return_value=True))
    monkeypatch.setattr(capture, "BattleUi", Mock())
    result = asyncio.run(capture.capture_prisoners_visual(ROUTE, 2, 2, engine=SimpleNamespace(
        bind_execution=lambda _context: execution)))
    assert result["returned_to_main"] and result["page_after"] == "main"
    enter.assert_awaited_once_with(execution, "gp", "action_summary")
    leave.assert_awaited_once_with(execution)
    if quota_exhausted:
        execution.run_task.assert_not_awaited()
        assert result["reason"] == "stage_attempts_exhausted"
    else:
        execution.run_task.assert_awaited_once_with(capture.DETAIL_TASK, {
            "route_id": ROUTE, "max_sweeps": 2, "warrant_budget": 2, "warrants_per_sweep": 1})
