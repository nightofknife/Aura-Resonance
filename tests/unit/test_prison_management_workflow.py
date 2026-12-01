import asyncio
from pathlib import Path

import pytest

from packages.aura_core.packaging.core.task_loader import TaskLoader
from packages.aura_core.scheduler.validation import InputValidator
from packages.aura_core.types import TaskRefResolver
from plans.resonance_pc.src.actions import prison_management_pc_actions as flow


ROOT = Path(__file__).resolve().parents[2]
OVERVIEW = flow.OVERVIEW


@pytest.fixture(scope="module")
def loader():
    return TaskLoader("resonance_pc", ROOT / "plans/resonance_pc")


def resolve(loader, ref):
    return loader.get_task_data(TaskRefResolver.resolve(ref, default_package="resonance_pc").loader_path)


class OfflineExecution:
    def __init__(self, replacements=None):
        self.calls = []
        self.replacements = replacements or {}

    async def run_task(self, ref, inputs):
        self.calls.append((ref, inputs))
        if ref in self.replacements:
            result = self.replacements[ref]
            if isinstance(result, BaseException):
                raise result
            return result
        if ref == flow.ENTER:
            return {"success": True, "page_after": OVERVIEW, "via_city": inputs["require_base"]}
        if ref == flow.EXIT:
            return {"success": True, "page_after": inputs["start_page"]}
        if ref == flow.STAGES["admit"]:
            return {"success": True, "page_state": OVERVIEW, "status": "already_full"}
        if ref == flow.STAGES["capture"]:
            return {"success": True, "returned_to_main": True, "page_after": "main", "confirmed_captured": 1}
        return {"success": True, "status": "completed", "returned_to_overview": True, "page_after": OVERVIEW}


def plan(loader, rows=None, start="main"):
    task = resolve(loader, flow._ref("run_prison_management_pc"))
    inputs = {"start_page": start}
    if rows is not None:
        inputs["stages"] = rows
    ok, parsed = InputValidator(None).validate_inputs_against_meta(task["meta"]["inputs"], inputs)
    assert ok, parsed
    return flow._validated_stages(parsed["stages"], parsed["start_page"], loader)


def test_default_visit_closes_entry_and_passes_only_stage_inputs(loader):
    execution = OfflineExecution()
    out = asyncio.run(flow.run_visit(execution, plan(loader), "main"))
    assert [x["operation"] for x in out["results"]] == ["admit", "collect_products", "inventory"]
    assert out["success"] and out["returned_to_start"]
    assert execution.calls[0] == (flow.ENTER, {"start_page": "main", "require_base": True})
    assert execution.calls[-1] == (flow.EXIT, {"start_page": "main", "via_city": True})


def test_all_visual_stages_resolve_and_compose(loader):
    requested = {
        "capture": {"max_sweeps": 1, "warrant_budget": 1, "route_id": "gp.action_summary.blade_encirclement.special_order"},
        "inspect_people": {}, "admit": {}, "facility": {"room_name": "安保中心", "operation": "upgrade", "target_level": 2,
                                   "coin_budget": 300000},
        "procurement": {"target_products": ["纯棉布料"], "reserve_quantities": {"棉花": 10}},
        "maintain_raw": {}, "collect_raw": {"room_name": "植物纤维原料车间"},
        "staff": {"room_name": "1号生产车间"}, "collect_products": {},
        "schedule": {"room_name": "1号生产车间", "recipe": "牛仔布", "duration_hours": 8},
        "verify_production": {"room_name": "1号生产车间", "recipe": "牛仔裤", "duration_hours": 2,
                              "slots": [{"row": 1, "column": 1}]},
        "read_orders": {}, "deliver_orders": {"allowed_products": ["牛仔布"], "reserve_quantities": {"牛仔布": 10}},
        "weekly_orders": {"target_products": ["牛仔布"], "accept_orders": False, "deliver_batches": 1},
        "inventory": {}, "withdraw": {"goods": ["涤纶"], "quantity_threshold": 5},
    }
    assert set(requested) == set(flow.STAGES)
    jobs = plan(loader, [{"operation": op, "inputs": params} for op, params in requested.items()])
    execution = OfflineExecution()
    result = asyncio.run(flow.run_visit(execution, jobs, "main"))
    assert result["success"] and result["returned_to_start"]
    assert [x["operation"] for x in result["results"]] == list(requested)
    assert execution.calls[1] == (flow.ENTER, {"start_page": "main", "require_base": True})
    assert execution.calls[-1] == (flow.EXIT, {"start_page": "main", "via_city": True})


