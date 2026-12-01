"""Visual evidence for normal, weekly and procurement orders at 1280x720."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

import cv2
import numpy as np

from ....aura_base.src.services.observation_service import Frame, ObservationService
from ....aura_base.src.services.vision_service import VisionService
from ._daily_reward_vision import DailyRewardReader
from . import _reforming_center_room_templates as rooms
from . import _raw_workshop_ui as raw
from ._navigation_templates import GLOBAL_BACK

ROOT = Path(__file__).resolve().parents[2]
STATION = "黑月订单站"
PURCHASE = "原料采购站"


@lru_cache(maxsize=1)
def catalog():
    return json.loads((ROOT / "data/meta/reforming_order_visual_pc.json").read_text(encoding="utf8"))


def match(image, key, region=None):
    spec = catalog()["controls"][key]
    for variant in (spec, *spec.get("variants", ())):
        hit = _match_control(image, variant, region)
        if hit:
            return hit
    return None


def _match_control(image, spec, region):
    hit = rooms.match_asset(image, {**spec, "threshold": spec.get("threshold",.82)}, region)
    if not hit:
        return None
    x, y, w, h = hit["rect"]
    sample = image[y:y+h, x:x+w]
    target = rooms._asset(spec["image"])
    # Normalized correlation alone accepts a page dimmed behind a modal.
    if np.abs(sample.astype(np.int16)-target).mean() > 30:
        return None
    return hit


def field(ocr, image, box, *, multiple=False):
    x, y, x2, y2 = box
    rgb = cv2.cvtColor(image[y:y2, x:x2], cv2.COLOR_BGR2RGB)
    roi = cv2.resize(rgb, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    response = ocr.recognize_all(source_image=roi, use_textline_orientation=False)
    rows = []
    for row in response.results:
        clean = re.sub(r"\s+", "", unicodedata.normalize("NFKC", row.text or ""))
        if clean and row.confidence >= .86 and row.center_point is not None:
            cx, cy = row.center_point
            rows.append((clean, (round(x+cx/2), round(y+cy/2))))
    if multiple:
        return rows
    return rows[0][0] if len(rows) == 1 else None


def integer(text):
    return int(text) if text and re.fullmatch(r"[0-9]{1,8}", text) else None


def badge_integer(ocr, image, center_x, y, *, owned=False):
    """Isolate the whole centered digit run from the pill border and item icon."""
    half_width = 51 if owned else 40
    # The badge may be narrower than the glyph run (prefab preview) or sit
    # over a textured product icon (gameplay). First read the complete badge.
    box = (center_x-half_width,y-5,center_x+half_width,y+23)
    candidates = []
    for text, (cx,cy) in field(ocr,image,box,multiple=True):
        if abs(cx-center_x) > 4 or not y+4 <= cy <= y+14:
            continue
        # The detector sometimes includes one or both curved ends of the pill.
        token = re.fullmatch(r"[（(【\[]?([0-9]{1,8})[）)】\]]?",text)
        if token:
            candidates.append(int(token[1]))
    if len(candidates) == 1:
        return candidates[0]
    patch = image[y:y+18,center_x-half_width:center_x+half_width+1]
    gray = cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(np.uint8(gray > 145))
    groups = []
    for index in sorted(range(1,count),key=lambda i:stats[i,cv2.CC_STAT_LEFT]):
        x,top,width,height,_ = stats[index]
        if not (1 <= x and x+width < gray.shape[1] and 1 <= top
                and top+height < gray.shape[0] and 2 <= width <= 10 and 7 <= height <= 15):
            continue
        if not groups or x-groups[-1][-1][1] > 4:
            groups.append([])
        groups[-1].append((x,x+width,index))
    centered = [run for run in groups if len(run) <= 8 and
                abs((run[0][0]+run[-1][1])/2-half_width) <= 3]
    if len(centered) != 1:
        return None
    run = centered[0]
    mask = np.isin(labels,[entry[2] for entry in run])
    top,left = np.min(np.argwhere(mask),axis=0)
    bottom,right = np.max(np.argwhere(mask),axis=0)+1
    glyphs = np.where(mask,0,255).astype(np.uint8)[top:bottom,left:right]
    padded = cv2.copyMakeBorder(glyphs,4,4,4,4,cv2.BORDER_CONSTANT,value=255)
    rgb = cv2.cvtColor(cv2.resize(padded,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC),cv2.COLOR_GRAY2RGB)
    row = ocr.recognize_text(rgb,recognition_only=True,use_textline_orientation=False)
    value = (row.text or "").strip()
    if row.confidence < .9 or len(value) != len(run):
        return None
    return integer(value)


def ratio(text):
    numbers = re.fullmatch(r"([0-9]{1,8})/([0-9]{1,8})", text or "")
    return tuple(map(int, numbers.groups())) if numbers else None


def order_wallet(ocr, image):
    text = field(ocr,image,(1110,12,1260,61))
    return int(text) if text and re.fullmatch(r"[0-9]{1,15}",text) else None


def anchored(image, room):
    spec = rooms.load_catalog()["rooms"][room]
    return rooms.destination_confirmed(image, spec)


def back(image):
    for hit in (rooms.match_asset(image, {"image": GLOBAL_BACK.path, "threshold": GLOBAL_BACK.threshold},
                                  GLOBAL_BACK.roi), match(image, "back_arrow")):
        if hit:
            return hit["center"]
    return None


def reward_exit(image):
    reader = reward_reader()
    frame = Frame.from_image(image, color_space="BGR")
    for key in ("reward_title", "reward_exit"):
        hit = reader.match_frame(frame, key)
        if hit.state != "present":
            return None
        # CCOEFF matches glyph shape after proportional dimming. A nearly black
        # transition or a second modal over the title must not authorize a click.
        w,h = reader.profiles[key]["size"]
        cx,cy = hit.client_center
        x,y = cx-w//2,cy-h//2
        if np.percentile(image[y:y+h,x:x+w].max(axis=2), 90) < 110:
            return None
    return list(hit.client_center)


@lru_cache(maxsize=1)
def reward_reader():
    return DailyRewardReader(ObservationService(vision=VisionService()))


def page(image):
    if reward_exit(image):
        return "reward"
    if match(image, "popup_min") and match(image, "popup_ok"):
        return "weekly_quantity"
    if match(image, "weekly_header") and match(image, "weekly_reward"):
        return "weekly"
    if match(image, "normal_header") and (match(image, "normal_need") or match(image, "cooldown")):
        return "normal"
    if anchored(image, STATION) or (match(image, "station_title") and match(image, "normal_entry")):
        return "station"
    purchase_title = rooms.load_catalog()["rooms"][PURCHASE]["destination_markers"][0]
    # The one-click button in the historical navigation catalog disappears
    # when an order can be collected. The card's rarity band persists.
    if anchored(image, PURCHASE) or ((rooms.match_asset(image, purchase_title) or match(image, "procure_title"))
            and (match(image, "procure_rarity") or match(image, "procure_left_truck"))):
        return "procurement"
    if not rooms.selected_rectangles(image) and raw.overview_state(image):
        return "overview"
    return None


def sidebar(ocr, image, mode):
    box = (1076, 178, 1253, 559) if mode == "weekly" else (1085, 78, 1271, 677)
    names = catalog()["normal_requirements"]
    cards = []
    for text, point in field(ocr, image, box, multiple=True):
        name = text.removesuffix("收购").removesuffix("订单")
        if name in names or text == "订单调度中" or ("整顿中心" in text and "解锁" in text):
            if box[1]+14 < point[1] < box[3]-22:
                card = {"name": name if name in names else None, "point": point}
                if card["name"] is None:
                    card["state"] = "locked" if "解锁" in text else "cooldown"
                    if card["state"] == "locked":
                        level = re.search(r"(\d+)级?解锁",text)
                        if not level:
                            continue
                        card["unlock_level"] = int(level[1])
                cards.append(card)
    return sorted(cards, key=lambda card: card["point"][1])


def unrecognized_normal_cards(image, cards):
    # The native clipped sidebar has an opaque dark gutter between cards.
    # Exclude partial cells on both viewport edges and key coverage by position.
    bright = np.median(image[78:678, 1100:1180].max(axis=2), axis=1) > 90
    edges = np.flatnonzero(np.diff(np.r_[False, bright, False])).reshape(-1, 2)
    return any(not any(78+y1 <= c["point"][1] <= 78+y2 for c in cards)
               for y1, y2 in edges if 48 <= y2-y1 <= 73)


def normal_selected(image, card):
    # A click between two same-named orders can keep the previous detail
    # visible for a frame. Gate on the selected blue sidebar card as well.
    y = card["point"][1]
    hsv = cv2.cvtColor(image[y-9:y+20,1096:1182],cv2.COLOR_BGR2HSV)
    return np.mean((hsv[:,:,0] >= 100) & (hsv[:,:,0] <= 120) & (hsv[:,:,1] >= 90)) > .50


def weekly_available(image):
    if match(image,"weekly_lock"):
        return False
    if not weekly_entry_point(image):
        return None
    # Only the enabled white entry shares the upper normal button's luminance.
    # A gray button with an unreadable lock still cannot receive an input.
    normal = np.median(image[293:300,1010:1110],axis=(0,1))
    weekly = np.median(image[376:383,1010:1110],axis=(0,1))
    return True if weekly.min() > 195 and np.max(np.abs(normal-weekly)) < 22 else None


def weekly_entry_point(image):
    # The same black glyph appears over gray (locked) and white (available).
    # Availability checks the badge and actual button surface separately.
    spec = catalog()["controls"]["weekly_entry"]
    hit = rooms.match_asset(image,{**spec,"threshold":.92})
    return hit["center"] if hit else None


def normal(ocr, image):
    if page(image) != "normal":
        return None
    if match(image, "cooldown"):
        return {"state": "cooldown", "product": None}
    enabled = match(image, "deliver", (896, 574, 170, 102))
    insufficient = match(image, "insufficient", (896, 574, 170, 102))
    if bool(enabled) == bool(insufficient):
        return None
    name = field(ocr, image, (604, 163, 998, 204))
    required_name = field(ocr, image, (680, 264, 893, 309))
    required = integer(field(ocr, image, (907, 261, 1037, 312)))
    owned = badge_integer(ocr,image,844,638,owned=True)
    if (required_name != name or required not in catalog()["normal_requirements"].get(name, [])
            or owned is None or (owned >= required) != bool(enabled)):
        return None
    quantities = [badge_integer(ocr,image,x,561) for x in (647,730,813)]
    if any(quantity is None for quantity in quantities):
        return None
    return {"product": name, "required": required, "owned": owned,
            "rewards": dict(zip(("铁盟币","整顿中心经验","整顿中心工票"), quantities)),
            "state": "deliverable" if enabled else "insufficient"}


def click_target(image, key, region=None):
    hit = match(image, key, region)
    return hit["center"] if hit else None
