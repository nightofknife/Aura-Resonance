"""Shared, strict inputs for passenger service attached to freight."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any


# Temporarily pause attached passenger service without changing saved freight settings.
PASSENGER_AVAILABLE = False


SCORE_NAMES = (
    "comfort", "foodScores", "playScores", "petScores", "fishScores",
    "plantScores", "medicalScores",
)
DEFAULT_PASSENGER_OPTIONS: dict[str, Any] = {
    "seat_capacity": None,
    "flyer_target": 0,
    "recruitment_city_ids": None,
    "transport_level": 100,
    "seat_level": 5,
    "scores": {name: 42000 if name == "comfort" else 7000 for name in SCORE_NAMES},
    "furniture_bonus_bps": 0,
    "cleanliness_bps": 10000,
    "news": "none",
}


DEFAULT_PASSENGER_SETTINGS = {
    "max_flyers": 0,
    "min_trip_revenue": 0,
    "seat_level": DEFAULT_PASSENGER_OPTIONS["seat_level"],
    "furniture_bonus_bps": DEFAULT_PASSENGER_OPTIONS["furniture_bonus_bps"],
    "recruitment_city_ids": None,
}


def _integer(value: Any, name: str, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        bound = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise ValueError(f"passenger {name} must be an integer {bound}")
    return value


def _recruitment_cities(value: Any) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(city, str) or not city.strip() for city in value):
        raise ValueError("passenger recruitment_city_ids must be a list of nonempty city IDs")
    return list(dict.fromkeys(city.strip() for city in value))


def normalize_passenger_settings(options: Any, *, migrate_legacy: bool = False) -> dict[str, Any]:
    """Read the user-managed freight passenger settings and migrate saved input when requested."""
    if options is None:
        options = {}
    if not isinstance(options, Mapping):
        raise ValueError("passenger_options must be an object")
    unknown = set(options) - DEFAULT_PASSENGER_SETTINGS.keys()
    if migrate_legacy:
        unknown -= DEFAULT_PASSENGER_OPTIONS.keys()
    if unknown:
        raise ValueError(f"unknown passenger options: {', '.join(sorted(map(str, unknown)))}")

    max_flyers = options.get("max_flyers", DEFAULT_PASSENGER_SETTINGS["max_flyers"])
    if migrate_legacy and "max_flyers" not in options and "flyer_target" in options:
        legacy_target = _integer(options["flyer_target"], "flyer_target", 0)
        max_flyers = legacy_target or None
    return {
        "max_flyers": None if max_flyers is None else _integer(max_flyers, "max_flyers", 0),
        "min_trip_revenue": _integer(
            options.get("min_trip_revenue", DEFAULT_PASSENGER_SETTINGS["min_trip_revenue"]), "min_trip_revenue", 0,
        ),
        "seat_level": _integer(
            options.get("seat_level", DEFAULT_PASSENGER_SETTINGS["seat_level"]), "seat_level", 1, 5,
        ),
        "furniture_bonus_bps": _integer(
            options.get("furniture_bonus_bps", DEFAULT_PASSENGER_SETTINGS["furniture_bonus_bps"]),
            "furniture_bonus_bps", 0,
        ),
        "recruitment_city_ids": _recruitment_cities(options.get("recruitment_city_ids")),
    }


def normalize_passenger_options(options: Any, *, enabled: bool = True) -> dict[str, Any]:
    """Return independent canonical values, without coercing booleans or strings."""
    if options is None:
        options = {}
    if not isinstance(options, Mapping):
        raise ValueError("passenger_options must be an object")
    unknown = set(options) - set(DEFAULT_PASSENGER_OPTIONS)
    if unknown:
        raise ValueError(f"unknown passenger options: {', '.join(sorted(map(str, unknown)))}")
    result = deepcopy(DEFAULT_PASSENGER_OPTIONS)
    result.update(deepcopy(dict(options)))
    capacity = result["seat_capacity"]
    if capacity is None:
        if enabled:
            raise ValueError("passenger seat_capacity is required when auto_passenger is enabled")
    else:
        _integer(capacity, "seat_capacity", 0)
    _integer(result["flyer_target"], "flyer_target", 0)
    result["recruitment_city_ids"] = _recruitment_cities(result["recruitment_city_ids"])
    _integer(result["transport_level"], "transport_level", 1, 100)
    _integer(result["seat_level"], "seat_level", 1, 5)
    _integer(result["furniture_bonus_bps"], "furniture_bonus_bps", 0)
    _integer(result["cleanliness_bps"], "cleanliness_bps", 0, 10000)
    if result["news"] != "none":
        raise ValueError("passenger news currently supports only 'none'")
    scores = result["scores"]
    if not isinstance(scores, Mapping) or set(scores) - set(SCORE_NAMES):
        raise ValueError("passenger scores must contain only the seven passenger score names")
    result["scores"] = {
        name: _integer(scores.get(name, DEFAULT_PASSENGER_OPTIONS["scores"][name]), name, 0)
        for name in SCORE_NAMES
    }
    return result


def resolve_flyer_target(options: Any, now: datetime | None = None) -> int:
    """Resolve automatic allowance on the UTC+8 server day starting at 05:00.

    Naive datetimes are interpreted as server-local wall time. This computes a
    spending target, not current inventory or a promise of daily replenishment.
    """
    values = normalize_passenger_options(options, enabled=False)
    if values["flyer_target"]:
        return values["flyer_target"]
    server_tz = timezone(timedelta(hours=8))
    instant = datetime.now(server_tz) if now is None else now
    if not isinstance(instant, datetime):
        raise ValueError("now must be a datetime")
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=server_tz)
    server_day = instant.astimezone(server_tz) - timedelta(hours=5)
    return (100 if server_day.weekday() >= 5 else 50) + values["transport_level"]
