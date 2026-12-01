"""One explicitly requested product batch, through ordinary room and editor controls."""
from __future__ import annotations

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope

from . import _prison_product_schedule_ui as ui
from . import _reforming_center_clicks as clicks
from . import _raw_workshop_ui as overview
from .city_trade_flow_pc_actions import resonance_pc_tap_back_once
from .product_collection_pc_actions import _cancelled
from .reforming_center_navigation_pc_actions import resonance_pc_open_reforming_center_room
from .reforming_center_pc_actions import _perform_room_drag
from .runtime_preflight_pc_actions import resonance_pc_require_client_resolution


class ProductSchedule:
    def __init__(self, app, ocr, vision, room, recipe, hours, result):
        self.app, self.ocr, self.vision = app, ocr, vision
        self.room, self.recipe, self.hours = room, recipe, hours
        self.result = result
        self.slot = None

    def view(self, image):
        return ui.editor(image, self.ocr, self.room, self.recipe, self.hours, self.slot)

    def wait(self, predicate, reason):
        try:
            return clicks.wait_confirmed(self.app, lambda image: predicate(image) or None,
                                         timeout_sec=20, consecutive=2, poll_sec=.3)
        except (clicks.CheckedClickError, TimeoutError) as exc:
            raise clicks.CheckedClickError(reason) from exc

    def click(self, point, label):
        if not point:
            raise clicks.CheckedClickError(label + "_control_missing")
        record = {"control": label}
        self.result["clicks"].append(record)
        clicks.send_click(self.app, point, record)

    def enter_editor(self):
        point = ui.production_button(clicks.read_frame(self.app), self.room, self.ocr)
        self.click(point, "open_production_editor")
        self.wait(lambda im: self.view(im) is not None, "production_editor_not_confirmed")
        self.result["page_after"] = "product_editor"

    def read(self):
        view = self.view(clicks.read_frame(self.app))
        if view is None:
            raise clicks.CheckedClickError("production_editor_not_confirmed")
        return view

    def checked_view(self, test, reason):
        def seen(im):
            view = self.view(im)
            return view is not None and test(view)
        self.wait(seen, reason)

    def choose_recipe(self):
        seen = set()
        for _ in range(14):
            view = self.read()
            if view["selected_count"] != 1 or not view["selected_slot"]:
                raise clicks.CheckedClickError("selected_worker_changed")
            if view["card"]:
                if view["card_selected"]:
                    return
                self.click(ui.center(view["card"]), "choose_recipe")
                self.checked_view(lambda v: v["card_selected"], "recipe_choice_not_confirmed")
                return
            names = tuple(view["names"])
            if not names or names in seen or len(view["cards"]) < 2:
                break
            seen.add(names)
            first, last = view["cards"][0], view["cards"][-1]
            _perform_room_drag(self.app, start=ui.center(last), end=ui.center(first),
                               duration_sec=.55, hold_sec=.12)
            clicks._sleep(.45)
        raise clicks.CheckedClickError("recipe_not_seen_in_workshop")

    def schedule(self):
        view = self.read()
        if view["selected_count"] != 0:
            raise clicks.CheckedClickError("initial_selection_not_empty_or_unknown")
        if not view["idle"]:
            if view.get("unlocked_slots") and view["unassigned_slots"] == view["unlocked_slots"]:
                self.result.update(unlocked_slots=view["unlocked_slots"], unassigned_slots=view["unassigned_slots"])
                raise clicks.CheckedClickError("no_staff_assigned")
            raise clicks.CheckedClickError("staffed_idle_slot_not_confirmed")
        self.slot = view["idle"][0]
        self.result["slot_rect"] = list(self.slot)
        self.click(ui.center(self.slot), "choose_staffed_slot")
        self.checked_view(lambda v: v["selected_count"] == 1 and v["selected_slot"],
                          "staffed_slot_selection_not_confirmed")
        self.choose_recipe()
        view = self.read()
        if not view["hour_selected"]:
            self.click(view["hour"], "choose_duration")
            self.checked_view(lambda v: v["hour_selected"], "duration_choice_not_confirmed")

        def ready(v):
            return (v["selected_count"] == 1 and v["selected_slot"] and v["card_selected"]
                    and v["hour_selected"] and v["materials_ok"] and v["power_ok"] and v["confirm"])

        view = self.read()
        self.result.update(visible_materials=view["stock"], material_items=view.get("materials",[]),
                           visible_power=view["power"])
        if not ready(view):
            if view["selected_slot"] and view["selected_count"] == 1 and view["card_selected"] and view["hour_selected"]:
                if any(item["owned"] < item["required"] for item in view.get("materials",[])):
                    raise clicks.CheckedClickError("insufficient_schedule_materials")
                if view["power"] and view["power"][0] > view["power"][1]:
                    raise clicks.CheckedClickError("insufficient_schedule_power")
            raise clicks.CheckedClickError("schedule_requirements_not_confirmed")
        # Re-observe all authorizing evidence immediately before the sole submission.
        view = self.read()
        if not ready(view):
            raise clicks.CheckedClickError("schedule_requirements_changed")
        self.result["submission_attempted"] = True
        self.click(view["confirm"], "submit_schedule")
        evidence = None
        def running_here(image):
            nonlocal evidence
            evidence = ui.running_evidence(image,self.view(image),self.slot,self.recipe,self.hours)
            return "running" if evidence else None
        def outcome(image):
            if ui.physical(image,self.room,self.ocr):
                return "workshop"
            return running_here(image)
        if self.wait(outcome,"scheduled_product_not_confirmed") == "workshop":
            self.result["page_after"] = "product_workshop"
            self.enter_editor()
            self.wait(running_here,"scheduled_product_not_confirmed")
        if not evidence:
            raise clicks.CheckedClickError("scheduled_product_not_confirmed")
        self.result.update(production_verified=True, page_after="product_editor", production=evidence,
                           slot=evidence["slot"], actual_product=evidence["product"],
                           remaining_seconds=evidence["remaining_seconds"])

    def leave(self):
        image = clicks.read_frame(self.app)
        if self.view(image) is not None:
            resonance_pc_tap_back_once(wait_sec=0, app=self.app, vision=self.vision)
            self.wait(lambda im: ui.physical(im, self.room, self.ocr), "return_to_workshop_not_confirmed")
            image = clicks.read_frame(self.app)
        if not ui.physical(image, self.room, self.ocr):
            raise clicks.CheckedClickError("return_source_not_confirmed")
        resonance_pc_tap_back_once(wait_sec=0, app=self.app, vision=self.vision)
        self.wait(overview.overview_state, "return_to_overview_not_confirmed")
        self.result.update(returned_to_overview=True, page_after=ui.OVERVIEW)


