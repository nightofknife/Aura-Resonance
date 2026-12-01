"""Inspect counts and visible candidates using only overview, roster, list and back controls."""
from __future__ import annotations

import cv2
import numpy as np

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope
from . import _prison_admission_ui as ui
from . import _reforming_center_clicks as clicks
from . import _reforming_center_room_templates as rooms
from .reforming_center_pc_actions import _extract_fraction
from .prison_warehouse_pc_actions import _check_cancelled
from .runtime_preflight_pc_actions import resonance_pc_require_client_resolution

OVERVIEW = "reforming_center_overview"
ROSTER = "prisoner_roster"
CANDIDATES = "prisoner_admission"


def _count(frame, ocr, region):
    rows = ui.items(frame, ocr, region)
    return _extract_fraction([{"text":s, "center":[x,y], "confidence":conf} for s,x,y,conf in rows])


def _description(frame, ocr, rect):
    values = [s for s,_,_,score in ui.items(frame, ocr, rect) if score >= .93]
    return values[0] if len(values) == 1 else None


def visible_candidates(frame, ocr):
    # The noninteractive "刑期 / 未整顿" header identifies each visible candidate
    # independently. Work specialty is the right-hand tag; the left tag is temperament.
    status = cv2.cvtColor(rooms._asset("templates/workshop/admission/candidate_status.png"), cv2.COLOR_BGR2GRAY)
    viewport = cv2.cvtColor(frame[65:652], cv2.COLOR_BGR2GRAY)
    scores = cv2.matchTemplate(viewport, status, cv2.TM_CCOEFF_NORMED)
    anchors = []
    h,w = status.shape
    for _ in range(12):
        _, quality, _, (x, y) = cv2.minMaxLoc(scores)
        if not np.isfinite(quality) or quality < .92:
            break
        scores[max(0,y-h):y+h, max(0,x-w):x+w] = -1
        y += 65
        if x >= 411 and y-19 >= 65 and y+151 <= 652:
            anchors.append((x,y))
    entries = []
    for x,y in sorted(anchors, key=lambda p:(p[1]//8,p[0])):
        name = _description(frame, ocr, (x-192,y-10,193,45))
        specialty = _description(frame, ocr, (x-59,y+58,163,35))
        entries.append({"name":name, "specialty":specialty})
    return entries


def _roster(frame, ocr):
    return ui.marker(frame, ocr, "囚犯名册", ui.TITLE)


def _admission(frame, ocr):
    return ui.marker(frame, ocr, "办理入住", ui.TITLE)


def _wait(app, probe):
    return clicks.wait_confirmed(app, probe, timeout_sec=12, consecutive=2, poll_sec=.25)


def _navigate(app, point, destination):
    if not point:
        raise clicks.CheckedClickError("personnel_navigation_control_unconfirmed")
    clicks.send_click(app, point)
    _wait(app, lambda f: True if destination(f) else None)


def _return(app, ocr, result):
    frame = clicks.read_frame(app)
    if ui.overview(frame):
        result.update(returned_to_overview=True, page_after=OVERVIEW)
        return
    if _admission(frame, ocr):
        result["page_after"] = CANDIDATES
        hit = ui.back(frame)
        _navigate(app, hit and hit["center"], lambda f: _roster(f, ocr))
        frame = clicks.read_frame(app)
    if not _roster(frame, ocr):
        raise clicks.CheckedClickError("personnel_return_page_unconfirmed")
    result["page_after"] = ROSTER
    hit = ui.back(frame)
    _navigate(app, hit and hit["center"], ui.overview)
    result.update(returned_to_overview=True, page_after=OVERVIEW)


@action_info(name="resonance_pc.inspect_prison_admission", public=True, read_only=False,
             description="从整顿中心总览查看在监与候补人数、可见候补姓名和特长，返回总览。")
@requires_services(app="plans/aura_base/app", ocr="plans/aura_base/ocr",
                   interaction="plans/aura_base/interaction")
def inspect_prison_admission(app=None, ocr=None, interaction=None):
    result = {"success":False, "status":"failed", "reason":"", "page_after":"unknown",
              "returned_to_overview":False, "available_count":None, "initial_count":None,
              "capacity":None, "candidates":[], "candidate_scope":"visible"}
    scope = OperationScope(100, parent=current_operation_scope(), target=getattr(app,"target_runtime",None),
                           cancel_check=_check_cancelled)
    with clicks.interaction_context(interaction, scope):
        resonance_pc_require_client_resolution(app=app)
        frame = clicks.read_frame(app)
        if not ui.overview(frame):
            return {**result, "reason":"personnel_requires_ordinary_overview"}
        result["page_after"] = OVERVIEW
        original = _count(frame, ocr, (900,12,99,52))
        try:
            hit = ui.roster_entry(frame)
            _navigate(app, hit and hit["center"], lambda f: _roster(f, ocr))
            frame = clicks.read_frame(app)
            if not _roster(frame, ocr):
                raise clicks.CheckedClickError("personnel_roster_unconfirmed")
            result["page_after"] = ROSTER
            roster_count = _count(frame, ocr, (0,650,280,70))
            entry = ui.marker(frame, ocr, "办理囚犯入住", (1000,630,280,90))
            _navigate(app, entry and entry["center"], lambda f: _admission(f, ocr))
            result["page_after"] = CANDIDATES
            def totals(f):
                if not _admission(f, ocr):
                    return None
                carried, residents = _count(f, ocr, ui.CARRIED), _count(f, ocr, ui.RESIDENT)
                return (carried, residents) if carried is not None and residents is not None else None
            carried, residents = _wait(app, totals)
            if any(other is not None and other != residents for other in (original, roster_count)):
                raise clicks.CheckedClickError("personnel_counts_disagree")
            result.update(available_count=carried[0], initial_count=residents[0], capacity=residents[1])
            frame = clicks.read_frame(app)
            if totals(frame) != (carried, residents):
                raise clicks.CheckedClickError("personnel_candidate_list_changed")
            if carried[0]:
                result["candidates"] = visible_candidates(frame, ocr)
        except (clicks.CheckedClickError, TimeoutError, RuntimeError) as exc:
            result["reason"] = getattr(exc, "reason", None) or str(exc) or "personnel_read_failed"
        try:
            _return(app, ocr, result)
        except (clicks.CheckedClickError, TimeoutError, RuntimeError) as exc:
            result.update(page_after="unknown", returned_to_overview=False)
            result["reason"] = result["reason"] or getattr(exc, "reason", None) or str(exc) or "personnel_return_failed"
        if not result["reason"] and result["returned_to_overview"]:
            result.update(success=True, status="completed")
        return result
