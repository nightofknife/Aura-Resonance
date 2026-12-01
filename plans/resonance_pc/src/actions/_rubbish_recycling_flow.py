"""Bounded, observed transitions for rubbish recycling; no blind click retries."""
from __future__ import annotations

import asyncio
import json
import math
import time
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.scheduler.operation_scope import OperationScope, OperationTimeout, current_operation_scope

from ..services._rubbish_recycling_config import (
    RUBBISH_RECYCLING_CONFIG_PATH as _CITY_CONFIG_PATH,
    load_rubbish_recycling_cities,
)
from ..services.city_shop_data_pc_service import ResonancePcCityShopDataService
from ._rubbish_recycling_vision import RECYCLING_CENTER_TOLERANCE, observe_recycling_page
from .city_shop_navigation_pc_actions import enter_resolved_city_shop


_POLL_SEC = 0.3
_POST_CLICK_SEC = 0.5
_CONFIRM_SEC = 3.0
_INITIAL_EMPTY_CONFIRM_SEC = 4.0
_STAGE_TIMEOUT_SEC = 12.0
_FLOW_TIMEOUT_SEC = 90.0
_MAX_CLICKS = 3
_OPEN_STATION_MAX_CLICKS = 2
_STABLE_FRAMES = 2
_REWARD_DISMISS_POINT = (500, 500)

_FAILURE_CODES = {
    "open_station": "rubbish_station_not_entered",
    "enter_recycle": "rubbish_recycle_entry_click_not_effective",
    "recycle_all": "rubbish_recycle_all_click_not_effective",
    "dismiss_reward": "rubbish_reward_dismiss_timeout",
    "return_station": "rubbish_station_menu_not_restored",
    "return_city": "rubbish_city_panel_not_restored",
}


