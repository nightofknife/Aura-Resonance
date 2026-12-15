"""Read the station, train maintenance and formation UI in 1280×720 client coordinates."""

from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

import cv2
import numpy as np

from packages.aura_core.observability.failure_evidence import attach_evidence, failure_scope, save_evidence_png
from packages.aura_core.observability.logging.core_logger import logger
from ....aura_base.src.services.observation_service import CaptureError, ObservationService


_TEMPLATES = Path(__file__).resolve().parents[2] / "templates/train/formation"
_TRAIN_TYPES = {
    "train_heavy_freight": "重型货厢", "train_standard_passenger": "标准客厢",
    "train_basic_passenger": "基础客厢", "train_guard": "护卫队车厢",
    "train_head": "车长室", "train_standard_freight": "标准货厢",
}
_GARAGE_TYPES = {"garage_heavy_freight": "重型货厢", "garage_standard_passenger": "标准客厢"}
_NUMBERS = {f"number_{n:02}": n for n in range(1, 11)}
# Full nameplate and badge must fit inside the horizontal garage viewport.
GARAGE_CARD_X_RANGE = (80, 1199)


@lru_cache(maxsize=None)
def _template(key):
    image = cv2.imdecode(np.fromfile(_TEMPLATES / f"{key}.png", np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"Cannot decode train formation template {key}")
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def _hits(rgb, key, region, *, trace, threshold=.87, multiple=False):
    """Find complete templates. Reject a dimmed/disabled control behind another overlay."""
    x, y, w, h = region
    template = _template(key)
    th, tw = template.shape[:2]
    if x < 0 or y < 0 or x + w > rgb.shape[1] or y + h > rgb.shape[0] or tw > w or th > h:
        trace["reason"] = "invalid_roi"
        return []
    image = rgb[y:y + h, x:x + w]
    scores = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED)
    matches = []
    while True:
        _, confidence, _, (dx, dy) = cv2.minMaxLoc(scores)
        if "score" not in trace:
            trace["score"] = round(confidence, 4)
        if confidence < threshold:
            break
        candidate = image[dy:dy + th, dx:dx + tw]
        difference = cv2.absdiff(candidate, template).mean()
        if difference <= 25:
            matches.append((confidence, (x + dx + tw // 2, y + dy + th // 2)))
            if not multiple:
                break
        else:
            trace.setdefault("rejected_delta", round(float(difference), 2))
        # Suppress other maxima produced by this occurrence only.
        scores[max(0, dy - th // 2):dy + th // 2 + 1,
               max(0, dx - tw // 2):dx + tw // 2 + 1] = -1
    return matches


class TrainFormationVision:
    def __init__(self, app, vision, ocr):
        self.observer = ObservationService(app, vision, ocr)
        self.ocr = ocr
        self._ocr_by_pixels = {}
        self.last_frame = None
        self.captured_at = None
        self.diagnostics = {}

    def save_failure(self, error, stage):
        """Use the exact observed pixels before any navigation or further capture."""
        frame = self.last_frame
        if frame is None:
            logger.warning("[TrainFormation] evidence_unavailable reason=no_frame")
            return
        rgb = frame.rgb_image()
        image = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR) if rgb.ndim == 3 and rgb.shape[2] >= 3 else rgb
        ok, png = cv2.imencode(".png", image)
        if not ok:
            raise ValueError("PNG encoding failed")
        scope = failure_scope.get()
        ref = save_evidence_png(png.tobytes())
        ref.update({key: scope.get(key) for key in ("cid", "parent_cid", "task", "node", "plan",
                                                    "execution_count", "retry_count")})
        ref.update(origin="source", stage=stage, frame_id=frame.id, captured_at=self.captured_at,
                   width=frame.roi[2], height=frame.roi[3],
                   scene_may_have_changed="capture_error" in self.diagnostics,
                   error_code=(getattr(error, "details", None) or {}).get("code", type(error).__name__))
        if ref["status"] == "saved":
            attach_evidence(error, [ref])
        logger.info("[FailureEvidence] %s", json.dumps(ref, ensure_ascii=False, default=str))

    def _hits(self, rgb, key, region, *, multiple=False):
        probe = {"roi": region, "threshold": .87}
        self.diagnostics.setdefault("templates", {}).setdefault(key, []).append(probe)
        hits = _hits(rgb, key, region, multiple=multiple, trace=probe)
        probe["points"] = [point for _, point in hits]
        return hits

    def _point(self, rgb, key, region):
        hits = self._hits(rgb, key, region)
        return hits[0][1] if hits else None

    def _label_value(self, rgb, profiles, region, *, threshold=.88, margin=.035):
        scores = {}
        candidates = []
        for key, value in profiles.items():
            probe = {}
            hits = _hits(rgb, key, region, threshold=threshold - margin, trace=probe)
            scores[key] = probe
            if hits:
                candidates.append((hits[0][0], value))
        candidates.sort(reverse=True)
        selected = None
        if candidates and candidates[0][0] >= threshold:
            if len(candidates) == 1 or candidates[0][0] - candidates[1][0] >= margin:
                selected = candidates[0][1]
        self.diagnostics.setdefault("labels", []).append(
            dict(roi=region, scores=scores, threshold=threshold, margin=margin, selected=selected))
        return selected

    def _read(self, rgb, region, *, gold_number=False):
        x, y, width, height = region
        probe = dict(roi=region, gold_number=gold_number, threshold=.80)
        self.diagnostics.setdefault("ocr", []).append(probe)
        if (self.ocr is None or x < 0 or y < 0 or x + width > rgb.shape[1]
                or y + height > rgb.shape[0]):
            probe["reason"] = "ocr_unavailable" if self.ocr is None else "invalid_roi"
            return ""
        image = rgb[y:y + height, x:x + width]
        if gold_number:
            # Section numbers use tall amber digits on dark plates. Extract both
            # glyphs together, including the leading zero for sections 01–09.
            hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
            ink = cv2.inRange(hsv, (10, 110, 120), (36, 255, 255))
            left, top, w, h = cv2.boundingRect(ink)
            if not (8 <= w < width and 10 <= h < height):
                probe["reason"] = "invalid_digit_bounds"
                return ""
            ink = ink[top:top + h, left:left + w]
            line = cv2.copyMakeBorder(255 - ink, 3, 3, 4, 4, cv2.BORDER_CONSTANT, value=255)
            image = cv2.cvtColor(line, cv2.COLOR_GRAY2RGB)
        # Each observation still captures a new frame. Identical text pixels
        # produce the same recognition input, even on separate carriage plates.
        key = image.shape, image.tobytes()
        if key in self._ocr_by_pixels:
            probe.update(self._ocr_by_pixels[key], cached=True)
            return probe["text"]
        image = cv2.resize(image, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        result = self.ocr.recognize_text(image, recognition_only=True, use_textline_orientation=False)
        probe.update(raw=getattr(result, "text", None), confidence=getattr(result, "confidence", None),
                     found=result.found, error=(getattr(result, "debug_info", None) or {}).get("error"))
        if (not result.found or not (result.confidence >= .80)
                or (result.debug_info or {}).get("error")):
            return ""
        text = "".join(unicodedata.normalize("NFKC", result.text or "").split())
        probe["text"] = text
        if text:
            if len(self._ocr_by_pixels) >= 64:
                self._ocr_by_pixels.pop(next(iter(self._ocr_by_pixels)))
            self._ocr_by_pixels[key] = {k: probe[k] for k in ("raw", "confidence", "text", "found")}
        return text

    def _ratio(self, rgb, region):
        text = self._read(rgb, region)
        match = re.fullmatch(r"(\d{1,3})/(\d{1,3})", text)
        if match:
            used, capacity = map(int, match.groups())
            if capacity > 0 and used <= capacity:
                return used, capacity
        self.diagnostics["ocr"][-1]["ratio_error"] = (
            "out_of_range" if match else "invalid_format" if text else "unreadable")
        return None, None

    def _train_ratio(self, rgb, label):
        x, y = label[0] + 38, label[1] - 11
        # The separator before 电力 moves with the width of the ratio. It is a
        # single vertical stroke, isolated from both neighbours over its height.
        strip = rgb[y + 4:y + 17, x:x + 90]
        if strip.shape[1] < 3:
            return None, None
        gray = cv2.cvtColor(strip, cv2.COLOR_RGB2GRAY).astype(np.int16)
        adjacent = np.maximum(gray[:, :-2], gray[:, 2:])
        separators = np.flatnonzero(np.all(gray[:, 1:-1] - adjacent >= 25, axis=0)) + 1
        self.diagnostics["train_ratio_separators"] = separators.tolist()
        if len(separators) != 1:
            return None, None
        return self._ratio(rgb, (x, y, int(separators[0]), 22))

    def _name(self, rgb, profiles, region):
        name = self._label_value(rgb, profiles, region)
        if name:
            return name
        text = self._read(rgb, region)
        # Known actionable types have a full-label template. A similar name or
        # a partial text line must never turn into a click on the wrong carriage.
        if text not in profiles.values() and re.fullmatch(r"[\u3400-\u9fff]{2,8}", text):
            return text
        return None

    def _browse_name(self, rgb, region):
        x, y, w, h = region
        gray = cv2.cvtColor(rgb[y:y + h, x:x + w], cv2.COLOR_RGB2GRAY)
        left, top, width, height = cv2.boundingRect(cv2.inRange(gray, 150, 255))
        if not width or not height:
            return ""
        # Keep all the bright strokes on the dark nameplate. Exclude excess
        # horizontal padding that recognition can interpret as extra glyphs.
        right, bottom = min(w, left + width + 4), min(h, top + height + 3)
        left, top = max(0, left - 4), max(0, top - 3)
        text = self._read(rgb, (x + left, y + top, right - left, bottom - top))
        # Browse OCR can drop 队. Keep edit-mode template checks unchanged.
        return "护卫队车厢" if text == "护卫车厢" else text

    def _cars(self, rgb, editing, *, view_only=False):
        badge = "car_edit_badge" if editing else "car_view_badge"
        cars = []
        for _, (x, y) in self._hits(rgb, badge, (0, 198, 1280, 47), multiple=True):
            plate = {"badge": (x, y)}
            self.diagnostics.setdefault("plates", []).append(plate)
            # The edit/information badge is right aligned on every carriage's
            # header, while the entire consist scrolls horizontally underneath.
            if x < 172 or x + 20 > 1280:
                plate["reason"] = "clipped"
                continue
            # The plate border may scroll out while both digits remain visible.
            # At the edge, accept only a complete number template.
            left = max(0, x - 178)
            number_region = (left, y - 15, x - 139 - left, 31)
            number = self._label_value(rgb, _NUMBERS, number_region, threshold=.96)
            if number is None and x >= 178:
                for gold_number in (True, False):
                    digits = self._read(rgb, number_region, gold_number=gold_number)
                    if re.fullmatch(r"[0-9]{2}", digits):
                        number = int(digits)
                        break
            if not number:
                plate["reason"] = "number_unreadable"
                continue
            plate["number"] = number
            name_region = (x - 145, y - 15, 122, 31)
            template_name = None
            if view_only:
                # Some catalog names differ by just one character and only a
                # subset has templates. Read the full label independently.
                template_name = self._label_value(rgb, _TRAIN_TYPES, name_region, threshold=.96)
                name = self._browse_name(rgb, name_region) or template_name
            else:
                name = self._name(rgb, _TRAIN_TYPES, name_region)
            if not name:
                plate["reason"] = "name_unreadable"
                continue
            unload = self._point(rgb, "unload", (x - 117, y + 74, 82, 59)) if editing else None
            cars.append({"number": number, "name": name, "point": (x - 79, y), "unload": unload,
                         "template_name": template_name})
        # Preserve duplicate numbers so the full-consist reader can report a conflict.
        return sorted(cars, key=lambda car: car["point"][0])

    def _garage_cards(self, rgb, *, keep_unread=False):
        cards = []
        for _, (x, _) in self._hits(rgb, "garage_badge", (0, 534, 1280, 42), multiple=True):
            # The information badge sits at the upper right, outside the main
            # card action. Ignore cells cut off by either side of the viewport.
            if not GARAGE_CARD_X_RANGE[0] <= x - 68 <= GARAGE_CARD_X_RANGE[1]:
                continue
            name = self._name(rgb, _GARAGE_TYPES, (x - 148, 670, 99, 28))
            if name or keep_unread:
                cards.append({"name": name, "point": (x - 68, 617)})
        return sorted(cards, key=lambda card: card["point"][0])

    def observe(self, *, read_cars=False, view_only=False, read_garage=False):
        result = {"page": "unknown", "buttons": {}, "frame_id": None, "completed": False,
                  "all_selected": False, "cars": [], "garage": [], "garage_used": None,
                  "garage_capacity": None, "train_length": None, "train_capacity": None}
        try:
            frame = self.observer.capture()
        except CaptureError as exc:
            # Retain the last available pixels and the probes that belong to them.
            self.diagnostics["capture_error"] = str(exc)
            return result
        self.last_frame = frame
        self.captured_at = datetime.now(timezone.utc).isoformat()
        self.diagnostics = dict(frame_id=frame.id, roi=frame.roi, read_cars=read_cars,
                                view_only=view_only, read_garage=read_garage)
        result["frame_id"] = frame.id
        if frame.roi != (0, 0, 1280, 720):
            self.diagnostics["reason"] = "unexpected_roi"
            return result
        rgb = frame.rgb_image()
        if rgb.ndim != 3 or rgb.shape[2] < 3:
            self.diagnostics["reason"] = "unexpected_channels"
            return result
        rgb = rgb[:, :, :3]
        buttons = result["buttons"]
        maintenance = self._point(rgb, "station_maintenance", (920, 640, 80, 68))
        if maintenance:
            result["page"] = "station"
            buttons["maintenance"] = maintenance
            return result
        back = self._point(rgb, "back", (12, 9, 140, 59))
        if not back:
            self.diagnostics["reason"] = "back_missing"
            return result
        tabs = (570, 10, 156, 54)
        if self._point(rgb, "maintenance_selected", (272, 10, 160, 54)):
            formation = self._point(rgb, "formation_tab", tabs)
            if formation:
                result["page"] = "maintenance"
                buttons.update(back=back, formation=formation)
            else:
                self.diagnostics["reason"] = "formation_tab_missing"
            return result
        if not self._point(rgb, "formation_selected", tabs):
            self.diagnostics["reason"] = "formation_not_selected"
            return result
        edit_region = (1142, 468, 120, 64)
        apply = self._point(rgb, "apply", edit_region)
        edit = self._point(rgb, "edit", edit_region)
        if bool(apply) == bool(edit):
            self.diagnostics["reason"] = "edit_apply_ambiguous" if edit else "edit_apply_missing"
            return result
        editing = bool(apply)
        result["page"] = "formation_edit" if editing else "formation_view"
        buttons["back"] = back
        buttons["apply" if editing else "edit"] = apply if editing else edit
        result["completed"] = not editing and bool(self._point(rgb, "completed", (558, 327, 164, 63)))
        if view_only and editing:
            return result
        if read_cars:
            result["cars"] = self._cars(rgb, editing, view_only=view_only)
            if not editing:
                label = self._point(rgb, "train_length_label", (0, 424, 1280, 29))
                if label:
                    result["train_length"], result["train_capacity"] = self._train_ratio(rgb, label)
                if not result["train_length"]:
                    self.diagnostics["train_length_error"] = "ratio_unreadable" if label else "label_missing"
            if not result["cars"]:
                self.diagnostics["cars_error"] = "no_readable_plates" if "plates" in self.diagnostics else "no_badges"
        if view_only and not read_garage:
            return result
        garage_all = self._point(rgb, "garage_all", (10, 468, 166, 64))
        if garage_all:
            result["all_selected"] = True
            buttons["garage_all"] = garage_all
        elif (read_cars or read_garage) and self._read(rgb, (77, 484, 78, 34)) == "全部车厢":
            buttons["garage_all"] = (94, 498)
        if read_cars or read_garage:
            result["garage"] = self._garage_cards(rgb, keep_unread=read_garage)
            if self._point(rgb, "garage_label", (900, 473, 88, 29)):
                result["garage_used"], result["garage_capacity"] = self._ratio(rgb, (914, 497, 80, 25))
        return result
