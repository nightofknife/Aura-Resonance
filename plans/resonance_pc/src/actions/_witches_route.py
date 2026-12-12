"""Plan over the Witches2 map, then use only the next live, clickable grid."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

# ParkMapFactory 60600003. Keys here are map events, not their dialog IDs.
_COMMON = {88800449, 88800433, 88800495, 88800527, 88800480, 88800431, 88800529, 88800461}
_CHAIN, _TIMED, _GATE, _BOSS = 88800496, 88800459, 88800494, 88800531
_ENERGY = {**dict.fromkeys(_COMMON, 10), 88800480: 20, _TIMED: 20, _CHAIN: 60, _GATE: 20}
_TRACKER = {88800452, 88800507}
_BINDING = {88800448, 88800521}
_TREASURE, _BOOK, _NPC, _UPGRADE = 88800530, 88800453, 88800504, 88800458
_LANTERN, _OLD_LANTERN, _CAULDRON, _TEA = 88800534, 88800499, 88800409, 88800413
_FLAME = _TRACKER | _BINDING | {_TEA, _CAULDRON, _GATE, _TIMED, _CHAIN}
_SHOP = {88800404, 88800432, 88800475}
_FINAL = 20
_CATEGORIES = {
    **dict.fromkeys(_COMMON, "common"), **dict.fromkeys(_TRACKER, "tracker"),
    **dict.fromkeys(_BINDING, "upgrade"), **dict.fromkeys(_SHOP, "shop"),
    _TEA: "tea", _CHAIN: "chain", _TIMED: "timed", _TREASURE: "treasure", _NPC: "npc",
    _UPGRADE: "upgrade", _BOOK: "book", _LANTERN: "lantern", _OLD_LANTERN: "broken_lantern",
    _CAULDRON: "cauldron", _GATE: "gate", _BOSS: "boss", 0: "start",
}
_NAMES = {0: "起点", _GATE: "迷津之门", _BOSS: "最终首领", _TEA: "喷泉茶歇",
          88800448: "树屋", 88800521: "食堂", 88800452: "广场", 88800507: "学生中心",
          88800431: "交易品怪", 88800529: "交易品怪", 88800461: "交易品怪",
          88800404: "歌德商店", 88800432: "歌德商店", 88800475: "伽罗尔商店"}


def describe_cell(cell, catalog):
    grid, event, _, _, floor, order = cell[:6]
    key = _CATEGORIES.get(event, "unknown")
    name = _NAMES.get(event) or catalog["routes"].get(key, {}).get("name", "未知事件")
    return dict(grid_id=grid, event_id=event, floor=floor, order=order,
                category=key, name=name, cost=_ENERGY.get(event, 0))


@dataclass(frozen=True)
class Route:
    move: dict | None = None
    arm_lantern: bool = False
    energy: int = 0
    convoy_grid: int | None = None
    path: tuple[int, ...] = ()
    options: tuple[dict, ...] = ()


def _convoy(snapshot):
    """Predict only rounds covered by the client's active tracking item."""
    route = snapshot.get("route_ids") or []
    head = snapshot.get("float_loc")
    direction = snapshot.get("direction")
    if head not in route or direction is None:
        return {}
    sign = -1 if direction < 0 else 1
    start = route.index(head)
    return {step: {route[(start + sign * (2 * step - offset)) % len(route)] for offset in range(3)}
            for step in range(min(5, snapshot.get("inquiry_rounds", 0)) + 1)}


def _edges(cell, layout):
    targets = list(cell[6])
    if cell[1] == _LANTERN and len(cell) > 7:
        targets.extend(cell[7])
    return tuple(i for i in dict.fromkeys(targets) if i in layout and layout[i][4] == cell[4] + 1)


def _reachable(s, layout):
    """Layers reachable without consuming an extra item, including free lantern events."""
    layer = {row["id"] for row in s["rows"] if row["action"] == "move" and row["id"] in layout}
    while layer:
        yield layer
        layer = {n for i in layer for n in _edges(layout[i], layout)}


