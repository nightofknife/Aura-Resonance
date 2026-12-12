"""Read the expanded profile and the scrollable city reputation table."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.scheduler.operation_scope import OperationScope, OperationTimeout, current_operation_scope
from packages.aura_core.utils.exceptions import StopTaskException
from packages.aura_core.utils.task_errors import recognition_failure
from packages.resonance_shared.freight_startup import PROFILE_DETAIL_LABELS
from ....aura_base.src.services.observation_service import CaptureError, ObservationService
from ._navigation_templates import PROFILE_MENU, NavigationTemplateProfile
from .player_recovery_pc_actions import check_cancelled


_PLAN_ROOT = Path(__file__).resolve().parents[2]
_TEMPLATE_DIR = _PLAN_ROOT / "templates/navigation/profile"
_COLLAPSE = NavigationTemplateProfile("templates/navigation/profile/details_collapse.png", (316, 499, 145, 68), .86)
_CITY_EYE = NavigationTemplateProfile("templates/navigation/profile/city_reputation_eye.png", (210, 393, 171, 36), .89)
_CITY_TITLE = NavigationTemplateProfile("templates/navigation/profile/city_reputation_title.png", (833, 241, 205, 49), .89)
_CITY_CONFIRM = NavigationTemplateProfile("templates/navigation/profile/city_reputation_confirm.png", (850, 618, 200, 49), .87)
_CITY_TOTAL_REGION = (228, 393, 118, 34)
_FIELD_REGIONS = {
    "trade_level": (292, 301, 81, 35),
    "passenger_level": (292, 346, 81, 36),
    "manufacturing_level": (584, 301, 83, 35),
    "environmental_reputation": (577, 393, 90, 32),
}
_CITY_ICON_STRIP = (724, 298, 40, 315)
_CITY_VIEW_BOTTOM = _CITY_ICON_STRIP[1] + _CITY_ICON_STRIP[3]
_CITY_MAX_ROW_GAP = 50
_CITY_BOTTOM_ROW_CENTER = _CITY_VIEW_BOTTOM - 24
_CITY_DRAG = (967, 563, 967, 408)
_CITY_CLAMPED_DRAG_MAX = _CITY_DRAG[1] - _CITY_DRAG[3] - 30
_MAX_CITY_DRAGS = 18


@dataclass(frozen=True)
class CityReputationPage:
    rows: tuple[tuple[str, int], ...]
    centers: tuple[int, ...]


def _recognition_error(step, target, kind, outcome, message):
    return StopTaskException(message, success=False, details=recognition_failure(step, target, kind, outcome))


def _integer(text: str, *, level: bool = False) -> int | None:
    pattern = r"(?:LV\.?)?([0-9]{1,10})" if level else r"([0-9]{1,10}|[0-9]{1,3}(?:,[0-9]{3}){1,3})"
    match = re.fullmatch(pattern, text)
    return int(match[1].replace(",", "")) if match else None


def _city_label(text: str) -> str | None:
    if re.fullmatch(r"[0-9A-Za-z\u3400-\u9fff·\-]{2,40}", text) and re.search(r"[\u3400-\u9fff]", text):
        return text
    return None


def _merge_city_page(previous: CityReputationPage, following: CityReputationPage,
                     collected: dict[str, int]) -> int:
    """Append the new rows and return how far the overlapping rows moved."""
    for overlap in range(min(len(previous.rows), len(following.rows)), 0, -1):
        if previous.rows[-overlap:] == following.rows[:overlap]:
            added = following.rows[overlap:]
            if not any(name in collected for name, _ in added):
                collected.update(added)
                return previous.centers[-overlap] - following.centers[0]
            break
    raise _recognition_error("读取城市声望", "连续的城市行", "text", "unconfirmed",
                             "拖动前后的城市声望行无法连续配对。")


class ProfileDetailsReader:
    def __init__(self, app, ocr, vision):
        self.app = app
        self.ocr = ocr
        self.observer = ObservationService(app=app, vision=vision)
        self.scope = OperationScope(75, parent=current_operation_scope(), target=getattr(app, "target_runtime", None),
                                    cancel_check=check_cancelled)

    def _stable(self, read, regions, step, target, kind, timeout=6):
        scope = self.scope.child(timeout)
        previous = None
        try:
            with scope.activate():
                while True:
                    try:
                        frame = self.observer.capture_regions(regions, scope=scope)
                        value = read(frame, scope)
                    except CaptureError:
                        value = None
                    scope.checkpoint()
                    if value is None:
                        previous = None
                    else:
                        if (previous is not None and frame.id != previous[0]
                                and frame.target_identity == previous[1] and value == previous[2]):
                            return value
                        previous = (frame.id, frame.target_identity, value)
                    scope.sleep(.15)
        except OperationTimeout as exc:
            scope.check_cancelled()
            raise _recognition_error(step, target, kind, "timeout", f"{step}时未稳定确认{target}。") from exc

    def _match(self, frame, profile, scope):
        return self.observer.match_template(frame, _PLAN_ROOT / profile.path,
                                            scope=scope, roi=profile.roi, **profile.match_kwargs())

    def _control(self, profile, step, *, required=None, absent=None):
        regions = [item.roi for item in (profile, required, absent) if item is not None]

        def read(frame, scope):
            if required is not None and self._match(frame, required, scope).state != "present":
                return None
            if absent is not None and self._match(frame, absent, scope).state != "absent":
                return None
            match = self._match(frame, profile, scope)
            return match.client_center if match.state == "present" else None

        return self._stable(read, regions, step, "页面按钮", "template")

    def _press(self, profile, step, **guards):
        x, y = self._control(profile, step, **guards)
        self.scope.checkpoint()
        result = self.app.click(x=x, y=y)
        if getattr(result, "success", True) is False:
            raise _recognition_error(step, "点击回执", "template", "unconfirmed", f"{step}时游戏未接受点击。")

    @staticmethod
    def _crop_line(frame, region):
        pixels = frame.crop(region).rgb_image()
        return cv2.resize(pixels, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)

    @staticmethod
    def _line_text(result):
        if not result.confidence >= .84:
            return ""
        return "".join(unicodedata.normalize("NFKC", str(result.text or "")).split())

    def _text(self, frame, region, scope):
        scope.checkpoint()
        result = self.ocr.recognize_text(self._crop_line(frame, region), recognition_only=True,
                                         use_textline_orientation=False)
        scope.checkpoint()
        return self._line_text(result)

    def _column(self, frame, regions, scope):
        batch = getattr(self.ocr, "recognize_lines", None)
        if not callable(batch):
            return [self._text(frame, region, scope) for region in regions]
        scope.checkpoint()
        results = batch([self._crop_line(frame, region) for region in regions])
        scope.checkpoint()
        if len(results) != len(regions):
            return [""] * len(regions)
        return [self._line_text(result) for result in results]

    def _read_values(self, keys, *, include_city_total=False):
        regions = [_COLLAPSE.roi, *(_FIELD_REGIONS[key] for key in keys)]
        labels = [PROFILE_DETAIL_LABELS[key] for key in keys]
        if include_city_total:
            regions.append(_CITY_TOTAL_REGION)
            labels.append("声望总和")
        previous_total = confirmed_total = None

        def read(frame, scope):
            nonlocal previous_total, confirmed_total
            if self._match(frame, _COLLAPSE, scope).state != "present":
                return None
            values = {}
            for key in keys:
                value = _integer(self._text(frame, _FIELD_REGIONS[key], scope).upper(), level=key.endswith("_level"))
                if value is None:
                    return None
                values[key] = value
            if include_city_total:
                total = _integer(self._text(frame, _CITY_TOTAL_REGION, scope))
                confirmed_total = total if total == previous_total else None
                previous_total = total
            return values

        values = self._stable(read, regions, "读取个人详情", "、".join(labels), "text")
        return values, confirmed_total

    def _read_city_page(self, frame, scope, row_icon):
        if self._match(frame, _CITY_TITLE, scope).state != "present":
            return None
        strip = cv2.cvtColor(frame.crop(_CITY_ICON_STRIP).rgb_image(), cv2.COLOR_RGB2GRAY)
        scores = cv2.matchTemplate(strip, row_icon, cv2.TM_CCOEFF_NORMED).max(axis=1)
        peaks = []
        for y in sorted(np.flatnonzero(scores >= .83), key=lambda index: scores[index], reverse=True):
            if all(abs(y - found) > 16 for found in peaks):
                peaks.append(int(y))
        centers = tuple(_CITY_ICON_STRIP[1] + y + row_icon.shape[0] // 2 for y in sorted(peaks))
        if not centers or any(not 41 <= after - before <= _CITY_MAX_ROW_GAP
                              for before, after in zip(centers, centers[1:])):
            return None
        # Equal-width crops per batch keep the same input geometry as single-line OCR.
        names = self._column(frame, [(762, cy - 12, 255, 24) for cy in centers], scope)
        scores = self._column(frame, [(1030, cy - 12, 130, 24) for cy in centers], scope)
        rows = []
        for label, score in zip(names, scores, strict=True):
            name = _city_label(label)
            value = _integer(score)
            if name is None or value is None:
                return None
            rows.append((name, value))
        if len(dict(rows)) != len(rows):
            return None
        return CityReputationPage(tuple(rows), centers)

    def _read_cities(self, row_icon, *, total):
        bounds = (_CITY_TITLE.roi, _CITY_ICON_STRIP, (762, 298, 398, 315))

        def page():
            return self._stable(lambda frame, scope: self._read_city_page(frame, scope, row_icon),
                                bounds, "读取城市声望", "城市名与同一行声望", "text", timeout=8)

        first = previous = page()
        if first.centers[0] > _CITY_ICON_STRIP[1] + 37:
            raise _recognition_error("读取城市声望", "列表首行", "text", "unconfirmed", "城市声望首行未完整出现。")
        collected = dict(first.rows)
        if (sum(collected.values()) == total
                and first.centers[-1] + _CITY_MAX_ROW_GAP + row_icon.shape[0] // 2 <= _CITY_VIEW_BOTTOM):
            return collected
        stationary = 0
        for _ in range(_MAX_CITY_DRAGS):
            self.scope.checkpoint()
            result = self.app.drag(*_CITY_DRAG, duration=.55, hold_before_release_sec=.2)
            if getattr(result, "success", True) is False:
                raise _recognition_error("读取城市声望", "列表拖动回执", "template", "unconfirmed", "城市声望列表拖动失败。")
            self.scope.sleep(.3)
            following = page()
            traveled = _merge_city_page(previous, following, collected)
            # Require a visibly clamped drag as well as the total, since the list can contain zero-point rows.
            if (0 < traveled <= _CITY_CLAMPED_DRAG_MAX
                    and abs(following.centers[-1] - _CITY_BOTTOM_ROW_CENTER) <= 2
                    and sum(collected.values()) == total):
                return collected
            stationary = stationary + 1 if previous == following else 0
            if stationary >= 2:
                if len(collected) == len(first.rows) and first.centers[-1] >= _CITY_VIEW_BOTTOM - 25:
                    raise _recognition_error("读取城市声望", "后续城市", "text", "unconfirmed", "首屏排满但向下拖动后未出现后续城市。")
                if total is not None and sum(collected.values()) != total:
                    raise _recognition_error("读取城市声望", "声望总和", "text", "unconfirmed",
                                             "已读城市声望之和与个人详情不一致。")
                return collected
            previous = following
        raise _recognition_error("读取城市声望", "列表底部", "text", "unconfirmed", "城市声望列表未确认到达底部。")

    def _dismiss_cities(self):
        self._press(_CITY_CONFIRM, "关闭城市声望", required=_CITY_TITLE)
        self._control(_COLLAPSE, "返回个人详情", absent=_CITY_TITLE)

    def _collapse(self):
        self._press(_COLLAPSE, "收起个人详情", absent=_CITY_TITLE)
        self._control(PROFILE_MENU, "确认个人资料")

    def read(self, sections):
        values = {}
        city_total = None
        keys = [key for key in _FIELD_REGIONS if key in sections]
        include_cities = "city_reputation" in sections
        row_icon = None
        if include_cities:
            asset = (_TEMPLATE_DIR / "city_reputation_row.png").read_bytes()
            row_icon = cv2.imdecode(np.frombuffer(asset, np.uint8), cv2.IMREAD_GRAYSCALE)
        cities_opened = False
        with self.scope.activate():
            self._press(PROFILE_MENU, "展开个人详情")
            try:
                self._control(_COLLAPSE, "确认个人详情")
                if keys or include_cities:
                    values, city_total = self._read_values(keys, include_city_total=include_cities)
                if include_cities:
                    self._press(_CITY_EYE, "打开城市声望", required=_COLLAPSE)
                    cities_opened = True
                    values["city_reputation"] = self._read_cities(row_icon, total=city_total)
                    self._dismiss_cities()
                    cities_opened = False
                self._collapse()
            except Exception:
                if not is_current_task_cancel_requested():
                    try:
                        if cities_opened:
                            self._dismiss_cities()
                        self._collapse()
                    except Exception as exc:
                        logger.debug("[ProfileDetails] restore failed: %s", exc)
                raise
        return values
