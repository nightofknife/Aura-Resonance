"""Weekly acceptance, batch delivery and the separately claimable total reward."""
import re

from . import _reforming_order_vision as ui
from ._reforming_order_runtime import OrderError


def observe(ocr, image):
    if ui.page(image) != "weekly":
        return None
    title = ui.field(ocr, image, (612,115,930,154))
    name = ui.field(ocr, image, (552,277,709,314))
    if not name or name != title:
        return None
    progress = ui.ratio(ui.field(ocr, image, (922,152,1048,193)))
    owned = ui.integer(ui.field(ocr, image, (787,503,903,537)))
    accepted = ui.ratio(ui.field(ocr, image, (1120,127,1230,160)))
    per_text = ui.field(ocr, image, (829,318,1049,349))
    per = re.search(r"(?:每交付|完成)(\d+)份", per_text or "")
    if not progress or not accepted or not per or int(per[1]) <= 0 or progress[0] > progress[1]:
        return None
    region = (897,453,156,91)
    if progress[0] == progress[1] and progress[1] > 0:
        state = "complete"
    elif ui.match(image, "accept"):
        state = "unaccepted"
    elif ui.match(image, "deliver", region):
        state = "deliverable"
    elif ui.match(image, "insufficient", region):
        state = "insufficient"
    else:
        return None
    if owned is None and state != "complete":
        return None
    return {"product": name, "state": state, "owned": owned, "progress": progress[0],
            "total": progress[1], "batch": int(per[1]), "accepted_count": accepted[0],
            "accepted_limit": accepted[1]}


def _confirmation(ocr, image):
    rows = ui.field(ocr, image, (110,130,1180,635), multiple=True)
    message = "".join(label for label, _ in rows)
    if "订单一经选择无法撤销" not in message or "是否确认接受此订单" not in message:
        return None
    points = [point for label, point in rows if label in {"确认","确定","接受"} and point[0] > 640]
    return points[0] if len(points) == 1 else None


def _accept(runtime, row):
    image = runtime.frame()
    if observe(runtime.ocr, image) != row:
        raise OrderError("weekly_order_changed")
    runtime.click(ui.click_target(image, "accept"), "open_weekly_accept")
    point = runtime.wait(lambda frame: _confirmation(runtime.ocr, frame))
    # Re-check the native confirmation before the irreversible action.
    if _confirmation(runtime.ocr, runtime.frame()) != point:
        raise OrderError("weekly_confirmation_changed")
    runtime.click(point, "accept_weekly_order")
    def confirmed(frame):
        current = observe(runtime.ocr, frame)
        if (current and current["product"] == row["product"] and current["state"] != "unaccepted"
                and current["accepted_count"] == row["accepted_count"]+1):
            return current
    accepted = runtime.wait(confirmed)
    runtime.output["accepted"].append(row["product"])
    return accepted


def _quantity(ocr, image, product, batch):
    if ui.page(image) != "weekly_quantity" or ui.field(ocr, image, (468,303,815,338)) != product:
        return None
    text = ui.field(ocr, image, (432,430,852,467))
    if not re.search(rf"每次为{batch}份物品|每份为{batch}个物品", text or ""):
        return None
    numbers = ui.ratio(ui.field(ocr, image, (507,344,782,393)))
    plus = ui.field(ocr, image, (798,356,859,403))
    if not numbers or plus != "+"+str(batch) or not 0 < numbers[0] <= numbers[1]:
        return None
    return numbers


def _deliver(runtime, row, batches):
    image = runtime.frame()
    if observe(runtime.ocr, image) != row:
        raise OrderError("weekly_order_changed")
    runtime.click(ui.click_target(image, "deliver", (897,453,156,91)), "open_weekly_quantity")
    batch, name = row["batch"], row["product"]
    def read(frame):
        return _quantity(runtime.ocr, frame, name, batch)
    selected, maximum = runtime.wait(read)
    if selected != batch:
        raise OrderError("initial_weekly_quantity_unknown")
    target = min(batches, maximum//batch)*batch
    if target <= 0:
        raise OrderError("weekly_quantity_out_of_range")
    while selected < target:
        image = runtime.frame()
        if read(image) != (selected, maximum):
            raise OrderError("weekly_quantity_changed")
        # The plus label was independently recognized by read() on this frame.
        runtime.click((828,379), "increase_weekly_quantity")
        selected += batch
        runtime.wait(lambda frame: read(frame) == (selected, maximum))
    image = runtime.frame()
    if read(image) != (target, maximum):
        raise OrderError("weekly_quantity_changed")
    runtime.click(ui.click_target(image, "popup_ok"), "submit_weekly_quantity")
    def progress(frame):
        current = observe(runtime.ocr, frame)
        return (current and current["product"] == name
                and current["progress"] == row["progress"]+target)
    runtime.after_submission("weekly", progress)
    runtime.output["delivered"].append({"product": name, "quantity": target, "batches": target//batch})
    return target//batch


def _claim(runtime):
    def state(image):
        if ui.page(image) != "weekly":
            return None
        count = ui.ratio(ui.field(runtime.ocr, image, (571,609,716,655)))
        rows = ui.field(runtime.ocr, image, (1098,640,1240,699), multiple=True)
        return (count, rows[0]) if count and len(rows) == 1 else None
    info = state(runtime.frame())
    if not info or info[0] != (3,3) or info[1][0] != "领取":
        return
    if state(runtime.frame()) != info:
        raise OrderError("weekly_reward_changed")
    runtime.click(info[1][1], "claim_weekly_reward")
    def claimed(frame):
        after = state(frame)
        return after and after[1][0] == "已领取"
    runtime.after_submission("weekly", claimed)
    runtime.output["claimed"].append({"reward": "weekly_total"})


def run(runtime, targets, accept, batches, claim, reserves):
    runtime.enter("weekly")
    cards = ui.sidebar(runtime.ocr, runtime.frame(), "weekly")
    if len(cards) != 5 or len({c["name"] for c in cards}) != 5:
        raise OrderError("weekly_five_order_list_unconfirmed")
    for initial in cards:
        # Acceptance can refresh the list. Locate each target again by its name.
        current = ui.sidebar(runtime.ocr, runtime.frame(), "weekly")
        matching = [card for card in current if card["name"] == initial["name"]]
        if len(matching) != 1:
            raise OrderError("weekly_list_changed")
        row = runtime.choose("weekly", matching[0], observe)
        runtime.remember(row)
        name = row["product"]
        if name not in targets:
            continue
        if accept and row["state"] == "unaccepted" and row["accepted_count"] < row["accepted_limit"]:
            row = _accept(runtime, row)
        if batches and row["state"] == "deliverable":
            available = min(batches, (row["owned"]-reserves.get(name, 0))//row["batch"],
                            (row["total"]-row["progress"])//row["batch"])
            if available > 0:
                batches -= _deliver(runtime, row, available)
            else:
                runtime.record_skip(row, "insufficient_or_reserved")
    if claim:
        _claim(runtime)
