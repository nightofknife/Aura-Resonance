"""Read the mounted consist and handle carriage changes in train formation."""

from __future__ import annotations

from collections import Counter
import json
import time

from packages.aura_core.scheduler.run_control import business_monotonic
from packages.aura_core.api import action_info, requires_services
from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope
from packages.aura_core.utils.exceptions import StopTaskException

from . import city_trade_flow_pc_actions
from ._train_carriage_catalog import CARRIAGE_NAMES, PROTECTED_HEAD_CARRIAGE_COUNT
from ._train_formation_vision import GARAGE_CARD_X_RANGE, TrainFormationVision
from .runtime_preflight_pc_actions import resonance_pc_require_client_resolution


VIEW = "formation_view"
EDIT = "formation_edit"
_FORMATION_DRAG_HOLD_SECONDS = 0.4
_GARAGE_DRAG = 88
_GARAGE_MAX_SHIFT = 125
_CARRIAGE_EDIT_RETRIES = 3
_CARRIAGE_EDIT_RETRY_DELAY = 2.0


def _garage_alignment(before, after, direction):
    """Align overlapping card slots using a drag shorter than one card pitch."""
    low, high = GARAGE_CARD_X_RANGE
    alignments = {}
    for left, (x, _) in enumerate(before):
        for right, (new_x, _) in enumerate(after):
            shift = new_x - x
            if not -2 <= shift * direction <= _GARAGE_MAX_SHIFT:
                continue
            offset = left - right
            # All slots whose predicted centers remain in view must be represented.
            if any(low + 4 <= old_x + shift <= high - 4 and not 0 <= i - offset < len(after)
                   for i, (old_x, _) in enumerate(before)):
                continue
            if any(low + 4 <= observed_x - shift <= high - 4 and not 0 <= j + offset < len(before)
                   for j, (observed_x, _) in enumerate(after)):
                continue
            if all(abs(after[i - offset][0] - old_x - shift) <= 3
                   for i, (old_x, _) in enumerate(before) if 0 <= i - offset < len(after)):
                alignments[offset] = shift
    if len(alignments) == 1:
        return next(iter(alignments.items()))
    return None


def _change_result(unload_type, unloaded_count, install_type, installed_count, *,
                   page_state, completion_banner_seen=False, train_capacity=None, garage_free_slots=None):
    return {"success": True, "changed": bool(unloaded_count or installed_count),
            "unload_type": unload_type, "unloaded_count": unloaded_count,
            "install_type": install_type, "installed_count": installed_count,
            "page_state": page_state, "completion_banner_seen": completion_banner_seen,
            "train_capacity": train_capacity, "garage_free_slots": garage_free_slots}


