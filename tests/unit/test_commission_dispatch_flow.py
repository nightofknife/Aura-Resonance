"""Replay the commission shortcut, report, and return using the production interaction service."""

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from plans.aura_base.src.services.interaction_service import InteractionService
from plans.aura_base.src.services.observation_service import CaptureError, Frame, Observation, ObservationService
from plans.aura_base.src.services.vision_service import VisionService
from plans.resonance_pc.src.actions import _commission_dispatch_flow as dispatch
from plans.resonance_pc.src.actions._daily_reward_vision import DailyRewardError
from tests.interaction_clock import install_clock


PLAN = Path(__file__).resolve().parents[2] / "plans/resonance_pc"
ASSETS = PLAN / "templates/rewards/commission_dispatch"
ENTRY = (277, 410)
CLAIM = (1000, 640)
REPEAT = (775, 650)
HOME = (198, 37)
STATION = (1100, 488)
CENTERS = {
    "claim_notice": ENTRY, "visit_entry": STATION, "board_title": (498, 30), "claim_reward": CLAIM,
    "report_title": (640, 90), "repeat_dispatch": REPEAT, "patrol_running": (376, 427), "city_main": HOME,
}
PAGES = {
    "station": {"visit_entry", "claim_notice"},
    "empty_station": {"visit_entry"},
    "unknown_notice": {"visit_entry"},
    "unrelated": {"claim_notice"},
    "stale": set(),
    "claimable": {"board_title", "claim_reward", "city_main"},
    "running": {"board_title", "patrol_running", "city_main"},
    "fewer_running": {"board_title", "patrol_running", "city_main"},
    "idle": {"board_title", "city_main"},
    # The underlying patrol details can still be visible behind the report overlay.
    "report": {"board_title", "patrol_running", "city_main", "report_title", "repeat_dispatch"},
    "partial_report": {"board_title", "patrol_running", "city_main", "report_title"},
}


def paste_template_interior(pixels, name):
    path = ASSETS / f"{name}.png"
    mask_path = ASSETS / f"{name}.mask.png"
    if name == "city_main":
        path = PLAN / "templates/navigation/global/city_main.png"
        mask_path = ASSETS / "return_home.mask.png"
    with Image.open(path) as template, Image.open(mask_path) as mask:
        image = np.array(template.convert("RGB"))
        included = np.array(mask) > 0
    assert included.any()
    assert not included[[0, -1], :].any() and not included[:, [0, -1]].any()
    h, w = included.shape
    x, y = CENTERS[name]
    x -= w // 2
    y -= h // 2
    pixels[y:y+h, x:x+w][included] = image[included]


class CommissionReplay(ObservationService):
    def __init__(self, *, start="station", after_entry="claimable", after_claim="report",
                 after_repeat="running", after_home="empty_station", real_templates=False):
        super().__init__(vision=VisionService())
        self.screen = start
        self.clicks = []
        self.notice_probes = []
        self.ocr_screens = []
        self.real_templates = real_templates
        self.after_click = {
            ("station", ENTRY): after_entry,
            ("claimable", CLAIM): after_claim,
            ("report", REPEAT): after_repeat,
            ("running", HOME): after_home,
            ("idle", HOME): after_home,
        }
        self.labels = {}
        self.pixels = self.make_screen(start)
        app = SimpleNamespace(move_to=lambda *args, **kwargs: None, click=self.click)
        self.flow = dispatch.CommissionDispatchFlow(app, self, InteractionService(app, self))

    def click(self, *, x, y, button):
        point = (x, y)
        self.clicks.append(point)
        self.screen = self.after_click[self.screen, point]
        self.pixels = self.make_screen(self.screen)
        return True

    def make_screen(self, screen):
        self.labels = {}
        pixels = np.zeros((720, 1280, 3), dtype=np.uint8)
        if self.real_templates and screen in {"station", "empty_station"}:
            path = PLAN / "development/template_sources/rewards/daily/screenshots/01_city_main.png"
            with Image.open(path) as source:
                pixels = np.array(source.convert("RGB").crop((1, 31, 1281, 751)))
            if screen == "station":
                paste_template_interior(pixels, "claim_notice")
            return pixels
        if self.real_templates:
            pixels[:] = np.random.default_rng(23).integers(30, 100, size=pixels.shape, dtype=np.uint8)
            for name in PAGES[screen]:
                paste_template_interior(pixels, name)
        if screen in {"claimable", "report", "partial_report", "running", "fewer_running", "idle"}:
            count = {"idle": 0, "fewer_running": 1}.get(screen, 2)
            controls = [("当前委托队伍", (465, 57)), (f"{count}/3", (545, 57))]
            if screen in {"running", "fewer_running", "partial_report", "report"}:
                controls.extend([("立即完成", (845, 638)), ("召回", CLAIM)])
            for marker, (label, (x, y)) in enumerate(controls, 1):
                pixels[y, x] = (marker, 253, 251)
                self.labels[marker] = label
        return pixels

    def capture(self, **kwargs):
        if self.screen == "capture_failed":
            raise CaptureError(reason="frame_unavailable")
        return Frame.from_image(self.pixels, stale=self.screen == "stale")

    def recognize_all(self, image, **kwargs):
        self.ocr_screens.append(self.screen)
        assert self.labels, f"Unexpected OCR on {self.screen}"
        rows = []
        ys, xs = np.nonzero((image[:, :, 1] == 253) & (image[:, :, 2] == 251))
        for y, x in zip(ys.tolist(), xs.tolist()):
            label = self.labels[int(image[y, x, 0])]
            rows.append(SimpleNamespace(text=label, center_point=(x, y), confidence=.99))
        return SimpleNamespace(results=rows)

    def match_template(self, frame, template, **kwargs):
        name = Path(template).stem
        assert kwargs.get("mask") is not None, name
        if name == "claim_notice":
            assert kwargs.get("roi") in {None, (0, 0, 1280, 720)}
            self.notice_probes.append(frame.id)
            if self.screen == "unknown_notice":
                return Observation("unknown", frame.id, reason="recognition_failed")
        if self.real_templates:
            return super().match_template(frame, template, **kwargs)
        point = CENTERS[name] if name in PAGES[self.screen] else None
        return Observation("present" if point else "absent", frame.id, client_center=point)


