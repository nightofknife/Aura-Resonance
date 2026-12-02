"""Read the live PC combat model through the plan-owned bridge."""

from packages.aura_core.api import action_info, requires_services


@action_info(name="resonance_pc.bridge_combat_read", public=False, visibility="private", read_only=True,
             description="Read the live combat phase, hand, cost, captain, units and the next deck card.")
@requires_services(bridge="resonance_pc_input_bridge")
def bridge_combat_read(include_piles: bool = False, bridge=None) -> dict:
    return bridge.read_combat_snapshot(include_piles=include_piles)
