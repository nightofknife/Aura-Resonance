"""Focused checks for startup/configuration, service ownership and note rendering."""

import asyncio
from types import SimpleNamespace

import pytest

from packages.aura_core.api.registries import ServiceRegistry
from packages.aura_core.engine import node_executor
from packages.aura_game.runner import SubprocessGameRunner


def test_spawn_timeout_uses_the_workers_base_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("AURA_RUNTIME_STARTUP_TIMEOUT_SEC", raising=False)
    (tmp_path / "config.yaml").write_text("runtime:\n  startup_timeout_sec: 37\n", encoding="utf-8")
    options = {"AURA_BASE_PATH": str(tmp_path)}
    assert SubprocessGameRunner(env_overrides=options).startup_timeout_sec == 37
    assert SubprocessGameRunner(env_overrides=options, startup_timeout_sec=5).startup_timeout_sec == 5


def test_full_reset_releases_each_opted_in_instance_once_even_if_one_fails():
    registry = ServiceRegistry()
    closed = []

    class Owner:
        shutdown_on_clear = True

        def shutdown(self):
            assert not registry.get_all_services()
            closed.append(self)

    class Failing(Owner):
        def shutdown(self):
            raise RuntimeError("offline cleanup failure")

    retained = SimpleNamespace(shutdown=lambda: pytest.fail("ordinary services must keep task-scoped ownership"))
    owner = Owner()
    registry._instances.update(first=Failing(), owner=owner, alias=owner, ordinary=retained)
    registry.clear()
    registry.clear()
    assert closed == [owner]


@pytest.mark.parametrize("condition", [True, False])
@pytest.mark.parametrize("note", [None, "{{ params.value }}"])
def test_step_note_does_not_render_unneeded_params(monkeypatch, condition, note):
    events = []
    evaluations = []
    raw = {"value": "{{ inputs.value }}"}
    node = {"action": "sample", "params": raw, "when": "condition"}
    if note is not None:
        node["step_note"] = note

    class Renderer:
        def __init__(self, *args):
            pass

        async def get_render_scope(self):
            return {"inputs": {"value": "detail"}}

        async def render(self, value, scope):
            if value == "condition":
                evaluations.append("when")
                return condition
            if value is raw:
                evaluations.append("params")
                return {"value": scope["inputs"]["value"]}
            assert value == note
            evaluations.append("note")
            return scope["params"]["value"]

    async def notify(name, data):
        events.append((name, data))

    async def run_action(data, context):
        evaluations.append("action")
        return "done"

    context = SimpleNamespace(data={"nodes": {}, "inputs": {"value": "detail"}}, add_node_result=lambda *_: None)
    engine = SimpleNamespace(
        nodes={"sample": node}, node_metadata={"sample": {"execution_count": 0, "first_executed_at": None}},
        orchestrator=SimpleNamespace(plan_name="stub"), root_context=context, step_states={}, state_store=None,
        StepState=SimpleNamespace(RUNNING="running", SKIPPED="skipped", SUCCESS="success", FAILED="failed"),
        _check_pause=lambda: asyncio.sleep(0), event_callback=notify, default_node_timeout=0,
        _create_run_state=lambda state, *args, **kwargs: state, debug_mode=False,
    )
    executor = node_executor.NodeExecutor(engine)
    monkeypatch.setattr(node_executor, "TemplateRenderer", Renderer)
    monkeypatch.setattr(executor, "execute_single_action", run_action)
    asyncio.run(executor.execute_dag_node("sample", context))

    assert evaluations == (["params", "note"] if note else []) + ["when"] + (["action"] if condition else [])
    assert events[0][0] == "node.started"
    assert events[0][1].get("step_note") == ("detail" if note else None)
    assert events[-1][0] == "node.finished"
    assert events[-1][1]["status"] == ("success" if condition else "skipped")