def test_match_center_without_visible_edges_then_collect_and_repeat(monkeypatch):
    with install_clock(monkeypatch, dispatch):
        replay = CommissionReplay(real_templates=True)
        result = replay.flow.run()
    assert replay.clicks == [ENTRY, CLAIM, REPEAT, HOME]
    assert result["success"] and result["returned_to_main"] and result["reward_collected"]
    assert result["active_teams"] == 2 and result["status"] == "dispatched"


def test_missing_shortcut_on_confirmed_station_skips_without_input_or_ocr(monkeypatch):
    with install_clock(monkeypatch, dispatch):
        replay = CommissionReplay(start="empty_station", real_templates=True)
        result = replay.flow.run()
    assert replay.clicks == []
    assert replay.ocr_screens == []
    assert len(set(replay.notice_probes)) >= 2
    assert result["returned_to_main"] and not result["reward_collected"]
    assert result["status"] == "skipped_no_claimable"


@pytest.mark.parametrize("state", ["present", "absent"])
def test_station_notice_with_adjacent_red_badge(state):
    # Both real crops have the red terminal notification; only one also contains the gold notice.
    fixtures = PLAN / "development/template_sources/rewards"
    with Image.open(fixtures / "daily/screenshots/01_city_main.png") as background:
        client = background.convert("RGB").crop((1, 31, 1281, 751))
    with Image.open(fixtures / "commission_dispatch/screenshots" / f"station_notice_{state}.png") as crop:
        client.paste(crop, (220, 217))
    profile = dispatch.NOTICE
    match = ObservationService(vision=VisionService()).match_template(
        Frame.from_image(np.asarray(client)), PLAN / profile.path, roi=profile.roi,
        mask=PLAN / profile.mask, **profile.match_kwargs())
    assert match.state == state
    if state == "present":
        assert match.client_center == (356, 280)


@pytest.mark.parametrize("start", ["unknown_notice", "capture_failed", "stale", "unrelated"])
def test_uncertain_screen_or_match_is_never_treated_as_no_reward(monkeypatch, start):
    with install_clock(monkeypatch, dispatch):
        replay = CommissionReplay(start=start)
        with pytest.raises(DailyRewardError):
            replay.flow.run()
    assert replay.clicks == []


@pytest.mark.parametrize("state", ["running", "idle"])
def test_stale_shortcut_returns_without_accelerating_or_reassigning_patrols(monkeypatch, state):
    with install_clock(monkeypatch, dispatch):
        replay = CommissionReplay(after_entry=state)
        result = replay.flow.run()
    assert replay.clicks == [ENTRY, HOME]
    assert result["returned_to_main"] and result["status"] == "skipped_no_claimable"


@pytest.mark.parametrize("transition, screen, clicks, claimed", [
    ("after_claim", "claimable", [ENTRY, CLAIM], False),
    ("after_claim", "partial_report", [ENTRY, CLAIM], True),
    ("after_repeat", "report", [ENTRY, CLAIM, REPEAT], True),
    ("after_repeat", "fewer_running", [ENTRY, CLAIM, REPEAT], True),
    ("after_repeat", "idle", [ENTRY, CLAIM, REPEAT], True),
    ("after_home", "running", [ENTRY, CLAIM, REPEAT, HOME], True),
])
def test_unconfirmed_transition_stops_without_repeating_clicks(monkeypatch, transition, screen, clicks, claimed):
    with install_clock(monkeypatch, dispatch):
        replay = CommissionReplay(**{transition: screen})
        with pytest.raises(DailyRewardError) as error:
            replay.flow.run()
    assert replay.clicks == clicks
    assert error.value.detail["reward_collected"] is claimed