class TrainFormationBrowser:
    """Navigate from the station and read the complete consist in display order (01 first)."""

    pan_distance = 820
    observation_interval = .08

    def __init__(self, app, reader, scope):
        self.app = app
        self.reader = reader
        self.scope = scope
        self.length = 0
        self.capacity = None
        self.frame = {}
        self.left_station = False
        self.reading_garage = False
        self.wait_stats = {}

    def record_failure(self, error):
        """Record at the action boundary while the failing observation is still available."""
        self.scope.checkpoint()
        try:
            logger.warning("[TrainFormation] phase=failed %s", json.dumps({
                "error": str(error), "wait": self.wait_stats, "observation": self.frame,
                "vision": self.reader.diagnostics,
            }, ensure_ascii=False, default=str))
            self.reader.save_failure(error, "train_formation")
        except Exception as exc:
            self.scope.checkpoint()
            logger.warning("[TrainFormation] evidence_failed error=%s", exc)

    def fail(self, message):
        raise StopTaskException(message, success=False, details={
            "code": "formation_read_incomplete", "page_state": self.frame.get("page", "unknown"),
        })

    def observe(self, contents):
        self.frame = self.reader.observe(read_cars=contents and not self.reading_garage, view_only=True,
                                         read_garage=self.reading_garage)

    def wait(self, message, key, *, contents=False):
        """Accept the same positive observation on two successive captures."""
        started = business_monotonic(time.monotonic)
        deadline = started + (18 if contents else 8)
        pages, checks, issues = Counter(), Counter(), Counter()
        self.wait_stats = dict(condition=message, pages=pages, checks=checks, issues=issues)
        previous = None
        previous_frame = None
        while True:
            self.scope.checkpoint()
            self.observe(contents)
            value = key(self.frame)
            frame_id = self.frame.get("frame_id")
            pages[self.frame["page"]] += 1
            if value is None:
                check = "not_ready"
                probes = getattr(self.reader, "diagnostics", {})
                if "capture_error" in probes:
                    issues["capture_error"] += 1
                else:
                    for field in ("reason", "train_length_error", "cars_error"):
                        if field in probes:
                            issues[probes[field]] += 1
            elif previous is None:
                check = "first_hit"
            elif value != previous:
                check = "value_changed"
            elif frame_id == previous_frame:
                check = "same_frame"
            else:
                check = "confirmed"
            checks[check] += 1
            now = business_monotonic(time.monotonic)
            if check == "confirmed" or now >= deadline:
                self.wait_stats.update(elapsed_ms=round((now - started) * 1000), last_check=check,
                                       previous_frame_id=previous_frame, previous=previous, current=value)
            if check == "confirmed":
                logger.info("[TrainFormation] phase=confirmed elapsed_ms=%s pages=%s checks=%s issues=%s "
                            "frame_id=%s value=%s", self.wait_stats["elapsed_ms"], dict(pages),
                            dict(checks), dict(issues), frame_id, value)
                return value
            previous, previous_frame = value, frame_id
            if now >= deadline:
                self.fail(message)
            self.scope.sleep(self.observation_interval)

    def click(self, point):
        self.scope.checkpoint()
        self.app.click(x=point[0], y=point[1])

    def _wait_for_button(self, page, button):
        self.wait(f"未确认编组控件 {button}。", lambda f: f["buttons"].get(button) if f["page"] == page else None,
                  contents=button == "garage_all")

    def click_button(self, page, button):
        self._wait_for_button(page, button)
        self.click(self.frame["buttons"][button])

    def _open_page(self, source, button, dest, ready, *, contents=False, retries=2, failure_message=None):
        """A visible button can still ignore input during its entrance animation."""
        message = failure_message or f"未能确认从 {source} 打开 {dest}。"
        left_source = False
        for attempt in range(retries + 1):
            logger.info("[TrainFormation] phase=open source=%s target=%s button=%s point=%s attempt=%s/%s",
                        source, dest, button, self.frame["buttons"][button], attempt + 1, retries + 1)
            self.click(self.frame["buttons"][button])
            retry_after = business_monotonic(time.monotonic) + .65

            def outcome(f):
                nonlocal left_source
                page = f["page"]
                if page not in (source, "unknown"):
                    left_source = True
                if page == dest:
                    value = ready(f)
                    return (dest, value) if value is not None else None
                if (page == source and not left_source and attempt < retries
                        and business_monotonic(time.monotonic) >= retry_after):
                    point = f["buttons"].get(button)
                    return (source, point) if point else None
                return None

            self.wait(message, outcome, contents=contents)
            if self.frame["page"] == dest:
                return

    def read_train_size(self):
        self.wait("无法读取列车节数和上限。", lambda f: (f["train_length"], f["train_capacity"])
                  if f["page"] == VIEW and f["train_length"] and f["train_capacity"] else None,
                  contents=True)
        return self.frame["train_length"], self.frame["train_capacity"]

    @staticmethod
    def _visible_cars(f, page, check_length, previous_numbers=()):
        if f["page"] != page or not f["cars"] or (check_length and not f["train_length"]):
            return None
        # The bridge may deliver a fresh frame of the old viewport just after a drag.
        if previous_numbers and tuple(c["number"] for c in f["cars"]) == previous_numbers:
            return None
        cars = [(c["number"], c["name"], c["point"], c.get("template_name")) for c in f["cars"]]
        return (f["train_length"], cars) if check_length else cars

    def read_cars(self, page, *, check_length=False, previous_numbers=()):
        self.wait("无法稳定识别编组中的节号、车型或列车节数。",
                  lambda f: self._visible_cars(f, page, check_length, previous_numbers), contents=True)
        if check_length and self.frame["train_length"] != self.length:
            self.fail(f"编组浏览期间的列车节数不一致，先后读到 {self.length} 和 {self.frame['train_length']} 节。")

    def pan(self, y, delta, *, duration=.25, hold=_FORMATION_DRAG_HOLD_SECONDS):
        # A moving gesture in the scroll area avoids holding a carriage to reorder it.
        # Pause at the endpoint before releasing to stop the carousel's inertia.
        self.scope.checkpoint()
        self.app.drag(640 - delta // 2, y, 640 + delta // 2, y,
                      duration=duration, hold_before_release_sec=hold)

    def read_formation(self, page, *, check_length=False, first_view_ready=False):
        names = {}

        def record_visible():
            visible = set()
            for car in self.frame["cars"]:
                number, name = car["number"], car["name"]
                if car.get("template_name") and car["template_name"] != name:
                    self.fail(f"第 {number} 节的车型识别有冲突，读到「{name}」和「{car['template_name']}」。")
                if not 1 <= number <= self.length:
                    self.fail(f"识别到第 {number} 节车厢，超出本次编组的 {self.length} 节。")
                if number in visible or (number in names and names[number] != name):
                    self.fail(f"第 {number} 节车厢的识别结果有冲突。")
                visible.add(number)
                names[number] = name
            low, high = min(visible), max(visible)
            if len(visible) != high - low + 1:
                self.fail(f"当前视口中第 {low} 至 {high} 节的节号不连续。")
            if [car["number"] for car in self.frame["cars"]] != list(range(high, low - 1, -1)):
                self.fail("当前视口的节号与车厢排列顺序不一致。")
            return low, high

        if not first_view_ready:
            self.read_cars(page, check_length=check_length)
        low, high = record_visible()
        ends = (1, self.length) if low - 1 <= self.length - high else (self.length, 1)
        for end in ends:
            while end not in names:
                previous_low, previous_high = low, high
                previous_numbers = tuple(car["number"] for car in self.frame["cars"]) if check_length else ()
                delta = -self.pan_distance if end == 1 else self.pan_distance
                self.pan(391, delta)
                self.read_cars(page, check_length=check_length, previous_numbers=previous_numbers)
                low, high = record_visible()
                if high < previous_low - 1 or low > previous_high + 1:
                    self.fail("相邻视口之间有未确认的车厢节号。")
                if (end == 1 and low >= previous_low) or (end == self.length and high <= previous_high):
                    self.fail(f"无法继续向第 {end} 节读取编组。")
        if len(names) != self.length:
            self.fail(f"仅识别到 {len(names)} 节，界面列车节数为 {self.length}。")
        return [names[number] for number in range(1, self.length + 1)]

    def read_from_station(self) -> list[str]:
        self.wait("无法确认编组任务的起始页面。", lambda f: (f["page"], f["buttons"].get("maintenance"))
                  if f["page"] != "unknown" else None)
        if self.frame["page"] != "station" or not self.frame["buttons"].get("maintenance"):
            self.fail("读取列车编组需要从站场主界面开始。")
        self.left_station = True
        self._open_page("station", "maintenance", "maintenance", lambda f: f["buttons"].get("formation"))
        self._open_page("maintenance", "formation", VIEW,
                        lambda f: self._visible_cars(f, VIEW, True), contents=True)
        self.length = self.frame["train_length"]
        self.capacity = self.frame.get("train_capacity")
        return self.read_formation(VIEW, check_length=True, first_view_ready=True)

    def show_all_cards(self, page):
        if not self.frame["all_selected"]:
            self.click_button(page, "garage_all")
            self.wait("无法切到全部车厢。", lambda f: True if f["page"] == page and f["all_selected"] else None)

    def _garage_view(self, expected_size=None):
        def inventory(f):
            size = f["garage_used"], f["garage_capacity"]
            cards = tuple((c["point"][0], c["name"] if c["name"] in CARRIAGE_NAMES else None) for c in f["garage"])
            if (f["page"] == VIEW and f["all_selected"] and None not in size
                    and len(cards) <= size[0] and (cards or size[0] == 0)
                    and (expected_size is None or size == expected_size)):
                return size, cards
            return None

        self.wait("无法稳定读取全部车厢列表或车库容量。", inventory, contents=True)
        return inventory(self.frame)

    def read_garage(self):
        self.reading_garage = True
        try:
            self.observe(True)
            self.show_all_cards(VIEW)
            size, cards = self._garage_view()
            used, capacity = size
            slots = {}
            start = 0

            def record():
                for index, (_, name) in enumerate(cards, start):
                    previous = slots.setdefault(index, name)
                    if previous and name and previous != name:
                        self.fail("相邻车库视口对同一位置的车型识别有冲突。")
                    if name:
                        slots[index] = name
                if len(slots) > used:
                    self.fail("读到的车库位置数超过界面显示的车厢数量。")
                return len(slots) == used and all(slots.values())

            if record():
                return list(slots.values()), used, capacity
            for direction in (-1, 1):
                stationary = 0
                for _ in range(used * 5 + 4):
                    self.pan(601, direction * _GARAGE_DRAG, duration=.36, hold=.18)
                    self.scope.sleep(.25)
                    _, visible = self._garage_view(size)
                    alignment = _garage_alignment(cards, visible, direction)
                    if alignment is None:
                        self.fail("无法确认相邻车库视口的重叠位置。")
                    offset, shift = alignment
                    start += offset
                    cards = visible
                    if record():
                        return list(slots.values()), used, capacity
                    stationary = stationary + 1 if abs(shift) <= 2 else 0
                    if stationary == 2:
                        break
            recognized = sum(name is not None for name in slots.values())
            self.fail(f"车库显示 {used} 节，仅确认了 {recognized} 节的车型。")
        finally:
            self.reading_garage = False


