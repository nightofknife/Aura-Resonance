"""Submit a single native battle operation through the PC input bridge."""

from packages.aura_core.api import action_info, requires_services


@action_info(name="resonance_pc.bridge_combat_play_card", public=False, visibility="private", read_only=False,
             description="Play one card by live hand instance ID through the native battle model.")
@requires_services(bridge="resonance_pc_input_bridge")
def bridge_combat_play_card(hand_instance_id: int, target_instance_id: str = "",
                           battle_id: int | None = None, bridge=None) -> dict:
    if (isinstance(hand_instance_id, bool) or int(hand_instance_id) != hand_instance_id
            or not 1 <= hand_instance_id <= 2_147_483_647):
        raise ValueError("hand_instance_id must be a positive 32-bit integer")
    parameters = {"hand_instance_id": int(hand_instance_id), "target_instance_id": target_instance_id}
    if battle_id is not None:
        parameters["battle_id"] = battle_id
    return bridge.execute_combat_action("play_card", **parameters)


@action_info(name="resonance_pc.bridge_combat_use_captain", public=False, visibility="private", read_only=False,
             description="Queue one ready captain skill through the game's native battle operation entry.")
@requires_services(bridge="resonance_pc_input_bridge")
def bridge_combat_use_captain(battle_id: int | None = None, target_instance_id: str = "", bridge=None) -> dict:
    parameters = {"target_instance_id": target_instance_id} if target_instance_id else {}
    if battle_id is not None:
        parameters["battle_id"] = battle_id
    return bridge.execute_combat_action("captain", **parameters)


@action_info(name="resonance_pc.bridge_combat_discard_hand", public=False, visibility="private", read_only=False,
             description="Activate the ready native button that discards the current hand.")
@requires_services(bridge="resonance_pc_input_bridge")
def bridge_combat_discard_hand(battle_id: int | None = None, bridge=None) -> dict:
    parameters = {} if battle_id is None else {"battle_id": battle_id}
    return bridge.execute_combat_action("discard_hand", **parameters)


@action_info(name="resonance_pc.bridge_combat_confirm_discard", public=False, visibility="private", read_only=False,
             description="Confirm an open native discard prompt for the observed battle.")
@requires_services(bridge="resonance_pc_input_bridge")
def bridge_combat_confirm_discard(battle_id: int, bridge=None) -> dict:
    if isinstance(battle_id, bool) or int(battle_id) != battle_id:
        raise ValueError("battle_id must be an integer")
    return bridge.execute_combat_action("confirm_discard", battle_id=int(battle_id))
