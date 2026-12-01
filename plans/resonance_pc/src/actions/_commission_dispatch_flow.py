"""Collect finished patrols from the station shortcut and repeat the original teams."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import re

import cv2

from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope
from ....aura_base.src.services.interaction_service import InputSession
from ....aura_base.src.services.observation_service import CaptureError, Frame, Observation
from ._city_panel_vision import VISIT_REGION, VISIT_THRESHOLD
from ._daily_reward_vision import DailyRewardError
from ._navigation_templates import GLOBAL_CITY_MAIN, NavigationTemplateProfile


PLAN = Path(__file__).resolve().parents[2]
CLIENT = (0, 0, 1280, 720)
ASSETS = "templates/rewards/commission_dispatch"
TEAM_COUNT_ROI = (400, 34, 280, 60)


def _template(name, roi, threshold, grayscale=False):
    return NavigationTemplateProfile(f"{ASSETS}/{name}.png", roi, threshold, use_grayscale=grayscale,
                                     mask=f"{ASSETS}/{name}.mask.png")


NOTICE = _template("claim_notice", CLIENT, .82)
BOARD = _template("board_title", (385, 0, 235, 80), .80, grayscale=True)
CLAIM = _template("claim_reward", (685, 555, 595, 165), .82)
REPORT = _template("report_title", (0, 0, 1280, 420), .78)
REPEAT = _template("repeat_dispatch", (550, 470, 730, 250), .82)
PATROL = _template("patrol_running", (275, 360, 250, 135), .78, grayscale=True)
HOME = replace(GLOBAL_CITY_MAIN, mask=f"{ASSETS}/return_home.mask.png")
STATION = NavigationTemplateProfile(
    "templates/navigation/city/visit_entry.png", VISIT_REGION, VISIT_THRESHOLD, use_grayscale=False,
    match_method=cv2.TM_SQDIFF_NORMED, mask=f"{ASSETS}/station_marker.mask.png",
)


@dataclass(frozen=True)
class CommissionPage:
    frame: Frame
    state: str
    point: tuple[int, int]
    teams: int | None = None

    def agrees_with(self, other):
        return (self.frame.id != other.frame.id and self.state == other.state and self.teams == other.teams
                and all(abs(a - b) <= 4 for a, b in zip(self.point, other.point)))


class CommissionDispatchFlow:
    def __init__(self, app, ocr, interaction):
        self.ocr = ocr
        self.interaction = interaction
        self.observer = interaction.observation
        self.scope = OperationScope(120., parent=current_operation_scope(), target=getattr(app, "target_runtime", None))
        self.session = InputSession()
        self.claimed = False
        self.evidence = {}

    def match(self, frame, scope, profile):
        hit = self.observer.match_template(frame, PLAN / profile.path, scope=scope, roi=profile.roi,
                                           mask=PLAN / profile.mask, **profile.match_kwargs())
        self.evidence[Path(profile.path).stem] = hit.reason or hit.state
        return hit

    def station(self, frame, scope):
        hit = self.match(frame, scope, STATION)
        if hit.state == "present":
            return CommissionPage(frame, "station", hit.client_center)
        return None

    def shortcut(self, frame, scope):
        station = self.station(frame, scope)
        if station is None:
            return None
        notice = self.match(frame, scope, NOTICE)
        if notice.state == "present":
            return CommissionPage(frame, "claimable_notice", notice.client_center)
        return station if notice.state == "absent" else None

    def team_count(self, frame):
        rows = self.ocr.recognize_all(frame.crop(TEAM_COUNT_ROI).rgb_image(), use_textline_orientation=False)
        # Detection can return the caption and its fraction as separate boxes.
        line = "".join("".join(row.text.split()) for row in sorted(
            (row for row in rows.results if row.center_point and row.text and row.confidence >= .75),
            key=lambda row: row.center_point[0]))
        self.evidence["team_counter"] = line
        match = re.search(r"当前委托队伍[：:]?(\d+)[/／]\d+", line)
        return int(match.group(1)) if match else None

    def report(self, frame, scope):
        title = self.match(frame, scope, REPORT)
        if title.state == "present":
            button = self.match(frame, scope, REPEAT)
            if button.state == "present":
                return CommissionPage(frame, "report", button.client_center)
            return CommissionPage(frame, "report_title_only", title.client_center)
        return None

    def board(self, frame, scope):
        if self.match(frame, scope, BOARD).state != "present":
            return None
        # A report can leave its underlying board visible. Wait for both report controls to disappear.
        if (self.match(frame, scope, REPORT).state != "absent"
                or self.match(frame, scope, REPEAT).state != "absent"):
            return None
        claim = self.match(frame, scope, CLAIM)
        if claim.state == "unknown":
            return None
        teams = self.team_count(frame)
        if teams is None:
            return None
        if claim.state == "present":
            return CommissionPage(frame, "claimable", claim.client_center, teams) if teams > 0 else None
        if teams > 0 and self.match(frame, scope, PATROL).state != "present":
            return None
        home = self.match(frame, scope, HOME)
        if home.state == "present":
            return CommissionPage(frame, "running" if teams else "idle", home.client_center, teams)
        return None

    def wait(self, stage, probe, *, accept=None):
        budget = self.scope.child(18.)

        def observe():
            self.evidence = {}
            try:
                frame = self.observer.capture(scope=budget, roi=CLIENT)
            except CaptureError as exc:
                self.evidence["capture"] = exc.reason
                return None
            return None if frame.stale else probe(frame, budget)

        page = self.interaction.confirm(observe, scope=budget, before_probe=False, stable_scans=2,
            poll_seconds=.25, equivalent=CommissionPage.agrees_with, accept=accept)
        if page is None:
            detail = "委托奖励已领取，" if self.claimed else "委托派遣"
            raise DailyRewardError("commission_dispatch_unconfirmed", f"{detail}未能确认{stage}，已停止。",
                                   {"stage": stage, "reward_collected": self.claimed, "observation": self.evidence})
        return page

    def click(self, page):
        hit = Observation("present", page.frame.id, client_center=page.point)
        receipt = self.interaction.click(hit, frame=page.frame, scope=self.scope, session=self.session)
        if not receipt.sent or not receipt.call_returned or receipt.acknowledged is False:
            raise DailyRewardError("commission_dispatch_input_failed", "委托派遣操作未送达。",
                                   {"page": page.state, "reward_collected": self.claimed})
        logger.info("[CommissionDispatch] state=%s point=%s teams=%s", page.state, page.point, page.teams)

    def run(self):
        with self.scope.activate():
            entry = self.wait("站场收取提示", self.shortcut)
            if entry.state == "station":
                return self.result()
            self.click(entry)
            board = self.wait("派遣委托页面和队伍状态", self.board)
            if board.state == "claimable":
                original_teams = board.teams
                self.click(board)
                report = self.wait("领取后的委托报告", self.report)
                self.claimed = True
                if report.state == "report_title_only":
                    report = self.wait("委托报告中的再次委托按钮", self.report,
                                       accept=lambda page: page.state == "report")
                self.click(report)
                board = self.wait(f"原有 {original_teams} 支队伍恢复巡逻", self.board,
                                  accept=lambda page: page.state == "running" and page.teams == original_teams)
            self.click(board)
            self.wait("返回站场主界面", self.station)
            return self.result(board.teams)

    def result(self, teams=None):
        return {"success": True, "component": "commission_dispatch", "returned_to_main": True,
                "status": "dispatched" if self.claimed else "skipped_no_claimable",
                "reward_collected": self.claimed, "active_teams": teams}
