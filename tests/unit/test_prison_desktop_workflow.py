import asyncio
from collections import deque
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from packages.aura_game import SubprocessGameRunner
from packages.resonance_desktop_host.bridge import RunnerBridge
from packages.resonance_desktop_host.host import DesktopHost
from packages.resonance_desktop_host.settings import Settings
from packages.resonance_desktop_host.tasks import AUTO_PRISON_PROGRESS, history_row, prepare_tool, prepare_workflow
from packages.resonance_desktop.logic import (
    PC_AUTO_PRISON_MANAGEMENT_TASK_REF,
    PC_PRISON_MANAGEMENT_TASK_REF,
    prison_business_result,
    prison_continuation_detail,
)
from packages.resonance_shared.prison_management import (
    DEFAULT_PRISON_MANAGEMENT, PRISON_STAGE_TASKS, normalize_prison_management, normalize_prison_stages, prison_workflow_inputs,
)


def _enabled(tmp_path):
    settings = Settings(tmp_path)
    settings.save("game", {"use_input_bridge": True})
    settings.save("workflow", {"auto_prison_enabled": True, "enabled": ["prison_management", "trade"]})
    return Settings(tmp_path)


def _request(tmp_path):
    return prepare_workflow(_enabled(tmp_path), [{"id": "prison_management", "inputs": {}}], {})[0][0]


def _receipt(**changes):
    return {"continue_workflow": True, "returned_to_start": True, "page_after": "main",
            "status": "completed", "success": True, "reason": "", "results": [], "pending_action": None,
            "phase": "leveling", "level_before": 11, "level_after": 12, "xp_delta": 80, "fatigue_used": 0,
            "realized_net": -655000, "unverified_costs": [], "commitments": [], "next_check_at": None, **changes}


def test_workflow_migrates_order_without_enabling_prison(tmp_path):
    settings = Settings(tmp_path)
    settings.save("workflow", {"task_order": "battle,rewards,trade,close,startup", "enabled": ""})
    restored = Settings(tmp_path).get("workflow")
    assert restored["task_order"].split(",") == ["battle", "rewards", "trade", "prison_management", "close", "startup"]
    assert restored["enabled"] == ""
    assert restored["auto_prison_enabled"] is False
    assert not restored.keys() & {"prison_mode", "prison_stages", "prison_management"}
    manual = Settings(tmp_path).get("tools", "prison_management")
    assert manual["prison_management"] == DEFAULT_PRISON_MANAGEMENT
    assert manual["prison_mode"] == "management" and manual["prison_stages"] == [{"operation": "inventory"}]


def test_legacy_selection_cannot_authorize_spending_or_modify_saved_progress(tmp_path):
    settings = Settings(tmp_path)
    settings.save("game", {"use_input_bridge": True})
    draft = {**DEFAULT_PRISON_MANAGEMENT, "inventory": False, "read_orders": False}
    settings.repository.save_prison_management(draft)
    settings.storage.setValue("workflow/enabled", "prison_management,trade")
    settings.storage.sync()
    progress = tmp_path / "user-data/prison/player-1/state.json"
    progress.parent.mkdir(parents=True, exist_ok=True)
    progress.write_text('{"revision": 5}', encoding="utf-8")
    ini = Path(settings.storage.fileName())
    before = ini.read_bytes()
    upgraded = Settings(tmp_path)
    assert upgraded.startup_config()["workflow"]["enabled"] == "trade"
    assert upgraded.get("tools")["prison_management"]["prison_management"] == draft
    assert ini.read_bytes() == before
    with pytest.raises(ValueError, match="勾选"):
        prepare_workflow(upgraded, [{"id": "prison_management"}], {})
    upgraded.save("workflow", {"enabled": ["prison_management", "trade"], "prison_management": draft})
    assert not Settings(tmp_path).auto_prison_enabled()
    upgraded.save("workflow", {"auto_prison_enabled": True})
    assert Settings(tmp_path).auto_prison_enabled()
    upgraded.save("workflow", {"auto_prison_enabled": False, "enabled": ["trade"]})
    assert Settings(tmp_path).get("workflow")["enabled"] == "trade"
    assert progress.read_text(encoding="utf-8") == '{"revision": 5}'
    assert upgraded.get("tools", "prison_management")["prison_management"] == draft


