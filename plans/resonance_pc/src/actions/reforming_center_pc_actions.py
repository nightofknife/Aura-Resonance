"""Reforming Center entry and navigation actions for Resonance PC."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.observability.logging.core_logger import logger
from . import _prison_admission_ui as admission_ui
from .station_main_navigation_pc_actions import StationMainNavigationError, open_station_page

class ReformingCenterNavigationError(RuntimeError):
    """Structured failure raised by Reforming Center navigation actions."""

    def __init__(self, code: str, message: str, detail: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.detail = detail or {}

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "detail": self.detail}


_MAIN_MARKER_REGION = (1000, 420, 280, 120)
_PROFILE_MENU_REGION = (500, 540, 200, 180)
_REFORMING_CENTER_OVERVIEW_REGION = (540, 70, 740, 650)
_OVERVIEW_PRISONER_COUNT_REGION = (900, 12, 99, 52)
_PAGE_TITLE_REGION = (0, 0, 520, 100)
_ROSTER_ADMISSION_BUTTON_REGION = (1000, 630, 280, 90)
_ROSTER_PRISONER_COUNT_REGION = (0, 650, 280, 70)
_ADMISSION_AVAILABLE_COUNT_REGION = admission_ui.CARRIED
_ADMISSION_CENTER_COUNT_REGION = admission_ui.RESIDENT
_ONE_CLICK_SELECT_REGION = (820, 650, 240, 70)
_CONFIRM_ADMISSION_REGION = (1030, 650, 250, 70)
_ADMISSION_SUCCESS_REGION = (250, 0, 790, 200)
_ADMISSION_SUCCESS_DISMISS_POINT = (100, 360)
_PLAN_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ROOM_LAYOUT_PATH = "data/meta/reforming_center_rooms_pc.json"
_DEFAULT_ROOM_SEARCH_REGION = (40, 90, 1040, 500)
_DEFAULT_ROOM_DRAG_REGION = (420, 170, 520, 360)
_DEFAULT_ROOM_CLICK_REGION = (250, 140, 730, 420)
_DEFAULT_ROOM_TARGET_TITLE_POINT = (520, 300)

_MAIN_MARKERS = ("访问城市", "访问地区")
_PROFILE_MENU_TARGETS = ("整顿中心",)
_OVERVIEW_PRIMARY_MARKERS = ("事项一览",)
_OVERVIEW_SECONDARY_MARKERS = (
    "稳定度",
    "服从度",
    "安全度",
    "卫生度",
    "整顿宿舍",
    "生产车间",
    "原料车间",
)


def _raise_error(code: str, message: str, detail: Optional[Dict[str, Any]] = None) -> None:
    raise ReformingCenterNavigationError(code=code, message=message, detail=detail)


def _normalize_text(text: Any) -> str:
    return re.sub(
        r"[\s\u3000\|:：,，。.!！?？（）()\[\]【】<>《》'\"`~\-]+",
        "",
        str(text or ""),
    ).lower()


def _coerce_region(region: Sequence[int]) -> Tuple[int, int, int, int]:
    if not isinstance(region, (list, tuple)) or len(region) != 4:
        _raise_error("invalid_region", "region must be [x, y, width, height]", {"region": region})
    return tuple(int(value) for value in region)


def _capture_text_items(
    app: Any,
    ocr: Any,
    region: Sequence[int],
) -> List[Dict[str, Any]]:
    region_tuple = _coerce_region(region)
    capture = app.capture(rect=region_tuple)
    if not bool(getattr(capture, "success", False)):
        _raise_error(
            "capture_failed",
            "failed to capture a Reforming Center navigation region",
            {"region": list(region_tuple)},
        )

    result = ocr.recognize_all(source_image=capture.image)
    items: List[Dict[str, Any]] = []
    for row in getattr(result, "results", []) or []:
        text = str(getattr(row, "text", "") or "").strip()
        center = getattr(row, "center_point", None)
        if not text or not center or len(center) != 2:
            continue
        items.append(
            {
                "text": text,
                "normalized": _normalize_text(text),
                "confidence": float(getattr(row, "confidence", 0.0) or 0.0),
                "center": [
                    int(region_tuple[0] + int(center[0])),
                    int(region_tuple[1] + int(center[1])),
                ],
            }
        )
    items.sort(key=lambda item: float(item.get("confidence") or 0.0), reverse=True)
    return items


def _find_marker(items: Iterable[Dict[str, Any]], markers: Sequence[str]) -> Optional[Dict[str, Any]]:
    normalized_markers = [(_normalize_text(marker), marker) for marker in markers]
    for item in items:
        normalized = str(item.get("normalized") or "")
        for marker_normalized, marker in normalized_markers:
            if marker_normalized and normalized == marker_normalized and item.get("confidence", 0) >= .88:
                hit = dict(item)
                hit["marker"] = marker
                return hit
    return None


def _wait_for_marker(
    app: Any,
    ocr: Any,
    *,
    markers: Sequence[str],
    region: Sequence[int],
    timeout_sec: float,
    interval_sec: float,
    expected_page: str = "",
    expected_selection: Optional[tuple] = None,
) -> Optional[Dict[str, Any]]:
    deadline = time.monotonic() + max(float(timeout_sec), 0.0)
    while True:
        if len(markers) == 1 and markers[0] in admission_ui.LABELS:
            frame = admission_ui.capture(app)
            hit = admission_ui.marker(frame, ocr, markers[0], region)
            if hit and expected_page and not admission_ui.marker(frame, ocr, expected_page, admission_ui.TITLE):
                hit = None
            if hit and expected_selection and not admission_ui.selected(frame, ocr, *expected_selection):
                hit = None
        elif tuple(markers) == _PROFILE_MENU_TARGETS:
            hit = admission_ui.profile_entry(admission_ui.capture(app))
            if hit is not None:
                hit.update(text="整顿中心", marker="整顿中心", source="template")
            else:
                hit = _find_marker(_capture_text_items(app, ocr, region), markers)
        else:
            hit = _find_marker(_capture_text_items(app, ocr, region), markers)
        if hit is not None:
            return hit
        if time.monotonic() >= deadline:
            return None
        time.sleep(max(float(interval_sec), 0.05))


def _click_waited_marker(
    app: Any,
    ocr: Any,
    *,
    markers: Sequence[str],
    region: Sequence[int],
    timeout_sec: float,
    interval_sec: float,
    error_code: str,
    error_message: str,
    expected_page: str,
    expected_selection: Optional[tuple] = None,
) -> Dict[str, Any]:
    hit = _wait_for_marker(
        app,
        ocr,
        markers=markers,
        region=region,
        timeout_sec=timeout_sec,
        interval_sec=interval_sec,
        expected_page=expected_page,
        expected_selection=expected_selection,
    )
    if hit is None:
        _raise_error(
            error_code,
            error_message,
            {"markers": list(markers), "region": list(region)},
        )
    x, y = [int(value) for value in hit["center"]]
    app.click(x=x, y=y)
    return {"clicked": True, "x": x, "y": y, "hit": hit}


def _extract_fraction(items: Sequence[Dict[str, Any]]) -> Optional[Tuple[int, int]]:
    rows = [item for item in items if item.get("confidence", 0) >= .85
            and re.search(r"[\d/＋+−－-]", str(item["text"]))]
    if not rows or max(item["center"][1] for item in rows) - min(item["center"][1] for item in rows) > 12:
        return None
    joined = "".join(str(item["text"]) for item in sorted(rows, key=lambda item: item["center"][0]))
    match = re.fullmatch(r"[^\d/＋+−－-]*(\d+)\s*/\s*(\d+)\s*", joined)
    if not match:
        return None
    current, maximum = map(int, match.groups())
    return (current, maximum) if current <= maximum else None


def _back_from_prisoner_page(app, ocr, page):
    frame = admission_ui.capture(app)
    hit = admission_ui.back(frame)
    if not hit or not admission_ui.marker(frame, ocr, page, admission_ui.TITLE):
        _raise_error("prisoner_page_back_not_confirmed", "返回前未确认页面和返回控件。", {"page": page})
    app.click(x=hit["center"][0], y=hit["center"][1])


def _read_fraction(
    app: Any,
    ocr: Any,
    *,
    region: Sequence[int],
    label: str,
) -> Dict[str, Any]:
    items = _capture_text_items(app, ocr, region)
    fraction = _extract_fraction(items)
    if fraction is None:
        _raise_error(
            "prisoner_count_not_found",
            f"failed to read {label}",
            {
                "label": label,
                "region": list(region),
                "recognized_texts": [str(item.get("text") or "") for item in items],
            },
        )
    current, capacity = fraction
    return {
        "current": current,
        "capacity": capacity,
        "region": list(region),
        "recognized_texts": [str(item.get("text") or "") for item in items],
    }


def _extract_success_count(items: Sequence[Dict[str, Any]]) -> Optional[int]:
    pattern = re.compile(r"成功办理\s*(\d+)\s*名囚犯入狱")
    for item in items:
        match = pattern.search(str(item.get("text") or ""))
        if match:
            return int(match.group(1))
    joined = "".join(
        str(item.get("text") or "")
        for item in sorted(items, key=lambda item: int((item.get("center") or [0, 0])[0]))
    )
    match = pattern.search(joined)
    return int(match.group(1)) if match else None


def _wait_for_success_count(
    app: Any,
    ocr: Any,
    *,
    timeout_sec: float,
    interval_sec: float,
) -> Dict[str, Any]:
    deadline = time.monotonic() + max(float(timeout_sec), 0.0)
    last_texts: List[str] = []
    while True:
        frame = admission_ui.capture(app)
        count = admission_ui.certificate_count(frame, ocr)
        if count is not None:
            return {"found":True, "admitted_count":count, "source":"certificate_header",
                    "recognized_texts":[str(count)]}
        banner = admission_ui.marker(frame, ocr, admission_ui.WRONG_STATION, (245, 260, 790, 178))
        if banner is not None:
            return {"found": False, "reason": "admission_requires_yunxiuqiao",
                    "game_message": admission_ui.WRONG_STATION, "admitted_count": 0}
        items = [{"text": s, "center": [x,y]} for s,x,y,_ in admission_ui.items(
            frame, ocr, _ADMISSION_SUCCESS_REGION)]
        last_texts = [str(item.get("text") or "") for item in items]
        admitted_count = _extract_success_count(items)
        if admitted_count is not None:
            return {
                "found": True,
                "admitted_count": admitted_count,
                "recognized_texts": last_texts,
            }
        if time.monotonic() >= deadline:
            return {
                "found": False,
                "admitted_count": None,
                "recognized_texts": last_texts,
            }
        time.sleep(max(float(interval_sec), 0.05))


def _detect_overview_once(app: Any, ocr: Any) -> Dict[str, Any]:
    frame = admission_ui.capture(app)
    if admission_ui.report_visible(frame):
        return {"found": False, "page": "daily_report", "primary": None, "secondary": None,
                "recognized_texts": []}
    if admission_ui.overview(frame):
        return {"found": True, "primary": {"marker": "事项一览", "source": "template"},
                "secondary": {"marker": "囚犯人数", "source": "template"}, "recognized_texts": []}
    items = _capture_text_items(app, ocr, _REFORMING_CENTER_OVERVIEW_REGION)
    primary = _find_marker(items, _OVERVIEW_PRIMARY_MARKERS)
    secondary = next((item for item in items if item["confidence"] >= .88 and any(
        marker in item["normalized"] for marker in _OVERVIEW_SECONDARY_MARKERS)), None)
    return {
        "found": primary is not None and secondary is not None,
        "primary": primary,
        "secondary": secondary,
        "recognized_texts": [str(item.get("text") or "") for item in items],
    }


def _wait_for_overview(
    app: Any,
    ocr: Any,
    *,
    timeout_sec: float,
    interval_sec: float,
    dismiss_report: bool = False,
) -> Dict[str, Any]:
    deadline = time.monotonic() + max(float(timeout_sec), 0.0)
    last_result: Dict[str, Any] = {
        "found": False,
        "primary": None,
        "secondary": None,
        "recognized_texts": [],
    }
    report_frames = 0
    report_closed = False
    while True:
        last_result = _detect_overview_once(app, ocr)
        if last_result["found"]:
            return last_result
        report_frames = report_frames + 1 if last_result.get("page") == "daily_report" else 0
        if dismiss_report and report_frames >= 2 and not report_closed:
            # The native report uses a full-screen close background.
            app.click(x=100, y=360)
            report_closed = True
        if time.monotonic() >= deadline:
            return last_result
        time.sleep(max(float(interval_sec), 0.05))


@action_info(
    name="resonance_pc.enter_reforming_center",
    public=True,
    read_only=False,
    description="Enter the Reforming Center from the game main screen via the profile menu.",
)
@requires_services(
    app="plans/aura_base/app",
    ocr="plans/aura_base/ocr",
    interaction="plans/aura_base/interaction",
)
def resonance_pc_enter_reforming_center(
    main_timeout_sec: float = 5.0,
    menu_timeout_sec: float = 10.0,
    entry_timeout_sec: float = 20.0,
    interval_sec: float = 0.5,
    after_profile_click_sec: float = 0.8,
    app: Any = None,
    ocr: Any = None,
    interaction: Any = None,
) -> Dict[str, Any]:
    if app is None or ocr is None:
        _raise_error("missing_service", "app/ocr services are required")

    initial_overview = _detect_overview_once(app, ocr)
    if initial_overview.get("page") == "daily_report":
        initial_overview = _wait_for_overview(app, ocr, timeout_sec=entry_timeout_sec,
                                              interval_sec=interval_sec, dismiss_report=True)
        if not initial_overview["found"]:
            _raise_error("daily_report_close_unconfirmed", "关闭整顿中心日报后未确认总览。")
    if initial_overview["found"]:
        return {
            "success": True,
            "status": "already_there",
            "page_state": "reforming_center_overview",
            "overview": initial_overview,
        }

    main_hit = _wait_for_marker(
        app,
        ocr,
        markers=_MAIN_MARKERS,
        region=_MAIN_MARKER_REGION,
        timeout_sec=main_timeout_sec,
        interval_sec=interval_sec,
    )
    if main_hit is None:
        _raise_error(
            "main_screen_not_ready",
            "failed to confirm the game main screen before opening the profile menu",
            {"markers": list(_MAIN_MARKERS), "region": list(_MAIN_MARKER_REGION)},
        )

    try:
        opened = open_station_page("个人资料", app=app, interaction=interaction, check_start=True)
    except StationMainNavigationError as exc:
        _raise_error("profile_menu_target_not_found", "未能确认个人资料已打开。", exc.detail)

    menu_hit = _wait_for_marker(
        app,
        ocr,
        markers=_PROFILE_MENU_TARGETS,
        region=_PROFILE_MENU_REGION,
        timeout_sec=menu_timeout_sec,
        interval_sec=interval_sec,
    )
    if menu_hit is None:
        _raise_error(
            "profile_menu_target_not_found",
            "profile menu opened but 整顿中心 could not be located",
            {"markers": list(_PROFILE_MENU_TARGETS), "region": list(_PROFILE_MENU_REGION)},
        )

    menu_x, menu_y = [int(value) for value in menu_hit["center"]]
    app.click(x=menu_x, y=menu_y)
    logger.info(
        "[ReformingCenterEntry] profile_clicks=%s target=(%s,%s) text=%s",
        opened["clicks"],
        menu_x,
        menu_y,
        menu_hit.get("text"),
    )

    overview = _wait_for_overview(
        app,
        ocr,
        timeout_sec=entry_timeout_sec,
        interval_sec=interval_sec,
        dismiss_report=True,
    )
    if not overview["found"]:
        _raise_error(
            "reforming_center_overview_not_ready",
            "clicked 整顿中心 but the overview screen was not confirmed",
            {
                "primary_markers": list(_OVERVIEW_PRIMARY_MARKERS),
                "secondary_markers": list(_OVERVIEW_SECONDARY_MARKERS),
                "region": list(_REFORMING_CENTER_OVERVIEW_REGION),
                "recognized_texts": overview.get("recognized_texts", []),
            },
        )

    return {
        "success": True,
        "status": "entered",
        "page_state": "reforming_center_overview",
        "main_marker": main_hit,
        "menu_target": menu_hit,
        "overview": overview,
    }


@action_info(
    name="resonance_pc.admit_all_available_prisoners",
    public=True,
    read_only=False,
    description="Admit all available prisoners up to the Reforming Center capacity and return to its overview.",
)
@requires_services(
    app="plans/aura_base/app",
    ocr="plans/aura_base/ocr",
)
def resonance_pc_admit_all_available_prisoners(
    page_timeout_sec: float = 15.0,
    success_timeout_sec: float = 20.0,
    interval_sec: float = 0.5,
    after_click_sec: float = 0.5,
    app: Any = None,
    ocr: Any = None,
) -> Dict[str, Any]:
    if app is None or ocr is None:
        _raise_error("missing_service", "app/ocr services are required")

    overview = _detect_overview_once(app, ocr)
    if not overview["found"]:
        _raise_error(
            "reforming_center_overview_required",
            "prisoner admission must start from the Reforming Center overview",
            {"overview": overview},
        )

    initial = _read_fraction(
        app,
        ocr,
        region=_OVERVIEW_PRISONER_COUNT_REGION,
        label="overview prisoner count",
    )
    initial_count = int(initial["current"])
    capacity = int(initial["capacity"])
    if initial_count >= capacity:
        return {
            "success": True,
            "status": "already_full",
            "page_state": "reforming_center_overview",
            "initial_count": initial_count,
            "final_count": initial_count,
            "capacity": capacity,
            "admitted_count": 0,
        }

    counter = admission_ui.roster_entry(admission_ui.capture(app))
    if counter is None:
        _raise_error("prisoner_counter_not_confirmed", "未确认整顿中心的囚犯人数入口。")
    entry_x, entry_y = counter["center"]
    app.click(x=entry_x, y=entry_y)
    roster_hit = _wait_for_marker(
        app,
        ocr,
        markers=("囚犯名册",),
        region=_PAGE_TITLE_REGION,
        timeout_sec=page_timeout_sec,
        interval_sec=interval_sec,
    )
    if roster_hit is None:
        _raise_error(
            "prisoner_roster_not_ready",
            "clicked the overview prisoner counter but 囚犯名册 was not confirmed",
            {"region": list(_PAGE_TITLE_REGION)},
        )

    admission_button = _click_waited_marker(
        app,
        ocr,
        markers=("办理囚犯入住",),
        region=_ROSTER_ADMISSION_BUTTON_REGION,
        timeout_sec=page_timeout_sec,
        interval_sec=interval_sec,
        error_code="admission_button_not_found",
        error_message="failed to locate 办理囚犯入住 on the prisoner roster",
        expected_page="囚犯名册",
    )
    admission_hit = _wait_for_marker(
        app,
        ocr,
        markers=("办理入住",),
        region=_PAGE_TITLE_REGION,
        timeout_sec=page_timeout_sec,
        interval_sec=interval_sec,
    )
    if admission_hit is None:
        _raise_error(
            "admission_page_not_ready",
            "clicked 办理囚犯入住 but the admission page was not confirmed",
            {"region": list(_PAGE_TITLE_REGION)},
        )

    available = _read_fraction(
        app,
        ocr,
        region=_ADMISSION_AVAILABLE_COUNT_REGION,
        label="unprocessed prisoner count",
    )
    center_count = _read_fraction(
        app,
        ocr,
        region=_ADMISSION_CENTER_COUNT_REGION,
        label="admission page Reforming Center count",
    )
    if int(center_count["current"]) != initial_count or int(center_count["capacity"]) != capacity:
        _raise_error(
            "admission_count_mismatch",
            "admission page prisoner count did not match the overview",
            {"overview": initial, "admission_page": center_count},
        )

    expected_admissions = min(
        max(capacity - initial_count, 0),
        max(int(available["current"]), 0),
    )
    if expected_admissions <= 0:
        _back_from_prisoner_page(app, ocr, "办理入住")
        if _wait_for_marker(
            app,
            ocr,
            markers=("囚犯名册",),
            region=_PAGE_TITLE_REGION,
            timeout_sec=page_timeout_sec,
            interval_sec=interval_sec,
        ) is None:
            _raise_error("prisoner_roster_not_ready", "failed to return to 囚犯名册")
        _back_from_prisoner_page(app, ocr, "囚犯名册")
        final_overview = _wait_for_overview(
            app,
            ocr,
            timeout_sec=page_timeout_sec,
            interval_sec=interval_sec,
        )
        if not final_overview["found"]:
            _raise_error("reforming_center_overview_not_ready", "failed to return to the Reforming Center overview")
        return {
            "success": True,
            "status": "no_available_prisoners",
            "page_state": "reforming_center_overview",
            "initial_count": initial_count,
            "final_count": initial_count,
            "capacity": capacity,
            "available_count": int(available["current"]),
            "admitted_count": 0,
        }

    select_all = _click_waited_marker(
        app,
        ocr,
        markers=("一键全选",),
        region=_ONE_CLICK_SELECT_REGION,
        timeout_sec=page_timeout_sec,
        interval_sec=interval_sec,
        error_code="select_all_button_not_found",
        error_message="failed to locate the safe 一键全选 admission button",
        expected_page="办理入住",
    )
    time.sleep(max(float(after_click_sec), 0.0))
    confirm = _click_waited_marker(
        app,
        ocr,
        markers=("确认办理",),
        region=_CONFIRM_ADMISSION_REGION,
        timeout_sec=page_timeout_sec,
        interval_sec=interval_sec,
        error_code="confirm_admission_button_not_found",
        error_message="failed to locate 确认办理 after selecting prisoners",
        expected_page="办理入住",
        expected_selection=(int(available["current"]), int(available["capacity"]), initial_count,
                            capacity, expected_admissions),
    )

    result = resonance_pc_confirm_prison_admission_receipt(
        initial_count, capacity, int(available["current"]), expected_admissions,
        page_timeout_sec=page_timeout_sec, success_timeout_sec=success_timeout_sec,
        interval_sec=interval_sec, app=app, ocr=ocr)
    result.update(entry_click={"x":entry_x, "y":entry_y}, admission_button=admission_button,
                  select_all=select_all, confirm=confirm)
    return result


def _wait_resident_count(app, ocr, region, expected, capacity, label, timeout_sec, interval_sec):
    deadline = time.monotonic() + max(float(timeout_sec), 0.)
    last = None
    while True:
        rows = _capture_text_items(app, ocr, region)
        last = _extract_fraction(rows)
        if last == (expected, capacity):
            return {"current":expected, "capacity":capacity, "region":list(region),
                    "recognized_texts":[item["text"] for item in rows]}
        if time.monotonic() >= deadline:
            _raise_error("admission_result_count_mismatch", "入住后人数与证书及原容量未能核对。",
                         {"readout":label, "expected":[expected,capacity], "observed":last})
        time.sleep(max(float(interval_sec), .05))


@action_info(name="resonance_pc.confirm_prison_admission_receipt", public=True, read_only=False,
             description="从已显示的入住证书核对人数并关闭，复读名册和总览；只执行收尾导航。")
@requires_services(app="plans/aura_base/app", ocr="plans/aura_base/ocr")
def resonance_pc_confirm_prison_admission_receipt(initial_count: int, capacity: int, available_count: int,
                                                 expected_admissions: int, page_timeout_sec: float = 15.,
                                                 success_timeout_sec: float = 20., interval_sec: float = .5,
                                                 app: Any = None, ocr: Any = None) -> Dict[str, Any]:
    counts = (initial_count, capacity, available_count, expected_admissions)
    if not all(type(n) is int and n >= 0 for n in counts) or not (
            expected_admissions > 0 and initial_count + expected_admissions <= capacity
            and expected_admissions <= available_count):
        _raise_error("invalid_admission_receipt_baseline", "入住收尾需要办理前人数、容量及本次预期人数。")
    success = _wait_for_success_count(
        app,
        ocr,
        timeout_sec=success_timeout_sec,
        interval_sec=interval_sec,
    )
    if success.get("reason") == "admission_requires_yunxiuqiao":
        frame = admission_ui.capture(app)
        final_count = None
        page_state = "unknown"
        if admission_ui.marker(frame, ocr, "办理入住", admission_ui.TITLE):
            page_state = "prisoner_admission"
            visible = admission_ui.projection(admission_ui.items(frame, ocr, admission_ui.RESIDENT), "+")
            if visible and visible[2] == capacity:
                final_count = visible[0]
        return {"success": False, "status": "blocked", "reason": success["reason"],
                "game_message": success["game_message"], "page_state": page_state,
                "initial_count": initial_count, "final_count": final_count, "capacity": capacity,
                "available_count": available_count, "expected_admissions": expected_admissions,
                "admitted_count": 0}
    if not success["found"]:
        _raise_error(
            "admission_success_not_confirmed",
            "确认办理 was clicked but the success document was not confirmed",
            {
                "expected_admissions": expected_admissions,
                "recognized_texts": success.get("recognized_texts", []),
            },
        )

    admitted_count = int(success["admitted_count"])
    if admitted_count != expected_admissions:
        _raise_error("unexpected_admission_count", "入住证书人数与本次办理人数不符，保留证书页面。",
                     {"expected_admissions": expected_admissions, "admitted_count": admitted_count})
    app.click(x=_ADMISSION_SUCCESS_DISMISS_POINT[0], y=_ADMISSION_SUCCESS_DISMISS_POINT[1])
    if _wait_for_marker(
        app,
        ocr,
        markers=("囚犯名册",),
        region=_PAGE_TITLE_REGION,
        timeout_sec=page_timeout_sec,
        interval_sec=interval_sec,
    ) is None:
        _raise_error(
            "prisoner_roster_not_ready",
            "dismissed the success document but 囚犯名册 was not confirmed",
        )

    roster_count = _wait_resident_count(app, ocr, _ROSTER_PRISONER_COUNT_REGION, initial_count+admitted_count,
                                        capacity, "post-admission roster", page_timeout_sec, interval_sec)
    _back_from_prisoner_page(app, ocr, "囚犯名册")
    final_overview = _wait_for_overview(
        app,
        ocr,
        timeout_sec=page_timeout_sec,
        interval_sec=interval_sec,
    )
    if not final_overview["found"]:
        _raise_error(
            "reforming_center_overview_not_ready",
            "clicked roster back but the Reforming Center overview was not confirmed",
        )

    final = _wait_resident_count(app, ocr, _OVERVIEW_PRISONER_COUNT_REGION, initial_count+admitted_count,
                                 capacity, "post-admission overview", page_timeout_sec, interval_sec)
    final_count = int(final["current"])
    logger.info(
        "[ReformingCenterAdmission] initial=%s capacity=%s available=%s admitted=%s final=%s",
        initial_count,
        capacity,
        available_count,
        admitted_count,
        final_count,
    )
    return {
        "success": True,
        "status": "admitted",
        "page_state": "reforming_center_overview",
        "page_after": "reforming_center_overview",
        "returned_to_overview": True,
        "initial_count": initial_count,
        "final_count": final_count,
        "capacity": capacity,
        "available_count": available_count,
        "expected_admissions": expected_admissions,
        "admitted_count": admitted_count,
        "roster_count": roster_count,
        "roster_count_matches": True,
        "final_overview_count": final,
        "success_document": success,
    }


def _resolve_plan_data_path(path: str) -> Path:
    raw_path = str(path or "").strip()
    if not raw_path:
        _raise_error("invalid_room_layout_path", "room layout path must not be empty")
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = _PLAN_ROOT / candidate
    return candidate.resolve()


def _load_reforming_center_room_layout(path: str = _DEFAULT_ROOM_LAYOUT_PATH) -> Dict[str, Dict[str, Any]]:
    layout_path = _resolve_plan_data_path(path)
    if not layout_path.is_file():
        _raise_error(
            "room_layout_not_found",
            "Reforming Center room layout file was not found",
            {"path": str(layout_path)},
        )
    try:
        payload = json.loads(layout_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _raise_error(
            "room_layout_invalid",
            "failed to read Reforming Center room layout",
            {"path": str(layout_path), "error": str(exc)},
        )

    raw_rooms = payload.get("rooms") if isinstance(payload, dict) else None
    if not isinstance(raw_rooms, dict) or not raw_rooms:
        _raise_error(
            "room_layout_invalid",
            "Reforming Center room layout must contain a non-empty rooms mapping",
            {"path": str(layout_path)},
        )

    rooms: Dict[str, Dict[str, Any]] = {}
    for raw_key, raw_room in raw_rooms.items():
        key = str(raw_key or "").strip()
        if not key or not isinstance(raw_room, dict):
            _raise_error(
                "room_layout_invalid",
                "each Reforming Center room must be an object with a non-empty key",
                {"path": str(layout_path), "room_key": raw_key},
            )
        display_name = str(raw_room.get("display_name") or key).strip()
        aliases = [display_name, key, *(raw_room.get("aliases") or [])]
        map_point = raw_room.get("map_point")
        click_offset = raw_room.get("click_offset", [120, 55])
        if not isinstance(map_point, list) or len(map_point) != 2:
            _raise_error(
                "room_layout_invalid",
                "room map_point must be [x, y]",
                {"path": str(layout_path), "room_key": key, "map_point": map_point},
            )
        if not isinstance(click_offset, list) or len(click_offset) != 2:
            _raise_error(
                "room_layout_invalid",
                "room click_offset must be [x, y]",
                {"path": str(layout_path), "room_key": key, "click_offset": click_offset},
            )
        rooms[key] = {
            **raw_room,
            "key": key,
            "display_name": display_name,
            "aliases": [str(alias).strip() for alias in aliases if str(alias).strip()],
            "map_point": [int(map_point[0]), int(map_point[1])],
            "click_offset": [int(click_offset[0]), int(click_offset[1])],
        }
    return rooms


def _build_room_alias_lookup(rooms: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    lookup: Dict[str, str] = {}
    for room_key, room in rooms.items():
        for alias in room.get("aliases", []):
            normalized = _normalize_text(alias)
            if normalized:
                lookup[normalized] = room_key
    return lookup


def _resolve_room_key(
    room_name: str,
    rooms: Dict[str, Dict[str, Any]],
    alias_lookup: Dict[str, str],
) -> str:
    normalized = _normalize_text(room_name)
    if normalized in alias_lookup:
        return alias_lookup[normalized]
    _raise_error(
        "unknown_reforming_center_room",
        f"unknown Reforming Center room: {room_name}",
        {
            "room_name": room_name,
            "available_rooms": [room["display_name"] for room in rooms.values()],
        },
    )
    return ""


def _resolve_room_key_from_ocr(normalized_text: str, alias_lookup: Dict[str, str]) -> Optional[str]:
    if not normalized_text:
        return None
    if normalized_text in alias_lookup:
        return alias_lookup[normalized_text]
    for alias in sorted(alias_lookup, key=len, reverse=True):
        if alias and alias in normalized_text:
            return alias_lookup[alias]
    return None


def _find_room_hit(
    items: Sequence[Dict[str, Any]],
    room_key: str,
    alias_lookup: Dict[str, str],
) -> Optional[Dict[str, Any]]:
    matches: List[Dict[str, Any]] = []
    for item in items:
        resolved = _resolve_room_key_from_ocr(str(item.get("normalized") or ""), alias_lookup)
        if resolved == room_key:
            matches.append(dict(item))
    if not matches:
        return None
    matches.sort(key=lambda item: float(item.get("confidence") or 0.0), reverse=True)
    return matches[0]


def _build_room_anchor_points(
    items: Sequence[Dict[str, Any]],
    rooms: Dict[str, Dict[str, Any]],
    alias_lookup: Dict[str, str],
) -> List[Dict[str, Any]]:
    best_by_room: Dict[str, Dict[str, Any]] = {}
    for item in items:
        room_key = _resolve_room_key_from_ocr(str(item.get("normalized") or ""), alias_lookup)
        if room_key is None:
            continue
        current = best_by_room.get(room_key)
        if current is not None and float(current["confidence"]) >= float(item.get("confidence") or 0.0):
            continue
        room = rooms[room_key]
        best_by_room[room_key] = {
            "room_key": room_key,
            "text": str(item.get("text") or ""),
            "confidence": float(item.get("confidence") or 0.0),
            "screen_point": [int(item["center"][0]), int(item["center"][1])],
            "map_point": [int(room["map_point"][0]), int(room["map_point"][1])],
        }
    return list(best_by_room.values())


def _median_int(values: Sequence[int]) -> int:
    ordered = sorted(int(value) for value in values)
    if not ordered:
        return 0
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return int(round((ordered[middle - 1] + ordered[middle]) / 2))


def _estimate_room_translation(anchors: Sequence[Dict[str, Any]]) -> Tuple[int, int]:
    if not anchors:
        _raise_error("room_anchor_not_found", "no known Reforming Center room anchors were recognized")
    return (
        _median_int(
            [
                int(anchor["screen_point"][0]) - int(anchor["map_point"][0])
                for anchor in anchors
            ]
        ),
        _median_int(
            [
                int(anchor["screen_point"][1]) - int(anchor["map_point"][1])
                for anchor in anchors
            ]
        ),
    )


def _validate_room_region(
    value: Optional[Sequence[int]],
    fallback: Sequence[int],
    *,
    label: str,
    window_size: Tuple[int, int],
) -> Tuple[int, int, int, int]:
    region = _coerce_region(value if value is not None else fallback)
    x, y, width, height = region
    window_width, window_height = [int(component) for component in window_size]
    if x < 0 or y < 0 or width <= 0 or height <= 0:
        _raise_error(
            "invalid_room_navigation_region",
            f"{label} must have non-negative origin and positive size",
            {label: list(region), "window_size": list(window_size)},
        )
    if x + width > window_width or y + height > window_height:
        _raise_error(
            "invalid_room_navigation_region",
            f"{label} must stay inside the game client area",
            {label: list(region), "window_size": list(window_size)},
        )
    return region


def _point_in_region(
    point: Sequence[int],
    region: Sequence[int],
    *,
    margin: int = 0,
) -> bool:
    x, y = int(point[0]), int(point[1])
    left, top, width, height = [int(value) for value in region]
    inset = max(int(margin), 0)
    return (
        left + inset <= x <= left + width - inset
        and top + inset <= y <= top + height - inset
    )


def _plan_room_drag(
    *,
    predicted_target_title: Sequence[int],
    desired_target_title: Sequence[int],
    drag_region: Sequence[int],
    padding: int = 20,
) -> Dict[str, Any]:
    left, top, width, height = [int(value) for value in drag_region]
    inset = max(int(padding), 0)
    max_dx = max(width - inset * 2, 1)
    max_dy = max(height - inset * 2, 1)
    requested_dx = int(desired_target_title[0]) - int(predicted_target_title[0])
    requested_dy = int(desired_target_title[1]) - int(predicted_target_title[1])
    applied_dx = max(-max_dx, min(max_dx, requested_dx))
    applied_dy = max(-max_dy, min(max_dy, requested_dy))
    if applied_dx == 0 and applied_dy == 0:
        _raise_error(
            "room_drag_not_plannable",
            "target room is not click-ready but no corrective drag could be planned",
            {
                "predicted_target_title": list(predicted_target_title),
                "desired_target_title": list(desired_target_title),
                "drag_region": list(drag_region),
            },
        )

    center_x = left + width // 2
    center_y = top + height // 2
    start = [
        int(round(center_x - applied_dx / 2.0)),
        int(round(center_y - applied_dy / 2.0)),
    ]
    end = [
        int(round(center_x + applied_dx / 2.0)),
        int(round(center_y + applied_dy / 2.0)),
    ]
    if not _point_in_region(start, drag_region, margin=inset) or not _point_in_region(
        end,
        drag_region,
        margin=inset,
    ):
        _raise_error(
            "room_drag_outside_safe_region",
            "planned room-navigation drag escaped the configured safe region",
            {"start": start, "end": end, "drag_region": list(drag_region)},
        )
    return {
        "start": start,
        "end": end,
        "requested_delta": [requested_dx, requested_dy],
        "applied_delta": [applied_dx, applied_dy],
        "drag_region": list(drag_region),
    }


def _perform_room_drag(
    app: Any,
    *,
    start: Sequence[int],
    end: Sequence[int],
    duration_sec: float,
    hold_sec: float,
) -> None:
    app.move_to(x=int(start[0]), y=int(start[1]), duration=0.1)
    app.drag(
        start_x=int(start[0]),
        start_y=int(start[1]),
        end_x=int(end[0]),
        end_y=int(end[1]),
        duration=max(float(duration_sec), 0.05),
        hold_before_release_sec=max(float(hold_sec), 0.0),
    )