@pytest.mark.parametrize("error", [
    {"success": False, "status": "uncertain", "reason": "result_missing", "returned_to_overview": False},
    {"success": True, "status": "completed", "returned_to_overview": False},
    RuntimeError("child interrupted"),
])
def test_no_later_input_after_unknown_page_and_previous_results_preserved(loader, error):
    execution = OfflineExecution({flow.STAGES["collect_products"]: error})
    report = asyncio.run(flow.run_visit(execution, plan(loader), "main"))
    assert not report["success"] and report["status"] == "partial" and report["stopped_at"] == "collect_products"
    assert report["results"][0]["operation"] == "admit" and report["page_after"] == "unknown"
    assert execution.calls[-1][0] == flow.STAGES["collect_products"]


def test_failure_with_confirmed_overview_exits_without_repeating_or_running_next_job(loader):
    failure = {"success": False, "status": "blocked", "reason": "warehouse_capacity_blocked",
               "page_after": OVERVIEW, "returned_to_overview": True}
    execution = OfflineExecution({flow.STAGES["collect_products"]: failure})
    out = asyncio.run(flow.run_visit(execution, plan(loader), "main"))
    assert out["returned_to_start"] and out["reason"] == failure["reason"]
    assert [ref for ref, _ in execution.calls] == [flow.ENTER, flow.STAGES["admit"], flow.STAGES["collect_products"], flow.EXIT]


def test_capture_disabled_can_precede_daily_work_or_leave_screen_alone(loader):
    skip = {"success": True, "status": "skipped", "reason": "disabled", "page_after": "unchanged"}
    for stages in (["capture"], ["capture", "admit"]):
        execution = OfflineExecution({flow.STAGES["capture"]: skip})
        out = asyncio.run(flow.run_visit(execution, plan(loader, [{"operation": n} for n in stages]), "main"))
        assert out["success"]
        assert (flow.ENTER in [x for x, _ in execution.calls]) == ("admit" in stages)
        if len(stages) == 1:
            assert out["page_after"] == "unchanged" and not out["returned_to_start"]


def test_single_blocked_stage_preserves_reason_and_verified_return(loader):
    failure = {"success": False, "status": "blocked", "reason": "warehouse_capacity_blocked",
               "page_after": OVERVIEW, "returned_to_overview": True}
    execution = OfflineExecution({flow.STAGES["collect_raw"]: failure})
    jobs = plan(loader, [{"operation":"collect_raw", "inputs":{"room_name":"缝纫工具原料车间"}}])
    result = asyncio.run(flow.run_visit(execution, jobs, "main"))
    assert result["status"] == "blocked" and result["returned_to_start"]
    assert result["stopped_at"] == "collect_raw" and result["reason"] == failure["reason"]


@pytest.mark.parametrize("operation,inputs,start", [
    ("withdraw", {}, "overview"), ("capture", {}, "profile"),
    ("schedule", {"room_name": "1号生产车间", "recipe": "不存在", "duration_hours": 8}, "main"),
    ("verify_production", {"room_name": "1号生产车间", "recipe": "牛仔裤", "duration_hours": 2,
                           "slots": [{"row": 1, "column": 1}] * 2}, "main"),
    ("facility", {"room_name": "餐厅", "operation": "auto_on"}, "main"),
    ("deliver_orders", {"reserve_quantities": {"涤纶": -1}}, "main"),
    ("inventory", {"goods": ["不存在商品"]}, "main"),
])
def test_reject_invalid_later_settings_before_entry(loader, operation, inputs, start):
    with pytest.raises(ValueError):
        plan(loader, [{"operation": "admit"}, {"operation": operation, "inputs": inputs}], start)


def test_invalid_last_page_does_not_claim_return(loader):
    execution = OfflineExecution({flow.EXIT: {"success": True, "page_after": "profile"}})
    out = asyncio.run(flow.run_visit(execution, plan(loader), "main"))
    assert out["status"] == "partial" and not out["returned_to_start"] and not out["success"]


def test_cancel_propagates_without_recovery_input(loader):
    execution = OfflineExecution({flow.STAGES["admit"]: asyncio.CancelledError()})
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(flow.run_visit(execution, plan(loader), "main"))
    assert [ref for ref, _ in execution.calls] == [flow.ENTER, flow.STAGES["admit"]]


