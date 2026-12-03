"""Bounded desktop views of adopted planner observations and action receipts."""
import math
import re

from ._deep_dive_planner_rules import SUPPORTED_CUBE_SIZES, cell_to_slot, coord_dict, geometry, rotation_dict


def progress_reason(value):
    text = str(value or '')
    if re.search(r"(?:[A-Za-z]:[\\/]|\\\\|(?:^|[\s\x22\x27])/(?:[^/\s]+/)+)", text):
        return 'diagnostic_path_omitted'
    return text[:240]


def position(value, size):
    if value is None:
        return None
    slot = value if type(value) is int else cell_to_slot(value, cube_size=size)
    return coord_dict(slot, cube_size=size)


def remember_board(state):
    previous = state.get('desktop_board')
    if (isinstance(previous, dict) and previous.get('revision') == state.get('map_revision')
            and all(previous.get(k) == state.get(k) for k in ('plane_epoch', 'scan_epoch'))):
        state.pop('desktop_board')
    layout = state.get('layout') or {}
    if not isinstance(layout, dict):
        return
    size = layout.get('size', 3)
    observed = layout.get('cells')
    if (type(size) is not int or size not in SUPPORTED_CUBE_SIZES or layout.get('prediction_only')
            or not isinstance(observed, list) or len(observed) != 6 * size ** 2):
        return
    cells = []
    try:
        for cell in observed:
            if not isinstance(cell, dict):
                return
            cells.append({**position(cell, size), **{k: cell[k] for k in ('node_kind', 'node_status', 'occupant')
                                                     if isinstance(cell.get(k), str)}})
        player = position(layout.get('player_cell'), size)
        boss = position(layout.get('singularity_cell'), size)
        items = [position(cell, size) for cell in layout.get('inspiration_cells') or ()]
        if any(cell is None for cell in items):
            return
    except (KeyError, ValueError, TypeError, IndexError):
        # Older partial scans can lack a coordinate even when their face count is complete.
        return
    cells.sort(key=lambda cell: cell['slot'])
    if any(i != cell['slot'] for i, cell in enumerate(cells)):
        return
    plane, scan, revision = (state.get(k) for k in ('plane_epoch', 'scan_epoch', 'map_revision'))
    distance = layout.get('move_distance', 1)
    if type(distance) is not int or distance < 1:
        return
    native = layout.get('native_board')
    state['desktop_board'] = dict(
        revision=revision, scan_epoch=scan, plane_index=state.get('plane_index'), plane_epoch=plane,
        source_key=f'{plane}:{scan}:{revision}', size=size, move_distance=distance,
        cells=cells, stale=False,
        map_id=native.get('map_id') if isinstance(native, dict) else None,
        player=player, singularity=boss, inspirations=items,
    )


