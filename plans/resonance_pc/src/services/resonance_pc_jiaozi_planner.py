"""Wulinyuan route planning, projection and direct passenger connections."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction
from time import perf_counter

from packages.resonance_shared.freight_parameters import validate_freight_objective

from .resonance_pc_jiaozi_search import HUB, amounts, search
from .resonance_pc_trade_segment_graph import _passenger_markets, _restore_trips
from .resonance_pc_trade_segment_native import NativeOffer
from .resonance_pc_trade_segment_options import normalize_formations, segment_projection
from .resonance_pc_trade_solver_common import check_solver_cancelled


def check_window(rules, snapshot):
    """Check at the service boundary, including on a route-cache hit."""
    def timestamp(value):
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("交子行情时间缺少时区。")
        return parsed

    opens = timestamp(rules.get("opens_at"))
    closes = timestamp(rules.get("closes_at"))
    now = datetime.now(timezone.utc)
    if not opens <= now < closes:
        raise ValueError("当前不在武林源配置的开放期内，交子跑商已暂停。")
    fetched = timestamp(snapshot["fetched_at"]) if snapshot.get("fetched_at") else None
    if not fetched or not opens <= fetched < closes:
        raise ValueError("缺少本次武林源开放期内的行情快照，请刷新行情。")
    if (now - fetched).total_seconds() > rules["max_quote_age_seconds"]:
        raise ValueError("武林源行情快照已过期，请刷新行情。")


def _put(row, key, value):
    row[key] = int(value) if value.denominator == 1 else float(value)
    row[key + "_exact"] = str(value)


def _wallets(row, legs):
    transactions = [amounts(leg) for leg in legs]
    for index, key in enumerate(("jiaozi_net", "iron_net", "iron_spent", "jiaozi_spent")):
        _put(row, "expected_" + key, sum((entry[index] for entry in transactions), Fraction()))


def _passengers(solver, inputs, selected, forms):
    """Allocate flyers to complete adjacent trips without crossing a sale boundary."""
    if not inputs.get("passenger_options"):
        return None
    cities = list(solver.allowed_city_ids)
    markets, summary = _passenger_markets(
        forms, inputs["passenger_options"], inputs.get("city_prestige"), cities,
        inputs.get("passenger_inventory"), inputs.get("passenger_target"),
        inputs.get("passenger_max_flyers"), inputs.get("passenger_min_trip_revenue", 0),
    )
    # For each reachable flyer balance retain the largest fare. The seat
    # capacity may differ on the way home, even with identical endpoints.
    states = {0: (0, ())}
    offers = []
    for index, (leg, market) in enumerate(zip(selected, markets)):
        check_solver_cancelled()
        next_states = {spent: (fare, steps + ((index, -1),)) for spent, (fare, steps) in states.items()}
        if market:
            for spent, (fare, steps) in states.items():
                if spent >= market.target or spent >= market.inventory:
                    continue
                for dest, used, micros in market.offers(leg.from_city_id, market.inventory - spent):
                    if dest != leg.to_city_id or not used or not micros:
                        continue
                    after = spent + used
                    if after in next_states and next_states[after][0] >= fare + micros:
                        continue
                    offers.append(NativeOffer(index, cities.index(leg.from_city_id), cities.index(dest),
                                              spent, used, Fraction(micros, 1_000_000)))
                    next_states[after] = (fare + micros, steps + ((index, len(offers) - 1),))
        states = next_states
    spent = max(states, key=lambda count: (states[count][0], -count))
    _restore_trips(states[spent][1], offers, markets, summary, cities, solver._city_name,
                   selected, [row["id"] for row in forms])
    return summary


def _reachable(before, after):
    return before["id"] == after["id"] or before.get("transitions", {}).get(after["id"], -1) >= 0


def _assign_formations(selected, formations, current, largest, with_passengers):
    # The largest reachable formation can carry every whole-row order. Only
    # switch to a smaller one if the next purchase can still be covered.
    chosen = []
    for index, leg in enumerate(selected):
        check_solver_cancelled()
        candidates = (f for f in formations if f["cargo_capacity"] >= leg.loaded_quantity
                      and _reachable(current, f) and (index + 1 == len(selected) or _reachable(f, largest)))
        form = max(candidates, key=lambda f: (
            f["seat_capacity"] if with_passengers else 0, f["id"] == current["id"], f["cargo_capacity"]))
        chosen.append(form)
        current = form
    return chosen


def _visits(solver, path, route):
    result = []
    for index, city in enumerate(path):
        before = route[index - 1] if index else None
        after = route[index] if index < len(route) else None
        result.append({
            "visit_index": index, "city_id": city, "city_name": solver._city_name(city),
            "sell_intent": {"source_leg_index": index - 1, "raise_to_cap": before["raise_to_cap"]}
                           if before and before["buys"] else None,
            "buy_intent": {"source_leg_index": index, "books_used": after["books_used"],
                           "buy_products": after["buy_products"], "buys": after["buys"],
                           "bargain_to_cap": after["bargain_to_cap"]} if after and after["buys"] else None,
        })
    return result


class JiaoziPlanner:
    def __init__(self, solver, cache):
        self.solver = solver
        self.cache = cache

    def solve(self, **inputs):
        from .resonance_pc_jiaozi_pricing import JiaoziPricing

        started_at = perf_counter()
        validate_freight_objective(inputs)
        for key in ("fatigue_budget", "cargo_capacity", "book_budget", "negotiation_budget"):
            value = inputs[key]
            if value is None and key in ("book_budget", "negotiation_budget"):
                continue
            if type(value) is not int or value < (1 if key == "cargo_capacity" else 0):
                raise ValueError(f"{key} 数值不合法。")
        if inputs["book_policy"] not in ("profit", "fill") or inputs["negotiation_policy"] not in (
                "disabled", "auto", "required"):
            raise ValueError("用书或议价策略无效。")
        solver = self.solver
        solver.city_tax_rates_bps = dict(inputs["city_tax_rates_bps"])
        forms, current_id = normalize_formations(
            inputs.get("formation_candidates"), inputs["current_formation_id"], inputs["cargo_capacity"],
            (inputs.get("passenger_options") or {}).get("seat_capacity"))
        current = next(f for f in forms if f["id"] == current_id)
        largest = max((f for f in forms if _reachable(current, f)), key=lambda f: f["cargo_capacity"])
        capacity = largest["cargo_capacity"]

        def compile_options():
            pricing = JiaoziPricing(solver, inputs)
            choices = []
            for city in solver.allowed_city_ids:
                if city == HUB:
                    continue
                for source, dest in ((city, HUB), (HUB, city)):
                    check_solver_cancelled()
                    if capacity and solver.fatigue_costs.get(source, {}).get(dest, 0) > 0:
                        choices.extend(option for option in pricing.options(source, dest, capacity) if option.buys)
            return tuple(choices), tuple(dict.fromkeys(pricing.warnings))

        options, messages = self.cache(capacity, compile_options)
        selected, stats, finished = search(solver, inputs, options, capacity)
        selected_forms = _assign_formations(selected, forms, current, largest, bool(inputs.get("passenger_options")))
        passenger = _passengers(solver, inputs, selected, selected_forms or [current])
        # Only a leg with an actual boarding needs the extra passenger seats.
        boardings = {trip["from_index"] for trip in (passenger or {}).get("trips", ())}
        for index, option in enumerate(selected):
            before = selected_forms[index - 1] if index else current
            if (index not in boardings and before["cargo_capacity"] >= option.loaded_quantity
                    and (index + 1 == len(selected) or _reachable(before, selected_forms[index + 1]))):
                selected_forms[index] = before
        route = []
        remaining_books = inputs["book_budget"]
        for index, (option, form) in enumerate(zip(selected, selected_forms)):
            leg = solver._serialize_option(replace(option, cargo_capacity=form["cargo_capacity"]))
            for item in leg["buys"]:
                item["unit_profit_basis"] = "iron_gross_change_before_order_tax"
            if option.buys:
                leg["selection_reason"] = "jiaozi_return_sale" if option.from_city_id == HUB else "jiaozi_delivery"
            leg.update(route_leg_index=index, formation_id=form["id"], pricing_model="jiaozi_two_wallets_v1",
                       remaining_book_budget_before=remaining_books, profit_objective="jiaozi",
                       is_return=option.from_city_id == HUB)
            if remaining_books is not None:
                remaining_books -= option.books_used
            leg["remaining_book_budget_after"] = remaining_books
            _wallets(leg, (option,))
            leg["settlement"].update(buy_currency="jiaozi" if option.from_city_id == HUB else "iron",
                                     sell_currency="jiaozi" if option.to_city_id == HUB else "iron")
            route.append(leg)
        start = inputs["start_city_id"]
        path = [start] + [leg.to_city_id for leg in selected]
        target = inputs["target_jiaozi"]
        counts = inputs.get("required_arrivals") or {}
        progress = inputs["jiaozi_progress"]
        valid = bool(route) or finished
        status = "ok" if route else "segment_goal_reached" if finished else "no_plan"
        reason = None
        warnings = list(messages)
        warnings.append("交子和铁盟币收支按行情及整行采购量估算，未核实钱包余额或实收金额。")
        if stats["frontier_limited"]:
            warnings.append("交子方案采用有限候选搜索，结果为可行方案估算。")
        if not valid:
            reason = "jiaozi_no_route"
            if not inputs["allow_empty_return"]:
                if start == HUB and not inputs["opening_jiaozi_allowance"] and not progress.get("delivered"):
                    reason = "jiaozi_opening_funds_required"
                elif start == HUB or (HUB not in inputs["required_end_city_ids"]
                                      and any(o.to_city_id == HUB for o in options)):
                    reason = "jiaozi_no_loaded_return"
        request = {k: v for k, v in inputs.items() if k not in ("formation_candidates", "jiaozi_progress")}
        request.update(available_city_ids=list(solver.allowed_city_ids), route_start_city_id=start,
                       current_formation_id=current_id)
        used = sum((leg.expected_fatigue_cost for leg in selected), Fraction())
        books = sum(leg.books_used for leg in selected)
        negotiations = sum(leg.full_negotiation_used for leg in selected)
        stats.update(formation_count=len(forms), wall_ms=int((perf_counter() - started_at) * 1000))
        result = dict(
            request=request, route=route, start_city_id=start, route_start_city_id=start,
            snapshot_id=solver.snapshot.get("snapshot_id"), status=status, reason=reason, trade_mode="free",
            profit_objective="jiaozi", allow_empty_return=inputs["allow_empty_return"],
            target_jiaozi=target, iron_purchase_limit=inputs["iron_purchase_limit"],
            opening_jiaozi_allowance=inputs["opening_jiaozi_allowance"],
            book_min_jiaozi_gain=inputs["book_min_jiaozi_gain"],
            city_path_ids=path, city_path=[solver._city_name(city) for city in path],
            city_visits=_visits(solver, path, route), required_end_city_ids=inputs["required_end_city_ids"],
            selected_end_city_id=path[-1] if valid else None,
            selected_end_city_name=solver._city_name(path[-1]) if valid else None,
            fatigue_budget=inputs["fatigue_budget"], route_fatigue_budget=inputs["fatigue_budget"],
            book_policy=inputs["book_policy"], book_waste_limit=inputs["book_waste_limit"],
            books_used=books, book_budget=inputs["book_budget"], books_budget=inputs["book_budget"],
            remaining_books=remaining_books, book_limit_per_stop=inputs["book_limit_per_stop"],
            negotiation_policy=inputs["negotiation_policy"], negotiation_budget=inputs["negotiation_budget"],
            full_negotiation_used=negotiations, full_bargain_count=sum(o.bargain_to_cap for o in selected),
            full_raise_count=sum(o.raise_to_cap for o in selected),
            remaining_negotiation=(None if inputs["negotiation_budget"] is None
                                   else inputs["negotiation_budget"] - negotiations),
            solver_backend="jiaozi_bounded", solver_stats=stats, warnings=warnings,
            assumptions={"pricing_model": "jiaozi_two_wallets_v1", "market_snapshot_frozen": True,
                         "execution_quantities_verified": False, "wallets_verified": False,
                         "passenger_revenue_in_objective": False},
            diagnostics={} if valid else {"code": reason, "execution_allowed": False},
        )
        _wallets(result, selected)
        net = Fraction(result["expected_iron_net_exact"])
        _put(result, "expected_profit", net)
        _put(result, "expected_combined_profit", net)
        _put(result, "expected_fatigue_used", used)
        _put(result, "remaining_expected_fatigue", inputs["fatigue_budget"] - used)
        if target is not None:
            total = Fraction(progress.get("net_exact", 0)) + Fraction(result["expected_jiaozi_net_exact"])
            _put(result, "jiaozi_target_gap", max(0, target - total))
            result["jiaozi_target_reached"] = valid and total >= target
        if counts:
            result["arrival_requirements"] = {
                "status": "met" if valid else "unmet", "required": counts,
                "city_names": {c: solver._city_name(c) for c in counts},
                "planned": {c: path[1:].count(c) for c in counts}, "code": None if valid else "arrival_route_unreachable",
            }
        if valid and inputs.get("rubbish_recycling_city_ids"):
            for i, city in enumerate(path[1:], 1):
                if city in inputs["rubbish_recycling_city_ids"]:
                    result["rubbish_recycling_plan"] = dict(city_id=city, city_name=solver._city_name(city), city_index=i)
                    break
        if passenger is not None:
            result["passenger"] = passenger
            _put(result, "expected_passenger_revenue", Fraction(passenger["expected_revenue_micros"], 1_000_000))
        result.update(segment_projection(route, passenger, forms))
        if segment := result["committed_segment"]:
            _wallets(segment, selected[:segment["leg_count"]])
            segment["expected_combined_profit_exact"] = segment["expected_iron_net_exact"]
        return result
