"""Pure interval planning over an immutable, already selected freight route.

The dynamic program is exact for the *approximate* passenger model below.
It does not reconstruct the game's server settlement or alter freight legs.
Each selected interval represents one maximum-fill recruitment, not a chosen
number of leaflets. The spending target is only a stopping condition.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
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


def _expected_extra(spot: dict, options: dict, model: dict, *, consumption_cache: dict | None = None) -> float:
    price_id = model["seat_ids"][options["seat_level"] - 1]
    passengers = model["passengers"]
    pool = []
    for pid, weight in spot["pool"]:
        if weight > 0:
            person_id = str(pid)
            person = passengers.get(person_id)
            if person is not None and (not person["seat_required"] or price_id in person["seat_demand"]):
                pool.append((person_id, person, weight))
    total_weight = sum(weight for _, _, weight in pool)
    if not total_weight:
        return 0.0
    if consumption_cache is None:
        consumption_cache = {}
    scores = options["scores"]
    spot_tags = dict(spot.get("tags", []))
    extra = 0.0
    for person_id, person, weight in pool:
        tags = [(str(tid), tw * spot_tags.get(tid, 1))
                for tid, tw in person.get("tags", []) if tw > 0]
        total_tag_weight = sum(tw for _, tw in tags)
        value = 0.0
        for tag_id, tw in tags if total_tag_weight else [(None, 1)]:
            key = (person_id, tag_id)
            consumption = consumption_cache.get(key)
            if consumption is None:
                tag = {} if tag_id is None else model["tags"].get(tag_id, {})
                consumption = sum(
                    _demand_value(scores[name], person["demand"].get(name, []), tag.get(name, []), model)
                    for name in SCORE_NAMES
                )
                consumption_cache[key] = consumption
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


def _market_pairs(cities, options, prestige, model):
    """Build eligible pairs for a market or a capacity-independent pricing profile."""
    if options.get("seat_capacity") == 0:
        return {}
    cities = tuple(dict.fromkeys(cities))
    destinations = [city_id for city_id in cities
                    if model["cities"].get(city_id, {}).get("leaflet_enabled")
                    and _prestige(city_id, prestige) >= model["cities"][city_id].get("leaflet_unlock", 0)]
    result = {}
    for city_id in cities:
        spot = _recruitment_spot(city_id, options, prestige, model)
        if spot is None:
            continue
        pairs = {}
        for destination_id in destinations:
            distance = model["raw_distances"].get(city_id, {}).get(destination_id)
            if destination_id == city_id or not distance or distance <= 0:
                continue
            bucket_distance = math.floor(distance / 1000 + 0.5) * 1000
            bucket = min(model["distance_buckets"], key=lambda row: (abs(row["distance"] - bucket_distance), row["distance"]))
            pairs[destination_id] = {
                "from_city_id": city_id, "to_city_id": destination_id,
                "raw_distance": distance, "distance_km": distance * model["distance_ratio"],
                "recruitment_place_id": spot["id"],
                "passengers_per_batch": (bucket["adPassageMin"] + bucket["adPassageMax"]) / 2,
                "earning_multiplier": bucket["earning"], "_spot": spot,
            }
        if pairs:
            result[city_id] = pairs
    return result


def _route_intervals(visits, start, pairs):
    candidates = {}
    for i in range(start, len(visits) - 1):
        source = visits[i]
        destinations = pairs.get(source["city_id"])
        if not destinations:
            continue
        seen = {source["city_id"]}
        for j in range(i + 1, len(visits)):
            destination = visits[j]
            city_id = destination["city_id"]
            if city_id in seen or city_id not in destinations:
                continue
            seen.add(city_id)  # An onboard batch settles at the first matching visit.
            candidates.setdefault(i, []).append(dict(
                destinations[city_id], from_index=i, to_index=j,
                from_city=source["city_name"], to_city=destination["city_name"],
            ))
    return candidates


def _trip_candidates(visits, options, prestige, start, model):
    pairs = _market_pairs((visit["city_id"] for visit in visits[start:]), options, prestige, model)
    return _route_intervals(visits, start, pairs)


@lru_cache(maxsize=512)
def _batches_to_fill(capacity, mean):
    return math.ceil(capacity / mean)


def _passenger_load(capacity, mean, available_batches):
    batches = min(available_batches, _batches_to_fill(capacity, mean))
    return batches, min(capacity, batches * mean)


def _fare_modifiers(options, model):
    bonus = 1 + _grade_bonus(options["scores"], model) + options["furniture_bonus_bps"] / 10000
    clean = 1.0 if options["cleanliness_bps"] >= model["clean_good_bps"] else options["cleanliness_bps"] / 10000
    return bonus, clean


def _unit_fares(candidate, options, model, bonus, *, extra_cache=None, consumption_cache=None):
    ticket = model["seat_prices"][options["seat_level"] - 1] * max(1.0, candidate["raw_distance"] / model["ticket_distance"])
    spot = candidate["_spot"]
    cache_key = spot["id"]
    if extra_cache is not None and cache_key in extra_cache:
        per_person_extra = extra_cache[cache_key]
    else:
        per_person_extra = _expected_extra(spot, options, model, consumption_cache=consumption_cache)
        if extra_cache is not None:
            extra_cache[cache_key] = per_person_extra
    extra = per_person_extra * candidate["earning_multiplier"]
    extra *= bonus
    return ticket, extra


def _trip_details(candidate, batch_size, batches, count, ticket, extra, clean, revenue):
    result = {key: value for key, value in candidate.items() if not key.startswith("_")}
    result.update(flyer_batches=batches, expected_flyers_used=batches * batch_size,
                  expected_passengers=round(count, 6), expected_ticket_revenue=round(count * ticket * clean, 6),
                  expected_extra_revenue=round(count * extra * clean, 6), expected_revenue=revenue)
    return result


def _full_trip(candidate: dict, inventory: int, options: dict, model: dict, *, extra_cache: dict | None = None) -> dict:
    batch_size = model["flyer_batch"]
    batches, count = _passenger_load(options["seat_capacity"], candidate["passengers_per_batch"], inventory // batch_size)
    bonus, clean = _fare_modifiers(options, model)
    ticket, extra = _unit_fares(candidate, options, model, bonus, extra_cache=extra_cache)
    revenue = round(count * (ticket + extra) * clean, 6)
    return _trip_details(candidate, batch_size, batches, count, ticket, extra, clean, revenue)


def price_passenger_quote(trip: dict, options: dict, quoted_flyers: int) -> dict:
    """Use the same estimate as planning, with the amount shown after Maximum."""
    model = _load_model()
    city = model["cities"][trip["from_city_id"]]
    spot = next(spot for spot in city["spots"] if spot["id"] == trip["recruitment_place_id"])
    gross = _nonnegative_int(quoted_flyers, "quoted_flyers")
    return _full_trip({**trip, "_spot": spot, "maximum_flyers": gross}, gross, options, model)


def _market_pricing(options, prestige, cities, model):
    pairs = (_market_pairs(cities, options, prestige, model)
             if options["cleanliness_bps"] >= model["clean_block_bps"] else {})
    batch_size = model["flyer_batch"]
    bonus, clean = _fare_modifiers(options, model) if pairs else (0.0, 1.0)
    # Both dictionaries are bounded by the catalog's spots and passenger/tag pairs.
    extra_cache = {}
    consumption_cache = {}
    means_by_source = {
        source: {pair["passengers_per_batch"] for pair in destinations.values()}
        for source, destinations in pairs.items()
    }

    @lru_cache(maxsize=4096)
    def pair_fares(source, destination):
        pair = pairs[source][destination]
        ticket, extra = _unit_fares(pair, options, model, bonus, extra_cache=extra_cache,
                                    consumption_cache=consumption_cache)
        return pair["passengers_per_batch"], ticket, extra, ticket + extra

    @lru_cache(maxsize=4096)
    def fare(count, unit_total):
        revenue = round(count * unit_total * clean, 6)
        return revenue, int(Decimal(str(revenue)) * 1_000_000)

    @lru_cache(maxsize=256)
    def source_fill_batches(source, capacity):
        return max(_batches_to_fill(capacity, mean) for mean in means_by_source[source])

    @lru_cache(maxsize=256)
    def source_quotes(source, capacity, available_batches):
        quotes = []
        for destination in pairs[source]:
            mean, _, _, unit_total = pair_fares(source, destination)
            batches, count = _passenger_load(capacity, mean, available_batches)
            revenue, micros = fare(count, unit_total)
            quotes.append((destination, batches * batch_size, revenue, micros))
        return tuple(quotes)

    def offers(source, capacity, available_batches):
        if source not in pairs:
            return ()
        # Every pair at this source is saturated beyond the largest fill cost.
        return source_quotes(source, capacity, min(available_batches, source_fill_batches(source, capacity)))

    @lru_cache(maxsize=4096)
    def price(source, destination, capacity, available_batches):
        mean, ticket, extra, unit_total = pair_fares(source, destination)
        batches, count = _passenger_load(capacity, mean, available_batches)
        revenue, micros = fare(count, unit_total)
        trip = _trip_details(pairs[source][destination], batch_size, batches, count, ticket, extra, clean, revenue)
        return trip, micros

    return pairs, offers, price


@lru_cache(maxsize=12)
def _shared_market_pricing(options_json, city_levels, model_identity):
    # Model revision, rating, cleanliness, and city prestige identify the fare
    # profile. Capacity and available batches enter when a quote is evaluated.
    levels = dict(city_levels)
    return _market_pricing(json.loads(options_json), levels, levels.keys(), _load_model())


class PassengerMarket:
    """Reusable, six-decimal passenger offers for a single freight request."""

    def __init__(self, options, prestige, cities, inventory, target, model, max_flyers, min_trip_revenue,
                 *, reuse_pricing=False):
        self.options = options
        self.model = model
        self.inventory = inventory
        self.max_flyers = max_flyers
        self.min_trip_revenue = min_trip_revenue
        self.target = target
        if reuse_pricing:
            price_options = {key: value for key, value in options.items() if key != "flyer_target"}
            if price_options["seat_capacity"]:
                del price_options["seat_capacity"]
            city_levels = tuple((city, _prestige(city, prestige)) for city in dict.fromkeys(cities))
            self.pairs, self._source_quotes, self._price = _shared_market_pricing(
                json.dumps(price_options, sort_keys=True), city_levels, id(model),
            )
        else:
            self.pairs, self._source_quotes, self._price = _market_pricing(options, prestige, cities, model)

    def quote(self, candidate, inventory_remaining):
        source, destination = candidate["from_city_id"], candidate["to_city_id"]
        capacity = self.options["seat_capacity"]
        batches = min(inventory_remaining // self.model["flyer_batch"],
                      _batches_to_fill(capacity, candidate["passengers_per_batch"]))
        return self._price(source, destination, capacity, batches)

    def _rejection_reason(self, used, revenue, spent):
        if self.max_flyers is not None and spent + used > self.max_flyers:
            return "passenger_max_flyers_exceeded"
        if revenue < self.min_trip_revenue:
            return "passenger_revenue_below_minimum"
        return None

    def rejection_reason(self, trip, spent):
        return self._rejection_reason(trip["expected_flyers_used"], trip["expected_revenue"], spent)

    def offers(self, source: str, inventory_remaining: int) -> tuple[tuple[str, int, int], ...]:
        batch_size = self.model["flyer_batch"]
        spent = self.inventory - inventory_remaining
        if inventory_remaining < batch_size or spent >= self.target:
            return ()
        quotes = self._source_quotes(source, self.options["seat_capacity"], inventory_remaining // batch_size)
        return tuple((destination, used, micros) for destination, used, revenue, micros in quotes
                     if self._rejection_reason(used, revenue, spent) is None)


def create_passenger_market(options, city_prestige, cities, inventory=None, target=None, *,
                            max_flyers=None, min_trip_revenue=0, reuse_pricing=False):
    values = normalize_passenger_options(options)
    target = resolve_flyer_target(values) if target is None else _nonnegative_int(target, "target")
    available = target if inventory is None else _nonnegative_int(inventory, "inventory")
    if max_flyers is not None:
        target = _nonnegative_int(max_flyers, "max_flyers")
    minimum = _nonnegative_int(min_trip_revenue, "min_trip_revenue")
    return PassengerMarket(values, city_prestige, cities, available, target, _load_model(),
                           max_flyers, minimum, reuse_pricing=reuse_pricing)


def can_plan_passenger_trip(options, city_prestige, city_ids=None):
    model = _load_model()
    values = normalize_passenger_options(options)
    cities = model["cities"] if city_ids is None else city_ids
    return (values["cleanliness_bps"] >= model["clean_block_bps"]
            and bool(_market_pairs(cities, values, city_prestige, model)))


def build_passenger_plan(route: Any, options: Any, *, city_prestige: Any = None,
                         inventory: int | None = None, target_remaining: int | None = None,
                         start_index: int = 0, revenue_first: bool = False,
                         market: PassengerMarket | None = None, max_flyers: int | None = None,
                         min_trip_revenue: int = 0) -> dict[str, Any]:
    model = _load_model() if market is None else market.model
    visits = _visits(route, model)
    start = _nonnegative_int(start_index, "start_index")
    if start > len(route):
        raise ValueError("start_index cannot exceed the freight route length")
    if market is None:
        market = create_passenger_market(options, city_prestige, (v["city_id"] for v in visits[start:]),
                                         inventory=inventory, target=target_remaining, max_flyers=max_flyers,
                                         min_trip_revenue=min_trip_revenue)
    values = market.options
    capped = market.max_flyers is not None
    target = market.target if capped or target_remaining is None else _nonnegative_int(target_remaining, "target_remaining")
    available = (None if capped else target) if inventory is None else _nonnegative_int(inventory, "inventory")
    assumptions = [
        "Expected values use a CN native numeric catalog, not the server settlement implementation.",
        "Recruitment range midpoint and deterministic seat clipping approximate random recruitment and early full-seat stopping.",
        "Passenger/tag weights, score interpolation and modifier ordering are approximations; no crowding or empty-seat bonuses are modelled.",
        "Uniform seat level and furniture bonus; no character, livery, special-city income or weekly news bonuses.",
        "Cleanliness is held constant and the intermediate cleanliness penalty is approximated on total income.",
        "Revenue uses shortest endpoint rail distance, not accumulated freight distance; bucket selection uses nearest 1000 raw units.",
    ]
    if capped:
        assumptions.append(
            "Maximum selects all available flyers rounded to the batch size. "
            "The remaining allowance applies to the expected net amount spent after refunds. "
            "Actual net debits may differ. Plans apply the per-trip revenue floor."
        )
    else:
        assumptions.append("Every recruitment uses maximum-fill; the target stops future recruitment and does not cap the last trip.")
    if inventory is None and not capped:
        assumptions.append("Preview inventory is assumed equal to the spending target; runtime must read actual inventory.")
    result = {"trips": [], "target": target, "inventory": available, "expected_flyers_used": 0,
              "expected_revenue": 0.0, "expected_revenue_micros": 0, "stop_reason": "route_exhausted", "assumptions": assumptions,
              "model_version": model["model_version"]}
    if capped:
        result.update(max_flyers=target, min_trip_revenue=market.min_trip_revenue)
    if not target:
        result["stop_reason"] = "max_flyers_reached" if capped else "target_completed"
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
    if capped and target < model["flyer_batch"]:
        result["stop_reason"] = "passenger_max_flyers_exceeded"
        return result
    rejected = set()
    candidates = _route_intervals(visits, start, market.pairs)
    # State = (visit, spent). Retain highest revenue, then fewest intervals,
    # then lexicographically earliest indices. Reaching target terminates
    # recruitment; later freight visits are still implicitly traversed.
    states: list[dict[int, tuple[int, tuple]]] = [{} for _ in range(len(route) + 1)]
    states[start][0] = (0, ())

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
            for candidate in candidates.get(i, []):
                quote, micros = market.quote(candidate, available - spent)
                reason = market.rejection_reason(quote, spent)
                if reason:
                    rejected.add(reason)
                    continue
                trip = dict(quote, from_city=candidate["from_city"], to_city=candidate["to_city"],
                            from_index=i, to_index=candidate["to_index"])
                if capped:
                    trip["maximum_flyers"] = (available - spent) // model["flyer_batch"] * model["flyer_batch"]
                retain(trip["to_index"], spent + trip["expected_flyers_used"],
                       (state[0] + micros, state[1] + (trip,)))

    def final_key(item):
        spent, state = item
        return tie_key(state) if revenue_first or capped else (max(0, target - spent), *tie_key(state))

    spent, state = min(states[len(route)].items(), key=final_key)
    result.update(trips=list(state[1]), expected_flyers_used=spent,
                  expected_revenue=state[0] / 1_000_000, expected_revenue_micros=state[0])
    if spent >= target:
        result["stop_reason"] = "max_flyers_reached" if capped else "target_completed"
    elif available - spent < model["flyer_batch"]:
        result["stop_reason"] = "inventory_exhausted"
    elif not candidates:
        result["stop_reason"] = "no_eligible_trips"
    elif not state[1] and rejected:
        result["stop_reason"] = ("passenger_revenue_below_minimum" if "passenger_revenue_below_minimum" in rejected
                                 else "passenger_max_flyers_exceeded")
    return result
