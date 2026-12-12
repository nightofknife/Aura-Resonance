"""PC actions for refreshing Resonance player data from in-game screens."""

from __future__ import annotations

import copy
import json
import math
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import cv2

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from packages.aura_core.observability.failure_evidence import attach_evidence, evidence_from
from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.scheduler.operation_scope import OperationTimeout, current_operation_scope
from packages.aura_core.utils.exceptions import StopTaskException, TaskControlException
from packages.aura_core.utils.task_errors import recognition_failure
from packages.resonance_shared.freight_startup import PROFILE_DETAIL_LABELS
from ....aura_base.src.services.observation_service import CaptureError, Frame, ObservationService

from ._fatigue_observation import FatigueConfirmation, fatigue_window_key, read_fatigue_pair
from .station_main_navigation_pc_actions import StationMainNavigationError, open_station_page

from .character_pc_actions import (
    _ROSTER_PAGE_MARKER,
    enter_character_page,
    load_character_catalog,
    read_player_characters,
)
from .inventory_pc_actions import (
    prepare_inventory_catalog,
    read_inventory_equipment,
    read_inventory_items,
    read_inventory_materials,
)
from ._player_data_persistence import (
    USER_INFO_FILE,
    load_pc_user_info,
)
from ._player_profile_details import ProfileDetailsReader
from ._player_bridge import read_character_snapshot, read_warehouse_snapshot
from ._warehouse_inventory import warehouse_category
from .player_recovery_pc_actions import RecoveryReader, check_cancelled, load_recovery_layout
from ._navigation_templates import PROFILE_MENU
from .passenger_pc_actions import (
    PassengerPcError,
    _click_blank_and_confirm_main,
    _match_template as _match_navigation_template,
    _wait_main_stable,
)

Region = Tuple[int, int, int, int]

_PLAN_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_DATA_STAGES = ("location", "profile", "inventory", "characters")
_DATA_STAGES = (*_DEFAULT_DATA_STAGES, "prison_products")
_STAGE_ORDER = _DATA_STAGES
_PROFILE_PANEL_STAGES = frozenset({"profile", "inventory", "characters", "prison_products"})
_DEFAULT_PROFILE_SECTIONS = ("cargo", "clarity", "fatigue")
_STATUS_PROFILE_SECTIONS = (*_DEFAULT_PROFILE_SECTIONS, *PROFILE_DETAIL_LABELS)
_PROFILE_SECTION_ORDER = (*_STATUS_PROFILE_SECTIONS, "sparkling_water", "bento_count", "work_meals", "love_bentos")

_INVENTORY_CATEGORY_ORDER = ("items", "materials", "equipment")
_CURRENCY_ITEM_IDS = {
    "iron_alliance_coin": "iron_coins",
    "birch_crystal": "birch_stone",
}
_CURRENCY_RECORD_IDS = {11400001: "iron_coins", 11400005: "birch_stone"}


def _scan_inventory_stage(
    app: Any,
    ocr: Any,
    vision: Any,
    *,
    category: str,
    catalog: Dict[str, Any],
) -> Dict[str, Any]:
    if category == "items":
        return read_inventory_items(app, ocr, vision, catalog=catalog)
    if category == "materials":
        return read_inventory_materials(app, ocr, vision, catalog=catalog)
    if category == "equipment":
        return read_inventory_equipment(app, ocr, vision, catalog=catalog)
    raise ValueError(f"unsupported inventory category: {category}")

_CLICK_BACK = (82, 34)
_CLICK_PROFILE_CLOSE = (900, 150)
_PROFILE_MENU_TEMPLATE = PROFILE_MENU.path
_PROFILE_MENU_MARKER_REGION = PROFILE_MENU.roi
_CLICK_INVENTORY = (165, 615)
_CLICK_INVENTORY_CATEGORY = {
    "items": (1205, 51),
    "materials": (1205, 127),
    "equipment": (1205, 203),
}
_WAREHOUSE_ENTRY_TIMEOUT_SEC = 3.0
_WAREHOUSE_ENTRY_TEMPLATE = _PLAN_ROOT / "templates/navigation/warehouse/entry.png"
_WAREHOUSE_ENTRY_TEMPLATE_THRESHOLD = 0.82
_WAREHOUSE_PAGE_ICON_THRESHOLD = 0.85
_WAREHOUSE_PAGE_TEMPLATE_ROOT = _PLAN_ROOT / "templates/navigation/warehouse/tabs"
_WAREHOUSE_PAGE_ICON_REGIONS: Dict[str, Region] = {
    "items": (1090, 15, 70, 70),
    "materials": (1090, 91, 70, 70),
    "equipment": (1090, 167, 70, 70),
}
_INVENTORY_CATEGORY_TIMEOUT_SEC = 3.0

_MAIN_CITY_REGION: Region = (65, 105, 150, 70)
_MAIN_PAGE_REGION: Region = (0, 0, 1280, 720)
_INVENTORY_PAGE_REGION: Region = (1050, 0, 230, 520)
_WAREHOUSE_ENTRY_REGION: Region = (85, 345, 600, 375)
_INVENTORY_CATEGORY_REGIONS: Dict[str, Region] = {
    "items": (1110, 22, 170, 58),
    "materials": (1110, 98, 170, 58),
    "equipment": (1110, 174, 170, 58),
}
_MAIN_PAGE_MARKERS = ("访问城市", "访问地区", "启程", "STARTENGINE")

_PROFILE_FIELD_REGIONS: Dict[str, Region] = {
    # Keep room for two four-digit values while excluding the trailing "+" and meter below.
    "clarity": (145, 255, 99, 25),
    "fatigue": (340, 255, 98, 25),
    "cargo": (545, 250, 125, 45),
}


def _normalize_text(text: str) -> str:
    return re.sub(r"[\s:：,，.。/\\|_-]+", "", str(text or "")).upper()


def _text_of(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("text", "") or "")
    return str(getattr(item, "text", "") or "")


def _item_to_dict(item: Any, *, offset_x: int = 0, offset_y: int = 0, scale: float = 1.0) -> Dict[str, Any]:
    center = getattr(item, "center_point", None) or (0, 0)
    rect = getattr(item, "rect", None)
    divisor = scale if scale and scale > 0 else 1.0
    return {
        "text": _text_of(item),
        "center": [int(center[0] / divisor) + offset_x, int(center[1] / divisor) + offset_y],
        "rect": [
            int(rect[0] / divisor) + offset_x,
            int(rect[1] / divisor) + offset_y,
            int(rect[2] / divisor),
            int(rect[3] / divisor),
        ]
        if rect
        else None,
        "confidence": float(getattr(item, "confidence", 0.0) or 0.0),
    }


def _join_text(items: Iterable[Any]) -> str:
    return " ".join(text for text in (_text_of(item).strip() for item in items) if text)


def _extract_ints(text: str) -> List[int]:
    return [int(match) for match in re.findall(r"\d+", str(text or ""))]


