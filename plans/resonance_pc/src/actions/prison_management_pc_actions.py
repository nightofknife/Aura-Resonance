"""Run independent visual prison tasks in order, carrying only confirmed page state."""
from copy import deepcopy

from packages.aura_core.api import action_info
from packages.aura_core.context.execution import ExecutionContext
from packages.aura_core.engine import ExecutionEngine
from packages.aura_core.scheduler.validation import InputValidator
from packages.aura_core.types import TaskRefResolver
from packages.aura_core.utils.exceptions import StopTaskException
from packages.resonance_shared.prison_management import PRISON_STAGE_TASKS as STAGES, normalize_prison_management

from ._prison_product_schedule_ui import resolve as resolve_recipe
from .prison_production_receipt_pc_actions import _positions as production_positions
from ._prison_daily_flow import DailyVisit
from ._prison_product_snapshot import normalize_goods
from .prison_capture_pc_actions import _request as capture_request
from .prison_facility_pc_actions import facility_request
from .reforming_order_pc_actions import _validate as validate_order


def _ref(task, file=None):
    return f"tasks:{file or task}.yaml:{task}"


VISIT = "prison_visit_pc"
ENTER = _ref("prison_visit_enter_pc", VISIT)
EXIT = _ref("prison_visit_exit_pc", VISIT)
OVERVIEW = "reforming_center_overview"
ORDER_MODES = {"read_orders": "read", "deliver_orders": "deliver", "weekly_orders": "weekly",
               "procurement": "procurement"}


def _validated_stages(stages, start_page, loader):
    if stages is None:
        stages = [{"operation": name} for name in ("admit", "collect_products", "inventory")]
    if start_page not in {"main", "profile", "overview", "base_city"} or not isinstance(stages, list):
        raise ValueError("invalid prison visit request")
    validator = InputValidator(None)
    jobs = []
    for index, stage in enumerate(stages):
        if not isinstance(stage, dict) or set(stage) - {"operation", "inputs"}:
            raise ValueError(f"invalid prison stage at position {index + 1}")
        operation = stage.get("operation")
        if operation not in STAGES:
            raise ValueError(f"unknown prison operation {operation!r}")
        if operation == "capture" and (index != 0 or start_page != "main"):
            raise ValueError("抓捕必须排在首位并从列车主界面启动")
        if operation == "withdraw" and start_page not in {"main", "base_city"}:
            raise ValueError("取货需从云岫桥列车主界面或城市建筑页启动")
        ref = STAGES[operation]
        definition = loader.get_task_data(TaskRefResolver.resolve(ref, default_package="resonance_pc").loader_path)
        if not definition:
            raise ValueError(f"未注册监狱子任务 {ref}")
        inputs = stage.get("inputs", {})
        if not isinstance(inputs, dict):
            raise ValueError(f"{operation}: inputs must be an object")
        valid, normalized = validator.validate_inputs_against_meta(definition["meta"].get("inputs", []), inputs)
        if not valid:
            raise ValueError(f"{operation}: {normalized}")
        if operation in {"schedule", "verify_production"}:
            _, reason = resolve_recipe(normalized["room_name"], normalized["recipe"], normalized["duration_hours"])
            if reason:
                raise ValueError(f"排产参数无效：{reason}")
            if operation == "verify_production" and production_positions(normalized["slots"]) is None:
                raise ValueError("需要核对的生产工位必须有效且互不重复")
        elif operation == "facility":
            facility_request(**normalized)
        elif operation == "capture":
            capture_request(normalized.get("route_id", ""), normalized["max_sweeps"], normalized["warrant_budget"],
                            normalized["warrants_per_sweep"])
        elif operation in ORDER_MODES:
            validate_order(ORDER_MODES[operation], normalized)
        elif operation in {"inventory", "withdraw"}:
            normalize_goods(normalized.get("goods"))
        jobs.append((operation, ref, normalized))
    return jobs


def _overview_after(operation, result):
    if operation == "admit":
        return result.get("page_state") == OVERVIEW and result.get("success") is True
    return result.get("returned_to_overview") is True and result.get("page_after") in {OVERVIEW, "overview"}


