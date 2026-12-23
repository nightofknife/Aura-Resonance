"""Exercise the Winter Tower read path with no game process or native loader."""

import asyncio
import sys
from copy import deepcopy
from unittest.mock import Mock
from uuid import UUID

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.resonance_pc.src.actions.bstower_pc_actions import inspect_bstower


@pytest.fixture
def bridge(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows input bridge")
    from plans.resonance_pc.src.services.input_bridge_service import ResonancePcInputBridgeService

    monkeypatch.delenv("AURA_GUI_INPUT_BRIDGE", raising=False)
    service = ResonancePcInputBridgeService(config={"resonance_pc.input.mode": "bridge"})
    monkeypatch.setattr(service, "_ready", lambda: None)
    service._client = Mock(spec=["request"])
    service._capabilities = {"bstower": True}
    service._session_generation = 7
    return service


def _map():
    tiles = [{"p": p, "x": p % 8, "y": p // 8, "kind": "empty"} for p in range(64)]
    tiles[1].update(kind="enemy", hp=13)
    return {"width": 8, "height": 8, "tiles": tiles, "unknown": 0}


def _inspect(bridge, **fields):
    snapshot = {"schema": "resonance_pc.bstower.v1", "status": "ready", **fields}
    bridge._client.request.return_value = {"result": {"bstower": deepcopy(snapshot)}}
    return asyncio.run(inspect_bstower(bridge=bridge))


def test_inspect_reads_once_and_preserves_map_and_forecast(bridge):
    board = _map()
    preview = {"status": "displayed", "count": 1, "modes": {
        "slash": {"total": 12, "loss": 4, "remainingHp": 0, "lethal": True},
        "break": {"error": "breakCooling", "unavailable": True},
    }}
    result = _inspect(bridge, scene="battle", run_id="saved-run", floor=0, pos=0,
                      player={"hp": 4, "max_hp": 16}, map=board, battle={"p": 1}, preview=preview)

    bridge._client.request.assert_called_once()
    op, args = bridge._client.request.call_args.args
    assert op == "bstower_snapshot"
    assert UUID(args["run_id"]).hex == args["run_id"]
    assert args["include_map"] and args["include_preview"]
    assert result["status"] == "completed" and "64 格" in result["message"]
    snapshot = result["snapshot"]
    assert snapshot["run_id"] == "saved-run" and snapshot["session_generation"] == 7
    assert snapshot["map"] == board and snapshot["preview"] == preview


@pytest.mark.parametrize("status,reason", [
    ("waiting", "tower_not_open"), ("waiting", "incomplete_map"), ("unavailable", "ambiguous_session"),
])
def test_non_ready_observation_returns_reason_without_retry(bridge, status, reason):
    result = _inspect(bridge, status=status, wait_reason=reason)
    assert result["status"] == "blocked" and result["reason"] == reason
    assert result["snapshot"]["status"] == status
    bridge._client.request.assert_called_once()


def test_missing_preview_does_not_block_a_valid_map(bridge):
    result = _inspect(bridge, scene="map", floor=0, pos=0, map=_map(), preview={"status": "not_in_battle"})
    assert result["status"] == "completed" and "当前未战斗" in result["message"]


def test_map_estimates_are_reported_separately_from_active_battle(bridge):
    board = _map()
    board["tiles"][1]["preview"] = {
        "status": "estimated", "source": "displayPreview", "count": 1,
        "modes": {"slash": {"total": 9, "loss": 2, "remainingHp": 8, "lethal": False}},
    }
    preview = {"status": "not_in_battle", "estimated_enemies": 1}
    result = _inspect(bridge, scene="map", floor=0, pos=0, map=board, preview=preview)
    assert result["status"] == "completed"
    assert "战前" in result["message"] and "1" in result["message"]
    assert result["snapshot"]["map"] == board and result["snapshot"]["preview"] == preview


@pytest.mark.parametrize("missing", ["scene", "floor", "pos", "map"])
def test_ready_observation_requires_position_and_requested_map(bridge, missing):
    fields = dict(scene="map", floor=0, pos=0, map=_map(), preview={"status": "not_in_battle"})
    del fields[missing]
    result = _inspect(bridge, **fields)
    assert result["status"] == "blocked" and result["reason"] == "bstower_invalid"
    assert "snapshot" not in result


@pytest.mark.parametrize("last_tile_change", [None, {"p": 62}, {"x": 6}, {"y": 6}, {"kind": ""}],
                         ids=["short", "wrong-index", "wrong-x", "wrong-y", "empty-kind"])
def test_service_refuses_malformed_ready_grid(bridge, last_tile_change):
    board = _map()
    if last_tile_change is None:
        board["tiles"].pop()
    else:
        board["tiles"][-1].update(last_tile_change)
    bridge._client.request.return_value = {"result": {"bstower": {
        "schema": "resonance_pc.bstower.v1", "scene": "map", "status": "ready", "floor": 0, "pos": 0,
        "map": board, "preview": {"status": "not_in_battle"},
    }}}
    with pytest.raises(TargetRuntimeError) as exc:
        bridge.read_bstower_snapshot("a" * 32, include_map=True)
    assert exc.value.code == "bstower_invalid"


def test_service_can_request_only_session_data(bridge):
    bridge._client.request.return_value = {"result": {"bstower": {
        "schema": "resonance_pc.bstower.v1", "scene": "map", "status": "ready", "floor": 0, "pos": 0,
        "preview": {"status": "disabled"},
    }}}
    run_id = "a" * 32
    snapshot = bridge.read_bstower_snapshot(run_id, include_map=False, include_preview=False)
    assert bridge._client.request.call_args.args == (
        "bstower_snapshot", {"run_id": run_id, "include_map": False, "include_preview": False})
    assert "map" not in snapshot and snapshot["preview"]["status"] == "disabled"


def test_unsupported_host_never_sends_a_request(bridge):
    bridge._capabilities.clear()
    result = _inspect(bridge)
    assert result["status"] == "blocked" and result["reason"] == "bstower_unsupported"
    bridge._client.request.assert_not_called()


def test_unrecognized_snapshot_is_rejected(bridge):
    result = _inspect(bridge, schema="other.v1", scene="map", floor=0, pos=0, map=_map(),
                      preview={"status": "not_in_battle"})
    assert result["status"] == "blocked" and result["reason"] == "bstower_invalid"
    assert "snapshot" not in result


def test_cancel_propagates_instead_of_becoming_a_blocked_result(bridge):
    bridge._client.request.side_effect = TargetRuntimeError("input_cancelled", "cancelled")
    with pytest.raises(TargetRuntimeError) as exc:
        _inspect(bridge)
    assert exc.value.code == "input_cancelled"
    bridge._client.request.assert_called_once()
