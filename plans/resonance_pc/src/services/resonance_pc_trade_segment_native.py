"""C ABI for exact rolling freight search. Scores and fatigue have separate integer lattices."""

from __future__ import annotations

from array import array
import ctypes
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from itertools import chain
from math import gcd, lcm
from pathlib import Path
import sys

from .resonance_pc_trade_solver_common import SolverProgress, check_solver_cancelled


@dataclass(frozen=True, slots=True)
class NativeEdge:
    formation: int
    source: int
    destination: int
    fatigue: Fraction
    profit: Fraction
    books: int
    negotiations: int
    signature_rank: int
    has_buys: bool = True


@dataclass(frozen=True, slots=True)
class NativeOffer:
    formation: int
    source: int
    destination: int
    spent: int
    used: int
    revenue: Fraction


@dataclass(frozen=True, slots=True)
class NativeResult:
    """An unproven preview reports its feasible route income as a lower bound.

    peak_pending_labels is the maximum number of labels held for processing,
    including the start label when search runs. Native includes discarded heap
    entries until they are popped. Portable includes unprocessed labels in the
    active fatigue layer and subtracts entries when same-fatigue dominance
    removes them from a queued layer.
    """

    steps: tuple[tuple[int, int], ...]
    maximum_profit: Fraction
    expanded: int
    backend: str
    suffix_optimal: bool = True
    peak_pending_labels: int = 0


_DLL = Path(__file__).resolve().parents[2] / "assets/freight_solver/aura_freight_solver.dll"
_I64 = ctypes.c_int64
_U32 = ctypes.c_uint32
_P64 = ctypes.POINTER(_I64)
_P32 = ctypes.POINTER(_U32)
_Row = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int32, ctypes.c_int32, _P64)
_Progress = ctypes.CFUNCTYPE(ctypes.c_int, _I64)
_Result = ctypes.CFUNCTYPE(ctypes.c_int, _I64, _P64)
_I64_MAX = (1 << 63) - 1
_I32_MAX = (1 << 31) - 1


class _NativeRange(ArithmeticError):
    """Legal graph with resource counters larger than the C ABI permits."""


@lru_cache(maxsize=1)
def _library():
    lib = ctypes.CDLL(str(_DLL))
    lib.aura_freight_abi.argtypes = []
    lib.aura_freight_abi.restype = ctypes.c_int
    if lib.aura_freight_abi() not in (3, 4):
        raise RuntimeError("Unsupported Aura freight solver DLL ABI")
    lib.aura_freight_solve.argtypes = [
        _P64, _P64, _P64, _P32, _P64, _P64, _Row, _Progress, _Result, _P32, _P64, _P64, _P64,
    ]
    lib.aura_freight_solve.restype = ctypes.c_int
    return lib


def _longs(values):
    try:
        data = array("q", values)
    except OverflowError as exc:
        raise _NativeRange("integer outside native counter range") from exc
    return (_I64 * len(data)).from_buffer(data)


def _check_indices(graph):
    cities = range(graph["city_count"])
    forms = range(graph["formation_count"])
    if graph["start_city"] not in cities or graph["start_formation"] not in forms:
        raise ValueError("invalid segment start city or formation")
    if len(graph["transitions"]) != len(forms):
        raise ValueError("missing formation transition rows")
    fixed = graph["fixed_route"]
    if fixed and (len(fixed) < 2 or graph["fixed_offset"] not in range(len(fixed))
                  or fixed[graph["fixed_offset"]] != graph["start_city"]):
        raise ValueError("fixed route does not start at the supplied position")
    for city in chain(graph["required_ends"] or (), graph["required_arrivals"] or (),
                      graph["recycling_cities"] or (), fixed or ()):
        if city not in cities:
            raise ValueError("route constraint refers to an unknown city")
    if any(value is not None and value < 0 for value in (graph["book_budget"], graph["negotiation_budget"])):
        raise ValueError("negative segment planning resource budget")
    if any(count < 0 for count in (graph["required_arrivals"] or {}).values()):
        raise ValueError("invalid remaining arrival count")
    for i, item in enumerate(chain(graph["edges"], graph["offers"])):
        if i % 4096 == 0:
            check_solver_cancelled()
        if item.source not in cities or item.destination not in cities or item.formation not in forms:
            raise ValueError("freight graph refers to an unknown city or formation")
    if any(edge.books < 0 or edge.negotiations < 0 for edge in graph["edges"]):
        raise ValueError("freight resource costs must be nonnegative")
    if any(offer.used <= 0 or offer.spent < 0 for offer in graph["offers"]):
        raise ValueError("passenger offers require a positive debit and nonnegative prior spend")