class RubbishRecyclingError(RuntimeError):
    """A failed transition with its last observation and click history."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.detail = str(code), str(message), detail or {}

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail}


_PLAN_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LOCATION_FILE_PATH = "data/meta/location_pc.json"


def check_rubbish_recycling_cancelled() -> None:
    if is_current_task_cancel_requested():
        raise asyncio.CancelledError("Rubbish recycling cancelled")


def _raise_error(code: str, message: str, detail: Optional[Dict[str, Any]] = None) -> None:
    logger.error("Rubbish recycling failed code=%s message=%s detail=%s", code, message, detail or {})
    raise RubbishRecyclingError(code=code, message=message, detail=detail)


def _resolve_plan_path(path: str) -> Path:
    raw = Path(str(path or "").strip())
    return raw if raw.is_absolute() else _PLAN_ROOT / raw


def _load_city_config(config_file_path: str = _CITY_CONFIG_PATH) -> Dict[str, Dict[str, str]]:
    path = _resolve_plan_path(config_file_path)
    try:
        return load_rubbish_recycling_cities(path)
    except FileNotFoundError:
        _raise_error("rubbish_city_config_not_found", "rubbish city configuration was not found", {"path": str(path)})
    except json.JSONDecodeError as exc:
        _raise_error(
            "rubbish_city_config_invalid",
            "rubbish city configuration is not valid JSON",
            {"path": str(path), "cause": str(exc)},
        )
    except ValueError as exc:
        _raise_error(
            "rubbish_city_config_invalid",
            str(exc),
            {"path": str(path)},
        )


def resolve_rubbish_recycling_city(
    *,
    city_id: Any = None,
    city_name: Any = None,
    city_key: Any = None,
    config_file_path: str = _CITY_CONFIG_PATH,
) -> Optional[Dict[str, str]]:
    cities = _load_city_config(config_file_path)
    normalized_id = str(city_id or "").strip()
    if normalized_id and normalized_id in cities:
        return {"city_id": normalized_id, **cities[normalized_id]}
    normalized_name = str(city_name or "").strip()
    normalized_key = str(city_key or "").strip().lower()
    for candidate_id, candidate in cities.items():
        if normalized_name and normalized_name == candidate.get("city_name"):
            return {"city_id": candidate_id, **candidate}
        if normalized_key and normalized_key == str(candidate.get("city_key") or "").lower():
            return {"city_id": candidate_id, **candidate}
    return None


def is_rubbish_recycling_arrival(leg: Mapping[str, Any]) -> bool:
    return resolve_rubbish_recycling_city(
        city_id=leg.get("to_city_id"),
        city_name=leg.get("to_city"),
        city_key=leg.get("to_city_key"),
    ) is not None


class _RecyclingFlow:
    def __init__(self, *, city: Mapping, station: Mapping, app: Any, vision: Any,
                 check_cancelled: Callable[[], None], interaction=None):
        self.city, self.station = city, station
        self.app, self.vision, self.check_cancelled = app, vision, check_cancelled
        self.interaction = interaction
        self.started = time.monotonic()
        self.deadline = self.started + _FLOW_TIMEOUT_SEC
        self.stage_deadlines: dict[str, float] = {}
        self.clicks: dict[str, list[dict]] = {}
        self.last_clicks: dict[str, float] = {}
        self.transitions: list[dict] = []
        self.last: dict = {"state": "unknown"}
        self.reward_seen = False

    def fail(self, stage: str, *, code: str | None = None, cause: Any = None):
        detail = {"stage": stage, "last_observation": self.last,
                  "clicks": self.clicks, "transitions": self.transitions,
                  "elapsed_ms": round((time.monotonic() - self.started) * 1000)}
        if cause is not None:
            detail["cause"] = cause
        code = code or _FAILURE_CODES[stage]
        logger.error("[RubbishFlow] phase=failed code=%s detail=%s", code, detail)
        raise RubbishRecyclingError(code, f"Rubbish recycling stage '{stage}' was not confirmed", detail)

    def check_deadline(self, stage: str, deadline: float):
        self.check_cancelled()
        now = time.monotonic()
        if now >= self.deadline:
            self.fail(stage, code="rubbish_flow_timeout")
        if now >= deadline:
            self.fail(stage)

    def sleep(self, seconds: float, stage: str, deadline: float):
        end = min(time.monotonic() + seconds, deadline, self.deadline)
        while time.monotonic() < end:
            self.check_cancelled()
            time.sleep(min(0.05, max(0.0, end - time.monotonic())))
        self.check_deadline(stage, deadline)

    def observe(self, stage: str, deadline: float) -> dict:
        self.check_deadline(stage, deadline)
        try:
            observation = observe_recycling_page(
                app=self.app, vision=self.vision, city_key=str(self.city["city_key"]),
                check_cancelled=self.check_cancelled,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.check_cancelled()
            self.fail(stage, code=str(getattr(exc, "code", "rubbish_observation_failed")),
                      cause={"message": str(exc), "detail": getattr(exc, "detail", {})})
        self.last = observation
        # A result produced after a deadline cannot authorize input or success.
        self.check_deadline(stage, deadline)
        logger.debug("[RubbishFlow] phase=observe stage=%s observation=%s", stage, observation)
        return observation

    @staticmethod
    def same_page(previous: dict | None, current: dict) -> bool:
        if (previous is None or current["state"] == "unknown"
                or previous["state"] != current["state"]):
            return False
        old_center = (previous.get("match") or {}).get("center")
        new_center = (current.get("match") or {}).get("center")
        return (old_center is not None and new_center is not None
                and all(abs(old - new) <= RECYCLING_CENTER_TOLERANCE
                        for old, new in zip(old_center, new_center)))

    def click(self, stage: str, deadline: float, *, center: tuple[int, int] | list[int],
              state: str, match: dict) -> None:
        if (len(center) != 2 or any(isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value) for value in center)
                or not (0 <= center[0] < 1280 and 0 <= center[1] < 720)):
            self.fail(stage, code="rubbish_click_point_invalid")
        self.check_deadline(stage, deadline)
        try:
            self.app.click(x=int(center[0]), y=int(center[1]))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.check_cancelled()
            self.fail(stage, code="rubbish_click_failed", cause=str(exc))
        clicked_at = time.monotonic()
        clicks = self.clicks[stage]
        clicks.append({"clicked": True, "x": int(center[0]), "y": int(center[1]),
                       "source_state": state, "match": match,
                       "reason": "initial" if not clicks else "source_page_still_visible",
                       "elapsed_ms": round((clicked_at - self.started) * 1000)})
        self.last_clicks[stage] = clicked_at
        self.check_deadline(stage, deadline)
        logger.info("[RubbishFlow] phase=click stage=%s attempt=%s state=%s detail=%s",
                    stage, len(clicks), state, clicks[-1])
        self.sleep(_POST_CLICK_SEC, stage, deadline)

    def transition(self, stage: str, *, sources: set[str], targets: set[str],
                   control: str | None = None, point: tuple[int, int] | None = None,
                   retry_sec: float = _CONFIRM_SEC) -> dict:
        # Re-entering a stage after a reward must not reset its click/time budget.
        deadline = self.stage_deadlines.setdefault(
            stage, min(self.deadline, time.monotonic() + _STAGE_TIMEOUT_SEC))
        clicks = self.clicks.setdefault(stage, [])
        entering_recycle = stage == "enter_recycle"
        previous, stable = None, 0
        stable_since = time.monotonic()
        while True:
            observation = self.observe(stage, deadline)
            state = observation["state"]
            if entering_recycle and clicks and state not in targets:
                # Once requested, wait for a recycling control before allowing more input.
                previous, stable = None, 0
                self.sleep(_POLL_SEC, stage, deadline)
                continue
            now = time.monotonic()
            if self.same_page(previous, observation):
                stable += 1
            else:
                stable = int(state != "unknown")
                stable_since = now
            previous = observation
            if stable >= _STABLE_FRAMES:
                if state in targets:
                    # On entry, the game can show the empty control before the rubbish count loads.
                    if (entering_recycle and state == "empty"
                            and now - stable_since < _INITIAL_EMPTY_CONFIRM_SEC):
                        self.sleep(_POLL_SEC, stage, deadline)
                        continue
                    if state == "reward":
                        self.reward_seen = True
                    result = {"stage": stage, "state": state, "observation": observation,
                              "clicks": list(clicks), "confirmations": stable}
                    self.transitions.append({"stage": stage, "state": state,
                                             "click_attempts": len(clicks)})
                    logger.info("[RubbishFlow] phase=confirmed stage=%s state=%s clicks=%s evidence=%s",
                                stage, state, len(clicks), observation.get("evidence"))
                    return result
                elapsed = now - self.last_clicks.get(stage, -math.inf)
                if state in sources and elapsed >= retry_sec:
                    if len(clicks) >= _MAX_CLICKS:
                        self.fail(stage)
                    match = (observation.get("evidence", {}).get(control, {})
                             if control else observation.get("match") or {})
                    if point is not None:
                        center = point
                    elif match.get("found") is True:
                        center = match.get("center")
                    else:
                        center = None
                    if center is not None:
                        self.click(stage, deadline, center=center, state=state, match=match)
                        # No old coordinates, observations, or stable-frame counts survive input.
                        previous, stable = None, 0
                        continue
            self.sleep(_POLL_SEC, stage, deadline)

    def _record_station_entry(self, entry):
        menu = (entry.get("last_observation") or {}).get("menu")
        if menu:
            self.last = {"state": menu["page"], "reason": menu["reason"], "match": menu["match"],
                         "evidence": menu["evidence"], "city_key": self.city["city_key"],
                         "region": [0, 0, 1280, 720]}
        clicks = []
        for receipt in entry.get("clicks", []):
            x, y = receipt["point"]
            clicks.append({
                "clicked": receipt["sent"], "x": x, "y": y, "source_state": "city_panel",
                "match": receipt["source_match"] or {"reason": "source_confirmed_by_caller"},
                "reason": "initial" if not clicks else "source_page_still_visible",
                "elapsed_ms": round((receipt["timestamp"] - self.started) * 1000),
            })
        self.clicks["open_station"] = clicks
        return clicks

    def _open_station(self, *, city_panel_confirmed=False):
        stage = "open_station"
        self.check_deadline(stage, self.deadline)
        scope = OperationScope(max(0, self.deadline - time.monotonic()), parent=current_operation_scope(),
                               target=getattr(self.app, "target_runtime", None), cancel_check=self.check_cancelled)
        point = {**self.station, "city_key": self.city["city_key"], "city_name": self.city["city_name"],
                 "shop_key": "waste_processing_center"}
        try:
            with scope.activate():
                entry = enter_resolved_city_shop(
                    point, app=self.app, vision=self.vision, interaction=self.interaction,
                    city_panel_confirmed=city_panel_confirmed, allow_recycling_pages=True,
                    max_clicks=_OPEN_STATION_MAX_CLICKS, check_cancelled=self.check_cancelled,
                )
        except Exception as exc:
            self.check_cancelled()
            detail = getattr(exc, "detail", {})
            self._record_station_entry(detail)
            code = getattr(exc, "code", "rubbish_observation_failed")
            if time.monotonic() >= self.deadline:
                code = "rubbish_flow_timeout"
            elif code == "city_shop_entry_timeout" or isinstance(exc, OperationTimeout):
                code = _FAILURE_CODES[stage]
            elif code == "city_shop_point_outside_client":
                code = "rubbish_click_point_invalid"
            elif code in {"input_failed", "input_rejected"}:
                code = "rubbish_click_failed"
            self.fail(stage, code=code, cause={"message": str(exc), "detail": detail})
        clicks = self._record_station_entry(entry)
        self.check_deadline(stage, self.deadline)
        state = self.last["state"]
        self.transitions.append({"stage": stage, "state": state, "click_attempts": len(clicks)})
        return {"stage": stage, "state": state, "observation": self.last,
                "clicks": list(clicks), "confirmations": _STABLE_FRAMES}

    def run(self, *, city_panel_confirmed: bool = False) -> dict:
        station_result = self._open_station(city_panel_confirmed=city_panel_confirmed)
        entered = self.transition(
            "enter_recycle",
            sources={"station_menu"} if station_result["state"] == "station_menu" else set(),
            targets={"has_rubbish", "empty"},
            control="entry",
        )
        initial_state = entered["state"]
        final = entered
        reward = None
        if initial_state == "has_rubbish":
            while True:
                final = self.transition("recycle_all", sources={"has_rubbish"},
                                        targets={"reward", "empty"}, control="enabled")
                if final["state"] == "empty":
                    break
                reward = self.transition("dismiss_reward", sources={"reward"},
                                         targets={"empty", "has_rubbish"},
                                         point=_REWARD_DISMISS_POINT, retry_sec=1.0)
                final = reward
                if final["state"] == "empty":
                    break
                # A dismissed reward with an enabled button is not completion.
                # Retry recycling under the original stage deadline and click cap.
        returned_station = self.transition(
            "return_station", sources={"empty"}, targets={"station_menu", "city_panel"}, control="back")
        if returned_station["state"] == "city_panel":
            returned_city = returned_station
        else:
            returned_city = self.transition("return_city", sources={"station_menu"},
                                            targets={"city_panel"}, control="back")
        entry_clicks = self.clicks.get("enter_recycle", [])
        recycle_clicks = self.clicks.get("recycle_all", [])
        back_clicks = self.clicks.get("return_station", []) + self.clicks.get("return_city", [])
        return {
            "success": True, "status": "sold" if initial_state == "has_rubbish" else "empty",
            "reason": None if initial_state == "has_rubbish" else "no_rubbish",
            "city_id": self.city["city_id"], "city_name": self.city["city_name"],
            "initial_state": initial_state, "final_state": "empty",
            "reward_overlay_seen": self.reward_seen, "page_state": "city_panel",
            "station": dict(self.station), "station_entry": station_result,
            "entry": entry_clicks[0]["match"] if entry_clicks else None,
            "entry_click": entry_clicks[-1] if entry_clicks else None,
            "entry_clicks": entry_clicks, "entry_rounds": entry_clicks,
            "recycle_click": recycle_clicks[-1] if recycle_clicks else None,
            "recycle_clicks": recycle_clicks,
            "reward": ({"success": True, "attempts": self.clicks.get("dismiss_reward", []),
                        "empty_match": final["observation"]["evidence"]["empty"]}
                       if reward is not None else None),
            "back_click": back_clicks[-1] if back_clicks else None, "back_clicks": back_clicks,
            "returned_city_panel": {"success": True, "page_state": "city_panel",
                                    "confirmation": "observed", "result": returned_city},
            "empty_confirmation": final, "transitions": self.transitions,
            "click_history": self.clicks,
            "elapsed_ms": round((time.monotonic() - self.started) * 1000),
        }


def run_rubbish_recycling(*, city: Mapping, station: Mapping, app: Any, vision: Any,
                          check_cancelled: Callable[[], None], city_panel_confirmed: bool = False,
                          interaction=None) -> dict:
    return _RecyclingFlow(city=city, station=station, app=app, vision=vision,
                          check_cancelled=check_cancelled, interaction=interaction).run(
        city_panel_confirmed=city_panel_confirmed,
    )


def execute_rubbish_recycling_from_city_panel(
    *, city_name: str, app: Any, vision: Any,
    resonance_pc_city_shop_data: ResonancePcCityShopDataService | None,
    location_file_path: str = DEFAULT_LOCATION_FILE_PATH,
    city_panel_confirmed: bool = False,
    interaction=None,
    check_cancelled: Callable[[], None] = check_rubbish_recycling_cancelled,
) -> Dict[str, Any]:
    check_cancelled()
    if app is None or vision is None or resonance_pc_city_shop_data is None:
        raise RuntimeError("app/vision/resonance_pc_city_shop_data services are required")
    city = resolve_rubbish_recycling_city(city_name=city_name)
    if city is None:
        _raise_error(
            "rubbish_city_not_eligible",
            "the current city is not configured for rubbish recycling",
            {"city_name": city_name},
        )
    point = resonance_pc_city_shop_data.resolve_shop_point(
        city_name=city["city_name"],
        shop_name=city["shop_name"],
        location_file_path=location_file_path,
    )
    logger.info(
        "Rubbish recycling started city_id=%s city=%s station=(%s,%s)",
        city["city_id"], city["city_name"], point["x"], point["y"],
    )
    result = run_rubbish_recycling(
        city=city, station=point, app=app, vision=vision, check_cancelled=check_cancelled,
        city_panel_confirmed=city_panel_confirmed, interaction=interaction,
    )
    logger.info(
        "Rubbish recycling completed city=%s status=%s initial_state=%s final_state=%s elapsed_ms=%s",
        result["city_name"], result["status"], result["initial_state"],
        result["final_state"], result["elapsed_ms"],
    )
    return result
