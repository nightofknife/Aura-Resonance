"""Observe the current Witches2 page or play a bounded number of labyrinth runs."""

from __future__ import annotations

import asyncio
import time
from uuid import uuid4

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.observability.events import Event
from packages.aura_core.observability.logging.core_logger import current_cid, logger
from packages.aura_core.observability.runtime_trace import log_event
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.utils.exceptions import StopTaskException
from packages.resonance_shared.witches_strategy import (
    normalize_witches_strategy, validate_witches_run_count, witches_catalog,
)

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ._witches_decisions import Parade, boss_decision
from ._witches_route import plan_move, useful_item

_SCHEMA = "resonance_pc.witches.v1"
_PROGRESS = "task.resonance_pc_witches_progress"
_SCENES = {
    "home": "活动首页", "ticket_confirm": "许可确认", "stamina": "选择行动点", "ticket_info": "许可属性",
    "board": "撰文迷宫", "gate": "迷津之门", "fireworks": "烟花效果", "dialog": "事件对话",
    "shop": "商店", "fountain": "茶歇", "cauldron": "哲人釜", "seal": "火焰选择",
    "book_choice": "选书", "book_upgrade": "装帧", "upgrade_prompt": "装帧确认", "books": "书籍装配",
    "reward": "领取奖励", "enemy": "关卡详情", "squads": "编队", "battle": "战斗中",
    "battle_victory": "战斗胜利", "battle_defeat": "战斗失败", "battle_timeout": "战斗超时",
    "battle_grade_up": "升级提示", "battle_retry_confirm": "再次挑战确认", "bag": "背包",
    "settlement": "巡游结算", "main_finish": "退出或复活", "inquiry": "车队追踪",
    "overview": "迷宫地图", "tip": "道具提示", "fastpass_prompt": "确认使用不可读典籍",
}
_FIGHTS = {"chain": "调律室", "timed": "灯油营地", "gate": "迷津之门", "boss": "首领"}
_REWARDS = {11400001: "铁盟币", 11401272: "妙妙扭蛋币·复刻R1"}
_REASONS = {
    "activity_not_active": "请先打开书林迷津活动首页，或进入已有对局。",
    "entrance_unavailable": "活动入口尚未开放或前置任务未完成。",
    "activity_data_pending": "当前活动的对局数据尚未加载完成。",
    "ticket_data_pending": "还没有读到完整的许可库存。",
    "battle_event_mismatch": "关卡与当前迷宫事件不匹配，未发起战斗。",
    "squads_context_mismatch": "未确认编队页属于本次巡游，未发起战斗。",
    "grid_click_pending": "未读到可操作的下一层格子，未提交移动。",
    "no_tickets": "没有可用许可，未购买新许可。",
    "ticket_confirmation_unmatched": "许可确认与本次入口不匹配，请核对后返回活动首页。",
    "ticket_unverified": "无法同时确认许可扣减和本局状态。已停止，不会再次用票。",
    "free_stamina_unavailable": "未找到免费的 100 点行动点选项，未选择其他档位。",
    "energy_insufficient": "战斗精力不足，已保留当前进度。",
    "squad_empty": "当前编队为空，请先配置出战队伍。",
    "squad_incomplete": "编队未达到本关最低出战人数，请先补齐编队。",
    "stamina_insufficient": "行动点不足，已停止在当前层。",
    "revive_required": "当前需要复活，已停止，未花费桦石。",
    "exit_prompt": "当前为退出确认，未放弃本局。",
    "auto_off": "游戏内自动战斗未开启，请接管战斗。",
    "placement_conflict": "装配有冲突，已保留当前书籍面板。",
    "save_unverified": "未确认书籍装配保存，已停止。",
    "equipped_book_changed": "已有装配发生变化，保留当前书籍面板，未覆盖原装配。",
    "move_unverified": "尚未确认到达目标格，已停止，未重复移动。",
    "no_move": "没有可确认的下一层可点击格，已停止移动。",
    "unknown_panel": "未识别当前界面，已停止操作。",
    "unexpected_prompt": "发现未预期的确认弹窗，已停止操作。",
    "unexpected_home": "未确认最终结算就回到活动首页，已停止，避免再次入场。",
    "unexpected_run": "下一局开始前活动页面或对局状态已变化，已停止。",
    "no_progress": "页面长时间未变化，已停止，未重复提交。",
    "action_limit": "本局操作次数达到保护上限，已停止。",
    "stale_session": "桥接会话已变化，已停止本次巡游。",
    "item_unverified": "未确认背包道具消耗，已停止。",
    "item_unavailable": "背包中未找到选定道具，已停止，未使用其他物品。",
    "battle_timeout": "本场战斗等待超时，已保留当前进度。",
    "battle_chain_mismatch": "连战记录与当前关卡不一致，已保留当前进度。",
    "boss_attempts_depleted": "首领挑战次数已用完，未再次出战。",
    "boss_limit_reached": "接续的对局已达到设定的挑战次数或伤害目标，未发起新战斗。请在游戏内继续结算。",
    "fastpass_unverified": "无法确认使用的是本局已有的不可读典籍，已停止。",
    "lantern_unverified": "提灯来源或数量与本次选择不符，未提交移动。",
    "random_lantern_pending": "破提灯已进入随机传送确认，请手动处理。",
    "dialog_options_changed": "事件选项和已知配置不符，已保留对话。",
    "fountain_choices_changed": "茶歇候选效果和已知配置不符，未选择。",
    "copy_not_requested": "本次巡游未发起火焰复制，已保留选择页。",
    "copy_cost_changed": "复制火焰的书页消耗发生变化，未确认。",
    "seal_effect_unknown": "无法判断当前火焰组合效果，未进行替换。",
    "placement_changed": "装配预览已变化，未确认放置。",
    "book_refresh_pending": "尚未确认免费换书结果，未再次刷新。",
    "upgrade_pending": "尚未确认书页和装帧等级变化，未重复装帧。",
    "lantern_pending": "尚未确认进入提灯选格状态，未重复使用。",
    "reward_pending": "正在等候本格的火焰或选书奖励，未提前移动。",
    "event_pending": "本格事件尚未完成，已保留当前进度。",
    "battle_retry_unverified": "重试确认与本次首领挑战不符，未再次挑战。",
    "fastpass_pending": "尚未确认不可读典籍的使用结果，未重复操作。",
}
_STOP_REASONS = {"no_tickets", "ticket_confirmation_unmatched", "energy_insufficient",
                 "squad_empty", "squad_incomplete", "revive_required", "exit_prompt", "free_stamina_unavailable",
                 "unexpected_prompt", "equipped_book_changed", "stamina_insufficient", "fastpass_unverified",
                 "battle_chain_mismatch", "boss_attempts_depleted", "random_lantern_pending", "dialog_options_changed",
                 "copy_not_requested", "copy_cost_changed", "seal_effect_unknown", "fountain_choices_changed"}


