"""Cape City Mirage Island investment flow for the Windows client."""

from __future__ import annotations

import asyncio
import math
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.engine import ExecutionEngine
from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.observability.runtime_trace import tracked_to_thread
from packages.resonance_shared.freight_parameters import normalize_cape_island_actions
from ....aura_base.src.actions._shared import resolve_template_path
from ....aura_base.src.actions.vision_actions import find_best_template_in_set
from ....aura_base.src.actions.wait_actions import (
    wait_for_image,
    wait_for_templates_in_set_to_disappear,
)
from ....aura_base.src.services.observation_service import CaptureError, ObservationService

from ..services.city_shop_data_pc_service import ResonancePcCityShopDataService
from ._cape_island_income import collect_island_income
from ._cape_island_garbage import collect_island_garbage
from ._city_shop_entry import CityShopEntryError
from ._navigation_templates import (
    MIRAGE_ISLAND_ADVOCACY, MIRAGE_ISLAND_INVESTMENT, MIRAGE_ISLAND_INVESTMENT_SUCCESS,
    MIRAGE_ISLAND_REVENUE, NavigationTemplateProfile,
)
from .city_shop_navigation_pc_actions import enter_resolved_city_shop


class CapeIslandInvestmentError(RuntimeError):
    """Structured failure raised by the standalone island investment flow."""

    def __init__(self, code: str, message: str, detail: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.detail = detail or {}

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "detail": self.detail}


_CAPE_CITY_NAME = "海角城"
_MIRAGE_ISLAND_NAME = "蜃息岛"

# Page and command templates are populated independently from card grade samples.
_INVESTMENT_TAB_TEMPLATE = "templates/commerce/investment/cape_island/controls/investment_tab.png"
_INVESTMENT_PAGE_TEMPLATE = MIRAGE_ISLAND_INVESTMENT.path
_INVEST_BUTTON_TEMPLATE = "templates/commerce/investment/cape_island/controls/invest_button.png"
_INVESTMENT_SUCCESS_TEMPLATE = MIRAGE_ISLAND_INVESTMENT_SUCCESS.path

CARD_OPTION_TEMPLATES: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "share": {
        "bronze": ("templates/commerce/investment/cape_island/cards/share_bronze.png",),
        "silver": ("templates/commerce/investment/cape_island/cards/share_silver.png",),
        "gold": ("templates/commerce/investment/cape_island/cards/share_gold.png",),
    },
    "ticket": {
        "bronze": ("templates/commerce/investment/cape_island/cards/ticket_bronze.png",),
        "silver": ("templates/commerce/investment/cape_island/cards/ticket_silver.png",),
        "gold": (),
    },
    "tax": {
        "bronze": ("templates/commerce/investment/cape_island/cards/tax_bronze.png",),
        "silver": ("templates/commerce/investment/cape_island/cards/tax_silver.png",),
        "gold": (),
    },
    "all": {
        "bronze": ("templates/commerce/investment/cape_island/cards/all_basic.png",),
        "silver": (),
        "gold": ("templates/commerce/investment/cape_island/cards/all_advanced.png",),
    },
}
_CARD_TEMPLATE_METADATA = {
    Path(template).name: (category, grade)
    for category, grades in CARD_OPTION_TEMPLATES.items()
    for grade, templates in grades.items()
    for template in templates
}

_INVESTMENT_TAB_REGION = (920, 70, 350, 90)
_INVESTMENT_PAGE_REGION = MIRAGE_ISLAND_INVESTMENT.roi
_INVESTMENT_SUCCESS_REGION = MIRAGE_ISLAND_INVESTMENT_SUCCESS.roi

# WGC client coordinates, excluding the window title bar.
_INCOME_ENTRY_TEMPLATE = "templates/commerce/investment/cape_island/controls/income_entry.png"
_INCOME_ENTRY_MASK = "templates/commerce/investment/cape_island/masks/income_entry.png"
# A flat blue background can score .969 under this small mask. The income
# artwork scores .9995 even when the avatar and amount differ.
_INCOME_ENTRY = NavigationTemplateProfile(
    _INCOME_ENTRY_TEMPLATE, (80, 570, 200, 150), .98,
    use_grayscale=False, match_method=cv2.TM_SQDIFF_NORMED, mask=_INCOME_ENTRY_MASK,
)
_INCOME_CLICK_INTERVAL_SEC = 0.5
_INCOME_CLICK_TIMEOUT_SEC = 8.0
_SUCCESS_DISMISS_POINT = (470, 610)

