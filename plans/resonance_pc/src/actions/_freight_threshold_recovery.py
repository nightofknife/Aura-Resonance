"""Per-city recovery orchestration with observed fatigue and independent thresholds."""
from __future__ import annotations

from asyncio import CancelledError
from collections.abc import Callable
from copy import deepcopy
from typing import Any

from packages.resonance_shared.freight_parameters import FATIGUE_MEDICINES
from packages.aura_core.observability.logging.core_logger import logger

from ._freight_recovery_policy import plan_threshold_water_use, planned_water_cups
from ._freight_fatigue_ledger import FreightFatigueLedger


class RecoveryStopError(RuntimeError):
    def __init__(self, code: str, detail: dict):
        super().__init__(code)
        self.code, self.detail = code, detail


class FreightRecoverySession:
    """Execute recovery with the options validated by the freight action."""

    def __init__(self, *, water_enabled, bento_enabled, water_start, water_stop,
                 bento_start, bento_stop, priority, refresh_fatigue, water_counts,
                 has_rest, drink_water, consume_bentos, emit=None, travel_cost=None,
                 medicine_enabled=False, medicine_start=600, medicine_stop=100,
                 medicine_limits=None, consume_medicine=None, planned_water=None, replan_water=None):
        self.water_enabled, self.bento_enabled = water_enabled, bento_enabled
        self.planned_water = planned_water
        self.replan_water = replan_water
        self.water_start, self.water_stop = water_start, water_stop
        self.bento_start, self.bento_stop = bento_start, bento_stop
        self.priority = list(priority or [])
        self.refresh_fatigue, self.water_counts = refresh_fatigue, water_counts
        self.has_rest, self.drink_water = has_rest, drink_water
        self.consume_bentos, self.emit = consume_bentos, emit
        self.events: list[dict] = []
        self.water_plans: list[dict] = []
        self.final_fatigue: int | None = None
        self.ledger = FreightFatigueLedger()
        self.start_profile_valid: Callable[[], bool] | None = None
        self.travel_cost = travel_cost
        self.medicine_enabled = medicine_enabled
        self.medicine_start, self.medicine_stop = medicine_start, medicine_stop
        self.medicine_limits = dict(medicine_limits or {})
        self.consume_medicine = consume_medicine
        self.medicine_usage: dict[str, int] = {}

    def invalidate_fatigue(self):
        """An unmeasured operation makes the preceding reading historical."""
        self.final_fatigue = None
        self.ledger.invalidate("unmeasured_operation")

    def begin_travel(self, leg):
        cost = None
        if self.travel_cost is not None:
            try:
                cost = self.travel_cost(leg)
            except (KeyError, ValueError, TypeError, LookupError, RuntimeError) as exc:
                if "cancel" in str(getattr(exc, "code", "")).lower():
                    raise
                # Missing route data requires an observation after arrival.
                pass
        self.ledger.begin_travel()
        self.final_fatigue = None
        return cost

    def observe_travel(self, travel, cost):
        departure = travel.get("departure_fatigue") if isinstance(travel, dict) else None
        if (isinstance(departure, dict) and departure.get("success") is True
                and departure.get("source") == "departure_map"
                and type(departure.get("max_fatigue")) is int and departure["max_fatigue"] > 0):
            self.ledger.set_observed(departure.get("current_fatigue"), "departure_map",
                                     departure["max_fatigue"])
        else:
            self.ledger.invalidate("departure_fatigue_unrecognized")
        self.ledger.observe_travel(travel, cost)
        self.final_fatigue = None

    def _set_observed(self, current, source):
        self.final_fatigue = self.ledger.set_observed(current, source)

    def _track_event(self, event):
        tracking = self.ledger.snapshot()
        event.update(current_fatigue=tracking["current_fatigue"],
                     fatigue_source=tracking["source"], final_fatigue=self.final_fatigue,
                     fatigue_tracking=tracking)

    @property
    def enabled(self):
        return (self.water_enabled or self.bento_enabled or self.medicine_enabled
                or bool(self.planned_water and self.planned_water.get("enabled")))

    @property
    def completed_water_cups(self):
        """Count confirmed cups, including receipts retained from a partial visit."""
        total = 0
        for event in self.events:
            water = event.get("sparkling_water") or {}
            count = water.get("completed_count")
            if water.get("triggered") and type(count) is int and count > 0:
                total += count
        return total

    def _has_remaining_water_stop(self, city_index):
        plan = self.planned_water
        if not plan or not plan.get("enabled") or plan.get("free_uses") == 0 or self.completed_water_cups:
            return False
        last_stop = plan.get("fallback_city_index")
        if last_stop is None and plan.get("planned"):
            last_stop = plan["city_index"]
        return last_stop is not None and city_index <= last_stop

    def planned_water_due(self, city_index):
        if not self._has_remaining_water_stop(city_index):
            return False
        plan = self.planned_water
        return ((plan.get("planned") and plan["city_index"] == city_index)
                or plan.get("fallback_city_index") == city_index)

    async def _emit(self, stage, state, event, **data):
        if self.emit is not None:
            if stage == "sparkling_water" and self.planned_water and self.planned_water.get("enabled"):
                data.update(sparkling_water_plan={"route_plan": deepcopy(self.planned_water)},
                            sparkling_water={"completed_count": self.completed_water_cups})
            await self.emit(stage, state, city_index=event["city_index"],
                            current_city=event["city_name"],
                            data={"scope": event["scope"], "phase": event["phase"],
                                  "fatigue_tracking": self.ledger.snapshot(), **data})

    @staticmethod
    def _observed(value):
        return type(value) is int and value >= 0

    def _startup_departure_estimate(self, event, baseline, confirmed_trade_fatigue):
        """Recheck the startup snapshot at the first departure, after trading."""
        if (len(self.events) != 1 or event["scope"] != "route" or event["city_index"] != 0
                or event["phase"] != "pre_departure" or event["estimate_source"] != "profile"
                or not self._observed(baseline) or not self._observed(confirmed_trade_fatigue)
                or self.start_profile_valid is None or self.start_profile_valid() is not True):
            return None
        return baseline + confirmed_trade_fatigue

    def _skip(self, reason, page_state, fatigue):
        return {"success": True, "triggered": False, "status": "skipped", "reason": reason,
                "page_state": page_state, "final_fatigue": self.final_fatigue,
                "current_fatigue": fatigue, "fatigue_source": self.ledger.source}

    async def _check_water(self, event, page_state, rest_stop, planned_due, remaining):
        city_name, city_index = event["city_name"], event["city_index"]
        current = self.ledger.current_fatigue
        before_water_source = self.ledger.source
        selection = None
        reason = "disabled"
        if planned_due or (self.water_enabled and current > self.water_start):
            if not self.has_rest(city_name):
                reason = "no_rest_in_city"
            else:
                if remaining is None:
                    remaining, _ = self.water_counts()
                if self.planned_water and self.planned_water.get("enabled"):
                    self.planned_water["free_uses"] = remaining
                if planned_due:
                    count = planned_water_cups(current, remaining)
                    reason = ("selected" if count else "no_remaining_free_uses" if remaining == 0
                              else "positive_fatigue_guard")
                    planned = {"mode": "planned_stop", "planned": count > 0, "reason": reason,
                               "estimated_drink_count": self.planned_water["drink_count"],
                               "current_fatigue": current, "free_uses": remaining, "drink_count": count,
                               "recovery_amount": count * 50, "immediate_fatigue": current - count * 50}
                else:
                    planned = plan_threshold_water_use(current, self.water_start, self.water_stop, remaining)
                planned.update(city_name=city_name, city_index=city_index, scope=event["scope"],
                               phase=event["phase"], fatigue_source=self.ledger.source)
                self.water_plans.append(deepcopy(planned))
                reason = planned["reason"]
                if planned["planned"]:
                    selection = planned
        elif self.water_enabled:
            reason = "below_start_threshold"
        elif self.planned_water and self.planned_water.get("enabled"):
            reason = "not_planned_stop"
        event["sparkling_water"] = self._skip(reason, page_state, current)
        if selection:
            event["sparkling_water"] = {"triggered": True, "success": False,
                "status": "running", "requested_count": selection["drink_count"],
                "completed_count": 0, "final_fatigue": None}
            await self._emit("sparkling_water", "started", event, selection=selection)
            # Do not expose a stale pre-consumption reading as the final observation.
            event["final_fatigue"] = None
            self.invalidate_fatigue()
        else:
            await self._emit("sparkling_water", "skipped", event, reason=reason)
        rest = (await rest_stop(selection, page_state) if rest_stop else
                {"sparkling_water": await self.drink_water(selection, page_state)} if selection else
                {"page_state": page_state})
        water = rest.get("sparkling_water")
        if isinstance(water, dict):
            page_state = water.get("page_state", page_state)
        page_state = rest.get("page_state", page_state)
        if selection:
            if (not isinstance(water, dict) or type(water.get("completed_count")) is not int
                    or not 0 <= water["completed_count"] <= selection["drink_count"]):
                raise RecoveryStopError("sparkling_water_not_completed", event)
            event["sparkling_water"].update(water, triggered=True, requested_count=selection["drink_count"])
            if (self.planned_water and self.planned_water.get("enabled")
                    and type(water.get("remaining_free_uses")) is int):
                self.planned_water["free_uses"] = water["remaining_free_uses"]
            if water.get("success") is not True or page_state not in {"city_main", "city_panel"}:
                raise RecoveryStopError("sparkling_water_not_completed", event)
            before_water = current
            current = await self.refresh_fatigue(page_state)
            if not self._observed(current):
                raise RecoveryStopError("recovery_fatigue_invalid", event)
            page_state = "city_main"
            event["final_fatigue"] = current
            self._set_observed(current, "water")
            event["sparkling_water"]["final_fatigue"] = current
            if not planned_due:
                event["sparkling_water"]["reached_stop_threshold"] = current <= self.water_stop
            if (water["completed_count"] > 0 and current >= before_water
                    and before_water_source != "route_derived"):
                raise RecoveryStopError("sparkling_water_fatigue_not_decreased", event)
            await self._emit("sparkling_water", "completed", event,
                             result=event["sparkling_water"])
        return rest, page_state

    async def _check_bento(self, event, page_state):
        current = self.ledger.current_fatigue
        event["bento_consumption"] = self._skip(
            "disabled" if not self.bento_enabled else "below_start_threshold", page_state, current)
        if self.bento_enabled and current > self.bento_start:
            event["bento_consumption"] = {"triggered": True, "success": False,
                "status": "running", "final_fatigue": None}
            await self._emit("bento", "started", event, current_fatigue=current,
                             fatigue_source=self.ledger.source)
            event["final_fatigue"] = None
            self.invalidate_fatigue()
            params = {"eat_work_meals": "work_meals" in self.priority,
                      "eat_love_bentos": "love_bentos" in self.priority,
                      "bento_priority": self.priority,
                      "bento_start_threshold": self.bento_start,
                      "bento_stop_threshold": self.bento_stop}
            child = await self.consume_bentos(params, page_state)
            child = child if isinstance(child, dict) else {}
            event["bento_consumption"] = {**child, "triggered": True}
            final = child.get("final_fatigue")
            event["final_fatigue"] = final if self._observed(final) else None
            valid = (type(child.get("success")) is bool
                     and type(child.get("consumed_count")) is int and child["consumed_count"] >= 0
                     and type(child.get("completed_count")) is int
                     and 0 <= child["completed_count"] <= child["consumed_count"]
                     and child.get("bento_start_threshold") == self.bento_start
                     and child.get("bento_stop_threshold") == self.bento_stop)
            if not valid:
                event["final_fatigue"] = None
                raise RecoveryStopError("bento_result_invalid", event)
            if self._observed(final):
                self._set_observed(final, "bento")
            if child["success"] is not True:
                raise RecoveryStopError(child.get("reason") or "bento_recovery_failed", event)
            if child["completed_count"] != child["consumed_count"]:
                raise RecoveryStopError("bento_recovery_incomplete", event)
            if not self._observed(final) or child.get("page_state") != "city_main":
                raise RecoveryStopError("bento_final_fatigue_unconfirmed", event)
            # A fresh child entry may legitimately skip after the parent's observation.
            fresh_skip = (child.get("status") == "skipped" and child["consumed_count"] == 0
                          and self._observed(child.get("initial_fatigue"))
                          and child["initial_fatigue"] <= self.bento_start
                          and final == child["initial_fatigue"])
            exhausted = (child.get("reason") == "no_available_meals"
                         and child.get("status") in {"completed", "skipped"}
                         and child["completed_count"] == child["consumed_count"])
            if final > self.bento_stop and not (fresh_skip or exhausted):
                raise RecoveryStopError("bento_recovery_incomplete", event)
            event["bento_consumption"]["reached_stop_threshold"] = final <= self.bento_stop
            current, page_state = final, "city_main"
            await self._emit("bento", "completed", event, result=event["bento_consumption"])
        else:
            await self._emit("bento", "skipped", event,
                             reason=event["bento_consumption"]["reason"])
        return page_state

    async def _check_medicine(self, event, page_state):
        current = self.ledger.current_fatigue
        remaining = {key: count - self.medicine_usage.get(key, 0)
                     for key, count in self.medicine_limits.items()}
        reason = None
        if not any(self.medicine_limits.values()):
            reason = "fatigue_medicine_not_allowed"
        elif not any(remaining.values()):
            reason = "fatigue_medicine_limit_reached"
        elif current <= self.medicine_start:
            reason = "below_start_threshold"
        if reason is not None:
            event["fatigue_medicine"] = self._skip(reason, page_state, current)
            await self._emit("fatigue_medicine", "skipped", event, reason=reason)
            return page_state

        event["fatigue_medicine"] = {"success": False, "triggered": True, "status": "running"}
        await self._emit("fatigue_medicine", "started", event, current_fatigue=current)
        self.invalidate_fatigue()
        result = await self.consume_medicine(current=current, start=self.medicine_start,
                                             stop=self.medicine_stop, limits=remaining,
                                             page_state=page_state)
        event["fatigue_medicine"] = {**result, "triggered": True}
        for item in result["items"]:
            if item["confirmed"]:
                key = item["medicine_id"]
                self.medicine_usage[key] = self.medicine_usage.get(key, 0) + item["count"]
        final = result.get("final_fatigue")
        if result.get("success") is not True or not self._observed(final) or result.get("page_state") != "city_main":
            raise RecoveryStopError(result.get("reason") or "fatigue_medicine_failed", event)
        self._set_observed(final, "medicine")
        state = "completed" if result["items"] else "skipped"
        await self._emit("fatigue_medicine", state, event, reason=result.get("reason"),
                         result={**result, "recovered_fatigue": sum(
                             item["before"] - item["after"] for item in result["items"] if item["confirmed"]
                         )})
        return "city_main"

    async def check(self, *, city_name, city_index, page_state, scope="route", phase="arrival",
                    rest_stop=None, confirm_after_trade=False, water_only=False,
                    confirmed_trade_fatigue: int | None = None):
        """A rest callback may share one visit with unrelated local shopping."""
        plan_pending = scope == "route" and self._has_remaining_water_stop(city_index)
        planned_due = plan_pending and self.planned_water_due(city_index)
        regular_recovery = not water_only and (self.water_enabled or self.bento_enabled or self.medicine_enabled)
        if not regular_recovery and not planned_due:
            return (await rest_stop(None, page_state) if rest_stop else {"page_state": page_state})
        event = {"scope": scope, "phase": phase, "city_index": city_index, "city_name": city_name,
                 "initial_fatigue": None, "final_fatigue": None}
        self.events.append(event)
        stage = "sparkling_water"
        try:
            if page_state not in {"city_main", "city_panel"}:
                self.invalidate_fatigue()
                raise RecoveryStopError("recovery_invalid_start_page", event)
            current = self.ledger.current_fatigue
            if confirm_after_trade:
                thresholds = (("sparkling_water", self.water_enabled, self.water_start),
                              ("bento", self.bento_enabled, self.bento_start),
                              ("fatigue_medicine", self.medicine_enabled, self.medicine_start))
                arrival = current if self.ledger.source == "route_derived" else None
                event.update(estimated_arrival_fatigue=arrival, estimate_source=self.ledger.source,
                             estimate_invalid_reason=self.ledger.invalid_reason)
                # An estimate may skip navigation, never authorize consumption or become an actual reading.
                self.invalidate_fatigue()
                startup = None if planned_due else self._startup_departure_estimate(
                    event, current, confirmed_trade_fatigue)
                if startup is not None:
                    event.update(estimated_post_trade_fatigue=startup, confirmed_trade_fatigue=confirmed_trade_fatigue)
                    should_refresh = any(enabled and startup >= start for _, enabled, start in thresholds)
                else:
                    should_refresh = planned_due or arrival is None or any(
                        enabled and arrival > start for _, enabled, start in thresholds)
                logger.info("[FreightRecovery] city=%s estimated_arrival_fatigue=%s "
                            "estimated_post_trade_fatigue=%s refresh_profile=%s",
                            city_name, arrival, startup, should_refresh)
                if not should_refresh:
                    reason = "estimate_at_or_below_start_threshold"
                    event.update(success=True, status="skipped", page_state=page_state, reason=reason)
                    self._track_event(event)
                    for stage, enabled, _ in thresholds:
                        if enabled:
                            await self._emit(stage, "skipped", event, reason=reason)
                    return {"page_state": page_state, "recovery": event}
                current = None
            if current is None or planned_due:
                current = await self.refresh_fatigue(page_state)
                page_state = "city_main"
                self._set_observed(current, "profile")
                logger.info("[FreightRecovery] city=%s profile_fatigue=%s", city_name, current)
            if not self._observed(current):
                raise RecoveryStopError("recovery_fatigue_invalid", event)
            event.update(initial_fatigue=current, initial_fatigue_source=self.ledger.source)
            self._track_event(event)
            remaining = None
            if plan_pending and self.replan_water and self.ledger.source != "route_derived":
                if planned_due:
                    remaining, _ = self.water_counts()
                    self.planned_water["free_uses"] = remaining
                if (not planned_due or not self.planned_water["planned"]
                        or planned_water_cups(current, remaining) < self.planned_water["drink_count"]):
                    self.replan_water(city_index, current, True)
                    # Keep a zero-quota receipt for the city where it was observed.
                    planned_due = self.planned_water_due(city_index) or remaining == 0
            event["checked_order"] = ["sparkling_water"]
            rest, page_state = await self._check_water(event, page_state, rest_stop, planned_due, remaining)
            if not water_only:
                stage = "bento"
                event["checked_order"].append(stage)
                page_state = await self._check_bento(event, page_state)
            if self.medicine_enabled and not water_only:
                stage = "fatigue_medicine"
                event["checked_order"].append(stage)
                page_state = await self._check_medicine(event, page_state)
            last_stop = (self.planned_water or {}).get("fallback_city_index")
            if (plan_pending and self.replan_water and not self.completed_water_cups
                    and last_stop is not None and last_stop > city_index
                    and self.ledger.source != "route_derived"
                    and (planned_due or current != self.ledger.current_fatigue)):
                stage = "sparkling_water"
                prior_plan = self.planned_water.copy()
                self.replan_water(city_index, self.ledger.current_fatigue, False)
                if prior_plan != self.planned_water:
                    await self._emit("sparkling_water", "skipped", event,
                                     reason=event["sparkling_water"].get("reason") or "not_planned_stop")
            event.update(success=True, page_state=page_state)
            self._track_event(event)
            return {**rest, "page_state": page_state, "recovery": event}
        except BaseException as exc:
            self._track_event(event)
            event.update(success=False, reason=getattr(exc, "code", "recovery_cancelled" if isinstance(exc, CancelledError) else "recovery_execution_failed"),
                         page_state="unknown")
            resource = event.get("bento_consumption" if stage == "bento" else stage)
            if resource is not None and resource.get("triggered"):
                detail = getattr(exc, "detail", {})
                if isinstance(detail, dict) and detail is not event:
                    for key in ("completed_count", "consumed_count", "work_meals_used", "love_bentos_used"):
                        value = detail.get(key)
                        if type(value) is not int or value < 0:
                            continue
                        if stage == "sparkling_water" and key == "completed_count":
                            if resource.get(key, 0) <= value <= resource["requested_count"]:
                                resource[key] = value
                        else:
                            resource[key] = value
                resource.update(success=False, status="cancelled" if "cancel" in event["reason"] else "failed",
                                reason=event["reason"])
            await self._emit(stage, "failed", event, result=deepcopy(event))
            if isinstance(exc, (KeyboardInterrupt, SystemExit, CancelledError)):
                raise
            if hasattr(exc, "code"):
                raise
            raise RecoveryStopError("recovery_execution_failed", deepcopy(event)) from exc

    def summary(self):
        def total(rows, key):
            return sum(row[key] for row in rows if type(row.get(key)) is int and row[key] >= 0)

        def summarize(key, enabled):
            rows = [{"scope": e["scope"], "phase": e["phase"], "city_index": e["city_index"],
                     "city_name": e["city_name"], **deepcopy(e[key])}
                    for e in self.events if key in e]
            triggered = [r for r in rows if r.get("triggered")]
            bad = [e for e in self.events if e.get(key, {}).get("triggered")
                   and e[key].get("success") is False]
            result = {"success": not bad, "triggered": bool(triggered),
                      "status": "failed" if bad else "completed" if triggered else "skipped",
                      "reason": bad[-1]["reason"] if bad else
                                None if triggered else "disabled" if not enabled else "not_triggered",
                      "visits": rows}
            if key == "sparkling_water":
                confirmed = self.completed_water_cups
                result.update(requested_count=total(triggered, "requested_count"),
                              completed_count=confirmed, recovered_fatigue=50 * confirmed)
            else:
                result.update({field: total(triggered, field) for field in
                               ("consumed_count", "completed_count", "work_meals_used", "love_bentos_used")})
                recovered = [r.get("recovered_fatigue") for r in triggered]
                result["recovered_fatigue"] = (sum(recovered) if all(type(x) is int for x in recovered) else None)
            result["final_fatigue"] = rows[-1].get("final_fatigue") if rows else None
            return result

        result = {"recovery_events": deepcopy(self.events),
                "sparkling_water": summarize("sparkling_water", self.water_enabled or
                                             bool(self.planned_water and self.planned_water.get("enabled"))),
                "bento_consumption": summarize("bento_consumption", self.bento_enabled),
                "final_fatigue": self.final_fatigue,
                "estimated_fatigue": (self.ledger.current_fatigue
                                      if self.ledger.source == "route_derived" else None),
                "fatigue_tracking": self.ledger.snapshot()}
        if self.medicine_enabled:
            result.update(fatigue_medicine_used=[{"name": FATIGUE_MEDICINES[key], "count": count}
                                                for key, count in self.medicine_usage.items()],
                          fatigue_medicine_use_count=sum(self.medicine_usage.values()))
        return result
