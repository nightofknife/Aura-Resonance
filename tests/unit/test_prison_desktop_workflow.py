from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from packages.resonance_desktop_host.host import DesktopHost
from packages.resonance_desktop_host.settings import Settings
from packages.resonance_desktop_host.tasks import prepare_tool, prepare_workflow
from packages.resonance_gui.logic import PC_PRISON_MANAGEMENT_TASK_REF, prison_business_result, prison_continuation_detail
from packages.resonance_shared.prison_management import (
    DEFAULT_PRISON_MANAGEMENT, PRISON_STAGE_TASKS, normalize_prison_management, normalize_prison_stages,
)


def test_workflow_migrates_order_without_enabling_prison(tmp_path):
    settings = Settings(tmp_path)
    settings.save("workflow", {"task_order": "battle,rewards,trade,close,startup", "enabled": ""})
    restored = Settings(tmp_path).get("workflow")
    assert restored["task_order"].split(",") == ["battle", "rewards", "trade", "prison_management", "close", "startup"]
    assert restored["enabled"] == ""
    assert restored["prison_management"] == DEFAULT_PRISON_MANAGEMENT
    assert restored["prison_mode"] == "management" and restored["prison_stages"] == [{"operation": "inventory"}]


def test_workflow_settings_roundtrip_and_queue_keep_snapshot_separate_from_freight(tmp_path):
    settings = Settings(tmp_path)
    draft = {**DEFAULT_PRISON_MANAGEMENT, "allowed_products": ["宇航服"],
             "reserve_quantities": {"宇航服": 6}, "max_deliveries": 2}
    settings.save("workflow", {"prison_management": draft, "enabled": ["prison_management", "trade"]})
    reloaded = Settings(tmp_path)
    queue, _ = prepare_workflow(reloaded, [{"id": "prison_management"}, {"id": "trade"}], {})
    assert [item.step for item in queue] == ["prison_management", "trade"]
    assert queue[0].task_ref == PC_PRISON_MANAGEMENT_TASK_REF
    assert queue[0].inputs == {"start_page": "main", "management": draft}
    assert "management" not in queue[1].inputs
    queue[0].inputs["management"]["allowed_products"].clear()
    assert reloaded.get("workflow")["prison_management"] == draft
    raw = {"start_page": "overview", "stages": [{"operation": "inventory"}]}
    assert prepare_tool(reloaded, "prison_management", "run", raw).inputs == raw


def test_product_ids_resolve_against_ordinary_order_catalog():
    import json
    from packages.resonance_gui.paths import resolve_pc_meta_path

    names = json.loads(resolve_pc_meta_path("products.json", description="商品").read_text(encoding="utf-8"))
    item_id = next(key for key, name in names.items() if name == "宇航服")
    costs = json.loads(resolve_pc_meta_path("prison_product_costs_pc.json", description="配方").read_text(encoding="utf-8"))
    native_id = str(costs["products"][item_id]["native_goods_id"])
    policy = normalize_prison_management({"allowed_products": [item_id, native_id, "宇航服"], "reserve_quantities": {item_id: 7}})
    assert policy["allowed_products"] == ["宇航服"] and policy["reserve_quantities"] == {"宇航服": 7}


def test_saved_custom_mode_is_exclusive_and_retains_the_daily_draft(tmp_path):
    settings = Settings(tmp_path)
    daily = {**DEFAULT_PRISON_MANAGEMENT, "inventory": False}
    custom = [{"operation": "inspect_people"}, {"operation": "schedule", "inputs": {
        "room_name": "1号生产车间", "recipe": "牛仔布", "duration_hours": 8}},
              {"operation": "weekly_orders", "inputs": {"accept_orders": False}}]
    settings.save("workflow", {"prison_management": daily, "prison_stages": custom, "prison_mode": "custom"})
    reloaded = Settings(tmp_path)
    request = prepare_workflow(reloaded, [{"id": "prison_management"}], {})[0][0]
    assert request.inputs == {"start_page": "main", "stages": custom}
    assert request.task_ref == PC_PRISON_MANAGEMENT_TASK_REF
    settings.save("workflow", {"prison_mode": "management"})
    restored = Settings(tmp_path)
    assert restored.get("workflow")["prison_stages"] == custom
    assert prepare_workflow(restored, [{"id": "prison_management"}], {})[0][0].inputs == {
        "start_page": "main", "management": daily}