def test_remote_station_runs_other_stages_without_local_mutations(loader):
    entry = {"success": True, "page_after": OVERVIEW, "via_city": False, "parked_at_base": False}
    execution = OfflineExecution({flow.ENTER: entry})
    result = asyncio.run(flow.run_visit(execution, plan(loader), "main"))
    assert flow.STAGES["admit"] not in [ref for ref, _ in execution.calls]
    assert result["returned_to_start"] and result["status"] == "partial"
    assert result["results"][0]["result"]["reason"] == "requires_yunxiuqiao"
    assert execution.calls[-1] == (flow.EXIT, {"start_page": "main", "via_city": False})


def test_real_engine_public_entry_calls_declared_children(tmp_path, monkeypatch, loader):
    import shutil
    import yaml
    from packages.aura_core.api import ACTION_REGISTRY, ActionDefinition
    from packages.aura_core.context.persistence.store_service import StateStoreService
    from packages.aura_core.observability.events import EventBus
    from packages.aura_core.scheduler.orchestrator import Orchestrator

    folder = tmp_path / "plans/resonance_pc/tasks"
    folder.mkdir(parents=True)
    shutil.copyfile(ROOT / "plans/resonance_pc/tasks/run_prison_management_pc.yaml", folder / "run_prison_management_pc.yaml")
    child_files = {}
    keys = [flow.ENTER, flow.STAGES["inventory"], flow.EXIT]
    for ref in keys:
        _, filename, name = ref.split(":")
        child_files.setdefault(filename, {})[name] = {
            "meta": {k: v for k, v in resolve(loader, ref)["meta"].items() if not k.startswith("__")},
            "steps": {"step": {"action": "offline_prison_screen",
            "params": {"name": name}}}, "returns": "{{ nodes.step.output }}",
        }
    for name, content in child_files.items():
        (folder / name).write_text(yaml.safe_dump(content, allow_unicode=True), encoding="utf-8")
    called = []

    async def screen(name):
        called.append(name)
        if name == "prison_visit_exit_pc":
            return {"success": True, "page_after": "main"}
        return {"success": True, "via_city": False, "returned_to_overview": True, "page_after": OVERVIEW}

    implementations = {"resonance_pc.run_prison_management": flow.run_prison_management, "offline_prison_screen": screen}
    registry = {key: ActionDefinition(func=func, name=key, public=True, read_only=False,
                is_async=True, service_deps={}, plugin=None) for key, func in implementations.items()}
    monkeypatch.setattr(ACTION_REGISTRY, "get", registry.get)

    async def run():
        store = StateStoreService({})
        await store.initialize()
        pause = asyncio.Event()
        pause.set()
        engine = Orchestrator(str(tmp_path), "resonance_pc", pause,
                              runtime_services={"event_bus": EventBus(), "state_store": store, "config": {}})
        return await engine.execute_task(task_file_path="tasks/run_prison_management_pc.yaml",
                         task_key="run_prison_management_pc", cid="isolated-prison-visit",
                         inputs={"start_page": "main", "stages": [{"operation": "inventory"}]})

    result = asyncio.run(run())
    assert result["status"] == "SUCCESS", result
    assert result["user_data"]["success"] and result["user_data"]["returned_to_start"]
    assert called == [ref.split(":")[-1] for ref in keys]


def test_desktop_launch_and_failed_partial_receipt(tmp_path):
    from types import SimpleNamespace
    from packages.resonance_desktop_host.host import DesktopHost
    from packages.resonance_desktop_host.tasks import prepare_tool
    from packages.resonance_desktop_host.settings import Settings

    requested = {"start_page": "overview", "stages": [{"operation": "read_orders"}]}
    request = prepare_tool(Settings(tmp_path), "prison_management", "run", requested)
    assert request.task_ref == flow._ref("run_prison_management_pc") and request.inputs == requested
    saved = {"success": False, "status": "partial", "stopped_at": "schedule",
             "results": [{"operation": "inventory", "result": {"success": True}}]}
    data = {"status": "failed", "final_result": {"framework_data": {"prison_management_result": saved}}}
    recorded = []
    host = SimpleNamespace(_progress=SimpleNamespace(finish=lambda *args: recorded.append(args)))
    DesktopHost._complete_inspector(host, request, data, {})
    assert data["task_result"] == saved
    assert recorded == [("prison_management", saved, "failed")]
