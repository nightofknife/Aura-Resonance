"""Price executable, whole-row freight orders to and from Wulin Source.

Amounts on the two sides of a trade are in different currencies. Only inventory
cost for sell tax and the return-leg profitability screen use a conversion.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from fractions import Fraction
from functools import lru_cache
from math import lcm
from pathlib import Path
from typing import NamedTuple

from packages.resonance_shared.freight_parameters import (
    DEFAULT_NEGOTIATION_MAX_ATTEMPTS,
    MAX_NEGOTIATION_MAX_ATTEMPTS,
    WULIN_CITY_ID as _WULIN,
    validate_book_limit_per_stop,
)

from .resonance_pc_trade_candidate_model import TradeEdgeOption
from .resonance_pc_trade_settlement import Settlement, _game_round_ratio, _round_tax, game_round
from .resonance_pc_trade_solver_common import check_solver_cancelled


_NONE = ((0, Fraction(1)),)
_PROFILES = {
    "auto": ((False, False), (False, True), (True, False), (True, True)),
    "disabled": ((False, False),),
    "required": ((True, True),),
}


def jiaozi_rate(rules):
    rate = Fraction(str(rules.get("jiaozi_per_iron", "1/20")))
    if rate <= 0:
        raise ValueError("武林源计价倍率必须为正数")
    return rate


@lru_cache(maxsize=1)
def _unsupported_products():
    catalog = Path(__file__).resolve().parents[2] / "data/meta/trade_product_templates.json"
    products = json.loads(catalog.read_text(encoding="utf-8"))["products"]
    return frozenset(pid for pid, row in products.items() if not row["supported"])


def _timestamp(value):
    if not value:
        return None
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            return int(value)
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return int(stamp.timestamp())
    except (TypeError, ValueError, OverflowError, OSError):
        return None


class _Product(NamedTuple):
    pid: str
    name: str
    lot: int
    buy: Fraction
    sell: Fraction


class _Order(NamedTuple):
    # Sum the base lots before multiplying by the number of copies. One
    # negotiation result applies to the whole side of the transaction.
    quantity: int
    buy: tuple[int, ...]
    sell: tuple[int, ...]


class _Offer(NamedTuple):
    paid: int
    received: int
    books: int
    quantity: int
    mask: int


class _Quotes:
    """Compile a single pair and negotiation profile into whole-row offers."""

    def __init__(self, products, buy_outcomes, sell_outcomes, buy_tax, sell_tax,
                 rate, returning, max_capacity, max_books, threshold, iron_limit):
        self.products = products
        self.buy_tax, self.sell_tax = buy_tax, sell_tax
        self.returning = returning
        self.conversion = 1 / rate if returning else rate
        self.buy_units = tuple(tuple(game_round(p.buy * (10000 - bps) / 10000)
                                     for bps, _ in buy_outcomes) for p in products)
        self.sell_units = tuple(tuple(game_round(p.sell * (10000 + bps) / 10000)
                                      for bps, _ in sell_outcomes) for p in products)
        probabilities = [(i, j, b * s) for i, (_, b) in enumerate(buy_outcomes)
                         for j, (_, s) in enumerate(sell_outcomes)]
        self.mass = lcm(*(p.denominator for _, _, p in probabilities))
        self.scenarios = [(i, j, int(p * self.mass)) for i, j, p in probabilities]
        self.threshold = threshold * self.mass
        self.limit = None if returning or iron_limit is None else iron_limit * self.mass
        self.offers = self._enumerate(max_capacity, max_books)
        self.limited = False

    def _order(self, mask):
        items = [i for i in range(len(self.products)) if mask & (1 << i)]
        lots = [(i, self.products[i].lot) for i in items]
        return _Order(sum(n for _, n in lots),
                      tuple(sum(n * self.buy_units[i][j] for i, n in lots)
                            for j in range(len(self.buy_units[0]))),
                      tuple(sum(n * self.sell_units[i][j] for i, n in lots)
                            for j in range(len(self.sell_units[0]))))

    def _amounts(self, order, copies):
        # avg_price is multiplied by the station rate without rounding it per
        # unit. The positive spread is taxed only after summing the full batch.
        num, den = self.conversion.numerator, self.conversion.denominator
        buy = tax = sell = base = levy = 0
        for i, j, weight in self.scenarios:
            cost = order.buy[i] * copies
            gross = order.sell[j] * copies
            spread = max(0, gross * den - cost * num)
            buy += weight * cost
            tax += weight * _round_tax(cost * self.buy_tax)
            sell += weight * gross
            base += weight * spread
            levy += weight * _game_round_ratio(spread * self.sell_tax, den * 10000)
        return buy, tax, sell, base, levy

    def _enumerate(self, capacity, max_books):
        # The actual selector taps complete product rows in screen order.
        # Never rely on a partial last row, or on the planner's click order.
        result = []
        # A subset adds one whole line to a smaller subset. Keep the totals
        # for this pair only, never all suppliers' exponentially many orders.
        totals = {0: _Order(0, (0,) * len(self.buy_units[0]), (0,) * len(self.sell_units[0]))}
        single = [self._order(1 << i) for i in range(len(self.products))]
        for mask in range(1, 1 << len(self.products)):
            if mask % 128 == 1:
                check_solver_cancelled()
            i = mask.bit_length() - 1
            previous_order = totals.get(mask ^ (1 << i))
            line = single[i]
            if previous_order is None or previous_order.quantity + line.quantity > capacity:
                continue
            order = totals[mask] = _Order(
                previous_order.quantity + line.quantity,
                tuple(a + b for a, b in zip(previous_order.buy, line.buy)),
                tuple(a + b for a, b in zip(previous_order.sell, line.sell)))
            copies_limit = capacity // order.quantity
            if max_books is not None:
                copies_limit = min(copies_limit, max_books + 1)
            previous = 0
            for copies in range(1, copies_limit + 1):
                if copies % 256 == 0:
                    check_solver_cancelled()
                buy, tax, sell, _, levy = self._amounts(order, copies)
                paid, received = buy + tax, sell - levy
                if self.limit is not None and paid > self.limit:
                    break
                if copies > 1 and (received <= previous or received - previous < self.threshold):
                    break
                previous = received
                if paid <= 0 or received <= 0:
                    continue
                if self.returning and received * self.conversion.denominator <= paid * self.conversion.numerator:
                    continue
                result.append(_Offer(paid, received, copies - 1, order.quantity * copies, mask))
        return sorted(result, key=lambda r: (r.books, r.paid, -r.received, r.mask))

    def return_profit_frontier(self):
        # Offers are sorted by cost, then decreasing proceeds at the same
        # cost. Keep every budget at which the best after-tax profit changes.
        # The balance is path-dependent and not part of the pricing cache.
        num, den = self.conversion.numerator, self.conversion.denominator
        best = 0
        for row in self.offers:
            profit = row.received * den - row.paid * num
            if profit > best:
                best = profit
                yield row

    def frontier(self, fill, count, target):
        # For each book count keep increasing proceeds at increasing cost.
        # Spread a bounded route search over those price tiers, preserving
        # the cheapest, the richest and the best conversion choices.
        best = {}
        if fill:
            for row in self.offers:
                best[row.books] = max(row.quantity, best.get(row.books, 0))
        rows = []
        last = {}
        for row in self.offers:
            if fill and row.quantity != best[row.books]:
                continue
            if row.received <= last.get(row.books, 0):
                continue
            rows.append(row)
            last[row.books] = row.received
        if len(rows) <= count:
            return rows
        self.limited = True
        chosen = {rows[0], max(rows, key=lambda r: r.received),
                  max(rows, key=lambda r: r.received / r.paid)}
        if self.returning:
            num, den = self.conversion.numerator, self.conversion.denominator
            chosen.add(max(rows, key=lambda r: r.received * den - r.paid * num))
        elif target:
            enough = [r for r in rows if r.received >= target * self.mass]
            if enough:
                chosen.add(min(enough, key=lambda r: (r.paid, r.books, -r.received)))
        # Include the strongest load without books even with an unlimited budget.
        base = [r for r in rows if not r.books]
        if base:
            chosen.add(base[-1])

        def distribute(sample, room):
            room = min(room, len(sample))
            for i in range(room):
                chosen.add(sample[i * (len(sample) - 1) // max(1, room - 1)])

        by_books = {r.books: r for r in rows}
        distribute([r for r in by_books.values() if r not in chosen], (count - len(chosen)) // 2)
        distribute(sorted((r for r in rows if r not in chosen), key=lambda r: (r.paid, r.received)),
                   count - len(chosen))
        return sorted(chosen, key=lambda r: (r.books, r.paid, r.mask))

    def settle(self, row):
        order = self._order(row.mask)
        buy, tax, sell, base, levy = self._amounts(order, row.books + 1)
        iron = row.received if self.returning else -row.paid
        settlement = Settlement(
            Fraction(buy, self.mass), Fraction(tax, self.mass), Fraction(row.paid, self.mass),
            Fraction(sell, self.mass), Fraction(base, self.mass * self.conversion.denominator),
            Fraction(levy, self.mass), Fraction(row.received, self.mass), Fraction(iron, self.mass))
        units = []
        for i, product in enumerate(self.products):
            if not row.mask & (1 << i):
                continue
            # Keep the legacy per-unit field in the same currency as net_profit.
            if self.returning:
                amount = sum(w * self.sell_units[i][j] for _, j, w in self.scenarios)
            else:
                amount = -sum(w * self.buy_units[i][j] for j, _, w in self.scenarios)
            units.append((product.pid, product.name, product.lot * (row.books + 1),
                          Fraction(amount, self.mass)))
        return settlement, tuple(units)


class JiaoziPricing:
    """Local-currency prices for the two directions of the event route."""

    def __init__(self, solver, inputs: dict):
        self.solver = solver
        self.warnings = []
        self.rules = solver.rules.get("jiaozi", {})
        self.rate = jiaozi_rate(self.rules)
        self.require_loaded_return = not inputs.get("allow_empty_return", True)
        self.opened = _timestamp(self.rules.get("opens_at"))
        self.closed = _timestamp(self.rules.get("closes_at"))
        self.fetched = _timestamp(solver.snapshot.get("fetched_at"))
        self.max_age = self.rules.get("max_quote_age_seconds", 86400)
        self.prestige = solver._normalize_city_prestige(inputs.get("city_prestige"))
        self.unlocked = solver._normalize_product_unlocks(inputs.get("product_unlocks"))
        solver.city_tax_rates_bps = dict(inputs.get("city_tax_rates_bps") or {})
        if any(type(value) is not int or not 0 <= value <= 10000 for value in solver.city_tax_rates_bps.values()):
            raise ValueError("城市实际税率必须在 0 至 10000 基点之间")
        attempts = inputs.get("negotiation_max_attempts", DEFAULT_NEGOTIATION_MAX_ATTEMPTS)
        if type(attempts) is not int or not 1 <= attempts <= MAX_NEGOTIATION_MAX_ATTEMPTS:
            raise ValueError("议价次数超出范围")
        self.bargain, self.raising = (
            solver._normalize_negotiation_profile(
                side=side, max_attempts=attempts, success_rates_bps=inputs.get(side + "_success_rates_bps"),
                step_bps=inputs.get(side + "_step_bps")) for side in ("bargain", "raise"))
        negotiation = inputs.get("negotiation_policy", "auto")
        if negotiation not in _PROFILES:
            raise ValueError("议价策略无效")
        limit = inputs.get("negotiation_budget")
        self.profiles = [pair for pair in _PROFILES[negotiation] if limit is None or sum(pair) <= limit]
        self.book_limit = validate_book_limit_per_stop(inputs.get("book_limit_per_stop"))
        budget = inputs.get("book_budget", 0)
        if budget is not None:
            self.book_limit = min(budget, self.book_limit) if self.book_limit is not None else budget
        if inputs.get("book_policy", "profit") not in ("profit", "fill"):
            raise ValueError("用书策略无效")
        self.fill = inputs.get("book_policy") == "fill" and (budget != 0 or inputs.get("continuation_fill", False))
        self.waste = inputs.get("book_waste_limit", 0)
        if self.fill and (type(self.waste) is not int or self.waste < 0):
            raise ValueError("采买书浪费上限必须为非负整数。")
        self.threshold = inputs.get("book_min_jiaozi_gain", 0)
        self.iron_limit = inputs.get("iron_purchase_limit")
        self.target = inputs.get("target_jiaozi")

    def _warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def _price(self, pid, side, city):
        price = self.solver._market_price(pid, side, city)
        if price is None:
            return None
        quote = self.solver.products[pid]["market"][side][city]
        stamp = _timestamp(quote.get("time_epoch")) or _timestamp(quote.get("time_iso"))
        if (stamp is None or self.fetched is None or self.fetched - stamp > self.max_age
                or (city == _WULIN and not self.opened <= stamp < self.closed)):
            self._warn("已排除缺少报价时间、超过时限或不属于本次武林源开放期的行情。")
            return None
        if city != _WULIN:
            return price
        # Columba normally publishes the unconverted price. Compare with the
        # native reference and quote variation to avoid a second conversion
        # when a provider reports the displayed local unit price.
        reference = self.rules.get("reference_prices", {}).get(pid)
        variation = quote.get("variation")
        if not reference or variation is None:
            self._warn("缺少基准价或涨跌幅，已跳过无法判断币种的武林源报价。")
            return None
        try:
            raw = Fraction(reference) * Fraction(str(variation)) / 100
        except (ValueError, ZeroDivisionError):
            return None
        if raw <= 0:
            return None
        local = raw * self.rate
        if abs(price - local) <= max(1, local / 10):
            self._warn("检测到武林源报价已按交子计价，未重复折算。")
            return price
        if abs(price - raw) > max(1, raw / 10):
            self._warn("部分武林源报价与基准价及涨跌幅不符，已跳过。")
            return None
        return price * self.rate

    def _tax(self, city):
        if city != _WULIN:
            return self.solver._tax_bps(city, self.prestige[city])
        if city in self.solver.city_tax_rates_bps:
            return self.solver.city_tax_rates_bps[city]
        self._warn("武林源按基础税率 15% 估算，已减税时请填写实际税率。")
        return self.solver.rules["tax"]["city_rules"][city]["fixed_tax_bps"]

    def _products(self, source, destination):
        level = self.prestige[source]
        extra = self.solver._prestige_rule(level)["extra_buy_bps"]
        if source == _WULIN:
            extra = 0
            self._warn("武林源返程按基础进货量及已配置的解锁商品估算，未计经营方针与分类加购。")
            if self.unlocked is None and self.rules.get("quest_required"):
                self._warn("已按全部商品解锁估算，若未完成龙井茶或明前龙井的投资，请在解锁设置中取消对应商品。")
            thresholds = (self.solver.rules.get("prestige_points") or {}).get("thresholds", [])
            points = thresholds[level - 1] if 0 < level <= len(thresholds) else 0
        else:
            rule = (self.solver.rules.get("tax", {}).get("city_rules") or {}).get(source, {})
            extra = int(rule.get("fixed_extra_buy_bps", extra))
        for pid, lot in self.solver.buy_lot.get(source, {}).items():
            if lot <= 0 or (self.unlocked is not None and pid not in self.unlocked):
                continue
            if source == _WULIN and points < self.rules.get("prestige_points_required", {}).get(pid, 0):
                continue
            if pid in _unsupported_products():
                continue
            buy = self._price(pid, "buy", source)
            sell = self._price(pid, "sell", destination)
            if buy and sell:
                yield _Product(pid, self.solver._product_name(pid), _round_tax(lot * (10000 + extra)), buy, sell)

    def options(self, source: str, destination: str, capacity: int):
        """Yield nonempty trade options. The caller owns empty repositioning."""
        travel = self.solver.fatigue_costs.get(source, {}).get(destination, 0)
        if capacity <= 0 or travel <= 0 or (source == _WULIN) == (destination == _WULIN):
            return
        returning = source == _WULIN
        products = tuple(self._products(source, destination))
        if not products:
            return
        total = sum(p.lot for p in products)
        book_limit = 0 if returning else self.book_limit
        if self.fill and not returning:
            fill_limit = max(0, (capacity - 1) // total)
            if fill_limit and total * (fill_limit + 1) - capacity > self.waste:
                fill_limit -= 1
            book_limit = fill_limit if book_limit is None else min(fill_limit, book_limit)
        for bargain, raising in self.profiles:
            table = _Quotes(
                products, self.bargain.outcomes if bargain else _NONE,
                self.raising.outcomes if raising else _NONE, self._tax(source), self._tax(destination),
                self.rate, returning, capacity, book_limit, self.threshold, self.iron_limit)
            # The fill policy applies to outbound books only. A loaded return
            # still needs smaller affordable orders when its wallet is limited.
            if returning and self.require_loaded_return:
                rows = table.return_profit_frontier()
            else:
                rows = table.frontier(self.fill and not returning, 56 // len(self.profiles), self.target)
            if table.limited:
                self._warn("交子货单已按采购成本分档保留候选，试算不保证全局最优。")
            for row in rows:
                settlement, buys = table.settle(row)
                yield TradeEdgeOption(
                    source, destination, row.books, bargain, raising, travel,
                    self.bargain.expected_fatigue if bargain else Fraction(0),
                    self.raising.expected_fatigue if raising else Fraction(0),
                    settlement.net_profit, tuple(b[0] for b in buys), tuple(b[1] for b in buys), buys,
                    cargo_capacity=capacity, loaded_quantity=row.quantity,
                    book_stop_reason="return_without_books" if returning else "whole_row_load",
                    legal_book_limit=min(capacity // max(1, row.quantity // (row.books + 1)) - 1,
                                         book_limit if book_limit is not None else capacity),
                    settlement=settlement)
