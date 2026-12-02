"""Cache fallback consent and persistent warnings; no live runner or network."""

import pytest
from packages.resonance_desktop.portable_settings import PortableSettings

from packages.resonance_desktop.config_repository import ResonanceConfigRepository
from packages.resonance_desktop.logic import (
    TRADE_PROGRESS_EVENT,
    TRADE_PROGRESS_SCHEMA,
    TradeProgressState,
    WorkflowFreightProgressState,
    normalize_trade_task_inputs,
    reduce_trade_progress,
    reduce_workflow_freight_progress,
    trade_result_summary,
)


@pytest.fixture
def repository(tmp_path):
    return ResonanceConfigRepository(PortableSettings(tmp_path / "market.ini"))


def event(sequence, stage="market", state="completed", cid="run", data=None):
    return {"name": TRADE_PROGRESS_EVENT, "payload": {
        "schema": TRADE_PROGRESS_SCHEMA, "cid": cid, "sequence": sequence,
        "stage": stage, "state": state, "data": data or {},
    }}


MARKET = {"source": "fallback_cache", "fetched_at": "2026-10-17T01:02:03Z", "stale_reason": "network timeout"}
RESULT = {"market_source": "fallback_cache", "market_fetched_at": MARKET["fetched_at"],
          "market_stale_reason": MARKET["stale_reason"], "market_fallback_blocked": False}


@pytest.mark.parametrize("value", [None, 1, 0, "true", "false", [], {}])
def test_strict_gui_flag_validation(repository, value):
    with pytest.raises(ValueError, match="历史行情"):
        repository.save_trade_inputs({"allow_stale_market": value})
    with pytest.raises(ValueError, match="历史行情"):
        normalize_trade_task_inputs({"allow_stale_market": value})


@pytest.mark.parametrize("workflow", [False, True])
@pytest.mark.parametrize("blocked", [False, True])
def test_reducers_keep_cache_metadata_and_reject_old_foreign_events(workflow, blocked):
    state = WorkflowFreightProgressState(cid="run") if workflow else TradeProgressState(cid="run")
    reduce = reduce_workflow_freight_progress if workflow else reduce_trade_progress
    state = reduce(state, event(1, state="blocked" if blocked else "completed", data=MARKET), expected_cid="run")
    assert state.market_source == "fallback_cache"
    assert state.market_fallback_blocked is blocked
    assert state.market_fetched_at == MARKET["fetched_at"]
    state = reduce(state, event(2, stage="planning", state="started"), expected_cid="run")
    assert state.market_stale_reason == "network timeout"
    for bad in (event(1, data={"source": "refresh"}), event(99, cid="other", data={"source": "refresh"})):
        state = reduce(state, bad, expected_cid="run")
        assert state.market_source == "fallback_cache"
        assert state.market_fallback_blocked is blocked


def test_result_summary_distinguishes_refused_cache():
    rejected = trade_result_summary({**RESULT, "market_fallback_blocked": True})
    assert "未使用历史行情继续" in rejected["warnings"][0]
    assert "本次使用历史行情" not in rejected["warnings"][0]
