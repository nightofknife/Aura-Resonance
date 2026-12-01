"""Callable prison order operations, scoped to the visible PC game client."""
from contextlib import ExitStack

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.context.persistence.persistent_data_errors import PersistentDataError
from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope

from . import _reforming_center_clicks as clicks
from . import _reforming_order_vision as ui
from . import _reforming_procurement as procurement
from . import _reforming_weekly_orders as weekly
from ._reforming_delivery_journal import DeliveryJournal
from ._reforming_order_runtime import OrderRuntime, OrderError
from .reforming_center_navigation_pc_actions import resonance_pc_open_reforming_center_room
from .runtime_preflight_pc_actions import resonance_pc_require_client_resolution


def _count(value):
    return type(value) is int and 0 <= value <= 100


def _validate(mode, options):
    applicable = {
        "read": set(),
        "deliver": {"allowed_products","reserve_quantities","max_deliveries"},
        "weekly": {"target_products","reserve_quantities","accept_orders","deliver_batches","claim_rewards"},
        "procurement": {"target_products","reserve_quantities","max_starts","max_claims"},
    }
    if mode not in applicable or not isinstance(options, dict) or options.keys() - applicable[mode]:
        raise ValueError("Invalid reforming order settings")
    products = options.get("allowed_products", options.get("target_products", []))
    reserves = options.get("reserve_quantities", {})
    if not isinstance(products, list) or any(not isinstance(s,str) or not s.strip() for s in products):
        raise ValueError("Configured products must be a list of game product names")
    available = ui.catalog()["procurement" if mode == "procurement" else "normal_requirements"]
    if set(products) - available.keys():
        raise ValueError("Configured product is missing from this order catalog")
    if not isinstance(reserves,dict) or any(not isinstance(k,str) or type(v) is not int or v < 0
                                            for k,v in reserves.items()):
        raise ValueError("Reserve quantities must be nonnegative integers by material name")
    goods = ui.catalog()["material_icons"].keys() | ui.catalog()["normal_requirements"].keys()
    if reserves.keys() - goods:
        raise ValueError("Unknown reserve material name")
    for key in options.keys() & {"max_deliveries","deliver_batches","max_starts","max_claims"}:
        if not _count(options[key]):
            raise ValueError(f"{key} must be an integer from 0 to 100")
    for key in options.keys() & {"accept_orders","claim_rewards"}:
        if type(options[key]) is not bool:
            raise ValueError(f"{key} must be a boolean")
    return products, reserves


@action_info(name="resonance_pc.reforming_order_visit", public=True,
             description="Read or operate the configured prison order cards using screenshots and visually confirmed controls.")
@requires_services(app="plans/aura_base/app", vision="plans/aura_base/vision", ocr="plans/aura_base/ocr",
                   interaction="plans/aura_base/interaction", persistent_data="core/persistent_data")
def resonance_pc_reforming_order_visit(mode: str, options: dict, app=None, vision=None, ocr=None, interaction=None,
                                      persistent_data=None):
    products, reserves = _validate(mode, options)
    journal = DeliveryJournal(persistent_data) if persistent_data is not None and mode in {"read","deliver"} else None
    runtime = OrderRuntime(app, ocr, journal)
    room = ui.PURCHASE if mode == "procurement" else ui.STATION
    scope = OperationScope(480, parent=current_operation_scope(), target=getattr(app, "target_runtime", None))
    with clicks.interaction_context(interaction, scope), ExitStack() as resources:
        resonance_pc_require_client_resolution(app=app)
        if journal:
            try:
                resources.enter_context(journal.locked())
                runtime.output["delivery_recovery"] = journal.summary()
            except (clicks.CheckedClickError,PersistentDataError,OSError) as error:
                runtime.output["reason"] = getattr(error,"reason","normal_delivery_journal_unavailable")
                if mode == "deliver" or runtime.output["reason"] == "normal_delivery_journal_busy":
                    return runtime.output
                runtime.output["delivery_recovery"] = {"error":runtime.output["reason"]}
                runtime.journal = journal = None
        try:
            initial = ui.page(runtime.frame())
            if initial != "overview":
                runtime.output.update(reason="ordinary_overview_required", page_after=initial)
                return runtime.output
            expected = "procurement" if mode == "procurement" else "station"
            if not runtime.open_shortcut(expected):
                nav = resonance_pc_open_reforming_center_room(room, max_search_steps=24, app=app,
                                                            interaction=interaction, vision=vision)
                if ui.page(runtime.frame()) != expected:
                    raise OrderError(nav.get("reason") or "order_room_unconfirmed")
            if mode == "weekly":
                weekly.run(runtime, products, options.get("accept_orders",False),
                           options.get("deliver_batches",0), options.get("claim_rewards",False), reserves)
            elif mode == "procurement":
                procurement.run(runtime, products, options.get("max_starts",0), options.get("max_claims",0), reserves)
            else:
                runtime.normal(products, reserves, options.get("max_deliveries",0))
            runtime.output.update(success=not runtime.incomplete,
                                  status="partial" if runtime.incomplete else "completed",
                                  reason="order_scan_incomplete" if runtime.incomplete else "")
        except clicks.CheckedClickError as error:
            runtime.output.update(reason=error.reason)
            if mode == "weekly" and error.reason == "weekly_level_locked":
                runtime.output.update(success=True, status="skipped")
                runtime.output["skipped"].append({"reason":error.reason})
        except (PersistentDataError,OSError) as error:
            runtime.output.update(success=False,status="failed",reason="normal_delivery_journal_unavailable",
                                  error=str(error))
        try:
            runtime.finish()
        except clicks.CheckedClickError as error:
            runtime.output.update(success=False, status="failed",
                                  reason=runtime.output["reason"] or error.reason,
                                  return_error=error.reason)
        if journal:
            if (mode == "deliver" and journal.pending and runtime.output["success"]):
                runtime.output.update(success=False,status="partial",reason="normal_delivery_needs_review")
            if (mode == "deliver" and runtime.output["success"] and runtime.output["returned_to_overview"]
                    and not journal.pending):
                try:
                    journal.close_visit()
                except (PersistentDataError,OSError) as error:
                    runtime.output.update(success=False,status="failed",reason="normal_delivery_journal_unavailable",
                                          error=str(error))
            runtime.output["delivery_recovery"] = journal.summary()
            if journal.pending:
                pending = journal.pending
                row = pending["before"]
                logger.warning("普通订单交付待核对：%s ×%s，提交前库存 %s，本轮额度 %s/%s。"
                               "记录 ID %s；可继续只读巡检，或在查实后运行「核对中断的普通订单交付」。",
                               row["product"],row["required"],row["owned"],pending["budget_used"],
                               pending["budget_limit"],pending["record_id"])
    return runtime.output


@action_info(name="resonance_pc.resolve_reforming_delivery", public=True,
             description="Resolve one identified interrupted normal order after a player's review, without game input.")
@requires_services(persistent_data="core/persistent_data")
def resonance_pc_resolve_reforming_delivery(record_id: str, outcome: str, persistent_data=None):
    if persistent_data is None:
        raise RuntimeError("缺少持久化服务")
    ledger = DeliveryJournal(persistent_data)
    try:
        with ledger.locked():
            status = ledger.resolve(record_id,outcome)
            return {"success":True,"status":status,"record_id":record_id,"outcome":outcome}
    except (clicks.CheckedClickError,PersistentDataError,OSError) as error:
        return {"success":False,"status":getattr(error,"reason","normal_delivery_journal_unavailable"),
                "record_id":record_id,"outcome":outcome}