class _CarriageChange(TrainFormationBrowser):
    pan_distance = 585
    observation_interval = .15

    def __init__(self, app, reader, scope, unload_type, unload_count, install_type, install_count):
        super().__init__(app, reader, scope)
        self.unload_type = unload_type
        self.unload_count = unload_count
        self.install_type = install_type
        self.install_count = install_count
        self.unloaded = 0
        self.installed = 0
        self.draft_touched = False
        self.apply_attempted = False
        self.completion_banner_seen = False

    def fail(self, message, *, code="formation_change_unconfirmed"):
        raise StopTaskException(message, success=False, details={
            "code": code,
            "page_state": self.frame.get("page", "unknown"),
            "unload_type": self.unload_type, "unload_count": self.unload_count,
            "install_type": self.install_type, "install_count": self.install_count,
            "draft_unloaded_count": self.unloaded, "draft_installed_count": self.installed,
            "draft_touched": self.draft_touched, "apply_attempted": self.apply_attempted,
        })

    def observe(self, contents):
        self.frame = self.reader.observe(read_cars=contents)
        if self.apply_attempted and self.frame["completed"]:
            self.completion_banner_seen = True

    def navigate(self):
        self.wait("无法确认编组任务的起始页面。", lambda f: f["page"] if f["page"] != "unknown" else None)
        failure_message = "打开列车整备或编组页面失败。"
        if self.frame["page"] == "station":
            self._wait_for_button("station", "maintenance")
            self._open_page("station", "maintenance", "maintenance", lambda _: True,
                            retries=1, failure_message=failure_message)
        if self.frame["page"] == "maintenance":
            self.click_button("maintenance", "formation")
            self.wait(failure_message, lambda f: VIEW if f["page"] == VIEW else None)
        if self.frame["page"] != VIEW:
            self.fail("请先完成或取消当前编组编辑，再读取编组。")

    def pan(self, y, delta, *, hold=_FORMATION_DRAG_HOLD_SECONDS):
        super().pan(y, delta, duration=.36, hold=hold)
        self.scope.sleep(.25)

    def find_car(self, page, number):
        previous = None
        for _ in range(self.length + 1):
            cars = self.frame["cars"]
            matches = [car for car in cars if car["number"] == number]
            if len(matches) == 1:
                return matches[0]
            numbers = tuple(sorted(car["number"] for car in cars))
            if not numbers or numbers == previous or numbers[0] <= number <= numbers[-1]:
                break
            previous = numbers
            # Higher numbers lie to the left, so move the train to the right.
            self.pan(391, 585 if number > numbers[-1] else -585)
            self.read_cars(page)
        self.fail(f"未能定位第 {number} 节车厢。")

    def find_unload(self):
        self.read_cars(EDIT)
        for number in range(self.length, PROTECTED_HEAD_CARRIAGE_COUNT, -1):
            car = self.find_car(EDIT, number)
            if car["name"] == self.unload_type and car["unload"] is not None:
                return car
        self.fail(f"列车上未找到可卸下的「{self.unload_type}」。")

    @staticmethod
    def _garage_inventory(frame, page, used=None, expected_cards=None):
        observed_used, capacity = frame["garage_used"], frame["garage_capacity"]
        if frame["page"] != page or observed_used is None or capacity is None:
            return None
        all_selected = frame["all_selected"]
        cards = tuple((card["name"], card["point"]) for card in frame["garage"])
        if used is not None:
            # The draft can change while the counter still shows the saved inventory.
            names = Counter(name for name, _ in cards)
            if len(cards) > used:
                return None
            complete = expected_cards is not None and all_selected and len(cards) == used
            if expected_cards is not None and all_selected and not names <= expected_cards:
                return None
            if complete and names != expected_cards:
                return None
            if observed_used != used and not complete:
                return None
        return observed_used, capacity, all_selected, cards

    def garage(self, page, used=None, expected_cards=None):
        self.wait("未确认车库数量或车厢装卸结果。",
                  lambda f: self._garage_inventory(f, page, used, expected_cards), contents=True)

    def find_card(self, page, used, expected_cards):
        self.show_all_cards(page)
        self.garage(page, used, expected_cards)
        # The user may already have scrolled the garage. Search both directions.
        # Identical adjacent carriages cannot serve as a scroll-end marker.
        for delta in (-620, 620):
            for step in range(used + 1):
                cards = self.frame["garage"]
                for card in cards:
                    if card["name"] == self.install_type:
                        return card["point"]
                if used <= len(cards):
                    self.fail(f"车库中没有可识别的「{self.install_type}」。")
                if step == used:
                    break
                self.pan(601, delta, hold=.14)
                self.garage(page, used, expected_cards)
        self.fail(f"未能在车库定位「{self.install_type}」。")

    def _edit_carriage(self, unloading, used, garage_cards):
        kind, delta = (self.unload_type, 1) if unloading else (self.install_type, -1)
        expected_used = used + delta
        expected_cards = garage_cards.copy() if garage_cards is not None else None
        if expected_cards is not None:
            expected_cards[kind] += delta

        if unloading:
            car = self.find_unload()
            number, point = car["number"], car["unload"]
        else:
            number, point = None, self.find_card(EDIT, used, garage_cards)

        def draft_state(frame):
            inventory = self._garage_inventory(frame, EDIT, used, garage_cards)
            if inventory is None:
                return None
            observed_used, capacity, all_selected, cards = inventory
            if not all_selected or (used and not cards) or not frame["cars"]:
                return None
            return (observed_used, capacity, tuple(name for name, _ in cards),
                    tuple((car["number"], car["name"]) for car in frame["cars"]))

        before = draft_state(self.frame)
        result_seen = False
        for attempt in range(_CARRIAGE_EDIT_RETRIES + 1):
            self.draft_touched = True
            self.click(point)
            retry_after = business_monotonic(time.monotonic) + _CARRIAGE_EDIT_RETRY_DELAY

            def outcome(frame):
                nonlocal result_seen
                inventory = self._garage_inventory(frame, EDIT, expected_used, expected_cards)
                if inventory is not None:
                    result_seen = True
                    return "confirmed", inventory
                # A transient view of the expected result can precede the settled draft.
                if (result_seen or attempt == _CARRIAGE_EDIT_RETRIES or before is None
                        or business_monotonic(time.monotonic) < retry_after or draft_state(frame) != before):
                    return None
                if unloading:
                    target = next((car["unload"] for car in frame["cars"]
                                   if car["number"] == number and car["name"] == kind and car["unload"]), None)
                else:
                    target = next((card["point"] for card in frame["garage"] if card["name"] == kind), None)
                return ("retry", target) if target is not None else None

            status, observation = self.wait("未确认车库数量或车厢装卸结果。", outcome, contents=True)
            if status == "confirmed":
                return expected_used, expected_cards
            point = observation
            logger.info("[TrainFormation] %s「%s」后车库和可见编组仍为原状态，补点 %s/%s，坐标 %s。",
                        "卸下" if unloading else "装上", kind, attempt + 1, _CARRIAGE_EDIT_RETRIES, point)

    def plan_edits(self, original, train_capacity, garage_used, garage_capacity, garage_cards):
        if self.unload_count:
            available = original[PROTECTED_HEAD_CARRIAGE_COUNT:].count(self.unload_type)
            if self.unload_count > available:
                self.fail(f"列车上只有 {available} 节「{self.unload_type}」可卸下，请求卸下 {self.unload_count} 节。",
                          code="formation_preflight_mounted")
        final_length = self.length - self.unload_count + self.install_count
        final_used = garage_used + self.unload_count - self.install_count
        if final_length > train_capacity:
            self.fail(f"换厢后需要 {final_length} 节，列车上限是 {train_capacity} 节。",
                      code="formation_preflight_train_limit")
        if final_used > garage_capacity:
            self.fail(f"换厢后需要 {final_used} 个车库位置，车库容量是 {garage_capacity}。",
                      code="formation_preflight_garage_limit")
        stock = garage_used if garage_cards is None else garage_cards[self.install_type]
        if self.install_count > stock:
            self.fail(f"车库中可供装上的「{self.install_type}」数量不足，需要 {self.install_count} 节。",
                      code="formation_preflight_stock")

        # Prefer unloading first. A full garage can require freeing a space
        # by installing a carriage before the next one can be unloaded.
        order = []
        remaining_unload, remaining_install = self.unload_count, self.install_count
        length = self.length
        while remaining_unload or remaining_install:
            if remaining_unload and garage_used < garage_capacity:
                order.append("unload")
                remaining_unload -= 1
                length -= 1
                garage_used += 1
            elif remaining_install and length < train_capacity and garage_used > 0:
                order.append("install")
                remaining_install -= 1
                length += 1
                garage_used -= 1
            else:
                self.fail("当前列车和车库没有完成这批装卸所需的空位。",
                          code="formation_preflight_no_free_slot")
        return order

    def run(self):
        self.navigate()
        self.length, train_capacity = self.read_train_size()
        original = self.read_formation(VIEW)
        self.show_all_cards(VIEW)
        self.garage(VIEW)
        used = self.frame["garage_used"]
        garage_capacity = self.frame["garage_capacity"]
        garage_cards = None
        if len(self.frame["garage"]) == used:
            garage_cards = Counter(card["name"] for card in self.frame["garage"])
        order = self.plan_edits(original, train_capacity, used, garage_capacity, garage_cards)
        if self.install_count:
            self.find_card(VIEW, used, garage_cards)

        self.click_button(VIEW, "edit")
        self.garage(EDIT, used, garage_cards)
        self.show_all_cards(EDIT)
        for edit in order:
            unloading = edit == "unload"
            used, garage_cards = self._edit_carriage(unloading, used, garage_cards)
            if unloading:
                self.length -= 1
                self.unloaded += 1
            else:
                self.length += 1
                self.installed += 1

        expected = Counter(original)
        expected[self.unload_type] -= self.unload_count
        expected[self.install_type] += self.install_count
        draft = self.read_formation(EDIT)
        head_size = PROTECTED_HEAD_CARRIAGE_COUNT
        if draft[:head_size] != original[:head_size]:
            self.fail(f"草稿中的前 {head_size} 节固定车厢发生变化，已停在编辑页。")
        if Counter(draft) != +expected:
            self.fail("草稿中的车型或数量与请求不符，已停在编辑页。")
        self.wait("未确认应用按钮。", lambda f: f["buttons"].get("apply") if f["page"] == EDIT else None)
        # Once submitted, observe the result without sending another apply.
        self.apply_attempted = True
        self.click(self.frame["buttons"]["apply"])
        self.wait("已点击应用，未能确认编组已保存。",
                  lambda f: self.length if f["page"] == VIEW and f["train_length"] == self.length else None,
                  contents=True)
        if self.read_formation(VIEW) != draft:
            self.fail("已返回编组浏览页，但保存后的编组与提交的草稿不符。")
        return _change_result(self.unload_type, self.unloaded, self.install_type, self.installed,
                              page_state=VIEW, completion_banner_seen=self.completion_banner_seen,
                              train_capacity=train_capacity, garage_free_slots=garage_capacity - used)


