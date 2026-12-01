"""Deadline pursuit with actual player quotas and strategy-specific route selection."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import time

import numpy as np

from packages.resonance_shared.deep_dive_run_strategy import ENCOUNTER_THEN_INSPIRATION, SCORE, SPEEDRUN

from ._deep_dive_native_solver import get_native_solver
from ._deep_dive_planner_rules import boss_move_mask, boss_outcomes, coord_dict, geometry, move_dict, rotation_dict


REALTIME_BUDGET_SEC = 0.350
_MAX_SEARCH_QUOTA = 12
_REWARD_BEAM_WIDTH = 16
_PROBABILITY_TOLERANCE = 1e-12


@dataclass(frozen=True)
class _PairGraph:
    ids: np.ndarray
    move: np.ndarray
    rotate: np.ndarray
    boss_move: np.ndarray
    boss_rotate: np.ndarray
    boss_degree: np.ndarray


@lru_cache(maxsize=12)
def _pair_graph(size: int, distance: int) -> _PairGraph:
    geo = geometry(size, move_distance=distance)
    slots = len(geo.moves)
    group = geo.symmetries[:, :slots]
    canonical = (group[:, :, None] * slots + group[:, None, :]).min(axis=0)
    mask = ~np.eye(slots, dtype=bool)
    pairs, inverse = np.unique(canonical[mask], return_inverse=True)
    player, boss = np.divmod(pairs, slots)
    rows = len(pairs)
    ids = np.full((slots, slots), rows, dtype=np.int32)
    ids[mask] = inverse
    move = geo.moves[player, :int(geo.counts.max())]
    index = np.arange(rows)[:, None]
    rotation_column = np.arange(4)

    def rotation_edges(actor):
        permutations = geo.rotations[geo.actor_rotations[actor]]
        return ids[permutations[index, rotation_column, player[:, None]],
                   permutations[index, rotation_column, boss[:, None]]]

    move_edges = ids[move, boss[:, None]]
    move_edges[move < 0] = rows + 1
    relative_moves = geo.boss_moves[boss]

    legal = boss_move_mask(player, relative_moves)
    boss_move_edges = ids[player[:, None], relative_moves]
    boss_move_edges[~legal] = rows + 1
    return _PairGraph(ids, move_edges, rotation_edges(player), boss_move_edges, rotation_edges(boss),
                      legal.sum(axis=1))


def _average_enemy_actions(graph, values, enemy):
    rows = len(graph.move)
    for enabled, edges, divisor in ((enemy[1], graph.boss_rotate, 4),
                                    (enemy[0], graph.boss_move, graph.boss_degree)):
        if enabled:
            values[:rows] = values[edges].sum(axis=1) / divisor


def _player_values(graph, continuation, moves, rotations, enemy, native, checkpoint):
    rows, columns = graph.move.shape
    values = np.empty((moves + 1, rotations + 1, rows + 2))
    values[0, 0] = continuation
    _average_enemy_actions(graph, values[0, 0], enemy)
    checkpoint()
    if native:
        native.player_quota_values(graph.move.ctypes.data, graph.rotate.ctypes.data, rows, columns,
                                   moves, rotations, values.ctypes.data)
    else:
        values[..., rows:] = (1., 0.)
        for m in range(moves + 1):
            for r in range(rotations + 1):
                if not (m or r):
                    continue
                checkpoint()
                output = values[m, r, :rows]
                output[:] = values[m - 1, r, graph.move].max(axis=1) if m else 0.
                if r:
                    np.maximum(output, values[m, r - 1, graph.rotate].max(axis=1), out=output)
    checkpoint()
    return values


def _timing_values(graph, continuation, continuation_timing, probabilities, enemy, direction, checkpoint):
    """Signed additional rounds on successful branches among probability-optimal actions."""
    rows = len(graph.move)
    timings = np.zeros_like(probabilities)
    # A surviving pair advances one round. An encounter this round has offset
    # zero, even if the enemy initiates it after the player spends all quotas.
    timings[0, 0, :rows] = continuation_timing[:rows] + direction * continuation[:rows]
    _average_enemy_actions(graph, timings[0, 0], enemy)
    for m in range(len(timings)):
        checkpoint()
        for r in range(timings.shape[1]):
            if not (m or r):
                continue
            threshold = probabilities[m, r, :rows, None] - _PROBABILITY_TOLERANCE
            output = timings[m, r, :rows]
            output.fill(-np.inf)
            if m:
                eligible = probabilities[m - 1, r, graph.move] >= threshold
                output[:] = np.max(timings[m - 1, r, graph.move], axis=1,
                                   where=eligible, initial=-np.inf)
            if r:
                eligible = probabilities[m, r - 1, graph.rotate] >= threshold
                np.maximum(output, np.max(timings[m, r - 1, graph.rotate], axis=1,
                                          where=eligible, initial=-np.inf), out=output)
    return timings


def _direct_contact_steps(graph, moves, rotations, checkpoint):
    """Minimum remaining primitives for a player-initiated contact this round."""
    rows = len(graph.move)
    steps = np.full((moves + 1, rotations + 1, rows + 2), moves + rotations + 1, dtype=np.int16)
    steps[..., rows] = 0
    for m in range(moves + 1):
        checkpoint()
        for r in range(rotations + 1):
            output = steps[m, r, :rows]
            if m:
                np.minimum(output, steps[m - 1, r, graph.move].min(axis=1) + 1, out=output)
            if r:
                np.minimum(output, steps[m, r - 1, graph.rotate].min(axis=1) + 1, out=output)
    return steps


@dataclass(frozen=True)
class _Route:
    player: int
    boss: int
    free: tuple[int, ...]
    moves: int
    rotations: int
    sequence: tuple[tuple[str, int, int], ...] = ()


def _select_route(start, graph, values, geo, future_geo, finish_by, checkpoint, *,
                  strategy, timings, direct_steps):
    """Reconstruct probability-optimal prefixes for the selected strategy."""
    @lru_cache(maxsize=None)
    def reachable_slots(player, current):
        model = geo if current else future_geo
        return frozenset(model.moves[player, :model.counts[player]])

    frontier = [start]
    for _ in range(start.moves + start.rotations):
        ranked = {}
        for route in frontier:
            checkpoint()
            if time.perf_counter() >= finish_by and route.sequence:
                return frontier[0]
            p, b, free, m, r, sequence = (route.player, route.boss, route.free,
                                          route.moves, route.rotations, route.sequence)
            pair_id = graph.ids[p, b]
            desired = values[m, r, pair_id]

            def eligible(next_moves, next_rotations, next_player, next_boss):
                slot = next_moves, next_rotations, graph.ids[next_player, next_boss]
                return (values[slot] >= desired - _PROBABILITY_TOLERANCE
                        and (timings is None
                             or timings[slot] >= timings[m, r, pair_id] - _PROBABILITY_TOLERANCE))

            candidates = []
            if p == b or not (m or r):
                candidates.append(route)
            else:
                if m:
                    for target in geo.moves[p, :geo.counts[p]]:
                        target = int(target)
                        if eligible(m - 1, r, target, b):
                            remaining = tuple(slot for slot in free if slot != target)
                            candidates.append(_Route(target, b, remaining, m - 1, r,
                                                     (*sequence, ("move", p, target))))
                if r:
                    for rotation in geo.actor_rotations[p]:
                        rotation = int(rotation)
                        perm = geo.rotations[rotation]
                        new_p, new_b = int(perm[p]), int(perm[b])
                        if eligible(m, r - 1, new_p, new_b):
                            remaining = tuple(sorted(int(perm[slot]) for slot in free))
                            candidates.append(_Route(new_p, new_b, remaining, m, r - 1,
                                                     (*sequence, ("rotate", p, rotation))))
            for candidate in candidates:
                cp, cb, items = candidate.player, candidate.boss, candidate.free
                key = (cp, cb, items, candidate.moves, candidate.rotations)
                if key not in ranked:
                    length = len(candidate.sequence)
                    if strategy == ENCOUNTER_THEN_INSPIRATION:
                        reachable = cp != cb and not reachable_slots(cp, bool(candidate.moves)).isdisjoint(items)
                        rank = (-len(items), cp == cb, reachable, -length)
                    elif direct_steps is not None:
                        distance = int(direct_steps[candidate.moves, candidate.rotations, graph.ids[cp, cb]])
                        rank = (-(length + distance), cp == cb)
                    else:
                        rank = (-length,)
                    ranked[key] = rank, candidate
        if not ranked:
            break
        frontier = [candidate for _, candidate in sorted(ranked.values(), key=lambda item: item[0], reverse=True)
                    [:_REWARD_BEAM_WIDTH]]
    return frontier[0]


def solve_realtime(player, boss, inspirations, rounds, moves, rotations, collected, *,
                   strategy=ENCOUNTER_THEN_INSPIRATION, size, move_distance, future_distance,
                   future_quotas, enemy_quotas, finish_by, checkpoint):
    graph = _pair_graph(size, move_distance)
    future = _pair_graph(size, future_distance)
    native = get_native_solver()
    search_moves, search_rotations = min(moves, _MAX_SEARCH_QUOTA), min(rotations, _MAX_SEARCH_QUOTA)
    search_future = tuple(min(count, _MAX_SEARCH_QUOTA) for count in future_quotas)
    rows = len(graph.move)
    continuation = np.zeros(rows + 2)
    continuation[rows] = 1.
    timing_direction = {SCORE: 1., SPEEDRUN: -1.}.get(strategy)
    continuation_timing = np.zeros_like(continuation)
    completed = 0
    # Reserve time for solving and reconstructing the current decision. An
    # interrupted horizon reports the probability only for the completed depth.
    search_limit = finish_by - (0.040 if max(search_moves, search_rotations) > 2 else 0.020)
    for _ in range(rounds - 1):
        if time.perf_counter() >= search_limit:
            break
        future_values = _player_values(future, continuation, *search_future, (1, 1), native, checkpoint)
        next_probability = future_values[search_future]
        if timing_direction is not None:
            next_timing = _timing_values(future, continuation, continuation_timing, future_values,
                                         (1, 1), timing_direction, checkpoint)[search_future]
            if (strategy == SPEEDRUN and np.array_equal(continuation, next_probability)
                    and np.array_equal(continuation_timing, next_timing)):
                completed = rounds - 1
                break
            continuation_timing = next_timing
        continuation = next_probability
        completed += 1
        if continuation[:rows].min() >= 1.:
            if timing_direction is None:
                completed = rounds - 1
                break
            if strategy == SCORE and completed >= 2 and continuation_timing[:rows].min() >= completed - 1:
                # If every pair can avoid contact now and guarantee contact in
                # the last round, any extra round can repeat a safe first turn.
                continuation_timing[:rows] += rounds - 1 - completed
                completed = rounds - 1
                break
    values = _player_values(graph, continuation, search_moves, search_rotations, enemy_quotas, native, checkpoint)
    pair = search_moves, search_rotations, graph.ids[player, boss]
    probability = float(values[pair])
    objective = "max_deadline_encounter_probability_then_current_turn_inspiration"
    metrics = dict(deadline_encounter_probability=probability)
    timings = direct_steps = None
    if timing_direction is not None:
        timings = _timing_values(graph, continuation, continuation_timing, values,
                                 enemy_quotas, timing_direction, checkpoint)
        objective = ("max_deadline_encounter_probability_then_latest_encounter" if strategy == SCORE
                     else "max_deadline_encounter_probability_then_earliest_encounter")
        metrics["expected_encounter_turns_given_deadline"] = (
            1. + float(timings[pair]) / (timing_direction * probability) if probability else None)
        if strategy == SPEEDRUN and probability == 1. and timings[pair] == 0.:
            direct_steps = _direct_contact_steps(graph, search_moves, search_rotations, checkpoint)
    route = _select_route(_Route(player, boss, inspirations, search_moves, search_rotations), graph, values,
                          geometry(size, move_distance=move_distance), geometry(size, move_distance=future_distance),
                          finish_by, checkpoint, strategy=strategy, timings=timings, direct_steps=direct_steps)
    sequence = [move_dict(origin, target, cube_size=size) if kind == "move"
                else rotation_dict(target, origin, cube_size=size) for kind, origin, target in route.sequence]
    terminal = route.player == route.boss
    gain = len(inspirations) - len(route.free)
    branches = []
    if not terminal and not (route.moves or route.rotations) and (moves, rotations) == (search_moves, search_rotations):
        geo = geometry(size)
        for outcome in boss_outcomes(route.player, route.boss, cube_size=size,
                                     moves=enemy_quotas[0], rotations=enemy_quotas[1]):
            survivors = [slot for slot in route.free if slot != outcome.eat_original_slot]
            if outcome.rotation_id is not None:
                survivors = sorted(int(geo.rotations[outcome.rotation_id, slot]) for slot in survivors)
            branches.append(dict(probability=outcome.probability, encounter=outcome.terminal,
                                 boss_actions=list(outcome.sequence),
                                 player_cell=coord_dict(outcome.final_player, size),
                                 boss_cell=coord_dict(outcome.final_boss, size),
                                 inspiration_cells=[coord_dict(slot, size) for slot in survivors],
                                 newly_consumed_inspirations=len(route.free) - len(survivors),
                                 collected_count=collected + gain, remaining_rounds=rounds - 1,
                                 continuation_deadline_probability=float(
                                     continuation[future.ids[outcome.final_player, outcome.final_boss]])))
    return dict(status="solved", success=True, next_action=sequence[0], player_turn_actions=sequence,
                player_turn_terminal=terminal, planned_player_pickup_count=gain, boss_branches=branches,
                inspiration_after_player_turn=[coord_dict(slot, size) for slot in route.free],
                objective=objective, metrics=metrics,
                solver=dict(method="player_quota_dynamic_programming_with_current_turn_reward_search",
                            backend=("native+numpy" if native and timings is not None
                                     else "native" if native else "numpy"), state_count=rows,
                            completed_horizon=completed + 1, requested_horizon=rounds,
                            turn_actions_complete=terminal or (not (route.moves or route.rotations) and
                                                               (moves, rotations) == (search_moves, search_rotations)),
                            future_player_quotas=list(future_quotas), searched_player_quotas=[search_moves, search_rotations],
                            quota_search_truncated=search_future != future_quotas or
                            (moves, rotations) != (search_moves, search_rotations),
                            enemy_quotas=list(enemy_quotas), reward_lookahead_turns=int(timings is None)))
