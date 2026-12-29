"""Isolated trial cap. The audit file is never placed in user-data."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import pytest

from plans.resonance_pc.tools.trial_budget import TrialBudget, TrialBudgetError


LIMITS = {"coins": 3000000, "fatigue": 100, "warrants": 10, "clarity": 294, "tickets": 7200}


def test_trial_reserve_then_actual_spend_never_credits_income(tmp_path):
    path = tmp_path / "trial.json"
    first = TrialBudget(path, LIMITS)
    second = TrialBudget(path, LIMITS)
    assert first.remaining() == LIMITS
    action = {"operation": "capture", "cost": {"coins": 1000, "warrants": 4, "clarity": 40}}
    assert first.reserve("a", action) == {**LIMITS, "coins": 2999000, "warrants": 6, "clarity": 254}
    assert first.remaining() == second.remaining()
    with pytest.raises(TrialBudgetError, match="already_reserved"):
        second.reserve("a", action)
    first.settle("a", {"coins_spent": 800, "coins_earned": 5000})
    assert second.remaining() == {**LIMITS, "coins": 2999200, "warrants": 6, "clarity": 254}
    assert json.loads(path.read_text())["actions"]["a"]["state"] == "partial"
    with pytest.raises(TrialBudgetError, match="not_releasable"):
        second.release("a")
    receipt = {"warrants_spent": 2, "clarity_spent": 20}
    second.settle("a", receipt)
    last = path.read_bytes()
    assert first.settle("a", receipt) == {**LIMITS, "coins": 2999200, "warrants": 8, "clarity": 274}
    with pytest.raises(TrialBudgetError, match="conflict"):
        first.settle("a", {"warrants_spent": 0})
    with pytest.raises(TrialBudgetError, match="not_releasable"):
        first.release("a")
    assert path.read_bytes() == last


def test_trial_release_only_before_submission_and_ids_not_recycled(tmp_path):
    budget = TrialBudget(tmp_path / "trial.json", LIMITS)
    action = {"cost": {"fatigue": 100}}
    assert budget.reserve("b", action)["fatigue"] == 0
    assert budget.release("b") == LIMITS
    assert budget.release("b") == LIMITS
    with pytest.raises(TrialBudgetError, match="already_reserved"):
        budget.reserve("b", action)
    with pytest.raises(TrialBudgetError, match="not_reserved"):
        budget.settle("b", {"fatigue_spent": 50})
    assert budget.remaining() == LIMITS


@pytest.mark.parametrize("resource", LIMITS)
def test_each_trial_limit_is_a_hard_cap_even_between_processes(tmp_path, resource):
    path = tmp_path / "trial.json"
    first = TrialBudget(path, LIMITS)
    first.reserve("a", {"cost": {resource: LIMITS[resource]}})
    reopened = TrialBudget(path, LIMITS)
    with pytest.raises(TrialBudgetError, match="trial_budget_exceeded_" + resource):
        reopened.reserve("b", {"cost": {resource: 1}})
    assert reopened.remaining()[resource] == 0


@pytest.mark.parametrize("value", [False, -1, 1.2, "200", None])
def test_unknown_or_negative_trial_cost_does_not_authorize_input(tmp_path, value):
    budget = TrialBudget(tmp_path / "trial.json", LIMITS)
    with pytest.raises(TrialBudgetError):
        budget.reserve("a", {"cost": {"coins": value}})
    assert budget.remaining() == LIMITS


def test_trial_cannot_reset_by_changing_limits_or_reading_bad_json(tmp_path):
    path = tmp_path / "trial.json"
    budget = TrialBudget(path, LIMITS)
    budget.reserve("a", {"cost": {"coins": 100}})
    with pytest.raises(TrialBudgetError, match="limits_changed"):
        TrialBudget(path, {**LIMITS, "coins": 4000000})
    assert budget.remaining()["coins"] == LIMITS["coins"] - 100
    path.write_text("{", encoding="utf-8")
    with pytest.raises(TrialBudgetError, match="unreadable"):
        TrialBudget(path, LIMITS)
    assert path.read_text() == "{"


def test_trial_rejects_paths_outside_private_root_without_creating_them(tmp_path):
    for path in (Path("trial.json"), tmp_path / ".." / "trial.json", tmp_path / "trial.log",
                 Path.cwd() / "trial-must-never-be-created.json"):
        with pytest.raises(TrialBudgetError, match="path_invalid"):
            TrialBudget(path, LIMITS)
        assert not path.exists()


def test_trial_journal_serializes_independent_writers(tmp_path):
    path = tmp_path / "trial.json"

    def attempt(i):
        budget = TrialBudget(path, LIMITS)
        try:
            budget.reserve(str(i), {"cost": {"warrants": 6}})
        except TrialBudgetError as error:
            assert error.reason == "trial_budget_exceeded_warrants"
            return False
        return True

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(attempt, range(4))) == 1
    assert TrialBudget(path, LIMITS).remaining()["warrants"] == 4


def test_trial_overrun_persisted_before_error_and_blocks_future_spending(tmp_path):
    path = tmp_path / "trial.json"
    budget = TrialBudget(path, LIMITS)
    budget.reserve("a", {"cost": {"fatigue": 100}})
    with pytest.raises(TrialBudgetError, match="overrun"):
        budget.settle("a", {"fatigue_spent": 101})
    assert json.loads(path.read_text())["actions"]["a"]["spent"]["fatigue"] == 101
    restarted = TrialBudget(path, LIMITS)
    assert restarted.remaining()["fatigue"] == 0
    with pytest.raises(TrialBudgetError, match="exceeded_fatigue"):
        restarted.reserve("b", {"cost": {"coins": 1}})


def test_trial_atomic_replace_failure_keeps_original_state_and_no_stale_temp_file(tmp_path, monkeypatch):
    path = tmp_path / "trial.json"
    budget = TrialBudget(path, LIMITS)
    baseline = path.read_bytes()

    def fail(*_):
        raise OSError("read-only")

    with monkeypatch.context() as patch:
        patch.setattr("plans.resonance_pc.tools.trial_budget.os.replace", fail)
        with pytest.raises(TrialBudgetError, match="write_failed"):
            budget.reserve("a", {"cost": {"coins": 300000}})
    assert path.read_bytes() == baseline and not list(tmp_path.glob("*.tmp"))