async def run_visit(execution, jobs, start_page):
    results = []
    summary = {"success": False, "status": "failed", "results": results, "start_page": start_page,
               "page_after": "unknown", "returned_to_start": False, "reason": "", "stopped_at": None}
    if not jobs:
        return {**summary, "success": True, "status": "skipped", "reason": "no_stages"}
    local_stages = {"admit", "withdraw"}
    check_station = start_page in {"main", "base_city"} and any(name in local_stages for name, _, _ in jobs)
    entered = None
    page = "unknown"
    active = None
    try:
        for operation, ref, inputs in jobs:
            if operation != "capture" and entered is None:
                active = "enter"
                entered = await execution.run_task(ENTER, {"start_page": start_page, "require_base": check_station})
                summary["entry"] = entered
                if entered.get("success") is not True or entered.get("page_after") != OVERVIEW:
                    summary.update(stopped_at=active, reason=entered.get("reason") or "entry_unconfirmed",
                                   page_after=entered.get("page_after", "unknown"))
                    return summary
                page = OVERVIEW
            if operation in local_stages and entered.get("parked_at_base") is False:
                results.append({"operation": operation, "result": {"success": False, "status": "skipped",
                                "reason": "requires_yunxiuqiao", "page_after": OVERVIEW, "returned_to_overview": True}})
                continue
            active = operation
            page = "unknown"  # A child may send input before throwing or timing out.
            value = await execution.run_task(ref, inputs)
            if not isinstance(value, dict):
                raise ValueError("子任务缺少业务结果")
            results.append({"operation": operation, "result": value})
            if operation == "capture":
                if (value.get("status") == "skipped" and value.get("reason") == "disabled"
                        and value.get("page_after") == "unchanged" and value.get("success") is True):
                    page = "unchanged"
                    continue
                page = "main" if value.get("page_after") == "main" else "unknown"
            elif _overview_after(operation, value):
                page = OVERVIEW
            if value.get("success") is not True or page == "unknown":
                summary.update(stopped_at=active, reason=value.get("reason") or "stage_result_unconfirmed")
                break
        if entered is not None and page == OVERVIEW:
            active = "exit"
            page = "unknown"
            finish = await execution.run_task(EXIT, {"start_page": start_page, "via_city": entered["via_city"]})
            summary["exit"] = finish
            if finish.get("success") is True and finish.get("page_after") == start_page:
                page = start_page
            else:
                summary.update(stopped_at=summary["stopped_at"] or active,
                               reason=summary["reason"] or finish.get("reason") or "exit_unconfirmed")
    except Exception as exc:
        summary.update(stopped_at=summary["stopped_at"] or active, reason=summary["reason"] or str(exc),
                       error={"type": type(exc).__name__, "detail": getattr(exc, "details", None)})
    summary.update(page_after=page, returned_to_start=page == start_page)
    if entered is None and page == "unchanged" and summary["stopped_at"] is None:
        return {**summary, "success": True, "status": "skipped", "reason": "no_enabled_capture"}
    if summary["stopped_at"] is None and page == start_page and len(results) == len(jobs):
        if any(row["result"].get("success") is not True for row in results):
            did_work = any(row["result"].get("success") is True for row in results)
            summary.update(status="partial" if did_work else "blocked", reason="requires_yunxiuqiao")
        else:
            summary.update(success=True, status="completed")
    elif any(row["result"].get("success") is True for row in results):
        summary["status"] = "partial"
    elif (page == start_page and results and summary["stopped_at"] == results[-1]["operation"]
          and results[-1]["result"].get("status") == "blocked"):
        summary["status"] = "blocked"
    return summary


@action_info(name="resonance_pc.run_prison_management", public=True, read_only=False,
             description="按调用方配置串行执行独立监狱任务，保留每个环节的确认结果。")
async def run_prison_management(start_page: str, stages: list = None, management: dict = None, engine: ExecutionEngine = None,
                                context: ExecutionContext = None):
    execution = engine.bind_execution(context)
    if management is not None:
        if stages is not None:
            raise ValueError("经营目标与手动环节列表只能指定一种")
        options = normalize_prison_management(management)
        refs = {**STAGES, "enter": ENTER, "exit": EXIT,
                "resume_collection": _ref("resume_product_collection_pc", "collect_product_workshops_pc")}
        result = await DailyVisit(execution, refs, start_page, options).run()
    else:
        jobs = _validated_stages(stages, start_page, engine.orchestrator.task_loader)
        result = await run_visit(execution, jobs, start_page)
        result["continue_workflow"] = result["success"] and result["returned_to_start"] and start_page == "main"
    if not result["success"] and not result["continue_workflow"]:
        sink = getattr(engine, "root_context", None) or context
        sink.data["prison_management_result"] = deepcopy(result)
        raise StopTaskException("整顿中心经营中止：" + result["reason"], success=False,
                                details={"prison_management": result})
    return result