@pytest.mark.parametrize("inputs", [
    {"stages": []}, {"stages": None}, {"stages": {}}, {"stages": [{"operation": "bogus"}]},
    {"stages": [{"operation": "admit", "wrong": 3}]},
    {"stages": [{"operation": "admit"}, {"operation": "inspect_people", "inputs": {"wrong": 1}}]},
    {"stages": [{"operation": "schedule", "inputs": {"room_name": "1号生产车间"}}]},
    {"stages": [{"operation": "collect_products"}, {"operation": "capture"}]},
    {"stages": [{"operation": "inventory"}], "start_page": "overview"},
    {"stages": [{"operation": "inventory"}], "management": {}},
])
def test_custom_workflow_rejects_invalid_last_stage_before_any_dispatch(tmp_path, inputs):
    with pytest.raises(ValueError):
        prepare_workflow(Settings(tmp_path), [{"id": "rewards"}, {"id": "prison_management", "inputs": inputs}], {})


def test_invalid_custom_change_does_not_replace_either_saved_draft(tmp_path):
    settings = Settings(tmp_path)
    before = settings.get("workflow")
    with pytest.raises(ValueError):
        settings.save("workflow", {"prison_mode": "custom", "prison_management": {"read_orders": False},
                                   "prison_stages": [{"operation": "inspect_people", "inputs": {"unknown": 1}}]})
    assert settings.get("workflow") == before
    settings.save("workflow", {"prison_mode": "management", "prison_stages": []})
    with pytest.raises(ValueError):
        settings.save("workflow", {"prison_mode": "custom"})
    assert settings.get("workflow")["prison_mode"] == "management"


def test_stage_chooser_and_validation_cover_all_plan_operations():
    from packages.resonance_gui.widgets.prison_management_panel import STAGE_OPTIONS
    from plans.resonance_pc.src.actions.prison_management_pc_actions import STAGES

    assert set(STAGE_OPTIONS) == set(STAGES) == set(PRISON_STAGE_TASKS)
    rows = [{"operation": key, "inputs": deepcopy(values)} for key, (_, values) in STAGE_OPTIONS.items()]
    rows[0]["inputs"]["route_id"] = "gp.action_summary.blade_encirclement.special_order"
    next(row["inputs"] for row in rows if row["operation"] == "schedule")["recipe"] = "牛仔布"
    assert normalize_prison_stages(rows) == rows


@pytest.mark.parametrize("bad", [
    {"max_deliveries": 1}, {"max_deliveries": True}, {"max_deliveries": 101},
    {"collect_products": False, "inventory": False, "read_orders": False},
    {"reserve_quantities": {"宇航服": -2}}, {"allowed_products": ["未知商品"]}, {"stages": []},
])
def test_invalid_settings_do_not_overwrite_previous_visit(tmp_path, bad):
    settings = Settings(tmp_path)
    original = deepcopy(settings.get("workflow"))
    with pytest.raises(ValueError):
        settings.save("workflow", {"prison_management": bad, "enabled": []})
    assert settings.get("workflow") == original


@pytest.mark.parametrize("state,changes,abort", [
    ("completed", {}, False), ("partial", {"success": False, "reason": "warehouse_full"}, False),
    ("blocked", {"success": False, "continue_workflow": False}, True),
    ("failed", {}, True), ("blocked", {}, True), ("completed", {"continue_workflow": False}, True),
    ("completed", {"page_after": "unknown"}, True), ("completed", {"returned_to_start": False}, True),
])
def test_desktop_host_requires_safe_prison_business_receipt(tmp_path, state, changes, abort):
    request = prepare_workflow(Settings(tmp_path), [{"id": "prison_management"}], {})[0][0]
    result = {"continue_workflow": True, "returned_to_start": True, "page_after": "main",
              "status": state, "success": True, "reason": "", "results": [], **changes}
    host = SimpleNamespace(_stopping=False, _shutdown=False, _mark_current=Mock(),
                           _abort_workflow=Mock(), _log=Mock())
    payload = {"status": "success", "gui_item": {"task_ref": request.task_ref}}
    DesktopHost._complete_workflow_step(host, request, payload, result)
    if abort:
        host._abort_workflow.assert_called_once()
        host._mark_current.assert_not_called()
    else:
        mark, detail = prison_continuation_detail(result)
        host._mark_current.assert_called_once_with(mark, detail, payload)
        host._abort_workflow.assert_not_called()