@action_info(name="resonance_pc.schedule_prison_product", public=True, read_only=False,
             description="在已配人且空闲的工位安排一次指定成品、指定小时档，回读产物和运行状态。")
@requires_services(app="plans/aura_base/app", ocr="plans/aura_base/ocr",
                   vision="plans/aura_base/vision", interaction="plans/aura_base/interaction")
def resonance_pc_schedule_prison_product(room_name: str, recipe: str, duration_hours: int,
                                        app=None, ocr=None, vision=None, interaction=None):
    result = {"success": False, "status": "blocked", "reason": "", "room_name": room_name,
              "recipe": recipe, "duration_hours": duration_hours, "submission_attempted": False,
              "slot": None, "actual_product": None, "remaining_seconds": None,
              "production_verified": False, "returned_to_overview": False, "page_after": None,
              "clicks": []}
    config, reason = ui.resolve(room_name, recipe, duration_hours)
    if config is None:
        return {**result, "reason": reason}
    scope = OperationScope(240, parent=current_operation_scope(), target=getattr(app, "target_runtime", None),
                           cancel_check=_cancelled)
    with clicks.interaction_context(interaction, scope):
        resonance_pc_require_client_resolution(app=app)
        nav = resonance_pc_open_reforming_center_room(room_name, app=app, vision=vision, interaction=interaction)
        if nav.get("success") is not True or nav.get("room_entered") is not True:
            # The shared room navigator can miss the shifted blue controls when
            # "全部加速" is present. Accept only a fresh matching room and toolbar.
            if not ui.physical(clicks.read_frame(app),room_name,ocr):
                return {**result, "reason": nav.get("reason") or "room_entry_not_confirmed"}
        result["page_after"] = "product_workshop"
        run = ProductSchedule(app, ocr, vision, room_name, config, int(duration_hours), result)
        try:
            run.enter_editor()
            run.schedule()
        except (clicks.CheckedClickError, TimeoutError) as exc:
            result["reason"] = getattr(exc, "reason", "schedule_timeout")
            result["page_after"] = None
            if result["submission_attempted"]:
                result["status"] = "uncertain"
                return result
        try:
            run.leave()
        except (clicks.CheckedClickError, TimeoutError) as exc:
            result.update(status="failed", page_after=None)
            result["return_error"] = getattr(exc, "reason", "return_timeout")
            result["reason"] = result["reason"] or result["return_error"]
        if result["production_verified"] and result["returned_to_overview"]:
            result.update(success=True, status="completed")
        return result
