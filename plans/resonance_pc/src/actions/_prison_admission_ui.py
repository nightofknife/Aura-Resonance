"""Screen evidence for the roster, check-in controls and the two projected counts."""
from functools import lru_cache
import re
import unicodedata

import cv2
import numpy as np

from . import _reforming_center_room_templates as rooms
from ._navigation_templates import GLOBAL_BACK, PRISON_DAILY_REPORT_HEADER, PROFILE_MENU

TITLE = (0, 0, 520, 100)
SELECT = (820, 650, 240, 70)
CONFIRM = (1030, 650, 250, 70)
CARRIED = (177, 665, 100, 40)
RESIDENT = (432, 665, 120, 40)
WRONG_STATION = "必须在云岫桥基地才可进行此项作业"
GLYPHS = {"办理入住": "admission", "一键全选": "select", "确认办理": "confirm", WRONG_STATION: "wrong_station"}
ROSTER = {"囚犯名册": 0, "办理囚犯入住": 1}
LABELS = set(ROSTER) | set(GLYPHS)


def capture(app):
    shot = app.capture(rect=(0, 0, 1280, 720))
    rgb = getattr(shot, "image", None)
    if not getattr(shot, "success", False) or not isinstance(rgb, np.ndarray) or rgb.shape != (720, 1280, 3):
        raise RuntimeError("Could not capture the 1280x720 prisoner roster")
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def items(frame, ocr, region):
    x, y, w, h = region
    source = cv2.cvtColor(frame[y:y+h, x:x+w], cv2.COLOR_BGR2RGB)
    result = ocr.recognize_all(source_image=source)
    return [(unicodedata.normalize("NFKC", str(row.text)).strip(),
             x+int(row.center_point[0]), y+int(row.center_point[1]), float(row.confidence))
            for row in result.results if row.center_point is not None and row.confidence >= .85]


def template(frame, path, region, threshold=.94):
    return rooms.match_asset(frame, {"image": path, "search_region": region, "threshold": threshold})


def roster_entry(frame):
    rect = (773, 0, 210, 72)
    hit = template(frame, "templates/workshop/admission/roster_count.png", rect)
    if not hit or report_visible(frame):
        return None
    x,y,w,h = hit["rect"]
    original = rooms._asset("templates/workshop/admission/roster_count.png")
    bright = np.min(original, axis=2) > 200
    if float(np.mean(frame[y:y+h,x:x+w][bright])) < 205:
        return None
    return hit


def profile_entry(frame):
    if not template(frame, PROFILE_MENU.path, PROFILE_MENU.roi, PROFILE_MENU.threshold):
        return None
    return template(frame, "templates/workshop/warehouse/controls/profile_reforming_entry.png",
                    (550, 565, 125, 110), .92)


def overview(frame):
    if not roster_entry(frame):
        return False
    # The notification dot can cover the left tip of the button.
    title = rooms._asset("templates/workshop/warehouse/controls/overview_event_list.png")[5:37, 62:192]
    scores = cv2.matchTemplate(frame[93:188, 1080:1280], title, cv2.TM_CCOEFF_NORMED)
    return cv2.minMaxLoc(scores)[1] >= .94


def report_visible(frame):
    return bool(template(frame, PRISON_DAILY_REPORT_HEADER.path,
                         PRISON_DAILY_REPORT_HEADER.roi, PRISON_DAILY_REPORT_HEADER.threshold))


def back(frame):
    return template(frame, GLOBAL_BACK.path, GLOBAL_BACK.roi, GLOBAL_BACK.threshold)


@lru_cache(maxsize=4)
def _glyphs(name):
    source = cv2.cvtColor(rooms._asset(f"templates/workshop/admission/{GLYPHS[name]}.png"), cv2.COLOR_BGR2GRAY)
    return [cv2.resize(source, (round(source.shape[1] * h / source.shape[0]), h),
                       interpolation=cv2.INTER_AREA) for h in (18, 20, 22, 24, 26)]


