"""Texture-backed rectangle matching and confirmed purchase selection."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
import time
from typing import Any, Callable

import cv2
import numpy as np
from packages.aura_core.scheduler.run_control import InputNotSent, business_monotonic


MATCH_THRESHOLD = .92
ROW_REUSE_MAX_MEAN_DELTA = .25
ICON_COLUMN = (500, 140, 130, 545)
# Capture the shelf and cart together. Their icons have different display sizes.
BUY_VIEW = (500, 133, 749, 552)
CART_ICONS = (867, 133, 382, 239)
CART_ICON_SIZE = 85
CROP = (8, 24, 80, 56)
ICON_SIZE = (96, 96)
ROW_CLICK_GAP = 50
_PLAN_ROOT = Path(__file__).resolve().parents[2]


class TradeBuySelectionError(RuntimeError):
    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.detail = code, message, detail or {}


@dataclass(frozen=True)
class ProductTemplate:
    product_id: str
    name: str
    available: np.ndarray | None
    selected: np.ndarray | None
    reason: str = ""


@dataclass(frozen=True)
class ProductCatalog:
    products: dict[str, ProductTemplate]
    names: dict[str, str]


@lru_cache(maxsize=4)
def load_product_templates(catalog_path: str | None = None) -> ProductCatalog:
    path = Path(catalog_path) if catalog_path else _PLAN_ROOT / "data/meta/trade_product_templates.json"
    root = path.resolve().parents[2]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["schema_version"] != 1 or data["icon_size"] != list(ICON_SIZE)
                or data["crop"] != list(CROP) or data["match"] != {
                    "method": "TM_SQDIFF_NORMED", "threshold": MATCH_THRESHOLD,
                    "use_grayscale": False, "preprocess": "none"}):
            raise ValueError("unsupported product-template configuration")
        products, names = {}, {}
        for pid, row in data["products"].items():
            name = row["name"]
            if not isinstance(pid, str) or not isinstance(name, str) or not name or name in names:
                raise ValueError("invalid or duplicate product identity")
            images = []
            if row["supported"] is True:
                for state in ("available", "selected"):
                    image_path = (root / row[state]).resolve()
                    if not image_path.is_relative_to(root / "templates/commerce/trade/products"):
                        raise ValueError("template path is outside product assets")
                    # Decode only opaque RGB PNGs; there is no mask or alpha fallback.
                    image = cv2.imdecode(np.frombuffer(image_path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
                    if image is None or image.shape != (CROP[3], CROP[2], 3) or image.dtype != np.uint8:
                        raise ValueError("product template must be an opaque 80x56 RGB image")
                    image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
                    image.setflags(write=False)
                    images.append(image)
            elif row["supported"] is False and isinstance(row.get("reason"), str) and row["reason"]:
                images = [None, None]
            else:
                raise ValueError("invalid product-template support metadata")
            products[pid] = ProductTemplate(pid, name, *images, row.get("reason", ""))
            names[name] = pid
        if not products:
            raise ValueError("empty product-template catalog")
        expected = json.loads((root / "data/meta/products.json").read_text(encoding="utf-8"))
        if {pid: item.name for pid, item in products.items()} != expected:
            raise ValueError("template catalog does not cover the product directory")
        return ProductCatalog(products, names)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, cv2.error) as exc:
        raise TradeBuySelectionError("trade_product_templates_invalid", str(exc)) from exc


def _match_ok(hit: Any) -> bool:
    try:
        confidence = float(hit.confidence)
    except (AttributeError, TypeError, ValueError) as exc:
        raise TradeBuySelectionError("buy_template_match_failed", "Invalid matching result") from exc
    if (getattr(hit, "debug_info", None) or {}).get("error") or not math.isfinite(confidence):
        raise TradeBuySelectionError("buy_template_match_failed", "Invalid matching score")
    return bool(getattr(hit, "found", False)) and confidence >= MATCH_THRESHOLD


def _match_args() -> dict:
    return {"threshold": MATCH_THRESHOLD, "use_grayscale": False,
            "match_method": cv2.TM_SQDIFF_NORMED, "preprocess": "none"}


def _same_frame(first: np.ndarray, second: np.ndarray) -> bool:
    return first.shape == second.shape and float(cv2.absdiff(first, second).mean()) <= 1.2


def _view_region(view, region):
    x, y, w, h = region
    x, y = x - BUY_VIEW[0], y - BUY_VIEW[1]
    return view[y:y+h, x:x+w].copy()


class _Selection:
    def __init__(self, app, vision, check_cancelled, trace_callback, catalog):
        self.app, self.vision = app, vision
        self.check_cancelled = check_cancelled
        self.trace_callback = trace_callback
        self.trace: list[dict] = []
        # Unrequested products must also compete with look-alike requested icons.
        self.templates = [item for item in catalog.products.values() if item.available is not None]
        self.visible = []
        self.cart = None
        self.cart_only = set()

    def event(self, phase, **data):
        entry = {"phase": phase, **data}
        self.trace.append(entry)
        if self.trace_callback:
            self.trace_callback(entry)

    def pause(self, seconds):
        self.check_cancelled()
        time.sleep(seconds)
        self.check_cancelled()

    def capture(self):
        self.check_cancelled()
        result = self.app.capture(rect=BUY_VIEW)
        frame = getattr(result, "image", None)
        if (not getattr(result, "success", False) or not isinstance(frame, np.ndarray)
                or frame.shape != (BUY_VIEW[3], BUY_VIEW[2], 3) or frame.dtype != np.uint8):
            raise TradeBuySelectionError("buy_capture_failed", "Unable to capture the shelf and cart")
        self.cart = _view_region(frame, CART_ICONS)
        return _view_region(frame, ICON_COLUMN)

    def settled(self, first=None):
        if first is None:
            self.pause(.15)
            first = self.capture()
        for _ in range(12):
            self.pause(.15)
            second = self.capture()
            if _same_frame(first, second):
                return second
            first = second
        raise TradeBuySelectionError("buy_view_not_stable", "Product list did not settle")

    def matches(self, frame, items):
        self.check_cancelled()
        hits = self.vision.find_templates_batch(source_image=frame,
            template_images=[item.available for item in items], **_match_args())
        self.check_cancelled()
        if len(hits) != len(items):
            raise TradeBuySelectionError("buy_template_match_failed", "Incomplete matching results")
        for item, hit in zip(items, hits):
            if not _match_ok(hit):
                continue
            rect = getattr(hit, "rect", None)
            if not isinstance(rect, (list, tuple)) or len(rect) != 4:
                raise TradeBuySelectionError("buy_template_match_failed", "Missing match coordinates")
            x, y, width, height = (int(value) for value in rect)
            if (width, height) != (CROP[2], CROP[3]):
                raise TradeBuySelectionError("buy_template_match_failed", "Unexpected template dimensions")
            yield item, (x, y, width, height), float(hit.confidence)

    def candidates(self, frame):
        found = []
        self.visible = []
        for item, rect, score in self.matches(frame, self.templates):
            self.visible.append(item)
            # A rectangle match near the viewport edge is not a fully visible icon.
            left, top = rect[0] - CROP[0], rect[1] - CROP[1]
            if left < 0 or top < 0 or left + ICON_SIZE[0] > frame.shape[1] or top + ICON_SIZE[1] > frame.shape[0]:
                self.event("partial_icon", product_id=item.product_id, score=score)
                continue
            found.append((item, rect, score))
        winners = []
        for item, rect, score in found:
            # A look-alike's best match can be on a different row. Check the
            # visible templates locally, including after an invalidated reuse.
            if len(self.visible) > 1 and self.available_at(frame, item, rect, scanned=frame) is None:
                self.event("competing_match_rejected", product_id=item.product_id, score=score)
                continue
            winners.append((item, rect, score))
        return sorted(winners, key=lambda row: row[1][1])

    def recheck(self, scanned, confirmation, current, previous_rect, candidate):
        # The selection animation can extend beyond the clicked row. Compare the
        # next icon to the original scan, then verify its winner at the same spot.
        item, rect, _ = candidate
        x, y, w, h = rect
        if y - previous_rect[1] < ICON_SIZE[1]:
            return None
        icon = np.s_[y:y+h, x:x+w]
        if any(cv2.absdiff(scanned[icon], image[icon]).mean() > ROW_REUSE_MAX_MEAN_DELTA
               for image in (confirmation, current)):
            return None
        return self.available_at(current, item, rect, scanned=scanned)

    def available_at(self, frame, item, rect, *, scanned=None):
        # Cover the same competition radius as candidates(). On unchanged pixels
        # only templates which matched somewhere in the full scan can compete.
        x, y, w, h = rect
        dx, dy = w//2 - 1, h//2 - 1
        left, top = max(0, x - dx), max(0, y - dy)
        region = np.s_[top:y+h+dy, left:x+w+dx]
        crop = frame[region]
        unchanged = scanned is not None and np.array_equal(scanned[region], crop)
        pool = self.visible if unchanged else self.templates
        winner = None
        other = 0.
        for rival, box, score in self.matches(crop, pool):
            if rival.product_id != item.product_id:
                other = max(other, score)
            elif (left + box[0], top + box[1]) == (x, y):
                winner = score
        if winner is None or other >= winner-1e-6:
            return None
        if scanned is not None and scanned is not frame:
            self.event("candidates_reused", product_id=item.product_id, templates_checked=len(pool))
        return item, rect, winner

    def in_row(self, frame, template, rect):
        x, y, width, height = rect
        left, top = max(0, x-2), max(0, y-2)
        right, bottom = min(frame.shape[1], x+width+2), min(frame.shape[0], y+height+2)
        return self.vision.find_template(source_image=frame[top:bottom, left:right],
                                         template_image=template, **_match_args())

    def cart_match(self, cart, item):
        scale = ICON_SIZE[0] / CART_ICON_SIZE
        normalized = cv2.resize(cart, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
        match = next(self.matches(normalized, [item]), None)
        return normalized, match

    def confirm(self, item, rect):
        deadline = business_monotonic(time.monotonic) + 1.6
        frame = previous_hit = None
        before = self.cart
        cart_changed = False
        for _ in range(8):
            self.pause(.2)
            frame = self.capture()
            hit = self.in_row(frame, item.selected, rect)
            matched = _match_ok(hit)
            self.event("selection_probe", product_id=item.product_id, score=float(hit.confidence))
            if matched:
                return True, frame
            # A partial purchase can fill the train while leaving the shelf icon
            # available. Require a new cart item, stable across two observations,
            # and rule out a better match to a different product before accepting.
            if not _same_frame(before, self.cart):
                cart_changed = True
                cart, candidate = self.cart_match(self.cart, item)
                hit_rect = candidate[1] if candidate is not None else None
                if hit_rect is not None and hit_rect == previous_hit:
                    if self.cart_match(before, item)[1] is not None:
                        break
                    if self.available_at(cart, item, hit_rect) is not None:
                        self.cart_only.add(item.product_id)
                        self.event("cart_selection_confirmed", product_id=item.product_id,
                                   score=candidate[2], rect=list(hit_rect))
                        return True, frame
                previous_hit = hit_rect
            else:
                previous_hit = None
            if business_monotonic(time.monotonic) >= deadline:
                break
        # A changed cart without stable proof is ambiguous. The shelf remaining
        # available must never by itself authorize a second input in that case.
        if cart_changed or self.cart_match(before, item)[1] is not None:
            self.event("cart_selection_uncertain", product_id=item.product_id)
            return False, None
        return False, frame

    def select(self, item, rect):
        # The icon is a recognition anchor; selection belongs to the blue row.
        icon_left = ICON_COLUMN[0] + rect[0] - CROP[0]
        icon_top = ICON_COLUMN[1] + rect[1] - CROP[1]
        x = icon_left + ICON_SIZE[0] + ROW_CLICK_GAP
        y = icon_top + ICON_SIZE[1]//2
        uninterrupted = True
        for attempt in (1, 2):
            while True:
                self.check_cancelled()
                try:
                    self.app.click(x=x, y=y)
                    break
                except InputNotSent:
                    uninterrupted = False
                    before = self.cart
                    frame = self.capture()
                    if _match_ok(self.in_row(frame, item.selected, rect)):
                        return True, None
                    if not _same_frame(before, self.cart) or self.cart_match(self.cart, item)[1] is not None:
                        self.event("cart_selection_uncertain", product_id=item.product_id)
                        return False, None
                    if self.available_at(frame, item, rect) is None:
                        return False, None
            self.event("product_clicked", product_id=item.product_id, attempt=attempt,
                       click_target="row_blank", template_rect=list(rect), x=x, y=y)
            confirmed, frame = self.confirm(item, rect)
            if confirmed:
                self.event("selection_confirmed", product_id=item.product_id, attempt=attempt)
                # Only a clean first click can seed the next row's observation.
                return True, frame if uninterrupted and attempt == 1 else None
            if frame is None or attempt == 2 or self.available_at(frame, item, rect) is None:
                break
            self.event("retry_click", product_id=item.product_id)
        self.event("selection_unconfirmed", product_id=item.product_id)
        return False, None

    def scroll(self):
        self.check_cancelled()
        self.app.move_to(x=670, y=450, duration=.1)
        self.check_cancelled()
        self.app.drag(start_x=670, start_y=450, end_x=670, end_y=200,
                      duration=.5, hold_before_release_sec=.5)
        self.event("scroll_down")
        return self.settled()


def select_buy_products(*, product_list, app, vision, max_scan_rounds=6,
                        check_cancelled: Callable[[], None], trace_callback=None,
                        catalog: ProductCatalog | None = None) -> dict:
    """Select requested identities from the current position, never rewind or OCR."""
    catalog = catalog if catalog is not None else load_product_templates()
    requested = list(dict.fromkeys(str(name).strip() for name in product_list if str(name).strip()))
    session = _Selection(app, vision, check_cancelled, trace_callback, catalog)
    supported, misses = {}, {}
    for name in requested:
        pid = catalog.names.get(name)
        item = catalog.products.get(pid)
        if item is None or item.available is None:
            misses[name] = item.reason if item else "unknown_product"
        else:
            supported[pid] = item
    pending = dict(supported)
    selected = []
    unchanged = 0
    stop_reason = "no_supported_products" if not pending else "scan_limit"
    frame = session.settled() if pending else None
    for page in range(max(1, int(max_scan_rounds))):
        if not pending:
            if supported:
                stop_reason = "all_products_processed"
            break
        session.event("scan_started", page=page+1, pending_product_ids=list(pending))
        candidates = []
        while pending:
            if not candidates:
                scanned = frame
                candidates = [row for row in session.candidates(frame)
                              if row[0].product_id in pending]
                if not candidates:
                    break
            item, rect, score = candidates.pop(0)
            session.event("product_match", product_id=item.product_id, score=score, rect=list(rect))
            confirmed, confirmation = session.select(item, rect)
            pending.pop(item.product_id)
            if confirmed:
                selected.append(item)
            else:
                misses[item.name] = "selection_not_confirmed"
            if pending:
                frame = session.settled(first=confirmation)
                if candidates and confirmation is not None:
                    checked = session.recheck(scanned, confirmation, frame, rect, candidates[0])
                    if checked is not None:
                        candidates[0] = checked
                        continue
                candidates.clear()
        if not pending:
            stop_reason = "all_products_processed"
            break
        if page+1 >= max(1, int(max_scan_rounds)):
            break
        previous = frame
        frame = session.scroll()
        unchanged = unchanged+1 if _same_frame(previous, frame) else 0
        if unchanged >= 2:
            stop_reason = "list_end"
            break
    for item in pending.values():
        misses[item.name] = "not_found_or_not_purchasable"
    missing = [name for name in requested if name in misses]
    warnings = [{"code": "trade_product_not_selected", "product": name,
                 "product_id": catalog.names.get(name), "reason": misses[name]} for name in missing]
    # The cart proves identity but cannot certify the planned purchase quantity.
    partial = [item for item in selected if item.product_id in session.cart_only]
    warnings.extend({"code": "trade_product_quantity_unconfirmed", "product": item.name,
                     "product_id": item.product_id, "reason": "cart_only"} for item in partial)
    return {"selected_products": [item.name for item in selected],
            "selected_product_ids": [item.product_id for item in selected],
            "quantity_unconfirmed_products": [item.name for item in partial],
            "missing_products": missing, "warnings": warnings,
            "scan_trace": session.trace, "stop_reason": stop_reason}
