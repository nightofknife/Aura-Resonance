"""Bridge UI for a single verified sweep followed by selective admission."""
from __future__ import annotations

import asyncio

from .observation import Pause

STAGES = "UI/StageQuest/StageQuest"
DUNGEON = "UI/Chapter/Battle_Material/Battle_Material"
SWEEP = "UI/Common/BattleSkipTips"
ARREST = "UI/Prison/ArrestPrisoner/ArrestTips"
ARREST_RESULT = "UI/Prison/ArrestPrisoner/SkipArrestSettlement"
ROSTER = "UI/Prison/PrisonerList/PrisonerList"
PROFILE = "UI/MainUI/ESC"
MAIN = "UI/MainUI/MainUI"
ROUTE = "gp.action_summary.blade_encirclement.special_order"
CAPTURE_PAGES = {STAGES, DUNGEON, SWEEP}


def crew_gap(forecast, s):
    """Only recruit for known jobs with their materials already on hand."""
    beds = s.get("admission_limit", s.get("beds", 0))
    if (not s.get("at_base") or s.get("waiting_count") or s.get("population", 0) >= beds
            or s.get("daily_cost") is None or s.get("balance", 0) < s["daily_cost"] + 500):
        return 0
    if forecast.get("phase") == "profit":
        return (forecast.get("workforce") or {}).get("profitable_vacancy", 0)
    for order in forecast.get("supply_routes") or ():
        if not order["purchases"] and not order["route"] and not order["investment"] and order["workshop_hours"]:
            return min(order["worker_gap"], beds - s["population"])
    workforce = forecast.get("workforce") or {}
    if workforce.get("production_goals"):
        for row in forecast.get("supply_options") or ():
            if row.get("kind") == "workshop" and all(not m.get("missing") for m in row["materials"]):
                return min(workforce.get("needed", 0), beds - s["population"])
    return 0


class Roster:
    def __init__(self, ui):
        self.ui = ui
        self.route = None
        self.available = None

    async def leave(self, row):
        if row["panel"] == SWEEP:
            await self.ui.navigate(row, "close_capture")
            row = await self.ui.wait(DUNGEON)
        if row["panel"] == DUNGEON:
            await self.ui.navigate(row, "leave_dungeon")
            row = await self.ui.wait(STAGES, PROFILE, MAIN)
        if row["panel"] == STAGES:
            await self.ui.navigate(row, "leave_stages")
            row = await self.ui.wait(PROFILE, MAIN)
        return row

    async def inspect(self, needed, budget):
        self.available = False
        if budget["warrants"] < 1 or budget["clarity"] < 40 or not needed:
            return None
        main = await self.ui.return_main()
        await self.ui.navigate(main, "open_profile")
        await self.ui.navigate(await self.ui.wait(PROFILE), "open_stages")
        row = await self.ui.wait(STAGES, test=lambda p: p.get("capture_group") == 1)
        if not row.get("battle_tab"):
            # Let the quest page finish its initial refresh before selecting the
            # battle tab via the standard game gesture.
            await asyncio.sleep(1.6)
            await self.ui.click(STAGES, 843, 65)
            row = await self.ui.wait(STAGES, test=lambda p: p.get("battle_tab"))
        if row.get("battle_group") != 1:
            await self.ui.click(STAGES, 205, 160)
        row = await self.ui.wait(STAGES, test=lambda p: p.get("battle_group") == 1)
        if row.get("battle_used", 0) >= row.get("battle_limit", 0):
            return None
        await self.ui.click(STAGES, 513, 592)
        row = await self.ui.wait(DUNGEON, test=lambda p: p.get("stage_group") == 60900004)
        if not row.get("battle_open") or row["sweeps_used"] >= row["sweeps_limit"]:
            return None
        candidates = [r for r in row["capture_levels"] if r.get("clarity", 0) in range(1, budget["clarity"] + 1)
                      and all(r.get(k) is True for k in ("unlocked", "passed", "sweepable", "humanoid"))]
        if not candidates:
            return None
        level = min(candidates, key=lambda r: (r["clarity"], -r["index"]))
        await self.ui.navigate(row, "view_sweep", **{k: level[k] for k in ("index", "level_id", "clarity")})
        row = await self.ui.wait(SWEEP, test=lambda p: p.get("level_id") == level["level_id"])
        limit = min(row.get("arrestable") or 0, row.get("bag_space") or 0, budget["warrants"], needed)
        if not row.get("humanoid") or limit <= 0:
            return None
        self.available = True
        self.route = {"route_id": ROUTE, "level_id": level["level_id"], "sweepable": True, "humanoid": True,
                      "unlocked": True, "warrants": limit, "clarity": level["clarity"], "coins": 0}
        return self.route

    async def preview(self, action):
        if action["operation"] == "capture":
            route = self.route
            if (not route or action["route_id"] != ROUTE or action["sweeps"] != 1
                    or action["warrants"] != route["warrants"] or action["cost"]["clarity"] != route["clarity"]):
                raise Pause("抓捕人选或本轮额度已经变化。")
            await self.ui.wait(SWEEP, test=lambda p: p.get("level_id") == route["level_id"] and p.get("humanoid")
                               and p.get("arrestable", 0) >= route["warrants"])
            return {k: route[k] for k in ("warrants", "level_id", "clarity")}
        await self.ui.navigate(await self.ui.overview(), "room", room_id=87500009)
        row = await self.ui.wait(ROSTER)
        if row.get("residents"):
            await self.ui.navigate(row, "admission")
        row = await self.ui.wait(ROSTER, test=lambda p: p.get("residents") is False)
        target = set(action["uids"])
        if (len(target) != action["count"] or not target <= set(row["candidate_uids"]) or row["selected_uids"]):
            raise Pause("候补名单与计划不一致。")
        chosen = set()
        for uid in action["uids"]:
            await self.ui.navigate(row, "pick_candidate", uid=uid)
            chosen.add(uid)
            row = await self.ui.wait(ROSTER, test=lambda p: set(p["selected_uids"]) == chosen)
        return {"uids": action["uids"], "count": len(target)}

    async def arrest(self, action, token):
        row = await self.ui.wait(ARREST, timeout=18)
        quantity = action["warrants"]
        if row.get("warrant_id") != 11400265 or not row.get("from_sweep") or row["max_warrants"] < quantity:
            raise Pause("扫荡已提交，逮捕确认页与原计划不一致，未追加逮捕。")
        params = {"warrants": quantity, "sweep_token": token}
        if row.get("warrants_selected") != quantity:
            await self.ui.navigate(row, "pick_warrants", **params)
            row = await self.ui.wait(ARREST, test=lambda p: p["warrants_selected"] == quantity)
        await self.ui.navigate(row, "confirm_capture", **params)
        self.route, self.available = None, None

    async def finish(self):
        for _ in range(32):
            row = await self.ui.panel()
            if row.get("arrest_animation"):
                await self.ui.navigate(row, "close_arrest_animation")
            elif row["panel"] == ARREST_RESULT:
                await self.ui.navigate(row, "close_arrest_result")
            elif row["panel"] in (DUNGEON, STAGES):
                await self.ui.settle()
                return
            else:
                await asyncio.sleep(0.25)
        raise Pause("扫荡结果已落账，未能确认关闭抓捕结算页。")