def test_workflow_has_no_inputs_and_keeps_manual_drafts_separate_from_freight(tmp_path):
    settings = Settings(tmp_path)
    draft = {**DEFAULT_PRISON_MANAGEMENT, "allowed_products": ["宇航服"],
             "reserve_quantities": {"宇航服": 6}, "max_deliveries": 2}
    settings.save("workflow", {"prison_management": draft, "enabled": ["prison_management", "trade"]})
    reloaded = _enabled(tmp_path)
    assert "prison_management" not in reloaded.storage.value("workflow/enabled")
    assert "prison_management" in reloaded.get("workflow")["enabled"].split(",")
    queue, _ = prepare_workflow(reloaded, [{"id": "prison_management"}, {"id": "trade"}], {})
    assert [item.step for item in queue] == ["prison_management", "trade"]
    assert queue[0].task_ref == PC_AUTO_PRISON_MANAGEMENT_TASK_REF
    assert queue[0].label == "整顿中心自动经营" and queue[0].inputs == {}
    assert "management" not in queue[1].inputs
    assert reloaded.get("tools", "prison_management")["prison_management"] == draft
    raw = {"start_page": "overview", "stages": [{"operation": "inventory"}]}
    manual = prepare_tool(reloaded, "prison_management", "run", raw)
    assert manual.inputs == raw and manual.task_ref == PC_PRISON_MANAGEMENT_TASK_REF
    assert prepare_tool(reloaded, "prison_management", "run", {}).task_ref == PC_PRISON_MANAGEMENT_TASK_REF
    with pytest.raises(ValueError, match="未知独立任务"):
        prepare_tool(reloaded, PC_AUTO_PRISON_MANAGEMENT_TASK_REF, "run", {})


@pytest.mark.parametrize("invalid", ["true", 1, None, [], {}])
def test_workflow_requires_explicit_boolean_switch(tmp_path, invalid):
    settings = Settings(tmp_path)
    with pytest.raises(ValueError, match="布尔值"):
        settings.save("workflow", {"auto_prison_enabled": invalid})
    assert not Settings(tmp_path).auto_prison_enabled()


def test_damaged_manual_draft_is_isolated_without_rewriting_it(tmp_path):
    settings = Settings(tmp_path)
    settings.storage.setValue("workflow/prison_management", "broken-json")
    settings.storage.sync()
    upgraded = Settings(tmp_path)
    assert not upgraded.startup_config()["workflow"]["auto_prison_enabled"]
    assert "load_error" in upgraded.get("tools")["prison_management"]
    assert upgraded.storage.value("workflow/prison_management") == "broken-json"
    assert prepare_workflow(upgraded, [{"id": "rewards"}], {})[0][0].step == "rewards"


def test_product_ids_resolve_against_ordinary_order_catalog():
    import json
    from packages.resonance_desktop.paths import resolve_pc_meta_path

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
    old = reloaded.get("tools", "prison_management")
    request = prepare_tool(reloaded, "prison_management", "run", prison_workflow_inputs({}, old))
    assert request.inputs == {"start_page": "main", "stages": custom}
    assert request.task_ref == PC_PRISON_MANAGEMENT_TASK_REF
    settings.save("tools", {"prison_mode": "management"}, "prison_management")
    restored = Settings(tmp_path)
    old = restored.get("tools", "prison_management")
    assert old["prison_stages"] == custom
    assert prison_workflow_inputs({}, old) == {
        "start_page": "main", "management": daily}
    assert not restored.auto_prison_enabled()


@pytest.mark.parametrize("inputs", [
    {"start_page": "main"}, {"management": DEFAULT_PRISON_MANAGEMENT},
    {"stages": [{"operation": "inventory"}]}, {"budget": 1}, {"use_input_bridge": False},
    {"stages": []}, {"stages": None}, {"stages": {}}, {"stages": [{"operation": "bogus"}]},
    {"stages": [{"operation": "admit", "wrong": 3}]},
    {"stages": [{"operation": "admit"}, {"operation": "inspect_people", "inputs": {"wrong": 1}}]},
    {"stages": [{"operation": "schedule", "inputs": {"room_name": "1号生产车间"}}]},
    {"stages": [{"operation": "collect_products"}, {"operation": "capture"}]},
    {"stages": [{"operation": "inventory"}], "start_page": "overview"},
    {"stages": [{"operation": "inventory"}], "management": {}},
])
def test_auto_workflow_rejects_even_valid_manual_inputs_before_any_dispatch(tmp_path, inputs):
    with pytest.raises(ValueError, match="不接受任务参数"):
        prepare_workflow(_enabled(tmp_path), [{"id": "rewards"}, {"id": "prison_management", "inputs": inputs}], {})


def test_invalid_custom_change_does_not_replace_either_saved_draft(tmp_path):
    settings = Settings(tmp_path)
    before = settings.get("tools", "prison_management")
    with pytest.raises(ValueError):
        settings.save("workflow", {"prison_mode": "custom", "prison_management": {"read_orders": False},
                                   "prison_stages": [{"operation": "inspect_people", "inputs": {"unknown": 1}}]})
    assert settings.get("tools", "prison_management") == before
    settings.save("workflow", {"prison_mode": "management", "prison_stages": []})
    with pytest.raises(ValueError):
        settings.save("workflow", {"prison_mode": "custom"})
    assert settings.get("tools", "prison_management")["prison_mode"] == "management"