def useful_item(s, bag, layout, convoy_path, caught):
    available = {i for i in bag["available"] if s["bag"].get(str(i), 0) > 0}
    deficit = (_FINAL - s["floor"]) * 5 - s["stamina"]
    if deficit > 0:
        for item in ((11401263, 11401265) if deficit > 20 else (11401265, 11401263)):
            if item in available:
                return item
    if 11401257 in available:
        return 11401257  # A book can change both packing and the preferred next event.
    if bag.get("best_conversion") in available:
        return bag["best_conversion"]
    layers = list(_reachable(s, layout))
    targets = bag.get("inquiry_targets") or {}
    for layer in layers:
        for item in sorted(available):
            if targets.get(str(item)) in layer:
                return item
    if caught or s.get("inquiry_rounds") or not convoy_path:
        return None
    # Before tracking, only the fixed circuit is public. Save the short item
    # for a window with many reachable intersections, not the first possible turn.
    hits = [len(layer & convoy_path) for layer in layers]
    for item, rounds in ((11401255, 5), (11401270, 3)):
        if item in available:
            now = sum(hits[:rounds])
            later = max((sum(hits[i:i + rounds]) for i in range(1, len(hits))), default=0)
            if now and (now >= later or now >= rounds and now * 4 >= later * 3):
                return item
    return None


def _value(event, books, pages, flames, short, gain):
    flame = 10 if flames < 4 else 1
    if gain is not None:
        flame = (4 if flames < 4 else 0) + min(14, gain / 6)
    if event in _COMMON:
        return (5 if books < 4 else 1 if books < 8 else -2) - _ENERGY[event] / 4
    if event in {_TIMED, _CHAIN}:
        return flame - _ENERGY[event] / 2
    if event in _TRACKER:
        return 6 + flame
    if event in _BINDING or event == _UPGRADE:
        return (7 if books and pages >= 50 else 0) + (flame if event in _BINDING else 0)
    if event == _TEA:
        return 10 + flame
    if event == _CAULDRON:
        return (10 if flames < 4 and pages >= 50 else 1) + flame
    if event == _LANTERN:
        return 18 if short else 9
    if event == _NPC:
        return 15  # Token and at least 50 pages across the six NPC branches.
    if event == _BOOK:
        return 10 if books < 8 else 5
    if event == _TREASURE:
        return 6
    if event in _SHOP or event == _OLD_LANTERN:
        return 0  # Decline purchases and random relocation.
    return 0 if event in {_GATE, _BOSS} else -20