_METRIC_SPECS: Dict[str, Dict[str, Any]] = {
    "share_percent": {"region": (860, 180, 160, 90), "kind": "share"},
    "tax_reduction_percent": {"region": (995, 180, 160, 90), "kind": "tax"},
    "ticket_price": {"region": (1125, 180, 155, 90), "kind": "ticket"},
}

_CARD_ICON_REGIONS: Tuple[Tuple[int, int, int, int], ...] = (
    (625, 275, 215, 245),
    (845, 275, 215, 245),
    (1065, 275, 215, 245),
)
_CARD_BUTTON_REGIONS: Tuple[Tuple[int, int, int, int], ...] = (
    (625, 545, 215, 150),
    (845, 545, 215, 150),
    (1065, 545, 215, 150),
)

_GRADE_PRIORITY = {"bronze": 1, "silver": 2, "gold": 3}
_CATEGORY_PRIORITY = {"tax": 1, "ticket": 2, "share": 3, "all": 4}
_GRADE_LABELS = {"bronze": "铜", "silver": "银", "gold": "金"}
_CATEGORY_LABELS = {"tax": "税率", "ticket": "票价", "share": "分成", "all": "全提升"}

_CARD_MATCH_METHOD = cv2.TM_SQDIFF_NORMED
_CARD_MATCH_THRESHOLD = 0.84
_CARD_TEMPLATE_SET = "templates/commerce/investment/cape_island/cards/*.png"
_CARD_TEMPLATE_MASK = "templates/commerce/investment/cape_island/masks/medal_circle.png"


def _raise_error(code: str, message: str, detail: Optional[Dict[str, Any]] = None) -> None:
    logger.error(
        "Cape island investment failed code=%s message=%s detail=%s",
        code,
        message,
        detail or {},
    )
    raise CapeIslandInvestmentError(code=code, message=message, detail=detail)


def _coerce_region(region: Sequence[int]) -> Tuple[int, int, int, int]:
    if len(region) != 4:
        _raise_error("invalid_region", "region must contain x, y, width and height", {"region": list(region)})
    return tuple(int(value) for value in region)  # type: ignore[return-value]


def _match_payload(
    match: Any,
    *,
    template: str,
    region: Sequence[int],
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "found": bool(match.found),
        "template": str(template),
        "region": list(_coerce_region(region)),
        "confidence": float(match.confidence or 0.0),
    }
    if match.top_left is not None:
        payload["top_left"] = [int(match.top_left[0]), int(match.top_left[1])]
    if match.center_point is not None:
        payload["center"] = [int(match.center_point[0]), int(match.center_point[1])]
    if match.rect is not None:
        payload["rect"] = [int(value) for value in match.rect]
    return payload


async def _click_template_required(
    app: Any,
    vision: Any,
    engine: ExecutionEngine,
    template: str,
    region: Sequence[int],
    *,
    timeout_sec: float,
    interval_sec: float,
    error_code: str,
) -> Dict[str, Any]:
    match = await wait_for_image(
        app=app,
        vision=vision,
        engine=engine,
        template=template,
        timeout=timeout_sec,
        interval=interval_sec,
        region=_coerce_region(region),
        threshold=0.86,
    )
    payload = _match_payload(match, template=template, region=region)
    center = match.center_point
    if not match.found or center is None:
        _raise_error(error_code, "required island investment control was not found", {"match": payload})
    app.click(x=int(center[0]), y=int(center[1]))
    return {"clicked": True, "x": int(center[0]), "y": int(center[1]), "match": payload}


def _capture_ocr_texts(app: Any, ocr: Any, region: Sequence[int]) -> List[Dict[str, Any]]:
    rect = _coerce_region(region)
    capture = app.capture(rect=rect)
    if not bool(getattr(capture, "success", False)):
        _raise_error("capture_failed", "failed to capture investment metric", {"region": list(rect)})
    result = ocr.recognize_all(source_image=capture.image)
    rows: List[Dict[str, Any]] = []
    for item in getattr(result, "results", []) or []:
        text = str(getattr(item, "text", "") or "").strip()
        if text:
            rows.append(
                {
                    "text": text,
                    "confidence": float(getattr(item, "confidence", 0.0) or 0.0),
                }
            )
    rows.sort(key=lambda item: float(item["confidence"]), reverse=True)
    return rows