def _extract_ratio(text: str) -> Dict[str, int]:
    match = re.search(r"(\d+)\s*/\s*(\d+)", str(text or ""))
    if match:
        return {"current": int(match.group(1)), "max": int(match.group(2))}
    ints = _extract_ints(text)
    if len(ints) >= 2:
        return {"current": ints[0], "max": ints[1]}
    return {"current": 0, "max": 0}


def _capture_ocr_items(app: Any, ocr: Any, region: Optional[Region] = None, *, scale: float = 1.0) -> List[Dict[str, Any]]:
    capture = app.capture(rect=region)
    if not capture.success:
        raise StopTaskException(f"Player data refresh failed: capture failed for region {region}.", success=False)
    image = capture.image
    if scale and scale != 1.0:
        import cv2

        image = cv2.resize(image, None, fx=float(scale), fy=float(scale), interpolation=cv2.INTER_CUBIC)
    multi = ocr.recognize_all(source_image=image)
    offset_x = int(region[0]) if region else 0
    offset_y = int(region[1]) if region else 0
    return [
        _item_to_dict(item, offset_x=offset_x, offset_y=offset_y, scale=float(scale or 1.0))
        for item in getattr(multi, "results", [])
    ]


def _wait_for_any_marker(
    app: Any,
    ocr: Any,
    *,
    markers: Iterable[str],
    region: Optional[Region] = None,
    timeout_sec: float = 8.0,
    interval_sec: float = 0.5,
    label: str = "page",
    vision: Any = None,
    prefer_main_template: bool = False,
) -> List[Dict[str, Any]]:
    if prefer_main_template and vision is not None:
        main = _wait_main_stable(app, vision, timeout_sec=timeout_sec)
        if main.get("confirmed"):
            return []
        confidence = float((main.get("match") or {}).get("confidence") or 0.0)
        raise StopTaskException(
            f"Player data refresh failed: expected {label} template was not confirmed. "
            f"Last confidence: {confidence:.3f}",
            success=False,
            details=recognition_failure(
                "确认主界面", "列车主界面", "template", "timeout", timeout_sec=timeout_sec,
                next_step="请返回列车主界面后再刷新。",
            ),
        )
    expected_texts = tuple(markers)
    normalized_markers = [_normalize_text(marker) for marker in expected_texts]
    deadline = time.time() + max(float(timeout_sec), 0.1)
    last_text = ""
    while time.time() < deadline:
        items = _capture_ocr_items(app, ocr, region)
        last_text = _normalize_text(_join_text(items))
        if any(marker and marker in last_text for marker in normalized_markers):
            return items
        time.sleep(max(float(interval_sec), 0.05))
    raise StopTaskException(
        f"Player data refresh failed: expected {label} markers were not found. Last OCR text: {last_text[:160]}",
        success=False,
        details=recognition_failure(
            "确认主界面", " / ".join(expected_texts), "text", "timeout", timeout_sec=timeout_sec,
            next_step="请返回列车主界面后再刷新。",
        ),
    )


def _wait_for_profile_panel(
    app: Any,
    vision: Any,
    *,
    label: str = "profile panel",
    timeout_sec: float = 8.0,
    interval_sec: float = 0.5,
) -> None:
    deadline = time.monotonic() + max(float(timeout_sec), 0.1)
    consecutive_hits = 0
    attempts = 0
    last_confidence = 0.0
    while time.monotonic() < deadline:
        match = _match_navigation_template(
            app, vision, _PROFILE_MENU_TEMPLATE, _PROFILE_MENU_MARKER_REGION, threshold=PROFILE_MENU.threshold,
        )
        attempts += 1
        last_confidence = float(match.get("confidence") or 0.0)
        consecutive_hits = consecutive_hits + 1 if match.get("found") else 0
        if consecutive_hits >= 2:
            return
        time.sleep(max(float(interval_sec), 0.05))
    raise StopTaskException(
        f"Player data refresh failed: {label} template did not match twice consecutively "
        f"(attempts={attempts}, last_confidence={last_confidence:.3f}).",
        success=False,
        details=recognition_failure(
            "确认个人资料页", "个人资料页标志", "template", "timeout", timeout_sec=timeout_sec,
        ),
    )


def _open_profile_panel(app: Any, vision: Any, interaction: Any = None) -> None:
    """Enter the profile from the main screen or reuse the visible profile."""
    try:
        open_station_page("个人资料", app=app, vision=vision, interaction=interaction,
                          check_start=True, cancel_check=check_cancelled, entry_timeout=8.)
    except StationMainNavigationError as exc:
        raise StopTaskException(
            f"Player data refresh failed: profile panel was not confirmed "
            f"(clicks={exc.detail['click_attempts']}/3).",
            success=False,
            details={**recognition_failure("打开个人资料", "个人资料页标志", "template", "timeout",
                                           timeout_sec=8), "navigation": exc.to_dict()},
        ) from exc


def _find_text_item(items: Iterable[Mapping[str, Any]], marker: str) -> Optional[Dict[str, Any]]:
    normalized_marker = _normalize_text(marker)
    for item in items:
        if normalized_marker and normalized_marker in _normalize_text(_text_of(item)):
            return dict(item)
    return None


def _load_warehouse_page_templates(vision: Any) -> Dict[str, List[Any]]:
    templates = {}
    for category in _INVENTORY_CATEGORY_ORDER:
        try:
            templates[category] = [
                vision.load_image_file(
                    _WAREHOUSE_PAGE_TEMPLATE_ROOT / f"{category}_{state}.png", cv2.IMREAD_GRAYSCALE,
                )
                for state in ("selected", "unselected")
            ]
        except (OSError, ValueError) as exc:
            raise StopTaskException(
                f"Player data refresh failed: warehouse category icon template is unavailable: {category}.",
                success=False,
            ) from exc
    return templates


def _match_warehouse_page(app: Any, templates: Mapping[str, Sequence[Any]]) -> Dict[str, Any]:
    # Observe every category in one frame, so an animation cannot mix page states.
    capture = app.capture(rect=_INVENTORY_PAGE_REGION)
    image = getattr(capture, "image", None)
    if not getattr(capture, "success", False) or image is None:
        return {"found": False, "icons": {}, "reason": "capture_failed"}
    if image.shape[:2] != (_INVENTORY_PAGE_REGION[3], _INVENTORY_PAGE_REGION[2]):
        return {"found": False, "icons": {}, "reason": "capture_size_mismatch"}
    gray = image if image.ndim == 2 else cv2.cvtColor(
        image, cv2.COLOR_BGRA2GRAY if image.shape[2] == 4 else cv2.COLOR_BGR2GRAY,
    )
    icons = {}
    for category, (x, y, width, height) in _WAREHOUSE_PAGE_ICON_REGIONS.items():
        x -= _INVENTORY_PAGE_REGION[0]
        y -= _INVENTORY_PAGE_REGION[1]
        roi = gray[y:y + height, x:x + width]
        confidence = 0.0
        for template in templates[category]:
            if roi.shape[0] < template.shape[0] or roi.shape[1] < template.shape[1]:
                continue
            scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
            score = float(cv2.minMaxLoc(scores)[1])
            if math.isfinite(score):
                confidence = max(confidence, score)
        icons[category] = {
            "found": confidence >= _WAREHOUSE_PAGE_ICON_THRESHOLD,
            "confidence": confidence,
        }
    return {"found": all(hit["found"] for hit in icons.values()), "icons": icons}


