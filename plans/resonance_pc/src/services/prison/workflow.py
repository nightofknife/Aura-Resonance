"""One automatic visit. An acknowledged tap is never a business receipt."""
from __future__ import annotations

import asyncio
import time

from packages.aura_core.observability.events import Event
from packages.aura_core.utils.exceptions import StopTaskException

from . import areas, equipment, incidents, research
from .controls import Controls, MAIN, OPERATIONS
from .history import PlanningHistory
from .ledger import LedgerError, PrisonLedger
from .market import routes
from .model import RESOURCES, available_budget
from .observation import Pause, SnapshotReader, check_cancel
from .planner import plan
from .recovery import recover_receipt
from .sourcing import extend_plan
from .roster import crew_gap
from .resources import entry_funding, resource_plan


def _proposal(action):
    # Time advances while opening a view. Quantities, instance IDs, duration,
    # prices, rewards, selected slot and reservations must all still match.
    return {k: v for k, v in action.items() if k not in {"finish_at", "not_before"}}


def _next_cutover(now, move=None):
    """Keep a payment and its evidence on the same game day (05:00 UTC+8)."""
    reset = ((now + 10800) // 86400 + 1) * 86400 - 10800
    margin = 45
    if move and move["operation"] == "travel":
        margin += 2 * move["duration_seconds"] + 45
    return reset + 10 if reset - now <= margin else None


def _reason(exc):
    if isinstance(exc, Pause):
        return str(exc)
    if isinstance(exc, LedgerError):
        return f"角色存档或操作回执待核对（{exc.reason}）。"
    return f"无法继续核实整顿中心状态（{getattr(exc, 'code', type(exc).__name__)}）。"


class AutoRun:
    """A visit always re-plans from live stock, never from a saved action queue."""

    def __init__(self, bridge, store, execution, *, bus=None, cid="", trial=None):
        self.reader = SnapshotReader(bridge)
        self.ui = Controls(self.reader, execution)
        self.bus = bus
        self.cid = cid
        self.store = store
        self.trial = trial
        self.sequence = 0
        self.ledger = None
        self.history = None
        self.book_listing = []
        self.research_level = None
        self.max_actions = 96
        self.capabilities = set(OPERATIONS)
        self.snapshot = None
        self.remaining = None
        self.level_before = None
        self.done = []
        self.forecast = {}

    async def progress(self, message):
        if self.bus:
            self.sequence += 1
            await self.bus.publish(Event(name="task.resonance_pc_auto_prison_management_progress", payload={
                "schema": "resonance_pc.auto_prison_management_progress.v1", "cid": self.cid,
                "sequence": self.sequence, "message": message,
            }))

    def _planning_inputs(self, snapshot):
        data = dict(snapshot, capabilities=sorted(self.capabilities), unit_costs=self.ledger.unit_costs(),
                    quotes=self.ui.market.current(snapshot["now"]),
                    capture_routes=[self.ui.roster.route] if self.ui.roster.route else [],
                    travel_routes=routes(snapshot))
        if self.history:
            data.update(self.history.planning_times(snapshot["now"]))
        if self.trial:
            self.remaining = self.trial.remaining()
        if "upgrade_train" in self.capabilities:
            data.update(equipment.qualification(snapshot, self.ledger.data))
        if self.book_listing:
            data.update(research.offers(snapshot, available_budget(snapshot, self.remaining), self.book_listing))
        return data, dict(self.remaining), self.ledger.data, set(self.ui.market.surveyed)

    async def _replan(self, snapshot):
        self.ledger.reconcile_for_plan(snapshot)
        # A large mixed search can last seconds. Let the task loop handle
        # stop requests while the worker sees only immutable decision inputs.
        result = await asyncio.to_thread(self._forecast, *self._planning_inputs(snapshot))
        check_cancel()
        return result

    @staticmethod
    def _forecast(data, budget, history, surveyed):
        forecast = plan(data, budget=budget, history=history)
        first = forecast["actions"][0]["operation"] if forecast["actions"] else None
        if first not in {"claim_task", "claim_level", "weekly_bonus", "collect_products", "collect_raw"}:
            remedy, message = incidents.response(data)
            if remedy:
                forecast.update(actions=[remedy], reason=message)
                return forecast
            if message:
                forecast["attention"] = message
        forecast = extend_plan(forecast, data, budget, surveyed)
        forecast = resource_plan(forecast, data, budget)
        if not forecast["actions"] and forecast.get("attention"):
            forecast["reason"] = forecast["attention"] + "。" + forecast["reason"]
        return forecast

    async def _observe_result(self, pending):
        stop = time.monotonic() + 12
        while True:
            await asyncio.sleep(0.45)
            self.snapshot = await self.reader.read()
            receipt = recover_receipt(pending, self.snapshot)
            if receipt:
                receipt.pop("recovered", None)
                return receipt
            if time.monotonic() >= stop:
                raise Pause("未能同时核实目标和收支，已保留待核对操作，禁止重复提交。")
            if self.snapshot["now"] > (pending.get("last_observation") or pending["before"])["now"]:
                pending["last_observation"] = self.snapshot

    def _settle_trial(self, token, receipt):
        # Keep the per-trip ceiling charged even when an observed journey
        # settled lower. The character ledger uses the measured trip costs.
        if self.trial:
            trial = dict(receipt)
            if receipt["operation"] == "admit":
                # Deferred admission fees retain their reservation until the
                # overview reflects the debit.
                trial.pop("coins_spent", None)
            if receipt.get("fatigue_reserved"):
                trial["fatigue_spent"] = receipt["fatigue_reserved"]
            self.trial.settle(token, trial)

    async def _execute(self, action):
        params = await self.ui.preview(action)
        before = self.snapshot = await self.reader.read()
        if action["operation"] == "top_up" and "automatic" in action:
            funding = entry_funding(before, self.capabilities, self.remaining)
            fresh = {"actions": [funding] if funding else []}
        else:
            fresh = await self._replan(before)
        if (not fresh["actions"] or _proposal(fresh["actions"][0]) != _proposal(action)
                or fresh["actions"][0].get("not_before", 0) > before["now"]):
            self.forecast = fresh
            if action["operation"] in {"buy", "sell"}:
                await self.ui.market.clear_selection(params)
            if action["operation"] in areas.OPERATIONS:
                await self.ui.navigate(await self.ui.panel(), "cancel_area")
            if action["operation"] == "upgrade_train":
                await self.ui.navigate(await self.ui.panel(), "close_train_upgrade")
            return False
        action = fresh["actions"][0]
        check_cancel()
        if action["operation"] == "upgrade_train":
            qualification = equipment.qualification(before, self.ledger.data)
            if not qualification:
                raise Pause("未核实完整的车载设备材料成本。")
            before.update(material_costs=qualification["material_costs"])
        token = self.ledger.prepare(action, before)
        if self.trial:
            try:
                reserved = dict(action["cost"])
                if action["operation"] == "admit":
                    reserved["coins"] += action["daily_fee"]
                self.trial.reserve(token, dict(action, cost=reserved))
            except Exception:
                self.ledger.reject(token, "reservation_failed")
                raise
        command = "open_overview" if action.get("automatic") and action["operation"] == "top_up" else action["operation"]
        reply = await self.ui.command(before, command, token, **params)
        if reply["status"] == "blocked":
            reason = reply.get("reason") or "blocked"
            if reason == "duplicate_request":
                raise Pause("桥接检测到重复请求，已保留原操作，等待核实回执。")
            self.ledger.reject(token, reason)
            if self.trial:
                self.trial.release(token)
            if action["operation"] in {"buy", "sell"}:
                await self.ui.market.clear_selection(params)
            raise Pause(f"提交前游戏条件已变化（{reason}）。")
        if action["operation"] == "capture":
            await self.ui.roster.arrest(action, token)
        if action["operation"] == "travel":
            await self.progress(f"前往{action['city']}，到站后将复核疲劳和实际扣款。")
            await self.ui.market.arrival(action)
        if action["operation"] in areas.CONTRACTS:
            row = await self.ui.wait("UI/Common/Prompt/Prompt", test=lambda p: p.get("confirm_token") == token)
            await self.ui.navigate(row, "confirm_new_room", confirm_token=token, **params)
        if action["operation"] in {"transfer", "fleet", "weekly_accept", "top_up"} and not action.get("automatic"):
            row = await self.ui.wait("UI/Common/Prompt/Prompt", test=lambda p: p.get("confirm_token") == token)
            if action["operation"] in {"transfer", "fleet"}:
                await self.ui.navigate(row, "confirm_" + action["operation"], confirm_token=token)
            elif action["operation"] == "top_up":
                await self.ui.navigate(row, "confirm_top_up", confirm_token=token, quantity=action["quantity"])
            else:
                if row.get("weekly_confirm") != action["order_id"]:
                    raise Pause("周单确认内容已变化。")
                await self.ui.navigate(row, "confirm_weekly", confirm_token=token, order_id=action["order_id"])
        receipt = await self._observe_result(self.ledger.pending_action)
        self._settle_trial(token, receipt)
        self.ledger.confirm(token, self.snapshot, receipt)
        for key in RESOURCES:
            self.remaining[key] -= receipt.get(key + "_spent", 0)
        self.done.append({"operation": action["operation"], "status": receipt["status"]})
        await self.progress(f"已核实第 {len(self.done)} 项，当前 {self.snapshot['level']} 级，经验 {self.snapshot['xp']}。")
        if action["operation"] in areas.OPERATIONS:
            await areas.finish(self.ui, action)
        elif action["operation"] == "resolve_event":
            row = await self.ui.panel()
            if row["panel"] == incidents.EVENT:
                await self.ui.navigate(row, "close_incident")
            await self.ui.settle()
        elif action["operation"] == "capture":
            await self.ui.roster.finish()
            if before["level"] == before["level_cap"]:
                self.ui.roster.available = False
        else:
            await self.ui.settle()
        if action["operation"] in {"buy", "sell"}:
            self.ui.market.invalidate("sell")
            await self.ui.market.refresh(action["operation"])
        elif action["operation"] in {"deliver", "weekly_deliver", "manufacture", "deposit",
                                      "withdraw", "station_load", "collect_products", "collect_raw", "schedule"}:
            self.ui.market.invalidate("sell")
        return True

    async def _visit(self):
        if self.ledger.blocked_reason:
            raise LedgerError(self.ledger.blocked_reason)
        due = _next_cutover(self.snapshot["now"])
        if due:
            self.forecast = {"next_check_at": due, "commitments": self.ledger.data.get("commitments") or []}
            return "即将到达游戏日结时间，已保留进度，待日结后再核对余额。"
        # Keep the opening spending ceiling independent of later income and regeneration.
        # The planner deducts pending transfers and daily fees from current balances.
        self.remaining = {k: self.snapshot.get(k) or 0 for k in RESOURCES}
        self.remaining["fatigue"] = max(0, self.snapshot["fatigue_max"] - self.snapshot["fatigue"])
        if self.trial:
            self.remaining = self.trial.remaining()
        funding = entry_funding(self.snapshot, self.capabilities, self.remaining)
        if funding:
            if self.max_actions <= 0:
                raise Pause("只读巡检不会打开需要补充保证金的总览。")
            await self.progress(f"本次打开总览需补充保证金 {funding['quantity']:,} 铁盟币，先核对余额。")
            if not await self._execute(funding):
                raise Pause("保证金金额已变化，本次未继续。")
        await self.ui.overview()
        if self.snapshot.get("city_id") and "deliver" in self.capabilities:
            await self.ui.orders()
            if self.snapshot["level"] >= 20:
                await self.ui.orders(weekly=True)
            await self.ui.overview()
        self.snapshot = await self.reader.read()
        replans = 0
        began = time.monotonic()
        while True:
            check_cancel()
            if time.monotonic() - began > 2700:
                return "已保存本轮确认的进度，下次从现有计时和订单继续。"
            if (len(self.done) < self.max_actions and self.snapshot.get("research_level") != self.research_level
                    and research.book_required(self.snapshot, available_budget(self.snapshot, self.remaining), self.capabilities)):
                await self.progress("正在核对研发中心可兑换的图纸和已掌握的配方。")
                row = await self.ui.books()
                self.book_listing = row["commodities"]
                self.research_level = self.snapshot["research_level"]
                await self.ui.overview()
                self.snapshot = await self.reader.read()
            if (self.snapshot["level"] == self.snapshot["level_cap"] and len(self.done) < self.max_actions
                    and await self.ui.market.compare(self.snapshot, self.capabilities)):
                self.snapshot = await self.reader.read()
            self.forecast = await self._replan(self.snapshot)
            if self.forecast.get("inspect_market") and len(self.done) < self.max_actions:
                await self.progress(self.forecast["reason"])
                await self.ui.market.refresh(self.forecast["inspect_market"])
                self.snapshot = await self.reader.read()
                continue
            if not self.forecast["actions"]:
                gap = crew_gap(self.forecast, self.snapshot)
                if (gap and not self.forecast.get("attention") and self.ui.roster.available is None and len(self.done) < self.max_actions
                        and {"capture", "admit", "staff", "schedule"} <= self.capabilities):
                    await self.progress(f"生产还缺 {gap} 人，核对扫荡资格、人员名额和澄明度。")
                    route = await self.ui.roster.inspect(gap, available_budget(self.snapshot, self.remaining))
                    self.snapshot = await self.reader.read()
                    if route:
                        continue
                    return "当前缺少可上岗人员，本日未能核实可用的抓捕关卡或剩余额度。"
                return self.forecast["reason"]
            action = self.forecast["actions"][0]
            if action.get("not_before", 0) > self.snapshot["now"]:
                self.forecast["next_check_at"] = action["not_before"]
                return "已安排后续事项，等待游戏内计时结束。"
            if len(self.done) >= self.max_actions:
                return "本次操作已完成，下一次将按最新状态继续。"
            due = _next_cutover(self.snapshot["now"], action)
            if due:
                self.forecast["next_check_at"] = due
                return "下一步可能跨过游戏日结，已保留进度，待日结后再核对库存和费用。"
            await self.progress(self.forecast["reason"])
            if await self._execute(action):
                replans = 0
            else:
                replans += 1
                if replans >= 3:
                    raise Pause("提交前条件持续变化，已暂停本次经营。")

    def _result(self, status, reason, page=None):
        state = self.snapshot or {}
        phase = self.forecast.get("phase")
        if state:
            phase = "leveling" if state["level"] < state["level_cap"] else "profit"
        ok = status in {"completed", "waiting"} and page == MAIN
        return {
            "schema": "resonance_pc.auto_prison_management.v1", "continue_workflow": ok, "success": ok,
            "phase": phase, "status": status, "reason": reason, "pending_action": None,
            "level": state.get("level"), "xp": state.get("xp"), "confirmed": len(self.done),
            "results": list(self.done), "page_after": "main" if page == MAIN else page,
            "stopped_at": None if ok else len(self.done) + 1,
            "level_before": self.level_before, "level_after": state.get("level"), "returned_to_start": page == MAIN,
            "next_check_at": self.forecast.get("next_check_at"),
            "commitments": self.forecast.get("commitments", []), "attention": self.forecast.get("attention"),
        }

    async def _locked_run(self):
        pending = self.ledger.pending_action
        if pending and pending.get("operation") == "travel" and pending.get("state") == "possibly_sent":
            from .market import stations
            from .supply import city_name
            row = await self.ui.panel()
            target = stations().get(city_name(pending["action"]["city"]))
            if target and row.get("destination_id") == target and row.get("arrived") != 2:
                await self.progress("发现未结算行程，正在核对目标车站和到达结果。")
                await self.ui.market.arrival(pending["action"], resume=True)
        self.snapshot = await self.reader.read()
        self.level_before = self.snapshot["level"]
        if (pending and pending.get("state") == "possibly_sent" and self.snapshot.get("panel") == MAIN
                and not self.snapshot.get("automatic_debit") and self.snapshot.get("balance")):
            op = pending.get("operation", "")
            page = "orders" if op == "deliver" else "weekly" if op.startswith("weekly_") else None
            if page and self.snapshot.get(page) is None:
                # A freshly started game may not have loaded the order board.
                # Open only the list. The unconfirmed delivery is never reissued.
                await self.ui.orders(weekly=page == "weekly")
                self.snapshot = await self.reader.read()
        self.history = PlanningHistory(self.ledger.data.get("planning_history"), self.snapshot["version"], self.snapshot["now"])
        self.ui.market.restore(self.history, self.snapshot.get("city"))
        self.ledger.begin_run(self.snapshot)
        if (pending and pending.get("state") == "possibly_sent" and pending.get("operation") == "schedule"
                and self.ledger.pending_action):
            await asyncio.sleep(1.05)
            second = await self.reader.read()
            proof = recover_receipt(self.ledger.pending_action, second)
            if proof:
                self.ledger.confirm(pending["action_id"], second, proof)
            self.snapshot = second
        if pending and self.trial and not self.ledger.pending_action:
            entry = self.ledger.data["entries"][pending["action_id"]]
            self._settle_trial(pending["action_id"], entry["receipt"])
        try:
            reason = await self._visit()
            row = await self.ui.return_main()
            self.snapshot = await self.reader.read()
            if (self.snapshot["panel"] != row["panel"] or self.snapshot.get("map_open")
                    or self.snapshot.get("reward_visible") or self.snapshot.get("arrived") != 2
                    or self.snapshot.get("station_status") != -1):
                raise Pause("最后一次读数未确认停靠主界面，后续工作流已停止。")
            result = self._result("completed", reason, row["panel"])
        except (asyncio.CancelledError, StopTaskException):
            result = self._result("cancelled", "本次操作已停止，下次运行先核对存档。")
            self.ledger.finish_run(self.snapshot, result)
            raise
        except Exception as exc:
            # The last complete snapshot may predate the panel transition or a disconnect.
            result = self._result("blocked", _reason(exc))
        stats = self.ledger.finish_run(self.snapshot, {
            **result, "plan": self.forecast,
            "planning_history": self.history.export(self.ui.market.live, self.snapshot["now"]),
        })
        result.update(stats)
        result["commitments"] = [{k: r.get(k) for k in ("kind", "finish_at")}
                                 for r in result.get("commitments", [])]
        if result["pending_action"]:
            result["pending_action"] = {k: result["pending_action"].get(k) for k in ("operation", "state", "reason")}
        if result["pending_action"] or result["blocked_reason"]:
            if result["success"]:
                result["reason"] = "存在待核对的经营操作或账本差额。"
            result.update(success=False, continue_workflow=False, status="blocked")
        return result

    async def run(self):
        try:
            await self.progress("正在核对桥接、角色和本地整顿中心存档。")
            await self.reader.bind()
            with PrisonLedger(self.store, self.reader.account_key).locked() as self.ledger:
                return await self._locked_run()
        except (asyncio.CancelledError, StopTaskException):
            raise
        except Exception as exc:
            return self._result("blocked", _reason(exc))
