"""Winter Tower loop. Only an acknowledged last-square settlement advances the counter."""
from __future__ import annotations

import asyncio
import time
from collections import Counter, deque
from uuid import uuid4

from packages.aura_core.observability.events import Event
from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.observability.runtime_trace import log_event
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.utils.exceptions import StopTaskException
from packages.resonance_shared.battle_control import register_control, release_control, stop_requested
from packages.resonance_shared.bstower import BSTOWER_DEFAULTS, DIFFICULTY_NAMES, normalize_bstower_options

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ._bstower_battle import choose_battle
from ._bstower_events import choose_event, final_room_cleared, outsider_soul_status
from ._bstower_gear import choose_gear
from ._bstower_route import choose_route, prepare_move, prepare_route, remember_field_action


def _check_cancel():
    if is_current_task_cancel_requested():
        raise StopTaskException("冬之塔已停止", success=False)


def _playback_remaining(ui: dict) -> float | None:
    value = ui.get("playback_remaining_ms")
    if ui.get("playback") and type(value) in (int, float) and value >= 0:
        return value
    return None


class _ProgressClock:
    """Track genuine progress and estimate how fast the client plays battle animations."""

    def __init__(self):
        self.signal = None
        self.changed_at = 0.0
        self.remaining = None
        self.rate = 1.0

    def observe(self, s: dict, done: int, now: float) -> float:
        ui = s.get("ui") or {}
        signal = (s.get("token"), s.get("wait_reason"), s.get("scene"), ui.get("animation_ms"), done)
        remaining = _playback_remaining(ui)
        if signal != self.signal:
            self.signal = signal
            self.remaining = remaining
            self.changed_at = now
        elif remaining is not None and self.remaining is not None and remaining < self.remaining:
            # A fight can advance without a new revision. Only count a new
            # low, so a frozen or oscillating timer still trips the watchdog.
            elapsed = now - self.changed_at
            if elapsed >= 0.1:
                rate = (self.remaining - remaining) / (1000 * elapsed)
                # Some clients play two animation milliseconds per real ms.
                # Only bring reads forward. A slower client keeps its polling cap.
                self.rate = max(1.0, (self.rate + min(2.5, rate)) / 2)
            self.remaining = remaining
            self.changed_at = now
        elif self.remaining is None:
            self.remaining = remaining
        return now - self.changed_at


def _poll_delay(s: dict, unchanged: float, rate: float = 1.0) -> float:
    """Schedule the next read, never an input, using the game's playback clock."""
    ui = s.get("ui") or {}
    if ui.get("playback"):
        remaining = _playback_remaining(ui)
        if remaining is not None:
            # Leave room for the next main-thread read. A paused game or
            # pending server receipt still has to produce a ready snapshot.
            return max(0.025, min(0.45, remaining / (1000 * rate) - 0.025))
        return 0.08 if unchanged < 1 else 0.18
    if ui.get("moving") or s.get("wait_reason") == "network_busy":
        return 0.055 if unchanged < 0.6 else 0.18
    return 0.18


def _after_action_delay(button: str) -> float:
    # Local taps and scrolls generally settle on the next frame. A turn
    # first has to start playback. Keep the paid-start interval unchanged.
    if button == "purchase.ok":
        # Session ignores receipt dismissal for the first 235 ms. Both
        # RPCs can complete in a single frame, so wait out the whole guard.
        return 0.24
    if button.startswith("turn.") or button in ("confirmTurn", "start", "restart", "@enter", "retry"):
        return 0.14
    return 0.04 if button.startswith("cell") else 0.025


def _map_open(s: dict) -> bool:
    ui = s.get("ui") or {}
    return (s.get("scene") == "map" and not s.get("battle")
            and not any(ui.get(k) is not None and ui.get(k) is not False for k in
                        ("encounter", "door", "menu", "status", "choices", "opening_chest",
                         "dialogId", "confirming", "storyBeat", "gearReward", "offering", "challenge")))