def test_custom_stage_validation_covers_plan_operations():
    from plans.resonance_pc.src.actions.prison_management_pc_actions import STAGES

    assert set(STAGES) == set(PRISON_STAGE_TASKS)
    rows = [
        {"operation": "capture", "inputs": {"route_id": "gp.action_summary.blade_encirclement.special_order",
                                             "max_sweeps": 1, "warrant_budget": 1}},
        {"operation": "schedule", "inputs": {"recipe": "牛仔布", "room_name": "1号生产车间", "duration_hours": 8}},
    ]
    assert normalize_prison_stages(rows) == rows


@pytest.mark.parametrize("bad", [
    {"max_deliveries": 1}, {"max_deliveries": True}, {"max_deliveries": 101},
    {"collect_products": False, "inventory": False, "read_orders": False},
    {"reserve_quantities": {"宇航服": -2}}, {"allowed_products": ["未知商品"]}, {"stages": []},
])
def test_invalid_settings_do_not_overwrite_previous_visit(tmp_path, bad):
    settings = Settings(tmp_path)
    original = deepcopy(settings.get("tools", "prison_management"))
    with pytest.raises(ValueError):
        settings.save("tools", {"prison_management": bad}, "prison_management")
    assert settings.get("tools", "prison_management") == original


@pytest.mark.parametrize("state,changes,abort", [
    ("completed", {}, False), ("partial", {"success": False, "reason": "warehouse_full"}, False),
    ("blocked", {"success": False, "continue_workflow": False}, True),
    ("failed", {}, True), ("blocked", {}, True), ("completed", {"continue_workflow": False}, True),
    ("completed", {"page_after": "unknown"}, True), ("completed", {"returned_to_start": False}, True),
    ("completed", {"pending_action": {}}, True), ("partial", {"success": False, "pending_action": {"id": "x"}}, True),
    ("completed", {"phase": "unknown"}, True), ("completed", {"success": False}, True),
])
def test_desktop_host_requires_safe_prison_business_receipt(tmp_path, state, changes, abort):
    request = _request(tmp_path)
    result = _receipt(status=state, **changes)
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
                                   {"gui_soft_stop_requested": True}, {"execution_pending": True},
                                   {"gui_item": {"task_ref": "tasks:other.yaml:other"}}])
def test_cancelled_or_unrelated_prison_receipts_cannot_advance_host_queue(tmp_path, event):
    request = _request(tmp_path)
    host = SimpleNamespace(_stopping=False, _shutdown=False, _mark_current=Mock(), _abort_workflow=Mock())
    payload = {"status": "success", "gui_item": {"task_ref": request.task_ref}, **event}
    result = _receipt()
    DesktopHost._complete_workflow_step(host, request, payload, result)
    host._abort_workflow.assert_called_once()
    host._mark_current.assert_not_called()


@pytest.mark.parametrize("framework_status,cancel_flag", [
    ("failed", {}), ("cancelled", {}), ("failed", {"gui_timeout_cancelled": True})])
def test_prison_result_event_emits_partial_business_but_never_advances_failed_workflow(tmp_path, framework_status, cancel_flag):
    request = _request(tmp_path)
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


def test_bridge_and_authorization_rechecked_on_dispatch(tmp_path):
    settings = Settings(tmp_path)
    settings.save("workflow", {"auto_prison_enabled": True})
    rows = [{"id": "rewards"}, {"id": "prison_management"}]
    with pytest.raises(ValueError, match="桥接输入器"):
        prepare_workflow(settings, rows, {})
    settings.save("game", {"use_input_bridge": True})
    request = prepare_workflow(settings, rows, {})[0][1]
    host = SimpleNamespace(_settings=settings, _workflow_active=True, _bridge=Mock())
    settings.save("game", {"use_input_bridge": False})
    with pytest.raises(ValueError, match="桥接输入器"):
        DesktopHost._dispatch_request(host, request)
    settings.save("game", {"use_input_bridge": True})
    settings.save("workflow", {"auto_prison_enabled": False})
    with pytest.raises(ValueError, match="勾选"):
        DesktopHost._dispatch_request(host, request)
    assert not host._bridge.mock_calls


@pytest.mark.parametrize("key,change,reason", [
    ("workflow/auto_prison_enabled", False, "勾选"), ("game/use_input_bridge", False, "桥接输入器"),
    ("game/target_executable_path", r"C:\Game\other.exe", "连接目标"),
])
def test_external_save_revokes_a_queued_visit(tmp_path, key, change, reason):
    settings = _enabled(tmp_path)
    request = prepare_workflow(settings, [{"id": "prison_management"}], {})[0][0]
    host = SimpleNamespace(_settings=settings, _workflow_active=True, _bridge=Mock())
    other = Settings(tmp_path)
    other.storage.setValue(key, change)
    other.storage.sync()
    with pytest.raises(ValueError, match=reason):
        DesktopHost._dispatch_request(host, request)
    assert not host._bridge.mock_calls


