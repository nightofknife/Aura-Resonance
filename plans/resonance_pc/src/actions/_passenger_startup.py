"""Observe the passenger configuration and occupancy before freight planning."""

from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
import re
import unicodedata

import cv2
import numpy as np

from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope
from packages.aura_core.utils.task_errors import recognition_failure
from packages.resonance_shared.passenger_parameters import SCORE_NAMES
from ....aura_base.src.services.interaction_service import InteractionError
from ....aura_base.src.services.observation_service import CaptureError, Observation, ObservationService
from ._depart_button_vision import DepartButtonError, wait_depart_button
from ._navigation_templates import NavigationTemplateProfile
from .passenger_pc_actions import PassengerPcError, _check_cancelled, _click_blank_and_confirm_main, _wait_main_stable
from .station_main_navigation_pc_actions import StationMainNavigationError, _Destination, open_station_page


_PLAN_ROOT = Path(__file__).resolve().parents[2]
_STARTUP_TEMPLATES = "templates/passenger/startup"
_SCORE_FIELDS = {
    "comfort": "舒适度",
    "foodScores": "美味",
    "petScores": "宠物",
    "plantScores": "绿植",
    "playScores": "娱乐",
    "fishScores": "水族",
    "medicalScores": "医疗",
}
_PANEL_FIELDS = {"transport_level": "客运等级", **_SCORE_FIELDS, "cleanliness_bps": "清洁度",
                 "flyers": "传单余额和上限"}
_PAGE_TIMEOUT = 6.0
_PANEL_TIMEOUT = 12.0


@lru_cache(maxsize=1)
def _startup_regions():
    path = _PLAN_ROOT / "data/meta/location_pc.json"
    return {key: tuple(value) for key, value in json.loads(path.read_text(encoding="utf-8"))["passenger_ui"]["startup"].items()}


def _profile(name: str, threshold: float, *, mask: bool = False) -> NavigationTemplateProfile:
    base = f"{_STARTUP_TEMPLATES}/{name}"
    return NavigationTemplateProfile(f"{base}.png", _startup_regions()[name], threshold,
                                     mask=f"{base}.mask.png" if mask else None)


def _match(observer, frame, scope, profile):
    return observer.match_template(frame, _PLAN_ROOT / profile.path, scope=scope, roi=profile.roi,
                                   mask=_PLAN_ROOT / profile.mask if profile.mask else None,
                                   **profile.match_kwargs())


