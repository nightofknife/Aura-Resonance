"""Wulin-only route graph over the same search used by free freight."""

from __future__ import annotations

from datetime import datetime, timezone
from fractions import Fraction

from packages.resonance_shared.freight_parameters import WULIN_CITY_ID as HUB, validate_jiaozi_options

from .resonance_pc_jiaozi_pricing import delivery_curves, jiaozi_rate
from .resonance_pc_trade_exact_solver import ResonancePcExactTradeSolver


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


class JiaoziPlanner(ResonancePcExactTradeSolver):
    """Change the allowed edges and their units, never the free-route ranking."""

    require_profitable_finish = True
    # An empty first leg may be the only choice. Certifying it alone can
    # truncate the forecast after one delivery despite several trips of fuel.
    plan_full_route = True

    def solve(self, *, trade_mode="jiaozi", allow_empty_return=True, book_min_jiaozi_gain=0, **inputs):
        if trade_mode != "jiaozi":
            raise ValueError("JiaoziPlanner requires trade_mode=jiaozi")
        validate_jiaozi_options(dict(trade_mode=trade_mode, allow_empty_return=allow_empty_return,
                                     book_min_jiaozi_gain=book_min_jiaozi_gain))
        self.empty_return = allow_empty_return
        self.rate = jiaozi_rate(self.rules["jiaozi"])
        self.book_budget = inputs.get("book_budget", 0)
        self.delivery_floor = 0 if self.book_budget == 0 or inputs.get("book_policy") == "fill" else book_min_jiaozi_gain
        inputs["segmented"] = True
        inputs["passenger_options"] = None
        if self.empty_return:
            inputs["required_end_city_ids"] = [HUB]
            inputs["book_profit_threshold"] = 0
        result = super().solve(trade_mode="free", **inputs)
        result.update(expected_combined_profit=result["expected_profit"],
                      expected_combined_profit_exact=result["expected_profit_exact"])
        if result["status"] == "no_plan":
            result["reason"] = "jiaozi_no_route"
        for row in (result, result["request"]):
            row.update(trade_mode="jiaozi", allow_empty_return=self.empty_return,
                       book_min_jiaozi_gain=self.delivery_floor)
            if self.empty_return:
                row.pop("book_profit_threshold", None)
                row.pop("book_profit_threshold_exact", None)
        result["assumptions"].update(
            profit_currency="jiaozi" if self.empty_return else "iron",
            jiaozi_per_iron=str(self.rate), market_snapshot_frozen=True,
        )
        if self.empty_return:
            result["assumptions"]["pricing_model"] = "jiaozi_delivery"
            self._delivery_totals(result)
            if segment := result.get("committed_segment"):
                self._delivery_totals(segment)
        else:
            result["warnings"].append("正常计算按铁盟币行情估算净利润。在武林源买货需自备交子，规划不核对余额。")
        return result

    def _build_edge_curves(self, *, city_ids, threshold, requested_pairs=None, **options):
        suppliers = [city for city in city_ids if city != HUB]
        if self.empty_return:
            return delivery_curves(self, suppliers, self.rate, self.delivery_floor, self.book_budget, **options)

        # Both sides already quote iron. Only the outbound marginal floor changes units.
        outbound = super()._build_edge_curves(
            city_ids=city_ids, requested_pairs={(city, HUB) for city in suppliers},
            threshold=Fraction(self.delivery_floor) / self.rate, **options)
        inbound = super()._build_edge_curves(
            city_ids=city_ids, requested_pairs={(HUB, city) for city in suppliers},
            threshold=threshold, **options)
        return outbound + inbound

    def _serialize_option(self, option):
        leg = super()._serialize_option(option)
        leg.update(trade_mode="jiaozi", allow_empty_return=self.empty_return,
                   is_return=option.from_city_id == HUB)
        if self.empty_return:
            leg["pricing_model"] = "jiaozi_delivery"
            if option.buys:
                leg["selection_reason"] = "jiaozi_delivery"
                for item in leg["buys"]:
                    item["unit_profit_basis"] = "jiaozi_sale_before_tax"
            _put(leg, "expected_jiaozi_net", Fraction(option.settlement.sell_total))
            _put(leg, "expected_iron_net", -Fraction(option.settlement.buy_total))
        return leg

    @staticmethod
    def _delivery_totals(row):
        for field in ("expected_jiaozi_net", "expected_iron_net"):
            total = sum((Fraction(leg[field + "_exact"]) for leg in row["route"]), Fraction())
            _put(row, field, total)