def plan_move(s, layout, convoy_taken, route_priority=()):
    """Budget the whole remaining route, including the mandatory 20-energy gate.

    An inventory lantern exposes a hypothetical alternative. Never return its
    synthetic row for dispatch. After arming, re-read the actual UI triggers.
    """
    floor = s["floor"]

    def eligible(r):
        return (r["id"] in layout and r["floor"] == floor + 1
                and layout[r["id"]][4] == r["floor"])

    moves = {r["id"]: r for r in s["rows"] if r["action"] == "move" and eligible(r)}
    bag = next((r for r in s["rows"] if r["action"] == "open_bag"), {})
    can_arm = not s.get("lantern") and 11401258 in bag.get("available", ())
    candidates = dict(moves)
    if can_arm:
        for row in s.get("extra_moves", ()):
            if eligible(row):
                candidates.setdefault(row["id"], row)
    if not candidates:
        return Route(arm_lantern=can_arm and s["stamina"] < 5)

    convoy = {} if convoy_taken else _convoy(s)
    # One free move covers five action points. Avoid assigning the entire
    # shortage bonus to every future lantern after the deficit is covered.
    shortage = max(0, _FINAL - floor - s["stamina"] // 5)
    seals = s.get("known_seals") or {}
    gains = s.get("seal_gains") or {}
    edges = {i: _edges(cell, layout) for i, cell in layout.items()}
    events = {i: cell[1] for i, cell in layout.items()}
    events.update({i: r["event_id"] for i, r in candidates.items()})
    ranks = {key: rank for rank, key in enumerate(route_priority, 1)}
    # Preferences are bonuses on the same energy-feasible graph. Do not
    # optimistically count a convoy unless the active tracker predicts a hit.
    bonuses = {key: 12 + 32 * (1 - (rank - 1) / len(ranks)) for key, rank in ranks.items()}

    @lru_cache(maxsize=None)
    def bounds(i):
        if layout[i][4] == _FINAL and events[i] == _BOSS:
            return 0, 0
        cost = _ENERGY.get(events[i], 0)
        onward = [bounds(j) for j in edges[i]]
        return (cost + min((low for low, _ in onward), default=float("inf")),
                cost + max((high for _, high in onward), default=0))

    least = min(bounds(i)[0] for i in candidates)
    if least == float("inf"):
        return Route()
    # Below the minimum, follow the cheapest route. An owned fastpass or
    # natural recovery may help, but neither is counted as guaranteed energy.
    budget = max(least, s.get("energy", 0))

    @lru_cache(maxsize=None)
    def score(i, energy, books, pages, flames, caught, item_move, missing):
        event = events[i]
        # Using a bag lantern advances the player without advancing the convoy.
        step = layout[i][4] - floor - item_move
        hit = not caught and i in convoy.get(step, ())
        known = seals.get(str(i))
        gain = gains.get(str(known)) if known and flames == len(s["seals"]) else None
        value = _value(event, books, pages, flames, missing > 0, gain) + (32 if hit else 0)
        value += bonuses.get(_CATEGORIES.get(event), 0)
        if hit:
            value += bonuses.get("convoy", 0)
        if event == _LANTERN and missing:
            missing -= 1
        energy -= _ENERGY.get(event, 0)
        books = min(8, books + int(event in _COMMON or event == _BOOK))
        pages += (30 if event in _COMMON else 50 if event == _NPC else 0) + 100 * hit
        if (event in _BINDING or event == _UPGRADE) and books and pages >= 50:
            pages -= 50
        pages = min(150, pages)
        flames = min(4, flames + int(hit) + int(event in _FLAME))
        # Above the maximum remaining cost all energy balances are equivalent.
        future = [score(j, min(energy, bounds(j)[1]), books, pages, flames, caught or hit, item_move, missing)
                  for j in edges[i] if bounds(j)[0] <= energy]
        tail, cost, intercept, path = max(future, key=lambda r: (r[0], -r[1]), default=(0, 0, None, ()))
        return value + 0.92 * tail, cost + _ENERGY.get(event, 0), i if hit else intercept, (i, *path)

    def priority(i):
        value, cost, _, _ = plans[i]
        return (value - (2 if i not in moves else 0), -cost,
                -abs(candidates[i]["order"] - s.get("order", 0)), -i)

    plans = {}
    for i in candidates:
        low, high = bounds(i)
        if low <= budget:
            item_move = bool(s.get("lantern_item_id")) or i not in moves
            free_move = item_move or bool(s.get("lantern"))
            plans[i] = score(i, min(budget, high), len(s["book_ids"]), s.get("coin", 0),
                             len(s["seals"]), convoy_taken, item_move, max(0, shortage - free_move))
    best = max(plans, key=priority)
    _, cost, intercept, path = plans[best]
    arm = can_arm and (best not in moves or shortage > 0 and not intercept)
    options = []
    for i, row in sorted(candidates.items(), key=lambda entry: entry[1]["order"]):
        minimum = bounds(i)[0]
        rank = ranks.get(_CATEGORIES.get(events[i]))
        hit = i in plans and plans[i][2] == i
        if hit and "convoy" in ranks:
            rank = min(rank or ranks["convoy"], ranks["convoy"])
        options.append(dict(grid_id=i, event_id=row["event_id"], order=row["order"], selected=i == best,
                            rank=rank, extra=i not in moves, intercept=hit, reachable=i in plans,
                            score=round(priority(i)[0], 2) if i in plans else None,
                            energy=plans[i][1] if i in plans else None if minimum == float("inf") else minimum))
    return Route(None if arm else moves[best], arm, cost, intercept, path, tuple(options))
