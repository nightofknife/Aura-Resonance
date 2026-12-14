"""City-panel trade UI actions and auto-cycle trade flow for ResonancePc."""

from __future__ import annotations

import time
import asyncio
import contextvars
import functools
import json
import math
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from packages.aura_core.scheduler.run_control import InputNotSent, business_monotonic
from packages.aura_core.api import action_info, requires_services
from packages.aura_core.context.execution import ExecutionContext
from packages.aura_core.context.persistence.store_service import StateStoreService
from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from packages.aura_core.engine import ExecutionEngine
from packages.aura_core.observability.events import Event, EventBus
from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.observability.failure_evidence import (
    attach_evidence, evidence_from, capture_failure, collect_node_evidence,
)
from packages.aura_core.observability.runtime_trace import tracked_to_thread
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.utils.task_errors import recognition_failure
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.services._target_identity import read_target_identity
from ._bounded_observation import ObservationBudget, wait_for_observation
from ._recognition_failure import with_template_failure
from ._template_observation import capture_template_frame, observe_template
from ._navigation_templates import EXCHANGE_MENU, GLOBAL_BACK, GLOBAL_CITY_MAIN
from ._cancellable_wait import sleep_slices

from ..services.city_shop_data_pc_service import ResonancePcCityShopDataService, CityShopDataError
from ..services.resonance_pc_market_data_service import ResonancePcMarketDataService
from ..services.resonance_pc_trade_exact_solver import trade_solver_progress
from ..services.resonance_pc_trade_planner_service import (
    ResonancePcTradePlannerError,
    ResonancePcTradePlannerService,
)
from .cape_island_investment_pc_actions import (
    resonance_pc_execute_cape_island_investment_from_city_panel,
)
from .trade_goods_investment_pc_actions import (
    _INVESTMENT_PROGRESS_CALLBACK, normalize_investment_mode,
)
from .city_travel_pc_actions import resonance_pc_intercity_depart_and_wait, _normalize_pickup_interval
from ._operation_progress import (
    observe_operation, observe_worker_future, operation_progress, utc_timestamp,
)
from ._depart_button_vision import DepartButtonError, probe_depart_button, wait_depart_button
from ._city_panel_vision import CityPanelVisionError, open_city_panel, wait_city
from ._city_shop_entry import CityShopEntryError, probe_menu_template, valid_probe
from .city_shop_navigation_pc_actions import enter_resolved_city_shop
from .market_data_pc_actions import _market_request_options, resonance_pc_market_refresh
from .purchase_book_pc_actions import resonance_pc_use_purchase_books
from ._rubbish_recycling_flow import (
    execute_rubbish_recycling_from_city_panel as _execute_rubbish_recycling_from_city_panel,
    is_rubbish_recycling_arrival,
)
from ._sparkling_water_policy import validate_recovery_snapshot
from ._freight_recovery_policy import (
    select_last_water_arrival, estimate_remaining_consumption,
    plan_water_use, select_planned_water_stop, validate_bento_priority, validate_recovery_thresholds,
)
from ._freight_threshold_recovery import FreightRecoverySession
from ._freight_segment_ledger import SegmentLedger
from ._freight_receipts import _summarize_goods_investment, _summarize_negotiation_execution
from ._freight_action_journal import FreightActionJournal
from ._freight_carriage import COUNT_TASK, CarriageStock, validate_carriage_snapshot
from ._freight_fatigue_medicine import consume_fatigue_medicine
from packages.resonance_shared.freight_parameters import (
    cape_island_phase, normalize_cape_island_actions, normalize_fatigue_medicine_limits,
)
from packages.resonance_shared.freight_startup import (
    normalize_startup_refresh, passenger_startup_skip_reason, recovery_snapshot_task_input,
    startup_profile_sections, startup_profile_summary, validate_recovery_refresh, validate_startup_snapshot,
)
from packages.resonance_shared.market_proxy import DEFAULT_MARKET_REFRESH_INTERVAL_MINUTES
from ._fatigue_observation import fatigue_window_key
from ._player_data_persistence import PlayerDataPersistenceError, load_pc_user_info
from ._trade_buy_selection import (
    TradeBuySelectionError, load_product_templates, select_buy_products,
)
from ._trade_page_entry import BUY_TARGET, TradePageEntryError, open_trade_page
from ._freight_contract import (
    fixed_start_stop, integer, normalize_planning_inputs, plan_view, planning_event_data, start_mismatch,
)
from ._freight_trailer_policy import FreightTrailerPlan, validate_trailer_options
from packages.resonance_shared.passenger_parameters import normalize_passenger_settings, resolve_flyer_target
from packages.resonance_shared.carriage_parameters import normalize_carriage_pool
from ._freight_passenger_session import FreightPassengerSession
from ._passenger_startup import read_passenger_startup
from .passenger_pc_actions import PassengerPcError
from .sparkling_water_pc_actions import (
    resonance_pc_drink_sparkling_water_from_city_panel, _water_counts,
    SparklingWaterSession, load_sparkling_water_layout, _drink_sparkling_water_from_rest_menu,
)
from .trade_negotiation_pc_actions import (
    DEFAULT_NEGOTIATION_MAX_ATTEMPTS,
    MAX_NEGOTIATION_MAX_ATTEMPTS,
    NegotiationExecutionError,
    execute_bargain_to_cap,
    execute_raise_to_cap,
)
from .trade_planner_pc_actions import (
    resonance_pc_trade_plan_optimal_route,
    resonance_pc_trade_route_execution_cleanup,
    resonance_pc_trade_route_execution_init,
    resonance_pc_trade_route_execution_summary,
    resonance_pc_trade_route_execution_update,
)


class CityTradeFlowError(RuntimeError):
    """Structured UI flow error for city trade actions."""

    def __init__(self, code: str, message: str, detail: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.detail = with_template_failure(detail)

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "detail": self.detail}


def _attached_passenger_settings(enabled: bool, options: Optional[Dict[str, Any]],
                                 trade_mode: str) -> Optional[Dict[str, Any]]:
    if type(enabled) is not bool:
        raise ValueError("auto_passenger must be a boolean")
    if not enabled:
        return None
    if trade_mode != "free":
        raise ValueError("附加客运目前仅支持不定线路（free）货运")
    return normalize_passenger_settings(options)


async def _passenger_ensure_main(page_state: str, app: Any, vision: Any) -> str:
    if page_state == "city_main":
        try:
            confirmed = await tracked_to_thread(
                wait_depart_button, app=app, vision=vision, check_cancelled=_check_trade_cancelled,
                timeout_sec=5.0)
        except DepartButtonError as exc:
            _raise_error(exc.code, exc.message, exc.detail)
        if not confirmed.get("confirmed"):
            _raise_error("passenger_main_not_confirmed", "Cannot confirm city main before passenger work", confirmed)
        return page_state
    if page_state != "city_panel":
        _raise_error("passenger_start_page_unknown", "Cannot recruit from an unknown page",
                     {"page_state": page_state})
    restored = await tracked_to_thread(resonance_pc_go_city_main_direct, app=app, vision=vision)
    if restored.get("success") is not True or restored.get("page_state") != "city_main":
        _raise_error("passenger_main_not_restored", "Passenger operation needs city main", restored)
    return "city_main"


_TRADE_PROGRESS_EVENT = "task.resonance_pc_trade_progress"
_TRADE_PROGRESS_SCHEMA = "resonance_pc.trade_progress.v1"


def _log_freight_plan(plan: dict, request: dict, *, kind: str) -> None:
    """Log the route outcome, with full solver inputs and legs for debugging."""
    route = plan.get("route") or []
    summary = {key: plan.get(key) for key in (
        "planning_status", "snapshot_id", "expected_profit_exact", "expected_passenger_revenue",
        "expected_combined_profit", "expected_fatigue_used_exact",
        "remaining_expected_fatigue_exact", "books_used", "remaining_books", "stop_reason",
        "book_limit_per_stop", "profit_objective", "expected_jiaozi_net", "expected_iron_net",
        "expected_jiaozi_spent", "expected_iron_spent", "jiaozi_target_gap",
    )}
    summary["leg_count"] = len(route)
    logger.info("[FreightPlan] phase=completed kind=%s summary=%s", kind,
                json.dumps(summary, ensure_ascii=False, sort_keys=True, default=str))
    arrivals = plan.get("arrival_requirements") or {}
    if arrivals.get("message"):
        logger.warning("[FreightPlan] kind=%s %s", kind, arrivals["message"])
    if logger.is_debug_enabled():
        logger.debug("[FreightPlan] phase=inputs kind=%s inputs=%s", kind,
                     json.dumps(request, ensure_ascii=False, sort_keys=True, default=str))
        details = {key: plan.get(key) for key in (
            "assumptions", "diagnostics", "solver_stats", "arrival_requirements", "rubbish_recycling_plan",
        )}
        logger.debug("[FreightPlan] phase=solver kind=%s detail=%s", kind,
                     json.dumps(details, ensure_ascii=False, sort_keys=True, default=str))
        for index, leg in enumerate(route):
            logger.debug("[FreightPlan] phase=leg kind=%s index=%s detail=%s", kind, index,
                         json.dumps(leg, ensure_ascii=False, sort_keys=True, default=str))


class _TradeProgressReporter:
    def __init__(self, event_bus: EventBus, cid: str, loop: asyncio.AbstractEventLoop,
                 initial_sequence: int = 0):
        self._event_bus = event_bus
        self._cid = str(cid)
        self._loop = loop
        self._sequence = initial_sequence
        self._lock = threading.Lock()
        self.fields: Dict[str, Any] = {}
        self.resources: Dict[str, Any] = {"confirmed_books_used": 0,
                                         "confirmed_negotiation_fatigue": 0,
                                         "actual_fatigue": None, "actual_profit": None}
        self._total_units: Optional[int] = None
        self._completed_units: set[Tuple[Any, ...]] = set()
        self._phase_keys: set[Tuple[Any, ...]] = set()
        self.route_revision = 0
        self.operation_fields: Dict[str, Any] = {}
        self.operation_stage = "task"

    @property
    def sequence(self) -> int:
        return self._sequence

    async def emit(self, stage: str, state: str, **fields: Any) -> None:
        if not (fields.get("data") or {}).get("operation"):
            self.operation_fields = {key: value for key, value in fields.items() if key != "data"}
            self.operation_stage = stage
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
        payload = {
            "schema": _TRADE_PROGRESS_SCHEMA,
            "cid": self._cid,
            "sequence": sequence,
            "stage": str(stage),
            "state": str(state),
            "timestamp": utc_timestamp(),
        }
        payload.update(self.fields)
        payload.update({key: value for key, value in fields.items() if value is not None})
        data = dict(payload.get("data") or {})
        is_operation = isinstance(data.get("operation"), dict)
        summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
        planning_status = summary.get("planning_status") or summary.get("status")
        if (stage == "planning" and state == "completed" and data.get("city_visits")
                and planning_status in {None, "ok", "planned"} and not is_operation):
            self.route_revision += 1
            self._total_units = (1 + len((data.get("reposition") or {}).get("route") or [])
                                 + sum(phase["status"] == "waiting"
                                       for visit in data["city_visits"] for phase in visit["phases"]))
            self._completed_units = {("preparation",)}
            self._phase_keys = {(phase["key"], visit["city_index"])
                                for visit in data["city_visits"] for phase in visit["phases"]
                                if phase["status"] == "waiting"}
        if self._total_units is not None:
            if stage == "reposition" and state == "completed" and not is_operation:
                self._completed_units.add((stage, (data.get("reposition") or {}).get("leg_index")))
            elif stage in {"arrival", "investment", "cape_island_income", "cape_island_garbage", "cape_island_visit",
                           "trade_goods_investment", "rubbish_recycling", "sparkling_water", "black_moon_local_purchase", "passenger_recruit", "passenger_settlement",
                           "sell", "books", "buy", "travel", "final_sale", "bento", "fatigue_medicine"} and state in {"completed", "skipped"} and not is_operation:
                key = (stage, payload.get("city_index"))
                if key in self._phase_keys:
                    self._completed_units.add(key)
                if stage == "arrival" and state == "completed" and type(payload.get("city_index")) is int:
                    self._completed_units.add(("travel", payload["city_index"] - 1))
            completed = len(self._completed_units)
            if stage == "task" and state == "completed" and not is_operation:
                completed = self._total_units
            data["progress"] = {"completed_units": min(completed, self._total_units),
                                "total_units": self._total_units}
        data.setdefault("resources", dict(self.resources))
        data["route_revision"] = self.route_revision
        payload["data"] = data
        try:
            await self._event_bus.publish(Event(name=_TRADE_PROGRESS_EVENT, payload=payload))
        except Exception as exc:  # noqa: BLE001
            logger.warning("PC trade progress event could not be published: %s", exc)

    def emit_from_worker(self, stage: str, state: str, **fields: Any) -> None:
        try:
            future = asyncio.run_coroutine_threadsafe(self.emit(stage, state, **fields), self._loop)
            if (fields.get("data") or {}).get("operation"):
                future.add_done_callback(observe_worker_future)
            else:
                future.result(timeout=2.0)
        except Exception as exc:  # noqa: BLE001
            logger.warning("PC trade worker progress could not be scheduled: %s", exc)


_ACTIVE_PROGRESS_REPORTER: contextvars.ContextVar[_TradeProgressReporter | None] = contextvars.ContextVar(
    "resonance_pc_trade_progress_reporter",
    default=None,
)
_WORKER_PROGRESS_CONTEXT: contextvars.ContextVar[Dict[str, Any]] = contextvars.ContextVar(
    "resonance_pc_trade_worker_context",
    default={},
)


def _sleep_with_cancel(duration: float) -> None:
    """Keep UI settling waits responsive without interrupting held gestures."""
    sleep_slices(duration, sleep=time.sleep, check_cancelled=_check_trade_cancelled)