def _entry_availability(observer, parent, entry):
    scope = parent.child(2.0)
    template = observer.vision.load_template_image(_PLAN_ROOT / entry.path)
    mask = observer.vision.load_template_image(_PLAN_ROOT / entry.mask)
    height, width = template.shape[:2]
    glyph = (cv2.cvtColor(template, cv2.COLOR_RGB2GRAY) >= 200) & (mask > 0)

    def observe():
        frame = observer.capture_regions((entry.roi,), scope=scope)
        hit = _match(observer, frame, scope, entry)
        if hit.state != "present" or hit.client_center is None:
            return Observation("unknown", frame.id, reason=hit.reason or "passenger_entry_not_matched")
        x, y = hit.client_center
        image = frame.crop((x - width // 2, y - height // 2, width, height)).rgb_image()
        level = np.median(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)[glyph])
        if level >= 200:
            return Observation("present", frame.id, "enabled", "enabled", hit.client_center)
        if level <= 160:
            return Observation("present", frame.id, "disabled", "disabled", hit.client_center)
        return Observation("unknown", frame.id, reason="passenger_entry_brightness_ambiguous")

    return observer.wait(observe, lambda hit: True, scope=scope,
                         stable_scans=2, center_tolerance=3, interval=0.15)


def _deferred(app, vision, parent, reason, detail=None):
    try:
        main = wait_depart_button(app=app, vision=vision, check_cancelled=parent.checkpoint, timeout_sec=2.0)
    except DepartButtonError as exc:
        main = exc.to_dict()
    if not main.get("confirmed"):
        raise PassengerPcError("passenger_startup_main_not_restored", "客运识别后未确认返回站场主界面",
                               {"reason": reason, "detail": detail, "main": main})
    return {"page_state": "city_main", "deferred_reason": reason, "detail": detail}


def _template_detail(profile, label, *, reason, timeout_sec, **detail):
    return {**detail, **recognition_failure("识别客运启动信息", label, "template", "timeout",
                                           template=profile.path, reason=reason, timeout_sec=timeout_sec)}


def _wait_control(observer, parent, profiles, label):
    scope = parent.child(_PAGE_TIMEOUT)
    control = profiles[-1]

    def observe():
        frame = observer.capture_regions(tuple(profile.roi for profile in profiles), scope=scope)
        for profile in profiles:
            match = _match(observer, frame, scope, profile)
            if match.state != "present":
                return Observation(match.state, frame.id, reason=match.reason or f"未确认 {profile.path}")
        return match

    result = observer.wait(observe, lambda hit: hit.state == "present", scope=scope,
                           stable_scans=2, center_tolerance=3, interval=0.15)
    if not result.matched:
        raise PassengerPcError("passenger_startup_template_unconfirmed", f"未确认{label}",
                               _template_detail(control, label, reason=result.observation.reason,
                                                timeout_sec=_PAGE_TIMEOUT))
    return result.observation


def _read_number(ocr, frame, scope, name, region):
    scope.checkpoint()
    image = cv2.resize(frame.crop(region).rgb_image(), None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    try:
        result = ocr.recognize_text(image, recognition_only=True, use_textline_orientation=False)
        raw = unicodedata.normalize("NFKC", str(result.text or ""))
        confidence = float(result.confidence)
    except Exception as exc:
        scope.checkpoint()
        return None, {"region": list(region), "error": str(exc)}
    scope.checkpoint()
    evidence = {"region": list(region), "text": raw,
                "confidence": confidence if math.isfinite(confidence) else None}
    if (not result.found or (result.debug_info or {}).get("error") or not math.isfinite(confidence)
            or confidence < 0.70):
        return None, evidence
    value = "".join(raw.split())
    if name in {"seat_capacity", "flyers"}:
        match = re.fullmatch(r"([0-9]{1,6})/([0-9]{1,6})", value)
        if match:
            current, total = map(int, match.groups())
            if current <= total and (total > 0 or name == "seat_capacity"):
                return (current, total), evidence
        return None, evidence
    if name == "cleanliness_bps":
        match = re.fullmatch(r"([0-9]{1,3})%", value)
        percent = int(match[1]) if match else None
        return (percent * 100 if percent is not None and percent <= 100 else None), evidence
    if name == "transport_level":
        match = re.fullmatch(r"(?:LV\.?)?([0-9]{1,3})", value.upper())
        level = int(match[1]) if match else None
        return (level if level is not None and 1 <= level <= 100 else None), evidence
    if re.fullmatch(r"[0-9]{1,9}|[0-9]{1,3}(?:,[0-9]{3}){1,2}", value):
        return int(value.replace(",", "")), evidence
    return None, evidence


def _read_panel(observer, ocr, parent, score):
    scope = parent.child(_PANEL_TIMEOUT)
    regions = _startup_regions()
    fields = (*_PANEL_FIELDS, "advertising_tickets")
    capture_regions = (score.roi, *(regions[name] for name in fields))
    values = {}
    evidence = {}
    previous = None
    target = None

    def observe():
        nonlocal previous, target
        try:
            frame = observer.capture_regions(capture_regions, scope=scope)
        except CaptureError as exc:
            previous = None
            return Observation("unknown", reason=exc.reason)
        marker = _match(observer, frame, scope, score)
        if marker.state != "present":
            previous = None
            return marker
        if target != frame.target_identity:
            values.clear()
            previous = None
            target = frame.target_identity
        # Prioritize the balance while the panel and OCR first become available.
        balance, evidence["flyers"] = _read_number(ocr, frame, scope, "flyers", regions["flyers"])
        if balance is not None and previous is not None and previous[0] == balance and previous[1] != frame.id:
            values["flyers"] = balance
        elif balance is None or (previous is not None and previous[0] != balance):
            values.pop("flyers", None)
        previous = (balance, frame.id) if balance is not None else None
        for name in fields:
            if name == "flyers" or name in values:
                continue
            value, evidence[name] = _read_number(ocr, frame, scope, name, regions[name])
            if value is not None:
                values[name] = value
        return Observation("present", frame.id, all(name in values for name in _PANEL_FIELDS))

    outcome = observer.wait(observe, lambda hit: hit.value is True, scope=scope, interval=0.15)
    missing = {name: evidence.get(name, {"region": list(regions[name])})
               for name in _PANEL_FIELDS if name not in values}
    if not outcome.matched and not missing:
        # The last OCR scan reached the timeout before the observation completed.
        missing["flyers"] = evidence.get("flyers", {"region": list(regions["flyers"])})
    snapshot = {name: values[name] for name in ("transport_level", "cleanliness_bps", "advertising_tickets")
                if name in values}
    snapshot["scores"] = {name: values[name] for name in SCORE_NAMES if name in values}
    if "flyers" in values and "flyers" not in missing:
        snapshot["flyers_remaining"], snapshot["flyer_capacity"] = values["flyers"]
    return snapshot, missing


def _read_seat_capacity(observer, ocr, parent, notes, marker):
    scope = parent.child(_PAGE_TIMEOUT)
    region = _startup_regions()["seat_capacity"]
    evidence = {"region": list(region)}
    last_marker = marker

    def observe():
        nonlocal evidence, last_marker
        frame = observer.capture_regions((notes.roi, marker.roi, region), scope=scope)
        for profile in (notes, marker):
            match = _match(observer, frame, scope, profile)
            if match.state != "present":
                last_marker = profile
                return Observation(match.state, frame.id, reason=match.reason or f"未确认 {profile.path}")
        value, evidence = _read_number(ocr, frame, scope, "seat_capacity", region)
        if value is None:
            return Observation("absent", frame.id, reason="客舱容量读数未确认")
        return Observation("present", frame.id, value, semantic_key=(frame.target_identity, value))

    outcome = observer.wait(observe, lambda hit: hit.state == "present", scope=scope,
                            stable_scans=2, interval=0.15)
    if not outcome.matched:
        raise PassengerPcError(
            "passenger_startup_capacity_unreadable", "未确认客舱已占座位和总座位",
            {"observation": evidence, **recognition_failure(
                "识别客运启动信息", "客舱已占座位和总座位", "text", "timeout", timeout_sec=_PAGE_TIMEOUT,
                template=last_marker.path, reason=outcome.observation.reason,
            )},
        )
    return outcome.value


def _return_to_main(app, vision, observer, parent, score, notes, back):
    try:
        main = _wait_main_stable(app, vision, timeout_sec=0.7)
    except PassengerPcError:
        main = {}
    if main.get("confirmed"):
        return

    scope = parent.child(_PAGE_TIMEOUT)

    def observe():
        frame = observer.capture_regions((score.roi, notes.roi, back.roi), scope=scope)
        note_match = _match(observer, frame, scope, notes)
        if note_match.state == "present":
            back_match = _match(observer, frame, scope, back)
            if back_match.state == "present":
                return Observation("present", frame.id, "passenger_list", "passenger_list", back_match.client_center)
            return back_match
        score_match = _match(observer, frame, scope, score)
        if note_match.state == "absent" and score_match.state == "present":
            return Observation("present", frame.id, "management", "management")
        return Observation("unknown", frame.id, reason="未确认乘客列表或客运管理界面")

    outcome = observer.wait(observe, lambda hit: hit.state == "present", scope=scope,
                            stable_scans=2, center_tolerance=3, interval=0.15)
    if not outcome.matched:
        raise PassengerPcError("passenger_startup_return_unconfirmed", "无法确认客运识别后的返回入口",
                               _template_detail(back, "乘客列表返回", reason=outcome.observation.reason,
                                                timeout_sec=_PAGE_TIMEOUT))
    if outcome.value == "passenger_list":
        scope.checkpoint()
        x, y = outcome.observation.client_center
        app.click(x=int(x), y=int(y))
        _wait_control(observer, parent, (score,), "客运评分页面")

    def at_management():
        try:
            frame = observer.capture_regions((score.roi, notes.roi), scope=parent)
        except CaptureError:
            return False
        return (_match(observer, frame, parent, notes).state == "absent"
                and _match(observer, frame, parent, score).state == "present")

    try:
        _click_blank_and_confirm_main(app, vision, error_code="passenger_startup_main_not_restored",
                                      can_exit=at_management)
    except PassengerPcError as exc:
        raise PassengerPcError(
            "passenger_startup_main_not_restored", "客运识别后未确认返回站场主界面",
            {**exc.detail, **recognition_failure("返回站场主界面", "列车主界面", "template", "unconfirmed",
                                                  template="templates/navigation/global/train_maintenance.png")},
        ) from exc


def read_passenger_startup(app, ocr, vision, interaction=None, *, defer_unreadable=False) -> dict:
    """Read live scores and seat occupancy, then confirm a return to station main."""
    entry = _profile("management_entry", 0.84, mask=True)
    score = _profile("score_marker", 0.83)
    list_entry = _profile("passenger_list_entry", 0.85)
    notes = _profile("notes_marker", 0.85, mask=True)
    back = _profile("back", 0.85, mask=True)
    capacity = _profile("capacity_marker", 0.84, mask=True)
    observer = ObservationService(app=app, vision=vision, ocr=ocr)
    parent = OperationScope(parent=current_operation_scope(), target=getattr(app, "target_runtime", None),
                            cancel_check=_check_cancelled)
    with parent.activate():
        if defer_unreadable:
            availability = _entry_availability(observer, parent, entry)
            if not availability.matched:
                return _deferred(app, vision, parent, "passenger_entry_unconfirmed", availability.observation.reason)
            if availability.value == "disabled":
                return _deferred(app, vision, parent, "passenger_entry_unavailable")
        try:
            try:
                opened = open_station_page(
                    "客运管理", app=app, interaction=interaction, vision=vision, check_start=True,
                    entry_timeout=_PAGE_TIMEOUT,
                    destination_override=_Destination("passenger_management", entry, ((score,),)),
                )
            except (StationMainNavigationError, InteractionError) as exc:
                raise PassengerPcError(
                    "passenger_startup_management_unconfirmed", "未确认客运管理入口或评分页面",
                    _template_detail(entry, "客运管理入口", reason=str(exc), timeout_sec=_PAGE_TIMEOUT,
                                     destination_template=score.path, navigation=getattr(exc, "detail", {})),
                ) from exc
            if opened.get("success") is not True:
                raise PassengerPcError(
                    "passenger_startup_management_unconfirmed", "未确认客运评分页面",
                    _template_detail(score, "客运评分页面", reason="transition_unconfirmed",
                                     timeout_sec=_PAGE_TIMEOUT, navigation=opened),
                )
            snapshot, missing = _read_panel(observer, ocr, parent, score)
            control = _wait_control(observer, parent, (score, list_entry), "乘客列表入口")
            parent.checkpoint()
            x, y = control.client_center
            app.click(x=int(x), y=int(y))
            occupied, total = _read_seat_capacity(observer, ocr, parent, notes, capacity)
        except Exception as error:
            # Cancellation is a BaseException and must never initiate navigation cleanup.
            parent.checkpoint()
            try:
                _return_to_main(app, vision, observer, parent, score, notes, back)
            except PassengerPcError as cleanup_error:
                cleanup_error.detail["original_error"] = str(error)
                raise cleanup_error from error
            if defer_unreadable and isinstance(error, PassengerPcError):
                return _deferred(app, vision, parent, "passenger_startup_unreadable", error.to_dict())
            raise
        _return_to_main(app, vision, observer, parent, score, notes, back)
        if defer_unreadable and occupied == 0 and missing:
            return _deferred(app, vision, parent, "passenger_startup_unreadable", {"fields": missing})

    if occupied == 0 and missing:
        labels = [_PANEL_FIELDS[name] for name in missing]
        raise PassengerPcError(
            "passenger_startup_fields_unreadable", f"未确认客运数据：{'、'.join(labels)}",
            {"fields": missing, **recognition_failure("识别客运启动信息", "、".join(labels), "text", "timeout",
                                                      template=score.path, timeout_sec=_PANEL_TIMEOUT)},
        )
    return {**snapshot, "page_state": "city_main", "seat_capacity": total, "occupied_seats": occupied,
            "available_seats": total - occupied, "unreadable_fields": list(missing)}
