"""Exercise the Witches action against scripted, independently observed pages."""

import asyncio
from types import SimpleNamespace

import pytest

from packages.resonance_desktop.independent_progress_controller import IndependentProgressController
from plans.resonance_pc.src.actions import witches_pc_actions as witches


def _page(kind, action=None, *, joined=True, tickets=1, generation=7, **fields):
    rows = [dict(action=action, index=1, id=fields.get("ticket_item_id", 86000384))] if action else []
    return dict(kind=kind, rows=rows, status="ready" if rows else "waiting", revision=kind,
                session_generation=generation, joined=joined, tickets=tickets,
                book_ids=[], wearing_ids=[], seals=[], **fields)


def _home(tickets, **fields):
    if tickets:
        return _page("home", "enter", joined=False, tickets=tickets, **fields)
    return _page("home", joined=False, tickets=0, wait_reason="no_tickets", **fields)


def _settlement(tickets, grid=10, outcome="win"):
    return _page("settlement", "finish_run", tickets=tickets, outcome=outcome,
                 grid_id=grid, map=[[grid, 88800531, 0, 0, 20, 1, []]], damage=grid * 100,
                 rewards=[{"id": 11401272, "num": grid}])


def _new_run(tickets, grid=10):
    return [_home(tickets), _page("ticket_confirm", "confirm_ticket", joined=False,
                                  tickets=tickets, ticket_item_id=11401237),
            _page("stamina", "confirm_free", tickets=tickets - 1), _settlement(tickets - 1, grid)]


class _Bridge:
    enabled = True

    def __init__(self, pages):
        self.pages = iter(pages)
        self.reads = []
        self.actions = []
        self.events = []

    async def run_async(self, callback, *args, **kwargs):
        return callback(*args, **kwargs)

    def read_witches_snapshot(self, run_id, *, include_map, strategy):
        self.reads.append((run_id, include_map, strategy))
        page = next(self.pages)
        if isinstance(page, Exception):
            raise page
        return page

    def execute_witches_action(self, run_id, snapshot, row, request_id, *, strategy):
        assert run_id == self.reads[-1][0] and strategy == self.reads[-1][2]
        self.actions.append((run_id, row["action"], request_id))
        return "submitted"

    async def publish(self, event):
        self.events.append(event.payload)

    def play(self, mode="run", **inputs):
        app = SimpleNamespace(controller=SimpleNamespace(bridge=self))
        return asyncio.run(witches.run_witches(mode=mode, app=app, event_bus=self, **inputs))


