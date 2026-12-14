"""Carry confirmed work and model estimates across replans of one freight run."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from fractions import Fraction

from packages.resonance_shared.freight_parameters import WULIN_CITY_ID

from .trade_planner_pc_actions import _merge_usage_lists


def _exact(value):
    return Fraction(str(value))


def _amount(result, field, value):
    result[field] = int(value) if value.denominator == 1 else float(value)
    result[field + "_exact"] = str(value)


def _arrival(travel):
    return (travel.get("success") is True and travel.get("status", "ok") in {"ok", "completed", "arrived"}
            and travel.get("arrival_status", "arrived") == "arrived")


def _trade_fatigue(operation):
    return int((operation.get("negotiation") or {}).get("actual_fatigue_used") or 0)


def _estimate(source, field):
    value = source.get(field + "_exact")
    return _exact(value if value is not None else source[field])


class JiaoziAccount:
    """Model two wallets separately. A purchase is a debit even if travel subsequently fails."""

    def __init__(self, request):
        self.request = request
        self.jiaozi_net = self.iron_net = Fraction(0)
        self.jiaozi_spent = self.iron_spent = Fraction(0)
        self.delivered = False
        self.pending_sale = False
        self.uncertain = False

    @staticmethod
    def purchase_confirmed(buy):
        return (buy.get("success") is True and buy.get("bought_confirmed") is True
                and buy.get("buy_result") in {"complete", "partial"})

    def affordable(self, leg):
        cost = _estimate(leg, "expected_jiaozi_spent")
        iron = _estimate(leg, "expected_iron_spent")
        limit = self.request.get("iron_purchase_limit")
        return (0 <= cost <= self.request.get("opening_jiaozi_allowance", 0) + self.jiaozi_net
                and iron >= 0 and (limit is None or self.iron_spent + iron <= limit))

    def purchase(self, leg, buy, detail):
        if not self.purchase_confirmed(buy):
            if (buy.get("bought_confirmed") or detail.get("bought_confirmed") or buy.get("buy_result") == "partial"
                    or detail.get("settlement") is not None or detail.get("purchase_submitted")):
                self.uncertain = True
            return
        self.pending_sale = True
        jiaozi = _estimate(leg, "expected_jiaozi_spent")
        iron = _estimate(leg, "expected_iron_spent")
        self.jiaozi_spent += jiaozi
        self.iron_spent += iron
        self.jiaozi_net -= jiaozi
        self.iron_net -= iron

    def sale(self, leg):
        if not self.pending_sale:
            self.uncertain = True
            return
        self.jiaozi_net += _estimate(leg, "expected_jiaozi_net") + _estimate(leg, "expected_jiaozi_spent")
        self.iron_net += _estimate(leg, "expected_iron_net") + _estimate(leg, "expected_iron_spent")
        self.delivered |= leg["to_city_id"] == WULIN_CITY_ID
        self.pending_sale = False

    def progress(self, route):
        ends = self.request.get("required_end_city_ids") or [WULIN_CITY_ID]
        returned = bool(route and route[-1]["from_city_id"] == WULIN_CITY_ID and route[-1]["to_city_id"] in ends)
        return {"net_exact": str(self.jiaozi_net), "iron_spent_exact": str(self.iron_spent),
                "delivered": self.delivered, "return_completed": returned, "started": bool(route)}

    def project(self, result, *, suffix=None, settled=True):
        result["profit_objective"] = "jiaozi"
        for key in ("jiaozi_net", "jiaozi_spent", "iron_net", "iron_spent"):
            field = "expected_" + key
            projected = _estimate(suffix, field) if suffix is not None else 0
            _amount(result, field, getattr(self, key) + projected)
        target = self.request.get("target_jiaozi")
        if target is not None:
            gap = max(Fraction(0), target - _estimate(result, "expected_jiaozi_net"))
            _amount(result, "jiaozi_target_gap", gap)
            result["jiaozi_target_reached"] = bool(settled and not gap and not self.uncertain and not self.pending_sale)


class SegmentLedger:
    def __init__(self, request, plan):
        self.request = deepcopy(request)
        self.ignored_arrivals = (plan.get("arrival_requirements") or {}).get("status") == "ignored"
        self.route = []
        self.arrivals = Counter()
        self.books_used = 0
        self.negotiations = Counter()
        self.travel_fatigue = 0
        self.reposition_fatigue = 0
        self.negotiation_fatigue = 0
        self.freight_profit = Fraction(0)
        self.jiaozi = JiaoziAccount(self.request) if request.get("profit_objective") == "jiaozi" else None
        self._unpriced_freight_sales = 0
        self.passenger_revenue = Fraction(0)
        self.recycled = False
        self._results = []
        self._executions = []
        self._boundary_sale = None

    @property
    def visit_offset(self):
        return len(self.route)

    @property
    def remaining_fatigue(self):
        return max(0, self.request["fatigue_budget"] - self.travel_fatigue
                   - self.reposition_fatigue - self.negotiation_fatigue)

    def has_fatigue_after_arrival(self, leg, city_trade):
        # The pending passenger run commits one freight leg at a time. The
        # arrival and its purchase are confirmed but still outside the ledger.
        return self.remaining_fatigue > leg["travel_fatigue"] + _trade_fatigue(city_trade.get("buy") or {})

    def record_reposition(self, plan, execution):
        # Navigation to a fixed start consumes fatigue but never advances its route cursor.
        self.reposition_fatigue = sum(
            entry["leg"]["travel_fatigue"] for entry in (execution or {}).get("leg_results", ())
            if _arrival(entry.get("travel") or {})
        )

    def _record_trade(self, side, operation):
        negotiation = operation.get("negotiation") or {}
        self.negotiation_fatigue += _trade_fatigue(operation)
        self.negotiations[side] += int(bool(negotiation.get("requested_to_cap")))

    def _record_sale(self, trade, delivered):
        sell = trade.get("sell") or {}
        self._record_trade("raise", sell)
        if delivered is None or sell.get("sold_confirmed") is not True:
            return

        leg, buy = delivered
        if self.jiaozi is not None:
            if buy.get("buy_result") == "skipped":
                # Existing local cargo has no purchase or price in this run.
                self.jiaozi.delivered |= leg["to_city_id"] == WULIN_CITY_ID
                self._unpriced_freight_sales += 1
                return
            self.jiaozi.sale(leg)
            self.freight_profit = self.jiaozi.iron_net
            return
        planned_ids = leg.get("buy_product_ids")
        if planned_ids is None:
            planned_ids = [row.get("product_id") if isinstance(row, dict) else row[0]
                           for row in leg.get("buys") or ()]
        selected_ids = buy.get("selected_product_ids") or ()
        profit = leg.get("expected_profit_exact")
        if profit is None:
            profit = leg.get("expected_profit")
        if (buy.get("bought_confirmed") is True
                and buy.get("buy_result") != "partial"
                and not buy.get("missing_products")
                and planned_ids and selected_ids
                and None not in planned_ids and None not in selected_ids
                and {str(item) for item in planned_ids} == {str(item) for item in selected_ids}
                and profit is not None):
            self.freight_profit += _exact(profit)
        else:
            # Selected IDs carry no quantities or item prices. Either gains or
            # losses can change when a product is removed from a taxed batch.
            self._unpriced_freight_sales += 1

    def record(self, route, execution, boundary_sale, passenger_revenue=0, *, plan=None):
        """Record one finished or interrupted segment, including its confirmed prefix."""
        self._executions.append(execution)
        if plan is not None:
            self.ignored_arrivals = (plan.get("arrival_requirements") or {}).get("status") == "ignored"
        incoming = None
        start = self.visit_offset
        for position, entry in enumerate(execution.get("leg_results", ())):
            leg = {**(entry.get("leg") or route[position]), "route_leg_index": start + position}
            city_trade = dict(entry.get("city_trade") or {})
            buy = city_trade.get("buy") or {}
            if position == 0 and self._boundary_sale is not None:
                # Preserve the legacy per-visit report. These sale effects were booked
                # when the previous segment finished, before this purchase was planned.
                for field in ("sell", "sell_node", "sell_raise_to_cap", "trade_goods_investment"):
                    if field in self._boundary_sale:
                        city_trade[field] = self._boundary_sale[field]
            else:
                self._record_sale(city_trade, incoming)
            self._record_trade("bargain", buy)
            detail = (entry.get("error") or {}).get("detail") or {}
            if self.jiaozi is not None:
                self.jiaozi.purchase(leg, buy, detail)
                self.freight_profit = self.jiaozi.iron_net
            book_receipt = buy.get("book_result") or detail.get("book_result") or {}
            self.books_used += int(book_receipt.get("used", detail.get("used_before_failure", 0)) or 0)
            self._results.append({**entry, "index": start + position, "leg": leg, "city_trade": city_trade})
            incoming = None
            if _arrival(entry.get("travel") or {}):
                self.route.append(leg)
                self.arrivals[leg["to_city_id"]] += 1
                self.travel_fatigue += leg["travel_fatigue"]
                if city_trade.get("carrying_local_goods") or (
                        buy.get("buy_result") != "skipped"
                        and (buy.get("success") is True or buy.get("bought_confirmed") is True)):
                    incoming = leg, buy
            if (entry.get("rubbish_recycling") or {}).get("triggered"):
                self.recycled = True
        self._record_sale(boundary_sale or {}, incoming)
        if self.jiaozi is not None and (self.jiaozi.pending_sale or self.jiaozi.uncertain):
            self._unpriced_freight_sales += 1
        self._boundary_sale = boundary_sale
        self.passenger_revenue += _exact(passenger_revenue or 0)

    def _remaining_arrivals(self):
        return {city: count - self.arrivals[city]
                for city, count in (self.request.get("required_arrivals") or {}).items()
                if self.arrivals[city] < count}

    def may_finish(self, current_city_id, plan=None):
        if not self.route:
            return False
        arrivals = (plan or {}).get("arrival_requirements") or {}
        ignored = arrivals.get("status") == "ignored" if arrivals else self.ignored_arrivals
        if self._remaining_arrivals() and not ignored:
            return False
        ends = self.request.get("required_end_city_ids")
        if ends and current_city_id not in ends:
            return False
        if self.request.get("require_rubbish_recycling") and not self.recycled:
            return False
        if self.jiaozi is not None:
            # Physical completion is possible with a shortfall when the goal is unreachable.
            return (self.jiaozi.delivered and not self.jiaozi.pending_sale and not self.jiaozi.uncertain
                    and (current_city_id == WULIN_CITY_ID or self.jiaozi.progress(self.route)["return_completed"]))
        target = self.request.get("target_profit")
        if target is not None and self._unpriced_freight_sales:
            # Zero credit leaves possible losses outside the priced subtotal.
            return False
        if self.request.get("trade_mode") == "fixed":
            if end := self.request.get("fixed_end_city_id"):
                return current_city_id == end
            buy = self._results[-1]["city_trade"].get("buy") or {}
            sell = (self._boundary_sale or {}).get("sell") or {}
            # Partial purchases can settle even when the batch profit cannot be estimated.
            return (bool(self.route[-1].get("buys")) and buy.get("bought_confirmed") is True
                    and sell.get("sold_confirmed") is True
                    and (self.freight_profit > 0 or self._unpriced_freight_sales > 0))
        return target is None or self.freight_profit + self.passenger_revenue >= _exact(target)

    def next_request(self, current_city_id):
        """Keep the exact original target and start each search with the remaining constraints."""
        inputs = dict(self.request, current_city_id=current_city_id, fatigue_budget=self.remaining_fatigue)
        can_stop = self.may_finish(current_city_id)
        if self.remaining_fatigue == 0 and can_stop:
            return None
        for name, spent in (("book_budget", self.books_used), ("negotiation_budget", sum(self.negotiations.values()))):
            if inputs.get(name) is not None:
                inputs[name] = max(0, inputs[name] - spent)
        if (inputs.get("book_budget") == 0 and self.request.get("book_budget") != 0
                and self.request.get("book_policy") == "fill"):
            inputs["continuation_fill"] = True
        if inputs.get("trade_mode") == "fixed":
            path = inputs["fixed_route_city_ids"]
            if path[0] != path[-1] and self.visit_offset == len(path) - 1 and can_stop:
                return None
            inputs.update(reposition_to_route=False, fixed_route_offset=self.visit_offset)
        else:
            inputs["required_arrivals"] = self._remaining_arrivals()
            inputs["require_rubbish_recycling"] = bool(inputs.get("require_rubbish_recycling") and not self.recycled)
            if self.jiaozi is not None:
                target = inputs.get("target_jiaozi")
                if can_stop and target is not None and self.jiaozi.jiaozi_net >= target:
                    return None
                inputs["jiaozi_progress"] = self.jiaozi.progress(self.route)
            if inputs.get("target_profit") is not None:
                if can_stop:
                    return None
                remaining = _exact(inputs["target_profit"]) - self.freight_profit - self.passenger_revenue
                inputs["remaining_target_profit_exact"] = str(max(Fraction(0), remaining))
        return inputs

    def summary(self):
        """Aggregate the whole run while retaining the last segment's terminal status and errors."""
        if not self._executions:
            return {"status": "not_started", "completed_leg_count": 0, "completed_route": [], "leg_results": []}
        result = dict(self._executions[-1])
        result.update(leg_results=self._results, completed_route=list(self.route),
                      completed_leg_count=self.visit_offset, index=self.visit_offset,
                      route_count=sum(int(entry.get("route_count", 0)) for entry in self._executions))
        for key in ("cape_island_triggered_count", "cape_island_invested_count", "cape_island_skipped_count",
                    "cape_island_collected_amount", "cape_island_garbage_collected_count",
                    "rubbish_recycling_triggered_count", "fatigue_medicine_use_count"):
            result[key] = sum(int(entry.get(key) or 0) for entry in self._executions)
        result["fatigue_medicine_used"] = _merge_usage_lists(*(entry.get("fatigue_medicine_used")
                                                              for entry in self._executions))
        for entry in self._executions:
            if entry.get("rubbish_recycling_triggered_count"):
                for key in ("rubbish_recycling_status", "rubbish_recycling_city_id", "rubbish_recycling_city_name"):
                    result[key] = entry.get(key)
            water = entry.get("sparkling_water") or {}
            if water.get("triggered"):
                result["sparkling_water"] = water
        visits = [visit for entry in self._executions
                  for visit in (entry.get("black_moon_local_purchase") or {}).get("visits", ())]
        if "black_moon_local_purchase" in result:
            result["black_moon_local_purchase"] = {
                **result["black_moon_local_purchase"], "visits": visits,
                "triggered_count": sum(visit.get("triggered") is True for visit in visits),
                "has_selected_goods": any(visit.get("has_selected_goods") is True for visit in visits),
                "matched_item_ids": sorted({item for visit in visits for item in visit.get("matched_item_ids", ())}),
            }
        return result

    def project_replan(self, suffix, *, reposition_route=None):
        """Build the run-wide GUI projection for a nonempty continuation route."""
        def exact_amount(source, field, default=0):
            value = source.get(field + "_exact")
            if value is None:
                value = source.get(field)
            return _exact(default if value is None else value)

        completed = self.plan_totals()
        route = list(self.route)
        route.extend({**leg, "route_leg_index": index}
                     for index, leg in enumerate(suffix["route"], self.visit_offset))
        ids = [route[0]["from_city_id"], *(leg["to_city_id"] for leg in route)]
        names = [route[0]["from_city"], *(leg["to_city"] for leg in route)]
        books_used = self.books_used + int(suffix.get("books_used") or 0)
        book_budget = self.request.get("book_budget")
        bargains = self.negotiations["bargain"] + int(suffix.get("full_bargain_count") or 0)
        raises = self.negotiations["raise"] + int(suffix.get("full_raise_count") or 0)
        projection = dict(
            suffix, route=route, city_visits=[], city_path_ids=ids, city_path=names,
            selected_end_city_id=ids[-1], selected_end_city_name=names[-1],
            books_used=books_used,
            remaining_books=None if book_budget is None else max(0, book_budget - books_used),
            full_negotiation_used=bargains + raises, full_bargain_count=bargains, full_raise_count=raises,
            expected_profit_estimate_status=completed["expected_profit_estimate_status"],
            expected_profit_estimate_assumption=completed["expected_profit_estimate_assumption"],
            unpriced_freight_sale_count=completed["unpriced_freight_sale_count"],
            suffix_plan={key: value for key, value in suffix.items() if key not in {"input_snapshot", "execution"}},
        )
        if rubbish_plan := suffix.get("rubbish_recycling_plan"):
            projection["rubbish_recycling_plan"] = {
                **rubbish_plan, "city_index": self.visit_offset + rubbish_plan["city_index"],
            }

        amounts = {
            field: exact_amount(completed, field) + exact_amount(suffix, field)
            for field in ("expected_profit", "expected_passenger_revenue", "expected_fatigue_used",
                          "book_incremental_profit")
        }
        fatigue_budget = self.request["fatigue_budget"]
        amounts["expected_combined_profit"] = amounts["expected_profit"] + amounts["expected_passenger_revenue"]
        if self.jiaozi is not None:
            self.jiaozi.project(projection, suffix=suffix)
            amounts["expected_combined_profit"] = amounts["expected_profit"]
        amounts["remaining_expected_fatigue"] = fatigue_budget - amounts["expected_fatigue_used"]
        if books_used:
            amounts["average_book_profit"] = amounts["book_incremental_profit"] / books_used
        else:
            projection.update(average_book_profit=None, average_book_profit_exact=None)
        if any(key in suffix for key in ("consumed_fatigue_budget", "consumed_fatigue_budget_exact",
                                         "remaining_fatigue_budget", "remaining_fatigue_budget_exact")):
            suffix_remaining = exact_amount(suffix, "remaining_fatigue_budget", self.remaining_fatigue)
            suffix_spent = exact_amount(suffix, "consumed_fatigue_budget", self.remaining_fatigue - suffix_remaining)
            amounts["consumed_fatigue_budget"] = completed["consumed_fatigue_budget"] + suffix_spent
            amounts["remaining_fatigue_budget"] = max(Fraction(0), fatigue_budget - amounts["consumed_fatigue_budget"])
        if reposition_route:
            projection["reposition_route"] = reposition_route
            amounts["reposition_expected_fatigue"] = _exact(self.reposition_fatigue)
        if self.request.get("target_profit") is not None:
            target = _exact(self.request["target_profit"])
            gap = max(Fraction(0), target - amounts["expected_combined_profit"])
            amounts["target_gap"] = gap
            projection["target_reached"] = (
                completed["unpriced_freight_sale_count"] == 0
                and gap == 0
                and bool(suffix.get("target_reached", True))
            )
        if self.request.get("trade_mode") == "fixed":
            path = self.request["fixed_route_city_ids"]
            closed = path[0] == path[-1]
            circuits, offset = divmod(len(route), len(path) - 1)
            projection.update(completed_circuits=circuits if closed else 0,
                              partial_circuit_legs=offset if closed else 0,
                              partial_circuit_city_path_ids=ids[-offset - 1:] if closed and offset else [],
                              termination_route_position=offset if closed else len(route),
                              termination_city_id=ids[-1])
            suffix_route_fatigue = exact_amount(suffix, "expected_fatigue_used") - exact_amount(
                suffix, "reposition_expected_fatigue")
            amounts["route_expected_fatigue"] = exact_amount(completed, "route_expected_fatigue") + exact_amount(
                suffix, "route_expected_fatigue", suffix_route_fatigue)
            amounts["total_expected_fatigue"] = amounts["expected_fatigue_used"]
        for field, value in amounts.items():
            _amount(projection, field, value)
        return projection

    def plan_totals(self):
        """Report the estimates for executed work separately from observed budget use."""
        combined = self.freight_profit if self.jiaozi is not None else self.freight_profit + self.passenger_revenue
        model_fatigue = sum((_exact(leg["expected_fatigue_cost_exact"]) for leg in self.route), Fraction(0))
        book_gain = sum((_exact(leg.get("book_incremental_profit_exact", 0)) for leg in self.route), Fraction(0))
        names = ([self.route[0]["from_city"]] + [leg["to_city"] for leg in self.route]) if self.route else []
        ids = ([self.route[0]["from_city_id"]] + [leg["to_city_id"] for leg in self.route]) if self.route else []
        book_budget = self.request.get("book_budget")
        result = dict(route=list(self.route), city_path_ids=ids, city_path=names,
                      selected_end_city_id=ids[-1] if ids else None,
                      selected_end_city_name=names[-1] if names else None,
                      books_used=self.books_used, remaining_books=None if book_budget is None else max(0, book_budget - self.books_used),
                      full_negotiation_used=sum(self.negotiations.values()),
                      full_bargain_count=self.negotiations["bargain"], full_raise_count=self.negotiations["raise"],
                      remaining_fatigue_budget=self.remaining_fatigue,
                      consumed_fatigue_budget=self.travel_fatigue + self.negotiation_fatigue + self.reposition_fatigue)
        _amount(result, "expected_profit", self.freight_profit)
        result.update(
            expected_profit_estimate_status="incomplete" if self._unpriced_freight_sales else "complete",
            unpriced_freight_sale_count=self._unpriced_freight_sales,
            expected_profit_estimate_assumption=(
                "Confirmed full purchases with matching selected IDs use planned quantities and signed net settlement. "
                "Unpriced sales contribute zero to the reported subtotal and leave the profit target unverified."
            ),
        )
        _amount(result, "expected_passenger_revenue", self.passenger_revenue)
        _amount(result, "expected_combined_profit", combined)
        if self.jiaozi is not None:
            self.jiaozi.project(result, settled=bool(ids and self.may_finish(ids[-1])))
            result["expected_profit_estimate_assumption"] = (
                "交子与铁盟币金额均按计划数量和预估税后价格计算，实际收支未读取。客运单列。"
            )
        _amount(result, "expected_fatigue_used", model_fatigue + self.reposition_fatigue)
        _amount(result, "remaining_expected_fatigue", self.request["fatigue_budget"] - model_fatigue - self.reposition_fatigue)
        _amount(result, "book_incremental_profit", book_gain)
        if self.books_used:
            _amount(result, "average_book_profit", book_gain / self.books_used)
        else:
            result.update(average_book_profit=None, average_book_profit_exact=None)
        if self.request.get("target_profit") is not None:
            target = _exact(self.request["target_profit"])
            _amount(result, "target_gap", max(Fraction(0), target - combined))
            result["target_reached"] = bool(ids and self.may_finish(ids[-1]))
        if self.request.get("trade_mode") == "fixed":
            path = self.request["fixed_route_city_ids"]
            closed = path[0] == path[-1]
            circuits, offset = divmod(self.visit_offset, len(path) - 1)
            result.update(completed_circuits=circuits if closed else 0, partial_circuit_legs=offset if closed else 0,
                          partial_circuit_city_path_ids=ids[-offset - 1:] if closed and offset else [],
                          termination_route_position=offset if closed else self.visit_offset,
                          termination_city_id=ids[-1] if ids else None)
            _amount(result, "route_expected_fatigue", model_fatigue)
            _amount(result, "total_expected_fatigue", model_fatigue + self.reposition_fatigue)
        return result