def _native_search(graph, first_segment_only):
    edges, offers = graph["edges"], graph["offers"]
    cities, formations = graph["city_count"], graph["formation_count"]
    fixed = graph["fixed_route"] or ()
    if max(cities, formations, len(edges), len(offers), len(fixed)) > _I32_MAX:
        raise _NativeRange("graph outside native index range")
    cost_unit = lcm(*(edge.fatigue.denominator for edge in edges))
    costs = [int(edge.fatigue * cost_unit) for edge in edges]
    if min(costs) <= 0:
        raise ValueError("segment travel requires positive fatigue")
    divisor = gcd(*costs)
    costs = [cost // divisor for cost in costs]
    budget = int(graph["fatigue_budget"] * cost_unit) // divisor
    legs = budget // min(costs)
    if not legs:
        return NativeResult((), Fraction(0), 0, "segmented_native")
    max_resource = max(1, max(edge.books for edge in edges), max(edge.negotiations for edge in edges),
                       max((offer.used for offer in offers), default=0))
    if legs * max_resource > _I64_MAX or any(offer.spent + offer.used > _I64_MAX for offer in offers):
        raise _NativeRange("cumulative resource outside native counter range")
    price_unit = lcm(*(edge.profit.denominator for edge in edges),
                     *(offer.revenue.denominator for offer in offers))
    profits = [int(edge.profit * price_unit) for edge in edges]
    fares = [int(offer.revenue * price_unit) for offer in offers]
    unit = min(min(costs), max(1, (budget + 511) // 512))
    buckets = budget // unit
    if buckets > 4096:
        buckets = 0
    freight_bound = max(0, max(profits)) * legs
    # Bounds include simultaneous frontier score, relaxed freight and all
    # instantaneous fare offers. Rounded-down bucket costs can admit up to
    # twice as many movements as the exact fatigue budget.
    earnings = legs * (max(map(abs, profits)) + max(map(abs, fares), default=0))
    magnitude = max(budget + max(costs), earnings + 2 * freight_bound + sum(map(abs, fares)))
    width = max(2, ((4 * magnitude + 1).bit_length() + 32) // 32)
    # ABI 4 uses config slot 10 for the final freight leg. ABI 3 must receive zero.
    values = chain((budget, 0, unit, freight_bound),
                   chain.from_iterable(zip(costs, profits)), fares)
    blob = bytearray().join(value.to_bytes(width * 4, "little", signed=True) for value in values)
    numbers = (_U32 * (len(blob) // 4)).from_buffer(blob)
    required = graph["required_arrivals"] or {}
    ends = graph["required_ends"]
    recyclers = frozenset(graph["recycling_cities"] or ())
    config = _longs((
        cities, formations, graph["start_city"], graph["start_formation"], len(edges), len(offers),
        len(fixed), graph["fixed_offset"],
        graph["book_budget"] if graph["book_budget"] is not None else -1,
        graph["negotiation_budget"] if graph["negotiation_budget"] is not None else -1,
        int(graph["require_profitable_finish"] and _library().aura_freight_abi() >= 4), 0,
        int(graph["recycling_cities"] is not None), width, buckets,
        int(first_segment_only and not fixed),
    ))
    edge_rows = _longs(chain.from_iterable(
        (e.formation, e.source, e.destination, e.books, e.negotiations, e.signature_rank, int(e.has_buys),
         min(buckets + 1, cost // unit) if buckets else 0) for e, cost in zip(edges, costs)))
    offer_rows = _longs(chain.from_iterable(
        (o.formation, o.source, o.destination, o.spent, o.used) for o in offers))
    city_rows = _longs(chain.from_iterable(
        (int(ends is None or city in ends), required.get(city, 0), int(city in recyclers))
        for city in range(cities)))
    path = ()
    failures = []
    progress = SolverProgress(backend="segmented_native", total=1)

    @_Row
    def load_row(source, initial, output):
        try:
            check_solver_cancelled()
            row = graph["initial_transitions"] if initial else None
            if row is None:
                row = graph["transitions"][source]
            if len(row) != formations:
                raise ValueError("formation transition row has the wrong length")
            for index, cost in enumerate(row):
                if cost < -1:
                    raise ValueError("formation transition must be unreachable or a nonnegative swap count")
                if cost * legs > _I64_MAX:
                    raise _NativeRange("cumulative swap count outside native range")
                output[index] = cost
            return 0
        except BaseException as exc:
            failures.append(exc)
            return 1

    @_Progress
    def checkpoint(expanded):
        try:
            check_solver_cancelled()
            progress.emit(0, expanded_labels=expanded)
            return 0
        except BaseException as exc:
            failures.append(exc)
            return 1

    @_Result
    def receive(length, steps):
        nonlocal path
        try:
            if not 0 <= length <= legs:
                raise RuntimeError("native freight solver returned an invalid path length")
            path = tuple((steps[i * 2], steps[i * 2 + 1]) for i in range(length))
            if any(not 0 <= edge < len(edges) or not -1 <= offer < len(offers) for edge, offer in path):
                raise RuntimeError("native freight solver returned an unknown edge or boarding")
            return 0
        except BaseException as exc:
            failures.append(exc)
            return 1

    maximum = (_U32 * width)()
    expanded = _I64()
    suffix_optimal = _I64()
    peak_pending_labels = _I64()
    status = _library().aura_freight_solve(
        config, edge_rows, offer_rows, numbers, city_rows, _longs(fixed), load_row,
        checkpoint, receive, maximum, ctypes.byref(expanded), ctypes.byref(suffix_optimal),
        ctypes.byref(peak_pending_labels),
    )
    if failures:
        raise failures[0]
    if status == 3:
        raise MemoryError("native freight solver ran out of memory")
    if status:
        raise RuntimeError(f"native freight solver failed with status {status}")
    check_solver_cancelled()
    progress.emit(1, force=True, expanded_labels=expanded.value)
    profit = int.from_bytes(bytes(maximum), "little", signed=True)
    return NativeResult(path, Fraction(profit, price_unit), expanded.value, "segmented_native",
                        bool(suffix_optimal.value), peak_pending_labels=peak_pending_labels.value)


def solve_segment_graph(*, city_count, formation_count, start_city, start_formation, fatigue_budget,
                        edges, offers, transitions, required_ends=None, required_arrivals=None,
                        book_budget=None, negotiation_budget=None, fixed_route=None, fixed_offset=0,
                        recycling_cities=None, initial_transitions=None, first_segment_only=False,
                        require_profitable_finish=False):
    """Solve a finite graph and return original edge/boarding indices in execution order."""
    graph = dict(city_count=city_count, formation_count=formation_count, start_city=start_city,
                 start_formation=start_formation, fatigue_budget=Fraction(fatigue_budget),
                 edges=edges, offers=offers, transitions=transitions,
                 required_ends=None if required_ends is None else frozenset(required_ends),
                 required_arrivals=required_arrivals, book_budget=book_budget,
                 negotiation_budget=negotiation_budget,
                 fixed_route=fixed_route, fixed_offset=fixed_offset,
                 recycling_cities=None if recycling_cities is None else frozenset(recycling_cities),
                 initial_transitions=initial_transitions, require_profitable_finish=require_profitable_finish)
    check_solver_cancelled()
    native = sys.platform == "win32" and _DLL.is_file()
    if not edges or fatigue_budget <= 0 or graph["required_ends"] == set() or graph["recycling_cities"] == set():
        return NativeResult((), Fraction(0), 0, "segmented_native" if native else "segmented_portable")
    if fixed_route and fixed_route[0] == fixed_route[-1] and fixed_offset == len(fixed_route) - 1:
        graph["fixed_offset"] = 0
    _check_indices(graph)
    if native:
        try:
            result = _native_search(graph, first_segment_only)
            # Older DLLs can propose a final reposition. Search again with the
            # constraint so that its fatigue is available for profitable trades.
            if not require_profitable_finish or not result.steps or edges[result.steps[-1][0]].profit > 0:
                return result
        except _NativeRange:
            pass
    from ._trade_segment_portable import solve_portable
    steps, maximum, expanded, peak_pending_labels = solve_portable(**graph)
    return NativeResult(steps, maximum, expanded, "segmented_portable",
                        peak_pending_labels=peak_pending_labels)
