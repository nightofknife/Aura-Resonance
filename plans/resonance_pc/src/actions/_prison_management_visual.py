"""Visual observations shared by prison facility maintenance and raw collection (1280x720)."""
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

import cv2

from . import _reforming_center_clicks as clicks
from . import _reforming_center_room_templates as rooms
from . import _raw_workshop_ui as raw
from ._navigation_templates import GLOBAL_BACK


@lru_cache(maxsize=1)
def catalog():
    path = Path(__file__).resolve().parents[2] / "data/meta/prison_management_visual_pc.json"
    return json.loads(path.read_text(encoding="utf-8"))


def control(image, name):
    return rooms.match_asset(image, catalog()["controls"][name])


def text_rows(image, ocr, region):
    x, y, width, height = region
    rgb = cv2.cvtColor(image[y:y + height, x:x + width], cv2.COLOR_BGR2RGB)
    observation = ocr.recognize_all(source_image=cv2.resize(rgb, None, fx=2, fy=2,
                                                             interpolation=cv2.INTER_CUBIC),
                                    use_textline_orientation=False)
    result = []
    for row in getattr(observation, "results", ()) or ():
        point = getattr(row, "center_point", None)
        if not point or getattr(row, "confidence", 0) < .85:
            continue
        text = unicodedata.normalize("NFKC", row.text).strip()
        if text:
            result.append((text, (x + round(point[0] / 2), y + round(point[1] / 2))))
    return sorted(result, key=lambda row: (row[1][1], row[1][0]))


def number(image, ocr, region, pattern=r"(\d+)"):
    rows = text_rows(image, ocr, region)
    if len(rows) != 1:
        return None
    match = re.fullmatch(pattern, re.sub(r"[\s,]", "", rows[0][0]), flags=re.I)
    if not match or any(len(n) > 1 and n.startswith("0") for n in match.groups() if n):
        return None
    return tuple(int(n) for n in match.groups() if n is not None)


def label(image, ocr, region, labels):
    hits = [p for name, p in text_rows(image, ocr, region) if name in labels]
    return hits[0] if len(hits) == 1 else None


def back_point(image):
    hit = rooms.match_asset(image, {"image": GLOBAL_BACK.path, "threshold": GLOBAL_BACK.threshold}, GLOBAL_BACK.roi)
    return hit["center"] if hit else None


def selected(image, room):
    catalog = rooms.load_catalog()
    spec = catalog["rooms"][room]
    if not spec.get("selected_title"):
        return None
    for key in ("construction", "detail", "production"):
        button = rooms.entry_button(image, spec, catalog["buttons"][key])
        if button:
            return button
    return None


def ordinary(image):
    if rooms.selected_rectangles(image):
        return None
    return bool(raw.overview_state(image)) or None


def return_from_room(app, room, page_source, close):
    def destination(frame):
        if ordinary(frame):
            return "overview"
        if selected(frame, room):
            return "selected"
        return None

    frame = clicks.read_frame(app)
    point = close(frame) if page_source(frame) else None
    if not point:
        raise clicks.CheckedClickError("facility_exit_control_unconfirmed")
    first = clicks.checked_click(app, point, destination)
    if first["ready_evidence"] == "selected":
        # Btn_FocusClose is the background of the selected-room overlay. Stay
        # outside the confirmed yellow room rectangle and its side buttons.
        frame = clicks.read_frame(app)
        if not selected(frame, room):
            raise clicks.CheckedClickError("facility_selection_changed")
        clicks.checked_click(app, (100, 90), ordinary)
    return {"returned_to_overview": True, "page_after": "reforming_center_overview"}