def _normalize_numeric_text(text: str) -> str:
    return (
        str(text or "")
        .replace("，", ",")
        .replace("％", "%")
        .replace("−", "-")
        .replace("—", "-")
        .replace("–", "-")
        .replace(" ", "")
    )


def _parse_metric_value(kind: str, texts: Sequence[str]) -> Optional[float | int]:
    for raw in texts:
        normalized = _normalize_numeric_text(raw)
        if kind == "ticket":
            match = re.search(r"\d[\d,]*", normalized)
            if match:
                value = int(match.group(0).replace(",", ""))
                if 0 <= value <= 100000:
                    return value
            continue
        match = re.search(r"[-+]?\d+(?:\.\d+)?", normalized)
        if not match:
            continue
        value = float(match.group(0))
        if kind == "share" and 0.0 <= value <= 100.0:
            return value
        if kind == "tax" and -100.0 <= value <= 0.0:
            return value
    return None


def _read_investment_metrics(
    app: Any,
    ocr: Any,
    *,
    sample_timeout_sec: float,
    max_rounds: int,
    total_timeout_sec: float,
    interval_sec: float,
) -> Dict[str, Any]:
    normalized_sample_timeout = float(sample_timeout_sec)
    normalized_total_timeout = float(total_timeout_sec)
    if not math.isfinite(normalized_sample_timeout) or normalized_sample_timeout <= 0:
        raise ValueError("sample_timeout_sec must be a positive finite number")
    if isinstance(max_rounds, bool) or int(max_rounds) != max_rounds or int(max_rounds) < 2:
        raise ValueError("max_rounds must be an integer greater than or equal to 2")
    if not math.isfinite(normalized_total_timeout) or normalized_total_timeout <= 0:
        raise ValueError("total_timeout_sec must be a positive finite number")

    normalized_max_rounds = int(max_rounds)
    started_at = time.monotonic()
    deadline = started_at + normalized_total_timeout
    histories: Dict[str, List[Dict[str, Any]]] = {name: [] for name in _METRIC_SPECS}
    stable: Dict[str, float | int] = {}
    completed_rounds = 0
    stop_reason = "max_rounds_exhausted"
    for round_index in range(1, normalized_max_rounds + 1):
        if time.monotonic() >= deadline:
            stop_reason = "total_timeout"
            break
        round_started_at = time.monotonic()
        round_completed = True
        for name, spec in _METRIC_SPECS.items():
            if name in stable:
                continue
            if time.monotonic() >= deadline:
                stop_reason = "total_timeout"
                round_completed = False
                break

            sample_started_at = time.monotonic()
            rows = _capture_ocr_texts(app, ocr, spec["region"])
            texts = [str(row["text"]) for row in rows]
            parsed_value = _parse_metric_value(str(spec["kind"]), texts)
            sample_elapsed_sec = time.monotonic() - sample_started_at
            timed_out = sample_elapsed_sec > normalized_sample_timeout
            accepted_value = None if timed_out else parsed_value
            histories[name].append(
                {
                    "round": round_index,
                    "texts": texts,
                    "value": accepted_value,
                    "parsed_value": parsed_value,
                    "elapsed_sec": round(sample_elapsed_sec, 3),
                    "timed_out": timed_out,
                }
            )
            logger.info(
                "Cape island metric OCR metric=%s round=%s/%s elapsed_sec=%.3f "
                "sample_timeout_sec=%.3f timed_out=%s parsed=%s accepted=%s texts=%s",
                name,
                round_index,
                normalized_max_rounds,
                sample_elapsed_sec,
                normalized_sample_timeout,
                timed_out,
                parsed_value,
                accepted_value,
                rows,
            )
            valid_values = [item["value"] for item in histories[name] if item["value"] is not None]
            if len(valid_values) >= 2 and valid_values[-1] == valid_values[-2]:
                stable[name] = valid_values[-1]
                logger.info(
                    "Cape island metric stabilized metric=%s round=%s value=%s samples=%s",
                    name,
                    round_index,
                    stable[name],
                    len(histories[name]),
                )

        round_elapsed_sec = time.monotonic() - round_started_at
        if round_completed:
            completed_rounds = round_index
        logger.info(
            "Cape island metric round completed round=%s/%s completed=%s elapsed_sec=%.3f "
            "stable=%s total_elapsed_sec=%.3f",
            round_index,
            normalized_max_rounds,
            round_completed,
            round_elapsed_sec,
            stable,
            time.monotonic() - started_at,
        )
        if len(stable) == len(_METRIC_SPECS):
            return {
                "values": stable,
                "ocr_history": histories,
                "completed_rounds": completed_rounds,
                "elapsed_sec": round(time.monotonic() - started_at, 3),
                "sample_timeout_sec": normalized_sample_timeout,
                "max_rounds": normalized_max_rounds,
                "total_timeout_sec": normalized_total_timeout,
            }
        if time.monotonic() >= deadline:
            stop_reason = "total_timeout"
            break
        if round_index < normalized_max_rounds:
            time.sleep(max(float(interval_sec), 0.05))

    _raise_error(
        "investment_metric_unreadable",
        "unable to read all island investment metrics consistently",
        {
            "values": stable,
            "ocr_history": histories,
            "completed_rounds": completed_rounds,
            "stop_reason": stop_reason,
            "elapsed_sec": round(time.monotonic() - started_at, 3),
            "sample_timeout_sec": normalized_sample_timeout,
            "max_rounds": normalized_max_rounds,
            "total_timeout_sec": normalized_total_timeout,
        },
    )
    return {}