def test_external_enable_does_not_authorize_an_unchecked_host(tmp_path):
    local = Settings(tmp_path)
    _enabled(tmp_path)
    with pytest.raises(ValueError, match="勾选"):
        prepare_workflow(local, [{"id": "prison_management"}], {})


def test_runner_replaces_system_worker_and_rejects_override_mismatch(tmp_path):
    system, enabled = SubprocessGameRunner(startup_timeout_sec=1), SubprocessGameRunner(startup_timeout_sec=1)
    for worker in (system, enabled):
        worker.run_task = Mock(return_value={"cid": "root", "status": "queued"})
        worker.close = Mock()
    bridge = RunnerBridge(runner_factory=Mock(side_effect=[system, enabled]))
    errors = []
    bridge.on("taskFailed", errors.append)
    try:
        ref = _request(tmp_path).task_ref
        bridge.run_pc_task(ref, {})
        assert "桥接" in errors.pop()["error"] and not bridge.busy
        system.run_task.assert_not_called()
        assert system.env_overrides["AURA_GUI_INPUT_BRIDGE"] == "0"
        bridge.set_input_bridge_enabled(True)
        bridge.run_pc_task(ref, {"manual": True})
        assert "不接受任务参数" in errors.pop()["error"]
        system.close.assert_called_once()
        assert enabled.env_overrides["AURA_GUI_INPUT_BRIDGE"] == "1"
        enabled.env_overrides["AURA_GUI_INPUT_BRIDGE"] = "0"
        bridge.run_pc_task(ref, {})
        assert "桥接" in errors.pop()["error"] and not bridge.busy
        enabled.run_task.assert_not_called()
        enabled.env_overrides["AURA_GUI_INPUT_BRIDGE"] = "1"
        bridge.run_pc_task(ref, {})
        enabled.run_task.assert_called_once_with(game_name="resonance_pc", task_ref=ref, inputs={}, wait=False, timeout_sec=0.0)
        assert bridge.busy and not errors
    finally:
        bridge.close()


def test_progress_belongs_to_automatic_task_root_and_is_monotonic():
    bridge = RunnerBridge(runner_factory=Mock())
    events = []
    stream = AUTO_PRISON_PROGRESS
    bridge.on(stream.signal, events.append)
    sample = {"schema": stream.schema, "cid": "root", "message": "正在核对费用", "sequence": 1}

    def send(**changes):
        bridge._consume_events([{"name": stream.event, "payload": {**sample, **changes}}])

    try:
        bridge._current_cid = "root"
        bridge._current_item = {"task_ref": PC_PRISON_MANAGEMENT_TASK_REF}
        send()
        bridge._current_item = {"task_ref": PC_AUTO_PRISON_MANAGEMENT_TASK_REF}
        send(cid="other", sequence=9)
        send(schema="unknown", sequence=9)
        send(sequence=True)
        send(sequence=9, message={"snapshot": "private"})
        send(account_key="private")
        send()
        send(sequence=0)
        send(sequence=2)
        assert [event["payload"]["sequence"] for event in events] == [1, 2]
        assert "private" not in str(events)
    finally:
        bridge.close()


@pytest.mark.parametrize("failed_step,remaining", [("prison_management", []), ("rewards", ["close"])])
def test_even_close_on_failure_is_suppressed_after_an_unsafe_prison_visit(tmp_path, failed_step, remaining):
    queue, _ = prepare_workflow(_enabled(tmp_path), [{"id": failed_step}, {"id": "trade"}, {"id": "close"}], {})
    host = SimpleNamespace(_active=queue[0], _workflow_error="", _mark_current=Mock(), _pending=deque(queue[1:]),
                           _close_on_failure=True, _log=Mock())
    DesktopHost._abort_workflow(host, "桥接断开", {})
    assert [row.step for row in host._pending] == remaining


def test_old_receipt_or_missing_pending_evidence_never_authorizes_automatic_handoff(tmp_path):
    request = _request(tmp_path)
    for missing in ("phase", "pending_action"):
        result = _receipt()
        del result[missing]
        host = SimpleNamespace(_stopping=False, _shutdown=False, _mark_current=Mock(), _abort_workflow=Mock())
        payload = {"status": "success", "gui_item": {"task_ref": request.task_ref}}
        DesktopHost._complete_workflow_step(host, request, payload, result)
        host._abort_workflow.assert_called_once()
        host._mark_current.assert_not_called()


