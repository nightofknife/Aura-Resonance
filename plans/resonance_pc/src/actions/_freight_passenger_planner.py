"""Pure interval planning over an immutable, already selected freight route.

The dynamic program is exact for the *approximate* passenger model below.
It does not reconstruct the game's server settlement or alter freight legs.
Each selected interval represents one maximum-fill recruitment. The current
policy admits only whole batches that fit the remaining allowance and meet
the minimum expected revenue.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import lru_cache
import json
import math
from pathlib import Path
from typing import Any

from packages.resonance_shared.passenger_parameters import (
    SCORE_NAMES, normalize_passenger_options, resolve_flyer_target,
)


@lru_cache(maxsize=1)
def _load_model() -> dict[str, Any]:
    path = Path(__file__).resolve().parents[2] / "data/meta/passenger_commerce_model.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _nonnegative_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value


def _prestige(city_id: str, values: Any) -> int:
    if values is None:
        return 20
    if not isinstance(values, Mapping):
        raise ValueError("city_prestige must be an object")
    overrides = values.get("overrides", {})
    if not isinstance(overrides, Mapping):
        raise ValueError("city_prestige.overrides must be an object")
    value = overrides.get(city_id, values.get(city_id, values.get("default", 20)))
    return _nonnegative_int(value, "city prestige")


def _visits(route: Any, model: dict[str, Any]) -> list[dict[str, str]]:
    if not isinstance(route, Sequence) or isinstance(route, (str, bytes)):
        raise ValueError("route must be a list of freight legs")
    visits = []
    for i, leg in enumerate(route):
        if not isinstance(leg, Mapping):
            raise ValueError("route legs must be objects")
        source, destination = str(leg.get("from_city_id") or ""), str(leg.get("to_city_id") or "")
        if not source or not destination:
            raise ValueError("route legs require from_city_id and to_city_id")
        if i and visits[-1]["city_id"] != source:
            raise ValueError("freight route must contain consecutive city visits")
        if not i:
            visits.append({"city_id": source, "city_name": str(leg.get("from_city") or model["cities"].get(source, {}).get("name") or source)})
        visits.append({"city_id": destination, "city_name": str(leg.get("to_city") or model["cities"].get(destination, {}).get("name") or destination)})
    return visits


def _grade_bonus(scores: Mapping[str, int], model: dict[str, Any]) -> float:
    aliases = {"comfort": "comfort", "foodScores": "delicious", "playScores": "play",
               "petScores": "pet", "fishScores": "fish", "plantScores": "plant", "medicalScores": "medic"}
    return max((row["upwin"] for row in model["grades"]
                if all(scores[key] >= row.get(alias, 0) for key, alias in aliases.items())), default=0.0)


def _demand_value(score: int, rows: list[dict], tag_rows: list[dict], model: dict) -> float:
    """Continuous surrogate through common/most, with the configured out tier.

    Thresholds/pay are native data. Interpolation and tag aggregation are
    explicit modelling assumptions; final server arithmetic is unavailable.
    """
    demands = rows + tag_rows
    if not demands:
        return 0.0
    common = sum(row["common"] for row in demands)
    most = sum(row["most"] for row in demands)
    out = sum(max(0, row["out"]) for row in demands)
    pay = sum(row["pay"] for row in demands)
    basic = model["demand_basics"]
    if common > 0 and score < common:
        multiplier = basic * score / common
    elif most > common and score < most:
        multiplier = basic + (1 - basic) * (score - common) / (most - common)
    else:
        multiplier = model["demand_out"] if out > most and score > out else 1.0
    return pay * multiplier


def _expected_extra(spot: dict, options: dict, model: dict) -> float:
    price_id = model["seat_ids"][options["seat_level"] - 1]
    pool = [(model["passengers"][str(pid)], weight) for pid, weight in spot["pool"]
            if str(pid) in model["passengers"] and weight > 0]
    pool = [(person, weight) for person, weight in pool
            if not person["seat_required"] or price_id in person["seat_demand"]]
    total_weight = sum(weight for _, weight in pool)
    if not total_weight:
        return 0.0
    spot_tags = dict(spot.get("tags", []))
    extra = 0.0
    for person, weight in pool:
        tags = [(model["tags"].get(str(tid), {}), tw * spot_tags.get(tid, 1))
                for tid, tw in person.get("tags", []) if tw > 0]
        total_tag_weight = sum(tw for _, tw in tags)
        value = 0.0
        for tag, tw in tags if total_tag_weight else [({}, 1)]:
            consumption = sum(_demand_value(options["scores"][name], person["demand"].get(name, []), tag.get(name, []), model)
                              for name in SCORE_NAMES)
            value += consumption * tw / (total_tag_weight or 1)
        # First version deliberately excludes crowding and empty-seat bonuses.
        extra += value * weight / total_weight
    return extra


def _recruitment_spot(city_id: str, options: dict, prestige: Any, model: dict) -> dict | None:
    selected = options["recruitment_city_ids"]
    city = model["cities"].get(city_id, {})
    if (selected is not None and city_id not in selected) or not city.get("leaflet_enabled"):
        return None
    city_prestige = _prestige(city_id, prestige)
    if city_prestige < city.get("leaflet_unlock", 0):
        return None
    spots = (spot for spot in city.get("spots", []) if spot["unlock_prestige"] <= city_prestige)
    # Match the UI action's highest/rightmost unlocked recruitment place.
    return max(spots, key=lambda row: (row["order"], row["id"]), default=None)


def can_recruit_from(city_id: str, options: dict, prestige: Any) -> bool:
    return _recruitment_spot(city_id, options, prestige, _load_model()) is not None


def _trip_candidates(visits: list[dict], options: dict, prestige: Any, start: int, model: dict) -> dict[int, list[dict]]:
    candidates: dict[int, list[dict]] = {}
    for i in range(start, len(visits) - 1):
        source = visits[i]
        spot = _recruitment_spot(source["city_id"], options, prestige, model)
        if spot is None:
            continue
        seen = {source["city_id"]}
        for j in range(i + 1, len(visits)):
            destination = visits[j]
            city_id = destination["city_id"]
            if city_id in seen:
                continue
            seen.add(city_id)  # first future arrival, even if this pair is ineligible
            destination_city = model["cities"].get(city_id, {})
            if (not destination_city.get("leaflet_enabled")
                    or _prestige(city_id, prestige) < destination_city.get("leaflet_unlock", 0)):
                continue
            distance = model["raw_distances"].get(source["city_id"], {}).get(city_id)
            if city_id not in model["cities"] or distance is None or distance <= 0:
                continue
            # Native table is discrete. Nearest 1000 raw units is an explicit
            # preview assumption; use lower/upper clamps outside table coverage.
            bucket_distance = math.floor(distance / 1000 + 0.5) * 1000
            bucket = min(model["distance_buckets"], key=lambda row: (abs(row["distance"] - bucket_distance), row["distance"]))
            mean = (bucket["adPassageMin"] + bucket["adPassageMax"]) / 2
            candidates.setdefault(i, []).append({
                "from_index": i, "to_index": j, "from_city_id": source["city_id"], "to_city_id": city_id,
                "from_city": source["city_name"], "to_city": destination["city_name"],
                "raw_distance": distance, "distance_km": distance * model["distance_ratio"],
                "recruitment_place_id": spot["id"], "passengers_per_batch": mean,
                "earning_multiplier": bucket["earning"], "_spot": spot,
            })
    return candidates


def _full_trip(candidate: dict, inventory: int, options: dict, model: dict, *, extra_cache: dict | None = None) -> dict:
    mean = candidate["passengers_per_batch"]
    batches = min(inventory // model["flyer_batch"], math.ceil(options["seat_capacity"] / mean))
    count = min(options["seat_capacity"], batches * mean)
    ticket = model["seat_prices"][options["seat_level"] - 1] * max(1.0, candidate["raw_distance"] / model["ticket_distance"])
    cache_key = candidate["_spot"]["id"]
    if extra_cache is not None and cache_key in extra_cache:
        per_person_extra = extra_cache[cache_key]
    else:
        per_person_extra = _expected_extra(candidate["_spot"], options, model)
        if extra_cache is not None:
            extra_cache[cache_key] = per_person_extra
    extra = per_person_extra * candidate["earning_multiplier"]
    extra *= 1 + _grade_bonus(options["scores"], model) + options["furniture_bonus_bps"] / 10000
    clean = 1.0 if options["cleanliness_bps"] >= model["clean_good_bps"] else options["cleanliness_bps"] / 10000
    result = {key: value for key, value in candidate.items() if not key.startswith("_")}
    result.update(flyer_batches=batches, expected_flyers_used=batches * model["flyer_batch"],
                  expected_passengers=round(count, 6), expected_ticket_revenue=round(count * ticket * clean, 6),
                  expected_extra_revenue=round(count * extra * clean, 6),
                  expected_revenue=round(count * (ticket + extra) * clean, 6))
    return result


def price_passenger_quote(trip: dict, options: dict, quoted_flyers: int) -> dict:
    """Use the same estimate as planning, with the amount shown after Maximum."""
    model = _load_model()
    city = model["cities"][trip["from_city_id"]]
    spot = next(spot for spot in city["spots"] if spot["id"] == trip["recruitment_place_id"])
    gross = _nonnegative_int(quoted_flyers, "quoted_flyers")
    return _full_trip({**trip, "_spot": spot, "maximum_flyers": gross}, gross, options, model)


def build_passenger_plan(route: Any, options: Any, *, city_prestige: Any = None,
                         inventory: int | None = None, target_remaining: int | None = None,
                         start_index: int = 0, max_flyers: int | None = None,
                         min_trip_revenue: int = 0) -> dict[str, Any]:
    values = normalize_passenger_options(options)
    model = _load_model()
    visits = _visits(route, model)
    start = _nonnegative_int(start_index, "start_index")
    if start > len(route):
        raise ValueError("start_index cannot exceed the freight route length")
    hard_limit = max_flyers is not None
    if hard_limit:
        target = _nonnegative_int(max_flyers, "max_flyers")
    else:
        target = resolve_flyer_target(values) if target_remaining is None else _nonnegative_int(target_remaining, "target_remaining")
    minimum = _nonnegative_int(min_trip_revenue, "min_trip_revenue")
    available = (None if hard_limit else target) if inventory is None else _nonnegative_int(inventory, "inventory")
    assumptions = [
        "Expected values use a CN native numeric catalog, not the server settlement implementation.",
        "Recruitment range midpoint and deterministic seat clipping approximate random recruitment and early full-seat stopping.",
        "Passenger/tag weights, score interpolation and modifier ordering are approximations; no crowding or empty-seat bonuses are modelled.",
        "Uniform seat level and furniture bonus; no character, livery, special-city income or weekly news bonuses.",
        "Cleanliness is held constant and the intermediate cleanliness penalty is approximated on total income.",
        "Revenue uses shortest endpoint rail distance, not accumulated freight distance; bucket selection uses nearest 1000 raw units.",
    ]
    if hard_limit:
        assumptions.append(
            "Maximum selects all available flyers rounded to the batch size. "
            "The gross selection must fit the remaining allowance before any possible refund. "
            "Plans estimate the net amount spent after refunds and apply the per-trip revenue floor."
        )
    else:
        assumptions.append("Every recruitment uses maximum-fill; the target stops future recruitment and does not cap the last trip.")
    if inventory is None and not hard_limit:
        assumptions.append("Preview inventory is assumed equal to the spending target; runtime must read actual inventory.")
    result = {"trips": [], "target": target, "inventory": available, "expected_flyers_used": 0,
              "expected_revenue": 0.0, "stop_reason": "route_exhausted", "assumptions": assumptions,
              "model_version": model["model_version"]}
    if hard_limit:
        result.update(max_flyers=target, min_trip_revenue=minimum)
    if not target:
        result["stop_reason"] = "max_flyers_reached" if hard_limit else "target_completed"
        return result
    if available is None:
        result["stop_reason"] = "live_data_required"
        return result
    if values["cleanliness_bps"] < model["clean_block_bps"]:
        result["stop_reason"] = "cleanliness_too_low"
        return result
    if available < model["flyer_batch"]:
        result["stop_reason"] = "inventory_below_batch"
        return result
    if hard_limit and target < model["flyer_batch"]:
        result["stop_reason"] = "passenger_max_flyers_exceeded"
        return result
    candidates = _trip_candidates(visits, values, city_prestige, start, model)
    if hard_limit and candidates and available - available % model["flyer_batch"] > target:
        # Skipping one stop leaves that same maximum at the next eligible stop.
        result["stop_reason"] = "passenger_max_flyers_exceeded"
        return result
    # State = (visit, spent). Retain highest revenue, then fewest intervals,
    # then lexicographically earliest indices. Skipping a visit always
    # preserves its remaining inventory and spending allowance.
    states: list[dict[int, tuple[float, tuple]]] = [{} for _ in range(len(route) + 1)]
    states[start][0] = (0.0, ())
    extra_cache: dict[int, float] = {}
    trip_cache: dict[tuple, dict] = {}
    below_minimum = False

    def tie_key(state):
        revenue, trips = state
        return (-revenue, len(trips), tuple((trip["from_index"], trip["to_index"]) for trip in trips))

    def retain(index, spent, state):
        old = states[index].get(spent)
        if old is None or tie_key(state) < tie_key(old):
            states[index][spent] = state

    for i in range(start, len(route)):
        for spent, state in tuple(states[i].items()):
            retain(i + 1, spent, state)
            if spent >= target or available - spent < model["flyer_batch"]:
                continue
            current_inventory = available - spent
            gross = current_inventory - current_inventory % model["flyer_batch"]
            if hard_limit and spent + gross > target:
                continue
            for candidate in candidates.get(i, []):
                batches = min(gross // model["flyer_batch"],
                              math.ceil(values["seat_capacity"] / candidate["passengers_per_batch"]))
                cache_key = (candidate["from_index"], candidate["to_index"], batches)
                trip = trip_cache.get(cache_key)
                if trip is None:
                    trip = _full_trip(candidate, current_inventory, values, model, extra_cache=extra_cache)
                    trip_cache[cache_key] = trip
                if hard_limit:
                    trip = {**trip, "maximum_flyers": gross}
                next_spent = spent + trip["expected_flyers_used"]
                if trip["expected_revenue"] < minimum:
                    below_minimum = True
                    continue
                retain(trip["to_index"], next_spent,
                       (round(state[0] + trip["expected_revenue"], 6), state[1] + (trip,)))

    def final_key(item):
        spent, state = item
        return tie_key(state) if hard_limit else (max(0, target - spent), *tie_key(state))

    spent, state = min(states[len(route)].items(), key=final_key)
    result.update(trips=list(state[1]), expected_flyers_used=spent, expected_revenue=state[0])
    if spent >= target:
        result["stop_reason"] = "max_flyers_reached" if hard_limit else "target_completed"
    elif available - spent < model["flyer_batch"]:
        result["stop_reason"] = "inventory_exhausted"
    elif not candidates:
        result["stop_reason"] = "no_eligible_trips"
    elif not state[1] and below_minimum:
        result["stop_reason"] = "passenger_revenue_below_minimum"
    return result
