"""Read and operate individual procurement cards, using their own material ratios."""
from functools import lru_cache
import re

import cv2
import numpy as np

from . import _reforming_order_vision as ui
from ._reforming_order_runtime import OrderError


@lru_cache(maxsize=64)
def _icon_variants(material):
    source = ui.ROOT / ui.catalog()["material_icons"][material]
    icon = cv2.imdecode(np.fromfile(source, np.uint8), cv2.IMREAD_UNCHANGED)
    if icon is None or icon.shape[2] != 4:
        raise ValueError("采购材料图标缺失")
    variants = []
    for size in (40,48,54,60,64,68,72,80,96,120):
        resized = cv2.resize(icon, (size,size), interpolation=cv2.INTER_AREA)
        mask = np.uint8(resized[:,:,3] >= 245)*255
        x,y,width,height = cv2.boundingRect(mask)
        if width > 3 and height > 3:
            crop = resized[y:y+height,x:x+width]
            variants.append((crop[:,:,:3].copy(), mask[y:y+height,x:x+width].copy()))
    return variants


def material_visible(image, left, material):
    roi = image[528:638, left+2:left+314]
    for target, mask in _icon_variants(material):
        if roi.shape[0] < target.shape[0] or roi.shape[1] < target.shape[1]:
            continue
        scores = cv2.matchTemplate(roi, target, cv2.TM_SQDIFF_NORMED, mask=mask)
        if np.any(np.isfinite(scores) & (scores <= .06)):
            return True
    return False


def capacity(ocr, image):
    rows = ui.field(ocr, image, (360,20,1267,118), multiple=True)
    labels = [point for text, point in rows if "原料仓库容量" in text]
    for title, center in rows:
        if "原料仓库容量" in title:
            match = re.search(r"(\d+)/(\d+)", title)
            if match:
                return tuple(map(int, match.groups()))
        parsed = ui.ratio(title)
        if parsed and len(labels) == 1 and 0 < center[0]-labels[0][0] < 220 and abs(center[1]-labels[0][1]) < 24:
            return parsed
    return None


def cards(ocr, image):
    if ui.page(image) != "procurement":
        return []
    names = ui.catalog()["procurement"]
    rows = ui.field(ocr, image, (530,93,1278,144), multiple=True)
    out = []
    for text, (cx, cy) in sorted(rows, key=lambda row: row[1][0]):
        product = text.removesuffix("订单")
        if product not in names or text == product or not 690 <= cx <= 1118:
            continue
        left = cx-158
        # Require a complete card. Scrolling moves each native 318px card
        # horizontally; look for its own state and never use another card's button.
        region = (left+5,409,162,73)
        states = [state for state in ("new","work","ready")
                  if ui.match(image, "procure_"+state, region)]
        if len(states) != 1:
            continue
        state = states[0]
        quantity = ui.integer(ui.field(ocr, image, (left+7,451,left+139,500)))
        candidates = [v for v in names[product] if v["quantity"] == quantity]
        if not candidates:
            continue
        # All supported procurement recipes show each cost as required/owned
        # under its icon. A target plus its output amount selects the recipe.
        costs = candidates[0]["costs"]
        if any(v["costs"] != costs for v in candidates) or len(costs) != 1:
            continue
        observed_cost = None
        if state == "new":
            material, required = next(iter(costs.items()))
            numbers = [ui.ratio(t) for t, _ in ui.field(ocr, image, (left+3,571,left+314,643), multiple=True)]
            pairs = [pair for pair in numbers if pair and pair[0] == required]
            if len(pairs) == 1 and material_visible(image, left, material):
                observed_cost = {"product": material, "required": required, "owned": pairs[0][1]}
        out.append({"product": product, "quantity": quantity, "state": state,
                    "cost": observed_cost, "center_x": cx})
    return out


def _same(row, other):
    return (row["product"] == other["product"] and row["quantity"] == other["quantity"]
            and abs(row["center_x"]-other["center_x"]) < 9)


def run(runtime, targets, max_starts, max_claims, reserves):
    seen = set()
    for _ in range(24):
        image = runtime.frame()
        if ui.page(image) != "procurement":
            raise OrderError("procurement_page_unconfirmed")
        rows = cards(runtime.ocr, image)
        if not rows:
            # The native extra slot sells an additional order. Never click it.
            empty = [t for t,_ in ui.field(runtime.ocr,image,(553,150,1270,650),multiple=True)
                     if "追加新的订单" in t]
            if empty:
                return
            raise OrderError("procurement_cards_unreadable")
        changed = False
        for row in rows:
            runtime.remember({k: v for k,v in row.items() if k != "center_x"})
            product, state = row["product"], row["state"]
            if product not in targets or (product,row["quantity"],state) in seen:
                continue
            if state == "work":
                continue
            if state == "ready" and len(runtime.output["claimed"]) < max_claims:
                cap = capacity(runtime.ocr, image)
                if not cap:
                    runtime.incomplete = True
                    runtime.record_skip(row, "capacity_unreadable")
                    continue
                if cap[1]-cap[0] < row["quantity"]:
                    runtime.record_skip(row, "warehouse_capacity_insufficient")
                    continue
            elif state == "new" and len(runtime.output["started"]) < max_starts:
                cost = row["cost"]
                if not cost:
                    runtime.incomplete = True
                    runtime.record_skip(row, "material_quantity_unreadable")
                    continue
                if cost["owned"]-cost["required"] < reserves.get(cost["product"], 0):
                    runtime.record_skip(row, "insufficient_or_reserved")
                    continue
            else:
                continue
            fresh = runtime.frame()
            match = [c for c in cards(runtime.ocr,fresh) if _same(row,c)]
            if len(match) != 1 or match[0] != row:
                raise OrderError("procurement_order_changed")
            x = row["center_x"]
            if state == "new":
                labels = ui.field(runtime.ocr, fresh, (x-120,640,x+122,698), multiple=True)
                targets_here = [pos for label,pos in labels if label in {"采购","开始采购","采购原料","立即采购"}]
                if len(targets_here) != 1:
                    raise OrderError("purchase_button_unconfirmed")
                runtime.click(targets_here[0], "start_procurement")
                def started(frame):
                    return any(_same(row,c) and c["state"] == "work" for c in cards(runtime.ocr,frame))
                runtime.wait(started)
                runtime.output["started"].append({"product": product, "quantity": row["quantity"],"cost":row["cost"]})
            else:
                if capacity(runtime.ocr,fresh) != cap:
                    raise OrderError("procurement_capacity_changed")
                point = ui.click_target(fresh,"procure_complete",(x-158,486,158,111))
                runtime.click(point, "claim_procurement")
                def inventory(frame):
                    after = capacity(runtime.ocr,frame) if ui.page(frame) == "procurement" else None
                    return after and after == (cap[0]+row["quantity"],cap[1])
                runtime.after_submission("procurement",inventory)
                runtime.output["claimed"].append({"product":product,"quantity":row["quantity"]})
            seen.add((product,row["quantity"],state))
            changed = True
            break
        if not changed and not runtime.scroll("procurement"):
            return
    runtime.incomplete = True
