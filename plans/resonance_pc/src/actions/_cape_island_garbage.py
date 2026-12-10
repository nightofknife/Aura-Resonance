"""Open the island compressor, collect its stored blocks, and return to the island."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

import cv2

from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope
from ....aura_base.src.actions._shared import resolve_template_path
from ....aura_base.src.services.interaction_service import InputSession, InteractionService
from ....aura_base.src.services.observation_service import CaptureError, Frame, Observation, ObservationService
from ._navigation_templates import GLOBAL_BACK, MIRAGE_ISLAND_ADVOCACY, NavigationTemplateProfile


_ROOT = "templates/commerce/island_garbage/"
# 1280x720 client crops of the broom, page header and right-hand collect button, 2026-12-01.
_BROOM = NavigationTemplateProfile(_ROOT + "broom.png", (380, 600, 80, 73), .96, False,
                                   cv2.TM_SQDIFF_NORMED, mask=_ROOT + "broom.mask.png")
_TITLE = NavigationTemplateProfile(_ROOT + "production_title.png", (760, 0, 215, 40), .95, False,
                                   cv2.TM_SQDIFF_NORMED)
_COLLECT = NavigationTemplateProfile(_ROOT + "collect_all.png", (1084, 608, 170, 79), .96, False,
                                     cv2.TM_SQDIFF_NORMED)
_HOME = replace(MIRAGE_ISLAND_ADVOCACY, mask="templates/commerce/investment/cape_island/controls/advocacy_button.mask.png")
_COUNT_ROI = (1110, 178, 128, 25)
_REWARD_TITLE = NavigationTemplateProfile("templates/rewards/daily/reward_title.png", (475, 155, 340, 115),
                                          .90, mask="templates/rewards/daily/reward_title.mask.png")
_REWARD_EXIT = NavigationTemplateProfile("templates/rewards/daily/reward_exit.png", (520, 645, 240, 75),
                                         .85, preprocess="blur", mask="templates/rewards/daily/reward_exit.mask.png")
_PAGE_TIMEOUT = 18.
_COLLECT_RETRY_DELAY = 2.


class IslandGarbageError(RuntimeError):
    def __init__(self, code, message, detail):
        super().__init__(message)
        self.code, self.message, self.detail = code, message, detail

    def to_dict(self):
        return {"code": self.code, "message": self.message, "detail": self.detail}


@dataclass(frozen=True)
class _Page:
    frame: Frame
    kind: str
    button: Observation
    stored: int | None = None
    capacity: int | None = None

    def identity(self):
        return self.frame.target_identity, self.kind, self.button.client_center, self.stored, self.capacity


def _stored_count(ocr, frame):
    number = ocr.recognize_text(frame.crop(_COUNT_ROI).rgb_image(), recognition_only=True)
    match = re.fullmatch(r"\s*([0-9]+)\s*[/／]\s*([0-9]+)\s*", str(number.text or ""))
    if number.found and float(number.confidence) >= .95 and match:
        stored, capacity = map(int, match.groups())
        # The UI allows an overfull store (e.g. 1120/780).
        if capacity > 0:
            return stored, capacity
    return None


def _collect(app, ocr, vision, engine, scope):
    reader = ObservationService(app, vision, ocr)
    controls = InteractionService(app, reader)
    session = InputSession()
    profiles = (_HOME, _BROOM, _TITLE, _COLLECT, GLOBAL_BACK, _REWARD_TITLE, _REWARD_EXIT)
    paths = {path: resolve_template_path(engine, vision, path)
             for profile in profiles for path in (profile.path, profile.mask) if path}
    detail = {"collect_submitted": False}
    target = None

    def match(frame, profile, budget):
        return reader.match_template(frame, paths[profile.path], roi=profile.roi, scope=budget,
                                     mask=paths.get(profile.mask), **profile.match_kwargs())

    def read(budget, phase):
        try:
            frame = reader.capture(scope=budget, roi=(0, 0, 1280, 720))
        except CaptureError as exc:
            detail["last_observation"] = {"reason": str(exc)}
            return None
        detail["last_observation"] = {"phase": phase}
        if target is not None and frame.target_identity != target:
            raise IslandGarbageError("island_garbage_target_changed", "操作期间游戏窗口发生变化。", detail.copy())
        if phase == "home":
            if match(frame, _HOME, budget).state == "present":
                broom = match(frame, _BROOM, budget)
                if broom.state == "present":
                    return _Page(frame, "home", broom)
            return None
        if phase == "settlement":
            title = match(frame, _REWARD_TITLE, budget)
            if title.state == "present":
                exit_hint = match(frame, _REWARD_EXIT, budget)
                if exit_hint.state == "present":
                    return _Page(frame, "reward", replace(exit_hint, client_center=(500, 500)))
                return None
        if match(frame, _TITLE, budget).state != "present":
            return None
        amounts = _stored_count(ocr, frame)
        if amounts is None:
            return None
        stored, capacity = amounts
        collect = match(frame, _COLLECT, budget)
        detail["last_observation"].update(stored=stored, capacity=capacity, collect=collect.state)
        if stored > 0 and collect.state == "present":
            return _Page(frame, "stock", collect, stored, capacity)
        if stored == 0 and (phase == "storage" or collect.state == "absent"):
            back = match(frame, GLOBAL_BACK, budget)
            if back.state == "present":
                return _Page(frame, "empty", back, stored, capacity)
        return None

    def confirm(phase, *, accept=None):
        budget = scope.child(_PAGE_TIMEOUT)
        page = controls.confirm(lambda: read(budget, phase), scope=budget, before_probe=False,
                                poll_seconds=.25, stable_scans=2, accept=accept,
                                equivalent=lambda a, b: a.frame.id != b.frame.id and a.identity() == b.identity())
        if page is None:
            raise IslandGarbageError("island_garbage_" + phase + "_unconfirmed",
                                     "未能确认蜃息岛垃圾操作的页面或数量。", detail.copy())
        return page

    def click(page):
        controls.click(page.button, frame=page.frame, scope=scope, session=session, move_duration=0)

    home = confirm("home")
    target = home.frame.target_identity
    click(home)
    before = confirm("storage")
    detail.update(stored_before=before.stored, capacity=before.capacity)
    after = before
    if before.stored:
        logger.info("蜃息岛垃圾一键收取 暂存=%s 容量=%s", before.stored, before.capacity)
        click(before)
        detail["collect_submitted"] = True
        retry_delay = scope.child(_COLLECT_RETRY_DELAY)
        settled_kinds = {"reward", "empty"}
        after = confirm("settlement", accept=lambda page: (
            page.kind in settled_kinds
            or (retry_delay.expired and page.frame.id != before.frame.id and page.identity() == before.identity())
        ))
        if after.kind == "stock":
            logger.info("蜃息岛垃圾暂存未变化，补点一键收取 暂存=%s 容量=%s", after.stored, after.capacity)
            click(after)
            detail["collect_retried"] = True
            after = confirm("settlement", accept=lambda page: page.kind in settled_kinds)
        if after.kind == "reward":
            click(after)
            after = confirm("settled_storage", accept=lambda page: page.kind == "empty")
        if after.capacity != before.capacity:
            raise IslandGarbageError("island_garbage_capacity_changed",
                                     "收取后暂存容量变化，未能核实领取数量。", detail.copy())
    collected = before.stored - after.stored
    result = {"success": True, "status": "collected" if collected else "skipped",
              "reason": None if collected else "empty_storage", "collected_count": collected,
              "stored_before": before.stored, "stored_after": after.stored, "capacity": before.capacity,
              "page_state": "island_garbage"}
    detail["garbage"] = result.copy()
    try:
        click(after)
        confirm("home")
    except IslandGarbageError:
        raise
    except Exception as exc:
        raise IslandGarbageError("island_garbage_return_failed", "垃圾数量已核实，但未能返回岛主页。",
                                 {**detail, "cause": str(exc)}) from exc
    return {**result, "page_state": "mirage_island_home"}


async def collect_island_garbage(*, app, ocr, vision, engine):
    scope = OperationScope(parent=current_operation_scope(), target=getattr(app, "target_runtime", None),
                           cancel_check=is_current_task_cancel_requested)
    return await scope.run_async(_collect, app, ocr, vision, engine, scope)
