from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.resonance_pc.src.actions import bridge_combat_tools_pc_actions as tools
from plans.resonance_pc.src.actions.combat_snapshot_pc_actions import bridge_combat_read


def test_play_card_passes_native_instance_and_target_to_the_bridge():
    receipt = {"status": "submitted", "input_sent": True}
    bridge = SimpleNamespace(execute_combat_action=Mock(return_value=receipt))

    assert tools.bridge_combat_play_card(178001, "100004359468337", 45, bridge) == receipt
    bridge.execute_combat_action.assert_called_once_with(
        "play_card", hand_instance_id=178001, target_instance_id="100004359468337", battle_id=45,
    )


@pytest.mark.parametrize("invalid_id", [True, 0, -1, 3.5, 2_147_483_648])
def test_play_card_rejects_invalid_hand_instance_before_submitting(invalid_id):
    bridge = SimpleNamespace(execute_combat_action=Mock())

    with pytest.raises(ValueError, match="hand_instance_id"):
        tools.bridge_combat_play_card(invalid_id, bridge=bridge)

    bridge.execute_combat_action.assert_not_called()


def test_captain_reports_native_readiness_rejection_without_retrying():
    receipt = {"status": "blocked", "input_sent": False, "reason": "captain_not_ready"}
    bridge = SimpleNamespace(execute_combat_action=Mock(return_value=receipt))

    assert tools.bridge_combat_use_captain(45, bridge=bridge) == receipt
    bridge.execute_combat_action.assert_called_once_with("captain", battle_id=45)


def test_discard_hand_reports_native_readiness_rejection_without_retrying():
    receipt = {"status": "blocked", "input_sent": False, "reason": "discard_not_ready"}
    bridge = SimpleNamespace(execute_combat_action=Mock(return_value=receipt))

    assert tools.bridge_combat_discard_hand(45, bridge) == receipt
    bridge.execute_combat_action.assert_called_once_with("discard_hand", battle_id=45)


def test_discard_confirmation_submits_the_observed_battle_id():
    bridge = SimpleNamespace(execute_combat_action=Mock(return_value={"status": "submitted"}))

    assert tools.bridge_combat_confirm_discard(-45, bridge) == {"status": "submitted"}
    bridge.execute_combat_action.assert_called_once_with("confirm_discard", battle_id=-45)


def test_combat_read_uses_the_native_bridge_and_requests_optional_piles():
    snapshot = {"schema": "resonance_pc.combat_snapshot.v1", "status": "waiting"}
    bridge = SimpleNamespace(read_combat_snapshot=Mock(return_value=snapshot))

    assert bridge_combat_read(include_piles=True, bridge=bridge) == snapshot
    bridge.read_combat_snapshot.assert_called_once_with(include_piles=True)
