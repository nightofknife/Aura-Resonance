"""Taxed jiaozi proceeds for deliveries with a strictly empty return trip."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from fractions import Fraction
from functools import lru_cache
from math import lcm
from pathlib import Path
from typing import NamedTuple

from packages.resonance_shared.freight_parameters import WULIN_CITY_ID as HUB

from .resonance_pc_trade_candidate_model import EdgeBookCurve, TradeEdgeOption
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
                 rate):
        self.products = products
        self.buy_tax, self.sell_tax = buy_tax, sell_tax
        self.conversion = rate
        self.buy_units = tuple(tuple(game_round(p.buy * (10000 - bps) / 10000)
                                     for bps, _ in buy_outcomes) for p in products)
        self.sell_units = tuple(tuple(game_round(p.sell * (10000 + bps) / 10000)
                                      for bps, _ in sell_outcomes) for p in products)
        probabilities = [(i, j, b * s) for i, (_, b) in enumerate(buy_outcomes)
                         for j, (_, s) in enumerate(sell_outcomes)]
        self.mass = lcm(*(p.denominator for _, _, p in probabilities))
        self.scenarios = [(i, j, int(p * self.mass)) for i, j, p in probabilities]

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
            for copies in range(1, copies_limit + 1):
                if copies % 256 == 0:
                    check_solver_cancelled()
                buy, tax, sell, _, levy = self._amounts(order, copies)
                paid, received = buy + tax, sell - levy
                if paid > 0 and received > 0:
                    yield _Offer(paid, received, copies - 1, order.quantity * copies, mask)

    def curve(self, base, capacity, budget, per_stop, floor, fill, waste):
        # With no wallet limit, only the best delivery for each book count
        # can improve an otherwise identical edge. Never sample book counts.
        total_lot = sum(p.lot for p in self.products)
        cap = min((n for n in (budget, per_stop) if n is not None), default=None)
        # Price one extra book to distinguish a binding cap from a failed marginal.
        max_books = None if cap is None else cap + 1
        reason = "profit_saturated"
        if fill:
            limit = (capacity - 1) // total_lot
            reason = "capacity_reached" if limit else "already_full_without_books"
            if limit and total_lot * (limit + 1) - capacity > waste:
                limit -= 1
                reason = "book_waste_limit"
            max_books = limit if max_books is None else min(max_books, limit)
        best = {}
        for row in self._enumerate(capacity, max_books):
            score = (row.quantity if fill else 0, row.received, -row.paid)
            if row.books not in best or score > best[row.books][0]:
                best[row.books] = score, row
        if not best:
            return None
        options = []
        previous = 0
        for books in sorted(best):
            row = best[books][1]
            if not fill and books and (row.received <= previous or row.received - previous < floor * self.mass):
                reason = "profit_threshold"
                break
            if cap is not None and books > cap:
                reason = "per_stop_book_limit" if cap == per_stop else "total_book_budget"
                break
            previous = row.received
            settlement, buys = self.settle(row)
            gain = settlement.sell_total
            options.append(replace(
                base, books_used=books, buys=buys, settlement=settlement,
                buy_product_ids=tuple(item[0] for item in buys),
                buy_product_names=tuple(item[1] for item in buys),
                loaded_quantity=row.quantity, expected_profit=gain,
                book_incremental_profit=gain - options[0].expected_profit if books else Fraction(),
            ))
        return _DeliveryCurve(tuple(options), reason)

    def settle(self, row):
        order = self._order(row.mask)
        buy, tax, sell, base, levy = self._amounts(order, row.books + 1)
        received = Fraction(row.received, self.mass)
        settlement = Settlement(
            Fraction(buy, self.mass), Fraction(tax, self.mass), Fraction(row.paid, self.mass),
            Fraction(sell, self.mass), Fraction(base, self.mass * self.conversion.denominator),
            Fraction(levy, self.mass), received, received)
        units = []
        for i, product in enumerate(self.products):
            if row.mask & (1 << i):
                amount = sum(w * self.sell_units[i][j] for _, j, w in self.scenarios)
                units.append((product.pid, product.name, product.lot * (row.books + 1),
                              Fraction(amount, self.mass)))
        return settlement, tuple(units)


@dataclass(frozen=True)
class _DeliveryCurve:
    """Book choices consumed by the regular freight graph compiler."""
    options: tuple[TradeEdgeOption, ...]
    limit_reason: str

    @property
    def baseline(self):
        return self.options[0]

    @property
    def legal_limit(self):
        return len(self.options) - 1

    def profit_at(self, books):
        return self.options[books].expected_profit

    def best_book_count(self, limit):
        return max(range(min(limit, self.legal_limit) + 1), key=self.profit_at)

    def option(self, books, *, budget):
        reason = self.limit_reason
        if books < self.legal_limit:
            reason = "total_book_budget" if books == budget else "global_book_allocation"
        return replace(self.options[books], legal_book_limit=self.legal_limit, book_stop_reason=reason)


def _products(solver, source, prestige, unlocked, rate):
    rules = solver.rules["jiaozi"]
    fetched = _timestamp(solver.snapshot.get("fetched_at"))
    opened, closed = _timestamp(rules["opens_at"]), _timestamp(rules["closes_at"])
    extra = solver._prestige_rule(prestige)["extra_buy_bps"]
    rule = solver.rules["tax"]["city_rules"].get(source, {})
    extra = int(rule.get("fixed_extra_buy_bps", extra))
    for pid, lot in solver.buy_lot.get(source, {}).items():
        if lot <= 0 or pid in _unsupported_products() or (unlocked is not None and pid not in unlocked):
            continue
        buy = solver._market_price(pid, "buy", source)
        sell = solver._market_price(pid, "sell", HUB)
        if not buy or not sell:
            continue
        market = solver.products[pid]["market"]
        stamps = [_timestamp(q.get("time_epoch")) or _timestamp(q.get("time_iso"))
                  for q in (market["buy"][source], market["sell"][HUB])]
        if any(t is None or fetched - t > rules["max_quote_age_seconds"] for t in stamps):
            continue
        if not opened <= stamps[1] < closed:
            continue
        yield _Product(pid, solver._product_name(pid), _round_tax(lot * (10000 + extra)), buy, sell * rate)


def delivery_curves(solver, suppliers, rate, floor, budget, *, cargo_capacity, book_policy,
                    book_waste_limit, book_limit_per_stop, negotiation_policy,
                    bargain_profile, raise_profile, prestige_by_city, unlocked_products,
                    allow_profitable_navigation, shared_candidates):
    curves = []
    zero = Fraction()
    for city in suppliers:
        check_solver_cancelled()
        # An empty return is movement only. It has no buy, sale, negotiation or book.
        travel = solver.fatigue_costs[HUB].get(city, 0)
        if travel > 0:
            empty = TradeEdgeOption(HUB, city, 0, False, False, travel, zero, zero, zero,
                                    (), (), (), cargo_capacity=cargo_capacity)
            curves.append(EdgeBookCurve.create(baseline=empty, candidates=(), capacity=cargo_capacity,
                                               policy=book_policy, threshold=zero))
        travel = solver.fatigue_costs[city].get(HUB, 0)
        if travel <= 0 or not cargo_capacity:
            continue
        goods = tuple(_products(solver, city, prestige_by_city[city], unlocked_products, rate))
        if not goods:
            continue
        for bargain, raising in _PROFILES[negotiation_policy]:
            table = _Quotes(goods, bargain_profile.outcomes if bargain else _NONE,
                            raise_profile.outcomes if raising else _NONE,
                            solver._tax_bps(city, prestige_by_city[city]),
                            solver._tax_bps(HUB, prestige_by_city[HUB]), rate)
            base = TradeEdgeOption(city, HUB, 0, bargain, raising, travel,
                                   bargain_profile.expected_fatigue if bargain else zero,
                                   raise_profile.expected_fatigue if raising else zero,
                                   zero, (), (), (), cargo_capacity=cargo_capacity)
            curve = table.curve(base, cargo_capacity, budget, book_limit_per_stop, floor,
                                book_policy == "fill", book_waste_limit)
            if curve:
                curves.append(curve)
    return curves