def _metric_caps(metrics: Dict[str, Any]) -> Dict[str, bool]:
    return {
        "share": float(metrics["share_percent"]) >= 32.0,
        "ticket": int(metrics["ticket_price"]) >= 1500,
        "tax": float(metrics["tax_reduction_percent"]) <= -5.0,
    }


async def _recognize_card_option(
    app: Any,
    vision: Any,
    engine: ExecutionEngine,
    slot: int,
    region: Sequence[int],
) -> Dict[str, Any]:
    result = await asyncio.to_thread(
        find_best_template_in_set,
        app=app,
        vision=vision,
        engine=engine,
        templates_ref=_CARD_TEMPLATE_SET,
        region=_coerce_region(region),
        threshold=_CARD_MATCH_THRESHOLD,
        use_grayscale=False,
        match_method=_CARD_MATCH_METHOD,
        mask=_CARD_TEMPLATE_MASK,
    )
    template = result.get("template")
    match = result.get("match")
    metadata = _CARD_TEMPLATE_METADATA.get(Path(str(template or "")).name)
    if not template or match is None or not match.found or metadata is None:
        return {
            "slot": int(slot),
            "category": None,
            "grade": None,
            "confidence": 0.0,
            "match": None,
        }
    category, grade = metadata
    match_payload = _match_payload(match, template=str(template), region=region)
    return {
        "slot": int(slot),
        "category": str(category),
        "grade": str(grade),
        "confidence": float(match.confidence or 0.0),
        "match": match_payload,
    }


def _option_is_eligible(option: Dict[str, Any], capped: Dict[str, bool]) -> bool:
    category = str(option.get("category") or "")
    grade = str(option.get("grade") or "")
    if category == "all":
        allowed = not any(bool(value) for value in capped.values())
    else:
        allowed = category in capped and not bool(capped[category])
    return bool(allowed and grade in _GRADE_PRIORITY)


def _select_investment_option(
    options: Sequence[Dict[str, Any]],
    capped: Dict[str, bool],
) -> Optional[Dict[str, Any]]:
    eligible: List[Dict[str, Any]] = []
    for option in options:
        if _option_is_eligible(option, capped):
            eligible.append(dict(option))
    if not eligible:
        return None
    return max(
        eligible,
        key=lambda item: (
            _GRADE_PRIORITY[str(item["grade"])],
            _CATEGORY_PRIORITY[str(item["category"])],
        ),
    )


async def _enter_island(
    app: Any,
    vision: Any,
    city_shop_data: ResonancePcCityShopDataService,
    *,
    location_file_path: str,
    transition_attempts: int,
    interaction=None,
) -> Dict[str, Any]:
    point = city_shop_data.resolve_shop_point(
        city_name=_CAPE_CITY_NAME,
        shop_name=_MIRAGE_ISLAND_NAME,
        location_file_path=location_file_path,
    )
    try:
        entered = await tracked_to_thread(
            enter_resolved_city_shop, point, app=app, vision=vision,
            city_panel_confirmed=True, max_clicks=transition_attempts, interaction=interaction,
        )
    except CityShopEntryError as exc:
        detail = dict(exc.detail)
        detail.update(click=point, attempts=detail.get("click_attempts", 0),
                      last_match=(detail.get("last_observation") or {}).get("menu"))
        code = "cape_island_entry_timeout" if exc.code == "city_shop_entry_timeout" else exc.code
        _raise_error(code, exc.message, detail)
    return {"attempts": entered["click_attempts"], "click": point,
            "match": entered["last_observation"]["menu"]}