def _glyph(frame, name, region):
    x, y, w, h = region
    source = cv2.cvtColor(frame[y:y+h, x:x+w], cv2.COLOR_BGR2GRAY)
    candidates = []
    for pattern in _glyphs(name):
        scores = cv2.matchTemplate(source, pattern, cv2.TM_CCOEFF_NORMED)
        # Inverted contrast permits dark lettering on the active button.
        ys, xs = np.where(np.abs(scores) >= .94)
        for cy, cx in zip(ys, xs):
            candidates.append((float(abs(scores[cy,cx])), x+int(cx)+pattern.shape[1]//2,
                               y+int(cy)+pattern.shape[0]//2))
    if not candidates:
        return None
    score, cx, cy = max(candidates)
    if any(abs(ox-cx) > 8 or abs(oy-cy) > 6 for _, ox, oy in candidates):
        return None
    return {"center": [cx,cy], "score": score}


def marker(frame, ocr, name, region):
    if name in ("一键全选", "确认办理"):
        filename = "select_control" if name == "一键全选" else "confirm_enabled"
        path = f"templates/workshop/admission/{filename}.png"
        found = template(frame, path, region)
        if found:
            # The disabled confirmation has exactly the same emblem and text.
            # Its dark amber background must never authorize submission.
            x,y,w,h = found["rect"]
            expected = rooms._asset(path)
            sample = frame[y:y+h, x:x+w]
            if float(cv2.absdiff(sample, expected).mean()) < 20:
                return {**found, "marker": name, "text": name, "source": "template"}
        if name == "确认办理":
            return None
    if name in ROSTER:
        specs = rooms.load_catalog()["rooms"]["囚犯管理中心"]["destination_markers"]
        hit = rooms.match_asset(frame, specs[ROSTER[name]])
    else:
        hit = _glyph(frame, name, region)
    if hit:
        if name in ("一键全选", "确认办理"):
            cx, cy = hit["center"]
            words = items(frame, ocr, region)
            if any(abs(x-cx) < 65 and abs(y-cy) < 22 and
                   any(unsafe in s for unsafe in ("放生", "释放", "取消", "解雇"))
                   for s, x, y, _ in words):
                return None
        return {**hit, "marker": name, "text": name, "source": "template"}
    matches = [(cx,cy,confidence) for s,cx,cy,confidence in items(frame, ocr, region)
               if re.sub(r"\s+", "", s) == name and confidence >= .93]
    if len(matches) == 1:
        cx,cy,score = matches[0]
        return {"center": [cx,cy], "marker": name, "text": name, "confidence": score, "source": "ocr_exact"}
    return None


def projection(rows, sign):
    # Keep a signed delta and both original counters. A plain N/M cannot
    # attest a selection; the leading plus/minus must be visible.
    lines = []
    for text, x, y, _ in sorted(rows, key=lambda row: (row[2], row[1])):
        group = next((line for line in lines if abs(line[0][2]-y) <= 9), None)
        if group is None:
            group = []
            lines.append(group)
        group.append((text, x, y))
    values = []
    for line in lines:
        line = sorted(line, key=lambda row: row[1])
        s = "".join(text for text, _, _ in line).replace("−","-").replace(" ", "")
        match = re.fullmatch(r"[^\d+\-/]*(\d+)" + re.escape(sign) + r"(\d+)/(\d+)", s)
        if match:
            values.append(tuple(map(int, match.groups())))
    return values[0] if len(values) == 1 else None


def selected(frame, ocr, carried, capacity, residents, resident_capacity, count):
    return (projection(items(frame, ocr, CARRIED), "-") == (carried, count, capacity)
            and projection(items(frame, ocr, RESIDENT), "+") == (residents, count, resident_capacity))


def certificate_count(frame, ocr):
    """Read only the highlighted number between the two printed parts of the receipt title."""
    root = "templates/workshop/admission/certificate_"
    seal = template(frame, root+"seal.png", (243,0,150,115))
    prefix = template(frame, root+"prefix.png", (348,38,190,79))
    suffix = template(frame, root+"suffix.png", (511,38,264,79))
    if not (seal and prefix and suffix):
        return None
    x,y,w,h = prefix["rect"]
    right, sy = suffix["rect"][:2]
    if not (4 <= right-(x+w) <= 85 and abs(y-sy) <= 5):
        return None
    gap = frame[y:y+h, x+w:right]
    amber = cv2.inRange(cv2.cvtColor(gap,cv2.COLOR_BGR2HSV), (8,85,115), (38,255,255))
    if cv2.countNonZero(amber) < 14:
        return None
    ax,ay,aw,ah = cv2.boundingRect(amber)
    digits = cv2.copyMakeBorder(255-amber[ay:ay+ah,ax:ax+aw], 8,8,8,8,
                                cv2.BORDER_CONSTANT, value=255)
    rgb = cv2.cvtColor(cv2.resize(digits, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC), cv2.COLOR_GRAY2RGB)
    read = ocr.recognize_all(source_image=rgb, recognition_only=True, use_textline_orientation=False)
    values = [row.text.strip() for row in read.results if row.confidence >= .90 and row.text]
    if len(values) == 1 and re.fullmatch(r"[1-9][0-9]{0,2}", values[0]):
        return int(values[0])
    return None
