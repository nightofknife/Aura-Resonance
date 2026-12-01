"""Screen and input adapters for a freight run; business receipts come from the actions."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from plans.aura_base.src.services.vision_service import VisionService
from plans.resonance_pc.src.actions import _freight_passenger_session as session
from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as flow
from plans.resonance_pc.src.actions import city_travel_pc_actions as travel
from plans.resonance_pc.src.actions import passenger_pc_actions as passenger
from plans.resonance_pc.src.actions import sparkling_water_pc_actions as water
from tests.unit.test_resonance_pc_sparkling_water_runtime import ReplayApp, saved_player


class FreightScreens:
    """Supply passenger screen crops, a road horn, and the expected overlay after travel."""

    def __init__(self, vision, game):
        self.game = game
        self.road_seen = False
        self.settlement = False
        self.dismissed = False
        self.recruited = False
        self.horn = tuple(travel._TRAVEL_HORN_REGION)
        self.overlay = tuple(travel._PASSENGER_ARRIVAL_REGION)
        self.station = tuple(travel._ARRIVAL_BUTTON_REGION)
        self.templates = {area: vision.load_template_image(travel._PLAN_ROOT / path) for area, path in (
            (self.horn, travel._TRAVEL_HORN_TEMPLATE),
            (self.overlay, travel._PASSENGER_ARRIVAL_TEMPLATE),
            (travel.VISIT_REGION, "templates/navigation/city/visit_entry.png"),
            (tuple(passenger._MAIN_SCREEN_REGION), passenger._MAIN_SCREEN_TEMPLATE))}
        self.management = {tuple(area): vision.load_template_image(travel._PLAN_ROOT / path) for area, path in (
            (passenger._SCORE_MARKER_REGION, passenger._SCORE_MARKER_TEMPLATE),
            (passenger._DESTINATION_MARKER_REGION, passenger._DESTINATION_MARKER_TEMPLATE),
            (passenger._DISPATCH_MARKER_REGION, passenger._DISPATCH_MARKER_TEMPLATE))}
        self.banner = vision.load_template_image(Path("tests/fixtures/passenger_recruitment/success_banner.png"))

    def dispatch(self, **kwargs):
        self.road_seen = False
        self.dismissed = False
        self.settlement = self.game["travel_index"] == 0
        return {"clicked": True}

    def capture(self, *, rect):
        image = np.full((rect[3], rect[2], 3), 35, dtype=np.uint8)
        template = self.management.get(rect)
        if rect == tuple(passenger._RECRUIT_SUCCESS_REGION) and self.recruited:
            template = self.banner
        if rect == self.horn or (self.road_seen and not self.dismissed and
                                 rect == (self.overlay if self.settlement else travel.VISIT_REGION)):
            template = self.templates[rect]
        if rect == tuple(passenger._MAIN_SCREEN_REGION) and self.dismissed:
            template = self.templates[rect]
        if template is not None:
            h, w = template.shape[:2]
            image[:h, :w] = template
        if rect == self.horn:
            self.road_seen = True
        return SimpleNamespace(success=True, image=image)

    def click(self, *, x, y):
        if (x, y) == (700, 500):  # Confirm the quoted flyers at the amount prompt.
            self.game["passenger_stock"] -= self.game["passenger_used"]
            self.recruited = True
        elif (x, y) == tuple(passenger._SAFE_EXIT_POINT):
            self.dismissed = True
            self.recruited = False
        else:
            raise AssertionError(f"Unexpected simulated game input {(x, y)}")


def replay_game(monkeypatch, tmp_path, game, water_fails):
    vision = VisionService()
    screens = FreightScreens(vision, game)
    # The normal session and recruitment action calculate their own confirmed net debit.
    monkeypatch.setattr(session, "_recruit_passengers_by_flyer", passenger._recruit_passengers_by_flyer)
    monkeypatch.setattr(passenger, "_open_recruitment_hub_from_score", lambda *a, **kw: {})
    monkeypatch.setattr(passenger, "_click_template_required", lambda *a, **kw: None)
    monkeypatch.setattr(passenger, "_select_rightmost_dispatch", lambda *a: {"selected": True})
    monkeypatch.setattr(passenger, "_read_maximum_flyer_quote", lambda *_:
                        {"selected": 70, "stock": game["passenger_stock"], "confirm": {"center": [700, 500]}})
    monkeypatch.setattr(passenger, "_capture_text_items", lambda *_, **__:
                        [{"text": str(game["passenger_stock"])}])
    monkeypatch.setattr(passenger, "_select_destination_city", lambda name, *a, **kw: {"city": name})
    # The real marker/closure checks operate on the replay frames. The game
    # action does not read income and therefore returns nullable amounts.
    monkeypatch.setattr(session, "resonance_pc_enter_city_and_settle_passengers",
                        passenger.resonance_pc_enter_city_and_settle_passengers)

    monkeypatch.setattr(travel, "_native_navigation_context", lambda *a: None)
    monkeypatch.setattr(travel, "_open_intercity_map", lambda *a: None)
    monkeypatch.setattr(travel, "resonance_pc_select_intercity_destination",
                        lambda **kw: {"to_city_name": kw["to_city_name"], "mode": "replay"})
    monkeypatch.setattr(travel, "_wait_and_click_go_destination", screens.dispatch)
    monkeypatch.setattr(travel, "_wait_departure_gate", lambda **kw: {"state": "confirm_clicked"})
    monkeypatch.setattr(travel, "read_departure_fatigue", lambda *a, **kw: {
        "success": True, "current_fatigue": game["current_fatigue"], "max_fatigue": 1000,
        "source": "departure_map", "reason": "stable"})
    monkeypatch.setattr(travel, "_sleep_with_cancel", lambda _: None)

    def travel_leg(**kwargs):
        receipt = travel.resonance_pc_intercity_depart_and_wait(**kwargs)
        game["current_fatigue"] += game["travel_costs"][game["travel_index"]]
        game["travel_index"] += 1
        return receipt

    monkeypatch.setattr(flow, "resonance_pc_intercity_depart_and_wait", travel_leg)
    store = PersistentDataService(tmp_path)
    store.set("user-info.json", [], saved_player(remaining=game["local_quota"]))

    class WaterScreens(ReplayApp):
        def click(self, x, y, *args, **kwargs):
            old_page = self.page
            super().click(x, y, *args, **kwargs)
            if old_page == "animation":
                game["current_fatigue"] -= 50
                game["local_quota"] = self.remaining
            elif water_fails and old_page == "drink_menu" and self.page == "animation" and self.completed == 1:
                self.failed_capture = True

    water_screens = WaterScreens()
    # Only the navigation into the Cape rest area and its city identity are
    # stubbed. All three drink screens, input verification, and persistence
    # use the game's saved UI crops and the real drink action.
    monkeypatch.setattr(water, "enter_resolved_city_shop",
                        lambda *a, **kw: setattr(water_screens, "page", "rest_menu"))
    monkeypatch.setattr(flow, "resonance_pc_read_city_name_on_city_panel", lambda **kw:
                        {"city_key": "cape_city" if water_screens.page == "city_panel" else None})
    monkeypatch.setattr(water, "asyncio", SimpleNamespace(
        sleep=lambda delay: asyncio.sleep(0), to_thread=asyncio.to_thread, CancelledError=asyncio.CancelledError))

    async def drink(**kwargs):
        vision._loop = asyncio.get_running_loop()
        return await water.resonance_pc_drink_sparkling_water_from_city_panel(**{**kwargs, "app": water_screens})

    monkeypatch.setattr(flow, "resonance_pc_drink_sparkling_water_from_city_panel", drink)
    return dict(app=screens, vision=vision, persistent_data=store), water_screens, store
