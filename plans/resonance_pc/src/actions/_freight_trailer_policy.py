"""Route-wide towing allocation without pre-reading the game's daily quota."""

from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
import math
from pathlib import Path


DISTANCES_FILE = Path(__file__).resolve().parents[2] / "data/meta/trailer_route_distances.json"
QUOTA_STOP_REASONS = frozenset({"quota_exhausted", "daily_limit_reached"})


def validate_trailer_options(enabled, daily_first_n, payment):
    if type(enabled) is not bool:
        raise ValueError("auto_trailer must be a boolean")
    if type(daily_first_n) is not int or daily_first_n < 1:
        raise ValueError("trailer_daily_first_n must be a positive integer")
    if payment not in ("gold", "mileage"):
        raise ValueError("trailer_payment must be gold or mileage")


def verified_quota_skip(result):
    """Only a positive no-input quota decision authorizes ordinary departure."""
    return (isinstance(result, dict) and result.get("success") is True
            and result.get("status") == "not_used" and result.get("submitted") is False
            and result.get("departed") is False and result.get("page_state") == "map"
            and result.get("reason") in QUOTA_STOP_REASONS)


@lru_cache(maxsize=1)
def _distances():
    payload = json.loads(DISTANCES_FILE.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or not isinstance(payload.get("distances_km"), dict):
        raise ValueError("Invalid towing route distance catalog")
    return payload["distances_km"]


class FreightTrailerPlan:
    """Allocate towing stops using options validated by the freight action."""

    def __init__(self, *, enabled=False, daily_first_n=1, payment="gold", route=(), reposition=(), distances=None):
        self.enabled, self.daily_first_n, self.payment = enabled, daily_first_n, payment
        self.stop_reason = None
        self.attempts = []
        self.selected = []
        self._distances = distances
        self._reposition_count = len(reposition)
        self._remaining = daily_first_n
        if enabled and (route or reposition):
            self._select([*self._candidates("reposition", reposition, 0),
                          *self._candidates("route", route, 0)])

    def _candidates(self, phase, route, offset):
        table = _distances() if self._distances is None else self._distances
        for index, leg in enumerate(route, offset):
            origin, destination = str(leg.get("from_city_id", "")), str(leg.get("to_city_id", ""))
            try:
                distance = table[origin][destination]
            except KeyError as exc:
                raise ValueError(f"Missing towing distance for {origin}->{destination}") from exc
            if type(distance) not in (int, float) or not math.isfinite(distance) or distance <= 0:
                raise ValueError(f"Invalid towing distance for {origin}->{destination}")
            yield {"phase": phase, "leg_index": index, "distance_km": distance,
                   "from_city_id": origin, "to_city_id": destination,
                   "sequence": index + (self._reposition_count if phase == "route" else 0)}

    def _select(self, candidates):
        ranked = sorted(candidates, key=lambda leg: (-leg["distance_km"], leg["sequence"]))
        self.selected.extend(sorted(ranked[:self._remaining], key=lambda leg: leg["sequence"]))

    def replan(self, route, *, visit_offset):
        """Reallocate unused towing slots over the new remaining itinerary."""
        if not self.enabled:
            return
        self.selected = [leg for leg in self.selected
                         if leg["phase"] == "reposition" or leg["leg_index"] < visit_offset]
        if self._remaining and self.stop_reason is None:
            self._select(self._candidates("route", route, visit_offset))

    def should_use(self, phase, index):
        return self.enabled and self.stop_reason is None and self._remaining > 0 and any(
            leg["phase"] == phase and leg["leg_index"] == index for leg in self.selected)

    def observe(self, phase, index, travel):
        result = travel.get("trailer_service")
        if not isinstance(result, dict):
            return
        if any(attempt["phase"] == phase and attempt["leg_index"] == index for attempt in self.attempts):
            return
        self.attempts.append({"phase": phase, "leg_index": index, "result": deepcopy(result)})
        if result.get("submitted") is True:
            quota = result.get("quota") or {}
            self._remaining = max(0, min(self._remaining, self.daily_first_n - quota.get("used_today", 0),
                                         quota.get("remaining", self._remaining)) - 1)
        if verified_quota_skip(result):
            self.stop_reason = result["reason"]

    def snapshot(self):
        return {"enabled": self.enabled, "daily_first_n": self.daily_first_n, "payment": self.payment,
                "selected_legs": deepcopy(self.selected), "disabled_reason": self.stop_reason,
                "attempts": deepcopy(self.attempts)}