def _match_warehouse_entry(app: Any, vision: Any, *, template_cache=None) -> Dict[str, Any]:
    capture = app.capture(rect=_WAREHOUSE_ENTRY_REGION)
    if not getattr(capture, "success", False):
        return {"found": False, "confidence": 0.0, "reason": "capture_failed"}

    source = getattr(capture, "image", None)
    if source is None:
        return {"found": False, "confidence": 0.0, "reason": "capture_empty"}
    try:
        template = template_cache.get("entry") if template_cache is not None else None
        if template is None:
            template = vision.load_image_file(
                _WAREHOUSE_ENTRY_TEMPLATE,
                cv2.IMREAD_GRAYSCALE,
            )
            if template_cache is not None:
                template_cache["entry"] = template
    except (OSError, ValueError) as exc:
        raise StopTaskException(
            f"Player data refresh failed: warehouse entry template is unavailable: {_WAREHOUSE_ENTRY_TEMPLATE}",
            success=False,
        ) from exc

    if source.ndim == 2:
        source_gray = source
    elif source.shape[2] == 4:
        source_gray = cv2.cvtColor(source, cv2.COLOR_BGRA2GRAY)
    else:
        source_gray = cv2.cvtColor(source, cv2.COLOR_BGR2GRAY)
    template_height, template_width = template.shape[:2]
    source_height, source_width = source_gray.shape[:2]
    if source_width < template_width or source_height < template_height:
        return {"found": False, "confidence": 0.0, "reason": "capture_too_small"}

    score_map = cv2.matchTemplate(source_gray, template, cv2.TM_CCOEFF_NORMED)
    _, confidence, _, top_left = cv2.minMaxLoc(score_map)
    center = [
        int(_WAREHOUSE_ENTRY_REGION[0] + top_left[0] + template_width // 2),
        int(_WAREHOUSE_ENTRY_REGION[1] + top_left[1] + template_height // 2),
    ]
    return {
        "found": float(confidence) >= _WAREHOUSE_ENTRY_TEMPLATE_THRESHOLD,
        "confidence": float(confidence),
        "center": center,
    }


def _enter_warehouse_page(
    app: Any,
    vision: Any,
    *,
    timeout_sec: float = _WAREHOUSE_ENTRY_TIMEOUT_SEC,
    interval_sec: float = 0.15,
    click_interval_sec: float = 0.55,
) -> None:
    """Confirm all three category icons in two consecutive frames; no page OCR."""

    templates = _load_warehouse_page_templates(vision)
    entry_template_cache = {}
    started_at = time.monotonic()
    deadline = started_at + max(float(timeout_sec), 0.1)
    next_click_at = 0.0
    consecutive_hits = 0
    observations = 0
    clicks = 0
    last_page_match: Dict[str, Any] = {"found": False, "icons": {}}
    last_entry_match: Dict[str, Any] = {"found": False, "confidence": 0.0}
    while time.monotonic() < deadline:
        check_cancelled()
        last_page_match = _match_warehouse_page(app, templates)
        observations += 1
        consecutive_hits = consecutive_hits + 1 if last_page_match["found"] else 0
        now = time.monotonic()
        if now >= deadline:
            break
        if consecutive_hits >= 2:
            logger.info(
                "[WarehouseNavigation] phase=confirmed observations=%s clicks=%s elapsed_sec=%.3f icons=%s",
                observations, clicks, time.monotonic() - started_at, last_page_match["icons"],
            )
            return
        if not last_page_match.get("reason") and not last_page_match["found"] and now >= next_click_at:
            last_entry_match = _match_warehouse_entry(app, vision, template_cache=entry_template_cache)
            if last_entry_match.get("found") and time.monotonic() < deadline:
                center = last_entry_match["center"]
                check_cancelled()
                app.click(x=int(center[0]), y=int(center[1]))
                clicks += 1
                logger.info(
                    "[WarehouseNavigation] phase=clicked point=%s confidence=%.3f clicks=%s elapsed_sec=%.3f",
                    center, last_entry_match["confidence"], clicks, time.monotonic() - started_at,
                )
                next_click_at = time.monotonic() + max(float(click_interval_sec), 0.1)
        time.sleep(max(float(interval_sec), 0.05))

    logger.warning(
        "[WarehouseNavigation] phase=timeout observations=%s clicks=%s elapsed_sec=%.3f page=%s",
        observations, clicks, time.monotonic() - started_at, last_page_match,
    )
    raise StopTaskException(
        "Player data refresh failed: warehouse category icons were not confirmed twice consecutively within "
        f"{float(timeout_sec):.1f}s. Last icon matches: {last_page_match}; "
        f"last entry template confidence: {float(last_entry_match.get('confidence') or 0.0):.3f}",
        success=False,
    )


def _inventory_category_brightness(app: Any, category: str) -> float:
    region = _INVENTORY_CATEGORY_REGIONS[category]
    capture = app.capture(rect=region)
    if not getattr(capture, "success", False) or getattr(capture, "image", None) is None:
        return 0.0
    image = capture.image
    if image.ndim == 2:
        gray = image
    elif image.shape[2] == 4:
        gray = cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)
    else:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return float(gray.mean())


def _select_inventory_category(
    app: Any,
    category: str,
    *,
    timeout_sec: float = _INVENTORY_CATEGORY_TIMEOUT_SEC,
    interval_sec: float = 0.15,
    click_interval_sec: float = 0.55,
) -> None:
    """Select a warehouse category and verify its bright selected button without OCR."""

    if category not in _INVENTORY_CATEGORY_ORDER:
        raise ValueError(f"unsupported inventory category: {category}")
    other_categories = tuple(
        candidate for candidate in _INVENTORY_CATEGORY_ORDER if candidate != category
    )
    deadline = time.monotonic() + max(float(timeout_sec), 0.1)
    next_click_at = 0.0
    target_brightness = 0.0
    other_brightness: Dict[str, float] = {}
    while time.monotonic() < deadline:
        now = time.monotonic()
        if now >= next_click_at:
            point = _CLICK_INVENTORY_CATEGORY[category]
            app.click(x=point[0], y=point[1])
            next_click_at = now + max(float(click_interval_sec), 0.1)
        target_brightness = _inventory_category_brightness(app, category)
        other_brightness = {
            candidate: _inventory_category_brightness(app, candidate)
            for candidate in other_categories
        }
        brightest_other = max(other_brightness.values(), default=0.0)
        if target_brightness >= 145.0 and target_brightness - brightest_other >= 35.0:
            return
        time.sleep(max(float(interval_sec), 0.05))
    raise StopTaskException(
        "Player data refresh failed: warehouse category was not confirmed within "
        f"{float(timeout_sec):.1f}s; category={category}; "
        f"target_brightness={target_brightness:.1f}; "
        f"other_brightness={other_brightness}",
        success=False,
    )


def _read_region_text(app: Any, ocr: Any, region: Region, *, scale: float = 1.0) -> str:
    return _join_text(_capture_ocr_items(app, ocr, region, scale=scale))


def _read_ratio_region(app: Any, ocr: Any, region: Region) -> Dict[str, int]:
    return _extract_ratio(_read_region_text(app, ocr, region))


def _read_profile_fatigue(app: Any, ocr: Any, *, on_window: Callable[[str], None] | None = None) -> Dict[str, int]:
    """Confirm independently read digits in two consecutive fresh frames."""
    region = _PROFILE_FIELD_REGIONS["fatigue"]
    observation = ObservationService(app=app)
    confirmation = FatigueConfirmation()
    deadline = time.monotonic() + 3.0
    reason = "fatigue_unrecognized"
    previous_window = None
    while True:
        check_cancelled()
        if time.monotonic() >= deadline:
            break
        value, frame_id, window_key = None, None, None
        try:
            frame = observation.capture_regions((region,))
            check_cancelled()
            value, reason = read_fatigue_pair(frame, region, ocr, guard=check_cancelled)
            frame_id = frame.id
            window_key = fatigue_window_key(frame.target_identity)
        except (OperationTimeout, TaskControlException):
            raise
        except CaptureError:
            check_cancelled()
            reason = "capture failed"
        except Exception:
            check_cancelled()
            reason = "ocr_failed"
        check_cancelled()
        # A result obtained after the budget must not update the player cache.
        if time.monotonic() >= deadline:
            reason = "observation_timeout"
            break
        if window_key != previous_window:
            confirmation.feed(None, None)
            previous_window = window_key
        if confirmation.feed(value, frame_id):
            if window_key is not None and on_window is not None:
                on_window(window_key)
            return {"current": value[0], "max": value[1]}
        time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
    check_cancelled()
    raise StopTaskException(
        f"Player data refresh failed: invalid fatigue digits: {reason}", success=False,
        details=recognition_failure(
            "读取疲劳值", "当前疲劳和上限", "text",
            "unavailable" if reason in {"ocr_failed", "capture failed"} else
            "timeout" if reason == "observation_timeout" else "unconfirmed",
            timeout_sec=3, next_step="请确认个人资料页的疲劳数值完整显示。",
        ),
    )


@lru_cache(maxsize=1)
def _city_names() -> dict[str, str]:
    meta = _PLAN_ROOT / "data" / "meta"
    names = json.loads((meta / "cities.json").read_text(encoding="utf-8"))
    aliases = json.loads((meta / "city_aliases.json").read_text(encoding="utf-8"))
    rules = json.loads((meta / "trade_rules.json").read_text(encoding="utf-8"))
    stations = rules["prestige_points"]["station_names"]
    return {**{name: name for name in (*names.values(), *stations.values())},
            **aliases, "7号自由港": "七号自由港"}


def _parse_city_name(items: List[Dict[str, Any]]) -> str:
    names = _city_names()
    candidates = set()
    fragments = []
    for item in items:
        text = "".join(_text_of(item).split())
        if not text or _normalize_text(text) in _MAIN_PAGE_MARKERS:
            continue
        fragments.append(text)
        if text in names:
            candidates.add(names[text])
    if not candidates:
        return names.get("".join(fragments), "")
    return candidates.pop() if len(candidates) == 1 else ""


def _read_location(app, ocr):
    for attempt in range(3):
        check_cancelled()
        city = _parse_city_name(_capture_ocr_items(app, ocr, _MAIN_CITY_REGION))
        if city:
            return {"current_city": city}
        if attempt < 2:
            time.sleep(.15)
    raise StopTaskException(
        "未确认当前城市，保留原位置。", success=False,
        details=recognition_failure("读取当前位置", "城市名称", "text", "unconfirmed"),
    )


def _read_cargo_observation(app: Any, ocr: Any) -> tuple[str, Frame | None]:
    region = _PROFILE_FIELD_REGIONS["cargo"]
    if getattr(app, "target_runtime", None) is not None:
        try:
            frame = ObservationService(app=app).capture_regions((region,))
        except CaptureError:
            check_cancelled()
        else:
            check_cancelled()
            result = ocr.recognize_all(source_image=frame.crop(region).rgb_image())
            return _join_text(getattr(result, "results", [])), frame
    # Without a bound observation the ordinary profile value is still useful.
    return _read_region_text(app, ocr, region), None


def _confirm_empty_cargo_window(app: Any, ocr: Any, cargo: dict, first: Frame | None) -> str | None:
    """Only distinct fresh zero readings from the same window can bypass the opening sale."""
    if (cargo.get("current") != 0 or not cargo.get("max") or first is None
            or first.stale or not first.id):
        return None
    window = fatigue_window_key(first.target_identity)
    if not window:
        return None
    region = _PROFILE_FIELD_REGIONS["cargo"]
    check_cancelled()
    try:
        frame = ObservationService(app=app).capture_regions((region,))
        if (frame.stale or not frame.id or frame.id == first.id
                or fatigue_window_key(frame.target_identity) != window):
            return None
        check_cancelled()
        result = ocr.recognize_all(source_image=frame.crop(region).rgb_image())
        text = _join_text(result.results).replace("／", "/")
    except (OperationTimeout, TaskControlException):
        raise
    except Exception:
        # This optional confirmation must not turn an ordinary profile read into a failure.
        check_cancelled()
        return None
    check_cancelled()
    if re.fullmatch(rf"\s*0\s*/\s*{cargo['max']}\s*\+?\s*", text):
        return window
    return None


def _read_profile_stage(app: Any, ocr: Any, sections: Sequence[str] = _DEFAULT_PROFILE_SECTIONS,
                        *, on_updated: Any = None,
                        on_fatigue_window: Callable[[str], None] | None = None,
                        on_empty_cargo_window: Callable[[str], None] | None = None) -> Dict[str, Any]:
    result = {}
    cargo_frame = None
    for section in _DEFAULT_PROFILE_SECTIONS:
        if section not in sections:
            continue
        check_cancelled()
        if section == "fatigue":
            result[section] = _read_profile_fatigue(app, ocr, on_window=on_fatigue_window)
            if on_updated is not None:
                on_updated(section)
            continue
        # Missing or partial OCR must not overwrite a previous value with 0/0.
        deadline = time.monotonic() + 3.0
        while True:
            if section == "cargo" and on_empty_cargo_window is not None:
                text, cargo_frame = _read_cargo_observation(app, ocr)
            else:
                text = _read_region_text(app, ocr, _PROFILE_FIELD_REGIONS[section])
            match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*\+?\s*", text.replace("／", "/"))
            if match and int(match[2]) > 0:
                result[section] = {"current": int(match[1]), "max": int(match[2])}
                if on_updated is not None:
                    on_updated(section)
                break
            if time.monotonic() >= deadline:
                field = {"cargo": "载货量", "clarity": "清醒值"}[section]
                raise StopTaskException(
                    f"Player data refresh failed: invalid {section} ratio: {text!r}", success=False,
                    details=recognition_failure(
                        f"读取{field}", f"当前{field}和上限", "text",
                        "unconfirmed" if text.strip() else "timeout", timeout_sec=3,
                    ),
                )
            check_cancelled()
            time.sleep(0.2)
    if cargo_frame is not None and on_empty_cargo_window is not None:
        window = _confirm_empty_cargo_window(app, ocr, result["cargo"], cargo_frame)
        if window:
            on_empty_cargo_window(window)
    return result


def _close_profile_panel_to_main(app: Any, vision: Any) -> None:
    if vision is None:
        raise RuntimeError("vision service is required to confirm the main screen")
    try:
        _click_blank_and_confirm_main(
            app, vision, error_code="player_data_main_screen_not_restored",
            exit_point=_CLICK_PROFILE_CLOSE,
            can_exit=lambda: bool(_match_navigation_template(
                app, vision, _PROFILE_MENU_TEMPLATE, _PROFILE_MENU_MARKER_REGION, threshold=PROFILE_MENU.threshold,
            ).get("found")),
        )
    except PassengerPcError as exc:
        raise StopTaskException(f"Player data refresh failed: {exc}", success=False) from exc


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _normalize_stages(stages: Any = None) -> Tuple[str, ...]:
    if stages is None:
        return _DEFAULT_DATA_STAGES
    if not isinstance(stages, list):
        raise ValueError("stages must be a list of stage names")

    requested: set[str] = set()
    for stage in stages:
        if not isinstance(stage, str) or stage not in _STAGE_ORDER:
            raise ValueError(
                "stages contains an unsupported value; supported stages are: "
                + ", ".join(_STAGE_ORDER)
            )
        requested.add(stage)

    if not requested:
        raise ValueError("stages must select at least one data stage")
    return tuple(stage for stage in _STAGE_ORDER if stage in requested)


def _normalize_prison_product_goods(goods: Any = None) -> Optional[List[str]]:
    """Validate optional goods before any UI input; empty means all visible."""
    from ._prison_product_snapshot import normalize_goods

    return normalize_goods(goods)


def _read_prison_products(app: Any, ocr: Any, vision: Any, interaction: Any, goods: Any) -> Dict[str, Any]:
    # Lazy import keeps the shared profile helpers available to the reader.
    from ._prison_product_snapshot import read_visible_prison_products

    return read_visible_prison_products(app, ocr, vision, interaction, goods=goods)


def _normalize_inventory_categories(categories: Any = None) -> Tuple[str, ...]:
    if categories is None:
        return ("items",)
    if not isinstance(categories, list):
        raise ValueError("inventory_categories must be a list")
    requested: set[str] = set()
    for category in categories:
        if not isinstance(category, str) or category not in _INVENTORY_CATEGORY_ORDER:
            raise ValueError(
                "inventory_categories contains an unsupported value; supported values are: "
                + ", ".join(_INVENTORY_CATEGORY_ORDER)
            )
        requested.add(category)
    if not requested:
        raise ValueError("inventory_categories must select at least one category")
    return tuple(category for category in _INVENTORY_CATEGORY_ORDER if category in requested)


def _normalize_profile_sections(sections: Any = None, *, required: bool = True) -> Tuple[str, ...]:
    if sections is None:
        return _DEFAULT_PROFILE_SECTIONS
    if not isinstance(sections, list):
        raise ValueError("profile_sections must be a list")
    if any(not isinstance(section, str) or section not in _PROFILE_SECTION_ORDER for section in sections):
        raise ValueError("profile_sections contains an unsupported value; supported values: " + ", ".join(_PROFILE_SECTION_ORDER))
    if required and not sections:
        raise ValueError("profile_sections must select at least one item when profile is selected")
    return tuple(section for section in _PROFILE_SECTION_ORDER if section in sections)


def _inventory_categories(payload: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return {}
    raw_categories = payload.get("categories")
    if isinstance(raw_categories, Mapping):
        return {
            category: copy.deepcopy(dict(raw_categories[category]))
            for category in _INVENTORY_CATEGORY_ORDER
            if isinstance(raw_categories.get(category), Mapping)
        }
    category = str(payload.get("category") or "").strip()
    if category in _INVENTORY_CATEGORY_ORDER:
        return {category: copy.deepcopy(dict(payload))}
    if isinstance(payload.get("items"), list):
        return {"items": copy.deepcopy(dict(payload))}
    return {}


def _currencies_from_inventory(payload: Any) -> Dict[str, int]:
    items_payload = _inventory_categories(payload).get("items")
    if not isinstance(items_payload, Mapping):
        return {}
    raw_items = items_payload.get("items")
    if not isinstance(raw_items, list):
        return {}

    # The bridge checks both balances against the account data. The game
    # omits zero balances, and several unrelated tokens share the gold icon.
    direct = items_payload.get("source") == "warehouse_bridge"
    currencies: Dict[str, int] = dict.fromkeys(_CURRENCY_RECORD_IDS.values(), 0) if direct else {}
    for raw_item in raw_items:
        if not isinstance(raw_item, Mapping):
            continue
        currency_key = (_CURRENCY_RECORD_IDS.get(raw_item.get("source_record_id")) if direct
                        else _CURRENCY_ITEM_IDS.get(str(raw_item.get("item_id") or "")))
        count = raw_item.get("count")
        if currency_key is None or isinstance(count, bool) or not isinstance(count, (int, float)):
            continue
        currencies[currency_key] = int(count)
    return currencies


def _refresh_source(fresh):
    sources = [value.get("source") == "warehouse_bridge"
               for value in _inventory_categories(fresh.get("inventory")).values()]
    if "characters" in fresh:
        sources.append(fresh["characters"].get("source") == "character_bridge")
    if not any(sources):
        return "ocr"
    if all(sources) and not (fresh.keys() - {"inventory", "characters", "currencies", "metadata"}):
        return "bridge"
    return "ocr+bridge"


def _merge_latest(
    existing: Dict[str, Any],
    fresh: Dict[str, Any],
    *,
    section_updated_at: Dict[str, str],
    updated_at: str,
    inventory_category_updated_at: Optional[Dict[str, str]] = None,
    profile_section_updated_at: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    merged = copy.deepcopy(existing)

    if "location" in section_updated_at:
        merged["location"] = copy.deepcopy(fresh["location"])
    if "profile" in section_updated_at or profile_section_updated_at:
        # Retire identity fields only when this section is successfully refreshed.
        profile = merged.get("profile")
        if isinstance(profile, dict):
            for key in ("uid", "nickname", "level"):
                profile.pop(key, None)
            if not profile:
                merged.pop("profile", None)
        for group, keys in (("status", _STATUS_PROFILE_SECTIONS), ("recovery", ("sparkling_water", "bento_count", "work_meals", "love_bentos"))):
            updates = fresh.get(group)
            if not isinstance(updates, Mapping) or not updates:
                continue
            previous = merged.get(group)
            previous = previous if isinstance(previous, dict) else {}
            for key in keys:
                if key in updates:
                    previous[key] = copy.deepcopy(updates[key])
            merged[group] = previous

    if "inventory" in section_updated_at or inventory_category_updated_at:
        fresh_inventory = fresh["inventory"]
        fresh_categories = _inventory_categories(fresh_inventory)
        if fresh_categories:
            categories = _inventory_categories(merged.get("inventory"))
            categories.update(fresh_categories)
            merged["inventory"] = {
                "schema_version": 2,
                "categories": categories,
            }
        else:
            merged["inventory"] = copy.deepcopy(fresh_inventory)
        fresh_currencies = fresh.get("currencies")
        if isinstance(fresh_currencies, Mapping) and fresh_currencies:
            currencies = merged.get("currencies")
            if not isinstance(currencies, dict):
                currencies = {}
                merged["currencies"] = currencies
            currencies.update(copy.deepcopy(dict(fresh_currencies)))

    if "characters" in section_updated_at:
        merged["characters"] = copy.deepcopy(fresh["characters"])

    if "prison_products" in fresh:
        # A partial visible observation replaces only this section, so an older
        # successful snapshot cannot masquerade as this run's observation.
        merged["prison_products"] = copy.deepcopy(fresh["prison_products"])

    metadata = merged.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    else:
        metadata = copy.deepcopy(metadata)
    previous_section_times = metadata.get("section_updated_at")
    if not isinstance(previous_section_times, dict):
        previous_section_times = {}
    else:
        previous_section_times = copy.deepcopy(previous_section_times)
    if "prison_products" in fresh and "prison_products" not in section_updated_at:
        previous_section_times.pop("prison_products", None)
    if "profile" in section_updated_at or profile_section_updated_at:
        sub_times = metadata.get("profile_section_updated_at")
        sub_times = dict(sub_times) if isinstance(sub_times, Mapping) else {}
        fresh_sub_times = profile_section_updated_at
        if fresh_sub_times is None:
            fresh_sub_times = {
                key: section_updated_at["profile"]
                for group in ("status", "recovery")
                for key in fresh.get(group, {}) if key in _PROFILE_SECTION_ORDER
            }
        sub_times.update(fresh_sub_times)
        metadata["profile_section_updated_at"] = sub_times
    previous_section_times.update(section_updated_at)
    previous_category_times = metadata.get("inventory_category_updated_at")
    if not isinstance(previous_category_times, dict):
        previous_category_times = {}
    else:
        previous_category_times = copy.deepcopy(previous_category_times)
    if inventory_category_updated_at:
        previous_category_times.update(inventory_category_updated_at)
    metadata.update(
        {
            "source": _refresh_source(fresh),
            "updated_at": updated_at,
            "section_updated_at": previous_section_times,
        }
    )
    if previous_category_times:
        metadata["inventory_category_updated_at"] = previous_category_times
    merged["metadata"] = metadata
    merged.setdefault("schema_version", 1)
    return merged


def _grid_visible(app, vision, page):
    if page == "inventory":
        templates = _load_warehouse_page_templates(vision)
        return _match_warehouse_page(app, templates).get("found") is True
    if page == "characters":
        marker = _ROSTER_PAGE_MARKER
        return bool(_match_navigation_template(
            app, vision, marker.path, marker.roi, threshold=marker.threshold,
        ).get("found"))
    return False


def _restore_profile_after_error(app, vision, page):
    """Unwind a known grid once. Unknown overlays never authorize Back or another stage."""
    check_cancelled()
    if _grid_visible(app, vision, page):
        check_cancelled()
        app.click(x=_CLICK_BACK[0], y=_CLICK_BACK[1])
    _wait_for_profile_panel(app, vision, label=f"profile after {page} error", timeout_sec=3)


def _best_effort_return_to_main(app: Any, ocr: Any, page: str, vision: Any = None) -> None:
    try:
        if page in {"inventory", "characters"}:
            _restore_profile_after_error(app, vision, page)
            page = "profile"
        if page in {"profile", "unknown"} and vision is not None:
            _close_profile_panel_to_main(app, vision)
            return
        _wait_for_any_marker(
            app,
            ocr,
            markers=_MAIN_PAGE_MARKERS,
            region=_MAIN_PAGE_REGION,
            timeout_sec=3.0,
            label="main page during player data cleanup",
        )
    except Exception:
        return


@action_info(
    name="resonance_pc.player_data_refresh",
    public=True,
    read_only=False,
    timeout=900,
    description="Selectively refresh and persist player data, including visible prison products.",
)
@requires_services(
    app="plans/aura_base/app",
    ocr="plans/aura_base/ocr",
    vision="plans/aura_base/vision",
    persistent_data="core/persistent_data",
    interaction="plans/aura_base/interaction",
)
def resonance_pc_player_data_refresh(
    stages: Any = None,
    inventory_categories: Any = None,
    app: Any = None,
    ocr: Any = None,
    vision: Any = None,
    persistent_data: PersistentDataService | None = None,
    profile_sections: Any = None,
    prison_product_goods: Any = None,
    interaction: Any = None,
) -> Dict[str, Any]:
    if app is None or ocr is None or persistent_data is None:
        raise RuntimeError("app/ocr/persistent_data service is required")

    selected_stages = _normalize_stages(stages)
    selected_inventory_categories = _normalize_inventory_categories(inventory_categories)
    selected = set(selected_stages)
    selected_profile_sections = _normalize_profile_sections(profile_sections, required="profile" in selected)
    selected_prison_goods = None
    if "prison_products" in selected:
        if interaction is None:
            raise RuntimeError("interaction service is required for prison product refresh")
        selected_prison_goods = _normalize_prison_product_goods(prison_product_goods)
    if selected.intersection(_PROFILE_PANEL_STAGES) and vision is None:
        raise RuntimeError("vision service is required to confirm the main screen")
    recovery_layout = None
    love_catalog = None
    if "profile" in selected and "love_bentos" in selected_profile_sections:
        from .love_bento_pc_actions import load_love_bento_catalog
        love_catalog = load_love_bento_catalog(vision)
    if "profile" in selected and set(selected_profile_sections).intersection({"sparkling_water", "bento_count", "work_meals", "love_bentos"}):
        if vision is None:
            raise RuntimeError("vision service is required for recovery refresh")
        recovery_layout = load_recovery_layout(vision)
    bridge = None
    if selected.intersection({"inventory", "characters"}):
        candidate = getattr(getattr(app, "controller", None), "bridge", None)
        if getattr(candidate, "enabled", False) is True:
            bridge = candidate
    panel_stages = selected.intersection(_PROFILE_PANEL_STAGES)
    direct_characters = "characters" in selected and bridge is not None
    if direct_characters:
        panel_stages.discard("characters")
    character_catalog: Optional[Dict[str, Any]] = None
    if "characters" in panel_stages:
        character_catalog = load_character_catalog(vision=vision)
    prepared_inventory_catalogs: Dict[str, Dict[str, Any]] = {}
    if "inventory" in selected and bridge is None:
        prepared_inventory_catalogs = {
            category: prepare_inventory_catalog(category, vision)
            for category in selected_inventory_categories
        }
    section_updated_at: Dict[str, str] = {}
    profile_section_updated_at: Dict[str, str] = {}
    inventory_category_updated_at: Dict[str, str] = {}
    profile_fatigue_window = None
    empty_cargo_window = None
    result: Dict[str, Any] = {}
    failures: dict[str, StopTaskException] = {}

    def record_failure(part: str, exc: StopTaskException) -> None:
        if exc.success or is_current_task_cancel_requested():
            raise exc
        scope = current_operation_scope()
        if scope is not None:
            scope.checkpoint()
        failures[part] = exc
        logger.warning("[PlayerRefresh] failed=%s error=%s", part, exc)

    def persist(fresh, sections, *, categories=None, fields=None):
        check_cancelled()
        timestamp = _utc_now_iso()
        persistent_data.update(
            file=USER_INFO_FILE, updater=lambda existing: _merge_latest(
                existing, fresh, section_updated_at=sections, updated_at=timestamp,
                inventory_category_updated_at=categories, profile_section_updated_at=fields,
            ),
        )

    def mark_profile_updated(section: str) -> None:
        profile_section_updated_at[section] = _utc_now_iso()

    def record_fatigue_window(window_key: str) -> None:
        nonlocal profile_fatigue_window
        profile_fatigue_window = window_key

    def record_empty_cargo_window(window_key: str) -> None:
        nonlocal empty_cargo_window
        empty_cargo_window = window_key

    def save_recovery_section(section: str, value: dict) -> None:
        check_cancelled()
        if value.get("degraded") or value.get("requires_refresh"):
            raise StopTaskException(f"恢复资源 {section} 未可靠识别，保留原数据。", success=False)
        timestamp = value.get("updated_at") or _utc_now_iso()
        def merge_section(existing):
            merged = copy.deepcopy(existing)
            recovery = merged.get("recovery")
            if not isinstance(recovery, dict):
                recovery = {}
                merged["recovery"] = recovery
            recovery[section] = copy.deepcopy(value)
            if section == "bento_count":
                # Old per-meal identities must never masquerade as a fresh
                # inventory after the new count-only departure observation.
                for kind in ("work_meals", "love_bentos"):
                    if isinstance(recovery.get(kind), dict):
                        recovery[kind]["requires_refresh"] = True
            merged.setdefault("schema_version", 1)
            metadata = merged.setdefault("metadata", {})
            metadata.setdefault("profile_section_updated_at", {})[section] = timestamp
            metadata["updated_at"] = timestamp
            return merged
        persistent_data.update(file=USER_INFO_FILE, updater=merge_section)
        result.setdefault("recovery", {})[section] = copy.deepcopy(value)

    _wait_for_any_marker(
        app,
        ocr,
        markers=_MAIN_PAGE_MARKERS,
        region=_MAIN_PAGE_REGION,
        label="main page before player data refresh",
        vision=vision,
        prefer_main_template=True,
    )

    panel_required = bool(panel_stages)
    if "location" in selected:
        try:
            result["location"] = _read_location(app, ocr)
        except StopTaskException as exc:
            if not panel_required and not direct_characters:
                raise
            record_failure("location", exc)
        else:
            section_updated_at["location"] = _utc_now_iso()
            if panel_required or direct_characters:
                persist(result, section_updated_at)

    if direct_characters:
        try:
            result["characters"] = read_character_snapshot(bridge)
        except StopTaskException as exc:
            if not panel_required and not result:
                raise
            record_failure("characters", exc)
        else:
            section_updated_at["characters"] = _utc_now_iso()
            if panel_required:
                persist(result, section_updated_at)

    current_page = "main"
    main_return_started = False

    def track_page(page: str) -> None:
        nonlocal current_page
        current_page = page

    def resume_profile(part, exc):
        nonlocal current_page
        record_failure(part, exc)
        page, current_page = current_page, "unknown"
        try:
            _restore_profile_after_error(app, vision, page)
        except StopTaskException as navigation:
            raise navigation from exc
        current_page = "profile"

    def read_profile():
        details = [s for s in selected_profile_sections if s in PROFILE_DETAIL_LABELS]
        more_stages = panel_stages - {"profile"}
        status = {}
        try:
            status.update(_read_profile_stage(
                app, ocr, selected_profile_sections, on_updated=mark_profile_updated,
                on_fatigue_window=record_fatigue_window, on_empty_cargo_window=record_empty_cargo_window,
            ))
        except StopTaskException as exc:
            # A failed basic read returns no values, even if it observed one field before failing.
            profile_section_updated_at.clear()
            if not (details or recovery_layout is not None or more_stages):
                raise
            resume_profile("profile.status", exc)
        if details:
            if status and more_stages:
                persist({"status": status}, {}, fields=profile_section_updated_at)
            try:
                status.update(ProfileDetailsReader(app, ocr, vision).read(details))
            except StopTaskException as exc:
                if not (status or recovery_layout is not None or more_stages):
                    raise
                resume_profile("profile.details", exc)
            else:
                for section in details:
                    mark_profile_updated(section)
        if status:
            result["status"] = status
        if recovery_layout is not None:
            if status and more_stages:
                persist({"status": status}, {}, fields=profile_section_updated_at)
            try:
                result["recovery"] = RecoveryReader(app, ocr, vision, recovery_layout, on_page=track_page).read(
                    selected_profile_sections, on_updated=mark_profile_updated,
                    on_result=save_recovery_section, love_catalog=love_catalog,
                )
            except StopTaskException as exc:
                if not (status or result.get("recovery") or more_stages):
                    raise
                resume_profile("profile.recovery", exc)
        if not any(key.startswith("profile.") for key in failures):
            section_updated_at["profile"] = _utc_now_iso()
        if more_stages and profile_section_updated_at:
            persist(result, section_updated_at, fields=profile_section_updated_at)

    def read_inventory():
        nonlocal current_page
        current_page = "inventory"
        _enter_warehouse_page(app, vision)
        category_results = {}
        snapshot = None
        if bridge is not None:
            try:
                snapshot = read_warehouse_snapshot(bridge, selected_inventory_categories)
            except StopTaskException as exc:
                check_cancelled()
                if not _grid_visible(app, vision, "inventory"):
                    raise
                for category in selected_inventory_categories:
                    record_failure(f"inventory.{category}", exc)
        for index, category in enumerate(selected_inventory_categories):
            check_cancelled()
            try:
                if bridge is not None:
                    if snapshot is None:
                        continue
                    current = snapshot
                    # Opening the Depot normally binds the complete item list.
                    # If another tab was restored, only re-read items.
                    if category == "items" and current.get("items") == {"error": "items_tab"}:
                        if not _grid_visible(app, vision, "inventory"):
                            raise StopTaskException("仓库页面已变化，停止读取。", success=False)
                        check_cancelled()
                        _select_inventory_category(app, "items")
                        current = read_warehouse_snapshot(bridge, ("items",))
                    scan = warehouse_category(current, category)
                else:
                    _select_inventory_category(app, category)
                    time.sleep(0.5)
                    scan = _scan_inventory_stage(app, ocr, vision, category=category,
                                                 catalog=prepared_inventory_catalogs[category])
            except StopTaskException as exc:
                check_cancelled()
                if not _grid_visible(app, vision, "inventory"):
                    raise
                record_failure(f"inventory.{category}", exc)
                continue
            category_results[category] = scan
            result["inventory"] = {"schema_version": 2, "categories": category_results}
            if category == "items":
                currencies = _currencies_from_inventory(result["inventory"])
                if currencies:
                    result["currencies"] = currencies
            inventory_category_updated_at[category] = _utc_now_iso()
            if scan.get("scan_complete") is True and index + 1 < len(selected_inventory_categories):
                fresh = {"inventory": {"schema_version": 2, "categories": {category: scan}}}
                fresh["currencies"] = _currencies_from_inventory(fresh["inventory"])
                persist(fresh, {}, categories={category: inventory_category_updated_at[category]})
        check_cancelled()
        app.click(x=_CLICK_BACK[0], y=_CLICK_BACK[1])
        current_page = "unknown"
        _wait_for_profile_panel(app, vision, label="profile panel after warehouse item page")
        current_page = "profile"
        if len(category_results) == len(selected_inventory_categories):
            section_updated_at["inventory"] = _utc_now_iso()
        if category_results and panel_stages.intersection({"characters", "prison_products"}):
            persist(result, section_updated_at, categories=inventory_category_updated_at,
                    fields=profile_section_updated_at)

    def read_characters():
        nonlocal current_page
        current_page = "characters"
        first = enter_character_page(app, vision, character_catalog)
        characters = read_player_characters(app, vision, character_catalog, first_page_image=first)
        check_cancelled()
        app.click(x=_CLICK_BACK[0], y=_CLICK_BACK[1])
        current_page = "unknown"
        _wait_for_profile_panel(app, vision, label="profile panel after character page")
        current_page = "profile"
        result["characters"] = characters
        section_updated_at["characters"] = _utc_now_iso()
        if "prison_products" in selected:
            persist({"characters": characters}, {"characters": section_updated_at["characters"]})

    if panel_required:
        try:
            current_page = "unknown"
            _open_profile_panel(app, vision, interaction)
            current_page = "profile"

            if "profile" in selected:
                read_profile()
            if "inventory" in selected:
                try:
                    read_inventory()
                except StopTaskException as exc:
                    if not panel_stages.intersection({"characters", "prison_products"}):
                        raise
                    resume_profile("inventory", exc)
            if "characters" in panel_stages:
                try:
                    read_characters()
                except StopTaskException as exc:
                    if "prison_products" not in selected:
                        raise
                    resume_profile("characters", exc)

            if "prison_products" in selected:
                current_page = "prison_unknown"
                snapshot = _read_prison_products(app, ocr, vision, interaction, selected_prison_goods)
                if not isinstance(snapshot, dict) or snapshot.get("returned_to_profile") is not True:
                    raise RuntimeError("prison product refresh did not confirm return to profile menu")
                result["prison_products"] = snapshot
                current_page = "profile"
                if snapshot.get("success") is True and snapshot.get("visible_complete") is True:
                    section_updated_at["prison_products"] = _utc_now_iso()

            current_page = "unknown"
            main_return_started = True
            _close_profile_panel_to_main(app, vision)
            current_page = "main"
        except Exception:
            # The final return helper already exhausted its bounded retries.
            # Do not start a second three-click cycle from exception cleanup.
            if not is_current_task_cancel_requested() and not main_return_started:
                _best_effort_return_to_main(app, ocr, current_page, vision)
            raise

    check_cancelled()
    if result:
        persist(result, section_updated_at, categories=inventory_category_updated_at,
                fields=profile_section_updated_at)
    if failures:
        # Keep normal task failure semantics for freight and other consumers.
        # A fresh timestamp exists only for successfully confirmed values.
        report = {name: str(failure) for name, failure in failures.items()}
        error = StopTaskException(
            "用户数据部分读取失败，已保留成功分项。" + "、".join(report),
            success=False, details={"failed_sections": report, "saved_stages": list(section_updated_at),
                                    "saved_profile_sections": list(profile_section_updated_at),
                                    "saved_inventory_categories": list(inventory_category_updated_at)},
        )
        for failure in failures.values():
            attach_evidence(error, evidence_from(failure))
        raise error from next(iter(failures.values()))
    persisted = True

    result["metadata"] = {
        "refreshed_at": _utc_now_iso(),
        "source": _refresh_source(result),
        "executed_stages": list(selected_stages),
        "skipped_stages": [stage for stage in _STAGE_ORDER if stage not in selected],
        "persisted": persisted,
        "section_updated_at": copy.deepcopy(section_updated_at),
    }
    if "profile" in selected:
        result["metadata"].update({
            "executed_profile_sections": list(selected_profile_sections),
            "skipped_profile_sections": [s for s in _PROFILE_SECTION_ORDER if s not in selected_profile_sections],
            "profile_section_updated_at": copy.deepcopy(profile_section_updated_at),
        })
    if profile_fatigue_window is not None:
        result["metadata"]["fatigue_window"] = profile_fatigue_window
    if empty_cargo_window is not None:
        result["metadata"]["cargo_window"] = empty_cargo_window
    if inventory_category_updated_at:
        result["metadata"]["inventory_category_updated_at"] = copy.deepcopy(
            inventory_category_updated_at
        )
    return copy.deepcopy(result)


@action_info(
    name="resonance_pc.player_data_get_latest",
    public=True,
    read_only=True,
    description="Get latest cached Resonance PC player data.",
)
@requires_services(persistent_data="core/persistent_data")
def resonance_pc_player_data_get_latest(
    persistent_data: PersistentDataService | None = None,
) -> Dict[str, Any]:
    if persistent_data is None:
        raise RuntimeError("persistent_data service is required")
    return copy.deepcopy(load_pc_user_info(persistent_data))