@pytest.fixture(autouse=True)
def _offline_clock(monkeypatch):
    now = 0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(witches, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(witches, "asyncio", SimpleNamespace(sleep=sleep))


def _stable(pages):
    # The reader requires matching consecutive observations before each action.
    return [sample for page in pages for sample in (page, page)]


def test_two_runs_use_distinct_ticket_authorizations_and_one_progress_stream():
    loading = _page("home", joined=False, wait_reason="activity_data_pending")
    bridge = _Bridge([*_stable(_new_run(2, 12)), loading, _home(1),
                      *_stable(_new_run(1, 8)), _home(0)])
    result = bridge.play(run_count=2, strategy={"preset": "energy"})
    assert result["status"] == "completed" and result["completed_runs"] == result["run_count"] == 2
    assert result["tickets"] == 0 and result["damage"] == 800 and result["action_count"] == 4
    assert result["settlement_rewards"] == [{"id": 11401272, "num": 8}]
    assert [step["grid_id"] for step in result["route"]] == [8]
    assert [action for _, action, _ in bridge.actions] == ["enter", "confirm_ticket", "confirm_free", "finish_run"] * 2
    first, second = [rid for rid, action, _ in bridge.actions if action == "confirm_ticket"]
    assert first != second and [rid for rid, _, _ in bridge.actions] == [first] * 4 + [second] * 4
    assert len({request for _, _, request in bridge.actions}) == 8
    assert all(strategy["preset"] == "energy" and "run_count" not in strategy for _, _, strategy in bridge.reads)
    assert next(include for rid, include, _ in bridge.reads if rid == second)
    assert [e["sequence"] for e in bridge.events] == list(range(1, len(bridge.events) + 1))
    assert all(e["status"] == "running" for e in bridge.events[:-1])
    end = next(e for e in bridge.events if e["completed_runs"] == 1)
    assert end["run_index"] == 1 and end["damage"] == 1200 and end["route"][0]["grid_id"] == 12
    start = next(e for e in bridge.events if e["run_index"] == 2)
    assert start["completed_runs"] == 1 and start["parade"]["visited"] == []
    assert not {"decision", "damage", "reward_text", "outcome", "last_action"} & start.keys()
    views = []
    controller = IndependentProgressController(lambda _, view, state: views.append(view))
    controller.begin("witches", {"run_count": 2}, "run")
    controller.progress("witches", end)
    controller.progress("witches", start)
    assert views[-1]["meter"] == ("已完成巡游", 1, 2, "局")
    assert "巡游结算奖励" not in dict(views[-1]["rows"])


def test_resumed_run_counts_towards_target_without_an_extra_ticket():
    resume = _page("home", "resume", tickets=1)
    bridge = _Bridge([*_stable([resume, _settlement(1)]), _home(1), *_stable(_new_run(1)), _home(0)])
    assert bridge.play(run_count=2)["completed_runs"] == 2
    assert [action for _, action, _ in bridge.actions] == [
        "resume", "finish_run", "enter", "confirm_ticket", "confirm_free", "finish_run"]


def test_default_one_run_returns_even_with_tickets_left_and_inspection_never_plays():
    bridge = _Bridge([*_stable([_settlement(3)]), _home(3)])
    result = bridge.play()
    assert result["status"] == "completed" and result["run_count"] == result["completed_runs"] == 1
    inspect = _Bridge([_home(3)])
    result = inspect.play(mode="inspect", run_count=3)
    assert result["status"] == "completed" and result["snapshot"]["tickets"] == 3
    assert not inspect.actions and "completed_runs" not in result


@pytest.mark.parametrize("count", [0, -1, True, "2", 1.5, 10000, None])
def test_invalid_count_never_reaches_game(count):
    bridge = _Bridge([])
    result = bridge.play(run_count=count)
    assert result["status"] == "blocked" and result["reason"] == "invalid_run_count"
    assert not bridge.reads


@pytest.mark.parametrize("pages, status, reason, completed", [
    ([*_stable([_settlement(0)]), _home(0)], "blocked", "no_tickets", 1),
    ([*_stable([_settlement(2, outcome="lose")]), _home(2)], "failed", "run_lost", 0),
    ([*_stable([_settlement(2)]), _home(2), _home(2, generation=8)], "blocked", "stale_session", 1),
    ([*_stable([_settlement(2)]), _home(2), *_stable([_settlement(2)])], "blocked", "unexpected_run", 1),
    ([*_stable([_settlement(2)]), _home(2), witches.TargetRuntimeError("offline", "断开")], "blocked", "offline", 1),
    (_stable([_page("home", "resume"), _home(2)]), "blocked", "unexpected_home", 0),
    (_stable([_settlement(2)]) + [_page("home", joined=False, wait_reason="activity_data_pending")] * 170,
     "blocked", "activity_data_pending", 0),
])
def test_incomplete_runs_never_authorize_another_entry(pages, status, reason, completed):
    bridge = _Bridge(pages)
    result = bridge.play(run_count=3)
    assert (result["status"], result["reason"], result["completed_runs"]) == (status, reason, completed)
    assert len(bridge.actions) == 1


def test_stale_settlement_during_reentry_cannot_count_as_another_win():
    bridge = _Bridge([*_stable([_settlement(2)]), _home(2), *_stable([_home(2), _settlement(2)])])
    result = bridge.play(run_count=2)
    assert result["reason"] == "unexpected_run" and result["completed_runs"] == 1
    assert [action for _, action, _ in bridge.actions] == ["finish_run", "enter"]


def test_missing_second_ticket_debit_stops_without_resubmitting():
    unchanged = _page("stamina", "confirm_free", tickets=2)
    bridge = _Bridge([*_stable([_settlement(2)]), _home(2), *_stable(_new_run(2)[:2]), *([unchanged] * 170)])
    result = bridge.play(run_count=3)
    assert result["reason"] == "ticket_unverified" and result["completed_runs"] == 1
    assert [action for _, action, _ in bridge.actions] == ["finish_run", "enter", "confirm_ticket"]


def test_cancelling_between_runs_does_not_start_the_next_one(monkeypatch):
    bridge = _Bridge([*_stable([_settlement(1)]), _home(1)])
    monkeypatch.setattr(witches, "is_current_task_cancel_requested",
                        lambda: bool(bridge.events and bridge.events[-1]["completed_runs"]))
    with pytest.raises(witches.StopTaskException):
        bridge.play(run_count=2)
    assert [action for _, action, _ in bridge.actions] == ["finish_run"]
    assert len({rid for rid, _, _ in bridge.reads}) == 1