def _with_trade_progress(func: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        event_bus = kwargs.get("event_bus")
        context = kwargs.get("context")
        cid = ""
        if isinstance(context, ExecutionContext):
            cid = str(context.data.get("cid") or "")
        reporter = None
        if event_bus is not None and cid:
            reporter = _TradeProgressReporter(event_bus, cid, asyncio.get_running_loop())
        token = _ACTIVE_PROGRESS_REPORTER.set(reporter)
        if reporter is not None:
            reporter.fields.update(trade_mode=kwargs.get("trade_mode", "free"),
                                   request_kind="preview" if "preview" in func.__name__ else "run")
        try:
            if reporter is not None:
                await reporter.emit("task", "started")
            def operation_observer(operation: Dict[str, Any]) -> None:
                stage = operation["key"].split(".", 1)[0]
                if stage in {"travel", "sparkling_water", "bento", "fatigue_medicine"} and reporter.operation_stage == "reposition":
                    stage = "reposition"
                _report_worker(stage, "progress", data={"operation": operation})

            with operation_progress(operation_observer if reporter is not None else None):
                result = await func(*args, **kwargs)
            if (isinstance(result, dict) and result.get("success") is False
                    and str(result.get("status") or "").lower() in {"failed", "error"}
                    and "preview" not in func.__name__):
                await capture_failure(result, origin="business_result", metadata={
                    "error_code": result.get("reason") or "trade_failed",
                })
            if reporter is not None:
                failed = (result.get("success") is False or
                          str(result.get("status") or "").lower() in {"failed", "blocked", "error", "cancelled"})
                terminal = result.get("status") if result.get("status") in {"blocked", "cancelled"} else "failed" if failed else "completed"
                await reporter.emit("task", terminal, data={"status": result.get("status")})
            return result
        except (Exception, asyncio.CancelledError) as exc:
            if isinstance(exc, asyncio.CancelledError) or (
                isinstance(exc, CityTradeFlowError) and exc.code == "trade_cancelled"
            ):
                if reporter is not None:
                    try:
                        await reporter.emit("task", "cancelled", data={"status": "cancelled"})
                    except (Exception, asyncio.CancelledError):
                        logger.debug("PC trade cancellation progress could not be reported", exc_info=True)
                raise
            if "preview" not in func.__name__:
                await capture_failure(exc, origin="action_boundary")
            if reporter is not None:
                await reporter.emit(
                    "task",
                    "failed",
                    data={"error_type": type(exc).__name__, "message": str(exc)},
                )
            raise
        finally:
            _ACTIVE_PROGRESS_REPORTER.reset(token)

    return wrapper


def _report_worker(stage: str, state: str, **fields: Any) -> None:
    reporter = _ACTIVE_PROGRESS_REPORTER.get()
    if reporter is None:
        return
    context = dict(_WORKER_PROGRESS_CONTEXT.get() or reporter.operation_fields)
    context.update(fields)
    if stage == "negotiation" and state == "completed":
        used = (fields.get("data") or {}).get("actual_fatigue_used")
        if type(used) is int:
            reporter.resources["confirmed_negotiation_fatigue"] += used
    reporter.emit_from_worker(stage, state, **context)


_SHOP_MENU_REGION = [720, 280, 280, 420]
_BUY_BUTTON_TEMPLATE = "templates/" + BUY_TARGET[0]
_BUY_BUTTON_REGION = list(BUY_TARGET[1])
_BUY_BUTTON_THRESHOLD = BUY_TARGET[2]
# Native title crop [878, 91, 90, 26] from
# artifacts/auto_cycle_trade_600_20260706_173232/current_buy_fail.png.
_BUY_CONFIRM_PANEL_TEMPLATE = "templates/commerce/trade/buy/preview_title.png"
_BUY_CONFIRM_PANEL_REGION = [850, 80, 180, 60]
_BUY_CONFIRM_PANEL_THRESHOLD = 0.86
_BUY_CONFIRM_BUTTON_REGION = [900, 620, 330, 70]
_SELL_ALL_REGION = [1140, 80, 110, 50]
_SELL_ALL_TEMPLATE = "templates/commerce/trade/sell/all_button.png"
_SELL_BUTTON_REGION = [1000, 630, 120, 40]

_BACK_POINT = (82, 37)
_CITY_MAIN_POINT = (198, 37)
_BACK_BUTTON_TEMPLATE = GLOBAL_BACK.path
_CITY_MAIN_BUTTON_TEMPLATE = GLOBAL_CITY_MAIN.path
_BACK_BUTTON_REGION = list(GLOBAL_BACK.roi)
_CITY_MAIN_BUTTON_REGION = list(GLOBAL_CITY_MAIN.roi)
_NAV_BUTTON_THRESHOLD = GLOBAL_BACK.threshold
_NAV_BUTTON_TIMEOUT_SEC = 3.0
_NAV_BUTTON_INTERVAL_SEC = 0.4
_SHOP_MENU_READY_TEMPLATE = EXCHANGE_MENU.path
_SHOP_MENU_READY_REGION = list(EXCHANGE_MENU.roi)
_SHOP_MENU_READY_THRESHOLD = EXCHANGE_MENU.threshold
_SHOP_MENU_READY_TIMEOUT_SEC = 15.0
_SHOP_MENU_READY_INTERVAL_SEC = 0.3
_SHOP_MENU_READY_STABLE_MATCHES = 2
_SHOP_NODE_X = 1160
_SHOP_NODE_FIRST_Y = 324
_SHOP_NODE_GAP_Y = 83
_SETTLEMENT_EXIT_POINT = (640, 620)
_BUY_SCROLL_START = (670, 450)
_BUY_SCROLL_END = (670, 200)

_BUY_SETTLEMENT = {
    "template": "templates/commerce/trade/settlement/buy_scale_badge.png",
    "region": [520, 240, 320, 320],
}
_SELL_SETTLEMENT = {
    "template": "templates/commerce/trade/settlement/sell_scale_badge.png",
    "region": [930, 240, 300, 300],
}


def _raise_error(code: str, message: str, detail: Optional[Dict[str, Any]] = None) -> None:
    raise CityTradeFlowError(code=code, message=message, detail=detail)


def _strict_integer(name: str, value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        normalized = Fraction(str(value).strip())
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if normalized.denominator != 1:
        raise ValueError(f"{name} must be an integer")
    return int(normalized)


def _coerce_region(region: Any) -> Tuple[int, int, int, int]:
    if not isinstance(region, (list, tuple)) or len(region) != 4:
        _raise_error("invalid_region", "region must be [x, y, w, h]", {"region": region})
    return (int(region[0]), int(region[1]), int(region[2]), int(region[3]))


def _normalize_text(text: Any) -> str:
    import re

    return re.sub(r"[\s\u3000\|:：,，。.!！?？（）()\[\]【】<>《》'\"`~\-]+", "", str(text)).lower()


def _capture_text_items(app: Any, ocr: Any, region: List[int] | Tuple[int, int, int, int]) -> List[Dict[str, Any]]:
    started_at = time.monotonic()
    region_tuple = _coerce_region(region)
    capture = app.capture(rect=region_tuple)
    if not capture.success:
        _raise_error("capture_failed", "failed to capture screen region", {"region": list(region_tuple)})
    multi = ocr.recognize_all(source_image=capture.image)
    items: List[Dict[str, Any]] = []
    observations: List[Dict[str, Any]] = []
    for item in getattr(multi, "results", []) or []:
        text = str(getattr(item, "text", "") or "")
        center = getattr(item, "center_point", None)
        rect = getattr(item, "rect", None)
        payload: Dict[str, Any] = {
            "text": text,
            "norm_text": _normalize_text(text),
            "confidence": float(getattr(item, "confidence", 0.0) or 0.0),
        }
        if center and len(center) == 2:
            payload["center"] = [int(region_tuple[0] + int(center[0])), int(region_tuple[1] + int(center[1]))]
        if rect and len(rect) == 4:
            payload["rect"] = [
                int(region_tuple[0] + int(rect[0])),
                int(region_tuple[1] + int(rect[1])),
                int(rect[2]),
                int(rect[3]),
            ]
        observations.append({**payload, "ignored_empty_normalized": not bool(payload["norm_text"])})
        if payload["norm_text"]:
            items.append(payload)
    logger.info(
        "[TradeOCR] region=%s elapsed_sec=%.3f observations=%s context=%s",
        list(region_tuple), time.monotonic() - started_at,
        observations, dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    items.sort(key=lambda row: float(row.get("confidence") or 0.0), reverse=True)
    return items


def _find_text_hit(
    app: Any,
    ocr: Any,
    text: str,
    region: List[int] | Tuple[int, int, int, int],
    *,
    match_mode: str = "contains",
) -> Optional[Dict[str, Any]]:
    wanted = _normalize_text(text)
    if not wanted:
        return None
    for item in _capture_text_items(app, ocr, region):
        norm = str(item.get("norm_text") or "")
        if not norm:
            continue
        if match_mode == "exact":
            matched = norm == wanted
        else:
            matched = wanted in norm or norm in wanted
        if matched and isinstance(item.get("center"), list) and len(item["center"]) == 2:
            return item
    return None


def _wait_for_text_hit(
    app: Any,
    ocr: Any,
    texts: List[str] | Tuple[str, ...],
    region: List[int] | Tuple[int, int, int, int],
    *,
    timeout_sec: float = 3.0,
    interval_sec: float = 0.3,
) -> Optional[Dict[str, Any]]:
    deadline = business_monotonic(time.monotonic) + max(float(timeout_sec), 0.0)
    options = list(texts)
    while True:
        _check_trade_cancelled()
        for text in options:
            hit = _find_text_hit(app, ocr, text, region)
            if hit is not None:
                hit["marker"] = text
                return hit
        if business_monotonic(time.monotonic) >= deadline:
            return None
        _sleep_with_cancel(max(float(interval_sec), 0.05))


def _click_hit(app: Any, hit: Dict[str, Any]) -> Dict[str, Any]:
    center = hit.get("center")
    if not isinstance(center, list) or len(center) != 2:
        return {"clicked": False, "reason": "missing_center", "hit": hit}
    x, y = int(center[0]), int(center[1])
    _check_trade_cancelled()
    app.click(x=x, y=y)
    return {"clicked": True, "x": x, "y": y, "text": hit.get("text"), "marker": hit.get("marker")}


def _click_with_fresh_match(app, hit, budget, reobserve):
    while budget.active() and hit.get("found"):
        try:
            return hit, _click_hit(app, hit)
        except InputNotSent:
            hit = reobserve()
    return hit, {"clicked": False, "reason": "template_not_found"}


def _check_trade_cancelled() -> None:
    if is_current_task_cancel_requested():
        _raise_error("trade_cancelled", "Trade input cancelled", {})


def _wait_and_click_text(
    app: Any,
    ocr: Any,
    texts: List[str] | Tuple[str, ...],
    region: List[int] | Tuple[int, int, int, int],
    *,
    timeout_sec: float = 3.0,
    interval_sec: float = 0.3,
) -> Dict[str, Any]:
    deadline = business_monotonic(time.monotonic) + max(float(timeout_sec), 0.)
    while True:
        hit = _wait_for_text_hit(app, ocr, texts, region, timeout_sec=max(0., deadline - business_monotonic(time.monotonic)),
                                 interval_sec=interval_sec)
        if hit is None:
            return {"clicked": False, "reason": "text_not_found", "texts": list(texts), "region": list(region)}
        try:
            return _click_hit(app, hit)
        except InputNotSent:
            if business_monotonic(time.monotonic) >= deadline:
                return {"clicked": False, "reason": "text_not_found", "texts": list(texts), "region": list(region)}


def _match_template(
    app: Any,
    vision: Any,
    template: str,
    region: List[int] | Tuple[int, int, int, int],
    threshold: float,
) -> Dict[str, Any]:
    region_tuple = _coerce_region(region)
    template_path = Path(__file__).resolve().parents[2] / template
    result = observe_template(
        app=app, vision=vision, template=template_path, region=region_tuple,
        threshold=threshold, check_cancelled=_check_trade_cancelled, require_center=True,
    )
    result["template"] = template
    if not result["valid"]:
        _raise_error("trade_template_observation_failed", "trade template observation is unknown", result)
    return result


def _wait_template(
    app: Any,
    vision: Any,
    template: str,
    region: List[int],
    *,
    threshold: float = 0.82,
    timeout_sec: float = 3.0,
    interval_sec: float = 0.3,
    _budget: Optional[ObservationBudget] = None,
    _observe: Optional[Callable[[], dict]] = None,
) -> Dict[str, Any]:
    budget = _budget if _budget is not None else ObservationBudget(
        timeout_sec, monotonic=time.monotonic, check_cancelled=_check_trade_cancelled,
        immediate_first_probe=True,
    )
    result = wait_for_observation(
        observe=_observe or (lambda: _match_template(app, vision, template, region, threshold)),
        accept=lambda value: value.get("valid") is True and (
            value.get("found") is True or value.get("stop_wait") is True),
        budget=budget, poll_seconds=max(float(interval_sec), 0.05), sleep=_sleep_with_cancel,
    )
    if result.matched:
        return result.value
    return {"valid": False, "found": None, "confidence": None, "reason": "observation_timeout",
            "template": template, "region": list(region), "last_match": result.value,
            "timeout_sec": timeout_sec}


def _probe_shop_menu(app: Any, vision: Any) -> Dict[str, Any]:
    try:
        return probe_menu_template(
            app=app, vision=vision,
            template=Path(__file__).resolve().parents[2] / _SHOP_MENU_READY_TEMPLATE,
            region=_SHOP_MENU_READY_REGION, threshold=_SHOP_MENU_READY_THRESHOLD,
            check_cancelled=_check_trade_cancelled,
        )
    except CityShopEntryError as exc:
        _raise_error(exc.code, exc.message, exc.detail)


def _enter_exchange(*, city_name: str, app: Any, vision: Any, city_shop_data: Any) -> Dict[str, Any]:
    point = city_shop_data.resolve_shop_point(city_name=city_name, shop_name="交易所")
    observe_operation("city_trade.enter", "进入交易所", "started", city_name=city_name)
    try:
        entry = enter_resolved_city_shop(
            point, app=app, vision=vision, check_cancelled=_check_trade_cancelled,
        )
    except CityShopEntryError as exc:
        if exc.code == "city_shop_entry_timeout":
            _raise_error("shop_menu_not_ready", exc.message, {
                **exc.detail, **recognition_failure("进入交易所", "交易所菜单", "template", "timeout",
                                                    timeout_sec=exc.detail.get("timeout_sec")),
            })
        _raise_error(exc.code, exc.message, exc.detail)
    match = entry["last_observation"]["menu"]
    ready = {**entry, "entry_type": "exchange", "point": point,
             "stable_matches": _SHOP_MENU_READY_STABLE_MATCHES, "match": match, "last_match": match}
    observe_operation("city_trade.enter", "交易所菜单已确认", "completed", city_name=city_name, menu_confirmed=True)
    return {"success": True, "page_state": "shop_page", "click": point, "menu_ready": ready}


def _confirmed_return_menu(value: Any, *sources: str) -> bool:
    return (isinstance(value, dict) and value.get("source") in sources
            and value.get("success") is True and value.get("page_state") == "shop_page"
            and type(value.get("stable_matches")) is int
            and value["stable_matches"] >= _SHOP_MENU_READY_STABLE_MATCHES)


def _wait_for_shop_menu_ready(
    app: Any,
    vision: Any,
    *,
    timeout_sec: float = _SHOP_MENU_READY_TIMEOUT_SEC,
    interval_sec: float = _SHOP_MENU_READY_INTERVAL_SEC,
    stable_matches: int = _SHOP_MENU_READY_STABLE_MATCHES,
) -> Dict[str, Any]:
    required_stable_matches = max(int(stable_matches), 1)
    budget = ObservationBudget(timeout_sec, monotonic=time.monotonic,
                               check_cancelled=_check_trade_cancelled, immediate_first_probe=True)
    consecutive_matches = 0
    poll = 0
    last_match: Dict[str, Any] = {
        "found": False,
        "template": _SHOP_MENU_READY_TEMPLATE,
        "region": list(_SHOP_MENU_READY_REGION),
    }
    def observe():
        nonlocal poll
        poll += 1
        return _probe_shop_menu(app, vision)

    def accept(value):
        nonlocal consecutive_matches
        if valid_probe(value) and value.get("found"):
            consecutive_matches += 1
        else:
            consecutive_matches = 0
        logger.info(
            "[TradeShopMenuReady] poll=%s found=%s confidence=%.4f stable=%s/%s",
            poll,
            bool(value.get("found")),
            float(value.get("confidence") or 0.0),
            consecutive_matches,
            required_stable_matches,
        )
        return consecutive_matches >= required_stable_matches

    result = wait_for_observation(observe=observe, accept=accept, budget=budget,
                                  poll_seconds=max(float(interval_sec), 0.05), sleep=_sleep_with_cancel)
    last_match = result.value or last_match
    if result.matched:
        return {
            "success": True, "page_state": "shop_page", "polls": poll,
            "stable_matches": consecutive_matches, "template": _SHOP_MENU_READY_TEMPLATE,
            "region": list(_SHOP_MENU_READY_REGION), "threshold": _SHOP_MENU_READY_THRESHOLD,
            "match": last_match,
        }
    _raise_error(
        "shop_menu_not_ready",
        "trade shop menu template was not detected stably before timeout",
        {
            "polls": poll, "stable_matches": consecutive_matches,
            "required_stable_matches": required_stable_matches,
            "timeout_sec": max(float(timeout_sec), 0.0), "template": _SHOP_MENU_READY_TEMPLATE,
            "region": list(_SHOP_MENU_READY_REGION), "threshold": _SHOP_MENU_READY_THRESHOLD,
            "last_match": last_match,
        },
    )


def _settlement_frame_matcher(app, vision, *regions):
    """Capture the union once. The returned matcher owns only this observation round."""
    left = min(x for x, _, _, _ in regions)
    top = min(y for _, y, _, _ in regions)
    right = max(x + width for x, _, width, _ in regions)
    bottom = max(y + height for _, y, _, height in regions)
    frame = capture_template_frame(app=app, region=(left, top, right - left, bottom - top),
                                   check_cancelled=_check_trade_cancelled)
    plan_root = Path(__file__).resolve().parents[2]

    def match(template, region, threshold, *, require_center=False):
        x, y, width, height = region
        crop = {**frame, "region": tuple(region)}
        if frame["valid"]:
            crop["image"] = frame["image"][y - top:y - top + height, x - left:x - left + width]
        return observe_template(
            app=app, vision=vision, template=plan_root / template,
            region=region, threshold=threshold, check_cancelled=_check_trade_cancelled,
            frame=crop, require_center=require_center,
        )

    return match


def _observe_buy_outcome(app, vision, *, threshold=0.82, check_button=False):
    """Observe the mutually exclusive purchase outcomes from one client frame."""
    regions = [_BUY_SETTLEMENT["region"], _BUY_CONFIRM_PANEL_REGION]
    if check_button:
        regions.append(_BUY_CONFIRM_BUTTON_REGION)
    match = _settlement_frame_matcher(app, vision, *regions)
    return _match_buy_outcome(match, threshold=threshold, check_button=check_button)


def _match_buy_outcome(match, *, threshold, check_button=False):
    """A preview must not authorize a settlement dismissal, even on a retry."""
    settlement = match(_BUY_SETTLEMENT["template"], _BUY_SETTLEMENT["region"], threshold)
    if not settlement["valid"]:
        return settlement
    panel = match(_BUY_CONFIRM_PANEL_TEMPLATE, _BUY_CONFIRM_PANEL_REGION, _BUY_CONFIRM_PANEL_THRESHOLD)
    if not panel["valid"] or (settlement["found"] and panel["found"]):
        return {"valid": False, "found": None, "settlement": settlement, "preview": panel,
                "reason": "buy_outcome_conflict" if panel["valid"] else "buy_preview_unknown"}
    if panel["found"]:
        settlement["confirm_panel"] = panel
        if check_button:
            settlement["confirm_button"] = match(
                _BUY_BUTTON_TEMPLATE, _BUY_CONFIRM_BUTTON_REGION, _BUY_BUTTON_THRESHOLD, require_center=True,
            )
    return settlement


def _observe_buy_preview(app, vision, *, button=False):
    # The preview reuses the underlying buy button. A title seen in a previous
    # frame cannot authorize a click, even when retrying a known-unsent input.
    outcome = _observe_buy_outcome(app, vision, check_button=button)
    control = outcome.get("confirm_button" if button else "confirm_panel")
    if not outcome["valid"] or (control and not control["valid"]):
        _raise_error("trade_template_observation_failed", "Purchase preview is unknown", outcome)
    if outcome["found"]:
        return {"valid": True, "found": False, "stop_wait": True, "reason": "settlement_visible"}
    return control or {"valid": True, "found": False}


def _wait_settlement_template(app, vision, template, region, *, threshold, timeout_sec,
                              interval_sec=0.3, _budget=None, stop_on_buy_preview=False):
    budget = _budget if _budget is not None else ObservationBudget(
        timeout_sec, monotonic=time.monotonic, check_cancelled=_check_trade_cancelled,
        immediate_first_probe=True,
    )

    def observe():
        if template == _BUY_SETTLEMENT["template"]:
            return _observe_buy_outcome(app, vision, threshold=threshold)
        return observe_template(
            app=app, vision=vision, template=Path(__file__).resolve().parents[2] / template,
            region=_coerce_region(region), threshold=threshold, check_cancelled=_check_trade_cancelled,
        )

    result = wait_for_observation(
        observe=observe,
        # After submission a lingering preview may fade. Only the initial wait
        # may return early to hand the preview to the confirmation flow.
        accept=lambda value: not value["valid"] or value["found"] is True
        or (stop_on_buy_preview and "confirm_panel" in value),
        budget=budget, poll_seconds=max(float(interval_sec), 0.05), sleep=_sleep_with_cancel,
    )
    # A timely valid negative remains evidence after the presence-wait elapses.
    # A late observation/classification cannot establish presence or absence.
    last = result.value or {"valid": False, "found": None, "reason": "observation_timeout"}
    if not result.in_time:
        return {"valid": False, "found": None, "reason": "observation_timeout", "last_match": last}
    return last


def _wait_settlement_exit(app, vision, cfg, *, threshold, budget, allow_retry):
    settlement_region = _coerce_region(cfg["region"])
    menu_region = _coerce_region(_SHOP_MENU_READY_REGION)
    is_buy = cfg["template"] == _BUY_SETTLEMENT["template"]
    regions = [settlement_region, menu_region]
    if is_buy:
        regions.append(_BUY_CONFIRM_PANEL_REGION)
    stable = 0

    def observe():
        match = _settlement_frame_matcher(app, vision, *regions)
        settlement = (_match_buy_outcome(match, threshold=threshold) if is_buy
                      else match(cfg["template"], settlement_region, threshold))
        if settlement["valid"] and not settlement["found"] and "confirm_panel" not in settlement:
            settlement["shop_menu"] = match(_SHOP_MENU_READY_TEMPLATE, menu_region, _SHOP_MENU_READY_THRESHOLD)
        return settlement

    def accept(value):
        nonlocal stable
        # Each hit proves both that the report is gone and that the menu is present.
        stable = stable + 1 if value.get("shop_menu", {}).get("found") is True else 0
        value["stable_matches"] = stable
        return (allow_retry and value["found"] is True) or stable >= _SHOP_MENU_READY_STABLE_MATCHES

    result = wait_for_observation(observe=observe, accept=accept, budget=budget,
                                  poll_seconds=0.15, sleep=_sleep_with_cancel)
    if result.matched or (result.in_time and result.value["found"] is True):
        return result.value
    return {"valid": False, "found": None, "reason": "shop_menu_not_confirmed" if result.in_time
            else "observation_timeout", "last_match": result.value}


def _close_settlement(
    app: Any,
    vision: Any,
    kind: str,
    *,
    timeout_sec: float = 3.0,
    threshold: float = 0.82,
    stop_on_buy_preview: bool = False,
) -> Dict[str, Any]:
    cfg = _BUY_SETTLEMENT if str(kind) == "buy" else _SELL_SETTLEMENT
    logger.info(
        "[TradeSettlement] phase=wait kind=%s template=%s region=%s threshold=%.2f timeout_sec=%.1f context=%s",
        kind,
        cfg["template"],
        cfg["region"],
        float(threshold),
        float(timeout_sec),
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    first_budget = ObservationBudget(timeout_sec, monotonic=time.monotonic,
                                     check_cancelled=_check_trade_cancelled, immediate_first_probe=True)
    first = _wait_settlement_template(
        app,
        vision,
        str(cfg["template"]),
        list(cfg["region"]),
        threshold=threshold,
        timeout_sec=timeout_sec,
        interval_sec=0.3,
        _budget=first_budget,
        stop_on_buy_preview=stop_on_buy_preview,
    )
    if not first.get("found"):
        log = logger.info if first.get("confirm_panel") else logger.warning
        log(
            "[TradeSettlement] phase=initial_not_found kind=%s match=%s context=%s",
            kind,
            first,
            dict(_WORKER_PROGRESS_CONTEXT.get()),
        )
        return {"closed": False, "found": first.get("found"), "kind": kind, "first_match": first,
                "settlement_confirmed": False, "final_absence_verified": False,
                "observation_unknown": first.get("valid") is not True}

    logger.info(
        "[TradeSettlement] phase=initial_found kind=%s match=%s exit_point=%s context=%s",
        kind,
        first,
        _SETTLEMENT_EXIT_POINT,
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )

    def dismiss_visible(match, budget):
        while match.get("found") and budget.active():
            try:
                app.click(x=_SETTLEMENT_EXIT_POINT[0], y=_SETTLEMENT_EXIT_POINT[1])
                return True, match
            except InputNotSent:
                match = _wait_settlement_exit(app, vision, cfg, threshold=threshold, budget=budget, allow_retry=True)
        return False, match

    try:
        if not first_budget.active():
            return {"closed": False, "found": True, "kind": kind, "first_match": first,
                    "settlement_confirmed": True, "final_absence_verified": False,
                    "observation_unknown": True, "reason": "observation_timeout"}
        first_clicked, recheck = dismiss_visible(first, first_budget)
        if first_clicked:
            _sleep_with_cancel(0.8)
        recheck_budget = ObservationBudget(1.5, monotonic=time.monotonic, check_cancelled=_check_trade_cancelled)
        if first_clicked:
            recheck = _wait_settlement_exit(
                app, vision, cfg, threshold=threshold, budget=recheck_budget, allow_retry=True,
            )
        logger.info(
            "[TradeSettlement] phase=after_first_exit kind=%s still_visible=%s match=%s context=%s",
            kind,
            bool(recheck.get("found")),
            recheck,
            dict(_WORKER_PROGRESS_CONTEXT.get()),
        )
        retried = False
        final_match = recheck
        if recheck.get("found"):
            if not recheck_budget.active():
                final_match = {"valid": False, "found": None, "reason": "observation_timeout", "last_match": recheck}
            else:
                retried, final_match = dismiss_visible(recheck, recheck_budget)
                if retried:
                    # No more clicks are allowed. Use the settling time for passive observation.
                    final_budget = ObservationBudget(2.3, monotonic=time.monotonic,
                                                     check_cancelled=_check_trade_cancelled)
                    final_match = _wait_settlement_exit(
                        app, vision, cfg, threshold=threshold, budget=final_budget, allow_retry=False,
                    )
                logger.info(
                    "[TradeSettlement] phase=after_second_exit kind=%s still_visible=%s match=%s context=%s",
                    kind, bool(final_match.get("found")), final_match, dict(_WORKER_PROGRESS_CONTEXT.get()),
                )
        final_absence_verified = (final_match.get("shop_menu", {}).get("found") is True
                                  and final_match.get("stable_matches", 0) >= _SHOP_MENU_READY_STABLE_MATCHES)
        if not final_absence_verified:
            logger.warning(
                "[TradeSettlement] phase=completed kind=%s reported_closed=false final_absence_verified=false retried=%s final_match=%s context=%s",
                kind,
                retried,
                final_match,
                dict(_WORKER_PROGRESS_CONTEXT.get()),
            )
        else:
            logger.info(
                "[TradeSettlement] phase=completed kind=%s reported_closed=true final_absence_verified=true retried=%s context=%s",
                kind,
                retried,
                dict(_WORKER_PROGRESS_CONTEXT.get()),
            )
        return {
            "closed": final_absence_verified,
            "settlement_confirmed": True,
            "observation_unknown": final_match.get("valid") is not True,
            "found": True,
            "kind": kind,
            "first_match": first,
            "recheck": recheck,
            "retried": retried,
            "final_match": final_match,
            "final_absence_verified": final_absence_verified,
            "shop_ready": ({"success": True, "page_state": "shop_page", "source": "settlement_return",
                            "stable_matches": final_match["stable_matches"], "match": final_match["shop_menu"]}
                           if final_absence_verified else None),
            "exit_point": {"x": _SETTLEMENT_EXIT_POINT[0], "y": _SETTLEMENT_EXIT_POINT[1]},
        }

    except CityTradeFlowError as exc:
        exc.detail.update(settlement_confirmed=True, first_match=first, page_state="unknown")
        raise
    except Exception as exc:
        _raise_error("trade_settlement_close_failed", "Transaction confirmed but settlement closure failed",
                     {"settlement_confirmed": True, "first_match": first, "page_state": "unknown",
                      "error_type": type(exc).__name__, "message": str(exc)})


def _click_required_nav_button(
    app: Any,
    vision: Any,
    *,
    template: str,
    region: List[int],
    error_code: str,
    page_state: str,
    wait_sec: float,
) -> Dict[str, Any]:
    logger.info(
        "[TradeNavigation] phase=wait target_page_state=%s template=%s region=%s threshold=%.2f context=%s",
        page_state,
        template,
        region,
        _NAV_BUTTON_THRESHOLD,
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    budget = ObservationBudget(_NAV_BUTTON_TIMEOUT_SEC, monotonic=time.monotonic,
                               check_cancelled=_check_trade_cancelled)
    match = _wait_template(
        app,
        vision,
        template,
        region,
        threshold=_NAV_BUTTON_THRESHOLD,
        timeout_sec=_NAV_BUTTON_TIMEOUT_SEC,
        interval_sec=_NAV_BUTTON_INTERVAL_SEC,
        _budget=budget,
    )
    center = match.get("center")
    if not match.get("found") or not isinstance(center, list) or len(center) != 2:
        logger.error(
            "[TradeNavigation] phase=not_found code=%s target_page_state=%s match=%s context=%s",
            error_code,
            page_state,
            match,
            dict(_WORKER_PROGRESS_CONTEXT.get()),
        )
        _raise_error(
            error_code,
            "required navigation button template was not found; click skipped",
            {
                "template": template,
                "region": list(region),
                "threshold": _NAV_BUTTON_THRESHOLD,
                "match": match,
            },
        )
    x, y = int(center[0]), int(center[1])
    if not budget.active():
        _raise_error(error_code, "required navigation observation expired before input", {"match": match})
    app.click(x=x, y=y)
    _sleep_with_cancel(max(float(wait_sec), 0.0))
    logger.info(
        "[TradeNavigation] phase=clicked target_page_state=%s x=%s y=%s match=%s context=%s",
        page_state,
        x,
        y,
        match,
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    return {
        "success": True,
        "page_state": page_state,
        "x": x,
        "y": y,
        "template": template,
        "match": match,
    }


def _drag_buy_list(app: Any) -> None:
    _check_trade_cancelled()
    app.move_to(x=_BUY_SCROLL_START[0], y=_BUY_SCROLL_START[1], duration=0.1)
    _check_trade_cancelled()
    app.drag(
        start_x=_BUY_SCROLL_START[0],
        start_y=_BUY_SCROLL_START[1],
        end_x=_BUY_SCROLL_END[0],
        end_y=_BUY_SCROLL_END[1],
        duration=0.5,
        hold_before_release_sec=0.5,
    )
    _sleep_with_cancel(0.2)


@action_info(
    name="resonance_pc.open_city_panel_from_main",
    public=True,
    read_only=False,
    description="Open the city panel using its visit-entry template and confirm the current city badge.",
)
@requires_services(app="plans/aura_base/app", vision="plans/aura_base/vision")
def resonance_pc_open_city_panel_from_main(
    timeout_sec: float = 12.0,
    app: Any = None,
    vision: Any = None,
) -> Dict[str, Any]:
    return _open_city_panel_from_main(app=app, vision=vision, timeout_sec=timeout_sec)


def _open_city_panel_from_main(
    *, app: Any, vision: Any, timeout_sec: float = 12.0, identify_city: bool = True,
) -> Dict[str, Any]:
    if app is None or vision is None:
        raise RuntimeError("app/vision services are required")
    try:
        return open_city_panel(app=app, vision=vision, check_cancelled=_check_trade_cancelled,
                               timeout_sec=timeout_sec, identify_city=identify_city)
    except CityPanelVisionError as exc:
        _raise_error(exc.code, exc.message, exc.detail)


@action_info(name="resonance_pc.tap_back_once", public=True, read_only=False, description="Tap the top-left back button once.")
@requires_services(app="plans/aura_base/app", vision="plans/aura_base/vision")
def resonance_pc_tap_back_once(wait_sec: float = 1.0, app: Any = None, vision: Any = None) -> Dict[str, Any]:
    if app is None or vision is None:
        raise RuntimeError("app/vision services are required")
    return _click_required_nav_button(
        app,
        vision,
        template=_BACK_BUTTON_TEMPLATE,
        region=_BACK_BUTTON_REGION,
        error_code="nav_back_button_not_found",
        page_state="previous",
        wait_sec=wait_sec,
    )


@action_info(
    name="resonance_pc.go_city_main_direct",
    public=True,
    read_only=False,
    description="Return to the city main screen and confirm its departure button.",
)
@requires_services(app="plans/aura_base/app", vision="plans/aura_base/vision")
def resonance_pc_go_city_main_direct(timeout_sec: float = 5.0, app: Any = None, vision: Any = None) -> Dict[str, Any]:
    if app is None or vision is None:
        raise RuntimeError("app/vision services are required")
    def confirm_main():
        return wait_depart_button(app=app, vision=vision, check_cancelled=_check_trade_cancelled,
                                  timeout_sec=timeout_sec)

    try:
        initial = probe_depart_button(app=app, vision=vision, check_cancelled=_check_trade_cancelled)
        if initial["found"]:
            ready = confirm_main()
            if ready["confirmed"]:
                return {"success": True, "page_state": "city_main", "skipped": True,
                        "reason": "already_on_city_main", "main_ready": ready, "click_attempts": 0}
        clicked = _click_required_nav_button(
            app, vision, template=_CITY_MAIN_BUTTON_TEMPLATE, region=_CITY_MAIN_BUTTON_REGION,
            error_code="nav_city_main_button_not_found", page_state="main_transition", wait_sec=0,
        )
        clicks = [clicked]
        ready = confirm_main()
        if not ready["confirmed"]:
            # Retry only while the observed source-page navigation is still present.
            retry_budget = ObservationBudget(_NAV_BUTTON_TIMEOUT_SEC, monotonic=time.monotonic,
                                             check_cancelled=_check_trade_cancelled)
            back = _match_template(app, vision, _CITY_MAIN_BUTTON_TEMPLATE,
                                   _CITY_MAIN_BUTTON_REGION, _NAV_BUTTON_THRESHOLD)
            if (back.get("found") and isinstance(back.get("center"), list)
                    and len(back["center"]) == 2 and retry_budget.active()):
                app.click(x=int(back["center"][0]), y=int(back["center"][1]))
                clicks.append({"match": back})
                logger.info("[TradeNavigation] phase=return_main_retry match=%s", back)
                ready = confirm_main()
        if not ready["confirmed"]:
            _raise_error("trade_main_not_restored", "Departure button did not confirm the city main screen",
                         {"main_ready": ready, "click_attempts": len(clicks)})
        return {**clicked, "success": True, "page_state": "city_main", "main_ready": ready,
                "click_attempts": len(clicks), "clicks": clicks}
    except DepartButtonError as exc:
        _raise_error(exc.code, exc.message, exc.detail)


@action_info(
    name="resonance_pc.read_city_name_on_city_panel",
    public=True,
    read_only=False,
    description="Identify the current city using two stable masked badge-template matches. Does not click.",
)
@requires_services(
    app="plans/aura_base/app",
    vision="plans/aura_base/vision",
)
def resonance_pc_read_city_name_on_city_panel(
    timeout_sec: float = 3.0,
    app: Any = None,
    vision: Any = None,
) -> Dict[str, Any]:
    if app is None or vision is None:
        raise RuntimeError("app/vision services are required")
    try:
        return wait_city(app=app, vision=vision, check_cancelled=_check_trade_cancelled,
                         timeout_sec=timeout_sec)
    except CityPanelVisionError as exc:
        _raise_error(exc.code, exc.message, exc.detail)


@action_info(
    name="resonance_pc.click_city_shop_by_name",
    public=True,
    read_only=False,
    description="Click a city shop by resolved city name and shop name from the city panel.",
)
@requires_services(app="plans/aura_base/app", resonance_pc_city_shop_data="resonance_pc_city_shop_data")
def resonance_pc_click_city_shop_by_name(
    city_name: str,
    shop_name: str,
    location_file_path: str = "data/meta/location_pc.json",
    wait_sec: float = 1.0,
    app: Any = None,
    resonance_pc_city_shop_data: ResonancePcCityShopDataService | None = None,
) -> Dict[str, Any]:
    if app is None or resonance_pc_city_shop_data is None:
        raise RuntimeError("app/resonance_pc_city_shop_data services are required")
    point = resonance_pc_city_shop_data.resolve_shop_point(
        city_name=city_name,
        shop_name=shop_name,
        location_file_path=location_file_path,
    )
    _check_trade_cancelled()
    app.click(x=int(point["x"]), y=int(point["y"]))
    _sleep_with_cancel(max(float(wait_sec), 0.0))
    return {"success": True, "page_state": "shop_page", "click": point}


@action_info(
    name="resonance_pc.click_shop_menu_node",
    public=True,
    read_only=False,
    description="Click the Nth node in a shop page using fixed PC client coordinates.",
)
@requires_services(app="plans/aura_base/app")
def resonance_pc_click_shop_menu_node(node_index: int, wait_sec: float = 1.0, app: Any = None) -> Dict[str, Any]:
    if app is None:
        raise RuntimeError("app service is required")
    index = int(node_index)
    if index < 1 or index > 6:
        _raise_error("invalid_node_index", "node_index must be between 1 and 6", {"node_index": node_index})
    x = _SHOP_NODE_X
    y = _SHOP_NODE_FIRST_Y + (index - 1) * _SHOP_NODE_GAP_Y
    _check_trade_cancelled()
    result = app.click(x=x, y=y)
    _check_trade_cancelled()
    if (result is False or getattr(result, "success", True) is False
            or isinstance(result, dict) and result.get("success") is False):
        _raise_error("shop_menu_input_failed", "交易菜单点击发送失败", {"x": x, "y": y})
    _sleep_with_cancel(max(float(wait_sec), 0.0))
    return {"success": True, "page_state": "shop_node_page", "node_index": index, "x": x, "y": y}


def _open_trade_page(*, kind: str, app: Any, vision: Any) -> Dict[str, Any]:
    try:
        return open_trade_page(
            kind=kind, app=app, vision=vision,
            click=lambda: resonance_pc_click_shop_menu_node(
                node_index=1 if kind == "buy" else 2, wait_sec=0.0, app=app),
            check_cancelled=_check_trade_cancelled, sleep=_sleep_with_cancel,
            context=dict(_WORKER_PROGRESS_CONTEXT.get()),
        )
    except TradePageEntryError as exc:
        error = CityTradeFlowError(exc.code, exc.message, exc.detail)
        attach_evidence(error, evidence_from(exc))
        raise error from exc


@action_info(
    name="resonance_pc.buy_goods_on_buy_page",
    public=True,
    read_only=False,
    description="Complete the buy-goods flow from the 我要买 page and return to the shop page.",
)
@requires_services(
    app="plans/aura_base/app",
    ocr="plans/aura_base/ocr",
    vision="plans/aura_base/vision",
)
def resonance_pc_buy_goods_on_buy_page(
    product_list: Optional[List[str]] = None,
    books_used: int = 0,
    bargain_to_cap: bool = False,
    negotiation_max_attempts: int = 5,
    max_scan_rounds: int = 6,
    app: Any = None,
    ocr: Any = None,
    vision: Any = None,
    required_product_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    # Keep the optional OCR argument for existing callers; purchases use templates.
    if app is None or vision is None:
        raise RuntimeError("app/vision services are required")

    requested_products = [str(item).strip() for item in (product_list or []) if str(item).strip()]
    logger.info(
        "[TradeBuy] phase=started products=%s books_used=%s bargain_to_cap=%s context=%s",
        requested_products,
        int(books_used or 0),
        bool(bargain_to_cap),
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    _report_worker(
        "buy",
        "started",
        data={"products": requested_products, "books_used": int(books_used or 0)},
    )
    _check_trade_cancelled()
    try:
        catalog = load_product_templates()
    except TradeBuySelectionError as exc:
        _raise_error(exc.code, exc.message, exc.detail)
    _check_trade_cancelled()
    negotiation = {"skipped": True, "requested_to_cap": False}
    book_result: Dict[str, Any] = {"ok": True, "used": 0, "skipped": True}
    if int(books_used or 0) > 0:
        _report_worker("books", "started", data={"requested": books_used})
        observe_operation("books.use", "使用采买书并核实数量", "started", requested=books_used)
        book_result = resonance_pc_use_purchase_books(
            books_used=int(books_used),
            item_name="进货采买书",
            app=app,
            vision=vision,
        )
        reporter = _ACTIVE_PROGRESS_REPORTER.get()
        if reporter and type(book_result.get("used")) is int and book_result["used"] >= 0:
            reporter.resources["confirmed_books_used"] += book_result["used"]
        if book_result.get("ok") is not True or book_result.get("used") != books_used:
            observe_operation("books.use", "使用采买书并核实数量", "failed", result=book_result)
            _raise_error("purchase_books_not_confirmed", "Requested purchase books were not confirmed",
                         {**book_result, "book_result": book_result})
        observe_operation("books.use", "使用采买书并核实数量", "completed", used=book_result["used"])
        _report_worker("books", "completed", data={"result": book_result})

    def selection_trace(entry):
        logger.debug("[TradeBuy] %s context=%s", entry, dict(_WORKER_PROGRESS_CONTEXT.get()))

    observe_operation("buy.selection", "选择并核实商品", "started", requested_products=requested_products)
    try:
        selection = select_buy_products(
            product_list=requested_products, app=app, vision=vision,
            max_scan_rounds=max_scan_rounds, check_cancelled=_check_trade_cancelled,
            trace_callback=selection_trace, catalog=catalog,
        )
    except (TradeBuySelectionError, CityTradeFlowError) as exc:
        _raise_error(exc.code, str(exc), {**exc.detail, "book_result": book_result})
    selected = list(selection["selected_products"])
    pending = list(selection["missing_products"])
    warnings = list(selection["warnings"])
    scan_trace = list(selection["scan_trace"])
    quantity_unconfirmed = list(selection.get("quantity_unconfirmed_products") or [])
    # Keep partially filled orders out of the ledger's full-order profit estimate.
    buy_result = "partial" if pending or quantity_unconfirmed else "complete"
    observe_operation("buy.selection", "选择并核实商品", "completed",
                      selected_products=selected, missing_products=pending,
                      stop_reason=selection["stop_reason"])
    logger.info("[TradeBuy] phase=selection_completed selected=%s missing=%s stop_reason=%s context=%s",
                selected, pending, selection["stop_reason"], dict(_WORKER_PROGRESS_CONTEXT.get()))

    if required_product_ids is not None and (
        not required_product_ids or buy_result != "complete"
        or set(required_product_ids) != set(selection["selected_product_ids"])
    ):
        # A partial cart cannot establish either currency balance. Stop before negotiation or payment.
        _raise_error("jiaozi_order_incomplete", "交子货单未完整选中，已停止，未提交购买。", {
            "expected_product_ids": required_product_ids, "selected_product_ids": selection["selected_product_ids"],
            "missing_products": pending, "quantity_unconfirmed_products": quantity_unconfirmed,
            "book_result": book_result, "submitted": False,
        })

    if not selected:
        try:
            _check_trade_cancelled()
            back = resonance_pc_tap_back_once(app=app, vision=vision)
            shop = _wait_for_shop_menu_ready(app, vision)
        except CityTradeFlowError as exc:
            _raise_error(exc.code, str(exc), {**exc.detail, "book_result": book_result})
        result = {
            "success": True, "buy_result": "skipped", "page_state": "shop_page",
            "requested_products": requested_products, "selected_products": [],
            "selected_product_ids": [], "missing_products": pending,
            "books_requested": int(books_used or 0), "book_result": book_result,
            "negotiation": negotiation, "buy_button": None, "settlement": None,
            "settlement_after_confirm": None, "confirm_panel_found": False,
            "confirm_click": None, "back": back, "shop_menu_ready": shop,
            "warnings": warnings, "scan_trace": scan_trace,
            "selection_stop_reason": selection["stop_reason"],
        }
        _report_worker("buy", "skipped", data={"buy_result": "skipped",
                       "selected_products": [], "missing_products": pending, "warnings": warnings})
        return result
    try:
        if bool(bargain_to_cap):
            _report_worker("negotiation", "started", operation="bargain")
            observe_operation("negotiation.bargain", "砍价子任务", "started")
            negotiation = execute_bargain_to_cap(
                requested_to_cap=True,
                app=app,
                vision=vision,
                max_attempts=negotiation_max_attempts,
            )
            observe_operation("negotiation.bargain", "砍价子任务返回", "completed", result=dict(negotiation))
            _report_worker("negotiation", "completed", operation="bargain", data=dict(negotiation))
    except NegotiationExecutionError as exc:
        observe_operation("negotiation.bargain", "砍价子任务失败", "failed", reason=exc.code)
        _report_worker(
            "negotiation",
            "failed",
            operation="bargain",
            data={"code": exc.code, "message": exc.message, "detail": dict(exc.detail)},
        )
        _raise_error(exc.code, exc.message, {**exc.detail, "book_result": book_result})

    bought = False
    purchase_submitted = False
    settlement = settlement_after_confirm = None
    try:
        buy_budget = ObservationBudget(2.0, monotonic=time.monotonic,
                                       check_cancelled=_check_trade_cancelled)
        buy_button_hit = _wait_template(
            app, vision, _BUY_BUTTON_TEMPLATE, _BUY_BUTTON_REGION,
            threshold=_BUY_BUTTON_THRESHOLD, timeout_sec=2.0, interval_sec=0.3,
            _budget=buy_budget,
        )
        center = buy_button_hit.get("center")
        if not buy_button_hit.get("found") or not isinstance(center, list) or len(center) != 2:
            logger.error(
                "[TradeBuy] phase=buy_button_not_found products=%s selected=%s missing=%s match=%s context=%s",
                requested_products,
                selected,
                pending,
                buy_button_hit,
                dict(_WORKER_PROGRESS_CONTEXT.get()),
            )
            _raise_error(
                "buy_button_not_found",
                "Unable to match 买入 button template on buy page; click skipped.",
                {"template": _BUY_BUTTON_TEMPLATE, "region": list(_BUY_BUTTON_REGION),
                 "threshold": _BUY_BUTTON_THRESHOLD, "match": buy_button_hit,
                 "requested_products": requested_products,
                 "selected_products": selected, "book_result": book_result},
            )
        observe_operation("buy.confirming", "确认买入与结算", "started",
                          selected_products=selected)
        if not buy_budget.active():
            _raise_error("buy_button_not_found", "Purchase button evidence expired before input",
                         {"match": buy_button_hit, "selected_products": selected})
        buy_button_hit, buy_button = _click_with_fresh_match(app, buy_button_hit, buy_budget, lambda: _wait_template(
            app, vision, _BUY_BUTTON_TEMPLATE, _BUY_BUTTON_REGION,
            threshold=_BUY_BUTTON_THRESHOLD, _budget=buy_budget))
        if not buy_button.get("clicked"):
            _raise_error("buy_button_not_found", "Purchase button could not be re-observed before input",
                         {"match": buy_button_hit, "selected_products": selected})
        purchase_submitted = True
        buy_button.update(method="template", template=_BUY_BUTTON_TEMPLATE,
                          confidence=buy_button_hit.get("confidence"))
        logger.info(
            "[TradeBuy] phase=buy_button_clicked click=%s context=%s",
            buy_button,
            dict(_WORKER_PROGRESS_CONTEXT.get()),
        )
        _sleep_with_cancel(0.5)

        settlement = _close_settlement(app, vision, "buy", timeout_sec=3.0, stop_on_buy_preview=True)
        confirm_panel = None
        confirm_click = None
        settlement_after_confirm = None
        if not settlement.get("settlement_confirmed") and not settlement.get("observation_unknown"):
            # Keep the original grace period for a late response. A visible
            # preview exits the initial settlement wait immediately.
            panel_match = (settlement.get("first_match") or {}).get("confirm_panel") or _wait_template(
                app,
                vision,
                _BUY_CONFIRM_PANEL_TEMPLATE,
                _BUY_CONFIRM_PANEL_REGION,
                threshold=_BUY_CONFIRM_PANEL_THRESHOLD,
                timeout_sec=2.0,
                interval_sec=0.3,
                _observe=lambda: _observe_buy_preview(app, vision),
            )
            logger.info(
                "[TradeBuy] phase=confirmation_probe match=%s context=%s",
                panel_match, dict(_WORKER_PROGRESS_CONTEXT.get()),
            )
            if panel_match.get("found"):
                confirm_panel = panel_match
                confirm_budget = ObservationBudget(2.0, monotonic=time.monotonic,
                                                   check_cancelled=_check_trade_cancelled)

                def wait_confirm_button():
                    return _wait_template(
                        app, vision, _BUY_BUTTON_TEMPLATE, _BUY_CONFIRM_BUTTON_REGION,
                        threshold=_BUY_BUTTON_THRESHOLD, timeout_sec=2.0, _budget=confirm_budget,
                        _observe=lambda: _observe_buy_preview(app, vision, button=True),
                    )

                button_match = wait_confirm_button()
                if button_match.get("found") and confirm_budget.active():
                    button_match, confirm_click = _click_with_fresh_match(
                        app, button_match, confirm_budget, wait_confirm_button)
                else:
                    confirm_click = {"clicked": False, "reason": button_match.get("reason") or "template_not_found"}
                confirm_click.update(method="template", template=_BUY_BUTTON_TEMPLATE,
                                     match=button_match)
                if confirm_click.get("clicked"):
                    _sleep_with_cancel(0.8)
            if confirm_panel or panel_match.get("reason") == "settlement_visible":
                settlement_after_confirm = _close_settlement(app, vision, "buy", timeout_sec=3.0)

        bought = bool(settlement.get("settlement_confirmed")) or bool(
            isinstance(settlement_after_confirm, dict) and settlement_after_confirm.get("settlement_confirmed")
        )
        if not bought:
            observe_operation("buy.confirming", "确认买入与结算", "failed",
                              settlement=settlement, settlement_after_confirm=settlement_after_confirm)
            _raise_error("buy_transaction_not_confirmed", "Purchase settlement was not confirmed",
                         {"book_result": book_result, "negotiation": negotiation,
                          **recognition_failure(
                              "确认买入结果", "买入结算画面", "template", "unconfirmed",
                              next_step="请先在游戏内确认交易结果。"),
                          "settlement": settlement, "settlement_after_confirm": settlement_after_confirm,
                          "confirm_panel": confirm_panel, "confirm_click": confirm_click,
                          "selected_products": selected})
        confirmed_settlement = settlement_after_confirm if settlement_after_confirm is not None else settlement
        if not confirmed_settlement.get("closed") or not confirmed_settlement.get("final_absence_verified"):
            _raise_error("buy_settlement_close_unconfirmed", "Purchase confirmed but settlement closure is unknown",
                         {"settlement": settlement, "settlement_after_confirm": settlement_after_confirm,
                          "selected_products": selected, "page_state": "unknown"})
        shop_ready = confirmed_settlement.get("shop_ready")
        if not _confirmed_return_menu(shop_ready, "settlement_return"):
            shop_ready = _wait_for_shop_menu_ready(app, vision)
        observe_operation("buy.confirming", "确认买入与结算", "completed", bought_confirmed=bought)
        logger.info(
            "[TradeBuy] phase=confirmation_completed bought_confirmed=%s initial_settlement=%s confirm_panel_found=%s confirm_click=%s settlement_after_confirm=%s context=%s",
            bought,
            settlement,
            confirm_panel is not None,
            confirm_click,
            settlement_after_confirm,
            dict(_WORKER_PROGRESS_CONTEXT.get()),
        )
        back = {
            "skipped": True,
            "reason": "buy_shop_page_verified",
            "page_state": "shop_page",
            "shop_ready": shop_ready,
        }
        result = {
            "success": True,
            "page_state": "shop_page",
            "bought_confirmed": True,
            "shop_ready": shop_ready,
            "requested_products": requested_products,
            "buy_result": buy_result,
            "selected_product_ids": list(selection["selected_product_ids"]),
            "selected_products": selected,
            "quantity_unconfirmed_products": quantity_unconfirmed,
            "missing_products": pending,
            "books_requested": int(books_used or 0),
            "book_result": book_result,
            "negotiation": negotiation,
            "buy_button": buy_button,
            "settlement": settlement,
            "confirm_panel_found": confirm_panel is not None,
            "confirm_click": confirm_click,
            "settlement_after_confirm": settlement_after_confirm,
            "back": back,
            "scan_trace": scan_trace,
            "selection_stop_reason": selection["stop_reason"],
            "warnings": warnings,
        }
        _report_worker(
            "buy",
            "completed",
            data={
                "selected_products": list(selected),
                "quantity_unconfirmed_products": quantity_unconfirmed,
                "missing_products": list(pending),
                "bought": bought,
                "buy_result": buy_result,
                "warnings": warnings,
            },
        )
        logger.info(
            "[TradeBuy] phase=completed reported_success=true declared_page_state=shop_page bought_confirmed=true selected=%s missing=%s context=%s",
            selected, pending, dict(_WORKER_PROGRESS_CONTEXT.get()),
        )
        return result
    except CityTradeFlowError as exc:
        _raise_error(exc.code, str(exc), {**exc.detail, "book_result": book_result,
                     **({"purchase_submitted": purchase_submitted} if required_product_ids is not None else {}),
                     "bought_confirmed": bought or bool(exc.detail.get("bought_confirmed"))
                                         or bool(exc.detail.get("settlement_confirmed")),
                     "settlement": settlement, "settlement_after_confirm": settlement_after_confirm})


@action_info(
    name="resonance_pc.sell_goods_on_sell_page",
    public=True,
    read_only=False,
    description="Complete the sell-all flow from the 我要卖 page and return to the shop page.",
)
@requires_services(app="plans/aura_base/app", ocr="plans/aura_base/ocr", vision="plans/aura_base/vision")
def resonance_pc_sell_goods_on_sell_page(
    raise_to_cap: bool = False,
    negotiation_max_attempts: int = 5,
    app: Any = None,
    ocr: Any = None,
    vision: Any = None,
) -> Dict[str, Any]:
    if app is None or ocr is None or vision is None:
        raise RuntimeError("app/ocr/vision services are required")

    logger.info(
        "[TradeSell] phase=started raise_to_cap=%s context=%s",
        bool(raise_to_cap),
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    _report_worker("sell", "started", data={"raise_to_cap": bool(raise_to_cap)})
    from ._trade_sell_state import SellSession
    session = SellSession(app, vision, _check_trade_cancelled, _raise_error)
    observe_operation("sell.selection", "核实卖出商品", "started")
    selection = session.select()
    observe_operation("sell.selection", "核实卖出商品", "completed", selection_status=selection['status'])
    sell_all_click = (selection['clicks'][-1] if selection['clicks']
                      else {"clicked": False, "reason": selection['status']})
    log_method = logger.info if sell_all_click.get("clicked") else logger.warning
    log_method(
        "[TradeSell] phase=sell_all_selection clicked=%s detail=%s context=%s",
        bool(sell_all_click.get("clicked")), sell_all_click, dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    sell_button_click = {"clicked": False, "reason": "sell_all_not_clicked"}
    settlement = {"closed": False, "found": False, "kind": "sell"}
    negotiation = execute_raise_to_cap(
        requested_to_cap=False,
        app=app,
        vision=vision,
        max_attempts=negotiation_max_attempts,
    )
    commit = None
    if selection['status'] == 'selected':
        try:
            if bool(raise_to_cap):
                _report_worker("negotiation", "started", operation="raise")
                observe_operation("negotiation.raise", "抬价子任务", "started")
            negotiation = execute_raise_to_cap(
                requested_to_cap=bool(raise_to_cap),
                app=app,
                vision=vision,
                max_attempts=negotiation_max_attempts,
            )
            if bool(raise_to_cap):
                observe_operation("negotiation.raise", "抬价子任务返回", "completed", result=dict(negotiation))
                _report_worker("negotiation", "completed", operation="raise", data=dict(negotiation))
        except NegotiationExecutionError as exc:
            observe_operation("negotiation.raise", "抬价子任务失败", "failed", reason=exc.code)
            _report_worker(
                "negotiation",
                "failed",
                operation="raise",
                data={"code": exc.code, "message": exc.message, "detail": dict(exc.detail)},
            )
            _raise_error(exc.code, exc.message, exc.detail)
        observe_operation("sell.confirming", "确认卖出与结算", "started")
        commit = session.submit()
        sell_button_click = (commit['clicks'][-1] if commit['clicks']
                             else {"clicked": False, "reason": "settlement_already_visible"})
        log_method = logger.info if sell_button_click.get("clicked") else logger.warning
        log_method(
            "[TradeSell] phase=sell_button clicked=%s detail=%s negotiation=%s context=%s",
            bool(sell_button_click.get("clicked")),
            sell_button_click,
            negotiation,
            dict(_WORKER_PROGRESS_CONTEXT.get()),
        )
        _check_trade_cancelled()
        settlement = _close_settlement(app, vision, "sell", timeout_sec=3.0)
        if not settlement.get('closed') or not settlement.get('final_absence_verified'):
            observe_operation("sell.confirming", "确认卖出与结算", "failed", settlement=settlement)
            _raise_error('sell_settlement_close_unconfirmed', '卖货结算关闭未确认', settlement)
        observe_operation("sell.confirming", "确认卖出与结算", "completed", sold_confirmed=True)

    sold = bool(settlement.get("closed"))
    ready = settlement.get("shop_ready") if sold else None
    back = ({**ready, "clicked": False} if _confirmed_return_menu(ready, "settlement_return")
            else session.return_to_shop(sold))
    result = {
        "success": True,
        "page_state": "shop_page",
        "sold_confirmed": sold,
        "sell_result": "sold" if sold else selection['status'],
        "selection": selection,
        "commit": commit,
        "sell_all_click": sell_all_click,
        "negotiation": negotiation,
        "sell_button_click": sell_button_click,
        "settlement": settlement,
        "back": back,
    }
    _report_worker("sell", "completed", data={"sold_confirmed": sold})
    log_method = logger.info if sold else logger.warning
    log_method(
        "[TradeSell] phase=completed reported_success=true declared_page_state=shop_page sold_confirmed=%s sell_result=%s sell_all_click=%s sell_button_click=%s settlement=%s back=%s context=%s",
        sold,
        result["sell_result"],
        sell_all_click,
        sell_button_click,
        settlement,
        back,
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    return result


def _execute_city_trade_inside_current_city(
    *,
    current_city: str,
    buy_products: Optional[List[str]],
    books_used: int,
    sell_raise_to_cap: bool = False,
    buy_bargain_to_cap: bool = False,
    negotiation_max_attempts: int = DEFAULT_NEGOTIATION_MAX_ATTEMPTS,
    app: Any,
    ocr: Any,
    vision: Any,
    city_shop_data: ResonancePcCityShopDataService,
    progress_context: Optional[Dict[str, Any]] = None,
    shop_entry: Optional[Dict[str, Any]] = None,
    perform_sale: bool = True,
    return_to_main: bool = True,
    required_product_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    progress_token = _WORKER_PROGRESS_CONTEXT.set(dict(progress_context or {}))
    try:
        return _execute_city_trade_inside_current_city_scoped(
            current_city=current_city,
            buy_products=buy_products,
            books_used=books_used,
            sell_raise_to_cap=sell_raise_to_cap,
            buy_bargain_to_cap=buy_bargain_to_cap,
            negotiation_max_attempts=negotiation_max_attempts,
            app=app,
            ocr=ocr,
            vision=vision,
            city_shop_data=city_shop_data,
            shop_entry=shop_entry, perform_sale=perform_sale, return_to_main=return_to_main,
            **({"required_product_ids": required_product_ids} if required_product_ids is not None else {}),
        )
    finally:
        _WORKER_PROGRESS_CONTEXT.reset(progress_token)


def _execute_city_trade_inside_current_city_scoped(
    *,
    current_city: str,
    buy_products: Optional[List[str]],
    books_used: int,
    sell_raise_to_cap: bool,
    buy_bargain_to_cap: bool,
    negotiation_max_attempts: int = DEFAULT_NEGOTIATION_MAX_ATTEMPTS,
    app: Any,
    ocr: Any,
    vision: Any,
    city_shop_data: ResonancePcCityShopDataService,
    shop_entry: Optional[Dict[str, Any]] = None,
    perform_sale: bool = True,
    return_to_main: bool = True,
    required_product_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    products = [str(item).strip() for item in (buy_products or []) if str(item).strip()]
    logger.info(
        "[CityTrade] phase=started city=%s buy_products=%s books_used=%s sell_raise_to_cap=%s buy_bargain_to_cap=%s context=%s",
        current_city,
        products,
        int(books_used or 0),
        bool(sell_raise_to_cap),
        bool(buy_bargain_to_cap),
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    if bool(buy_bargain_to_cap) and not products:
        _raise_error(
            "negotiation_without_selected_goods",
            "Bargaining was requested for a route leg without buy products.",
            {"current_city": current_city},
        )
    if shop_entry is None:
        enter_shop = _enter_exchange(
            city_name=current_city, app=app, vision=vision, city_shop_data=city_shop_data,
        )
        shop_menu_ready = enter_shop["menu_ready"]
    else:
        if shop_entry.get("success") is not True or shop_entry.get("page_state") != "shop_page":
            _raise_error("trade_shop_entry_unconfirmed", "Cannot reuse an unconfirmed exchange entry", shop_entry)
        enter_shop = shop_entry
        shop_menu_ready = enter_shop.get("investment_return_menu_ready")
        if not perform_sale and products:
            # _open_trade_page still requires two fresh, exclusive menu frames before clicking.
            sale_ready = enter_shop.get("sale_return_menu_ready")
            if _confirmed_return_menu(sale_ready, "settlement_return", "sell_return"):
                shop_menu_ready = sale_ready
        if shop_menu_ready is None:
            # Never retry a city coordinate when returning from an inner page.
            shop_menu_ready = _wait_for_shop_menu_ready(app, vision)
    sell_node = None
    sell = None
    if perform_sale:
        sell_node = _open_trade_page(kind="sell", app=app, vision=vision)
        sell = resonance_pc_sell_goods_on_sell_page(
            raise_to_cap=bool(sell_raise_to_cap), negotiation_max_attempts=negotiation_max_attempts,
            app=app, ocr=ocr, vision=vision,
        )
        if sell.get("success") is not True or sell.get("page_state") != "shop_page":
            _raise_error("sell_transaction_not_confirmed", "Cannot proceed after an unconfirmed sale", sell)
    sold_confirmed = bool(sell and sell.get("sold_confirmed"))
    buy = None
    if products:
        logger.info(
            "[CityTrade] phase=enter_buy city=%s sold_confirmed=%s products=%s context=%s",
            current_city,
            sold_confirmed,
            products,
            dict(_WORKER_PROGRESS_CONTEXT.get()),
        )
        buy_node = _open_trade_page(kind="buy", app=app, vision=vision)
        buy = resonance_pc_buy_goods_on_buy_page(
            product_list=products,
            **({"required_product_ids": required_product_ids} if required_product_ids is not None else {}),
            books_used=int(books_used or 0),
            bargain_to_cap=bool(buy_bargain_to_cap),
            negotiation_max_attempts=negotiation_max_attempts,
            app=app,
            ocr=ocr,
            vision=vision,
        )
    else:
        buy_node = None
    buy_confirmed = None
    if isinstance(buy, dict):
        buy_confirmed = bool((buy.get("settlement") or {}).get("closed")) or bool(
            (buy.get("settlement_after_confirm") or {}).get("closed")
        )
        skipped = (buy.get("buy_result") == "skipped" and not buy.get("selected_products")
                   and buy.get("page_state") == "shop_page")
        if (buy.get("success") is not True or buy.get("page_state") != "shop_page"
                or (not skipped and (buy.get("buy_result") not in {"complete", "partial"} or not buy_confirmed))):
            _raise_error("buy_transaction_not_confirmed", "Cannot depart after an unconfirmed purchase", buy)
    logger.info(
        "[CityTrade] phase=before_return_city_main city=%s sold_confirmed=%s buy_required=%s buy_confirmed=%s declared_sell_page_state=%s declared_buy_page_state=%s context=%s",
        current_city,
        sold_confirmed,
        bool(products),
        buy_confirmed,
        (sell or {}).get("page_state"),
        buy.get("page_state") if isinstance(buy, dict) else None,
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    if return_to_main:
        observe_operation("city_trade.return", "离开交易所", "started", city_name=current_city, source_page="shop_page")
    main = resonance_pc_go_city_main_direct(app=app, vision=vision) if return_to_main else None
    if return_to_main and (main.get("success") is not True or main.get("page_state") != "city_main"):
        _raise_error("trade_main_not_restored", "City trade did not return to main", {
            **main, "city_trade": {"success": True, "page_state": "shop_page",
                                  "current_city": current_city, "sell": sell, "buy": buy}})
    if return_to_main:
        observe_operation("city_trade.return", "已返回站场", "completed", city_name=current_city,
                          source_page="shop_page", main_confirmed=True)
    logger.info(
        "[CityTrade] phase=completed city=%s sold_confirmed=%s buy_confirmed=%s page_state=%s context=%s",
        current_city,
        sold_confirmed,
        buy_confirmed,
        "city_main" if return_to_main else "shop_page",
        dict(_WORKER_PROGRESS_CONTEXT.get()),
    )
    return {
        "success": True,
        "page_state": "city_main" if return_to_main else "shop_page",
        "current_city": current_city,
        "sell_raise_to_cap": bool(sell_raise_to_cap),
        "buy_bargain_to_cap": bool(buy_bargain_to_cap),
        "enter_shop": enter_shop,
        "shop_menu_ready": shop_menu_ready,
        "sell_node": sell_node,
        "sell": sell,
        "buy_node": buy_node,
        "buy": buy,
        "go_city_main": main,
    }


_GOODS_INVESTMENT_TASK = "tasks:trade_goods_investment_pc.yaml:trade_goods_investment_pc"


async def _run_trade_goods_investment_task(*, mode: int, city_name: str, progress_context: dict,
                                          context, engine) -> dict:
    mode = normalize_investment_mode(mode)
    if context is None or engine is None:
        raise RuntimeError("Goods investment requires the current execution context and engine")
    reporter = _ACTIVE_PROGRESS_REPORTER.get()
    if reporter is not None:
        await reporter.emit("trade_goods_investment", "started", **progress_context,
                            data={"mode": mode, "target_level": mode})

    def forward_progress(state, data):
        if reporter is not None and state == "running":
            reporter.emit_from_worker("trade_goods_investment", state, **progress_context, data=data)

    token = _INVESTMENT_PROGRESS_CALLBACK.set(forward_progress)
    try:
        execution = engine.bind_execution(context)
        result = await execution.run_task(
            _GOODS_INVESTMENT_TASK, {"mode": mode, "city_name": city_name},
        )
        if (not isinstance(result, dict) or result.get("success") is not True
                or result.get("page_state") != "shop_page" or result.get("status") not in {"invested", "skipped"}
                or type(result.get("mode")) is not int or result.get("mode") != mode
                or type(result.get("target_level")) is not int or result.get("target_level") != mode):
            detail = {"task_ref": _GOODS_INVESTMENT_TASK, "result": result}
            attach_evidence(detail, evidence_from(result))
            _raise_error("goods_investment_task_incomplete", "Investment task did not confirm return to the exchange", detail)
        if reporter is not None:
            await reporter.emit("trade_goods_investment", "skipped" if result["status"] == "skipped" else "completed",
                                **progress_context, data=result)
        return dict(result)
    except asyncio.CancelledError:
        if reporter is not None:
            await reporter.emit("trade_goods_investment", "cancelled", **progress_context)
        raise
    except Exception as exc:
        if reporter is not None:
            await reporter.emit("trade_goods_investment", "failed", **progress_context,
                                data={"reason": getattr(exc, "code", "goods_investment_task_failed"), "message": str(exc)})
        if isinstance(exc, CityTradeFlowError):
            raise
        error = CityTradeFlowError("goods_investment_task_failed", "Investment sub-task failed",
                                   {"task_ref": _GOODS_INVESTMENT_TASK, "message": str(exc)})
        attach_evidence(error, evidence_from(exc))
        raise error from exc
    finally:
        _INVESTMENT_PROGRESS_CALLBACK.reset(token)


async def _execute_freight_city_trade(*, auto_trade_goods_investment: bool = False,
                                    trade_goods_investment_mode: int = 10,
                                    context=None, engine=None, **trade_inputs) -> dict:
    _check_trade_cancelled()
    if not auto_trade_goods_investment:
        _check_trade_cancelled()
        return await tracked_to_thread(_execute_city_trade_inside_current_city, **trade_inputs)
    mode = normalize_investment_mode(trade_goods_investment_mode)
    if context is None or engine is None:
        raise RuntimeError("Goods investment requires the current execution context and engine")
    _check_trade_cancelled()
    entry = await tracked_to_thread(
        _enter_exchange, city_name=trade_inputs["current_city"], app=trade_inputs["app"],
        vision=trade_inputs["vision"], city_shop_data=trade_inputs["city_shop_data"],
    )
    if entry.get("success") is not True or entry.get("page_state") != "shop_page":
        _raise_error("trade_shop_entry_unconfirmed", "Cannot invest before entering the exchange", entry)
    _check_trade_cancelled()
    progress_context = dict(trade_inputs.get("progress_context") or {})
    investment = await _run_trade_goods_investment_task(
        mode=mode, city_name=trade_inputs["current_city"], progress_context=progress_context,
        context=context, engine=engine,
    )
    menu_ready = investment.get("shop_menu_ready")
    if (investment.get("city_name") == trade_inputs["current_city"]
            and _confirmed_return_menu(menu_ready, "investment_return")):
        entry = {**entry, "investment_return_menu_ready": menu_ready}
    _check_trade_cancelled()
    reporter = _ACTIVE_PROGRESS_REPORTER.get()
    if (reporter is not None and progress_context.get("leg_count", 0) > 0
            and progress_context.get("city_index") == progress_context.get("leg_count")):
        await reporter.emit("final_sale", "started", **progress_context,
                            data={"raise_to_cap": bool(trade_inputs.get("sell_raise_to_cap"))})
    _check_trade_cancelled()
    result = await tracked_to_thread(_execute_city_trade_inside_current_city, **trade_inputs, shop_entry=entry)
    return {**result, "trade_goods_investment": investment}


def _has_recovery_rest_point(city_name: str, city_shop_data) -> bool:
    try:
        city_shop_data.resolve_shop_point(city_name, "rest")
    except CityShopDataError as exc:
        if exc.code != "shop_not_found_in_city":
            raise
        return False
    return True


def _plan_freight_water_stop(plan: dict, player: dict, city_shop_data: ResonancePcCityShopDataService) -> dict:
    """Schedule against the freight solver's chosen route and the available player data."""
    status = player.get("status")
    fatigue = status.get("fatigue") if isinstance(status, dict) else None
    current = fatigue.get("current") if isinstance(fatigue, dict) else None
    free_uses = None
    if isinstance(player.get("recovery"), dict):
        try:
            free_uses, _ = _water_counts(player)
        except ValueError:
            pass  # An incomplete preview cache has no reliable quota.
    return {
        "enabled": True,
        **select_planned_water_stop(
            plan.get("route") or [], lambda city: _has_recovery_rest_point(city, city_shop_data),
            current_fatigue=current if type(current) is int and current >= 0 else None, free_uses=free_uses,
            reposition_fatigue=plan.get("reposition_expected_fatigue", 0),
        ),
    }


async def _call_recovery_action(action_name: str, params: dict, *, context, engine) -> dict:
    """Call one typed recovery action through the bound framework execution handle."""
    if context is None or engine is None:
        raise RuntimeError("Freight recovery requires the current execution context and engine")
    if action_name in {"aura.run_task", "run_task"}:
        raise ValueError("Recovery sub-tasks must use execution.run_task explicitly")
    result = await engine.bind_execution(context).call_action(action_name, params)
    if not isinstance(result, dict):
        detail = {"action": action_name}
        attach_evidence(detail, evidence_from(result))
        _raise_error("recovery_invalid_result", "Recovery action did not return an object", detail)
    return result


async def _refresh_recovery_fatigue(*, page_state: str, context, engine) -> int:
    if page_state == "city_panel":
        main = await _call_recovery_action("resonance_pc.go_city_main_direct", {}, context=context, engine=engine)
        if main.get("success") is not True or main.get("page_state") != "city_main":
            _raise_error("recovery_main_not_restored", "Recovery requires the main screen", main)
    elif page_state != "city_main":
        _raise_error("recovery_invalid_start_page", "Recovery requires a confirmed city page", {"page_state": page_state})
    # This registered action verifies its main-screen return before returning data.
    snapshot = await _call_recovery_action(
        "resonance_pc.player_data_refresh",
        {"stages": ["profile"], "profile_sections": ["fatigue"]},
        context=context, engine=engine,
    )
    fatigue = (snapshot.get("status") or {}).get("fatigue") or {}
    metadata = snapshot.get("metadata") or {}
    current, maximum = fatigue.get("current"), fatigue.get("max")
    if (type(current) is not int or current < 0 or type(maximum) is not int or maximum < 1
            or metadata.get("persisted") is not True
            or metadata.get("executed_profile_sections") != ["fatigue"]):
        _raise_error("recovery_fatigue_invalid", "Current fatigue refresh was not confirmed", snapshot)
    return current


_START_PROFILE_MAX_AGE_SEC = 120


def _read_start_profile_pair(snapshot: Any, app: Any, field: str) -> tuple[int, int] | None:
    if not isinstance(snapshot, dict):
        return None
    metadata, status = snapshot.get("metadata"), snapshot.get("status")
    if not isinstance(metadata, dict) or metadata.get("persisted") is not True or not isinstance(status, dict):
        return None
    pair = status.get(field)
    if not isinstance(pair, dict):
        return None
    current, maximum = pair.get("current"), pair.get("max")
    if type(current) is not int or current < 0 or type(maximum) is not int or maximum <= 0:
        return None
    observed_at, window = metadata.get(f"{field}_observed_at"), metadata.get(f"{field}_window")
    if not isinstance(observed_at, str) or not isinstance(window, str) or not window:
        return None
    try:
        observed = datetime.fromisoformat(observed_at)
    except ValueError:
        return None
    if observed.tzinfo is None:
        return None
    age = (datetime.now(timezone.utc) - observed).total_seconds()
    if not 0 <= age <= _START_PROFILE_MAX_AGE_SEC:
        return None
    try:
        current_window = fatigue_window_key(read_target_identity(getattr(app, "target_runtime", None)))
    except TargetRuntimeError:
        return None
    if window == current_window:
        return current, maximum
    return None


async def _plan_water_arrival(
    selection: dict, *, route, travel_costs, page_state, context, engine,
    app, ocr, vision, city_shop_data, persistent_data,
) -> dict:
    if selection.get("mode") == "thresholds":
        return {"success": True, "triggered": False, "status": "planned", "reason": None,
                "page_state": page_state, "selection": dict(selection)}
    observe_operation("sparkling_water.fatigue_refresh", "刷新当前疲劳", "started")
    current = await _refresh_recovery_fatigue(page_state=page_state, context=context, engine=engine)
    observe_operation("sparkling_water.fatigue_refresh", "当前疲劳已刷新", "completed", actual_fatigue=current)
    reporter = _ACTIVE_PROGRESS_REPORTER.get()
    if reporter:
        reporter.resources["actual_fatigue"] = current
    remaining = estimate_remaining_consumption(route, selection["city_index"], travel_costs)
    free_uses, _ = _water_counts(load_pc_user_info(persistent_data))
    selection.update(remaining)
    selection["remaining_free_uses"] = free_uses
    selection.update(plan_water_use(current, remaining["remaining_consumption"],
                                    selection["base_fatigue_reserve"], free_uses))
    logger.info("[FreightRecovery] water arrival plan=%s", selection)
    if selection["drink_count"] == 0:
        if reporter:
            await reporter.emit("sparkling_water", "skipped", city_index=selection["city_index"],
                                current_city=selection["city_name"], data={"reason": selection["reason"]})
        return {"success": True, "triggered": False, "status": "skipped",
                "reason": selection["reason"], "page_state": "city_main", "selection": dict(selection)}
    return {"success": True, "triggered": False, "status": "planned",
            "reason": None, "page_state": "city_main", "selection": dict(selection)}


async def _plan_and_execute_water_arrival(
    selection: dict, *, route, travel_costs, page_state, context, engine,
    app, ocr, vision, city_shop_data, persistent_data,
) -> dict:
    planned = await _plan_water_arrival(
        selection, route=route, travel_costs=travel_costs, page_state=page_state,
        context=context, engine=engine, app=app, ocr=ocr, vision=vision,
        city_shop_data=city_shop_data, persistent_data=persistent_data,
    )
    if planned["status"] == "skipped":
        return planned
    return await _execute_sparkling_water_stop(
        selection, page_state="city_main", app=app, ocr=ocr, vision=vision,
        city_shop_data=city_shop_data, persistent_data=persistent_data,
        context=context, engine=engine,
    )


async def _execute_sparkling_water_stop(
    selection: Dict[str, Any], *, page_state: str, app: Any, ocr: Any, vision: Any,
    city_shop_data: ResonancePcCityShopDataService, persistent_data: PersistentDataService,
    context: ExecutionContext | None = None, engine: ExecutionEngine | None = None,
    report_progress: bool = True,
) -> Dict[str, Any]:
    reporter = _ACTIVE_PROGRESS_REPORTER.get() if report_progress else None
    fields = {"city_index": selection["city_index"], "current_city": selection["city_name"]}
    if reporter is not None:
        await reporter.emit("sparkling_water", "started", **fields, data={"selection": selection})
    try:
        if page_state == "city_main":
            opened = await _call_recovery_action(
                "resonance_pc.open_city_panel_from_main", {}, context=context, engine=engine,
            )
            if opened.get("success") is not True or opened.get("page_state") != "city_panel":
                _raise_error("sparkling_water_panel_not_restored", "City panel was not confirmed before drinking", opened)
        elif page_state != "city_panel":
            _raise_error("sparkling_water_invalid_start_page", "Expected city main or city panel before drinking", {"page_state": page_state})
        result = await resonance_pc_drink_sparkling_water_from_city_panel(
            city_name=selection["city_name"], drink_count=selection["drink_count"],
            app=app, ocr=ocr, vision=vision, resonance_pc_city_shop_data=city_shop_data,
            persistent_data=persistent_data,
        )
        if result.get("success") is not True or result.get("page_state") != "city_panel":
            _raise_error("sparkling_water_not_completed", "Sparkling water task did not confirm return to city panel", result)
    except Exception as exc:
        if reporter is not None:
            await reporter.emit("sparkling_water", "failed", **fields, data={"error": str(exc), "code": getattr(exc, "code", None)})
        raise
    if reporter is not None:
        reporter.resources["water_basic_recovered_fatigue"] = int(result.get("completed_count") or 0) * 50
        await reporter.emit("sparkling_water", "completed", **fields, data={"result": result})
    return {**result, "triggered": True, "selection": dict(selection)}


def _make_freight_recovery_session(*, water_enabled, bento_enabled, water_start, water_stop,
                                  bento_start, bento_stop, priority, context, engine,
                                  app, ocr, vision, city_shop_data, persistent_data, market_data,
                                  medicine_enabled=False, medicine_start=600, medicine_stop=100,
                                  medicine_limits=None, planned_water=None, route=None):
    async def refresh(page_state):
        current = await _refresh_recovery_fatigue(page_state=page_state, context=context, engine=engine)
        reporter = _ACTIVE_PROGRESS_REPORTER.get()
        if reporter is not None:
            reporter.resources["actual_fatigue"] = current
        return current

    async def drink(selection, page_state):
        return await _execute_sparkling_water_stop(
            selection, page_state=page_state, app=app, ocr=ocr, vision=vision,
            city_shop_data=city_shop_data, persistent_data=persistent_data,
            context=context, engine=engine, report_progress=False,
        )

    async def consume(params, page_state):
        if page_state == "city_panel":
            main = await _call_recovery_action("resonance_pc.go_city_main_direct", {}, context=context, engine=engine)
            if main.get("success") is not True or main.get("page_state") != "city_main":
                _raise_error("recovery_main_not_restored", "Bento requires the main screen", main)
        elif page_state != "city_main":
            _raise_error("recovery_invalid_start_page", "Bento requires a confirmed main screen", {"page_state": page_state})
        return await engine.bind_execution(context).run_task(
            "tasks:bento_consumption_pc.yaml:bento_consumption_pc", params,
        )

    async def medicate(*, page_state, **params):
        if page_state != "city_main":
            _raise_error("recovery_invalid_start_page", "Fatigue medicine requires a confirmed main screen",
                         {"page_state": page_state})
        return await tracked_to_thread(consume_fatigue_medicine, app=app, ocr=ocr, vision=vision, **params)

    async def emit(stage, state, **fields):
        reporter = _ACTIVE_PROGRESS_REPORTER.get()
        if reporter is None:
            return
        result = fields["data"].get("result") or {}
        tracking = fields["data"].get("fatigue_tracking") or {}
        if tracking:
            derived = tracking.get("source") == "route_derived"
            reporter.resources.update(
                actual_fatigue=None if derived else tracking.get("current_fatigue"),
                estimated_fatigue=tracking.get("current_fatigue") if derived else None,
                fatigue_source=tracking.get("source"),
            )
        if state == "completed" and type(result.get("final_fatigue")) is int:
            reporter.resources["actual_fatigue"] = result["final_fatigue"]
            key = {"sparkling_water": "water_basic_recovered_fatigue", "bento": "bento_observed_recovered_fatigue",
                   "fatigue_medicine": "medicine_observed_recovered_fatigue"}[stage]
            recovered = result.get("recovered_fatigue")
            if type(recovered) is int:
                reporter.resources[key] = reporter.resources.get(key, 0) + recovered
        if fields["data"]["scope"] != "route":
            await reporter.emit("reposition", "running", current_city=fields["current_city"],
                                data={"recovery": {"stage": stage, "state": state, **fields["data"]}})
        else:
            await reporter.emit(stage, state, **fields)

    def replan_water(city_index, current_fatigue, include_current):
        planned_water.update(select_planned_water_stop(
            route, lambda city: _has_recovery_rest_point(city, city_shop_data),
            current_fatigue=current_fatigue, free_uses=planned_water["free_uses"],
            city_index=city_index, after_trade=True, include_current=include_current,
        ))

    return FreightRecoverySession(
        water_enabled=water_enabled, bento_enabled=bento_enabled,
        planned_water=planned_water, replan_water=replan_water if planned_water is not None else None,
        water_start=water_start, water_stop=water_stop, bento_start=bento_start, bento_stop=bento_stop,
        priority=priority, refresh_fatigue=refresh,
        water_counts=lambda: _water_counts(load_pc_user_info(persistent_data)),
        has_rest=lambda city: _has_recovery_rest_point(city, city_shop_data),
        drink_water=drink, consume_bentos=consume, emit=emit,
        medicine_enabled=medicine_enabled, medicine_start=medicine_start, medicine_stop=medicine_stop,
        medicine_limits=medicine_limits, consume_medicine=medicate,
        travel_cost=lambda leg: market_data.get_travel_fatigue(
            str(leg.get("from_city_id") or ""), str(leg.get("to_city_id") or "")),
    )


def _black_moon_purchase_gate(
    *, city_name: str, selected_item_ids: list[str], record_scope: str, catalog: dict,
    city_shop_data: ResonancePcCityShopDataService, persistent_data: PersistentDataService,
) -> dict:
    from ._black_moon_local_shop_state import resolve_purchase_week, read_city_record, selection_visit_completed

    city = city_shop_data.resolve_city(city_name)
    result = {
        "success": True, "status": "skipped", "reason": None, "triggered": False,
        "city_name": city["city_name"], "city_key": city["city_key"], "week_key": None,
        "completed_this_week": False, "has_selected_goods": False, "matched_item_ids": [],
    }
    if not selected_item_ids:
        result["reason"] = "empty_selection"
    elif city["city_key"] not in catalog["eligible_cities"]:
        result["reason"] = "city_not_eligible"
    elif not _has_recovery_rest_point(city_name, city_shop_data):
        result["reason"] = "no_rest_point"
    else:
        result["week_key"] = resolve_purchase_week(catalog["refresh_policy"])
        try:
            record = read_city_record(
                persistent_data, scope=record_scope, week_key=result["week_key"], city_key=city["city_key"],
            )
            completed = selection_visit_completed(record, selected_item_ids)
        except Exception as exc:
            _raise_error("black_moon_purchase_record_invalid", "Weekly purchase record cannot authorize another visit",
                         {"city_key": city["city_key"], "week_key": result["week_key"], "error": str(exc)})
        if completed:
            result.update(reason="completed_this_week", completed_this_week=True)
        else:
            result.update(status="pending", triggered=True)
    return result


async def _run_black_moon_local_purchase_task(
    *, city_name: str, city_key: str, purchase_table: dict, record_scope: str,
    progress_context: dict, context, engine,
) -> dict:
    del progress_context
    from ._black_moon_local_scan_contract import validated_selection_presence

    if context is None or engine is None:
        raise RuntimeError("Freight recovery requires the current execution context and engine")
    result = await engine.bind_execution(context).run_task(
        "tasks:black_moon_local_purchase_pc.yaml:black_moon_local_purchase_pc",
        {"city_name": city_name, "purchase_table": dict(purchase_table),
         "record_scope": record_scope, "exit_target": "rest_menu"},
    )
    if not isinstance(result, dict):
        detail = {"task_ref": "tasks:black_moon_local_purchase_pc.yaml:black_moon_local_purchase_pc"}
        attach_evidence(detail, evidence_from(result))
        _raise_error("recovery_invalid_result", "Recovery sub-task did not return an object", detail)
    try:
        presence = validated_selection_presence(result, [key for key, wanted in purchase_table.items() if wanted])
    except ValueError:
        presence = None
    if (not isinstance(result, dict) or result.get("success") is not True
            or result.get("status") not in {"completed", "skipped"}
            or result.get("page_state") != "rest_menu" or result.get("city_key") != city_key
            or not isinstance(result.get("week_key"), str)
            or type(result.get("completed_this_week")) is not bool
            or presence is None
            or (result.get("status") == "completed" and result.get("completed_this_week") is not True)):
        cancelled = isinstance(result, dict) and (
            result.get("status") == "cancelled" or "cancel" in str(result.get("reason") or "")
        )
        detail = {"result": result}
        attach_evidence(detail, evidence_from(result))
        _raise_error(
            "black_moon_local_purchase_cancelled" if cancelled else "black_moon_local_purchase_incomplete",
            "Local purchase did not confirm completion or skip and return to the rest menu",
            detail,
        )
    return dict(result)


def _retain_black_moon_purchase_receipt(
    purchase: dict, *, persistent_data: PersistentDataService, record_scope: str,
) -> None:
    """Retain durable receipts even when the child cannot return its result."""
    if not purchase.get("week_key") or not purchase.get("city_key") or persistent_data is None:
        return
    from ._black_moon_local_shop_state import read_city_record

    try:
        record = read_city_record(
            persistent_data, scope=record_scope, week_key=purchase["week_key"], city_key=purchase["city_key"],
        )
        if record is None:
            return
        matched_item_ids = sorted({
            item["item_id"]
            for visit in [record]
            for batch in visit["batches"].values() if batch["status"] == "confirmed"
            for item in batch["items"]
        })
        purchase.update(completed_this_week=record["completed"],
                        has_selected_goods=bool(matched_item_ids), matched_item_ids=matched_item_ids)
    except Exception as exc:
        purchase["receipt_recovery_error"] = str(exc)
        logger.warning("Could not retain Black Moon receipt city=%s week=%s error=%s",
                       purchase.get("city_key"), purchase.get("week_key"), exc)


async def _execute_freight_rest_stop(
    *, city_name: str, city_index: int, page_state: str, purchase_table: dict,
    record_scope: str, catalog: dict, purchase_visits: list[dict], progress_context: dict,
    water_selection: dict | None, route, travel_costs, context, engine,
    app, ocr, vision, city_shop_data, persistent_data,
) -> dict:
    """Gate shopping and plan cups before entering one shared rest visit."""
    _check_trade_cancelled()
    purchase = _black_moon_purchase_gate(
        city_name=city_name, selected_item_ids=[key for key, wanted in purchase_table.items() if wanted], record_scope=record_scope,
        catalog=catalog, city_shop_data=city_shop_data, persistent_data=persistent_data,
    )
    purchase.update(city_index=city_index, page_state=page_state)
    purchase_visits.append(purchase)
    reporter = _ACTIVE_PROGRESS_REPORTER.get()
    fields = {**progress_context, "city_index": city_index, "current_city": city_name}
    water = None
    water_started = False
    purchase_finished = not purchase["triggered"]
    restoring_city = False
    session = None
    try:
        if reporter is not None:
            await reporter.emit("black_moon_local_purchase", "started" if purchase["triggered"] else "skipped",
                                **fields, data={"result": dict(purchase)})
        if water_selection is not None:
            water = await _plan_water_arrival(
                water_selection, route=route, travel_costs=travel_costs, page_state=page_state,
                context=context, engine=engine, app=app, ocr=ocr, vision=vision,
                city_shop_data=city_shop_data, persistent_data=persistent_data,
            )
            page_state = water["page_state"]
        planned_cups = water_selection["drink_count"] if water_selection is not None else 0
        if not purchase["triggered"] and not planned_cups:
            purchase["page_state"] = page_state
            return {"page_state": page_state, "black_moon_local_purchase": dict(purchase), "sparkling_water": water}
        if page_state == "city_main":
            opened = await _call_recovery_action(
                "resonance_pc.open_city_panel_from_main", {}, context=context, engine=engine,
            )
            if opened.get("success") is not True or opened.get("page_state") != "city_panel":
                _raise_error("black_moon_rest_panel_not_restored", "City panel was not confirmed before rest", opened)
        elif page_state != "city_panel":
            _raise_error("black_moon_rest_invalid_start_page", "Expected a city page before rest", {"page_state": page_state})
        point = city_shop_data.resolve_shop_point(city_name=city_name, shop_name="rest")
        _check_trade_cancelled()
        layout = await tracked_to_thread(load_sparkling_water_layout, vision)
        session = SparklingWaterSession(app=app, vision=vision, layout=layout)
        await session.enter_rest(point)
        if purchase["triggered"]:
            child = await _run_black_moon_local_purchase_task(
                city_name=point["city_name"], city_key=point["city_key"],
                purchase_table=purchase_table, record_scope=record_scope,
                progress_context=fields, context=context, engine=engine,
            )
            purchase.update(child)
            purchase_finished = True
            if reporter is not None:
                await reporter.emit("black_moon_local_purchase", child["status"], **fields,
                                    data={"result": dict(purchase)})
        _check_trade_cancelled()
        if planned_cups:
            water_started = True
            if reporter is not None and water_selection.get("mode") != "thresholds":
                await reporter.emit("sparkling_water", "started", **fields, data={"selection": water_selection})
            result = await _drink_sparkling_water_from_rest_menu(
                session=session, city_name=point["city_name"], drink_count=planned_cups,
                persistent_data=persistent_data,
            )
            if result.get("success") is not True or result.get("page_state") != "rest_menu":
                _raise_error("sparkling_water_not_completed", "Drinking did not return to the shared rest menu", result)
            water = {**result, "city_key": point["city_key"], "triggered": True,
                     "selection": dict(water_selection)}
        restoring_city = True
        await session.return_to_city(
            lambda: resonance_pc_read_city_name_on_city_panel(app=app, vision=vision, timeout_sec=0.5),
            point["city_key"],
        )
        purchase["page_state"] = "city_panel"
        if water is not None:
            water["page_state"] = "city_panel"
        if water_started and reporter is not None and water_selection.get("mode") != "thresholds":
            reporter.resources["water_basic_recovered_fatigue"] = int(water.get("completed_count") or 0) * 50
            await reporter.emit("sparkling_water", "completed", **fields, data={"result": water})
        return {"page_state": "city_panel", "black_moon_local_purchase": dict(purchase), "sparkling_water": water}
    except asyncio.CancelledError:
        if not purchase_finished or restoring_city:
            purchase.update(success=False, status="cancelled", reason="black_moon_local_purchase_cancelled",
                            page_state="unknown")
        _retain_black_moon_purchase_receipt(
            purchase, persistent_data=persistent_data, record_scope=record_scope,
        )
        if reporter is not None:
            await reporter.emit("sparkling_water" if water_started else "black_moon_local_purchase",
                                "cancelled", **fields, data={"result": dict(purchase)})
        raise
    except Exception as exc:
        cancelled = "cancel" in str(getattr(exc, "code", ""))
        if not cancelled:
            await capture_failure(exc, origin="source", metadata={
                "stage": getattr(session, "stage", "rest_entry"),
                "error_code": getattr(exc, "code", type(exc).__name__),
            })
        if not purchase_finished or restoring_city:
            child = (getattr(exc, "detail", {}) or {}).get("result")
            if isinstance(child, dict):
                purchase.update(child)
            purchase.update(success=False,
                            status="cancelled" if cancelled else "failed",
                            reason=getattr(exc, "code", "black_moon_local_purchase_failed"), page_state="unknown")
        _retain_black_moon_purchase_receipt(
            purchase, persistent_data=persistent_data, record_scope=record_scope,
        )
        if reporter is not None:
            await reporter.emit("sparkling_water" if water_started else "black_moon_local_purchase",
                                "cancelled" if cancelled else "failed",
                                **fields, data={"result": dict(purchase), "error": str(exc)})
        water_receipt = ({"requested_count": planned_cups,
                          "completed_count": int(getattr(session, "completed", 0)),
                          "sparkling_water": dict(water or {})} if water_started else {})
        if isinstance(exc, CityTradeFlowError):
            exc.detail = {**exc.detail, **water_receipt}
            raise
        error = CityTradeFlowError("black_moon_local_purchase_cancelled" if cancelled else "black_moon_rest_stop_failed",
                                   "Shared rest visit failed; route cannot continue",
                                   {"code": getattr(exc, "code", None), "message": str(exc),
                                    "purchase": dict(purchase), **water_receipt})
        attach_evidence(error, evidence_from(exc))
        raise error from exc


async def _execute_route(
    *,
    route: List[Dict[str, Any]],
    start_page_state: str,
    negotiation_max_attempts: int = DEFAULT_NEGOTIATION_MAX_ATTEMPTS,
    arrival_timeout_seconds: float = 3600.0,
    app: Any,
    ocr: Any,
    vision: Any,
    city_shop_data: ResonancePcCityShopDataService,
    state_store: StateStoreService,
    auto_cape_island_investment: bool = False,
    cape_island_actions: list[str] | None = None,
    auto_trade_goods_investment: bool = False,
    trade_goods_investment_mode: int = 10,
    auto_rubbish_recycling: bool = True,
    auto_pickup: bool = False,
    auto_escort: bool = False,
    engine: ExecutionEngine | None = None,
    sparkling_water_plan: Optional[Dict[str, Any]] = None,
    auto_black_moon_local_purchase: bool = False,
    black_moon_purchase_table: dict | None = None,
    black_moon_purchase_record_scope: str = "default",
    black_moon_catalog: dict | None = None,
    persistent_data: PersistentDataService | None = None,
    recovery_context: ExecutionContext | None = None,
    recovery_travel_costs: Optional[Dict[str, Any]] = None,
    auto_pickup_interval_sec: float = 0.5,
    trailer_plan: FreightTrailerPlan | None = None,
    recovery_session: FreightRecoverySession | None = None,
    passenger_session: FreightPassengerSession | None = None,
    on_arrival=None,
    visit_offset: int = 0,
    preview_leg_count: int | None = None,
    visit_trade=None,
    journal=None,
    segment_number: int = 0,
    wants_passengers: bool = False,
    opening_visits: list | None = None,
) -> Dict[str, Any]:
    reporter = _ACTIVE_PROGRESS_REPORTER.get()
    route_state = await resonance_pc_trade_route_execution_init(route=route, state_store=state_store)
    route_run_key = str(route_state.get("run_key") or "")
    page_state = start_page_state
    leg_results: List[Dict[str, Any]] = []
    failure: Optional[Dict[str, Any]] = None
    rubbish_recycling_attempted = False
    selection = sparkling_water_plan if sparkling_water_plan is not None else {}
    water_result: Dict[str, Any] = {"triggered": False, "status": "not_triggered", "reason": selection.get("reason")}
    purchase_visits: list[dict] = list(opening_visits or [])
    count = preview_leg_count if preview_leg_count is not None else len(route)
    declined_batch = False

    async def report_passenger_interruption(exc: BaseException, status: str, *,
                                            travel=None, city_index=None) -> None:
        if passenger_session is None:
            return
        snapshot = passenger_session.mark_failure(exc, travel=travel, city_index=city_index)
        if isinstance(getattr(recovery_context, "data", None), dict):
            recovery_context.data["freight_passenger"] = snapshot
        logger.error("[FreightPassenger] interrupted snapshot=%s",
                     json.dumps(snapshot, ensure_ascii=False, default=str))
        if reporter is not None:
            await reporter.emit("passenger_planning", status, data={"passenger": snapshot})

    async def boundary_cancellation(
        city_index: int, *, travel: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        try:
            # Give pending cancellation a turn. The station/panel probes gate the next input.
            if travel is not None:
                await asyncio.sleep(0)
            _check_trade_cancelled()
        except CityTradeFlowError as exc:
            if exc.code != "trade_cancelled":
                raise
            cancelled = {"status": "cancelled", "reason": exc.code, "should_continue": False,
                         "error": exc.to_dict()}
            evidence = evidence_from(exc)
            attach_evidence(cancelled["error"], evidence)
            attach_evidence(cancelled, evidence)
            await report_passenger_interruption(exc, "cancelled", travel=travel, city_index=city_index)
            return cancelled
        return None

    try:
        for local_index, leg in enumerate(route):
            index = visit_offset + local_index
            progress_fields = {
                "leg_index": index,
                "leg_count": count,
                "city_index": index,
                "city_count": count + 1,
                "from_city": str(leg.get("from_city") or ""),
                "to_city": str(leg.get("to_city") or ""),
                "current_city": str(leg.get("from_city") or ""),
            }
            if reporter is not None:
                await reporter.emit("leg", "started", **progress_fields, data={"leg": dict(leg)})
            failure = await boundary_cancellation(
                index, travel=leg_results[-1].get("travel") if leg_results else None,
            )
            if failure:
                break
            try:
                if local_index == 0 and passenger_session is not None and not passenger_session.initialized:
                    initialized = await passenger_session.initialize(
                        page_state=page_state, app=app, ocr=ocr, vision=vision,
                        ensure_main=_passenger_ensure_main, index=index)
                    page_state = initialized["page_state"]
                if index == 0 and auto_black_moon_local_purchase and opening_visits is None:
                    rest = await _execute_freight_rest_stop(
                        city_name=str(leg.get("from_city") or ""), city_index=0, page_state=page_state,
                        purchase_table=black_moon_purchase_table or {},
                        record_scope=black_moon_purchase_record_scope, catalog=black_moon_catalog,
                        purchase_visits=purchase_visits, progress_context=progress_fields,
                        water_selection=None, route=route, travel_costs=recovery_travel_costs,
                        context=recovery_context, engine=engine, app=app, ocr=ocr, vision=vision,
                        city_shop_data=city_shop_data, persistent_data=persistent_data,
                    )
                    page_state = rest["page_state"]
                leg_result = await _execute_trade_leg(
                    index=index,
                    leg=leg,
                    visit_trade=visit_trade, journal=journal, segment_number=segment_number,
                    sell_raise_to_cap=(
                        bool(route[local_index - 1].get("raise_to_cap")) if local_index > 0 else False
                    ),
                    page_state=page_state,
                    negotiation_max_attempts=negotiation_max_attempts,
                    arrival_timeout_seconds=arrival_timeout_seconds,
                    auto_pickup=auto_pickup,
                    **({"auto_escort": True} if auto_escort else {}),
                    auto_pickup_interval_sec=auto_pickup_interval_sec,
                    app=app,
                    ocr=ocr,
                    vision=vision,
                    city_shop_data=city_shop_data,
                    progress_fields=progress_fields,
                    auto_cape_island_investment=bool(auto_cape_island_investment),
                    cape_island_actions=cape_island_actions,
                    auto_trade_goods_investment=bool(auto_trade_goods_investment),
                    trade_goods_investment_mode=trade_goods_investment_mode,
                    auto_rubbish_recycling=bool(
                        auto_rubbish_recycling
                        and not rubbish_recycling_attempted
                        and is_rubbish_recycling_arrival(leg)
                    ),
                    engine=engine,
                    context=recovery_context,
                    **({"recovery_session": recovery_session} if recovery_session is not None else {}),
                    **({"passenger_session": passenger_session} if passenger_session is not None else {}),
                    **({"on_arrival": on_arrival} if on_arrival is not None else {}),
                    **({"use_trailer": True, "trailer_daily_first_n": trailer_plan.daily_first_n,
                        "trailer_payment": trailer_plan.payment}
                       if trailer_plan is not None and trailer_plan.should_use("route", index) else {}),
                )
            except Exception as exc:
                if not hasattr(exc, "code") and visit_trade is None:
                    raise
                code = str(getattr(exc, "code", type(exc).__name__))
                failure = {"status": "cancelled" if "cancel" in code else "failed",
                           "reason": code, "failed_leg_index": index,
                           "error": {"code": code, "message": str(exc),
                                     "detail": dict(getattr(exc, "detail", {}) or {})}}
                attach_evidence(failure["error"], evidence_from(exc))
                attach_evidence(failure, evidence_from(exc))
                failed_leg = {"leg": leg, **failure}
                island_visit = failure["error"]["detail"].get("cape_island_visit")
                if island_visit:
                    failed_leg["cape_island_investment"] = island_visit
                confirmed_trade = failure["error"]["detail"].get("city_trade")
                if isinstance(confirmed_trade, dict):
                    failed_leg["city_trade"] = confirmed_trade
                confirmed_travel = failure["error"]["detail"].get("travel")
                failure_city_index = index
                if isinstance(confirmed_travel, dict):
                    failed_leg["travel"] = confirmed_travel
                    if confirmed_travel.get("success") is True:
                        failure_city_index = index + 1
                        await resonance_pc_trade_route_execution_update(
                            run_key=route_run_key, leg=leg,
                            travel_status=str(confirmed_travel.get("status") or "ok"),
                            reason=None, blocked_at=None, fatigue_medicine_used=[],
                            fatigue_medicine_use_count=0, state_store=state_store)
                if passenger_session is not None:
                    failed_leg["passenger"] = passenger_session.mark_failure(
                        exc, travel=confirmed_travel, city_index=failure_city_index)
                leg_results.append(failed_leg)
                page_state = "unknown"
                if reporter:
                    data = dict(failure)
                    if "passenger" in failed_leg:
                        data["passenger"] = failed_leg["passenger"]
                    await reporter.emit("leg", failure["status"], **progress_fields, data=data)
                break
            page_state = str(leg_result.get("page_state") or "city_main")
            if bool((leg_result.get("rubbish_recycling") or {}).get("triggered")):
                rubbish_recycling_attempted = True
            travel = dict(leg_result.get("travel") or {})
            if trailer_plan is not None:
                trailer_plan.observe("route", index, travel)
            if travel.get("success") is False and str(travel.get("status") or "").lower() != "blocked":
                _raise_error("trade_arrival_not_confirmed", "Arrival failed; cannot continue city actions", travel)
            water_due = bool(recovery_session is None and selection.get("planned")
                             and selection.get("city_index") == index + 1)
            if (str(travel.get("status") or "ok").lower() not in {"blocked", "failed", "cancelled"}
                    and travel.get("success") is True and (auto_black_moon_local_purchase or water_due)):
                try:
                    if auto_black_moon_local_purchase:
                        rest = await _execute_freight_rest_stop(
                            city_name=str(leg.get("to_city") or ""), city_index=index + 1, page_state=page_state,
                            purchase_table=black_moon_purchase_table or {},
                            record_scope=black_moon_purchase_record_scope, catalog=black_moon_catalog,
                            purchase_visits=purchase_visits, progress_context=progress_fields,
                            water_selection=selection if water_due else None,
                            route=route, travel_costs=recovery_travel_costs,
                            context=recovery_context, engine=engine, app=app, ocr=ocr, vision=vision,
                            city_shop_data=city_shop_data, persistent_data=persistent_data,
                        )
                        page_state = rest["page_state"]
                        leg_result["black_moon_local_purchase"] = rest["black_moon_local_purchase"]
                        if water_due:
                            water_result = rest["sparkling_water"]
                    else:
                        water_result = await _plan_and_execute_water_arrival(
                            selection, page_state=page_state, app=app, ocr=ocr, vision=vision,
                            city_shop_data=city_shop_data, persistent_data=persistent_data,
                            route=route, travel_costs=recovery_travel_costs,
                            context=recovery_context, engine=engine,
                        )
                        page_state = water_result["page_state"]
                    leg_result["page_state"] = page_state
                    if water_due:
                        leg_result["sparkling_water"] = water_result
                except Exception as exc:
                    # Preserve the existing drinking-only exception contract.
                    if visit_trade is None and ((recovery_session is None and not auto_black_moon_local_purchase)
                                                or not hasattr(exc, "code")):
                        raise
                    code = str(getattr(exc, "code", type(exc).__name__))
                    failure = {"status": "cancelled" if "cancel" in code else "failed",
                               "reason": code, "failed_leg_index": index,
                               "error": {"code": code, "message": str(exc),
                                         "detail": dict(getattr(exc, "detail", {}) or {})}}
                    attach_evidence(failure["error"], evidence_from(exc))
                    attach_evidence(failure, evidence_from(exc))
                    leg_result.update(failure, page_state="unknown")
                    # Arrival is confirmed even when its subsequent recovery fails.
                    await resonance_pc_trade_route_execution_update(
                        run_key=route_run_key, leg=leg, travel_status=str(travel.get("status") or "ok"),
                        reason=travel.get("reason"), blocked_at=travel.get("blocked_at"),
                        fatigue_medicine_used=travel.get("fatigue_medicine_used") or [],
                        fatigue_medicine_use_count=int(travel.get("fatigue_medicine_use_count") or 0),
                        state_store=state_store,
                    )
                    if auto_black_moon_local_purchase and purchase_visits:
                        leg_result["black_moon_local_purchase"] = dict(purchase_visits[-1])
                    leg_results.append(leg_result)
                    page_state = "unknown"
                    if reporter is not None:
                        await reporter.emit("leg", failure["status"], **progress_fields, data=failure)
                    break
            update = await resonance_pc_trade_route_execution_update(
                run_key=route_run_key,
                leg=leg,
                travel_status=str(travel.get("status") or "ok"),
                reason=travel.get("reason"),
                blocked_at=travel.get("blocked_at"),
                fatigue_medicine_used=travel.get("fatigue_medicine_used") or [],
                fatigue_medicine_use_count=int(travel.get("fatigue_medicine_use_count") or 0),
                state_store=state_store,
            )
            blocked = str(update.get("status") or "").lower() == "blocked"
            leg_result["status"] = "blocked" if blocked else "completed"
            leg_results.append(leg_result)
            if reporter is not None:
                data = {"travel": travel}
                if "passenger" in leg_result:
                    data["passenger"] = leg_result["passenger"]
                await reporter.emit(
                    "leg",
                    "blocked" if blocked else "completed",
                    **progress_fields,
                    data=data,
                )
            # Recruitment was safely declined after procurement. The cargo has now reached its buyer.
            declined_batch = (not blocked and local_index == 0 and wants_passengers
                              and leg_result.get("passenger_recruited") is False)
            failure = await boundary_cancellation(index if blocked else index + 1, travel=travel)
            if failure or blocked or declined_batch:
                break
        summary = await resonance_pc_trade_route_execution_summary(route_run_key, state_store=state_store)
        if failure:
            summary.update(failure)
        summary["page_state"] = page_state
        summary["leg_results"] = leg_results
        summary["sparkling_water"] = water_result
        summary["black_moon_local_purchase"] = {
            "enabled": auto_black_moon_local_purchase, "record_scope": black_moon_purchase_record_scope,
            "purchase_table": dict(black_moon_purchase_table or {}), "visits": purchase_visits,
            "triggered_count": sum(visit.get("triggered") is True for visit in purchase_visits),
            "has_selected_goods": any(visit.get("has_selected_goods") is True for visit in purchase_visits),
            "matched_item_ids": sorted({item_id for visit in purchase_visits
                                        for item_id in visit.get("matched_item_ids", [])}),
        }
        # The shared route store uses "ok" for completion. Freight exposes
        # "completed" only after every leg has a confirmed arrival.
        completed_leg_count = sum(
            item.get("status") == "completed"
            and (item.get("travel") or {}).get("success") is True
            and str((item.get("travel") or {}).get("status") or "ok").lower()
            not in {"blocked", "failed", "cancelled"}
            for item in leg_results
        )
        store_status = str(summary.get("status") or "").lower()
        if declined_batch and completed_leg_count == 1 and not failure:
            summary.update(status="completed", should_continue=False, route_count=1,
                           current_leg=None, completed_leg_count=1, passenger_declined=True)
        elif not failure and store_status == "ok":
            if route and len(leg_results) == len(route) == completed_leg_count:
                summary.update(status="completed", should_continue=False,
                               completed_leg_count=completed_leg_count, route_count=len(route))
            else:
                summary.update(status="failed", should_continue=False,
                               reason="route_completion_not_confirmed")
        logger.info(
            "[TradeRoute] phase=summary store_status=%s status=%s confirmed_legs=%s/%s "
            "page_state=%s reason=%s",
            store_status, summary.get("status"), completed_leg_count, len(route),
            page_state, summary.get("reason"),
        )
        island_results = [
            dict(item.get("cape_island_investment") or {})
            for item in leg_results
            if bool((item.get("cape_island_investment") or {}).get("triggered"))
        ]
        summary["cape_island_triggered_count"] = len(island_results)
        summary["cape_island_invested_count"] = sum(
            1 for item in island_results if (item.get("investment") or item).get("status") == "invested"
        )
        summary["cape_island_collected_amount"] = sum(
            item["income"]["collected_amount"] for item in island_results if item.get("income")
        )
        summary["cape_island_garbage_collected_count"] = sum(
            item["garbage"]["collected_count"] for item in island_results if item.get("garbage")
        )
        summary["cape_island_skipped_count"] = sum(
            1 for item in island_results if str(item.get("status") or "") == "skipped"
        )
        rubbish_results = [
            dict(item.get("rubbish_recycling") or {})
            for item in leg_results
            if bool((item.get("rubbish_recycling") or {}).get("triggered"))
        ]
        summary["rubbish_recycling_triggered_count"] = len(rubbish_results)
        summary["rubbish_recycling_status"] = (
            str(rubbish_results[0].get("status") or "unknown")
            if rubbish_results
            else "not_triggered"
        )
        summary["rubbish_recycling_city_id"] = (
            str(rubbish_results[0].get("city_id") or "") if rubbish_results else None
        )
        summary["rubbish_recycling_city_name"] = (
            str(rubbish_results[0].get("city_name") or "") if rubbish_results else None
        )
        return summary
    except BaseException as exc:
        await report_passenger_interruption(
            exc, "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed",
        )
        raise
    finally:
        if route_run_key:
            await resonance_pc_trade_route_execution_cleanup(route_run_key, state_store=state_store)


def _confirmed_trade_fatigue(city_trade: dict) -> int | None:
    """Only explicit negotiation receipts can justify skipping a profile read."""
    total = 0
    for side in ("sell", "buy"):
        action = city_trade.get(side)
        if side == "buy" and side in city_trade and action is None:
            continue
        if not isinstance(action, dict) or action.get("success") is not True:
            return None
        receipt = action.get("negotiation")
        if not isinstance(receipt, dict):
            return None
        cost = receipt.get("actual_fatigue_used")
        if cost is None and receipt.get("skipped") is True and receipt.get("requested_to_cap") is False:
            continue
        if type(cost) is not int or cost < 0:
            return None
        total += cost
    return total


async def _execute_trade_leg(
    *,
    index: int,
    leg: Dict[str, Any],
    sell_raise_to_cap: bool,
    page_state: str,
    negotiation_max_attempts: int,
    arrival_timeout_seconds: float = 3600.0,
    app: Any,
    ocr: Any,
    vision: Any,
    city_shop_data: ResonancePcCityShopDataService,
    progress_fields: Optional[Dict[str, Any]] = None,
    auto_cape_island_investment: bool = False,
    cape_island_actions: list[str] | None = None,
    auto_trade_goods_investment: bool = False,
    trade_goods_investment_mode: int = 10,
    auto_rubbish_recycling: bool = True,
    auto_pickup: bool = False,
    auto_escort: bool = False,
    engine: ExecutionEngine | None = None,
    context: ExecutionContext | None = None,
    auto_pickup_interval_sec: float = 0.5,
    use_trailer: bool = False,
    trailer_daily_first_n: int = 1,
    trailer_payment: str = "gold",
    recovery_session: FreightRecoverySession | None = None,
    passenger_session: FreightPassengerSession | None = None,
    on_arrival=None,
    visit_trade=None,
    journal=None,
    segment_number: int = 0,
) -> Dict[str, Any]:
    reporter = _ACTIVE_PROGRESS_REPORTER.get()
    progress_fields = dict(progress_fields or {})
    if visit_trade is not None:
        city_trade = await visit_trade(index, leg, sell_raise_to_cap, page_state, progress_fields)
    else:
        if page_state == "city_main":
            _check_trade_cancelled()
            await tracked_to_thread(resonance_pc_open_city_panel_from_main, app=app, vision=vision)
            page_state = "city_panel"
        elif page_state != "city_panel":
            _raise_error(
                "unexpected_page_state_before_city_trade",
                "Route execution expected city_panel or city_main.",
                {"page_state": page_state, "leg": leg},
            )

        city_trade = await _execute_freight_city_trade(
            auto_trade_goods_investment=bool(auto_trade_goods_investment and index > 0),
            trade_goods_investment_mode=trade_goods_investment_mode,
            context=context, engine=engine,
            current_city=str(leg.get("from_city") or ""),
            buy_products=list(leg.get("buy_products") or []),
            books_used=int(leg.get("books_used") or 0),
            sell_raise_to_cap=bool(sell_raise_to_cap),
            buy_bargain_to_cap=bool(leg.get("bargain_to_cap")),
            negotiation_max_attempts=negotiation_max_attempts,
            app=app,
            ocr=ocr,
            vision=vision,
            city_shop_data=city_shop_data,
            progress_context=progress_fields,
        )
    page_state = str(city_trade.get("page_state") or "city_main")
    if city_trade.get("success") is not True or page_state != "city_main":
        _raise_error("city_trade_not_confirmed", "Trade failed; departure is disabled", city_trade)

    recovered = None
    if recovery_session is not None:
        try:
            recovered = await recovery_session.check(
                city_name=str(leg.get("from_city") or ""), city_index=index,
                page_state=page_state, phase="pre_departure", confirm_after_trade=True,
                confirmed_trade_fatigue=_confirmed_trade_fatigue(city_trade) if index == 0 else None)
        except Exception as exc:
            if hasattr(exc, "code") and isinstance(getattr(exc, "detail", None), dict):
                exc.detail = {**exc.detail, "city_trade": city_trade}
            raise
        page_state = recovered["page_state"]

    recruited = None
    if passenger_session is not None:
        try:
            recruited = await passenger_session.before_departure(
                index, page_state=page_state, app=app, ocr=ocr, vision=vision,
                ensure_main=_passenger_ensure_main)
            page_state = recruited["page_state"]
        except BaseException as exc:
            passenger_session.mark_failure(exc, city_index=index)
            if isinstance(getattr(exc, "detail", None), dict):
                exc.detail = {**exc.detail, "city_trade": city_trade,
                              "passenger": passenger_session.snapshot()}
            raise
    if reporter is not None:
        await reporter.emit("travel", "started", **progress_fields)
    _check_trade_cancelled()
    if recovery_session is not None:
        travel_fatigue_cost = recovery_session.begin_travel(leg)
        if reporter is not None:
            reporter.resources.update(actual_fatigue=None, estimated_fatigue=None, fatigue_source=None)
    try:
        async def depart():
            return await tracked_to_thread(
                resonance_pc_intercity_depart_and_wait,
                to_city_name=str(leg.get("to_city") or ""),
                from_city_name=str(leg.get("from_city") or ""),
                enter_station_timeout_seconds=arrival_timeout_seconds,
                auto_pickup=auto_pickup,
                **({"auto_escort": True} if auto_escort else {}),
                auto_pickup_interval_sec=auto_pickup_interval_sec,
                location_file_path="data/meta/location_pc.json",
                city_search_region=[130, 120, 1000, 500],  # exclude top HUD; bottom unchanged
                drag_center=[640, 360],
                drag_span_px=900,
                max_search_steps=12,
                fallback_enabled=True,
                target_match_mode="contains",
                click_y_offset=-15,
                drag_duration_sec=1.0,
                drag_hold_sec=0.5,
                app=app,
                ocr=ocr,
                vision=vision,
                **({"capture_departure_fatigue": True} if recovery_session is not None else {}),
                **({"expect_passenger_settlement": True}
                   if passenger_session is not None and passenger_session.loaded_destination is not None
                   and passenger_session.loaded_destination.get("city_index") == index + 1 else {}),
                **({"use_trailer": True, "trailer_daily_first_n": trailer_daily_first_n,
                    "trailer_payment": trailer_payment} if use_trailer else {}),
            )
        travel = (await journal.run(segment_number, index, "travel", depart,
                                    intent={"from": leg["from_city_id"], "to": leg["to_city_id"]})
                  if journal else await depart())
    except BaseException as exc:
        exc.detail = {**(getattr(exc, "detail", None) or {}), "city_trade": city_trade}
        if passenger_session is not None:
            passenger_session.mark_failure(exc, city_index=index)
            exc.detail["passenger"] = passenger_session.snapshot()
        raise
    if recovery_session is not None:
        recovery_session.observe_travel(travel, travel_fatigue_cost)
    travel_status = str(travel.get("status") or "ok").lower()
    if travel.get("success") is False and travel_status != "blocked":
        _raise_error("trade_arrival_not_confirmed", "到站未确认", {"travel": travel, "city_trade": city_trade})
    if reporter is not None:
        arrival_fields = dict(progress_fields)
        arrival_fields["city_index"] = int(progress_fields.get("city_index", index))
        if travel_status == "blocked":
            arrival_fields["current_city"] = str(leg.get("from_city") or "")
        else:
            arrival_fields["city_index"] += 1
            arrival_fields["current_city"] = str(leg.get("to_city") or "")
        await reporter.emit(
            "arrival",
            "blocked" if travel_status == "blocked" else "completed",
            **arrival_fields,
            data={"travel": dict(travel)},
        )
    page_state = str(travel.get("page_state") or (
        "unknown" if travel_status == "blocked" and travel.get("trailer_service") else "city_main"
    ))
    if (on_arrival is not None and travel_status in {"ok", "completed", "arrived"}
            and travel.get("success") is True and travel.get("arrival_status", "arrived") == "arrived"):
        try:
            page_state = await on_arrival(leg, index + 1, page_state, city_trade)
        except BaseException as exc:
            exc.detail = {**(getattr(exc, "detail", None) or {}), "city_trade": city_trade, "travel": travel}
            raise
    passenger_failure = None
    if passenger_session is not None:
        if travel.get("success") is True and travel_status not in {"blocked", "failed", "cancelled"}:
            try:
                settled = await passenger_session.after_arrival(
                    index + 1, page_state=page_state, app=app, ocr=ocr, vision=vision,
                    ensure_main=_passenger_ensure_main)
                page_state = settled["page_state"]
            except BaseException as exc:
                passenger_session.mark_failure(exc, travel=travel, city_index=index + 1)
                if isinstance(getattr(exc, "detail", None), dict):
                    exc.detail = {**exc.detail, "city_trade": city_trade, "travel": travel,
                                  "passenger": passenger_session.snapshot()}
                raise
        else:
            passenger_failure = passenger_session.mark_failure(
                CityTradeFlowError(str(travel.get("reason") or "passenger_travel_unconfirmed"),
                                   "Travel with passengers did not complete", {"travel": travel}),
                travel=travel, city_index=index)
    cape_island_investment: Dict[str, Any] = {
        "triggered": False,
        "status": "not_applicable",
        "reason": None,
    }
    island_actions = normalize_cape_island_actions(cape_island_actions)
    if (
        bool(auto_cape_island_investment)
        and island_actions
        and travel_status != "blocked"
        and bool(travel.get("success", True))
        and _is_cape_city_arrival(leg)
    ):
        island_phase = cape_island_phase(island_actions)
        investment_fields = dict(progress_fields)
        investment_fields.update(
            city_index=int(progress_fields.get("city_index", index)) + 1,
            current_city=str(leg.get("to_city") or ""),
        )
        if reporter is not None:
            await reporter.emit(island_phase, "started", **investment_fields)
        try:
            cape_island_investment = await _execute_cape_island_investment_after_arrival(
                leg_index=index,
                leg=leg,
                cape_island_actions=island_actions,
                app=app,
                ocr=ocr,
                vision=vision,
                city_shop_data=city_shop_data,
                engine=engine,
            )
            page_state = str(cape_island_investment.get("page_state") or "city_main")
        except Exception as exc:
            exc.detail = {**(getattr(exc, "detail", None) or {}), "city_trade": city_trade, "travel": travel}
            if reporter is not None:
                await reporter.emit(
                    island_phase,
                    "failed",
                    **investment_fields,
                    data={"error_type": type(exc).__name__, "message": str(exc)},
                )
            raise
        if reporter is not None:
            investment_status = str(cape_island_investment.get("status") or "").lower()
            await reporter.emit(
                island_phase,
                "skipped" if investment_status == "skipped" else "completed",
                **investment_fields,
                data={island_phase: dict(cape_island_investment)},
            )
    rubbish_recycling: Dict[str, Any] = {
        "triggered": False,
        "attempted": False,
        "status": "not_applicable",
        "reason": None,
    }
    if (
        bool(auto_rubbish_recycling)
        and travel_status in {"ok", "arrived", "completed"}
        and travel.get("success") is True
        and travel.get("arrival_status", "arrived") == "arrived"
        and is_rubbish_recycling_arrival(leg)
    ):
        rubbish_fields = dict(progress_fields)
        rubbish_fields.update(
            city_index=int(progress_fields.get("city_index", index)) + 1,
            current_city=str(leg.get("to_city") or ""),
        )
        if reporter is not None:
            await reporter.emit("rubbish_recycling", "started", **rubbish_fields)
        try:
            rubbish_recycling = await _execute_rubbish_recycling_after_arrival(
                leg_index=index,
                leg=leg,
                app=app,
                ocr=ocr,
                vision=vision,
                city_shop_data=city_shop_data,
            )
            page_state = str(rubbish_recycling.get("page_state") or "city_panel")
        except Exception as exc:
            exc.detail = {**(getattr(exc, "detail", None) or {}), "city_trade": city_trade, "travel": travel}
            if reporter is not None:
                await reporter.emit(
                    "rubbish_recycling",
                    "failed",
                    **rubbish_fields,
                    data={"error_type": type(exc).__name__, "message": str(exc)},
                )
            raise
        if reporter is not None:
            rubbish_status = str(rubbish_recycling.get("status") or "").lower()
            await reporter.emit(
                "rubbish_recycling",
                "skipped" if rubbish_status == "empty" else "completed",
                **rubbish_fields,
                data={"rubbish_recycling": dict(rubbish_recycling)},
            )
    return {
        "index": int(index),
        "status": "pending",
        "leg": dict(leg),
        "city_trade": city_trade,
        **({"recovery": recovered["recovery"]} if recovered and "recovery" in recovered else {}),
        "travel": travel,
        **({"passenger_recruited": bool(recruited.get("triggered"))} if recruited else {}),
        **({"passenger": passenger_failure} if passenger_failure is not None else {}),
        "cape_island_investment": cape_island_investment,
        "rubbish_recycling": rubbish_recycling,
        "page_state": page_state,
    }


def _is_cape_city_arrival(leg: Dict[str, Any]) -> bool:
    return bool(
        str(leg.get("to_city_id") or "").strip() == "11"
        or str(leg.get("to_city_key") or "").strip().lower() == "cape_city"
        or str(leg.get("to_city") or "").strip() == "海角城"
    )


async def _execute_cape_island_investment_after_arrival(
    *,
    leg_index: int,
    leg: Dict[str, Any],
    app: Any,
    ocr: Any,
    vision: Any,
    city_shop_data: ResonancePcCityShopDataService,
    engine: ExecutionEngine | None,
    cape_island_actions: list[str],
) -> Dict[str, Any]:
    if engine is None:
        raise RuntimeError("Cape island investment requires the active execution engine")
    started_at = time.monotonic()
    arrival_city = str(leg.get("to_city") or "海角城")
    operation = cape_island_phase(cape_island_actions)
    label = "蜃息岛到站操作"
    island_result = {}
    logger.info(
        "Cape island arrival action=%s leg_index=%s from_city=%s to_city=%s to_city_id=%s",
        cape_island_actions,
        int(leg_index),
        leg.get("from_city"),
        arrival_city,
        leg.get("to_city_id"),
    )
    try:
        _check_trade_cancelled()
        open_city = await tracked_to_thread(
            resonance_pc_open_city_panel_from_main,
            app=app,
            vision=vision,
        )
        observe_operation(f"{operation}.execute", label, "started")
        island_result = await resonance_pc_execute_cape_island_investment_from_city_panel(
            cape_island_actions=cape_island_actions,
            app=app,
            ocr=ocr,
            vision=vision,
            resonance_pc_city_shop_data=city_shop_data,
            engine=engine,
        )
        observe_operation(f"{operation}.execute", label, "completed",
                          status=island_result.get("status"), reason=island_result.get("reason"),
                          selected_option=island_result.get("selected_option"), income=island_result.get("income"),
                          garbage=island_result.get("garbage"))
        observe_operation(f"{operation}.return_main", f"{label}后返回城市", "started")
        _check_trade_cancelled()
        return_main = await tracked_to_thread(
            resonance_pc_go_city_main_direct,
            app=app,
            vision=vision,
        )
        observe_operation(f"{operation}.return_main", f"{label}后返回城市", "completed",
                          success=return_main.get("success"), page_state=return_main.get("page_state"))
    except Exception as exc:
        if island_result:
            exc.detail = {**(getattr(exc, "detail", {}) or {}),
                          "cape_island_visit": {**island_result, "triggered": True, "status": "failed"}}
        code = str(getattr(exc, "code", type(exc).__name__))
        logger.exception(
            "Cape island arrival action=%s failed leg_index=%s city=%s code=%s elapsed_ms=%s",
            cape_island_actions,
            int(leg_index),
            arrival_city,
            code,
            int((time.monotonic() - started_at) * 1000),
        )
        raise
    result = {
        "triggered": True,
        "cape_island_action": island_result.get("cape_island_action"),
        "cape_island_actions": cape_island_actions,
        "status": str(island_result.get("status") or "unknown"),
        "reason": island_result.get("reason"),
        "degraded": bool(island_result.get("degraded")),
        "unclassified_slots": list(island_result.get("unclassified_slots") or []),
        "arrival_city": arrival_city,
        "open_city": open_city,
        "return_main": return_main,
        "page_state": str(return_main.get("page_state") or "city_main"),
        "elapsed_ms": int((time.monotonic() - started_at) * 1000),
    }
    for key in ("income", "garbage", "investment"):
        if key in island_result:
            result[key] = island_result[key]
    logger.info("Cape island visit actions=%s status=%s collected_amount=%s garbage_blocks=%s returned_page=%s",
                cape_island_actions, result["status"], (result.get("income") or {}).get("collected_amount"),
                (result.get("garbage") or {}).get("collected_count"), result["page_state"])
    return result


async def _execute_rubbish_recycling_after_arrival(
    *,
    leg_index: int,
    leg: Dict[str, Any],
    app: Any,
    ocr: Any,
    vision: Any,
    city_shop_data: ResonancePcCityShopDataService,
) -> Dict[str, Any]:
    started_at = time.monotonic()
    arrival_city = str(leg.get("to_city") or "")
    logger.info(
        "Rubbish recycling route hook triggered leg_index=%s from_city=%s to_city=%s to_city_id=%s",
        int(leg_index),
        leg.get("from_city"),
        arrival_city,
        leg.get("to_city_id"),
    )
    try:
        _check_trade_cancelled()
        open_city = await tracked_to_thread(
            _open_city_panel_from_main,
            app=app,
            vision=vision,
            identify_city=False,
        )
        observe_operation("rubbish_recycling.execute", "垃圾回收子任务", "started")
        _check_trade_cancelled()
        recycling = await tracked_to_thread(
            _execute_rubbish_recycling_from_city_panel,
            city_name=arrival_city,
            app=app,
            vision=vision,
            resonance_pc_city_shop_data=city_shop_data,
            city_panel_confirmed=(open_city.get("success") is True
                                  and open_city.get("page_state") == "city_panel"),
        )
        if (recycling.get("success") is not True or recycling.get("final_state") != "empty"
                or recycling.get("page_state") != "city_panel"
                or (recycling.get("returned_city_panel") or {}).get("confirmation") != "observed"):
            _raise_error("rubbish_recycling_result_not_confirmed",
                         "Rubbish recycling did not confirm completion and return to the city panel",
                         {"recycling": recycling})
        observe_operation("rubbish_recycling.execute", "垃圾回收子任务返回", "completed",
                          status=recycling.get("status"), reason=recycling.get("reason"),
                          final_state=recycling.get("final_state"),
                          reward_overlay_seen=recycling.get("reward_overlay_seen"))
    except Exception as exc:
        code = str(getattr(exc, "code", type(exc).__name__))
        logger.exception(
            "Rubbish recycling route hook failed leg_index=%s city=%s code=%s elapsed_ms=%s",
            int(leg_index),
            arrival_city,
            code,
            int((time.monotonic() - started_at) * 1000),
        )
        raise
    result = {
        "triggered": True,
        "attempted": True,
        "status": str(recycling.get("status") or "unknown"),
        "reason": recycling.get("reason"),
        "city_id": str(recycling.get("city_id") or leg.get("to_city_id") or ""),
        "city_name": str(recycling.get("city_name") or arrival_city),
        "initial_state": recycling.get("initial_state"),
        "final_state": recycling.get("final_state"),
        "reward_overlay_seen": bool(recycling.get("reward_overlay_seen")),
        "open_city": open_city,
        "recycling": recycling,
        "page_state": str(recycling.get("page_state") or "city_panel"),
        "elapsed_ms": int((time.monotonic() - started_at) * 1000),
    }
    logger.info(
        "Rubbish recycling route result leg_index=%s city=%s status=%s reason=%s page_state=%s elapsed_ms=%s",
        int(leg_index),
        result["city_name"],
        result["status"],
        result["reason"],
        result["page_state"],
        result["elapsed_ms"],
    )
    return result


async def _execute_freight_reposition(
    route: List[Dict[str, Any]], *, page_state: str, app, ocr, vision,
    arrival_timeout_seconds: float,
    auto_pickup: bool = False,
    auto_escort: bool = False,
    auto_pickup_interval_sec: float = 0.5,
    trailer_plan: FreightTrailerPlan | None = None,
    recovery_session: FreightRecoverySession | None = None,
) -> Dict[str, Any]:
    reporter = _ACTIVE_PROGRESS_REPORTER.get()
    results: List[Dict[str, Any]] = []
    if page_state == "city_panel":
        _check_trade_cancelled()
        restored = await tracked_to_thread(resonance_pc_go_city_main_direct, app=app, vision=vision)
        if restored.get("success") is not True or restored.get("page_state") != "city_main":
            _raise_error("reposition_main_not_restored", "Cannot depart for route start", restored)
        page_state = "city_main"
    elif page_state != "city_main":
        _raise_error("reposition_invalid_start_page", "Cannot depart from unknown page", {"page_state": page_state})
    for index, leg in enumerate(route):
        _check_trade_cancelled()
        fields = {"current_city": leg["from_city"], "from_city": leg["from_city"],
                  "to_city": leg["to_city"], "data": {"reposition": {
                      "leg_index": index, "leg_count": len(route), "leg": leg}}}
        if reporter:
            await reporter.emit("reposition", "started", **fields)
        travel = None
        try:
            _check_trade_cancelled()
            if recovery_session is not None:
                travel_fatigue_cost = recovery_session.begin_travel(leg)
                if reporter is not None:
                    reporter.resources.update(actual_fatigue=None, estimated_fatigue=None, fatigue_source=None)
            travel = await tracked_to_thread(
                resonance_pc_intercity_depart_and_wait,
                to_city_name=leg["to_city"], from_city_name=leg["from_city"],
                enter_station_timeout_seconds=arrival_timeout_seconds,
                location_file_path="data/meta/location_pc.json", city_search_region=[130, 120, 1000, 500],
                drag_center=[640, 360], drag_span_px=900, max_search_steps=12,
                fallback_enabled=True, target_match_mode="contains", click_y_offset=-15,
                drag_duration_sec=1.0, drag_hold_sec=0.5,
                auto_pickup=auto_pickup, auto_pickup_interval_sec=auto_pickup_interval_sec,
                **({"auto_escort": True} if auto_escort else {}),
                pickup_on_trailer_only=True,
                app=app, ocr=ocr, vision=vision,
                **({"capture_departure_fatigue": True} if recovery_session is not None else {}),
                **({"use_trailer": True, "trailer_daily_first_n": trailer_plan.daily_first_n,
                    "trailer_payment": trailer_plan.payment}
                   if trailer_plan is not None and trailer_plan.should_use("reposition", index) else {}),
            )
            if recovery_session is not None:
                recovery_session.observe_travel(travel, travel_fatigue_cost)
            if trailer_plan is not None:
                trailer_plan.observe("reposition", index, travel)
            page_state = str(travel.get("page_state") or "city_main")
        except Exception as exc:
            if not hasattr(exc, "code"):
                raise
            if isinstance(travel, dict):
                results.append({"leg": dict(leg), "travel": travel})
            failure = {"success": False, "status": "cancelled" if "cancel" in str(exc.code) else "failed",
                    "reason": str(exc.code), "page_state": "unknown", "leg_results": results,
                    "blocked_leg": leg, "error": {"code": str(exc.code), "message": str(exc),
                                                  "detail": dict(getattr(exc, "detail", {}) or {})}}
            attach_evidence(failure["error"], evidence_from(exc))
            attach_evidence(failure, evidence_from(exc))
            return failure
        results.append({"leg": dict(leg), "travel": travel})
        blocked = travel.get("status") == "blocked"
        confirmed = travel.get("success") is True and not blocked
        if reporter:
            await reporter.emit("reposition", "completed" if confirmed else "blocked" if blocked else "failed",
                                current_city=leg["to_city"] if confirmed else leg["from_city"],
                                data={"reposition": {"leg_index": index, "leg_count": len(route),
                                                     "travel": travel}})
        if not confirmed:
            return {"success": False, "status": "blocked" if blocked else "failed",
                    "reason": travel.get("reason") or "reposition_arrival_not_confirmed",
                    "leg_results": results, "page_state": travel.get("page_state", "unknown"),
                    "blocked_at": travel.get("blocked_at"), "blocked_leg": leg}
    _check_trade_cancelled()
    if page_state == "city_panel":
        restored = await tracked_to_thread(resonance_pc_go_city_main_direct, app=app, vision=vision)
        if restored.get("success") is not True or restored.get("page_state") != "city_main":
            _raise_error("reposition_main_not_restored", "Cannot confirm route start", restored)
    opened = await tracked_to_thread(resonance_pc_open_city_panel_from_main, app=app, vision=vision)
    if opened.get("success") is not True:
        _raise_error("reposition_panel_not_opened", "Cannot confirm route starting city", opened)
    current = opened["city"]
    if current.get("city_name") != route[-1]["to_city"]:
        _raise_error("reposition_city_mismatch", "Route starting city was not confirmed", current)
    return {"success": True, "status": "completed", "leg_results": results,
            "page_state": "city_panel", "current_city": current}


async def _preview_trade_plan_from_start_city(
    start_city_id: str,
    fatigue_budget: int = 700,
    cargo_capacity: int = 750,
    book_budget: Optional[int] = 0,
    book_limit_per_stop: Optional[int] = None,
    trade_mode: str = "free",
    book_policy: str = "profit",
    book_waste_limit: int = 0,
    negotiation_policy: str = "auto",
    fixed_route_city_ids: Optional[List[str]] = None,
    reposition_to_route: bool = False,
    target_profit: Optional[int] = None,
    book_profit_threshold: int = 500000,
    bargain_success_rates_bps: Optional[List[Any]] = [5000],
    bargain_step_bps: Optional[Any] = 1000,
    raise_success_rates_bps: Optional[List[Any]] = [5000],
    raise_step_bps: Optional[Any] = 1000,
    available_city_ids: Optional[List[str]] = None,
    required_end_city_ids: Optional[List[str]] = None,
    required_arrivals: Optional[Dict[str, int]] = None,
    ignore_unmet_arrivals: bool = False,
    city_prestige: Optional[Dict[str, Any]] = None,
    product_unlocks: Optional[Dict[str, Any]] = None,
    resonance_pc_market_data: ResonancePcMarketDataService | None = None,
    city_tax_rates_bps: Optional[Dict[str, Any]] = None,
    resonance_pc_trade_planner: ResonancePcTradePlannerService | None = None,
    reporter: _TradeProgressReporter | None = None,
    auto_passenger: bool = False,
    passenger_options: Optional[Dict[str, Any]] = None,
    *,
    market_options: dict[str, Any] | None = None,
    require_rubbish_recycling: bool = False,
    negotiation_max_attempts: int = DEFAULT_NEGOTIATION_MAX_ATTEMPTS,
    carriage_pool: Optional[Dict[str, Any]] = None,
    plan_sparkling_water: bool = False,
    resonance_pc_city_shop_data: ResonancePcCityShopDataService | None = None,
    persistent_data: PersistentDataService | None = None,
    fixed_end_city_id: Optional[str] = None,
    profit_objective: str = "profit",
    allow_empty_return: bool = True,
    target_jiaozi: Optional[int] = None,
    iron_purchase_limit: Optional[int] = None,
    opening_jiaozi_allowance: int = 0,
    book_min_jiaozi_gain: int = 0,
) -> Dict[str, Any]:
    carriage_pool = normalize_carriage_pool(carriage_pool)
    passenger_settings = _attached_passenger_settings(auto_passenger, passenger_options, trade_mode)
    request = normalize_planning_inputs(locals())
    normalized_start_city_id = str(start_city_id or "").strip()
    if not normalized_start_city_id:
        raise ValueError("start_city_id is required")
    if start_mismatch(request, normalized_start_city_id):
        result = plan_view(fixed_start_stop(request), request, kind="preview")
        if plan_sparkling_water:
            result["input_snapshot"]["plan_sparkling_water"] = True
            result["sparkling_water_plan"] = {"mode": "route_plan", "enabled": True, "planned": False,
                "reason": "no_route", "route_plan": _plan_freight_water_stop(result, {}, resonance_pc_city_shop_data)}
        result.update(success=False, status="stopped", preview=True, page_state="not_applicable")
        result.update(initial_city={"city_id": normalized_start_city_id, "source": "user_input"},
                      market_refreshed=False, market_source=None, market_stale_reason=None,
                      market_fetched_at=None)
        return result
    if resonance_pc_market_data is None or resonance_pc_trade_planner is None:
        raise RuntimeError("preview_trade_plan_flow requires market-data and planner services")

    if reporter is not None:
        await reporter.emit(
            "market",
            "started",
            current_city=normalized_start_city_id,
        )
    _check_trade_cancelled()
    market = await tracked_to_thread(
        resonance_pc_market_refresh,
        force=False,
        resonance_pc_market_data=resonance_pc_market_data,
        **(market_options or {"market_refresh_interval_minutes": DEFAULT_MARKET_REFRESH_INTERVAL_MINUTES}),
    )
    snapshot_id = str(market.get("snapshot_id") or "")
    stale = bool(market.get("stale"))
    market_source = "fallback_cache" if stale else market.get("market_source", "refresh")
    market_refreshed = market.get("market_refreshed", not stale)
    cities = market.get("cities") if isinstance(market.get("cities"), dict) else {}
    city_payload = cities.get(normalized_start_city_id)
    start_city_name = (
        str(city_payload.get("name") or normalized_start_city_id)
        if isinstance(city_payload, dict)
        else normalized_start_city_id
    )
    if reporter is not None:
        await reporter.emit(
            "market",
            "completed",
            current_city=start_city_name,
            snapshot_id=snapshot_id,
            data={
                "source": market_source,
                "market_refreshed": market_refreshed,
                "stale_reason": market.get("stale_reason"),
                "fetched_at": market.get("fetched_at"),
            },
        )
        await reporter.emit(
            "planning",
            "started",
            current_city=start_city_name,
            snapshot_id=snapshot_id,
        )
    solver_progress_callback = (
        None
        if reporter is None
        else lambda payload: reporter.emit_from_worker(
            "planning",
            "progress",
            data=payload,
        )
    )
    with trade_solver_progress(solver_progress_callback):
        _check_trade_cancelled()
        plan = await tracked_to_thread(
            resonance_pc_trade_plan_optimal_route,
            current_city_id=normalized_start_city_id,
            segmented=True,
            **request,
            snapshot_id=market.get("snapshot_id"),
            resonance_pc_trade_planner=resonance_pc_trade_planner,
        )
    water_plan = None
    if plan_sparkling_water:
        player = {}
        if persistent_data is not None:
            try:
                player = await tracked_to_thread(load_pc_user_info, persistent_data)
            except PlayerDataPersistenceError as exc:
                logger.info("[FreightRecovery] preview player data unavailable: %s", exc)
        route_plan = _plan_freight_water_stop(plan, player, resonance_pc_city_shop_data)
        water_plan = {"mode": "route_plan", "enabled": True, "route_plan": route_plan,
                      "source": "cached_player_data", "planned": route_plan["planned"],
                      "reason": route_plan["reason"]}
        plan["sparkling_water_plan"] = water_plan
    plan = plan_view(plan, request, kind="preview", water_plan=water_plan)
    if plan_sparkling_water:
        plan["input_snapshot"]["plan_sparkling_water"] = True
    _log_freight_plan(plan, request, kind="preview")
    route = plan["route"]
    if passenger_settings is not None:
        plan["passenger"] = {
            "enabled": True, "status": "skipped",
            "stop_reason": passenger_startup_skip_reason(passenger_settings) or "live_data_required",
            **passenger_settings,
        }
        plan["passenger_options"] = passenger_settings
    if reporter is not None:
        await reporter.emit(
            "planning",
            "completed",
            leg_count=len(route),
            current_city=start_city_name,
            snapshot_id=snapshot_id,
            data=planning_event_data(plan),
        )
    plan["carriage_pool"] = dict(carriage_pool or {})
    plan["formation_source"] = "live_data_required"
    plan["visit_offset"] = 0
    plan["auto_passenger"] = auto_passenger
    result = dict(plan)
    result.update(
        {
            "success": plan["planning_status"] == "ok" and bool(route),
            "status": "planned" if plan["planning_status"] == "ok" and route else "stopped",
            "preview": True,
            "market_refreshed": market_refreshed,
            "market_source": market_source,
            "market_stale_reason": market.get("stale_reason"),
            "market_fetched_at": market.get("fetched_at"),
            "initial_city": {
                "city_id": normalized_start_city_id,
                "city_name": start_city_name,
                "source": "user_input",
            },
            "page_state": "not_applicable",
        }
    )
    return result


@action_info(
    name="resonance_pc.preview_trade_plan_flow",
    public=True,
    read_only=False,
    description="Refresh market data and calculate a PC trade route from a user-selected start city.",
)
@requires_services(
    resonance_pc_market_data="resonance_pc_market_data",
    resonance_pc_trade_planner="resonance_pc_trade_planner",
    resonance_pc_city_shop_data="resonance_pc_city_shop_data",
    persistent_data="core/persistent_data",
    event_bus="core/event_bus",
)
@_with_trade_progress
async def resonance_pc_preview_trade_plan_flow(
    start_city_id: str,
    fatigue_budget: int = 700,
    cargo_capacity: int = 750,
    book_budget: Optional[int] = 0,
    trade_mode: str = "free",
    book_policy: str = "profit",
    book_waste_limit: int = 0,
    negotiation_policy: str = "auto",
    fixed_route_city_ids: Optional[List[str]] = None,
    reposition_to_route: bool = False,
    target_profit: Optional[int] = None,
    book_profit_threshold: int = 500000,
    bargain_success_rates_bps: Optional[List[Any]] = [5000],
    bargain_step_bps: Optional[Any] = 1000,
    raise_success_rates_bps: Optional[List[Any]] = [5000],
    raise_step_bps: Optional[Any] = 1000,
    available_city_ids: Optional[List[str]] = None,
    required_end_city_ids: Optional[List[str]] = None,
    required_arrivals: Optional[Dict[str, int]] = None,
    ignore_unmet_arrivals: bool = False,
    city_prestige: Optional[Dict[str, Any]] = None,
    product_unlocks: Optional[Dict[str, Any]] = None,
    resonance_pc_market_data: ResonancePcMarketDataService | None = None,
    resonance_pc_trade_planner: ResonancePcTradePlannerService | None = None,
    event_bus: EventBus | None = None,
    context: ExecutionContext | None = None,
    city_tax_rates_bps: Optional[Dict[str, Any]] = None,
    auto_passenger: bool = False,
    passenger_options: Optional[Dict[str, Any]] = None,
    book_limit_per_stop: Optional[int] = None,
    market_proxy_mode: str = "automatic",
    market_proxy_port: int | None = None,
    market_source_mode: str = "automatic",
    require_rubbish_recycling: bool = False,
    negotiation_max_attempts: int = 5,
    market_refresh_interval_minutes: int = 10,
    carriage_pool: Optional[Dict[str, Any]] = None,
    plan_sparkling_water: bool = False,
    resonance_pc_city_shop_data: ResonancePcCityShopDataService | None = None,
    persistent_data: PersistentDataService | None = None,
    fixed_end_city_id: Optional[str] = None,
    profit_objective: str = "profit",
    allow_empty_return: bool = True,
    target_jiaozi: Optional[int] = None,
    iron_purchase_limit: Optional[int] = None,
    opening_jiaozi_allowance: int = 0,
    book_min_jiaozi_gain: int = 0,
) -> Dict[str, Any]:
    del event_bus, context
    market_options = _market_request_options(
        market_proxy_mode, market_proxy_port, market_source_mode, market_refresh_interval_minutes,
    )
    return await _preview_trade_plan_from_start_city(
        start_city_id=start_city_id,
        fatigue_budget=fatigue_budget,
        cargo_capacity=cargo_capacity,
        book_budget=book_budget,
        book_limit_per_stop=book_limit_per_stop,
        trade_mode=trade_mode,
        book_policy=book_policy,
        book_waste_limit=book_waste_limit,
        negotiation_policy=negotiation_policy,
        negotiation_max_attempts=negotiation_max_attempts,
        fixed_route_city_ids=fixed_route_city_ids,
        fixed_end_city_id=fixed_end_city_id,
        reposition_to_route=reposition_to_route,
        target_profit=target_profit,
        profit_objective=profit_objective, allow_empty_return=allow_empty_return,
        target_jiaozi=target_jiaozi, iron_purchase_limit=iron_purchase_limit,
        opening_jiaozi_allowance=opening_jiaozi_allowance, book_min_jiaozi_gain=book_min_jiaozi_gain,
        book_profit_threshold=book_profit_threshold,
        bargain_success_rates_bps=bargain_success_rates_bps,
        bargain_step_bps=bargain_step_bps,
        raise_success_rates_bps=raise_success_rates_bps,
        raise_step_bps=raise_step_bps,
        available_city_ids=available_city_ids,
        required_end_city_ids=required_end_city_ids,
        required_arrivals=required_arrivals,
        ignore_unmet_arrivals=ignore_unmet_arrivals,
        require_rubbish_recycling=require_rubbish_recycling,
        city_prestige=city_prestige,
        city_tax_rates_bps=city_tax_rates_bps,
        product_unlocks=product_unlocks,
        resonance_pc_market_data=resonance_pc_market_data,
        resonance_pc_trade_planner=resonance_pc_trade_planner,
        reporter=_ACTIVE_PROGRESS_REPORTER.get(),
        auto_passenger=auto_passenger, passenger_options=passenger_options,
        market_options=market_options, carriage_pool=carriage_pool,
        plan_sparkling_water=plan_sparkling_water, resonance_pc_city_shop_data=resonance_pc_city_shop_data,
        persistent_data=persistent_data,
    )


def _market_fallback_blocked_result(
    request: Dict[str, Any], refresh: Dict[str, Any], current: Dict[str, Any], message: str,
) -> Dict[str, Any]:
    """Stop before planning or spending while retaining the public task result shape."""
    reason = "stale_market_disallowed"
    plan = {
        "status": "blocked", "reason": reason, "route": [],
        "snapshot_id": refresh.get("snapshot_id"), "city_path": [], "city_path_ids": [],
        "required_end_city_ids": request.get("required_end_city_ids"),
        "selected_end_city_id": None, "selected_end_city_name": None,
        "expected_profit": None, "expected_profit_exact": None,
        "fatigue_budget": request["fatigue_budget"],
        "expected_fatigue_used": 0, "expected_fatigue_used_exact": "0",
        "remaining_expected_fatigue": request["fatigue_budget"],
        "remaining_expected_fatigue_exact": str(request["fatigue_budget"]),
        "book_profit_threshold": request["book_profit_threshold"],
        "book_incremental_profit": 0, "book_incremental_profit_exact": "0",
        "average_book_profit": None, "average_book_profit_exact": None,
        "books_used": 0, "remaining_books": request["book_budget"],
        "negotiation_max_attempts": None, "full_negotiation_used": False,
        "full_bargain_count": 0, "full_raise_count": 0, "assumptions": [],
        "warnings": [message], "sparkling_water_plan": None,
        "sparkling_water": {"triggered": False, "status": "not_triggered"},
        "execution": {"status": "blocked", "reason": reason, "blocked_at": "market",
                      "completed_leg_count": 0, "completed_route": [], "leg_results": []},
        "final_sale": None, "blocked_at": "market", "blocked_leg": None,
        "fatigue_medicine_used": [], "fatigue_medicine_use_count": 0,
        "initial_city": dict(current), "page_state": "city_panel",
        "success": False, "recovery_events": [], "final_fatigue": None,
        "bento_consumption": {"success": True, "triggered": False, "status": "skipped",
                              "reason": "freight_not_started", "final_fatigue": None},
        "error": {"code": reason, "message": message,
                  "detail": {"snapshot_id": refresh.get("snapshot_id"),
                             "stale_reason": refresh.get("stale_reason"),
                             "fetched_at": refresh.get("fetched_at")}},
    }
    result = plan_view(plan, request, kind="run")
    result["input_snapshot"]["allow_stale_market"] = False
    return result


@action_info(
    name="resonance_pc.auto_cycle_trade_flow",
    public=True,
    read_only=False,
    description="按剩余行程选择下一段客货路线和编组，在段末按实际回执重算。",
)
@requires_services(
    app="plans/aura_base/app",
    ocr="plans/aura_base/ocr",
    vision="plans/aura_base/vision",
    resonance_pc_city_shop_data="resonance_pc_city_shop_data",
    resonance_pc_market_data="resonance_pc_market_data",
    resonance_pc_trade_planner="resonance_pc_trade_planner",
    state_store="core/state_store",
    event_bus="core/event_bus",
    persistent_data="core/persistent_data",
    interaction="plans/aura_base/interaction",
)
@_with_trade_progress
async def resonance_pc_auto_cycle_trade_flow(
    fatigue_budget: int = 700,
    cargo_capacity: int = 750,
    book_budget: Optional[int] = 0,
    trade_mode: str = "free",
    book_policy: str = "profit",
    book_waste_limit: int = 0,
    negotiation_policy: str = "auto",
    fixed_route_city_ids: Optional[List[str]] = None,
    reposition_to_route: bool = False,
    target_profit: Optional[int] = None,
    book_profit_threshold: int = 500000,
    negotiation_max_attempts: int = 5,
    bargain_success_rates_bps: Optional[List[Any]] = [5000],
    bargain_step_bps: Optional[Any] = 1000,
    raise_success_rates_bps: Optional[List[Any]] = [5000],
    raise_step_bps: Optional[Any] = 1000,
    available_city_ids: Optional[List[str]] = None,
    required_end_city_ids: Optional[List[str]] = None,
    required_arrivals: Optional[Dict[str, int]] = None,
    ignore_unmet_arrivals: bool = False,
    city_prestige: Optional[Dict[str, Any]] = None,
    product_unlocks: Optional[Dict[str, Any]] = None,
    use_fatigue_medicine: bool = False,
    city_tax_rates_bps: Optional[Dict[str, Any]] = None,
    fatigue_medicine_limits: Optional[Dict[str, int]] = None,
    fatigue_medicine_start_threshold: Optional[int] = 600,
    fatigue_medicine_stop_threshold: Optional[int] = 100,
    arrival_timeout_seconds: float = 3600.0,
    auto_cape_island_investment: bool = True,
    auto_trade_goods_investment: bool = False,
    trade_goods_investment_mode: int = 10,
    auto_rubbish_recycling: bool = True,
    auto_sparkling_water: bool = False,
    auto_black_moon_local_purchase: bool = False,
    black_moon_purchase_table: dict | None = None,
    black_moon_purchase_record_scope: str = "default",
    auto_bento: bool = False,
    bento_priority: Optional[List[str]] = None,
    sparkling_water_start_threshold: Optional[int] = 600,
    sparkling_water_stop_threshold: Optional[int] = 100,
    bento_start_threshold: Optional[int] = 600,
    bento_stop_threshold: Optional[int] = 100,
    auto_pickup: bool = False,
    recovery_snapshot: Optional[Dict[str, Any]] = None,
    app: Any = None,
    ocr: Any = None,
    vision: Any = None,
    resonance_pc_city_shop_data: ResonancePcCityShopDataService | None = None,
    resonance_pc_market_data: ResonancePcMarketDataService | None = None,
    resonance_pc_trade_planner: ResonancePcTradePlannerService | None = None,
    state_store: StateStoreService | None = None,
    event_bus: EventBus | None = None,
    context: ExecutionContext | None = None,
    engine: ExecutionEngine | None = None,
    persistent_data: PersistentDataService | None = None,
    auto_pickup_interval_sec: float = 0.5,
    auto_trailer: bool = False,
    trailer_daily_first_n: int = 1,
    trailer_payment: str = "gold",
    allow_stale_market: bool = False,
    auto_passenger: bool = False,
    passenger_options: Optional[Dict[str, Any]] = None,
    auto_escort: bool = False,
    book_limit_per_stop: Optional[int] = None,
    market_proxy_mode: str = "automatic",
    market_proxy_port: int | None = None,
    market_source_mode: str = "automatic",
    require_rubbish_recycling: bool = False,
    interaction: Any = None,
    market_refresh_interval_minutes: int = 10,
    carriage_pool: Optional[Dict[str, Any]] = None,
    preflight_carriage_snapshot: Mapping[str, Any] | None = None,
    plan_sparkling_water: bool = False,
    cape_island_action: str = "invest",
    cape_island_actions: list[str] | None = None,
    startup_refresh: list[str] | None = None,
    fixed_end_city_id: Optional[str] = None,
    profit_objective: str = "profit",
    allow_empty_return: bool = True,
    target_jiaozi: Optional[int] = None,
    iron_purchase_limit: Optional[int] = None,
    opening_jiaozi_allowance: int = 0,
    book_min_jiaozi_gain: int = 0,
) -> Dict[str, Any]:
    del event_bus
    cape_island_actions = normalize_cape_island_actions(cape_island_actions, cape_island_action)
    market_options = _market_request_options(
        market_proxy_mode, market_proxy_port, market_source_mode, market_refresh_interval_minutes,
    )
    reporter = _ACTIVE_PROGRESS_REPORTER.get()
    carriage_pool = normalize_carriage_pool(carriage_pool)
    passenger_settings = _attached_passenger_settings(auto_passenger, passenger_options, trade_mode)
    selected_startup = normalize_startup_refresh(startup_refresh)
    request = normalize_planning_inputs(locals())
    validate_trailer_options(auto_trailer, trailer_daily_first_n, trailer_payment)
    auto_pickup_interval_sec = _normalize_pickup_interval(auto_pickup_interval_sec)
    for name, value in (("allow_stale_market", allow_stale_market),
                        ("auto_pickup", auto_pickup), ("auto_escort", auto_escort),
                        ("use_fatigue_medicine", use_fatigue_medicine),
                        ("auto_cape_island_investment", auto_cape_island_investment),
                        ("auto_trade_goods_investment", auto_trade_goods_investment),
                        ("auto_rubbish_recycling", auto_rubbish_recycling),
                        ("auto_black_moon_local_purchase", auto_black_moon_local_purchase)):
        if type(value) is not bool:
            raise ValueError(f"{name} must be a boolean")
    if request.get("profit_objective") == "jiaozi":
        # Neither wallet models investment or local-store debits. Leave the saved preset intact.
        auto_trade_goods_investment = auto_black_moon_local_purchase = False
        auto_cape_island_investment = False
    auto_rubbish_recycling = auto_rubbish_recycling or request.get("require_rubbish_recycling", False)
    medicine_limits = normalize_fatigue_medicine_limits(fatigue_medicine_limits)
    trade_goods_investment_mode = normalize_investment_mode(trade_goods_investment_mode)
    if auto_trade_goods_investment and (context is None or engine is None):
        raise RuntimeError("Automatic goods investment requires the current execution context and engine")
    from .black_moon_local_visit_pc_actions import complete_purchase_table
    black_moon_purchase_table = complete_purchase_table(black_moon_purchase_table)
    if (not isinstance(black_moon_purchase_record_scope, str) or not black_moon_purchase_record_scope.strip()
            or black_moon_purchase_record_scope != black_moon_purchase_record_scope.strip()):
        raise ValueError("black_moon_purchase_record_scope must be a nonempty, unpadded string")
    black_moon_catalog = None
    selected_black_moon_items = [key for key, wanted in black_moon_purchase_table.items() if wanted]
    if auto_black_moon_local_purchase:
        from ._black_moon_local_shop_policy import (
            load_black_moon_catalog, normalize_record_scope,
        )

        black_moon_purchase_record_scope = normalize_record_scope(black_moon_purchase_record_scope)
        black_moon_catalog = load_black_moon_catalog()
        if selected_black_moon_items and (persistent_data is None or context is None or engine is None):
            raise RuntimeError("Automatic local purchase requires persistent data and the current execution context/engine")
    if type(auto_sparkling_water) is not bool:
        raise ValueError("auto_sparkling_water must be a boolean")
    if type(auto_bento) is not bool:
        raise ValueError("auto_bento must be a boolean")
    if auto_bento:
        bento_priority = validate_bento_priority(
            ["work_meals", "love_bentos"] if bento_priority is None else bento_priority,
        )
    if auto_sparkling_water:
        validate_recovery_thresholds(sparkling_water_start_threshold, sparkling_water_stop_threshold, resource="sparkling_water")
    if auto_bento:
        validate_recovery_thresholds(bento_start_threshold, bento_stop_threshold, resource="bento")
    if use_fatigue_medicine:
        validate_recovery_thresholds(fatigue_medicine_start_threshold, fatigue_medicine_stop_threshold,
                                     resource="fatigue_medicine")
    if (auto_sparkling_water or plan_sparkling_water or auto_bento) and (context is None or engine is None):
        raise RuntimeError("Automatic recovery requires the current execution context and engine")
    if auto_sparkling_water or plan_sparkling_water:
        if startup_refresh is None:
            recovery_snapshot = validate_recovery_snapshot(recovery_snapshot)
        if persistent_data is None:
            raise RuntimeError("Automatic sparkling water requires persistent_data")
    if isinstance(negotiation_max_attempts, bool) or not isinstance(
        negotiation_max_attempts,
        int,
    ):
        raise ValueError("negotiation_max_attempts must be an integer")
    normalized_negotiation_max_attempts = int(negotiation_max_attempts)
    if not 1 <= normalized_negotiation_max_attempts <= MAX_NEGOTIATION_MAX_ATTEMPTS:
        raise ValueError(
            f"negotiation_max_attempts must be between 1 and {MAX_NEGOTIATION_MAX_ATTEMPTS}"
        )
    if isinstance(arrival_timeout_seconds, bool):
        raise ValueError("arrival_timeout_seconds must be a positive number")
    try:
        normalized_arrival_timeout_seconds = float(arrival_timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError("arrival_timeout_seconds must be a positive number") from exc
    if not math.isfinite(normalized_arrival_timeout_seconds) or normalized_arrival_timeout_seconds <= 0:
        raise ValueError("arrival_timeout_seconds must be a positive number")
    if (
        app is None
        or ocr is None
        or vision is None
        or resonance_pc_city_shop_data is None
        or resonance_pc_market_data is None
        or resonance_pc_trade_planner is None
        or state_store is None
    ):
        raise RuntimeError("auto_cycle_trade_flow requires app/ocr/vision/data/planner/state services")

    startup_information: dict[str, Any] = {}
    # The public task passes an explicit selection, even when it is empty. The
    # desktop may already have refreshed the profile in its preparation step.
    if startup_refresh is not None:
        profile_sections = startup_profile_sections(locals())
        if profile_sections and recovery_snapshot is None:
            if context is None or engine is None:
                raise RuntimeError("开局个人数据刷新需要当前任务上下文与执行引擎")
            if reporter is not None:
                await reporter.emit("startup_profile", "started")
            refreshed = await engine.bind_execution(context).run_task(
                "tasks:player_data_pc.yaml:player_data_refresh",
                {"stages": ["profile"], "profile_sections": profile_sections},
            )
            player = validate_recovery_refresh(refreshed, profile_sections)
            recovery_snapshot = recovery_snapshot_task_input(player)
            if reporter is not None:
                await reporter.emit(
                    "startup_profile", "completed", data={"message": startup_profile_summary(player, profile_sections)},
                )
        if profile_sections:
            validate_startup_snapshot(recovery_snapshot, profile_sections)
            startup_information["profile"] = recovery_snapshot
    if "cargo" in selected_startup:
        cargo_capacity = recovery_snapshot["status"]["cargo"]["max"]
        request["cargo_capacity"] = cargo_capacity
    if "city_reputation" in selected_startup:
        request["city_prestige"] = resonance_pc_trade_planner.resolve_city_prestige_from_points(
            request["city_prestige"], recovery_snapshot["status"]["city_reputation"],
        )
    if startup_refresh is not None and (auto_sparkling_water or plan_sparkling_water):
        recovery_snapshot = validate_recovery_snapshot(recovery_snapshot)

    carriage_snapshot = preflight_carriage_snapshot
    journal = FreightActionJournal()
    passenger_startup = None
    passenger_summary = None if passenger_settings is None else {"enabled": True, **passenger_settings}

    skip_reason = passenger_startup_skip_reason(passenger_settings) if passenger_settings is not None else None
    passenger_for_trade = passenger_settings is not None and skip_reason is None

    async def observe_passenger(index, *, city_id=None, city_name=None, allow_dispatch=True):
        nonlocal passenger_startup
        fields = {"city_index": index, "current_city": city_name}
        if reporter is not None:
            await reporter.emit("passenger_startup", "started", **fields)
        try:
            _check_trade_cancelled()
            observed = await tracked_to_thread(
                read_passenger_startup, app, ocr, vision, interaction=interaction, defer_unreadable=True,
            )
            if observed.get("page_state") != "city_main":
                _raise_error("passenger_startup_main_not_restored",
                             "客运信息识别后未确认返回站场主界面", observed)
        except (PassengerPcError, CityTradeFlowError) as exc:
            logger.warning("[FreightPassenger] startup failed code=%s detail=%s", exc.code,
                           json.dumps(exc.detail, ensure_ascii=False, default=str))
            if reporter is not None:
                await reporter.emit("passenger_startup", "failed", **fields,
                                    data={"message": str(exc), "error": exc.to_dict()})
            raise
        reason = observed.get("deferred_reason")
        if not reason:
            passenger_startup = observed
            if index == 0:
                startup_information["passenger"] = observed
        if not allow_dispatch:
            if reporter is not None:
                await reporter.emit(
                    "passenger_startup", "skipped" if reason else "completed", **fields,
                    data={"message": reason or f"已占座位 {observed['occupied_seats']}/{observed['seat_capacity']}"},
                )
            return
        if reason:
            passenger_summary.update(status="pending", stop_reason=reason, flyers_used=0,
                                     read_detail=observed.get("detail"))
        else:
            passenger_summary.pop("read_detail", None)
            passenger_summary.update(startup=observed, startup_visit_index=index)
            if observed["occupied_seats"]:
                passenger_summary.update(status="skipped", stop_reason="cabin_occupied", flyers_used=0)
            else:
                passenger_summary.update(status="active", stop_reason=None, activation_visit_index=index)
                if city_id is not None:
                    passenger_summary["activation_city_id"] = city_id
                if passenger_settings["max_flyers"] is None:
                    passenger_summary["max_flyers"] = resolve_flyer_target(
                        {"transport_level": observed["transport_level"]},
                    )
        await report_passenger_startup(**fields)

    async def report_passenger_startup(**fields):
        if context is not None:
            context.data["freight_passenger"] = dict(passenger_summary)
        logger.info("[FreightPassenger] startup=%s", json.dumps(passenger_summary, ensure_ascii=False, default=str))
        if reporter is not None:
            await reporter.emit(
                "passenger_startup", "completed" if passenger_summary["status"] == "active" else "skipped",
                **fields, data={"passenger": dict(passenger_summary)},
            )

    if passenger_summary is not None and skip_reason is not None:
        passenger_summary.update(status="skipped", stop_reason=skip_reason, flyers_used=0)
    if passenger_for_trade or "passenger" in selected_startup:
        await observe_passenger(0, allow_dispatch=passenger_for_trade)
    elif passenger_summary is not None:
        await report_passenger_startup(city_index=0)

    passenger_active = bool(passenger_summary and passenger_summary["status"] == "active")
    stock = None
    occupied = passenger_startup is not None and passenger_startup["occupied_seats"] > 0
    if carriage_snapshot is None and (auto_passenger or "carriages" in selected_startup):
        if context is None or engine is None:
            raise RuntimeError("列车盘点需要当前任务上下文与执行引擎")
        carriage_snapshot = await engine.bind_execution(context).run_task(COUNT_TASK, {})
    if carriage_snapshot is not None:
        if occupied:
            validate_carriage_snapshot(carriage_snapshot)
        else:
            seats = passenger_startup["seat_capacity"] if passenger_for_trade and passenger_startup else None
            stock = CarriageStock(carriage_snapshot, carriage_pool, cargo_capacity=cargo_capacity, seat_capacity=seats)
        startup_information["carriages"] = dict(carriage_snapshot)
        if reporter is not None:
            await reporter.emit("carriages", "completed", data={
                "message": f"已挂 {carriage_snapshot['total_carriages']} 节，车库 {carriage_snapshot['garage_used']}/{carriage_snapshot['garage_capacity']} 节",
            })
    if stock is not None and passenger_summary and passenger_summary["status"] == "pending":
        stock.protect_passenger_carriages()

    # The only market refresh for this task happens after current-city recognition
    # and before the exact full-route plan is built.
    if reporter is not None:
        await reporter.emit("target", "started")
        await reporter.emit("city", "started")
    _check_trade_cancelled()
    opened = await tracked_to_thread(resonance_pc_open_city_panel_from_main, app=app, vision=vision)
    current = opened["city"]
    page_state = "city_panel"
    if reporter is not None:
        await reporter.emit("target", "completed")
        await reporter.emit(
            "city",
            "completed",
            current_city=str(current.get("city_name") or ""),
            data={"city_key": current.get("city_key")},
        )

    if reporter is not None:
        await reporter.emit("market", "started", current_city=str(current.get("city_name") or ""))
    _check_trade_cancelled()
    refresh = await tracked_to_thread(
        resonance_pc_market_refresh,
        force=False,
        resonance_pc_market_data=resonance_pc_market_data,
        **market_options,
    )
    stale = bool(refresh.get("stale"))
    blocked_market = stale and not allow_stale_market
    market_metadata = {
        "market_source": "fallback_cache" if stale else refresh.get("market_source", "refresh"),
        "market_refreshed": refresh.get("market_refreshed", not stale),
        "market_stale_reason": refresh.get("stale_reason"),
        "market_fetched_at": refresh.get("fetched_at"),
        "market_fallback_blocked": blocked_market,
    }
    market_message = (
        "行情更新失败，未允许使用历史行情，货运已停止。" if blocked_market else
        "行情更新失败，已按设置使用历史行情继续货运，成交价格与预计收益可能不准确。" if stale else
        "已复用刷新间隔内的商品价格。" if market_metadata["market_source"] == "fresh_cache" else
        "行情刷新完成。"
    )
    if reporter is not None:
        await reporter.emit(
            "market",
            "blocked" if blocked_market else "completed",
            current_city=str(current.get("city_name") or ""),
            snapshot_id=str(refresh.get("snapshot_id") or ""),
            data={"source": market_metadata["market_source"],
                  "market_refreshed": market_metadata["market_refreshed"],
                  "stale_reason": market_metadata["market_stale_reason"],
                  "fetched_at": market_metadata["market_fetched_at"],
                  "market_fallback_blocked": blocked_market, "message": market_message},
        )
    if blocked_market:
        logger.warning("%s reason=%s fetched_at=%s", market_message,
                       refresh.get("stale_reason"), refresh.get("fetched_at"))
        result = _market_fallback_blocked_result(request, refresh, current, market_message)
        result.update(market_metadata, auto_passenger=auto_passenger)
        if startup_information:
            result["startup_information"] = startup_information
        if passenger_summary is not None:
            result["passenger"] = passenger_summary
        return result
    if stale:
        logger.warning("%s reason=%s fetched_at=%s", market_message,
                       refresh.get("stale_reason"), refresh.get("fetched_at"))
    if reporter is not None:
        await reporter.emit("planning", "started", snapshot_id=str(refresh.get("snapshot_id") or ""))
    solver_progress_callback = (
        None
        if reporter is None
        else lambda payload: reporter.emit_from_worker(
            "planning",
            "progress",
            data=payload,
        )
    )
    mismatch = False
    if request["trade_mode"] == "fixed":
        try:
            actual_city_id = await tracked_to_thread(
                resonance_pc_trade_planner.resolve_current_city_id,
                current_city_key=current.get("city_key"),
                current_city=current.get("city_name"),
            )
        except ResonancePcTradePlannerError as exc:
            if exc.code != "current_city_not_resolved":
                raise
            actual_city_id = None
        if actual_city_id is None:
            _raise_error("unsupported_city", "Current city could not be mapped to the travel graph", current)
        current["city_id"] = actual_city_id
        mismatch = start_mismatch(request, actual_city_id)
    def passenger_planning_inputs():
        options = {
            "seat_capacity": passenger_startup["seat_capacity"],
            "recruitment_city_ids": passenger_settings["recruitment_city_ids"],
            "seat_level": passenger_settings["seat_level"],
            "furniture_bonus_bps": passenger_settings["furniture_bonus_bps"],
            "transport_level": passenger_startup["transport_level"],
            "scores": passenger_startup["scores"],
            "cleanliness_bps": passenger_startup["cleanliness_bps"],
        }
        return {"passenger_options": options, "passenger_inventory": passenger_startup["flyers_remaining"],
                "passenger_target": passenger_summary["max_flyers"], "passenger_max_flyers": passenger_summary["max_flyers"],
                "passenger_min_trip_revenue": passenger_settings["min_trip_revenue"]}

    passenger_request = passenger_planning_inputs() if passenger_active else {}
    request.update(passenger_request)
    if mismatch:
        plan = fixed_start_stop(request)
    else:
        with trade_solver_progress(solver_progress_callback):
            _check_trade_cancelled()
            plan = await tracked_to_thread(
                resonance_pc_trade_plan_optimal_route,
                current_city=str(current.get("city_name") or ""),
                current_city_key=str(current.get("city_key") or ""),
                segmented=True,
                **({"formation_candidates": await tracked_to_thread(
                        stock.candidates, check_cancelled=_check_trade_cancelled),
                    "current_formation_id": stock.current_id}
                   if stock is not None else {}),
                **request,
                snapshot_id=refresh.get("snapshot_id"),
                resonance_pc_trade_planner=resonance_pc_trade_planner,
            )
    plan = plan_view(plan, request, kind="run", auto_bento=auto_bento,
                     cape_island_actions=cape_island_actions,
                     investment=auto_cape_island_investment, rubbish=auto_rubbish_recycling,
                     auto_passenger=passenger_active)
    _log_freight_plan(plan, request, kind="run")
    current.setdefault("city_id", plan.get("start_city_id"))
    route = plan["route"]
    station_book_limit = request.get("book_limit_per_stop")
    if plan.get("status") == "ok" and station_book_limit is not None:
        for leg in route:
            planned_books = leg.get("books_used")
            if type(planned_books) is not int or not 0 <= planned_books <= station_book_limit:
                _raise_error(
                    "planned_books_outside_stop_limit",
                    f"{leg.get('from_city') or leg.get('from_city_id')}计划用书 {planned_books} 本，单站上限为 {station_book_limit} 本。",
                    {"city": leg.get("from_city"), "city_id": leg.get("from_city_id"),
                     "books_used": planned_books, "book_limit_per_stop": station_book_limit},
                )
    water_plan = {
        "mode": "thresholds", "enabled": auto_sparkling_water,
        "planned": auto_sparkling_water,
        "reason": "threshold_driven" if auto_sparkling_water else "disabled",
        "start_threshold": sparkling_water_start_threshold,
        "stop_threshold": sparkling_water_stop_threshold,
        "visits": [],
    }
    route_water = None
    if plan_sparkling_water:
        route_water = _plan_freight_water_stop(plan, recovery_snapshot, resonance_pc_city_shop_data)
        water_plan.update(route_plan=route_water, enabled=True,
                          mode="thresholds" if auto_sparkling_water else "route_plan",
                          planned=auto_sparkling_water or route_water["planned"],
                          reason="threshold_driven" if auto_sparkling_water else route_water["reason"])
    # A later segment may visit a rest stop that the initial route did not include.
    water_route = list(route) if route_water is not None else []
    recovery_session = (_make_freight_recovery_session(
        water_enabled=auto_sparkling_water, bento_enabled=auto_bento,
        water_start=sparkling_water_start_threshold, water_stop=sparkling_water_stop_threshold,
        bento_start=bento_start_threshold, bento_stop=bento_stop_threshold, priority=bento_priority,
        context=context, engine=engine, app=app, ocr=ocr, vision=vision,
        city_shop_data=resonance_pc_city_shop_data, persistent_data=persistent_data,
        market_data=resonance_pc_market_data,
        medicine_enabled=use_fatigue_medicine, medicine_start=fatigue_medicine_start_threshold,
        medicine_stop=fatigue_medicine_stop_threshold,
        medicine_limits=medicine_limits, planned_water=route_water, route=water_route,
    ) if auto_sparkling_water or plan_sparkling_water or auto_bento or use_fatigue_medicine else None)
    if recovery_session is not None and plan.get("status") == "ok" and route:
        start_fatigue = _read_start_profile_pair(recovery_snapshot, app, "fatigue")
        if start_fatigue is not None:
            initial_fatigue, maximum_fatigue = start_fatigue
            recovery_session.ledger.set_observed(initial_fatigue, "profile", maximum_fatigue)
            recovery_session.start_profile_valid = lambda: (
                _read_start_profile_pair(recovery_snapshot, app, "fatigue") == start_fatigue)
            logger.info("[FreightRecovery] reused start fatigue city=%s fatigue=%s/%s",
                        current.get("city_name"), initial_fatigue, maximum_fatigue)
    plan["sparkling_water_plan"] = water_plan
    plan = plan_view(plan, request, kind="run", auto_bento=auto_bento, water_plan=water_plan,
                     cape_island_actions=cape_island_actions,
                     auto_medicine=use_fatigue_medicine,
                     investment=auto_cape_island_investment, rubbish=auto_rubbish_recycling,
                     auto_passenger=passenger_active)
    plan["sparkling_water_plan"] = water_plan
    trailer_plan = FreightTrailerPlan(
        enabled=auto_trailer, daily_first_n=trailer_daily_first_n, payment=trailer_payment,
        route=route, reposition=plan["reposition"]["route"],
    )
    plan["trailer_plan"] = trailer_plan.snapshot()
    passenger_session = None
    if passenger_summary is not None:
        plan["passenger_options"] = passenger_settings
        if not passenger_active:
            plan["passenger"] = passenger_summary
    async def passenger_emit(stage, state, **fields):
        data = dict(fields.get("data") or {})
        snapshot = data.get("passenger")
        if snapshot is not None:
            snapshot = {**passenger_summary, **snapshot}
            data["passenger"] = snapshot
            fields["data"] = data
            if context is not None and isinstance(getattr(context, "data", None), dict):
                context.data["freight_passenger"] = snapshot
            if state in {"failed", "cancelled"}:
                logger.warning("[FreightPassenger] stage=%s state=%s snapshot=%s", stage, state,
                               json.dumps(snapshot, ensure_ascii=False, default=str))
            else:
                logger.info("[FreightPassenger] stage=%s state=%s city_index=%s flyers_used=%s "
                            "completed_batches=%s reason=%s", stage, state, fields.get("city_index"),
                            snapshot.get("flyers_used"), snapshot.get("completed_batches"),
                            data.get("reason") or snapshot.get("stop_reason"))
                if logger.is_debug_enabled():
                    logger.debug("[FreightPassenger] stage=%s state=%s snapshot=%s", stage, state,
                                   json.dumps(snapshot, ensure_ascii=False, default=str))
        if reporter is not None:
            await reporter.emit(stage, state, **fields)

    def new_passenger_session(route):
        return FreightPassengerSession(
            route, passenger_request["passenger_options"], city_prestige=request.get("city_prestige"),
            inventory=passenger_startup["flyers_remaining"], emit=passenger_emit,
            max_flyers=passenger_summary["max_flyers"], min_trip_revenue=passenger_settings["min_trip_revenue"],
        )

    if passenger_active:
        passenger_summary["activation_city_id"] = current.get("city_id")
        passenger_session = new_passenger_session(route)
        passenger_session.set_joint_route(route, plan.get("passenger"))
        plan["passenger"] = {**passenger_summary, **passenger_session.snapshot()}
    plan["auto_passenger"] = auto_passenger
    if startup_information:
        plan["startup_information"] = startup_information
    plan.update(market_metadata)
    plan["input_snapshot"]["allow_stale_market"] = allow_stale_market
    if plan_sparkling_water:
        plan["input_snapshot"]["plan_sparkling_water"] = True
    if stale:
        plan["warnings"] = [*list(plan.get("warnings") or []), market_message]
    plan.update(carriage_pool=carriage_pool, initial_formation_id=stock.current_id if stock else None,
                formation_source="startup" if stock else "configured_capacity", visit_offset=0)

    def decorate_visits(visits):
        if auto_trade_goods_investment:
            for visit in visits:
                if visit["city_index"] == 0:
                    continue
                phases = visit["phases"]
                sale_index = next(index for index, phase in enumerate(phases)
                                  if phase["key"] in {"sell", "final_sale"})
                phases.insert(sale_index, {"key": "trade_goods_investment",
                                           "status": "waiting", "reason": None})
        if auto_black_moon_local_purchase:
            for visit in visits:
                city = resonance_pc_city_shop_data.resolve_city(visit["city_name"])
                eligible = bool(selected_black_moon_items and city["city_key"] in black_moon_catalog["eligible_cities"]
                                and _has_recovery_rest_point(visit["city_name"], resonance_pc_city_shop_data))
                phases = visit["phases"]
                rest_index = next(index for index, phase in enumerate(phases)
                                  if phase["key"] in {"sparkling_water", "trade_goods_investment", "sell", "final_sale"})
                phases.insert(rest_index, {"key": "black_moon_local_purchase",
                                           "status": "waiting" if eligible else "skipped",
                                           "reason": None if eligible else "empty_selection" if not selected_black_moon_items
                                           else "not_applicable"})

    decorate_visits(plan["city_visits"])
    if reporter is not None:
        await reporter.emit(
            "planning",
            "completed",
            leg_count=len(route),
            city_count=len(route) + 1 if route else 0,
            current_city=str(current.get("city_name") or ""),
            snapshot_id=str(refresh.get("snapshot_id") or ""),
            data=planning_event_data(plan),
        )
    execution: Dict[str, Any] = {
        "status": "not_started",
        "reason": plan.get("reason"),
        "negotiation_max_attempts": normalized_negotiation_max_attempts,
        "arrival_timeout_seconds": normalized_arrival_timeout_seconds,
        "completed_leg_count": 0,
        "completed_route": [],
        "leg_results": [],
        "blocked_at": None,
        "blocked_leg": None,
        "fatigue_medicine_used": [],
        "fatigue_medicine_use_count": 0,
        "cape_island_triggered_count": 0,
        "cape_island_invested_count": 0,
        "cape_island_collected_amount": 0,
        "cape_island_garbage_collected_count": 0,
        "cape_island_skipped_count": 0,
        "rubbish_recycling_triggered_count": 0,
        "rubbish_recycling_status": "not_triggered",
        "rubbish_recycling_city_id": None,
        "rubbish_recycling_city_name": None,
        "black_moon_local_purchase": {
            "enabled": auto_black_moon_local_purchase, "record_scope": black_moon_purchase_record_scope,
            "purchase_table": dict(black_moon_purchase_table), "visits": [],
            "triggered_count": 0, "has_selected_goods": False, "matched_item_ids": [],
        },
    }
    final_sale: Optional[Dict[str, Any]] = None
    reposition_execution = None
    if plan.get("status") == "ok" and route and plan["reposition"]["required"]:
        reposition_execution = await _execute_freight_reposition(
            plan["reposition"]["route"], page_state=page_state,
            app=app, ocr=ocr, vision=vision,
            arrival_timeout_seconds=normalized_arrival_timeout_seconds,
            auto_pickup=auto_pickup,
            **({"auto_escort": True} if auto_escort else {}),
            auto_pickup_interval_sec=auto_pickup_interval_sec,
            **({"trailer_plan": trailer_plan} if auto_trailer else {}),
            **({"recovery_session": recovery_session} if recovery_session is not None else {}),
        )
        page_state = reposition_execution["page_state"]
        if reposition_execution["success"] is not True:
            execution.update(reposition_execution)
    if plan.get("status") == "ok" and route and (reposition_execution is None or reposition_execution["success"]):
        from ._freight_segment_executor import run_freight_segments

        ledger = SegmentLedger(request, plan)
        ledger.record_reposition(plan, reposition_execution)

        async def prepare_passenger(last_leg, index, page):
            nonlocal passenger_active, passenger_request, passenger_session
            if passenger_summary["status"] != "pending":
                return page, None
            page = await _passenger_ensure_main(page, app, vision)
            await observe_passenger(index, city_id=last_leg["to_city_id"], city_name=last_leg["to_city"])
            if passenger_startup is not None and stock is not None:
                stock.confirm_passenger_capacity(passenger_startup["seat_capacity"],
                                                 occupied=bool(passenger_startup["occupied_seats"]))
            if passenger_summary["status"] == "active":
                passenger_active = True
                passenger_request = passenger_planning_inputs()
                passenger_session = new_passenger_session([])
            return page, passenger_session

        def update_water_route(state, remaining_route, sale):
            if route_water is None or recovery_session.completed_water_cups:
                return
            # Recovery callbacks use absolute visit indices, even if the suffix changes.
            water_route[:] = [*state.route, *remaining_route]
            arrival = recovery_session.ledger.current_fatigue
            negotiation = (sale.get("sell") or {}).get("negotiation") or {}
            sell_cost = negotiation.get("actual_fatigue_used", 0 if not negotiation.get("requested_to_cap") else None)
            current = arrival + sell_cost if arrival is not None and type(sell_cost) is int else None
            route_water.update(select_planned_water_stop(
                water_route, recovery_session.has_rest, current_fatigue=current, free_uses=route_water["free_uses"],
                city_index=state.visit_offset, current_sale_completed=True,
            ))
            if not auto_sparkling_water:
                water_plan.update(planned=route_water["planned"], reason=route_water["reason"])

        async def replan(city_id, state, formations, sale):
            remaining = state.next_request(city_id)
            if remaining is None:
                update_water_route(state, [], sale)
                return {"status": "segment_goal_reached", "route": []}
            if passenger_session is not None:
                allowance = max(0, passenger_session.target - passenger_session.flyers_used)
                remaining.update(passenger_request, passenger_inventory=passenger_session.inventory,
                                 passenger_target=allowance, passenger_max_flyers=allowance)
            _check_trade_cancelled()
            with trade_solver_progress(solver_progress_callback):
                if formations is not None:
                    candidates = await tracked_to_thread(
                        formations.candidates, check_cancelled=_check_trade_cancelled,
                    )
                    remaining.update(formation_candidates=candidates,
                                     current_formation_id=formations.current_id)
                next_plan = await tracked_to_thread(
                    resonance_pc_trade_plan_optimal_route, **remaining, segmented=True,
                    snapshot_id=refresh.get("snapshot_id"), resonance_pc_trade_planner=resonance_pc_trade_planner,
                )
            update_water_route(state, next_plan.get("route") or [], sale)
            if reporter is not None and next_plan.get("route"):
                projection = plan_view(
                    state.project_replan(next_plan, reposition_route=plan.get("reposition_route")),
                    request, kind="run", auto_bento=auto_bento, water_plan=water_plan,
                    cape_island_actions=cape_island_actions,
                    auto_medicine=use_fatigue_medicine, investment=auto_cape_island_investment,
                    rubbish=auto_rubbish_recycling, auto_passenger=passenger_active,
                    passenger_from_visit=(passenger_summary or {}).get("activation_visit_index", 0),
                )
                if passenger_summary is not None:
                    projection["passenger"] = dict(passenger_summary)
                    if passenger_session is not None:
                        forecast = next_plan.get("passenger") or {}
                        trips = [{**trip, "from_index": state.visit_offset + trip["from_index"],
                                  "to_index": state.visit_offset + trip["to_index"]}
                                 for trip in forecast.get("trips", ())]
                        projection["passenger"].update(passenger_session.snapshot(), planned_trips=trips,
                                                        plan={**forecast, "trips": trips})
                projection["sparkling_water_plan"] = water_plan
                if route_water is not None:
                    projection["sparkling_water"] = {"completed_count": recovery_session.completed_water_cups}
                decorate_visits(projection["city_visits"])
                data = {**planning_event_data(projection), "visit_offset": state.visit_offset,
                        "completed_route": list(state.route), "committed_segment": next_plan["committed_segment"],
                        "provisional_route": next_plan["provisional_route"]}
                await reporter.emit("planning", "completed", city_index=state.visit_offset,
                                    leg_count=len(projection["route"]), data=data)
            return next_plan

        # A reposition or an intervening rest visit invalidates the opening cargo observation.
        empty_start = ("cargo" in selected_startup and reposition_execution is None
                       and not auto_black_moon_local_purchase and page_state == "city_panel"
                       and _read_start_profile_pair(recovery_snapshot, app, "cargo") == (0, cargo_capacity))
        execution, final_sale = await run_freight_segments(
            plan=plan, start_page_state=page_state, ledger=ledger, stock=stock, journal=journal,
            replan=replan, empty_start=empty_start,
            negotiation_max_attempts=normalized_negotiation_max_attempts,
            arrival_timeout_seconds=normalized_arrival_timeout_seconds,
            auto_pickup=auto_pickup,
            **({"auto_escort": True} if auto_escort else {}),
            auto_pickup_interval_sec=auto_pickup_interval_sec,
            app=app,
            ocr=ocr,
            vision=vision,
            city_shop_data=resonance_pc_city_shop_data,
            state_store=state_store,
            auto_cape_island_investment=bool(auto_cape_island_investment),
            cape_island_actions=cape_island_actions,
            auto_trade_goods_investment=auto_trade_goods_investment,
            trade_goods_investment_mode=trade_goods_investment_mode,
            auto_rubbish_recycling=bool(auto_rubbish_recycling),
            engine=engine,
            sparkling_water_plan=water_plan,
            auto_black_moon_local_purchase=auto_black_moon_local_purchase,
            black_moon_purchase_table=black_moon_purchase_table,
            black_moon_purchase_record_scope=black_moon_purchase_record_scope,
            black_moon_catalog=black_moon_catalog,
            persistent_data=persistent_data,
            recovery_context=context,
            recovery_travel_costs=None,
            passenger_session=passenger_session,
            prepare_passenger=(prepare_passenger if passenger_summary and passenger_summary["status"] == "pending"
                               else None),
            **({"trailer_plan": trailer_plan} if auto_trailer else {}),
            **({"recovery_session": recovery_session} if recovery_session is not None else {}),
        )
        page_state = execution["page_state"]
        route = ledger.route
        plan.update(ledger.plan_totals())
        plan["city_visits"] = plan_view(
            {**plan, "city_visits": []}, request, kind="run", auto_bento=auto_bento, water_plan=water_plan,
            cape_island_actions=cape_island_actions,
            auto_medicine=use_fatigue_medicine, investment=auto_cape_island_investment,
            rubbish=auto_rubbish_recycling, auto_passenger=passenger_active,
            passenger_from_visit=(passenger_summary or {}).get("activation_visit_index", 0),
        )["city_visits"]
        decorate_visits(plan["city_visits"])
        plan["visit_offset"] = ledger.visit_offset
        if execution["status"] == "completed":
            plan.update(committed_segment=None, provisional_route=[])
        if reporter is not None and final_sale is not None:
            sale_state = "completed" if final_sale.get("success") is True else "failed"
            await reporter.emit("final_sale", sale_state,
                                city_index=len(route), city_count=len(route) + 1, leg_count=len(route),
                                current_city=final_sale.get("current_city"), data={"final_sale": final_sale})
    elif page_state == "city_panel" and reposition_execution is None:
        _check_trade_cancelled()
        cleanup = await tracked_to_thread(
            resonance_pc_go_city_main_direct,
            app=app,
            vision=vision,
        )
        execution["page_cleanup"] = cleanup
        page_state = str(cleanup.get("page_state") or "city_main")

    execution["reposition_execution"] = reposition_execution
    execution["trailer_service"] = trailer_plan.snapshot()
    negotiation_execution = _summarize_negotiation_execution(execution, final_sale)
    execution.update(negotiation_execution)
    execution["negotiation_max_attempts"] = normalized_negotiation_max_attempts
    execution["arrival_timeout_seconds"] = normalized_arrival_timeout_seconds
    execution_status = str(execution.get("status") or "not_started").lower()
    if execution_status == "cancelled":
        status, reason, success = "cancelled", execution.get("reason"), False
    elif execution_status == "failed" and execution.get("error"):
        status, reason, success = "failed", execution.get("reason"), False
    elif final_sale is not None and (final_sale.get("success") is not True or final_sale.get("page_state") != "city_main"):
        status = "cancelled" if "cancel" in str(final_sale.get("reason")) else "failed"
        reason = final_sale.get("reason") or "final_sale_not_confirmed"
        success = False
    elif execution_status == "blocked":
        status = "blocked"
        reason = execution.get("reason") or "travel_blocked"
        success = False
    elif execution_status == "completed" and final_sale is not None and final_sale.get("success") is True:
        status = "completed"
        reason = None
        success = True
    else:
        status = "failed" if execution_status == "failed" else "stopped"
        reason = execution.get("reason") or plan.get("reason") or plan["planning_status"]
        success = False

    result = dict(plan)
    if plan.get("arrival_requirements"):
        arrivals = dict(plan["arrival_requirements"])
        actual = dict.fromkeys(arrivals["required"], 0)
        for entry in execution.get("leg_results") or []:
            travel = entry.get("travel") or {}
            destination = (entry.get("leg") or {}).get("to_city_id")
            if (destination in actual and travel.get("success") is True
                    and str(travel.get("status") or "ok").lower() in {"ok", "arrived", "completed"}
                    and travel.get("arrival_status", "arrived") == "arrived"):
                actual[destination] += 1
        result["arrival_requirements"] = {**arrivals, "actual": actual}
    result_warnings = list(result.get("warnings") or [])
    if result.get("profit_objective") == "jiaozi":
        if result.get("expected_profit_estimate_status") == "incomplete":
            result_warnings.append("货物交易未完整确认，预计收支只计已确认部分，请核对货舱和两种货币余额。")
        if not success and result.get("target_jiaozi") is not None:
            result["jiaozi_target_reached"] = False
        elif success and result.get("jiaozi_target_reached") is False and result.get("jiaozi_target_gap") is not None:
            result_warnings.append(f"行程已结束，预计交子净增距目标还差 {result['jiaozi_target_gap']:,}。")
    result_warnings.extend(negotiation_execution["warnings"])
    for leg_result in execution.get("leg_results") or []:
        buy = ((leg_result.get("city_trade") or {}).get("buy") or {})
        result_warnings.extend({**warning, "leg_index": leg_result.get("leg_index", leg_result.get("index"))}
                               for warning in buy.get("warnings") or [])
    goods_investment_summary = _summarize_goods_investment(
        execution, final_sale, enabled=auto_trade_goods_investment, mode=trade_goods_investment_mode,
    )
    execution["trade_goods_investment"] = goods_investment_summary
    if auto_trade_goods_investment:
        result_warnings.append("投资支出不计入贸易收益；商品升级后的进货量可能与预计方案不同。")
    result.update(
        {
            "success": success,
            "status": status,
            "reason": reason,
            "negotiation_max_attempts": normalized_negotiation_max_attempts,
            "arrival_timeout_seconds": normalized_arrival_timeout_seconds,
            "warnings": result_warnings,
            "execution": execution,
            "final_sale": final_sale,
            "trade_goods_investment": goods_investment_summary,
            "sparkling_water": execution.get("sparkling_water") or {
                "triggered": False, "status": "not_triggered", "reason": water_plan.get("reason"),
            },
            "black_moon_local_purchase": execution.get("black_moon_local_purchase", {
                "enabled": auto_black_moon_local_purchase, "record_scope": black_moon_purchase_record_scope,
                "purchase_table": dict(black_moon_purchase_table), "visits": [],
                "triggered_count": 0, "has_selected_goods": False, "matched_item_ids": [],
            }),
            "blocked_at": execution.get("blocked_at"),
            "blocked_leg": execution.get("blocked_leg"),
            "fatigue_medicine_used": list(execution.get("fatigue_medicine_used") or []),
            "fatigue_medicine_use_count": int(execution.get("fatigue_medicine_use_count") or 0),
            "initial_city": {
                "city_id": current.get("city_id"),
                "city_name": current.get("city_name"),
                "city_key": current.get("city_key"),
            },
            "page_state": page_state,
        }
    )
    if passenger_summary is not None:
        if passenger_summary["status"] == "pending" and execution.get("status") == "completed":
            passenger_summary.update(status="skipped", last_read_reason=passenger_summary["stop_reason"],
                                     stop_reason="passenger_startup_not_read")
        result["passenger"] = dict(passenger_summary)
    if passenger_session is not None:
        snapshot = (passenger_session.finish() if execution.get("status") == "completed"
                    else passenger_session.snapshot())
        result["passenger"].update(snapshot)
    if passenger_summary is not None:
        if isinstance(getattr(context, "data", None), dict):
            context.data["freight_passenger"] = result["passenger"]
        execution["passenger"] = result["passenger"]
        result["requires_manual_completion"] = bool(result["passenger"].get("requires_manual_completion"))
        result["loaded_destination"] = result["passenger"].get("loaded_destination")
    confirmed_books = sum(
        int(((item.get("city_trade") or {}).get("buy") or {}).get("book_result", {}).get("used") or 0)
        for item in execution.get("leg_results") or []
    )
    for item in execution.get("leg_results") or []:
        detail = (item.get("error") or {}).get("detail") or {}
        partial = (detail.get("book_result") or {}).get("used", detail.get("used_before_failure", 0))
        if type(partial) is int and partial >= 0:
            confirmed_books += partial
    result["resources"] = dict(reporter.resources) if reporter else {
        "confirmed_books_used": confirmed_books,
        "confirmed_negotiation_fatigue": negotiation_execution["negotiation_actual_fatigue_used"],
        "actual_fatigue": None, "actual_profit": None,
    }
    result["resources"]["confirmed_books_used"] = max(
        confirmed_books, result["resources"]["confirmed_books_used"],
    )
    result["resources"]["confirmed_negotiation_fatigue"] = max(
        negotiation_execution["negotiation_actual_fatigue_used"],
        result["resources"].get("confirmed_negotiation_fatigue") or 0,
    )
    if execution.get("error") or (final_sale or {}).get("error"):
        result["error"] = execution.get("error") or final_sale["error"]
    attach_evidence(result, evidence_from(execution) + evidence_from(final_sale))
    if recovery_session is not None:
        recovery_summary = recovery_session.summary()
        result.update(recovery_summary)
        execution.update(recovery_summary)
        water_plan["visits"] = list(recovery_session.water_plans)
        if route_water is not None and not auto_sparkling_water:
            water_plan.update(planned=route_water["planned"], reason=route_water["reason"])
        result["resources"].update(
            actual_fatigue=recovery_summary["final_fatigue"],
            estimated_fatigue=recovery_summary["estimated_fatigue"],
            fatigue_source=recovery_summary["fatigue_tracking"]["source"],
            water_basic_recovered_fatigue=recovery_summary["sparkling_water"]["recovered_fatigue"],
            bento_observed_recovered_fatigue=recovery_summary["bento_consumption"]["recovered_fatigue"],
        )
    else:
        result.update(recovery_events=[], final_fatigue=None,
                      bento_consumption={"success": True, "triggered": False, "status": "skipped",
                                         "reason": "disabled", "final_fatigue": None})
        if route_water is not None:
            result["sparkling_water"].update(status="skipped", reason=route_water["reason"], completed_count=0)
    if reporter is not None:
        await reporter.emit(
            "route", status if status in {"blocked", "cancelled"} else "failed" if not success else "completed",
            leg_count=len(route),
            current_city=str(route[-1].get("to_city") or "") if route else str(current.get("city_name") or ""),
            data={"status": status, "reason": reason})
    return result


def _log_trade_outcome(result: Dict[str, Any]) -> None:
    log = logger.info if result.get("success") is True else logger.error
    log(
        "[AutoTradeResult] success=%s status=%s reason=%s page_state=%s "
        "final_sale_success=%s error=%s",
        result.get("success"), result.get("status"), result.get("reason"),
        result.get("page_state"), (result.get("final_sale") or {}).get("success"),
        result.get("error"),
    )


@action_info(
    name="resonance_pc.finish_auto_cycle_trade",
    public=True,
    read_only=False,
    description="Normalize the freight result after threshold-triggered recovery.",
)
@requires_services(event_bus="core/event_bus")
async def resonance_pc_finish_auto_cycle_trade(
    trade_result: Dict[str, Any],
    event_bus: EventBus | None = None,
    context: ExecutionContext | None = None,
) -> Dict[str, Any]:
    if not isinstance(trade_result, dict):
        raise ValueError("Invalid freight finalization inputs")
    result = dict(trade_result)
    if result.get("success") is False and result.get("status") in {"failed", "error"}:
        await capture_failure(result, origin="business_result", metadata={"error_code": result.get("reason")})
    _log_trade_outcome(result)
    return result
