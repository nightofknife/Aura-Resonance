"""Read occupied and vacant workstations from a freshly opened production editor."""
import re
import cv2

from . import _prison_admission_ui as admission
from . import _prison_product_schedule_ui as editor
from . import _reforming_center_clicks as clicks


def _word(ocr, frame, box):
    words = [word for word,_,_,confidence in admission.items(frame, ocr, box) if confidence >= .90]
    return words[0] if len(words) == 1 else None


def snapshot(frame, ocr, room):
    header = (770,445,265,99)
    if not (editor._matches(frame, "editor_live", header) or editor._matches(frame, "editor", header)):
        return None
    if _word(ocr, frame, (449,13,146,35)) != room:
        return None
    facility = _word(ocr, frame, (449,44,146,35))
    count = _word(ocr, frame, (970,468,126,54))
    match = re.fullmatch(r"0\s*/\s*([1-9]\d?)", count or "")
    if not facility or not match or int(match[1]) > 18:
        return None
    opened = int(match[1])
    assigned, protected = [], []
    for slot in range(opened):
        # The vertical grid fills three rows per column. Each reported slot
        # needs its own frame and an unambiguous worker badge or vacancy label.
        left, top = 44 + (slot//3)*200, 101 + (slot%3)*120
        occupied = bool(editor._matches(frame, "occupied", (left+25,top+32,52,51)))
        tile = frame[top-4:top+117, left-4:left+197]
        if occupied:
            # The active-plan mask in the native prefab has alpha 100/255.
            # Undo it only after locating its foreground icon. Require the
            # underlying machine frame and staffing badge in this same tile.
            tile = cv2.convertScaleAbs(tile, alpha=255/155)
        rect = editor._slot_rect(tile, (4,4), False)
        if not rect:
            return None
        x,y,w,h = rect
        vacant = bool(editor._matches(tile, "unassigned_text", (x,y+34,w,58)))
        staffed = bool(editor._staff_marks(tile, (max(0,x-2),y+h-28,42,30)))
        if staffed == vacant or (occupied and not staffed):
            return None
        if staffed:
            assigned.append(slot+1)
            if occupied or not editor._idle(tile, [], rect):
                protected.append(slot+1)
    return {"room_name":room, "facility":facility, "unlocked_count":opened,
            "assigned_count":len(assigned), "assigned_positions":assigned, "protected_positions":protected,
            "workstations":[{"slot":n, "row":(n-1)%3+1, "column":(n-1)//3+1,
                             "protected":n in protected} for n in assigned]}


def selected_count(frame, ocr):
    word = _word(ocr, frame, (171,647,88,52))
    return tuple(map(int, word.split("/"))) if re.fullmatch(r"\d+/\d+", word or "") else None


def inspect_from_room(app, ocr, room):
    frame = clicks.read_frame(app)
    point = editor.production_button(frame, room, ocr)
    if not point:
        raise clicks.CheckedClickError("staff_production_entry_not_confirmed")
    clicks.send_click(app, point)
    try:
        result = clicks.wait_confirmed(app, lambda f:snapshot(f,ocr,room), timeout_sec=15, poll_sec=.3)
    except (clicks.CheckedClickError, TimeoutError) as exc:
        raise clicks.CheckedClickError("staff_workstations_unconfirmed") from exc
    frame = clicks.read_frame(app)
    back = admission.back(frame)
    if not back or snapshot(frame,ocr,room) != result:
        raise clicks.CheckedClickError("staff_workstations_changed")
    clicks.send_click(app,back["center"])
    clicks.wait_confirmed(app,lambda f:editor.physical(f,room,ocr) or None,timeout_sec=12,poll_sec=.3)
    return result