def action_progress(action, board):
    if (not isinstance(action, dict) or not action.get('action_id') or not isinstance(board, dict)
            or type(board.get('size')) is not int or board['size'] not in SUPPORTED_CUBE_SIZES
            or type(board.get('move_distance', 1)) is not int or board.get('move_distance', 1) < 1
            or not isinstance(board.get('cells'), list) or len(board['cells']) != 6 * board['size'] ** 2
            or not board.get('source_key') or not {'plane_epoch', 'plane_index', 'scan_epoch', 'revision'} <= board.keys()):
        return None
    version = action.get('snapshot_version') or {}
    if not isinstance(version, dict) or (version.get('scan_epoch'), version.get('map_revision'), version.get('plane_epoch')) != (
            board.get('scan_epoch'), board.get('revision'), board.get('plane_epoch')):
        return None
    size = board['size']
    actor = action.get('expected_actor_slot')
    if type(actor) is not int or not 0 <= actor < len(board['cells']):
        return None
    kind = action.get('kind')
    view = dict(id=action['action_id'], kind=kind, source_key=board['source_key'],
                plane_index=board['plane_index'], board_revision=board['revision'])
    if kind == 'rotate':
        rotation = action.get('rotation_id')
        geo = geometry(size)
        if type(rotation) is not int or rotation not in geo.actor_rotations[actor]:
            return None
        spec = rotation_dict(rotation, actor, cube_size=size)
        destination = int(geo.rotations[rotation, actor])
        view.update(rotation_id=rotation, axis=spec['world_axis'], layer=spec['layer'], sign=spec['sign'],
                    angle_degrees=spec['angle_degrees'], layer_scale=spec.get('layer_scale', 1))
    elif kind == 'move':
        destination = action.get('destination_slot')
        geo = geometry(size, move_distance=board.get('move_distance', 1))
        if type(destination) is not int or destination not in geo.moves[actor, :geo.counts[actor]]:
            return None
    else:
        return None
    if isinstance(action.get('phase'), str):
        view['phase'] = action['phase']
    view['from'] = position(actor, size)
    view['to'] = position(destination, size)
    submitted = action.get('submitted') or action.get('selection_evidence') == 'native_selected_destination'
    view['state'] = ('confirmed' if action.get('confirmed') else 'interrupted' if action.get('interrupted')
                     else 'submitted' if submitted else 'planned')
    if action.get('desktop_landing'):
        view['landing_confirmed'] = True
        view['landing_evidence'] = action['desktop_landing']
    if isinstance(action.get('confirmation_evidence'), dict):
        receipt = action['confirmation_evidence']
        view['evidence'] = {k: v for k, v in receipt.items() if k in (
            'accepted_stage', 'registered_selection', 'bound_target', 'verified_preview', 'node_completed',
            'boss_battle_victory', 'boss_handoff', 'context_id') and type(v) in (bool, int, str)}
        for key in ('quota', 'new_round'):
            if isinstance(receipt.get(key), dict):
                view['evidence'][key] = hud_progress(receipt[key])
    return view


def hud_progress(hud):
    return {k: hud[k] for k in ('plane_index', 'rounds_remaining', 'rounds_used', 'moves_used', 'moves_total',
                                'rotations_used', 'rotations_total', 'collected_count', 'inspiration_total')
            if type((hud or {}).get(k)) is int}


def board_progress(state):
    board = state.get('desktop_board')
    hud = hud_progress(state.get('hud'))
    if board and (board['plane_epoch'] != state.get('plane_epoch') or board['plane_index'] != state.get('plane_index')
                  or hud.get('plane_index', board['plane_index']) != board['plane_index']):
        board = None
    action = action_progress(state.get('pending_action'), board)
    current = bool(board and state.get('layout') and state.get('map_revision') == board['revision']
                   and state.get('scan_epoch') == board['scan_epoch'] and not state.get('terminal_reached')
                   and not (action and (action['state'] == 'submitted' or action.get('landing_confirmed'))))
    last = state.get('desktop_last_action')
    if not board or last and last['plane_index'] != board['plane_index']:
        last = None
    return dict(board=board if current else None, display_board={**board, 'stale': True} if board and not current else None,
                action=action, last_action=last, hud=hud or None)


def compact_plan(plan):
    if not isinstance(plan, dict) or not plan:
        return None
    result = {k: plan[k] for k in ('remaining', 'solve_seconds')
              if type(plan.get(k)) in (int, float) and math.isfinite(plan[k])}
    for group, fields in (
        ('metrics', ('deadline_encounter_probability', 'expected_encounter_turns_given_deadline',
                     'expected_new_inspirations', 'expected_successful_total_inspirations',
                     'expected_successful_new_inspirations', 'expected_boss_consumed_inspirations')),
        ('solver', ('completed_horizon',)),
        ('encounter_route', ('moves', 'cells', 'rotations')),
    ):
        data = plan.get(group)
        if not isinstance(data, dict):
            continue
        result[group] = {k: data[k] for k in fields if type(data.get(k)) in (int, float) and math.isfinite(data[k])}
    return result