def test_workflow_report_distinguishes_claimed_workshops_from_delivered_orders():
    state, detail = prison_continuation_detail({
        "continue_workflow": True, "returned_to_start": True, "page_after": "main", "success": True,
        "status": "completed", "results": [
            {"operation": "collect_products", "result": {"collected_count": 1}},
            {"operation": "read_orders", "result": {"orders": [{}, {}]}},
            {"operation": "inventory", "result": {"goods": [{}, {}, {}]}},
            {"operation": "deliver_orders", "result": {"delivered": [{}]}},
            {"operation": "resume_collection", "result": {"collected_count": 3}},
            {"operation": "inventory", "result": {"goods": [{}, {}]}},
        ]})
    assert state == "success"
    assert all(text in detail for text in ("3 间车间", "2 条普通订单", "已交付 1 单", "可见库存 2 种"))
    assert detail.count("车间") == detail.count("可见库存") == 1


@pytest.mark.parametrize("event", [{"status": "cancelled"}, {"gui_timeout_cancelled": True},
                                   {"gui_item": {"task_ref": "tasks:other.yaml:other"}}])
def test_cancelled_or_unrelated_prison_receipts_cannot_advance_host_queue(tmp_path, event):
    request = prepare_workflow(Settings(tmp_path), [{"id": "prison_management"}], {})[0][0]
    host = SimpleNamespace(_stopping=False, _shutdown=False, _mark_current=Mock(), _abort_workflow=Mock())
    payload = {"status": "success", "gui_item": {"task_ref": request.task_ref}, **event}
    result = {"status": "completed", "success": True, "continue_workflow": True,
              "returned_to_start": True, "page_after": "main", "results": []}
    DesktopHost._complete_workflow_step(host, request, payload, result)
    host._abort_workflow.assert_called_once()
    host._mark_current.assert_not_called()


@pytest.mark.parametrize("framework_status,cancel_flag", [
    ("failed", {}), ("cancelled", {}), ("failed", {"gui_timeout_cancelled": True})])
def test_prison_result_event_emits_partial_business_but_never_advances_failed_workflow(tmp_path, framework_status, cancel_flag):
    request = prepare_workflow(Settings(tmp_path), [{"id": "prison_management"}], {})[0][0]
    partial = {"success": False, "status": "failed", "reason": "target window could not be focused",
               "stopped_at": "enter", "page_after": "unknown", "returned_to_start": False,
               "continue_workflow": False, "results": [{"operation": "capture", "result": {"confirmed_captured": 2}}]}
    payload = {"status": framework_status, "gui_item": {"task_ref": request.task_ref}, **cancel_flag,
               "final_result": {"status": "FAILED", "error": "StopTaskException", "user_data": None,
                                "framework_data": {"prison_management_result": partial}, "failure_evidence": {}}}
    host = SimpleNamespace(_active=request, _route=lambda: {"step": request.step}, _emit=Mock(),
                           _workflow_active=True, _stopping=False, _shutdown=False, _mark_current=Mock(),
                           _abort_workflow=Mock(), _log=Mock())
    host._complete_workflow_step = lambda *args: DesktopHost._complete_workflow_step(host, *args)
    DesktopHost._result(host, payload)
    event, shown = host._emit.call_args.args
    assert event == "result" and shown["business"] == partial
    assert shown["final_result"] == payload["final_result"]
    host._abort_workflow.assert_called_once()
    host._mark_current.assert_not_called()
    if framework_status == "failed" and not cancel_flag:
        assert partial["reason"] in shown["failure_text"]
        assert partial["stopped_at"] in host._abort_workflow.call_args.args[0]


def test_public_prison_result_has_precedence_over_internal_diagnostics():
    public = {"results": [], "status": "completed", "success": True}
    envelope = {"framework_data": {"prison_management_result": {"results": [], "status": "failed"}}}
    assert prison_business_result(envelope, public) == public
    assert prison_business_result({"final_result": {"error": "startup failed"}}, {}) == {}