async def _open_revenue_overview(
    app: Any,
    vision: Any,
    engine: ExecutionEngine,
    *,
    page_timeout_sec: float,
    interval_sec: float,
    transition_attempts: int,
) -> Dict[str, Any]:
    # Keep the bounded opening phase; a positive destination confirmation takes
    # precedence over a source template that may also match the new background.
    del transition_attempts, page_timeout_sec
    reader = ObservationService(app=app, vision=vision)
    profiles = (MIRAGE_ISLAND_REVENUE, MIRAGE_ISLAND_ADVOCACY, _INCOME_ENTRY)
    regions = [profile.roi for profile in profiles]
    paths = {path: resolve_template_path(engine, vision, path)
             for profile in profiles for path in (profile.path, profile.mask) if path}

    def observe():
        # An income icon can remain visible behind another page. All three
        # decisions must refer to the same frame, including during a transition.
        frame = reader.capture_regions(regions)

        def match(profile: NavigationTemplateProfile) -> Dict[str, Any]:
            hit = reader.match_template(frame, paths[profile.path], roi=profile.roi,
                                        mask=paths.get(profile.mask), **profile.match_kwargs())
            if hit.state == "unknown":
                return {"found": False, "template": profile.path, "region": list(profile.roi),
                        "error": hit.reason or "match_failed"}
            return _match_payload(hit.value, template=profile.path, region=profile.roi)

        overview = match(MIRAGE_ISLAND_REVENUE)
        if overview["found"] or "error" in overview:
            return frame.id, overview, {}, {}
        home = match(MIRAGE_ISLAND_ADVOCACY)
        return frame.id, overview, home, match(_INCOME_ENTRY) if home["found"] else {}

    last_match: Dict[str, Any] = {}
    overview_match: Dict[str, Any] = {}
    home_match: Dict[str, Any] = {}
    started_at = time.monotonic()
    deadline = started_at + _INCOME_CLICK_TIMEOUT_SEC
    attempts_made = 0
    stable = 0
    last_click = None
    last_frame_id = None

    async def wait_for_next_frame(delay=interval_sec):
        await asyncio.sleep(max(0.0, min(delay, deadline - time.monotonic())))

    while time.monotonic() < deadline:
        cycle_started = time.monotonic()
        try:
            frame_id, overview_match, home, entry = await tracked_to_thread(observe)
        except CaptureError as exc:
            if exc.reason == "waiting_for_fresh_frame":
                await wait_for_next_frame()
                continue
            _raise_error("revenue_overview_probe_failed", "营收概览截图或匹配失败", {"error": str(exc)})
        if "error" in overview_match:
            _raise_error("revenue_overview_probe_failed", "营收概览截图或匹配失败", overview_match)
        if frame_id == last_frame_id:
            await wait_for_next_frame()
            continue
        last_frame_id = frame_id
        if overview_match["found"]:
            stable += 1
            logger.info("Cape island overview detected stable=%s/2 confidence=%.4f", stable, overview_match["confidence"])
            if stable >= 2 and time.monotonic() < deadline:
                return {"attempts": attempts_made, "click": last_click,
                        "match": overview_match, "confirmed_by": "overview_stable"}
            # Even a first positive observation forbids another source click.
            await wait_for_next_frame()
            continue
        stable = 0
        home_match = home
        # Masked SQDIFF has no finite score on a black transition frame.
        if home_match.get("error") not in (None, "nonfinite_confidence"):
            _raise_error("island_home_probe_failed", "海岛主页截图或匹配失败", home_match)
        if not home_match["found"]:
            logger.info("Cape island transition waiting without click home=%s overview=%s", home_match, overview_match)
            await wait_for_next_frame()
            continue
        last_match = entry
        if "error" in entry:
            logger.warning("Cape island income probe failed error=%s", entry["error"])
        elif entry["found"] and entry.get("center") is not None:
            if time.monotonic() >= deadline:
                break
            x, y = entry["center"]
            await tracked_to_thread(app.click, x=x, y=y)
            attempts_made += 1
            last_click = {"x": x, "y": y}
            logger.info(
                "Cape island income click attempt=%s point=%s confidence=%.4f elapsed_sec=%.3f",
                attempts_made, last_click, entry["confidence"], time.monotonic() - started_at,
            )
        await wait_for_next_frame(cycle_started + _INCOME_CLICK_INTERVAL_SEC - time.monotonic())
    detail = {
        "attempts": attempts_made, "click": last_click,
        "elapsed_sec": round(time.monotonic() - started_at, 3),
        "last_match": last_match,
        "overview_match": overview_match,
        "home_match": home_match,
        "stable_observations": stable,
    }
    _raise_error("revenue_overview_timeout", "8 秒内未稳定确认营收概览", detail)