def _board_state(s: dict) -> tuple:
    """A changed panel, clock or save revision alone is not progress on the map."""
    player, board = s["player"], s["map"]
    return (s["floor"], player.get("hp"), player.get("gold"), player.get("atk"),
            player.get("def"), str(player.get("keys")), str(player.get("supplies")),
            str(player.get("orbs")), board.get("gateOpen"), board.get("campLit"),
            tuple((t["kind"], t.get("type"), t.get("hp"), t.get("used"), t.get("opened"),
                   t.get("searched"), t.get("revealed"), t.get("kicked")) for t in board["tiles"]))


class TowerRun:
    def __init__(self, bridge, bus, cid: str):
        self.bridge, self.bus, self.cid = bridge, bus, cid
        self.options = BSTOWER_DEFAULTS.copy()
        self.done, self.sequence = 0, 0
        self.stopping = False
        self.paid_runs, self.total_gain = 0, 0
        self.finish_retries = 0
        self.retry_after = 0.0
        self.snapshot = {}
        self.run_id = uuid4().hex
        self.lease_at = None
        self.last_report = 0.0
        self.last_depth = None
        self.enemy = {}
        self.current_run = None
        self.outsider_souls: int | None = None
        self.trial_gift_reported = False
        self.entered = False
        self.start_sent = False
        self.start_previous = None
        self.target = None
        self.board = None
        self.route_state = {}
        self.visits = Counter()
        self.repeats = Counter()
        self.recent = deque(maxlen=36)
        self.avoid = set()
        self.last_action = ""
        self.last_walk = None

    def _stop_after_round(self) -> bool:
        if not self.stopping and self.cid:
            self.stopping = stop_requested(self.cid)
        return self.stopping

    async def report(self, message: str, status="running", reason="") -> dict:
        self.sequence += 1
        s = self.snapshot
        player, progress = s.get("player") or {}, s.get("progress") or {}
        data = {
            "schema": "resonance_pc.bstower.v1", "cid": self.cid, "sequence": self.sequence,
            **self.options,
            "message": message, "status": status, "completed_runs": self.done,
            "stop_after_round": self._stop_after_round(),
            "scene": s.get("scene", "unknown"),
        }
        if type(s.get("difficulty_index")) is int:
            data["actual_difficulty"] = s["difficulty_index"]
        if type(s.get("floor")) is int:
            data["depth"] = s["floor"] + 1
            self.last_depth = s["floor"]
        if type(self.enemy.get("hp")) is int:
            data["enemy_hp"] = self.enemy["hp"]
            if type(self.enemy.get("maxHp")) is int:
                data["enemy_max_hp"] = self.enemy["maxHp"]
        if (self.done or self.options["soul_target"]) and self.paid_runs == self.done:
            data["total_observer_gain"] = self.total_gain
        if not (s.get("ui") or {}).get("receipted") and player.get("observer_balance") is not None:
            data["observer_balance"] = player["observer_balance"]
        souls = player.get("outsiderSouls", self.outsider_souls)
        if type(souls) is int:
            data["outsider_souls"] = souls
        for source, keys in ((player, ("hp", "max_hp")), (progress, ("steps", "kills")),
                             (s, ("clarity", "start_clarity_cost"))):
            for key in keys:
                if source.get(key) is not None:
                    data[key] = source[key]
        if reason:
            data["reason"] = reason
        if self.last_action:
            data["last_action"] = self.last_action
        if self.bus is not None:
            try:
                await self.bus.publish(Event(name="task.resonance_pc_bstower_progress", payload=data))
            except Exception as exc:
                logger.warning("冬之塔进度发送失败 %s", exc)
        log_event("bstower.progress", **data)
        self.last_report = time.monotonic()
        return data

    def progress_message(self, s: dict) -> str:
        if type(s.get("floor")) is not int or self.start_sent:
            return f"正在等待冬之塔第 {self.done + 1} 轮载入。"
        prefix = f"第 {self.done + 1} 轮 · 深度 {s['floor'] + 1}"
        hp, maximum = self.enemy.get("hp"), self.enemy.get("maxHp")
        if type(hp) is int:
            target = "守卫" if self.enemy.get("guardian") or self.enemy.get("portalChallenge") else "敌人"
            health = f"{hp} / {maximum}" if maximum else str(hp)
            return f"{prefix} · {target}生命 {health}"
        return f"{prefix} · 击败 {(s.get('progress') or {}).get('kills', 0)} 个敌人"

    async def send(self, button: str) -> dict:
        if button != "@release":
            _check_cancel()
        return await self.bridge.run_async(self.bridge.execute_bstower_action, self.run_id,
                                           self.snapshot, button, uuid4().hex)

    async def release(self):
        if self.lease_at is not None:
            try:
                await self.send("@release")
            except Exception as exc:
                # The tower also expires the lease on its next update after three seconds.
                logger.warning("冬之塔后台更新将自动恢复 %s", exc)
            self.lease_at = None

    async def run(self, count: int, **settings) -> dict:
        try:
            self.options = normalize_bstower_options({"run_count": count, **settings})
        except ValueError as exc:
            return await self.report(str(exc), "blocked", "invalid_options")
        if not self.bridge or not self.bridge.enabled:
            return await self.report("冬之塔需要开启桥接输入器。", "blocked", "input_bridge_required")
        if self.cid:
            register_control(self.cid)
        try:
            await self.report("正在读取冬之塔，优先接续已有对局。")
            return await self._loop()
        except TargetRuntimeError as exc:
            _check_cancel()
            return await self.report(f"冬之塔桥接已停止，未重发操作。{exc}", "blocked", exc.code)
        finally:
            try:
                await self.release()
            finally:
                if self.cid:
                    release_control(self.cid)

    def plan(self, s: dict) -> str | None:
        s["strategy"] = self.options["strategy"]
        if _map_open(s):
            state = _board_state(s)
            if state != self.board:
                self.board = state
                self.avoid.clear()
                self.visits.clear()
                self.repeats.clear()
                self.recent.clear()
        s["avoid_cells"] = sorted(self.avoid)
        prepare_route(s, self.route_state)
        if s.get("blocked_guardian"):
            return None
        s["target_cell"] = self.target
        if s["ui"].get("choices"):
            return choose_event(s)
        if s.get("battle"):
            return choose_battle(s) or choose_event(s)
        cleared = final_room_cleared(s)
        if not cleared and s["ui"].get("menu") == "inventory" and (gear := choose_gear(s)):
            return gear
        if button := choose_event(s):
            return button
        if not _map_open(s):
            return None
        if not cleared and (gear := choose_gear(s)):
            return gear
        move = prepare_move(s, self.route_state, choose_route(s))
        if s.get("prepare_guardian") and (button := choose_event(s)):
            return button
        return move

    async def _finish(self, reason: str = "") -> dict:
        message = f"冬之塔已结算 {self.done} 轮。" if self.done else "当前没有进行中的对局，未开启新局。"
        if self.done and self.paid_runs == self.done:
            message += f"共转出 {self.total_gain} 观测者之魂。"
        if reason == "soul_target_reached":
            message += "已达到目标。"
        elif reason == "stop_after_round" and self.done:
            message += "已按要求停止。"
        return await self.report(message, "completed", reason)

    async def _start_or_restart(self, s: dict) -> dict | str | None:
        ui = s["ui"]
        controls = ui.get("controls") or ()
        if self.start_sent:
            return None
        if self._stop_after_round():
            return await self._finish("stop_after_round")
        cost, clarity = s.get("start_clarity_cost"), s.get("clarity")
        if type(cost) is not int or cost < 0 or type(clarity) is not int:
            return await self.report("未能确认新局费用或澄明度，已停止。", "blocked", "unknown_cost")
        if clarity < cost:
            return await self.report(f"已完成 {self.done} 轮，澄明度剩余 {clarity}，不足新局所需的 {cost} 点。",
                                     "blocked" if self.options["run_count"] else "completed", "insufficient_clarity")
        reserve = self.options["clarity_reserve"]
        if clarity - cost < reserve:
            return await self.report(
                f"已结算 {self.done} 轮。当前澄明度 {clarity}，开局消耗 {cost} 后将低于保留值 {reserve}，已停止。",
                "completed", "clarity_reserve")
        if not s.get("can_start"):
            return await self.report("游戏当前不允许开启新局。", "blocked", "cannot_start")
        unlocked = s.get("difficulty_limit")
        if type(unlocked) is not int or not 1 <= unlocked < len(DIFFICULTY_NAMES):
            return await self.report("未能确认已解锁难度，未开启新局。", "blocked", "unknown_difficulty")
        difficulty = self.options["difficulty"] or unlocked
        if difficulty > unlocked:
            return await self.report(
                f"「{DIFFICULTY_NAMES[difficulty]}」尚未解锁，当前最高为「{DIFFICULTY_NAMES[unlocked]}」。未开启新局。",
                "blocked", "difficulty_locked")
        if "observerReturn" in controls and ui.get("completion"):
            return "observerReturn"
        if ui.get("ending_menu") and not ui.get("menu") and "restart" in controls:
            return "restart"
        if ui.get("menu") == "restart" or ui.get("status") == "newGame":
            if ui.get("difficultyIndex", 1) != difficulty:
                button = f"difficulty{difficulty}"
                if ui.get("menu") == "restart" and button in controls:
                    return button
                if "start" in controls:
                    return await self.report("当前开局页面无法选择指定难度，未消耗澄明度。",
                                             "blocked", "difficulty_unavailable")
                return None
            if "start" in controls:
                # Bind both preferences to this snapshot. The game's main
                # thread rechecks them immediately before the paid action.
                s["start_difficulty"] = difficulty
                s["clarity_reserve"] = reserve
                return "start"
        return None

    async def _observe_trial_gift(self, s: dict) -> None:
        # The first snapshot after the gift can already be on the next floor.
        if s.get("floor") not in (26, 27) or self.trial_gift_reported:
            return
        count = (s.get("player") or {}).get("outsiderSouls")
        gained = type(count) is int and self.outsider_souls is not None and count > self.outsider_souls
        if type(count) is int:
            self.outsider_souls = count
        gift = outsider_soul_status(s)
        if gift == "received" or gained:
            message = "已领取外来者之魂。"
        elif gift == "claimed":
            message = "当前难度已领取过外来者之魂。"
        elif gift == "full":
            message = "外来者之魂已达到持有上限。"
        else:
            return
        self.trial_gift_reported = True
        await self.report(message)

    async def _decide(self, s: dict) -> dict | str | None:
        ui = s.get("ui") or {}
        if s.get("scene") == "home":
            if not self.current_run and not self.start_sent and self._stop_after_round():
                return await self._finish("stop_after_round")
            if not self.entered and self.current_run is None and s.get("can_enter"):
                return "@enter"
            return None
        if s.get("activity_id") != 86000462:
            return None
        if any(ui.get(k) for k in ("busy", "moving", "playback", "collecting", "animation", "pending_turn")):
            return None
        if s.get("record_status") == "empty" and ui.get("status") == "newGame" and not self.current_run:
            return await self._start_or_restart(s)
        if s.get("status") != "ready" or not s.get("run_id"):
            return None
        game_id = s["run_id"]
        if self.start_sent and game_id == self.start_previous:
            return None
        if self.current_run and self.current_run != game_id:
            return await self.report("检测到其他对局，已停止本次任务。", "blocked", "run_changed")
        final_square = (s.get("progress") or {}).get("ending") == "lastSquare"
        if final_square and ui.get("retry_collection") and not ui.get("receipted"):
            if self.finish_retries >= 2 or "retry" not in (ui.get("controls") or ()):
                return await self.report("游戏未确认本局结算，已保留存档，未开下一局。",
                                         "blocked", "settlement_not_confirmed")
            return "retry" if time.monotonic() >= self.retry_after else None
        if final_square and ui.get("ending_menu") and not ui.get("receipted"):
            # A pre-existing result can become visible just before the game
            # restores its receipt. Never claim it as a newly played round.
            return None
        if final_square and ui.get("receipted"):
            if self.current_run:
                self.done += 1
                self.current_run = None
                gain = ui.get("observerGain")
                if ui.get("completion") and type(gain) is int and gain >= 0:
                    self.total_gain += gain
                    self.paid_runs += 1
                if self._stop_after_round():
                    return await self._finish("stop_after_round")
                target = self.options["soul_target"]
                if target and self.total_gain >= target:
                    return await self._finish("soul_target_reached")
                if self.options["run_count"] and self.done >= self.options["run_count"]:
                    return await self._finish()
                if target and self.paid_runs != self.done:
                    return await self.report("本轮已结算，但未能核实转出数量，已停止开局。",
                                             "blocked", "unknown_observer_gain")
                await self.report(f"第 {self.done} 轮已结算，准备下一轮。")
                self.target, self.board = None, None
                self.route_state.clear()
                self.visits.clear()
                self.avoid.clear()
                self.recent.clear()
                self.repeats.clear()
                await self.release()
                self.run_id = uuid4().hex
                return None
            return await self._start_or_restart(s)
        if not self.current_run:
            self.current_run = game_id
            self.outsider_souls = None
            self.trial_gift_reported = False
            self.start_sent = False
            self.start_previous = None
            self.finish_retries = 0
            self.retry_after = 0.0
            await self.report(f"正在进行第 {self.done + 1} 轮，深度 {s['floor'] + 1}。")
        await self._observe_trial_gift(s)
        command = self.plan(s)
        if s.get("blocked_guardian"):
            return await self.report("同一敌人多次挑战失败，尚无新的强化或补给，已暂停以保留局内金币。",
                                     "blocked", "guardian_retry_exhausted")
        return command

    async def _loop(self) -> dict:
        clock = _ProgressClock()
        while True:
            _check_cancel()
            s = await self.bridge.run_async(self.bridge.read_bstower_snapshot, self.run_id,
                                            include_map=True, include_preview=True)
            self.snapshot = s
            _check_cancel()
            ui = s.get("ui") or {}
            if self.last_walk and self.last_walk == ui.get("interrupted_walk"):
                # Losing focus clears the native route. Undo only this walk's
                # retry accounting, even if the user has already switched back.
                self.last_walk = None
                self.avoid.discard(self.target)
                if self.visits[self.target]:
                    self.visits[self.target] -= 1
                if self.recent and self.recent[-1][0] == self.last_action:
                    self.recent.pop()
            # Animation snapshots temporarily omit the combat object. Keep
            # the latest confirmed HP during playback of the same fight.
            if s.get("scene") != "battle" or not ui.get("playback") or s.get("battle"):
                self.enemy = (s.get("battle") or {}).get("enemy") or {}
            now = time.monotonic()
            waiting = clock.observe(s, self.done, now)
            if s.get("wait_reason") == "tower_not_open" and waiting > 8:
                return await self.report("未找到可操作的冬之塔，请打开活动首页或塔内对局。",
                                         "blocked", "tower_not_open")
            long_scene = ui.get("animation") or ui.get("collecting") or s.get("scene") in ("ending", "story")
            if waiting > (90 if long_scene else 25):
                detail = s.get("wait_reason") or ui.get("menu") or s.get("scene")
                return await self.report(f"冬之塔界面长时间没有进展（{detail}），已保留当前进度。",
                                         "blocked", "no_progress")
            if s.get("activity_id") == 86000462 and (self.lease_at is None or now - self.lease_at > 0.9):
                result = await self.send("@renew")
                if result["status"] != "submitted":
                    await asyncio.sleep(0.25)
                    continue
                self.lease_at = now
            changed_floor = (self.current_run and self.current_run == s.get("run_id")
                             and s.get("status") == "ready" and self.last_depth != s.get("floor"))
            if not self.stopping and self._stop_after_round():
                await self.report("收到停止请求。当前对局结算后不再开新局。")
            elif now - self.last_report >= 5 or changed_floor:
                await self.report(self.progress_message(s))
            command = await self._decide(s)
            if isinstance(command, dict):
                return command
            if not command:
                await asyncio.sleep(_poll_delay(s, waiting, clock.rate))
                continue
            key = (s.get("token"), command)
            is_cell = command.startswith("cell")
            # Tokens change even for reversible UI actions (select/deselect, open/close).
            # Detect a cycle using game progress, independent of the render revision.
            enemy = (s.get("battle") or {}).get("enemy") or {}
            player = s.get("player") or {}
            trace = (command, s.get("floor"), s.get("pos"), player.get("hp"), player.get("gold"),
                     enemy.get("hp"), enemy.get("stance"), enemy.get("mirrorsLeft"), enemy.get("breakWait"),
                     enemy.get("orbWard"),
                     ui.get("dialogId"), ui.get("storyPage"),
                     ui.get("storyOffset"), ui.get("menu"), ui.get("choicePage"), str(ui.get("choices")),
                     ui.get("service_offset"), ui.get("inventory_offset"), str(player.get("equipped")),
                     str(player.get("orbs")), str(player.get("supplies")))
            if self.recent.count(trace) >= 4:
                return await self.report(f"同一操作反复出现（{command}），已保留对局。", "blocked", "action_loop")
            if self.repeats[key] and waiting < 1.2:
                await asyncio.sleep(0.18)
                continue
            if self.repeats[key] >= (1 if is_cell else 2):
                if is_cell:
                    self.avoid.add(int(command[4:]))
                    continue
                return await self.report(f"操作 {command} 后界面没有变化，已停止重复操作。", "blocked", "no_response")
            if command in ("start", "restart", "observerReturn") and self._stop_after_round():
                return await self._finish("stop_after_round")
            result = await self.send(command)
            if result["status"] == "submitted":
                remember_field_action(s, self.route_state, command)
                self.last_action = command
                self.last_walk = result.get("request_id") if is_cell else None
                self.recent.append(trace)
                self.repeats[key] += 1
                if command == "@enter":
                    self.entered = True
                elif command == "retry":
                    self.finish_retries += 1
                    self.retry_after = time.monotonic() + 3
                    await self.report(f"正在重试本局结算（{self.finish_retries}/2），等待游戏确认。")
                elif command in ("next", "clueClose", "skipDialogue", "skipGuest", "skipVisit"):
                    # An asynchronous story can interrupt a walk even though
                    # the active floor and all its tile types stay unchanged.
                    self.avoid.clear()
                    self.visits.clear()
                    self.repeats.clear()
                elif command == "start":
                    self.start_sent = True
                    self.start_previous = s.get("run_id")
                    await self.report(f"已提交第 {self.done + 1} 轮开局，等待游戏确认。")
                elif is_cell:
                    self.target = int(command[4:])
                    if s.get("route_waypoint") == self.target:
                        self.avoid.clear()
                        self.visits.clear()
                    self.visits[self.target] += 1
                    if self.visits[self.target] >= 2:
                        self.avoid.add(self.target)
            elif result.get("reason") == "renew_required":
                self.lease_at = None
            elif is_cell and result.get("reason") == "not_target":
                self.avoid.add(int(command[4:]))
            elif result.get("reason") in ("start_unavailable", "wrong_activity", "unsupported_control"):
                return await self.report(f"未满足游戏操作条件（{command}），已停止。", "blocked", result["reason"])
            await asyncio.sleep(_after_action_delay(command) if result["status"] == "submitted" else 0.14)
