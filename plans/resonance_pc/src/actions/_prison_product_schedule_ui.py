"""Read a single 1280x720 production-editor frame. All points come from matched controls."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

import cv2
import numpy as np

from . import _product_collection_ui as collection

PLAN = Path(__file__).resolve().parents[2]
ASSETS = PLAN / "templates/workshop/schedule"
ROOMS = tuple(f"{n}号生产车间" for n in range(1, 7))
OVERVIEW = "reforming_center_overview"


@lru_cache(maxsize=1)
def recipes():
    def products(filename):
        return json.loads((PLAN / "data/meta" / filename).read_text("utf-8"))["products"]

    costs = products("prison_product_costs_pc.json")
    schedules = products("prison_product_schedule_pc.json")
    return {key: {**costs[key], **schedule, "goods_id": key} for key, schedule in schedules.items()}


def resolve(room, name, hours):
    if room not in ROOMS:
        return None, "invalid_room"
    if not isinstance(name, str) or not name.strip():
        return None, "recipe_required"
    row = next((row for row in recipes().values() if name.strip() in (row["name"], row["recipe_name"])), None)
    if row is None:
        return None, "unknown_product_workshop_recipe"
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours not in row["hours"]:
        return None, "duration_unavailable_for_recipe"
    return row, ""


@lru_cache(maxsize=270)
def _png(path):
    image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None:
        raise ValueError(f"Unreadable template: {path}")
    return image


def _area(image, box):
    x, y, w, h = box
    return image[y:y+h, x:x+w]


def _matches(image, key, box, limit=1):
    tpl = _png(ASSETS / (key + ".png"))
    region = _area(image, box)
    h, w = tpl.shape[:2]
    if min(box[:2]) < 0 or region.shape[0] < h or region.shape[1] < w:
        return []
    if tpl.shape[2] == 4:
        mask = (tpl[:, :, 3] >= 230).astype(np.uint8)
        if key in ("worker_frame", "worker_selected"):
            # Dynamic unit IDs and timers are drawn over the frame panels.
            mask[4:h-3, 4:w-4] = 0
        delta = cv2.matchTemplate(region, tpl[:, :, :3], cv2.TM_SQDIFF, mask=mask)
        # RMSE on the opaque sprite pixels preserves the selected/ordinary colours.
        scores = 1.0 - np.sqrt(np.maximum(delta, 0) / (3 * int(mask.sum()))) / 255
        threshold = .925
    else:
        scores = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
        threshold = .90
    hits = []
    for _ in range(limit):
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if not np.isfinite(score) or score < threshold:
            break
        hits.append((x + box[0], y + box[1], w, h))
        scores[max(0, y-h//2):y+h//2+1, max(0, x-w//2):x+w//2+1] = -1
    return hits


def center(rect):
    return (rect[0] + rect[2] // 2, rect[1] + rect[3] // 2) if rect else None


def _only(rows):
    return rows[0] if len(rows) == 1 else None


def physical(image, room, ocr=None):
    if collection.physical(image, room):
        return True
    if not collection.production_point(image):
        return False
    return bool(ocr and any(s == room for s, _, _ in _inside(text_rows(ocr, image), (601, 10, 215, 50))))


def production_button(image, room, ocr=None):
    if not physical(image, room, ocr):
        return None
    return collection.production_point(image)


def clean(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def text_rows(ocr, image):
    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    response = ocr.recognize_all(source_image=rgb)
    return [(clean(row.text), *map(int, row.center_point)) for row in response.results
            if row.text and row.center_point is not None and row.confidence >= .84]


def _inside(rows, rect):
    x, y, w, h = rect
    return [(s, cx, cy) for s, cx, cy in rows if x <= cx < x+w and y <= cy < y+h]


def _ratio(s):
    match = re.fullmatch(r"(\d+)/(\d+)", s)
    return tuple(map(int, match.groups())) if match else None


def _ratios(rows, rect):
    # Individual groups with a separated slash occur with right/left-aligned operands.
    line = sorted(_inside(rows, rect), key=lambda row: row[1])
    pairs, fragments = [], []
    for s, _, _ in line:
        pair = _ratio(s)
        if pair:
            if fragments:
                return []
            pairs.append(pair)
        elif re.fullmatch(r"[\d/]+", s):
            fragments.append(s)
            pair = _ratio("".join(fragments))
            if pair:
                pairs.append(pair)
                fragments.clear()
    return [] if fragments else pairs


def _clock(text):
    match = re.fullmatch(r"(\d{1,3}):([0-5]\d):([0-5]\d)", text)
    if match:
        h, m, s = map(int, match.groups())
        return h*3600 + m*60 + s
    return None


def _power(rows, recipe, selected_count):
    cells = sorted(_inside(rows,(1005,8,250,65)),key=lambda r:r[1])
    value = "".join(text for text,_,_ in cells if re.fullmatch(r"[\d+()/]+",text))
    simple = _ratio(value)
    if simple:
        return simple
    extra = re.fullmatch(r"(\d+)(?:\+(\d+)|\(\+(\d+)\))/(\d+)",value)
    if extra and selected_count is not None:
        additional = int(extra[2] or extra[3])
        if additional == selected_count * recipe["power"]:
            return int(extra[1])+additional,int(extra[4])
    return None


def _slot_rect(image, point, selected):
    x, y = point
    key = "worker_selected" if selected else "worker_frame"
    box = (max(0, x-4), max(0, y-4), 201, 121)
    hit = _only(_matches(image, key, box))
    if hit and abs(hit[0]-x) <= 4 and abs(hit[1]-y) <= 4:
        return hit
    rect = (x,y,193,113)
    return rect if selected and _frame_edges(image,rect,gold=True) else None


def _frame_edges(image, rect, *, gold):
    x,y,w,h = rect
    if x < 2 or y < 2 or x+w+2 > image.shape[1] or y+h+2 > image.shape[0]:
        return False
    area = image[y-2:y+h+2,x-2:x+w+2]
    b,g,r = cv2.split(area)
    if gold:
        edge = (r>195) & (g>110) & (g<210) & (b<40)
        lower = edge
    else:
        gray = area.max(2).astype(np.int16)-area.min(2) < 20
        edge = (area.min(2)>222) & gray
        # The bottom of the selected recipe outline is shaded.
        lower = (area.min(2)>170) & gray
    return min(edge[:5,6:w-2].any(0).mean(), lower[h-1:,6:w-2].any(0).mean(),
               edge[6:h-2,:5].any(1).mean(), edge[6:h-2,w-1:].any(1).mean()) >= .9


def _staff_marks(image, region, limit=1):
    hits = _matches(image,"assigned",region,limit)
    for hit in _matches(image,"assigned_live",region,limit):
        if not any(abs(old[0]-hit[0]) <= 3 and abs(old[1]-hit[1]) <= 3 for old in hits):
            hits.append(hit)
    return hits


def _idle(image, rows, rect):
    x, y, w, h = rect
    if not _staff_marks(image,(x,y+h-24,25,24)):
        return False
    if _matches(image,"unassigned_text",(x,y,w,h-18)):
        return False
    if _matches(image, "occupied", (x+25, y+32, 52, 51)):
        return False
    timer_box = (x+w//2, y+h-27, w//2+5, 27)
    clock = _inside(rows, timer_box)
    if any(_clock(s) is not None for s, _, _ in clock):
        return False
    # The native "--:--:--" is frequently omitted by full-screen OCR. Both
    # appearances are recorded real glyphs. Staffing and vacancy still require
    # their own independent controls above.
    return (any(s in {"--:--:--", "空闲"} for s, _, _ in clock)
            or bool(_matches(image, "idle_timer", timer_box) or _matches(image, "idle_timer_selected", timer_box)))


def _idle_slots(image, rows):
    # The gold bonus sprite is exclusive to the staffed branch. Its top left is
    # 92 px below the worker frame in the source prefab at 1280x720.
    hits = _staff_marks(image, (0, 80, 1280, 398), 18)
    slots = []
    for x, y, _, _ in hits:
        rect = _slot_rect(image, (x, y-92), False)
        if rect and _idle(image, rows, rect):
            slots.append(rect)
    return sorted(slots, key=lambda r: (r[1], r[0]))


def _recipe_cards(image, rows):
    # The information badge occupies the card's upper-right corner. Use its
    # native offset to keep clicks inside complete cards, away from the badge.
    cards = []
    for x, y, _, _ in _matches(image, "recipe_corner", (0, 516, 775, 66), 8):
        left, top = x-132, y-12
        if left < 0 or left+172 > 780:
            continue
        rect = (left, top, 172, 173)
        names = [s for s, _, _ in _inside(rows, (left, top+127, 170, 48))]
        if any(s in {"未获得", "未解锁", "获取途径"} for s, _, _ in _inside(rows, rect)):
            continue
        cards.append((rect, names))
    return sorted(cards)


def _active_formula(image, rect):
    x, y, w, h = rect
    return bool(_matches(image, "recipe_selected", (max(0,x-3), y-3, w+6, h+6))
                or _frame_edges(image,rect,gold=False))


def _hours(image, rows, hours):
    # Selected and unselected controls share a clock glyph and differ in their background.
    matches = [(x, y) for s, x, y in _inside(rows, (713, 650, 389, 70)) if s == f"{hours}小时"]
    point = _only(matches)
    if not point:
        return None, False
    x, y = point
    region = (max(710, x-81), max(650,y-25), 83, 54)
    active = bool(_matches(image, "time_active", region) or _matches(image,"time_active_live",region))
    return point, active


def _material_badges(ocr,image,count):
    if not 1 <= count <= 3:
        return []
    result = []
    for cx in (824,918,1011)[:count]:
        rgb = cv2.cvtColor(image[616:644,cx-34:cx+34],cv2.COLOR_BGR2RGB)
        enlarged = cv2.resize(rgb,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
        answer = ocr.recognize_all(source_image=enlarged,use_textline_orientation=False)
        ratios = [_ratio(clean(row.text)) for row in answer.results if row.text and row.confidence >= .9]
        pair = _only([value for value in ratios if value])
        if not pair:
            return []
        result.append(pair)
    return result


def editor(image, ocr, room, recipe, hours, slot=None):
    header_region = (770, 445, 265, 99)
    if not (_matches(image, "editor", header_region) or _matches(image, "editor_live", header_region)):
        return None
    rows = text_rows(ocr, image)
    if not any(s == room for s, _, _ in _inside(rows, (326, 10, 280, 60))):
        return None
    selected = _only(_ratios(rows, (968, 461, 142, 61)))
    cards = _recipe_cards(image, rows)
    requested = _only([r for r, names in cards if recipe["recipe_name"] in names])
    marked = _only([r for r, _ in cards if _active_formula(image, r)])
    hour_point, active_hour = _hours(image, rows, hours)
    rect = _slot_rect(image, slot[:2], True) if slot else None
    expected = [i["quantity"] * (hours*60//recipe["period_minutes"]) for i in recipe["inputs"]]
    stock = _ratios(rows, (750, 600, 345, 62))
    if selected and selected[0] == 1 and requested and marked == requested and len(stock) != len(expected):
        stock = _material_badges(ocr,image,len(expected))
    quantities_match = bool(stock and [needed for _,needed in stock] == expected)
    materials = ([{"name":item["name"],"owned":owned,"required":needed}
                  for item,(owned,needed) in zip(recipe["inputs"],stock)] if quantities_match else [])
    power = _power(rows, recipe, selected[0] if selected else None)
    unassigned = _matches(image, "unassigned_text", (0, 85, 1280, 382), 18)
    return {"idle": _idle_slots(image, rows), "selected_count": selected[0] if selected else None,
            "unlocked_slots": selected[1] if selected else None, "unassigned_slots": len(unassigned),
            "selected_slot": bool(rect and _idle(image, rows, rect)),
            "card": requested, "card_selected": bool(requested and marked == requested),
            "cards": [r for r, _ in cards], "names": [s for _, names in cards for s in names],
            "hour": hour_point, "hour_selected": active_hour,
            "stock": stock, "materials":materials, "materials_ok": quantities_match
                and all(owned >= need > 0 for owned, need in stock),
            "power": power, "power_ok": bool(power and 0 <= power[0] <= power[1] and power[1] > 0),
            "confirm": center(_only(_matches(image, "confirm", (1090, 635, 188, 85), 2))),
            "rows": rows}


@lru_cache(maxsize=1)
def _product_icons():
    atlas = _png(ASSETS / "product_icons.png")
    keys = sorted(recipes(), key=int)
    if atlas.shape != (27, 27 * len(keys), 4):
        raise ValueError("Product-icon atlas does not match the schedule catalog")
    icons = []
    for i, key in enumerate(keys):
        tile = atlas[:, i*27:(i+1)*27]
        mask = (tile[:, :, 3] >= 210).astype(np.uint8)
        if int(mask.sum()) < 18:
            raise ValueError(f"Too few visible icon pixels for {key}")
        icons.append((key, tile[:, :, :3], mask))
    return icons


def _rank_icons(icon_crop, *, central=False):
    similarity = []
    for key, tpl, original_mask in _product_icons():
        mask = original_mask
        if central:
            # The native "生产计划中" text overlaps the top of the icon, and
            # the numeric counter is rendered at the bottom.
            mask = original_mask.copy()
            mask[:8] = 0
            mask[22:] = 0
            if int(mask.sum()) < 28:
                continue
        score = cv2.matchTemplate(icon_crop, tpl, cv2.TM_CCOEFF_NORMED, mask=mask)
        finite = score[np.isfinite(score)]
        if finite.size:
            similarity.append((float(finite.max()), key))
    return sorted(similarity,reverse=True)


def running_evidence(image, view, slot, recipe, hours):
    """Attest the same grid position in a freshly reopened editor and identify its product."""
    if view is None:
        return None
    x,y,w,h = slot
    times = [_clock(s) for s, _, _ in _inside(view["rows"], (x+w//2, y+h-27, w//2+5, 27))]
    remaining = _only([t for t in times if t is not None and 0 < t <= hours*3600])
    if remaining is None:
        return None
    # The editor binds the recipe icon to a 40-unit square, displayed as 27 px.
    icon_crop = _area(image, (x+118, y+55, 31, 31))
    if icon_crop.shape[:2] != (31, 31):
        return None
    similarity = _rank_icons(icon_crop)
    if len(similarity) < 2 or similarity[0][1] != recipe["goods_id"] or similarity[0][0]-similarity[1][0] < .08:
        return None
    if similarity[0][0] < .88:
        if (similarity[0][0] < .81 or similarity[0][0]-similarity[1][0] < .15
                or not _matches(image,"occupied",(x+25,y+32,52,51))):
            return None
        middle = _rank_icons(icon_crop,central=True)
        if (len(middle)<2 or middle[0][1]!=similarity[0][1] or middle[0][0]<.88
                or middle[0][0]-middle[1][0]<.10):
            return None
    goods_id = similarity[0][1]
    # Report coordinates unconditionally. Number a grid location only if it
    # aligns with the 6-column, 3-row physical editor captured at 1280x720.
    col, row = round((x-44)/200), round((y-101)/120)
    position = {"rect":list(slot),"center":list(center(slot))}
    if 0 <= col < 6 and 0 <= row < 3 and abs(x-44-col*200) <= 4 and abs(y-101-row*120) <= 4:
        position.update(row=int(row)+1,column=int(col)+1)
    return {"slot":position,"goods_id":goods_id,"product":recipes()[goods_id]["name"],
            "remaining_seconds":remaining}


def running(image, view, slot, recipe, hours):
    return running_evidence(image,view,slot,recipe,hours) is not None