def _check_cancel():
    if is_current_task_cancel_requested():
        raise StopTaskException("书林迷津已停止", success=False)


def _find(rows, action, target=None):
    return next((r for r in rows if r["action"] == action and (target is None or r["id"] == target)), None)


def _bag_count(snapshot, item):
    bag = snapshot.get("bag") or {}
    return bag.get(str(item), 0) if isinstance(bag, dict) else 0


def _scene_label(s):
    label = _SCENES.get(s["kind"], "等待识别当前页面")
    if s.get("inquiry_grid_id"):
        return "万花筒探查"
    if s.get("car_event"):
        return "车队相遇"
    fight = _FIGHTS.get(s.get("battle_type"))
    if fight:
        if s.get("chain_index"):
            fight += f" {s['chain_index']}/{s['chain_total']}"
        elif s.get("battle_type") == "timed" and s.get("time_limit_sec"):
            fight += f" · 限时 {s['time_limit_sec']:.0f} 秒"
        return f"{fight} · {label}"
    return label


class _Stop(Exception):
    """An uncertain UI outcome must leave the client available for manual recovery."""


class _Run:
    def __init__(self, mode, bridge, event_bus, cid):
        self.mode, self.bridge, self.bus = mode, bridge, event_bus
        self.cid = cid
        self.run_count = 1
        self.sequence = self.completed_runs = 0
        self.started_at = time.monotonic()
        self.generation = None
        self.strategy = self.parade = None
        self._start_round()

    def _start_round(self):
        # The bridge permits one ticket confirmation per run_id. Only rotate it
        # after a verified win and return to the idle activity page.
        self.run_index = self.completed_runs + 1
        self.run_id = uuid4().hex
        self.actions = 0
        self.scene = "unknown"
        self.metrics = {}
        self.snapshot = {}
        self.layout = {}
        self.convoy_path = set()
        self.route = []
        self.opened = self.started = self.caught = False
        self.ticket_before = None
        self.ticket_checked = False
        self.outcome = None
        self.book_attempt = None
        self.pending_books = None
        self.pending_item = None
        self.armed_lantern = None
        self.bag_target = None
        self.pending_grid = None
        self.last_request = None
        self.retries = 0
        if self.parade is not None:
            self.parade = Parade(self.strategy, self.parade.catalog)
        self.plan = None
        self.boss_reason = ""

    def configure(self, strategy):
        self.strategy = normalize_witches_strategy(strategy)
        self.parade = Parade(self.strategy, witches_catalog())

    async def report(self, message, status="running", reason=None):
        self.sequence += 1
        s = self.snapshot
        if self.run_count > 1:
            if status == "running" and self.completed_runs < self.run_index:
                message = f"第 {self.run_index}/{self.run_count} 局 · {message}"
            else:
                message = f"已完成 {self.completed_runs}/{self.run_count} 局 · {message}"
        payload = dict(schema=_SCHEMA, mode=self.mode, cid=self.cid, sequence=self.sequence,
                       scene=self.scene, status=status, message=message, **self.metrics)
        if self.mode == "run":
            payload.update(run_index=self.run_index, run_count=self.run_count, completed_runs=self.completed_runs)
        fields = ("grid_id", "event_id", "dialog_id", "level_id", "panel_url", "wait_reason", "native_auto",
                  "revision", "energy", "energy_cost", "joined", "gift_tickets", "bought_tickets", "battle_frame",
                  "chain_index", "chain_total", "chain_energy_left", "time_limit_sec", "battle_type", "book_source",
                  "upgrades_left", "free_book_refreshes", "npc_id", "car_event", "flame_score", "flame_effect",
                  "next_flame_score", "inquiry_grid_id", "inquiry_seal_id", "inquiry_rounds", "rewards",
                  "pending_event_id", "incoming_seal", "copy_score", "converted_slot", "lantern_item_id")
        payload.update({k: s[k] for k in fields if k in s})
        payload.update(action_count=self.actions, elapsed_sec=int(time.monotonic() - self.started_at))
        if (status != "running" or self.completed_runs == self.run_index) and self.route:
            payload["route"] = list(self.route)
        if self.parade:
            payload["parade"] = self.parade.view(self.route, self.layout)
            if self.parade.current:
                payload["decision"] = self.parade.current
        if reason:
            payload["reason"] = reason
        if self.outcome:
            payload["outcome"] = self.outcome
        if self.last_request:
            payload["last_action"] = self.last_request
        if self.bus is not None:
            try:
                await self.bus.publish(Event(name=_PROGRESS, payload=payload))
            except Exception as exc:
                logger.warning("书林迷津进度发送失败 %s", exc)
        log_event("witches.progress", **payload)
        return payload

    def observe(self, s):
        self.snapshot, self.scene = s, s["kind"]
        if "tickets" in s:
            self.metrics["tickets"] = s["tickets"]
        # The activity homepage resets wearing, coin and seals but may retain
        # last run's unlocked books. Keep the last in-run figures through exit.
        if self.scene == "settlement":
            rewards = s.get("rewards") or []
            if rewards:
                self.metrics["settlement_rewards"] = rewards
                self.metrics["reward_text"] = "、".join(
                    f"{_REWARDS.get(r['id'], r['id'])} ×{r['num']:,}" for r in rewards)
        if not s.get("joined"):
            return
        self.started = True
        if self.parade:
            self.parade.observe(s)
        for key in ("stamina", "coin", "boss_times"):
            if key in s and s[key] >= 0:
                self.metrics[key] = s[key]
        self.metrics.update(books=len(s["book_ids"]), equipped=len(s["wearing_ids"]), flames=len(s["seals"]),
                            damage=max(self.metrics.get("damage", 0), s.get("damage", 0)))
        if s.get("map"):
            self.layout = {cell[0]: cell for cell in s["map"] if isinstance(cell, list) and len(cell) in (7, 8)}
            self.convoy_path = set(s.get("convoy_path", ()))
        cell = self.layout.get(s.get("grid_id"))
        if cell and cell[4] > 0 and (not self.route or self.route[-1]["grid_id"] != cell[0]):
            self.route.append(dict(grid_id=cell[0], event_id=cell[1], floor=cell[4]))
            self.metrics["map_event_id"] = cell[1]
        if cell or "floor" in s:
            self.metrics["floor"] = cell[4] if cell else s["floor"]
        if s.get("car_event") or s.get("dialog_id") in (88800515, 88800393):
            self.caught = True
            self.metrics["convoy_met"] = True

    def pending(self, s):
        # A response from a handler only acknowledges dispatch. Confirm irreversible
        # effects from the next independent observation, even after a loading screen.
        if self.ticket_before is not None and not self.ticket_checked:
            if s.get("joined") and s.get("tickets") == self.ticket_before - 1 and self.scene in (
                    "stamina", "ticket_info", "board"):
                self.ticket_checked = True
            else:
                return "ticket_unverified"
        if self.pending_grid is not None:
            if s.get("grid_id") == self.pending_grid:
                self.pending_grid = None
            elif self.scene == "board":
                return "move_unverified"
        if self.pending_item:
            item, count = self.pending_item
            if str(item) in (s.get("bag") or {}) and _bag_count(s, item) == count - 1:
                self.pending_item = None
            elif self.scene in ("bag", "board", "gate", "enemy", "fastpass_prompt", "settlement"):
                return "item_unverified"
        if self.pending_books is not None and self.scene != "books":
            if set(s["wearing_ids"]) != self.pending_books:
                return "save_unverified"
            self.pending_books = None
        return None

    def decide(self, s):
        rows = s["rows"]
        self.plan = None
        self.boss_reason = ""
        # Only the first run may resume an existing game. Later runs must pass
        # through our own entry and ticket confirmation before playing.
        if self.run_index > 1 and not self.ticket_checked:
            expected = "ticket_confirm" if self.opened else "home"
            if self.scene != expected or s.get("joined") is not False:
                raise _Stop("unexpected_run")
        if self.scene == "home":
            if self.opened or (self.started and not s.get("joined")):
                raise _Stop("unexpected_home")
            return _find(rows, "resume" if s.get("joined") else "enter")
        if self.scene == "ticket_confirm":
            if not self.opened or self.started or self.ticket_before is not None or not s.get("tickets"):
                raise _Stop("ticket_confirmation_unmatched")
            return _find(rows, "confirm_ticket", s["ticket_item_id"])
        if self.scene == "board":
            if self.armed_lantern and s.get("lantern_item_id") != self.armed_lantern[0]:
                raise _Stop("lantern_unverified")
            bag = _find(rows, "open_bag")
            if not s.get("lantern"):
                item = bag and useful_item(s, bag, self.layout, self.convoy_path, self.caught)
                if item:
                    self.bag_target = item
                    return bag
                books = tuple(s["book_ids"])
                if (books != self.book_attempt and set(books) - set(s["wearing_ids"])
                        and _find(rows, "open_books")):
                    return _find(rows, "open_books")
            plan = self.plan = plan_move(s, self.layout, self.caught, self.strategy["route_priority"])
            log_event("witches.route", cid=self.cid, run_index=self.run_index, floor=s["floor"], grid_id=s.get("grid_id"),
                      target=plan.move and plan.move["id"], energy=s.get("energy"), planned_energy=plan.energy,
                      convoy_grid=plan.convoy_grid, arm_lantern=plan.arm_lantern)
            if plan.arm_lantern:
                self.bag_target = 11401258
                return bag
            if not plan.move:
                raise _Stop("stamina_insufficient" if (s.get("stamina") or 0) < 5 else "no_move")
            return plan.move
        if self.scene == "bag":
            if self.bag_target:
                for action in ("use_item", "arm_lantern", "select_item"):
                    target = _find(rows, action, self.bag_target)
                    if target:
                        return target
                raise _Stop("item_unavailable")
            return _find(rows, "close_bag")
        if s.get("is_boss") and self.scene in ("enemy", "squads", "battle_retry_confirm"):
            # A resumed task inherits the native remaining attempts. Do not
            # reset the user's per-run limit by restarting the desktop task.
            go, self.boss_reason = boss_decision(self.strategy, s, self.metrics, self.retries)
            if not go:
                raise _Stop("boss_limit_reached")
        if self.scene == "enemy":
            # Only owned passes explicitly offered by the native panel are eligible.
            # The gate itself cannot be skipped. Reserve its energy until layer 17.
            needed = s.get("chain_energy_left", s["energy_cost"])
            if self.metrics.get("floor", 0) < 17:
                needed += 20
            skip = _find(rows, "fastpass", 11401260)
            if skip and s["energy"] < needed and s.get("battle_type") in ("common", "chain"):
                # In a chain, save the last pass for the 20-energy fifth stage
                # whenever it covers the shortage and we can still fight now.
                save = (s.get("battle_type") == "chain" and s["chain_index"] < s["chain_total"]
                        and s["energy"] >= s["energy_cost"]
                        and (needed - s["energy"] <= 20 or _bag_count(s, 11401260) == 1))
                if not save:
                    return skip
            return _find(rows, "fight", s["level_id"])
        if self.scene == "fastpass_prompt":
            return _find(rows, "confirm_fastpass", 11401260)
        if self.scene in ("battle_victory", "battle_defeat"):
            if s.get("is_boss"):
                retry = _find(rows, "battle_retry")
                go, self.boss_reason = boss_decision(self.strategy, s, self.metrics, self.retries)
                if go and retry and self.retries < 2:
                    return retry
                if go:
                    self.boss_reason = "当前结算页没有可用的免费重试。"
            return _find(rows, "battle_next")
        # The reader orders eligible choices by the page-specific policy.
        return rows[0] if self.scene in _SCENES else None

    def submitted(self, s, row):
        action = row["action"]
        if action in ("enter", "resume"):
            self.opened = True
        elif action == "confirm_ticket":
            self.ticket_before = s["tickets"]
        elif action in ("move", "enter_gate"):
            self.pending_grid = row["id"]
            if s.get("lantern_item_id"):
                self.pending_item, self.armed_lantern = self.armed_lantern, None
        elif action == "open_books":
            self.book_attempt = tuple(s["book_ids"])
        elif action == "save_books":
            self.pending_books = set(s["placed_ids"])
            self.book_attempt = tuple(s["book_ids"])
        elif action == "arm_lantern":
            self.armed_lantern = (row["id"], _bag_count(s, row["id"]))
            self.bag_target = None
        elif action in ("use_item", "confirm_fastpass"):
            self.pending_item = (row["id"], _bag_count(s, row["id"]))
            self.bag_target = None
        elif action == "confirm_battle_retry":
            self.retries += 1
        elif action == "finish_run":
            self.outcome = s["outcome"]

    async def execute(self):
        while True:
            s = await self._play_round()
            if self.mode == "inspect":
                reason = s.get("wait_reason")
                note = ""
                if reason == "battle_in_progress":
                    note = "，自动战斗已关闭" if s.get("native_auto") is False else ""
                elif reason:
                    note = " · " + _REASONS.get(reason, f"等待页面就绪（{reason}）")
                elif self.scene == "home":
                    note = "，已有对局可接续" if s.get("joined") else "，当前没有未完成的对局"
                result = await self.report(f"只读查看 · {_scene_label(s)}{note}", "completed")
                result["snapshot"] = s
                return result
            if self.outcome != "win":
                return await self.report("本局未通关，已返回活动首页。", "failed", "run_lost")
            self.completed_runs += 1
            if self.completed_runs == self.run_count:
                return await self.report("巡游已结算，已返回活动首页。", "completed")
            if s.get("wait_reason") == "no_tickets" or s.get("tickets") == 0:
                raise _Stop("no_tickets")
            await self.report("本局已结算，准备下一局。")
            _check_cancel()
            self._start_round()

    async def _play_round(self):
        last, stable, auto_off = None, None, None
        unavailable_since = None
        changed_at = heartbeat = last_progress = time.monotonic()
        while True:
            _check_cancel()
            try:
                s = await self.bridge.run_async(self.bridge.read_witches_snapshot, self.run_id,
                                                include_map=not self.layout, strategy=self.strategy)
            except TargetRuntimeError as exc:
                # Loading a new scene briefly removes the UI Lua state. Only repeat
                # the read, never a callback whose effect is still outstanding.
                if exc.code != "witches_unavailable":
                    raise
                now = time.monotonic()
                if unavailable_since is None:
                    unavailable_since = now
                    await self.report("正在切换游戏场景，等待读取页面")
                if now - unavailable_since > (5 if self.mode == "inspect" else 45) or now - last_progress > 480:
                    raise
                stable = None
                await asyncio.sleep(0.45)
                continue
            unavailable_since = None
            _check_cancel()
            if self.generation is not None and self.generation != s["session_generation"]:
                raise _Stop("stale_session")
            self.generation = s["session_generation"]
            self.observe(s)
            scene = self.scene
            label = _scene_label(s)
            reason = s.get("wait_reason")
            if self.mode == "inspect":
                if reason in ("network_busy", "animating", "board_loading", "activity_data_pending",
                              "event_loading", "ticket_data_pending") and time.monotonic() - last_progress < 4:
                    await asyncio.sleep(0.28)
                    continue
                if scene == "unknown":
                    raise _Stop(reason or "unknown_panel")
                return s
            # During loading the homepage can briefly have no run data at all.
            if (scene == "home" and self.outcome and s.get("joined") is False
                    and (s["status"] == "ready" or reason == "no_tickets")):
                return s
            if self.actions >= 450:
                raise _Stop("action_limit")
            now = time.monotonic()
            pending = self.pending(s)
            mark = (scene, s.get("grid_id"), s.get("revision"), s.get("level_id"), s.get("status"), reason)
            if mark != last or now - heartbeat >= (3 if s.get("is_boss") else 12):
                if mark != last:
                    changed_at = now
                last, heartbeat = mark, now
                await self.report(label if not pending else "等待确认上一步操作")
            if scene == "battle" and s.get("native_auto") is False:
                auto_off = auto_off or now
                if now - auto_off >= 10:
                    raise _Stop("auto_off")
            else:
                auto_off = None
            if reason in _STOP_REASONS and not self.outcome and not pending and now - changed_at >= 2:
                raise _Stop(reason)
            # A bouncing loading mask can change the page without advancing the run.
            if now - changed_at > (420 if scene == "battle" else 45) or now - last_progress > 480:
                raise _Stop(pending or ("battle_timeout" if scene == "battle" else reason or "no_progress"))
            if s["status"] == "ready" and not pending and not self.outcome and stable == mark:
                row = self.decide(s)
                if row is None:
                    raise _Stop("action_unavailable")
                _check_cancel()
                request = uuid4().hex
                self.last_request = {"action": row["action"], "id": row["id"], "request_id": request}
                log_event("witches.action", cid=self.cid, run_index=self.run_index, scene=scene, revision=s["revision"],
                          floor=self.metrics.get("floor"), grid_id=s.get("grid_id"), choice=row, **self.last_request)
                response = await self.bridge.run_async(self.bridge.execute_witches_action, self.run_id, s, row, request,
                                                       strategy=self.strategy)
                self.last_request["receipt"] = response
                if response == "submitted":
                    last_progress = time.monotonic()
                    self.actions += 1
                    self.submitted(s, row)
                    if self.parade.record(s, row, self.plan, self.layout, self.metrics, self.boss_reason):
                        await self.report(self.parade.current["title"])
                stable = None
            else:
                stable = mark if s["status"] == "ready" else None
            await asyncio.sleep(1.0 if scene == "battle" else 0.28)