@action_info(name="resonance_pc.replace_train_carriage", public=True, read_only=False,
             description="同车型先抵消重叠数量，仅执行剩余装卸，应用后核对编组并返回站场主界面。")
@requires_services(app="plans/aura_base/app", vision="plans/aura_base/vision", ocr="plans/aura_base/ocr")
def replace_train_carriage(unload_type: str, unload_count: int, install_type: str, install_count: int,
                           app=None, vision=None, ocr=None) -> dict:
    for name, value in (("unload_type", unload_type), ("install_type", install_type)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} 必须是游戏中完整的车厢名称。")
    for name, value in (("unload_count", unload_count), ("install_count", install_count)):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} 必须是非负整数。")
    unload_type, install_type = unload_type.strip(), install_type.strip()
    if unload_type == install_type:
        overlap = min(unload_count, install_count)
        unload_count -= overlap
        install_count -= overlap

    if unload_count == 0 and install_count == 0:
        return _change_result(unload_type, 0, install_type, 0, page_state="unchanged")
    scope = OperationScope(parent=current_operation_scope(), target=getattr(app, "target_runtime", None))
    with scope.activate():
        resonance_pc_require_client_resolution(app=app)
        change = _CarriageChange(app, TrainFormationVision(app, vision, ocr), scope,
                                 unload_type, unload_count, install_type, install_count)
        try:
            saved = change.run()
        except Exception as exc:
            change.record_failure(exc)
            raise
        receipt = (f"换厢已保存并核对，卸下「{unload_type}」{saved['unloaded_count']} 节，"
                   f"装上「{install_type}」{saved['installed_count']} 节。")
        logger.info("[TrainFormation] %s", receipt)
        try:
            home = city_trade_flow_pc_actions.resonance_pc_go_city_main_direct(app=app, vision=vision)
            if home.get("success") is not True or home.get("page_state") != "city_main":
                raise RuntimeError("未确认站场主界面的启程按钮。")
        except Exception as exc:
            raise StopTaskException(
                receipt + "返回站场主界面未确认，请仅补执行返回，不要重复装卸。",
                success=False, cause=exc, details={
                    **saved, "success": False, "formation_saved": True,
                    "page_state": "unknown", "last_confirmed_page_state": VIEW,
                    "code": "formation_saved_return_unconfirmed",
                    "navigation_error": str(exc), "navigation_code": getattr(exc, "code", None),
                },
            ) from exc
        return {**saved, "page_state": home["page_state"]}
