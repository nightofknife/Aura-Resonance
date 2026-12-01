"""Bounded screen navigation shared by the order-station tasks."""
from __future__ import annotations

import cv2

from ....aura_base.src.services.interaction_service import InteractionError
from . import _reforming_center_clicks as clicks
from . import _reforming_order_vision as ui


class OrderError(clicks.CheckedClickError):
    pass


class OrderRuntime:
    def __init__(self, app, ocr, journal=None):
        self.app, self.ocr = app, ocr
        self.journal = journal
        self.output = {"success": False, "status": "failed", "reason": "", "orders": [],
                       "delivered": [], "started": [], "accepted": [], "claimed": [], "skipped": [],
                       "attempted": [], "delivery_recovery":{}, "returned_to_overview": False, "page_after": None}
        self.incomplete = False

    def frame(self):
        return clicks.read_frame(self.app)

    def click(self, point, key):
        if not point:
            raise OrderError("control_unconfirmed", {"control": key})
        if key in {"deliver_normal","submit_weekly_quantity","accept_weekly_order","claim_weekly_reward",
                   "start_procurement","claim_procurement"}:
            # Keep the submission even when the native follow-up is unreadable.
            # Consumers can distinguish an unconfirmed write from no attempt.
            self.output["attempted"].append(key)
        clicks.send_click(self.app, point, {"control": key})
        clicks._sleep(.4)

    def wait(self, probe):
        return clicks.wait_confirmed(self.app, probe, timeout_sec=8, poll_sec=.3, consecutive=1)

    def stable_page(self, *expected):
        return clicks.wait_confirmed(self.app, lambda image: (
            page if (page := ui.page(image)) in expected else None),
            timeout_sec=10, poll_sec=.35, consecutive=2)

    def open_shortcut(self, expected):
        """Return False only before sending input, while still on the ordinary overview."""
        key = expected+"_shortcut"
        for attempt in range(2):
            frame = self.frame()
            if ui.page(frame) != "overview":
                raise OrderError("ordinary_overview_required")
            point = ui.click_target(frame,key)
            if not point:
                return False
            if attempt == 0:
                first = point
                clicks._sleep(.2)
            elif max(abs(a-b) for a,b in zip(point,first)) > 2:
                return False
        self.click(point,key)
        if self.stable_page(expected) != expected:
            raise OrderError("order_shortcut_destination_unconfirmed")
        return True

    def enter(self, mode):
        if self.stable_page(mode, "station") == mode:
            return
        # Transitions can briefly reveal the destination and then fade dark.
        # Reacquire the screen and the actionable control together before input.
        def entry_observation(image):
            if ui.page(image) != "station":
                return None
            if mode == "weekly":
                availability = ui.weekly_available(image)
                if availability is False:
                    return {"locked":True}
                point = ui.weekly_entry_point(image) if availability is True else None
            else:
                marker = ui.rooms.load_catalog()["rooms"][ui.STATION]["destination_markers"][1]
                hit = ui.rooms.match_asset(image, marker)
                point = hit["center"] if hit else ui.click_target(image, "normal_entry")
            return {"point":point} if point else None
        result = clicks.wait_confirmed(self.app,entry_observation,timeout_sec=8,poll_sec=.3,consecutive=2)
        if result.get("locked"):
            raise OrderError("weekly_level_locked")
        self.click(result["point"], mode + "_entry")
        self.stable_page(mode)

    def finish(self):
        # Exit only from known pages, one verified parent transition per click.
        for _ in range(4):
            image = self.frame()
            page = ui.page(image)
            self.output["page_after"] = page
            if page == "overview":
                self.output.update(returned_to_overview=True, page_after="reforming_center_overview")
                return
            if page == "weekly_quantity":
                self.click(ui.click_target(image, "popup_cancel"), "cancel_quantity")
                self.wait(lambda frame: ui.page(frame) == "weekly")
            elif page == "reward":
                self.click(ui.reward_exit(image), "reward_exit")
                self.wait(lambda frame: ui.page(frame) in {"normal", "weekly", "procurement"})
            elif page in {"normal", "weekly", "station", "procurement"}:
                expected = "station" if page in {"normal", "weekly"} else "overview"
                self.click(ui.back(image), "return")
                self.wait(lambda frame: ui.page(frame) == expected)
            else:
                break
        raise OrderError("overview_return_unconfirmed")

    def scroll(self, mode):
        rect = (1090, 205, 1245, 530) if mode == "normal" else (655, 195, 1190, 402)
        x, y, x2, y2 = rect
        before = self.frame()
        if ui.page(before) != mode:
            raise OrderError("scroll_page_changed")
        if mode == "normal":
            start, end = (1170, 525), (1170, 240)
        else:
            start, end = (1140, 380), (805, 380)
        def gesture():
            result = self.app.drag(start_x=start[0], start_y=start[1], end_x=end[0], end_y=end[1],
                                   duration=.45, hold_before_release_sec=.12)
            return result.get("success") if isinstance(result, dict) else result
        service, scope = clicks._operation(self.app)
        try:
            service.send_input(gesture, scope=scope, point=start, bounds=(0,0,1280,720))
        except InteractionError as error:
            raise OrderError("order_list_scroll_input_failed", {"cause":error.code}) from error
        clicks._sleep(.65)
        after = self.frame()
        if ui.page(after) != mode:
            raise OrderError("scroll_destination_unknown")
        # Compare full patches, including icons. Name alone is not a slot identity.
        if cv2.absdiff(before[y:y2,x:x2], after[y:y2,x:x2]).mean() > 2.0:
            return True
        if not self.list_end(after, mode):
            raise OrderError("order_list_scroll_end_unconfirmed")
        return False

    def list_end(self, image, mode):
        if ui.page(image) != mode:
            return False
        if mode == "procurement":
            return any("追加新的订单" in text for text,_ in
                       ui.field(self.ocr,image,(533,140,1275,699),multiple=True))
        cards = ui.sidebar(self.ocr,image,mode)
        if not cards or ui.unrecognized_normal_cards(image,cards):
            return False
        # The client's normal list uses the highest level's refreshNum (8).
        # A short list must actually show clear empty gutter below the last row.
        if len(cards) == 8 and all(60 <= b["point"][1]-a["point"][1] <= 88
                                   for a,b in zip(cards,cards[1:])):
            return True
        last = cards[-1]["point"][1]+65
        if last >= 623:
            return False
        empty = image[last:672,1100:1242]
        return empty.max(axis=2).mean() < 46 and empty.std() < 14

    def choose(self, mode, card, observe):
        image = self.frame()
        if ui.page(image) != mode:
            raise OrderError("list_page_changed")
        fresh = ui.sidebar(self.ocr, image, mode)
        matches = [c for c in fresh if c["name"] == card["name"]
                   and abs(c["point"][1]-card["point"][1]) < 6]
        if len(matches) != 1:
            raise OrderError("order_card_changed")
        self.click(matches[0]["point"], "select_order")
        def selected(frame):
            if mode == "normal" and not ui.normal_selected(frame,matches[0]):
                return None
            row = observe(self.ocr, frame)
            return row if row and row["product"] == card["name"] else None
        if mode == "normal" and sum(c["name"] == card["name"] for c in fresh) > 1:
            return clicks.wait_confirmed(self.app,selected,timeout_sec=8,poll_sec=.3,consecutive=2)
        return self.wait(selected)

    def remember(self, row):
        if row not in self.output["orders"]:
            self.output["orders"].append(row)

    def record_skip(self, row, why):
        item = {"product": row.get("product"), "reason": why}
        for key in ("unlock_level","required"):
            if key in row:
                item[key] = row[key]
        if item not in self.output["skipped"]:
            self.output["skipped"].append(item)

    def after_submission(self, mode, probe):
        def evidence(frame):
            if ui.page(frame) == "reward":
                return "reward"
            return probe(frame)
        value = self.wait(evidence)
        if value == "reward":
            self.click(ui.reward_exit(self.frame()), "reward_exit")
            # A dismissed reward only exposes the UI. The caller's new
            # inventory, order list or progress remains the completion proof.
            return self.wait(lambda frame: probe(frame) if ui.page(frame) == mode else None)
        return value

    def normal(self, allowed, reserves, maximum):
        self.enter("normal")
        if self.journal and self.journal.pending:
            self._scan_normal([],{},0)
            image = self.frame()
            if not self.incomplete and ui.page(image) == "normal":
                cards = ui.sidebar(self.ocr,image,"normal")
                if not ui.unrecognized_normal_cards(image,cards):
                    self.journal.reconcile(self.output["orders"], self.recovery_sidebar(cards),
                                           ui.order_wallet(self.ocr,image))
            if self.journal.pending or not allowed or not maximum:
                return
        self._scan_normal(allowed,reserves,maximum)

    @staticmethod
    def recovery_sidebar(cards):
        # Persist visible semantic identities; a cooled slot and an unopened
        # level gate are different evidence even though both lack a product.
        return [card.get("name") or (f"锁定Lv{card['unlock_level']}" if "unlock_level" in card
                                     else card.get("state")) for card in cards]

    def _scan_normal(self, allowed, reserves, maximum):
        visit = self.journal.visit if self.journal else None
        completed = {tuple(key) for key in visit["completed"]} if visit else set()
        for _ in range(24):
            image = self.frame()
            cards = ui.sidebar(self.ocr, image, "normal")
            if ui.unrecognized_normal_cards(image, cards):
                self.incomplete = True
            visible = ui.normal(self.ocr, image)
            if not cards and visible and visible["state"] == "cooldown":
                self.remember(visible)
            elif not cards:
                raise OrderError("order_list_unreadable")
            changed = False
            for card in cards:
                if card["name"] is None:
                    self.record_skip(card, card["state"])
                    continue
                row = self.choose("normal", card, ui.normal)
                self.remember(row)
                name = row["product"]
                if name not in allowed or (self.journal and self.journal.remaining(maximum) == 0) or maximum == 0:
                    continue
                if row["state"] != "deliverable" or row["owned"]-row["required"] < reserves.get(name, 0):
                    self.record_skip(row, "insufficient_or_reserved")
                    continue
                # Two orders can have the same product and quantity. Never treat
                # that as a durable ID after a delivery reorders the sidebar.
                identity = (name, row["required"])
                if identity in completed:
                    self.record_skip(row, "already_attempted_this_visit")
                    continue
                image = self.frame()
                if ui.normal(self.ocr, image) != row:
                    raise OrderError("normal_order_changed")
                before_cards = ui.sidebar(self.ocr,image,"normal")
                before_names = [c["name"] for c in before_cards]
                point = ui.click_target(image,"deliver",(896,574,170,102))
                if not point:
                    raise OrderError("control_unconfirmed",{"control":"deliver_normal"})
                if not self.journal:
                    raise OrderError("normal_delivery_journal_required")
                sidebar = [] if ui.unrecognized_normal_cards(image,before_cards) else self.recovery_sidebar(before_cards)
                self.journal.reserve(row,sidebar,ui.order_wallet(self.ocr,image),maximum)
                self.click(point, "deliver_normal")
                completed.add(identity)
                def updated(frame):
                    after = ui.normal(self.ocr, frame)
                    if not after:
                        return None
                    if after["state"] == "cooldown":
                        return "cooldown"
                    if (after["product"] == name and after["owned"] == row["owned"]-row["required"]):
                        return "inventory_changed"
                    if after["product"] != name:
                        cards_after = ui.sidebar(self.ocr,frame,"normal")
                        after_names = [c["name"] for c in cards_after]
                        if (len(after_names) == len(before_names) and after_names.count(name) < before_names.count(name)
                                and not ui.unrecognized_normal_cards(frame,cards_after)):
                            return "order_replaced"
                    return None
                evidence = self.after_submission("normal", updated)
                self.journal.confirm(evidence)
                self.output["delivered"].append({**row, "evidence": evidence})
                changed = True
                break
            if not changed:
                # All eight slots can be visible in the 720p viewport.
                if self.list_end(self.frame(),"normal") or not self.scroll("normal"):
                    return
        self.incomplete = True