@action_info(name="resonance_pc.run_witches", public=True, read_only=False,
             description="Inspect or complete the requested number of Witches book labyrinth runs via the input bridge.")
@requires_services(app="plans/aura_base/app", event_bus="core/event_bus")
async def run_witches(mode: str = "inspect", strategy: dict | None = None, run_count: int = 1,
                      app=None, event_bus=None, context=None) -> dict:
    bridge = getattr(getattr(app, "controller", None), "bridge", None)
    cid = context.data.get("cid") if context is not None else current_cid()
    task = _Run(mode, bridge, event_bus, str(cid or ""))
    if mode not in ("inspect", "run"):
        return await task.report("请选择只读查看或奇妙巡游。", "blocked", "invalid_mode")
    if mode == "run":
        try:
            task.run_count = validate_witches_run_count(run_count)
        except ValueError as exc:
            return await task.report(str(exc), "blocked", "invalid_run_count")
        try:
            task.configure(strategy)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            return await task.report(f"无法加载巡游策略。{exc}", "blocked", "invalid_strategy")
    if not bridge or not bridge.enabled:
        return await task.report("书林迷津需要开启桥接输入器。", "blocked", "input_bridge_required")
    try:
        return await task.execute()
    except _Stop as exc:
        reason = str(exc)
        return await task.report(_REASONS.get(reason, f"当前步骤无法安全继续（{reason}），已停止。"), "blocked", reason)
    except TargetRuntimeError as exc:
        _check_cancel()
        return await task.report(f"桥接操作已停止，未重发请求。{exc}", "blocked", exc.code)