@action_info(
    name="resonance_pc.execute_cape_island_investment_from_city_panel",
    public=True,
    read_only=False,
    description="Visit Mirage Island once to collect compressed garbage, claim income and/or invest.",
)
@requires_services(
    app="plans/aura_base/app",
    ocr="plans/aura_base/ocr",
    vision="plans/aura_base/vision",
    interaction="plans/aura_base/interaction",
    resonance_pc_city_shop_data="resonance_pc_city_shop_data",
)
async def resonance_pc_execute_cape_island_investment_from_city_panel(
    location_file_path: str = "data/meta/location_pc.json",
    page_timeout_sec: float = 12.0,
    metric_sample_timeout_sec: float = 8.0,
    interval_sec: float = 0.3,
    transition_attempts: int = 3,
    metric_max_rounds: int = 3,
    metric_total_timeout_sec: float = 60.0,
    app: Any = None,
    ocr: Any = None,
    vision: Any = None,
    resonance_pc_city_shop_data: ResonancePcCityShopDataService | None = None,
    engine: ExecutionEngine | None = None,
    interaction=None,
    cape_island_action: str = "invest",
    cape_island_actions: list[str] | None = None,
) -> Dict[str, Any]:
    actions = normalize_cape_island_actions(cape_island_actions, cape_island_action)
    visit = {
        "success": True, "cape_island_actions": actions,
        "cape_island_action": actions[0] if len(actions) == 1 else None,
        "status": "skipped", "reason": "no_actions_selected", "page_state": "city_panel", "elapsed_ms": 0,
    }
    if not actions:
        return visit
    if (
        app is None
        or ocr is None
        or vision is None
        or resonance_pc_city_shop_data is None
        or engine is None
    ):
        raise RuntimeError("app/ocr/vision/resonance_pc_city_shop_data/engine are required")
    started_at = time.monotonic()
    visit["island_entry"] = await _enter_island(
        app,
        vision,
        resonance_pc_city_shop_data,
        location_file_path=location_file_path,
        transition_attempts=transition_attempts,
        interaction=interaction,
    )
    visit["page_state"] = "mirage_island_home"
    receipts = {}
    try:
        if "collect_garbage" in actions:
            receipts["garbage"] = await collect_island_garbage(app=app, ocr=ocr, vision=vision, engine=engine)
        if "collect_income" in actions or "invest" in actions:
            visit["revenue_overview"] = await _open_revenue_overview(
                app, vision, engine, page_timeout_sec=page_timeout_sec, interval_sec=interval_sec,
                transition_attempts=transition_attempts,
            )
            visit["page_state"] = "island_revenue_overview"
        if "collect_income" in actions:
            receipts["income"] = await collect_island_income(app=app, ocr=ocr, vision=vision, engine=engine)
        if "invest" in actions:
            investment = await _invest_from_overview(
                app, ocr, vision, engine, page_timeout_sec=page_timeout_sec, interval_sec=interval_sec,
                metric_sample_timeout_sec=metric_sample_timeout_sec, metric_max_rounds=metric_max_rounds,
                metric_total_timeout_sec=metric_total_timeout_sec,
            )
            receipts["investment"] = investment
            visit.update(investment)
    except Exception as exc:
        detail = dict(getattr(exc, "detail", {}) or {})
        if "garbage" in detail:
            receipts["garbage"] = detail["garbage"]
        exc.detail = {**detail, "cape_island_visit": {"triggered": True, "cape_island_actions": actions,
                                                     "status": "failed", **receipts}}
        raise
    visit.update(receipts)
    if len(actions) == 1:
        receipt = next(iter(receipts.values()))
        visit.update(status=receipt["status"], reason=receipt.get("reason"))
    elif all(receipt["status"] == "skipped" for receipt in receipts.values()):
        visit.update(status="skipped", reason="all_selected_actions_skipped")
    else:
        visit.update(status="completed", reason=None)
    visit["elapsed_ms"] = int((time.monotonic() - started_at) * 1000)
    return visit


