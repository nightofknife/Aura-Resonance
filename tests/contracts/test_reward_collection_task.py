"""Exercise the reward sequence with the production DAG and simulated UI actions."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from packages.aura_core.config.template import TemplateRenderer
from packages.aura_core.context.execution import ExecutionContext
from packages.aura_core.engine.execution_engine import ExecutionEngine


TASK = "collect_rewards_pc"
COMPONENTS = ("daily_mission", "battle_pass", "commission_dispatch")


@pytest.fixture
def spec():
    plan = Path(__file__).resolve().parents[2] / "plans/resonance_pc"
    return yaml.safe_load((plan / "tasks/daily_rewards_pc.yaml").read_text(encoding="utf-8"))[TASK]


def check_sequence(spec, inputs, expected, *, failed_component=None, failed_field=None):
    async def run():
        engine = ExecutionEngine(SimpleNamespace(services={}, debug_mode=False), None)
        calls = []
        receipts = {
            component: {"component": component, "success": True, "returned_to_main": True}
            for component in COMPONENTS
        }
        if failed_component is not None:
            receipts[failed_component][failed_field] = False
        action_components = {
            "resonance_pc.collect_daily_mission_rewards": "daily_mission",
            "resonance_pc.collect_battle_pass_rewards": "battle_pass",
            "resonance_pc.run_commission_dispatch": "commission_dispatch",
        }

        async def execute(node, _context):
            component = action_components[node["action"]]
            calls.append(component)
            return receipts[component]

        engine.node_executor.execute_single_action = execute
        context = ExecutionContext(inputs=inputs)
        await engine.run(spec, TASK, context)
        result = await TemplateRenderer(engine.root_context, None).render(spec["returns"])
        assert tuple(calls) == expected
        assert result == {component: receipts[component] if component in expected else None
                          for component in COMPONENTS}

    asyncio.run(run())


@pytest.mark.parametrize("selected", [
    (), ("daily_mission",), ("battle_pass",), ("commission_dispatch",),
    ("daily_mission", "battle_pass"), ("daily_mission", "commission_dispatch"),
    ("battle_pass", "commission_dispatch"), COMPONENTS,
])
def test_reward_collection_executes_only_selected_stages_in_order(spec, selected):
    check_sequence(spec, {component: component in selected for component in COMPONENTS}, selected)


def test_reward_configuration_enables_commission_by_default(spec):
    defaults = {field["name"]: field["default"] for field in spec["meta"]["inputs"]}
    assert defaults == {"daily_mission": True, "battle_pass": True, "commission_dispatch": True}
    check_sequence(spec, {"daily_mission": True, "battle_pass": True}, COMPONENTS)


@pytest.mark.parametrize("failed_field", ["success", "returned_to_main"])
@pytest.mark.parametrize("failed_component, selected, expected", [
    ("daily_mission", COMPONENTS, ("daily_mission",)),
    ("daily_mission", ("daily_mission", "commission_dispatch"), ("daily_mission",)),
    ("battle_pass", COMPONENTS, ("daily_mission", "battle_pass")),
    ("battle_pass", ("battle_pass", "commission_dispatch"), ("battle_pass",)),
])
def test_unconfirmed_stage_blocks_dispatch(spec, failed_field, failed_component, selected, expected):
    inputs = {component: component in selected for component in COMPONENTS}
    check_sequence(spec, inputs, expected, failed_component=failed_component, failed_field=failed_field)