def test_waiting_receipt_shows_local_revisit_time_ledger_and_no_account_data():
    timestamp = 1798800440
    result = _receipt(reason="waiting", commitments=[{"owner_id": "private"}], next_check_at=timestamp)
    state, detail = prison_continuation_detail(result)
    assert state == "success"
    assert all(part in detail for part in (
        "本轮完成", "等待", "11 → 12 级", "经验 +80", "消耗疲劳 0", "-655,000 铁盟币", "在途 1 项",
        datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")))
    assert "private" not in detail
    row = history_row({"task_name": PC_AUTO_PRISON_MANAGEMENT_TASK_REF, "status": "success",
                       "final_result": {"user_data": result}})
    assert row["prison_summary"] == detail


def test_safe_partial_receipt_never_shows_a_generic_failure_or_fabricated_profit(tmp_path):
    request = _request(tmp_path)
    result = _receipt(success=False, status="partial", phase="profit", reason="budget_exhausted",
                      level_before=60, level_after=60, xp_delta=0, fatigue_used=7, realized_net=None,
                      unverified_costs=[{"trade": 335}])
    payload = {"task_name": request.task_ref, "status": "success", "gui_item": {"task_ref": request.task_ref},
               "final_result": {"user_data": result}}
    host = SimpleNamespace(_active=request, _route=lambda: {"step": request.step}, _emit=Mock(), _workflow_active=True,
                           _stopping=False, _shutdown=False, _mark_current=Mock(), _abort_workflow=Mock(), _log=Mock())
    host._complete_workflow_step = lambda *args: DesktopHost._complete_workflow_step(host, *args)
    DesktopHost._result(host, payload)
    for shown in (host._emit.call_args.args[1], history_row(payload)):
        assert "failure" not in shown and "failure_text" not in shown
        assert shown["prison_state"] == "partial"
        assert all(part in shown["prison_summary"] for part in ("部分完成", "满级经营", "资源不足", "净额待核实", "1 项成本待核实"))
    host._abort_workflow.assert_not_called()
    assert host._mark_current.call_args.args[0] == "partial"


def test_unresolved_or_incomplete_receipt_is_reported_as_pause_without_private_evidence():
    partial = _receipt(pending_action={"actor": "private-id", "operation": "upgrade"})
    row = history_row({"task_name": PC_AUTO_PRISON_MANAGEMENT_TASK_REF, "status": "success",
                       "final_result": {"user_data": partial}})
    assert "核对回执" in row["failure_text"] and "private-id" not in row["result_text"]
    assert "升级设施" in row["result_text"]


def test_ready_manual_draft_does_not_grant_auto_switch(tmp_path):
    settings = Settings(tmp_path)
    policy = {**DEFAULT_PRISON_MANAGEMENT, "allowed_products": ["宇航服"], "max_deliveries": 1}
    settings.save("tools", {"prison_management": {"prison_management": policy, "prison_mode": "management"}})
    with pytest.raises(ValueError):
        settings.save("tools", {"prison_management": {"auto_prison_enabled": True}})
    reloaded = Settings(tmp_path)
    assert reloaded.get("tools", "prison_management")["prison_management"] == policy
    assert not reloaded.auto_prison_enabled()


def test_release_history_distinguishes_actual_cash_flow_costs_and_weekly_deadlines():
    now = 1798800440
    timers = [{"kind": "room", "id": "private-room", "finish_at": now},
              {"kind": "production", "finish_at": now + 200}, {"kind": "production", "finish_at": now + 200},
              {"kind": "weekly", "finish_at": now + 86400}, {"kind": "unexpected", "finish_at": 10**50}]
    result = _receipt(reason="waiting", commitments=timers, next_check_at=now, realized_net=None,
                      ledger={"investments": 55000, "wallet_delta": -55000, "account_key": "private-user"},
                      unverified_costs=["outstanding_cost_unknown"])
    row = history_row({"task_name": PC_AUTO_PRISON_MANAGEMENT_TASK_REF, "status": "success",
                       "final_result": {"user_data": result}})
    assert "等待建设结束" in row["prison_summary"]
    report = row["result_text"]
    assert all(word in report for word in ("建设及解锁 55,000", "钱包变化 -55,000", "生产完成 × 2", "周单截止",
                                            "剩余库存及在途成本"))
    assert "private" not in report and "unexpected" not in report


@pytest.mark.parametrize("reason", ["normal_delivery_pending", "bridge_lost", "prison_account_mismatch",
                                     "pending_action", "cancelled"])
def test_conflicting_safety_evidence_overrides_success_flags(reason):
    with pytest.raises(ValueError):
        prison_continuation_detail(_receipt(reason=reason))


def test_history_recovers_nested_task_identity_and_displays_unsettled_costs():
    result = _receipt(phase="profit", level_before=60, level_after=60, xp_delta=0, realized_net=None,
                      results=[{"operation": "medical", "status": "completed"},
                               {"operation": "resolve_event", "status": "completed"}],
                      losses=800, wallet_delta=-10000, funds_delta=0, unsettled_admission_fees=300, unsettled_daily_fees=600,
                      unverified_costs=["raw_production_cost_unknown", "daily_fees_unverified"])
    row = history_row({"run": {"summary": {"task_name": PC_AUTO_PRISON_MANAGEMENT_TASK_REF, "status": "success"},
                               "detail": {"final_result": {"user_data": result}}}})
    report = row["result_text"]
    assert all(phrase in report for phrase in ("净额待核实", "库存损耗 800", "钱包变化 -10,000", "资金合计变化",
                                               "尚未结算的入住费用  300", "尚未结算的人员日费  600", "原料生产成本", "人员日费"))
    assert "已核实净额" not in report and "送医 × 1" in report and "处理停工事件 × 1" in report


def test_host_cancel_stops_following_steps_without_marking_a_normal_cancellation_as_failure(tmp_path, desktop_loop):
    _enabled(tmp_path)
    events = []
    host = DesktopHost(tmp_path, events.append, loop=desktop_loop)
    runner = SimpleNamespace(
        run_task=Mock(return_value={"status": "queued", "cid": "auto-cancel"}),
        poll_events=lambda **_: [], cancel_task=Mock(return_value={"status": "success"}),
        close_task_input=Mock(return_value=True), target_status=lambda **_: {}, list_runs=lambda **_: [],
        get_run=lambda cid: {"cid": cid, "status": "cancelled", "final_result": {"user_data": None}},
    )
    host._bridge._runner_factory = lambda: runner
    try:
        host._run_workflow({"steps": [{"id": "prison_management"}, {"id": "close"}],
                            "options": {"close_on_failure": True}})
        desktop_loop.run_until_complete(asyncio.sleep(0))
        assert host._cancel({})["accepted"]
        host._bridge.poll_current()
        desktop_loop.run_until_complete(asyncio.sleep(0))
        runner.cancel_task.assert_called_once_with("auto-cancel")
        runner.close_task_input.assert_called_once_with("auto-cancel")
        assert runner.run_task.call_count == 1 and not host._busy()
        assert host._workflow_steps["close"]["state"] == "skipped"
        assert host._workflow_steps["workflow"]["state"] == "cancelled"
        receipt = host._workflow_results["prison_management"]
        assert receipt["prison_state"] == "cancelled" and "已取消" in receipt["prison_summary"]
        assert "failure_text" not in receipt and "failure" not in receipt
    finally:
        host._bridge.close()


@pytest.mark.parametrize("visit,can_continue", [
    (_receipt(reason="waiting", next_check_at=1798800440), True),
    (_receipt(status="partial", success=False, reason="budget_exhausted"), True),
    (_receipt(pending_action={"operation": "upgrade"}), False),
    (_receipt(page_after="unknown"), False),
])
def test_full_offline_host_queue_requires_matching_drained_bridge_receipt(tmp_path, desktop_loop, visit, can_continue):
    _enabled(tmp_path)
    messages, submitted = [], []
    host = DesktopHost(tmp_path, messages.append, loop=desktop_loop)
    bridge = host._bridge

    def dispatch(*, task_ref, inputs, **kwargs):
        submitted.append((task_ref, inputs))
        return {"status": "queued", "cid": f"root-{len(submitted)}"}

    def receipt(cid, result, **extra):
        return {"status": "success", "cid": cid, "final_result": {"user_data": result}, **extra}

    runner = SimpleNamespace(
        run_task=dispatch, poll_events=lambda **_: [], list_runs=lambda **_: [], target_status=lambda **_: {},
        get_run=Mock(side_effect=[
            receipt("old", _receipt()), receipt("root-1", visit, execution_pending=True),
            receipt("root-1", visit), receipt("root-1", visit), receipt("root-2", {"success": True}),
        ]),
        close_task_input=Mock(side_effect=[False, True, True]),
    )
    bridge._runner_factory = lambda: runner
    try:
        host._run_workflow({"steps": [{"id": "prison_management", "inputs": {}}, {"id": "close"}],
                            "options": {"close_on_failure": True}})
        desktop_loop.run_until_complete(asyncio.sleep(0))
        assert submitted == [(PC_AUTO_PRISON_MANAGEMENT_TASK_REF, {})] and bridge._runner_input_bridge
        bridge.poll_current()  # another run cannot authorize handoff or close our input
        bridge.poll_current()  # root is terminal but still draining
        runner.close_task_input.assert_not_called()
        bridge.poll_current()  # worker still owns input
        assert bridge.busy and len(submitted) == 1
        bridge.poll_current()
        desktop_loop.run_until_complete(asyncio.sleep(0))
        if can_continue:
            assert submitted[-1][0] == "tasks:game_startup_pc.yaml:close_game" and len(submitted) == 2
            bridge.poll_current()
            desktop_loop.run_until_complete(asyncio.sleep(0))
        else:
            assert len(submitted) == 1
        assert not host._busy()
        steps = [row["data"] for row in messages if row.get("event") == "workflow_step"]
        assert steps[-1]["state"] == ("success" if can_continue else "failed")
        if can_continue:
            assert "本轮" in steps[-1]["detail"] and "全部启用任务已完成" not in steps[-1]["detail"]
        else:
            assert any(row["id"] == "close" and row["state"] == "skipped" for row in steps)
    finally:
        bridge.close()


@pytest.fixture(scope="module")
def staged_prison_plan(tmp_path_factory):
    from scripts.release.assemble_release_plans import collect_plan_files, stage_plan_tree, validate_selected_files

    root = Path(__file__).resolve().parents[2]
    files = collect_plan_files(root / "plans")
    validate_selected_files(files)
    selected = {relative.as_posix() for _, relative in files}
    assert all("user-data" not in path.parts and path.name != "state.json" for _, path in files)
    required = {
        "data/meta/prison_economy_pc.json", "data/meta/trailer_route_distances.json",
        "data/meta/city_travel_fatigue.json", "data/meta/prison_product_costs_pc.json",
        "data/meta/reforming_order_visual_pc.json",
        "tasks/auto_prison_management_pc.yaml", "tasks/run_prison_management_pc.yaml",
        "src/actions/auto_prison_management_pc_actions.py", "src/actions/prison_management_pc_actions.py",
        "src/services/prison/catalog.py", "src/services/prison/planner.py", "src/services/prison/ledger.py",
        "src/services/prison/workflow.py", "src/services/prison/controls.py", "src/services/prison/observation.py",
        "manifest.yaml",
    }
    paths = {f"plans/resonance_pc/{name}" for name in required}
    paths.update(item.relative_to(root).as_posix() for item in (root / "plans/resonance_pc/src/services/prison").glob("*.py"))
    assert paths <= selected
    assert not any(path.startswith("plans/resonance_pc/tools/") for path in selected)
    installed = tmp_path_factory.mktemp("prison_desktop_package")
    stage_plan_tree([(source, path) for source, path in files if path.as_posix() in paths or path.suffix == ".py"],
                    installed / "plans")
    return installed


def test_staged_desktop_plan_keeps_automatic_and_manual_task_contracts_distinct(tmp_path, staged_prison_plan):
    from packages.aura_core.packaging.core.task_loader import TaskLoader

    staged = staged_prison_plan / "plans/resonance_pc"
    loader = TaskLoader("resonance_pc", staged)
    definitions = {row["__task_ref__"]: row for row in loader.get_all_task_definitions().values()}
    assert not loader.get_task_load_errors()
    automatic = definitions[_request(tmp_path).task_ref]
    assert automatic["meta"]["role"] == "orchestration" and automatic["meta"]["concurrency"] == "exclusive"
    assert automatic["meta"]["inputs"] == []
    assert [step["action"] for step in automatic["steps"].values()] == ["resonance_pc.auto_prison_management"]
    legacy = definitions[prepare_tool(Settings(tmp_path), "prison_management", "run", {}).task_ref]
    assert {row["name"] for row in legacy["meta"]["inputs"]} == {"start_page", "management", "stages"}


def test_staged_worker_refuses_system_mode_before_observation(tmp_path, staged_prison_plan):
    from tests.unit.prison_desktop_worker_replay import StagedPrisonRunner

    runner = StagedPrisonRunner(staged_prison_plan, tmp_path)
    runner.env_overrides["AURA_GUI_INPUT_BRIDGE"] = "0"
    try:
        runner.run_task(game_name="resonance_pc", task_ref=PC_AUTO_PRISON_MANAGEMENT_TASK_REF, inputs={},
                        wait=False, timeout_sec=0)
        record, = runner.records
        assert record["mode"] == "system" and not record["requests"]
        assert record["result"]["status"] == "FAILED"
        failure = record["result"]["framework_data"]["prison_management_result"]
        assert "桥接" in failure["reason"] and failure["continue_workflow"] is False
        assert not (tmp_path / "user-data/prison").exists()
    finally:
        runner.close()


def test_staged_desktop_worker_claims_once_across_restarts(staged_prison_plan, tmp_path, desktop_loop):
    _replay_staged_desktop(staged_prison_plan, tmp_path, desktop_loop)


@pytest.mark.parametrize("scenario", ["old_bridge", "lost_receipt"])
def test_staged_prison_visit_quarantines_unsafe_handoff(staged_prison_plan, tmp_path, desktop_loop, scenario):
    import json
    from tests.unit.prison_desktop_worker_replay import StagedPrisonRunner

    _enabled(tmp_path)
    runner = StagedPrisonRunner(staged_prison_plan, tmp_path, scenario=scenario)
    host = DesktopHost(tmp_path, lambda _: None, loop=desktop_loop)
    host._bridge._runner_factory = lambda: runner

    def visit(steps):
        host._run_workflow({"steps": steps, "options": {"close_on_failure": True}})
        desktop_loop.run_until_complete(asyncio.sleep(0))
        assert host._bridge.busy
        host._bridge.poll_current()
        desktop_loop.run_until_complete(asyncio.sleep(0))
        assert not host._busy()
        return host._workflow_results["prison_management"]

    try:
        data = visit([{"id": "prison_management"}, {"id": "close"}])
        assert len(runner.records) == 1 and runner.records[0]["mode"] == "bridge"
        assert host._workflow_steps["workflow"]["state"] == "failed"
        assert host._workflow_steps["close"]["state"] == "skipped"
        if scenario == "old_bridge":
            assert "缺少整顿中心接口" in data["failure_text"] and not runner.records[0]["requests"]
            assert not (tmp_path / "user-data/prison").exists()
            return
        assert "待复核操作" in data["result_text"] and "领取事项奖励" in data["result_text"]
        assert "净额待核实" in data["result_text"] and "第 1 项" in data["result_text"]
        assert data["business"]["pending_action"]["operation"] == "claim_task"
        assert runner.records[0]["requests"][-1] == "claim_task"
        state, = (tmp_path / "user-data/prison").glob("*/state.json")
        assert json.loads(state.read_text(encoding="utf-8"))["pending_action"]["state"] == "possibly_sent"
        recovered = visit([{"id": "prison_management"}])
        assert host._workflow_steps["workflow"]["state"] == "success"
        assert not recovered["business"]["pending_action"] and "claim_task" not in runner.records[1]["requests"]
        assert json.loads(state.read_text(encoding="utf-8"))["totals"]["xp_delta"] == 10
    finally:
        host._bridge.close()


def _replay_staged_desktop(stage, home, desktop_loop):
    import json
    from tests.unit.prison_desktop_worker_replay import StagedPrisonRunner

    sent = []
    runner = StagedPrisonRunner(stage, home)
    host = DesktopHost(home, sent.append, loop=desktop_loop)
    host._bridge._runner_factory = lambda: runner
    host._settings.save("workflow", {"auto_prison_enabled": True, "enabled": ["prison_management"]})
    args = {"steps": [{"id": "prison_management", "inputs": {}}]}
    try:
        with pytest.raises(ValueError, match="桥接"):
            host._run_workflow(args)
        assert not runner.records
        host._settings.save("game", {"use_input_bridge": True})
        for expected_xp in (10, 0):
            sent.clear()
            host._run_workflow(args)
            desktop_loop.run_until_complete(asyncio.sleep(0))
            assert host._bridge.busy, sent[-6:]
            host._bridge.poll_current()
            desktop_loop.run_until_complete(asyncio.sleep(0))
            assert not host._busy()
            record = runner.records[-1]
            assert record["mode"] == "bridge"
            assert record["result"]["status"] == "SUCCESS", record["result"]
            assert record["requests"].count("claim_task") == int(expected_xp > 0)
            steps = host._workflow_steps
            assert steps["prison_management"]["state"] == "success", steps
            assert steps["workflow"]["state"] == "success"
            receipt = host._workflow_results["prison_management"]["business"]
            assert receipt["status"] == "completed" and receipt["page_after"] == "main"
            assert receipt["level_before"] == receipt["level_after"] == 11
            assert receipt["xp_delta"] == expected_xp and receipt["pending_action"] is None
            assert receipt["next_check_at"] == 1798552705
            report = host._workflow_results["prison_management"]["result_text"]
            assert "建设完工" in report and ("工票 +200" in report) == bool(expected_xp)
            assert ("领取事项奖励 × 1" in report) == bool(expected_xp)
            progress = [msg["data"]["payload"] for msg in sent if msg["event"] == "progress"
                        and msg["data"].get("name") == AUTO_PRISON_PROGRESS.event]
            assert progress and progress[0]["cid"] == steps["prison_management"]["cid"], record["events"]
            assert "桥接" in progress[0]["message"] and "下次检查" in steps["prison_management"]["detail"]
        state, = (home / "user-data/prison").glob("*/state.json")
        saved = json.loads(state.read_text(encoding="utf-8"))
        assert saved["totals"]["xp_delta"] == 10 and saved["pending_action"] is None
        return [item["result"]["user_data"] for item in runner.records]
    finally:
        host._bridge.close()