async def _invest_from_overview(app, ocr, vision, engine, *, page_timeout_sec, interval_sec,
                                metric_sample_timeout_sec, metric_max_rounds, metric_total_timeout_sec):
    started_at = time.monotonic()
    investment_tab = await _click_template_required(
        app,
        vision,
        engine,
        _INVESTMENT_TAB_TEMPLATE,
        _INVESTMENT_TAB_REGION,
        timeout_sec=page_timeout_sec,
        interval_sec=interval_sec,
        error_code="investment_tab_not_found",
    )
    investment_page_match = await wait_for_image(
        app=app,
        vision=vision,
        engine=engine,
        template=_INVESTMENT_PAGE_TEMPLATE,
        timeout=page_timeout_sec,
        interval=interval_sec,
        region=_INVESTMENT_PAGE_REGION,
        threshold=MIRAGE_ISLAND_INVESTMENT.threshold,
    )
    investment_page = _match_payload(
        investment_page_match,
        template=_INVESTMENT_PAGE_TEMPLATE,
        region=_INVESTMENT_PAGE_REGION,
    )
    if not investment_page_match.found:
        _raise_error(
            "investment_page_not_confirmed",
            "the island investment page did not appear after clicking its tab",
            {"investment_tab": investment_tab, "last_match": investment_page},
        )
    metric_result = await asyncio.to_thread(
        _read_investment_metrics,
        app,
        ocr,
        sample_timeout_sec=float(metric_sample_timeout_sec),
        max_rounds=metric_max_rounds,
        total_timeout_sec=metric_total_timeout_sec,
        interval_sec=interval_sec,
    )
    metrics = dict(metric_result["values"])
    capped = _metric_caps(metrics)
    logger.info("Cape island investment metrics values=%s capped=%s", metrics, capped)
    logger.debug("Cape island investment OCR history=%s", metric_result["ocr_history"])
    base_result: Dict[str, Any] = {
        "success": True,
        "metrics": metrics,
        "capped": capped,
        "investment_tab": investment_tab,
        "investment_page": investment_page,
        "ocr_history": metric_result["ocr_history"],
        "metric_read": {
            "completed_rounds": metric_result["completed_rounds"],
            "elapsed_sec": metric_result["elapsed_sec"],
            "sample_timeout_sec": metric_result["sample_timeout_sec"],
            "max_rounds": metric_result["max_rounds"],
            "total_timeout_sec": metric_result["total_timeout_sec"],
        },
        "degraded": False,
        "unclassified_slots": [],
        "page_state": "island_investment",
    }
    if all(capped.values()):
        logger.warning(
            "Cape island investment skipped reason=all_metrics_capped metrics=%s elapsed_ms=%s",
            metrics,
            int((time.monotonic() - started_at) * 1000),
        )
        base_result.update(
            {
                "status": "skipped",
                "reason": "all_metrics_capped",
                "selected_option": None,
                "options": [],
                "elapsed_ms": int((time.monotonic() - started_at) * 1000),
            }
        )
        return base_result

    options = []
    for index, region in enumerate(_CARD_ICON_REGIONS):
        options.append(
            await _recognize_card_option(
                app,
                vision,
                engine,
                slot=index + 1,
                region=region,
            )
        )
    for option in options:
        option["eligible"] = _option_is_eligible(option, capped)
        logger.info(
            "Cape island investment card slot=%s category=%s category_label=%s "
            "grade=%s grade_label=%s confidence=%.4f eligible=%s",
            option.get("slot"),
            option.get("category"),
            _CATEGORY_LABELS.get(str(option.get("category") or ""), "未识别"),
            option.get("grade"),
            _GRADE_LABELS.get(str(option.get("grade") or ""), "未识别"),
            float(option.get("confidence") or 0.0),
            option["eligible"],
        )
    unclassified = [option for option in options if not option.get("category") or not option.get("grade")]
    if unclassified:
        logger.warning(
            "Cape island investment using degraded card selection unclassified_slots=%s",
            [item["slot"] for item in unclassified],
        )
    base_result["degraded"] = bool(unclassified)
    base_result["unclassified_slots"] = [int(item["slot"]) for item in unclassified]
    base_result["options"] = options
    selected = _select_investment_option(options, capped)
    if selected is None:
        elapsed_ms = int((time.monotonic() - started_at) * 1000)
        logger.warning(
            "Cape island investment skipped reason=no_recognized_eligible_option "
            "unclassified_slots=%s elapsed_ms=%s",
            base_result["unclassified_slots"],
            elapsed_ms,
        )
        base_result.update(
            {
                "status": "skipped",
                "reason": "no_recognized_eligible_option",
                "selected_option": None,
                "elapsed_ms": elapsed_ms,
            }
        )
        return base_result
    logger.info(
        "Cape island investment selected slot=%s category=%s effect=%s grade=%s grade_label=%s "
        "confidence=%.4f",
        selected.get("slot"),
        selected.get("category"),
        _CATEGORY_LABELS.get(str(selected.get("category") or ""), "未识别"),
        selected.get("grade"),
        _GRADE_LABELS.get(str(selected.get("grade") or ""), "未识别"),
        float(selected.get("confidence") or 0.0),
    )
    slot_index = int(selected["slot"]) - 1
    invest_click = await _click_template_required(
        app,
        vision,
        engine,
        _INVEST_BUTTON_TEMPLATE,
        _CARD_BUTTON_REGIONS[slot_index],
        timeout_sec=page_timeout_sec,
        interval_sec=interval_sec,
        error_code="investment_button_not_found",
    )
    success_result = await wait_for_image(
        app=app,
        vision=vision,
        engine=engine,
        template=_INVESTMENT_SUCCESS_TEMPLATE,
        timeout=page_timeout_sec,
        interval=interval_sec,
        region=_INVESTMENT_SUCCESS_REGION,
        threshold=MIRAGE_ISLAND_INVESTMENT_SUCCESS.threshold,
    )
    success_match = _match_payload(
        success_result,
        template=_INVESTMENT_SUCCESS_TEMPLATE,
        region=_INVESTMENT_SUCCESS_REGION,
    )
    if not success_result.found:
        _raise_error(
            "investment_success_not_confirmed",
            "the investment success overlay did not appear",
            {"selected_option": selected, "invest_click": invest_click, "last_match": success_match},
        )
    app.click(x=_SUCCESS_DISMISS_POINT[0], y=_SUCCESS_DISMISS_POINT[1])
    disappeared = await wait_for_templates_in_set_to_disappear(
        app=app,
        vision=vision,
        engine=engine,
        templates_ref=_INVESTMENT_SUCCESS_TEMPLATE,
        timeout=page_timeout_sec,
        interval=interval_sec,
        region=_INVESTMENT_SUCCESS_REGION,
        threshold=MIRAGE_ISLAND_INVESTMENT_SUCCESS.threshold,
    )
    dismissed = {
        "found": not bool(disappeared),
        "template": _INVESTMENT_SUCCESS_TEMPLATE,
        "region": list(_INVESTMENT_SUCCESS_REGION),
    }
    returned_result = await wait_for_image(
        app=app,
        vision=vision,
        engine=engine,
        template=_INVESTMENT_PAGE_TEMPLATE,
        timeout=page_timeout_sec,
        interval=interval_sec,
        region=_INVESTMENT_PAGE_REGION,
        threshold=MIRAGE_ISLAND_INVESTMENT.threshold,
    )
    returned_page = _match_payload(
        returned_result,
        template=_INVESTMENT_PAGE_TEMPLATE,
        region=_INVESTMENT_PAGE_REGION,
    )
    if not disappeared or not returned_result.found:
        _raise_error(
            "investment_result_dismiss_failed",
            "the investment result was not dismissed back to the investment page",
            {"success_match": success_match, "dismissed": dismissed, "investment_page": returned_page},
        )
    base_result.update(
        {
            "status": "invested",
            "reason": None,
            "selected_option": selected,
            "options": options,
            "invest_click": invest_click,
            "success_match": success_match,
            "elapsed_ms": int((time.monotonic() - started_at) * 1000),
        }
    )
    logger.info(
        "Cape island investment result status=invested effect=%s slot=%s grade=%s "
        "confidence=%.4f elapsed_ms=%s",
        _CATEGORY_LABELS.get(str(selected.get("category") or ""), selected.get("category")),
        selected.get("slot"),
        selected.get("grade"),
        float(selected.get("confidence") or 0.0),
        base_result["elapsed_ms"],
    )
    return base_result
