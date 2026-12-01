from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction


def normalize_formations(candidates, current_id, cargo_capacity, seat_capacity):
    """Canonicalize economic inputs without copying the lazy transition graph."""
    if candidates is None:
        current_id = current_id or "current"
        candidates = [{"id": current_id, "cargo_capacity": cargo_capacity,
                       "seat_capacity": seat_capacity or 0}]
    if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)) or not candidates:
        raise ValueError("formation_candidates must be a nonempty sequence")
    normalized = []
    ids = set()
    for item in candidates:
        if not isinstance(item, Mapping):
            raise ValueError("each formation candidate must be a mapping")
        key = item.get("formation_id", item.get("id"))
        if not isinstance(key, str) or not key or key in ids:
            raise ValueError("formation IDs must be distinct nonempty strings")
        ids.add(key)
        for field in ("cargo_capacity", "seat_capacity"):
            if type(item.get(field)) is not int or item[field] < 0:
                raise ValueError(f"formation {key} must supply nonnegative {field}")
        if len(candidates) > 1 and not isinstance(item.get("transitions"), Mapping):
            raise ValueError(f"formation {key} must specify reachable formations and swap counts")
        normalized.append({**item, "id": key})
    if current_id is None and len(normalized) == 1:
        current_id = normalized[0]["id"]
    if current_id not in ids:
        raise ValueError("current_formation_id must name an available formation")
    return normalized, current_id


def has_unconfirmed_swaps(formations):
    return any(formation.get("requires_swap_confirmation") for formation in formations)


def segment_projection(route, passenger_plan, formations):
    projection = {
        "committed_segment": None,
        "provisional_route": [],
        "optimality_conditional_on_swap_confirmation": has_unconfirmed_swaps(formations),
        "first_segment_depends_on_later_swap": False,
    }
    if not route:
        return projection
    by_id = {item["id"]: item for item in formations}
    for leg in route:
        row = by_id[leg["formation_id"]]
        leg["seat_capacity"] = row["seat_capacity"]
    current = by_id[route[0]["formation_id"]]
    trip = next((item for item in (passenger_plan or {}).get("trips", ())
                 if item["from_index"] == 0), None)
    count = trip["to_index"] if trip else 1
    legs = route[:count]
    freight = sum((Fraction(leg["expected_profit_exact"]) for leg in legs), Fraction(0))
    fare = Fraction(str(trip["expected_revenue"])) if trip else Fraction(0)
    fatigue = sum((Fraction(leg["expected_fatigue_cost_exact"]) for leg in legs), Fraction(0))
    segment = {
        "kind": "passenger" if trip else "freight", "leg_count": count,
        "formation_id": current["id"], "cargo_capacity": current["cargo_capacity"],
        "seat_capacity": current["seat_capacity"], "passenger_trip": trip,
        "from_city_id": route[0]["from_city_id"], "to_city_id": route[count - 1]["to_city_id"],
        "route": legs, "expected_profit_exact": str(freight),
        "expected_passenger_revenue_exact": str(fare), "expected_combined_profit_exact": str(freight + fare),
        "expected_fatigue_used_exact": str(fatigue),
        "requires_swap_confirmation": bool(current.get("requires_swap_confirmation")),
    }
    if "mounted" in current:
        segment["mounted"] = dict(current["mounted"])
    provisional_route = route[count:]
    later_swap = any(
        previous["formation_id"] != leg["formation_id"]
        for previous, leg in zip(route[count - 1:], provisional_route)
    )
    projection.update(
        committed_segment=segment,
        provisional_route=provisional_route,
        assumes_successful_swaps=later_swap or any(
            by_id[leg["formation_id"]].get("requires_swap_confirmation") for leg in route
        ),
        first_segment_depends_on_later_swap=later_swap,
    )
    return projection
