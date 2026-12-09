"""Observed in-level play on native 3x3, 4x4 and 5x5 boards."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from contextvars import ContextVar
import json
import math
from pathlib import Path
import threading
import time
from typing import Any
from uuid import uuid4

import numpy as np

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.observability.events import Event
from packages.aura_core.observability.logging.core_logger import current_cid, logger
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.utils.exceptions import StopTaskException
from packages.resonance_shared.deep_dive_interval import (
    INTERVAL_PANELS, interval_candidate, normalize_interval_policy, purchase_observed,
)
from packages.resonance_shared.deep_dive_shop import normalize_shop_policy
from packages.resonance_shared.deep_dive_event_options import normalize_event_option_policy
from packages.resonance_shared.deep_dive_run_limits import (
    DEFAULT_BATTLE_TIMEOUT_SEC, validate_safety_round_limit, validate_timeout_sec,
)
from packages.resonance_shared.deep_dive_run_strategy import ENCOUNTER_THEN_INSPIRATION, normalize_run_strategy
from ....aura_base.src.platform.contracts import TargetRuntimeError

from ._deep_dive_planned_run_vision import (
    BOARD_SCENES, NODE_EVENT_TYPES, TURN_FIELDS, enrich_observation, observe, read_hud,
)
from .consciousness_deep_dive_scan_pc_actions import reset_layout_view
from ._deep_dive_snapshots import remember_frame, store_snapshot
from ._deep_dive_native_layout import NODE_INFO, layout_from_board, native_cell_for_slot
from ._deep_dive_native_choices import is_formation_page, observe_choice
from ._deep_dive_choice_target import native_control, native_key
from ._deep_dive_scan_budget import normalize_scan_route, resolve_scan_budget, post_scan_recognition_budget
from ._deep_dive_movement_planner import plan_current_state
from ._deep_dive_realtime_planner import REALTIME_BUDGET_SEC
from ._deep_dive_target_readiness import targets_readiness, check_required_cells
from ._deep_dive_required_cell_reader import read_required_cells, promote_read_reference
from ._deep_dive_anchor_reader import propose_read_only_wide_reference, read_missing_registration_anchors
from ._deep_dive_planner_rules import SUPPORTED_CUBE_SIZES, cell_to_slot, geometry, rotation_dict
from . import _deep_dive_directed_operation_flow as directed
from . import _deep_dive_board_progress as desktop_board
from . import _deep_dive_choice_progress as desktop_choice
from ._deep_dive_operation_frame import (
    build_operation_frame, build_wide_reference_frame, bind_move, bind_rotation, verify_rotation_preview,
)
from ._deep_dive_runtime_events import BATTLES, REWARD, advance_context, create_context
from ._deep_dive_node_rewards import ITEM_REPLACEMENT, fresh_discard_point
from packages.aura_core.scheduler.run_control import InputNotSent, business_monotonic, business_sleep

SCHEMA = 'resonance_pc.deep_dive_planned_run.v1'
PROGRESS = 'task.resonance_pc_deep_dive_planned_run_progress'
POLL = .35
INTERVAL_CONTINUE_RETRY_DELAY = 5
HUD_KEYS = (*TURN_FIELDS, 'collected_count', 'inspiration_total')
PLAYER_BOARD_SCENES = {'board', 'choose_move', 'choose_rotate', 'unknown'}
PHASE_LIMITS = {'scan_turn': 90, 'accept_scan': 30, 'planning': 45,
                'reset_wide': 20, 'wide_reference': 45, 'read_registration_anchors': 15, 'supplement_cells': 15,
                'operation': 100, 'operation_outcome': 45, 'verify_move': 45,
                'enemy_wait': 180, 'plane_transition': 90, 'rest_area': 45,
                'next_plane_wait': 90, 'shortage_settlement': 60, 'formation_shortage_settlement': 60,
                'event_dispatch': 960}
FORMATION_SETTLEMENT_STEPS = ('formation_leave', 'formation_quit', 'formation_finish')
REST_SETTLEMENT_STEPS = ('rest_shortage', 'rest_finish')
NODE_EVENT_RESTART_STEPS = {'restart_quit': 'quit', 'restart_finish': 'finish'}
_RUN_OCR = ContextVar('deep_dive_planned_run_ocr', default=None)
_RUN_DETECTOR = ContextVar('deep_dive_planned_run_detector', default=None)
_RUN_ANCHOR_READ = ContextVar('deep_dive_planned_run_anchor_read', default=None)


def _entity_detector_callable():
    detector = _RUN_DETECTOR.get()
    if detector is None:
        raise ValueError('entity_detector_required_for_planned_run')
    return detector.detect_packet


def _stable_current_reference(stability, reference, source):
    """Two calls on the same WGC image are only one reference observation."""
    source = source or {}
    session, generation, stamp = (source.get(key) for key in ('session_id', 'generation', 'frame_time'))
    if (not session or type(generation) is not int or generation < 0
            or not isinstance(stamp, (int, float)) or isinstance(stamp, bool)
            or not math.isfinite(stamp)):
        stability.clear()
        return False
    previous = stability.get('capture_source')
    if previous and previous['session_id'] != session:
        stability.clear()
    elif previous and (generation <= previous['generation'] or stamp <= previous['frame_time']):
        return False
    stability['capture_source'] = dict(session_id=session, generation=generation, frame_time=stamp)
    return directed._stable_reference(stability, reference)


def _read_anchor_frame(image, state, observation):
    """Analyze the captured RGB in parallel with its independent HUD read."""
    detector = _entity_detector_callable()
    source = observation.get('_capture_source') or {}
    proposal = state.get('registration_anchor_proposal')
    if not proposal or state.get('registration_anchor_session') != source.get('session_id'):
        proposal = propose_read_only_wide_reference(image, state['layout'], target_detector=detector,
            scan_epoch=state['scan_epoch'], map_revision=state['map_revision'], view_epoch=state['pose_epoch'],
            source_session=source.get('session_id'))
        # Establishing Q may consume this frame's freshness. Never call it a
        # node vote: the next fresh WGC RGB must independently revalidate it.
        return dict(ready=False, reason=proposal.get('reason') if proposal.get('status') != 'reading_only'
                    else 'registration_anchor_wait_new_capture', cells=[], proposal=proposal,
                    proposal_session=source.get('session_id'))
    if proposal.get('status') != 'reading_only':
        return dict(ready=False, reason=proposal.get('reason'), cells=[], proposal=proposal)
    if not source:
        return dict(ready=False, reason='registration_anchor_source_missing', cells=[])
    reading = read_missing_registration_anchors(image, state['layout'], proposal,
        state.setdefault('registration_anchor_votes', {}),
        source_id=f"{source['session_id']}:{source['generation']}", source_time=source['frame_time'],
        source_session=source['session_id'], source_generation=source['generation'],
        source_backend=source.get('capture_backend'), target_detector=detector)
    reading['proposal'] = proposal
    return reading


def _cancel_check():
    if is_current_task_cancel_requested():
        raise StopTaskException('识海深潜关卡内运行已取消', success=False)


def _jsonable(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


async def _owned(operation, cancellation=None, *, propagate_cancel=True):
    """Drain this task's worker before allowing input, persistence or task exit."""
    worker = asyncio.ensure_future(operation)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(worker)
            break
        except asyncio.CancelledError:
            cancelled = True
            if cancellation is not None:
                cancellation.set()
            if worker.done():
                result = worker.result()
                break
    if cancelled and propagate_cancel:
        raise asyncio.CancelledError()
    return result


async def _capture(app, family='healing', read_operation_options=False):
    _cancel_check()
    capture = await _owned(app.capture_async())
    if not getattr(capture, 'success', False) or getattr(capture, 'image', None) is None:
        return None, dict(valid=False, scene='capture_failed')
    source = None
    try:
        packet = app.target_runtime.open_frame_stream().capture_stream_frame()
        if packet is not None and time.monotonic()-packet['arrived_at_monotonic'] <= .35:
            capture = packet['capture']
            source = dict(session_id=packet['session_id'], generation=packet['generation'],
                          frame_time=packet['arrived_at_monotonic'], capture_backend=capture.backend)
    except TargetRuntimeError as error:
        if error.code != 'capture_stream_unsupported':
            raise
    except (AttributeError, KeyError):
        pass
    observed = observe(capture.image, event_family=family, read_operation_options=read_operation_options,
                       read_event_choices=read_operation_options)
    if source is not None:
        observed['_capture_source'] = source
    return capture.image, observed


async def _click_owned(state, app, x, y):
    """Hold a recognized control across a Unity frame and always release it."""
    await _owned(app.move_to_async(x, y, duration=0.))
    _cancel_check()
    state['input_maybe_held'] = True
    try:
        await _owned(app.controller.mouse_down_async('left'))
        await asyncio.sleep(.08)
    finally:
        await _owned(app.controller.mouse_up_async('left'), propagate_cancel=False)
        state['input_maybe_held'] = False


def _phase(state, phase):
    if state.get('phase') != phase:
        state['phase'] = phase
        state['phase_started'] = business_monotonic(time.monotonic)
        state.pop('scene_signature', None)
        state['scene_stable'] = 0


def _invalidate(state, reason):
    state['layout'] = None
    state['plan'] = None
    state['scan_candidate'] = None
    state['operation_frame'] = None
    state['wide_reference'] = None
    state.pop('wide_reference_stability', None)
    for key in ('resume_planned_action', 'required_cells', 'required_cell_votes', 'required_reference_stability',
                'registration_anchor_votes', 'registration_anchor_proposal', 'registration_anchor_session'):
        state.pop(key, None)
    state['known_cells'] = 0
    state['map_revision'] += 1
    state['pose_epoch'] += 1
    state['snapshot_invalidated_by'] = reason
    state.pop('hud_signature', None)
    state['hud_stable'] = 0


def _snapshot_scope(state):
    if 'snapshot_scope' not in state:
        state['snapshot_scope'] = state.get('session_key') or uuid4().hex
    return state['snapshot_scope']


def _remember_json(state, name, value):
    data = json.dumps(_jsonable(value), ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return store_snapshot(data, name=name, scope=_snapshot_scope(state))


def _frame(state, image, name):
    if image is None:
        return None
    reference = remember_frame(image, f'frames/{time.time_ns()}_{name}.png', scope=_snapshot_scope(state))
    if reference is not None:
        state['last_frame'] = reference
    return reference


async def _capture_run_evidence(state, app, name):
    try:
        capture = await _owned(app.capture_async())
        return _frame(state, getattr(capture, 'image', None), name) if capture.success else None
    except (asyncio.CancelledError, StopTaskException):
        raise
    except Exception as exc:
        logger.debug('Deep Dive evidence capture failed: %s', exc)
        return None


def _log(state, kind, **fields):
    row = dict(at=time.time(), kind=kind, plane_index=state.get('plane_index'),
               turn=state.get('turns_completed'), scan_epoch=state.get('scan_epoch'), **fields)
    state['last_event'] = _jsonable(row)
    logger.info('[DeepDivePlannedRun] %s', json.dumps(
        dict(_jsonable(row), cid=state.get('cid'), session_key=state.get('session_key')),
        ensure_ascii=False))


def _summary(state, *, for_desktop=False):
    keys = ('schema', 'session_key', 'cid', 'parent_cid', 'sequence', 'status', 'phase', 'reason', 'strategy',
            'plane_index', 'planes_completed', 'turns_completed', 'rounds_remaining',
            'scan_epoch', 'map_revision', 'known_cells', 'terminal_reached', 'terminal',
            'outcome', 'final_frame', 'last_frame', 'output_dir', 'report_path',
            'latest_scan', 'latest_plan', 'reward_ledger', 'recognition_elapsed_sec',
            'scan_route', 'scan_time_budget_sec', 'post_scan_recognition_elapsed_sec','scan_progress',
            'observed_party', 'observed_formation', 'encounter_level')
    if for_desktop:
        keys = ('schema', 'cid', 'parent_cid', 'sequence', 'status', 'phase', 'reason', 'strategy',
                'plane_index', 'planes_completed', 'turns_completed', 'rounds_remaining', 'scan_epoch',
                'map_revision', 'known_cells', 'terminal_reached', 'terminal', 'outcome',
                'observed_party', 'observed_formation', 'encounter_level')
    result = {key: _jsonable(state.get(key)) for key in keys}
    result['encounter_confirmed'] = state.get('encounter_level') is not None
    result['current_plan'] = None
    plan = state.get('plan') or {}
    action = state.get('pending_action') or {}
    if (state.get('phase') == 'operation' and state.get('status') == 'running'
            and not action.get('submitted') and not action.get('confirmed')
            and plan.get('status') == 'solved' and state.get('layout')
            and plan.get('rounds_remaining') == state.get('rounds_remaining')
            and action.get('before_hud') and state.get('hud')
            and all(action['before_hud'].get(key) == state['hud'].get(key) for key in TURN_FIELDS)
            and plan.get('evidence_version') == action.get('snapshot_version') == directed.snapshot_version(_snapshot(state))):
        result['current_plan'] = {
            'metrics': plan.get('metrics') or {},
            'remaining': plan.get('rounds_remaining'), 'solver': plan.get('solver') or {},
            'encounter_route': plan.get('encounter_route'), 'solve_seconds': plan.get('computation_elapsed_sec'),
        }
    result['success'] = state['status'] == 'completed' and state['terminal_reached']
    result['game_success'] = (True if state.get('outcome') == 'victory' else
                              False if state.get('outcome') == 'failure' else None)
    return result


async def _publish(state, event_bus):
    if event_bus is None:
        return
    try:
        await event_bus.publish(Event(name=PROGRESS, payload=_progress_payload(state)))
    except Exception as exc:
        logger.warning('Deep Dive planned progress delivery failed: %s', exc)


def _progress_payload(state):
    payload = _summary(state, for_desktop=True)
    # Desktop receives the observed game fields only.
    payload['reason'] = desktop_board.progress_reason(payload.get('reason'))
    scan = state.get('scan_progress') or {}
    if type(scan.get('view_index')) is int:
        payload['scan_progress'] = {'view_index': scan['view_index']}
    ledger = state.get('reward_ledger') or {}
    payload['reward_ledger'] = {str(plane): {k: record[k] for k in ('initial', 'confirmed', 'gained')
                                             if type(record.get(k)) is int}
                                for plane in range(1, 4) if isinstance(record := ledger.get(str(plane)), dict)}
    payload.update(desktop_board.board_progress(state))
    hud = payload.get('hud') or {}
    if hud.get('plane_index', state.get('plane_index')) == state.get('plane_index'):
        payload.update(deepcopy(desktop_choice.panels(state)))
    else:
        payload.update(event=None, reward=None, last_event=None, last_reward=None)
    plan = desktop_board.compact_plan(payload.get('current_plan'))
    board = payload['board'] or payload['display_board']
    if plan and board:
        plan.update(source_key=board['source_key'], plane_index=board['plane_index'], stale=False)
    payload['current_plan'] = plan
    last = state.get('desktop_plan')
    payload['last_plan'] = ({**last, 'stale': True} if not plan and board and last and
                            last['plane_index'] == board['plane_index'] else None)
    return payload


async def _save(state, state_store, event_bus=None):
    state['sequence'] += 1
    clean = _jsonable(state)
    await state_store.set(state['session_key'], clean, persist=False)
    await _publish(state, event_bus)


def _stop(state, reason, image=None, *, status='blocked'):
    state.update(status=status, reason=str(reason), input_owner=None)
    if state.get('pending_action') and not state['pending_action'].get('confirmed'):
        state['pending_action']['interrupted'] = True
        state['pending_action']['outcome'] = 'unknown'
    _frame(state, image, status)
    events = state.get('event_stack') or []
    details = {}
    if events:
        event = events[-1]
        flow = event.get('flow', {})
        pending = event.get('pending') or flow.get('event_pending') or flow.get('vortex_pending') or {}
        details.update(event_type=event.get('event_type'), event_phase=event.get('phase'),
                       event_pending=pending.get('kind', pending.get('action')),
                       last_scene=state.get('last_scene'), source_action_id=event.get('source_action_id'))
        if flow.get('option_decision') is not None:
            details['option_decision'] = flow['option_decision']
    if state.get('last_panel_url'):
        details['panel_url'] = state['last_panel_url']
    _log(state, status, reason=reason, **details)


def _stable_scene(state, observation):
    native = observation.get('native') or {}
    signature = (observation.get('scene'), observation.get('event_type'), observation.get('outcome'),
                 observation.get('formation_level_id'), native.get('kind'), native.get('subject_id'),
                 native.get('revision'))
    if list(signature) == state.get('scene_signature'):
        state['scene_stable'] += 1
    else:
        state.update(scene_signature=list(signature), scene_stable=1, scene_since=business_monotonic(time.monotonic))
    return state['scene_stable'] >= 2


def _terminal(state, image, observation):
    if observation.get('scene') != 'settlement':
        state['terminal_stable'] = 0
        state['terminal_signature'] = None
        return False
    signature = observation.get('outcome', 'unknown')
    if signature == state.get('terminal_signature'):
        state['terminal_stable'] += 1
    else:
        state.update(terminal_signature=signature, terminal_stable=1)
    # Freeze all other input even before the second confirmation.
    if state['terminal_stable'] >= 2:
        rest_shortage = state.get('shortage_settlement') or {}
        formation_shortage = state.get('formation_shortage_settlement') or {}
        restart = state.get('node_event_restart') or {}
        status = 'completed'
        reason = 'settlement_observed'
        if 'restart_finish' in restart.get('submitted', []):
            status, reason = 'restart_required', 'node_event_missing_rotation_exhausted'
        elif 'formation_finish' in formation_shortage.get('submitted', []):
            reason = 'formation_shortage_settled'
        elif 'rest_finish' in rest_shortage.get('submitted', []):
            reason = rest_shortage.get('reason', 'insufficient_battle_roles_settled')
        state.update(status=status, phase='stopped', input_owner=None,
                     reason=reason, terminal_reached=True, terminal='settlement',
                     outcome=signature)
        boss_victory = any(context.get('victory') and context.get('owner') in {
            'player_move_encounter', 'enemy_move_encounter'} for context in state.get('event_stack', []))
        if state.get('awaiting_plane_end') or signature == 'victory' and boss_victory:
            _complete_plane(state)
        state['final_frame'] = _frame(state, image, 'settlement')
        if state.get('pending_action') and not state['pending_action'].get('confirmed'):
            state['pending_action'].update(interrupted=True, outcome='unknown')
        _log(state, 'terminal', outcome=signature, reason=reason)
    return True


def _hud_consensus(state, raw):
    values = {key: raw.get(key) for key in HUD_KEYS}
    if any(type(value) is not int for value in values.values()):
        state['hud_stable'] = 0
        state['last_hud_unknown'] = [key for key, value in values.items() if type(value) is not int]
        return None
    if not (1 <= values['plane_index'] <= 3 and values['rounds_remaining'] >= 0):
        state['hud_rule_error'] = 'unsupported_plane_or_round_count'
        return None
    for used, total in (('moves_used', 'moves_total'), ('rotations_used', 'rotations_total')):
        if values[total] < 0 or values[used] < 0:
            state['hud_rule_error'] = 'unsupported_action_quota'
            return None
    if min(values['collected_count'], values['inspiration_total']) < 0:
        return None
    if values['collected_count'] > values['inspiration_total']:
        state['last_hud_unknown'] = ['inspiration_progress_pair_inconsistent']
        state['hud_stable'] = 0
        return None
    if type(raw.get('rounds_used')) is int and raw['rounds_used'] >= 0:
        # Adding a round can leave the remaining count unchanged across an enemy turn.
        values['rounds_used'] = raw['rounds_used']
    signature = list(values.values())
    if signature == state.get('hud_signature'):
        state['hud_stable'] += 1
    else:
        state.update(hud_signature=signature, hud_stable=1)
    if state['hud_stable'] < 2:
        return None
    state['hud'] = values
    state.pop('last_hud_unknown', None)
    state['rounds_remaining'] = values['rounds_remaining']
    return values


def _quotas_exhausted(hud):
    return hud['moves_used'] >= hud['moves_total'] and hud['rotations_used'] >= hud['rotations_total']


def _last_action(hud, kind):
    move = int(kind == 'move')
    return (hud['moves_used'] + move >= hud['moves_total']
            and hud['rotations_used'] + (1 - move) >= hud['rotations_total'])


def _round_delta(before, after):
    previous, current = before.get('rounds_used'), after.get('rounds_used')
    if type(previous) is int and type(current) is int:
        return current - previous
    return None


def _next_round_confirmed(before, after, *, allow_remaining=True):
    if after['moves_used'] != 0 or after['rotations_used'] != 0:
        return False
    delta = _round_delta(before, after)
    if delta is not None:
        return delta == 1
    remaining = before.get('rounds_remaining')
    return allow_remaining and type(remaining) is int and after['rounds_remaining'] < remaining


def _adopt_plane(state, hud):
    index = hud['plane_index']
    previous = state.get('plane_index')
    if previous is not None and previous != index:
        if not state.get('awaiting_plane_end') and state['phase'] not in {'next_plane_wait', 'plane_transition'}:
            raise ValueError('unexpected_plane_change')
        _complete_plane(state)
    if previous != index:
        for key in ('desktop_board', 'desktop_last_action', 'desktop_plan', 'desktop_panels', 'desktop_last_choices'):
            state.pop(key, None)
        state.update(plane_index=index, plane_epoch=uuid4().hex, plane_turns=0,
                     awaiting_plane_end=False, collected_count=hud['collected_count'], encounter_level=None)
        state['reward_ledger'].setdefault(str(index), dict(initial=hud['collected_count'],
                                                        confirmed=hud['collected_count'], gained=0))
        _log(state, 'plane_observed', index=index)


def _progress_ledger(state, hud):
    ledger = state['reward_ledger'].setdefault(str(hud['plane_index']),
                                             dict(initial=hud['collected_count'], confirmed=hud['collected_count'], gained=0))
    previous = ledger['confirmed']
    current = hud['collected_count']
    if current != previous:
        ledger['confirmed'] = current
        ledger['gained'] += max(0, current - previous)
        _log(state, 'inspiration_progress', previous=previous, current=current,
             evidence='stable_bridge_turn' if state.get('observation_backend') == 'bridge' else 'stable_hud_progress')
    state['collected_count'] = current


def _complete_plane(state):
    plane = state.get('plane_index')
    if plane is not None and plane not in state['completed_plane_indices']:
        state['completed_plane_indices'].append(plane)
        state['planes_completed'] = len(state['completed_plane_indices'])
    state['awaiting_plane_end'] = False


def _compact_layout(layout, state):
    if layout.get('coordinate_frame') == 'native_board':
        return dict(deepcopy(layout), scan_epoch=state['scan_epoch'], plane_epoch=state['plane_epoch'])
    result = {key: deepcopy(layout.get(key)) for key in (
        'schema', 'coordinate_frame', 'status', 'success', 'layout_complete', 'faces',
        'player_cell', 'singularity_cell', 'inspiration_cells', 'known_cells', 'run_id',
        'recognition_goal', 'targets_ready', 'expected_inspirations', 'faces_observed',
        'diagnostics', 'target_clues', 'target_candidate_associations', 'map_valid',
        'semantic_source', 'recognition_backend')}
    for key in ('scan_route','frame_convention_version','reset_player_face','evidence_mode',
                'actual_view_groups_verified','raw_target_candidate_associations',
                'explained_target_candidates','unassociated_target_candidates',
                'glyph_anchor_age_sec','glyph_anchor_reason'):
        if key in layout:result[key]=deepcopy(layout[key])
    result['cells'] = sorted([{key: deepcopy(row.get(key)) for key in (
        'face', 'row', 'col', 'occupant', 'occupant_status', 'icon_id', 'node_kind',
        'node_status', 'confidence', 'evidence', 'occupant_evidence_counts') if key in row}
        for row in layout.get('cells', [])], key=cell_to_slot)
    result.update(source_scan_epoch=layout.get('scan_epoch'),scan_epoch=state['scan_epoch'], plane_epoch=state['plane_epoch'])
    return result


def _snapshot(state):
    return {key: state.get(key) for key in (
        'plane_epoch', 'scan_epoch', 'map_revision', 'pose_epoch', 'layout', 'wide_reference')}


def _record_quota_option(state, context, observation, target):
    action = state.get('pending_action')
    if (not action or not context.get('source_action_id') or context['source_action_id'] != action['action_id']
            or target['kind'] != 'options' or target['command'] != 'confirm'):
        return
    option = next((row for row in observation['event_options'] if row['id'] == target['id']), None)
    if option is None:
        return
    effects = {effect['orderType']: effect['param'] for effect in option.get('effects', ())
               if effect['orderType'] in {'Action', 'StepNum', 'SpinNum'}}
    if effects:
        record = dict(event_id=target['subject_id'], option_id=target['id'], revision=target['revision'], effects=effects)
        submitted = action.setdefault('event_quota_options', [])
        if record not in submitted:
            submitted.append(record)


def _commit_action(state, evidence):
    action = state.get('pending_action')
    if not action or action.get('confirmed'):
        return
    if action.get('event_quota_options'):
        evidence = dict(evidence, event_quota_options=action['event_quota_options'])
    action.update(confirmed=True, confirmed_at=time.time(), outcome='confirmed',
                  confirmation_evidence=evidence)
    snapshot = desktop_board.action_progress(action, state.get('desktop_board'))
    if snapshot:
        state['desktop_last_action'] = snapshot
    record = {key: deepcopy(action.get(key)) for key in (
        'action_id', 'kind', 'destination_slot', 'rotation_id', 'snapshot_version',
        'target_occupant', 'confirmed_at', 'outcome', 'confirmation_evidence')}
    state['actions'].append(record)
    _remember_json(state, f"operations/{action['action_id']}/action.json", action)
    state['pending_action'] = None
    state['map_revision'] += 1
    _log(state, 'action_confirmed', action=record)


def _enemy_wait(state, *, before=None, actions_exhausted=False, observed=False):
    # The client can debit the round before showing the enemy's action.
    state['waiting_turn'] = (dict(rounds_remaining=state.get('rounds_remaining')) if before is None else
                             {key: before[key] for key in ('rounds_used', 'rounds_remaining') if key in before})
    state['waiting_actions_exhausted'] = actions_exhausted
    state['enemy_seen'] = bool(observed)
    # Keep the map identity for a direct Boss encounter after discarding the scan.
    state['waiting_map_id'] = ((state.get('layout') or {}).get('native_board') or {}).get('map_id')
    _invalidate(state, 'enemy_stage')
    _phase(state, 'enemy_wait')


def _next_player_round(state, hud, evidence):
    state['turns_completed'] += 1
    state['plane_turns'] += 1
    _log(state, 'new_player_round_observed', evidence=evidence, rounds_remaining=hud['rounds_remaining'])
    state.pop('waiting_turn', None)
    state.pop('waiting_round', None)
    state.pop('waiting_actions_exhausted', None)
    state.pop('waiting_map_id', None)
    state['enemy_seen'] = False
    _invalidate(state, 'new_player_round_observed')
    _phase(state, 'scan_turn')


async def _load(session_key, state_store):
    state = await state_store.get(session_key)
    if not isinstance(state, dict) or state.get('schema') != SCHEMA or state.get('session_key') != session_key:
        raise RuntimeError('关卡内运行会话不存在')
    return state


async def _initialize_visual_start(state, app):
    """Retained visual startup for offline development."""
    for _ in range(10):
        image, observation = await _capture(app)
        if state.get('last_frame') is None and image is not None and logger.is_debug_enabled():
            _frame(state, image, 'initial')
        if _terminal(state, image, observation):
            if state['status'] == 'completed':
                return
            await asyncio.sleep(POLL)
            continue
        if observation.get('scene') in {'rest_area', 'insufficient_battle_roles'}:
            _phase(state, 'rest_area')
            return
        if not (observation.get('valid') and observation.get('player_turn')
                and observation.get('scene') in PLAYER_BOARD_SCENES):
            _stop(state, 'start_requires_player_board_or_rest_area', image)
            return
        status = await _execute_native_action(app, 'normalize')
        if status == 'ready':
            return
        if status == 'mode_changed':
            state['start_normalization'] = dict(action='close_selection_mode', source='bridge')
        await asyncio.sleep(.65 if status == 'mode_changed' else POLL)
    _stop(state, 'start_operation_mode_unresolved')


async def _initialize_bridge_start(state, app):
    scene = 'unknown'
    attempts = 0
    reward_deadline = None
    previous_reward = None
    while attempts < 10:
        observation, _ = await _read_bridge_observation(state, app)
        scene = observation['scene']
        if observation.get('native_choice_kind') == 'item_feedback':
            now = business_monotonic(time.monotonic)
            if reward_deadline is None:
                reward_deadline = now + 30
            if now >= reward_deadline:
                _stop(state, 'startup_reward_not_dismissed')
                return
            reward = observation.get('native')
            if reward and reward == previous_reward:
                if await _execute_native_choice(app, dict(reward, command='confirm')) == 'submitted':
                    _log(state, 'startup_reward_dismissed', item_id=reward['id'])
                    reward = None
            previous_reward = reward
            await asyncio.sleep(POLL)
            continue
        previous_reward = None
        attempts += 1
        if _terminal(state, None, observation):
            if state['status'] == 'completed':
                return
        elif scene == 'rest_area' or observation.get('native_choice_kind') == 'rest_main':
            _phase(state, 'rest_area')
            return
        elif observation.get('player_turn') and scene in BOARD_SCENES:
            status = await _execute_native_action(app, 'normalize')
            if status == 'ready':
                return
            if status == 'mode_changed':
                state['start_normalization'] = dict(action='close_selection_mode', source='bridge')
                await asyncio.sleep(.65)
                continue
        await asyncio.sleep(POLL)
    board_seen = scene in BOARD_SCENES | {'rotate_preview'}
    _stop(state, 'start_operation_mode_unresolved' if board_seen else 'start_requires_player_board_or_rest_area')


@action_info(name='resonance_pc.deep_dive_planned_run_initialize', public=True,
             read_only=False, timeout=-1, description='Start observed in-level play on native Deep Dive boards.')
@requires_services(app='plans/aura_base/app', state_store='core/state_store', event_bus='core/event_bus')
async def initialize_deep_dive_planned_run(strategy: str = 'encounter_then_inspiration', safety_round_limit: int = 100,
                                          scan_time_budget_sec: float = 300,
                                          planning_time_budget_sec: float = 0.35,
                                          app: Any = None, state_store: Any = None, event_bus: Any = None,
                                          scan_route: str = 'cells', interval_policy: dict | None = None,
                                          battle_retry_limit: int = 0, shop_policy: dict | None = None,
                                          event_option_policy: list | None = None, context=None,
                                          battle_timeout_sec: int = 180, board_read_timeout_sec: int | None = None):
    strategy = normalize_run_strategy(strategy)
    safety_round_limit = validate_safety_round_limit(safety_round_limit)
    battle_timeout_sec = validate_timeout_sec(battle_timeout_sec, '战斗超时')
    if board_read_timeout_sec is not None:
        board_read_timeout_sec = validate_timeout_sec(board_read_timeout_sec, '棋盘读取超时')
    scan_route = normalize_scan_route(scan_route)
    interval_policy = normalize_interval_policy(interval_policy)
    shop_policy = normalize_shop_policy(shop_policy)
    preferences = {entry['name']: entry for entry in normalize_event_option_policy(event_option_policy)}
    if type(battle_retry_limit) is not int or battle_retry_limit < 0:
        raise ValueError('战败重打次数必须是非负整数')
    scan_budget = resolve_scan_budget(scan_route, scan_time_budget_sec)
    for value, minimum, maximum in ((planning_time_budget_sec, .1, 300),):
        if isinstance(value, bool) or not math.isfinite(float(value)) or not minimum <= float(value) <= maximum:
            raise ValueError('Invalid scan or planning time budget')
    if app is None or state_store is None:
        raise RuntimeError('app and state_store are required')
    key = 'deep_dive_planned_run:' + uuid4().hex
    run_cid = context.data.get('cid') if context is not None else current_cid()
    state = dict(schema=SCHEMA, session_key=key, cid=str(run_cid or ''), sequence=0,
                 parent_cid=str(context.data.get('parent_cid') or '') if context is not None else '',
                 strategy=strategy, safety_round_limit=safety_round_limit,
                 scan_route=scan_route, scan_time_budget_sec=scan_budget, interval_policy=interval_policy,
                 battle_timeout_sec=battle_timeout_sec, board_read_timeout_sec=board_read_timeout_sec,
                 battle_retry_limit=battle_retry_limit,
                 shop_policy=shop_policy, event_option_policy=preferences,
                 planning_time_budget_sec=min(float(planning_time_budget_sec), REALTIME_BUDGET_SEC),
                 post_scan_recognition_elapsed_sec=0.,
                 status='running', phase='scan_turn', phase_started=business_monotonic(time.monotonic), reason='',
                 plane_index=None, plane_epoch=uuid4().hex, planes_completed=0, completed_plane_indices=[],
                 plane_turns=0, turns_completed=0, rounds_remaining=None,
                 scan_epoch=0, map_revision=0, pose_epoch=0, known_cells=0,
                 layout=None, plan=None, scan_candidate=None, pending_action=None,
                 operation_frame=None, wide_reference=None,
                 event_stack=[], event_history=[], actions=[], reward_ledger={}, collected_count=0,
                 terminal_reached=False, terminal=None, outcome='unknown', final_frame=None, last_frame=None,
                 output_dir=f'memory://{key}', report_path=None,
                 input_owner=None, hud_stable=0, terminal_stable=0, scene_stable=0,
                 awaiting_plane_end=False, enemy_seen=False, observation_backend='bridge')
    try:
        _cancel_check()
        await _initialize_bridge_start(state, app)
        if state['terminal_reached']:
            state['final_frame'] = await _capture_run_evidence(state, app, 'settlement')
        elif state['status'] != 'running' or logger.is_debug_enabled():
            await _capture_run_evidence(state, app, 'initial' if state['status'] == 'running' else state['status'])
    except (asyncio.CancelledError, StopTaskException):
        _stop(state, 'cancel_requested', status='cancelled')
    except Exception as exc:
        _stop(state, f'{type(exc).__name__}: {exc}')
    if state['status'] != 'running':
        await _release_owned_input(state, app)
        _report(state)
    await _save(state, state_store, event_bus)
    return dict(session_key=key, status=state['status'], success=True)


def _family(state):
    return 'vortex' if any(context['event_type'] == 'vortex' for context in state.get('event_stack', [])) else 'healing'


async def _execute_native_action(app, command, **state):
    _cancel_check()
    result = await _owned(asyncio.to_thread(app.controller.bridge.execute_deep_dive_action,
                                            command, **state))
    _cancel_check()
    return result


async def _execute_native_choice(app, target):
    _cancel_check()
    result = await _owned(asyncio.to_thread(app.controller.bridge.execute_deep_dive_choice, target))
    _cancel_check()
    return result


def _read_entered_node_event(state, context, trace):
    check = context.get('entry_event_check')
    action = state.get('pending_action') or {}
    destination = (action.get('binding') or {}).get('native_cell')
    map_id = ((state.get('layout') or {}).get('native_board') or {}).get('map_id')
    if (check is None or not destination or action.get('phase') != 'node_entered'
            or action.get('action_id') != context['source_action_id'] or type(map_id) is not int or map_id <= 0
            or trace.get('map_id') != map_id or trace.get('status') != 'active'):
        return None

    coord = '{row}:{col}:{face}'.format(**destination)
    for record in trace.get('records', ()):
        if record.get('coord') != coord:
            continue
        stage = record.get('stage')
        if record.get('protocol') == 'cube.move':
            if stage == 'send' and type(record.get('sequence')) is int:
                check['move_request'] = record['sequence']
            elif stage == 'callback_returned':
                check['move_completed'] = True
                request = check.get('move_request')
                player = trace.get('player') or {}
                if (request is not None and record.get('request') == request
                        and all(player.get(key) == value for key, value in destination.items())):
                    action.setdefault('move_receipt', dict(request=request, map_id=map_id, native_cell=destination))
        elif record.get('protocol') == 'cube.event' and stage == 'callback_returned':
            event_type, _ = NODE_INFO.get(record.get('node_type'), (None, None))
            event_id, level = record.get('event_id'), record.get('level_id')
            if event_type and type(event_id) is int and event_id > 0:
                if event_type in BATTLES and not (type(level) is int and level > 0):
                    continue
                check.setdefault('event', dict(event_type=event_type, event_id=event_id, level_id=level))
    if check.get('move_completed'):
        action['desktop_landing'] = 'move_callback'
        return check.get('event')
    return None


def _rotation_destination(layout, action):
    size = layout.get('size', 3)
    slot = geometry(size).rotations[action['rotation_id'], action['expected_actor_slot']]
    return native_cell_for_slot(int(slot), cube_size=size)


def _read_rotation_event(layout, action, snapshot, stack):
    """Retain the one-shot landing callback until its native options become ready."""
    trace = snapshot.get('event_trace') or {}
    map_id = ((layout or {}).get('native_board') or {}).get('map_id')
    if (not action.get('submitted') or (action.get('preview_evidence') or {}).get('status') != 'matched'
            or not map_id or trace.get('status') != 'active' or trace.get('map_id') != map_id):
        return None
    destination = _rotation_destination(layout, action)
    coord = '{row}:{col}:{face}'.format(**destination)
    for record in trace.get('records', ()):
        event_type, _ = NODE_INFO.get(record.get('node_type'), (None, None))
        if (record.get('protocol') == 'cube.event' and record.get('stage') == 'callback_returned'
                and record.get('coord') == coord and event_type in {'healing', 'vortex'}
                and type(record.get('event_id')) is int and record['event_id'] > 0):
            action.setdefault('landing_event', dict(event_id=record['event_id'], event_type=event_type,
                                                    request=record.get('request'), native_cell=destination))

    event = action.get('landing_event')
    player = trace.get('player') or {}
    if (not event or snapshot['kind'] != 'options' or snapshot['status'] != 'ready'
            or not trace.get('option_controls_visible') or not trace.get('option_panel_visible')
            or any(player.get(key) != value for key, value in destination.items())):
        return None
    subject = snapshot['subject_id']
    pages = {event['event_id']}
    owner = next((ctx for ctx in stack if ctx.get('source_action_id') == action['action_id']
                  and ctx['event_type'] == 'vortex'), None)
    if owner:
        flow = owner['flow']
        pending = flow.get('vortex_pending') or {}
        next_page = (pending.get('next_event_id') if pending.get('kind') == 'option_submit'
                     else flow.get('vortex_next_event_id'))
        pages = {owner.get('active_option_page_id', event['event_id'])}
        if next_page:
            pages.add(next_page)
    if (subject not in pages or subject != trace.get('option_event_id')
            or player.get('event_id') not in pages | {event['event_id']}):
        return None
    if owner:
        owner['active_option_page_id'] = subject
    action['desktop_landing'] = 'rotation_event_and_player'
    return event


async def _read_bridge_observation(state, app):
    policy = state.get('interval_policy') or {}
    formation_policy = {}
    if policy.get('fill_party') is False:
        formation_policy['formation_fill_enabled'] = False
    if policy.get('fixed_party') and state.get('initial_party'):
        formation_policy['initial_party'] = state['initial_party']
    restart = state.get('node_event_restart')
    if restart:
        formation_policy['recovery_map_id'] = restart['map_id']
    stack = state.get('event_stack') or []
    context = stack[-1] if stack else {}
    move = state.get('pending_action') or {}
    rotating = move.get('kind') == 'rotate'
    waiting_after_move_reward = (move.get('move_receipt') and context.get('phase') == 'entry_wait'
                                 and context.get('reward'))
    observe_event = (rotating or move.get('phase') == 'move_selection_wait' or 'node_event_probe' in context
                     or 'entry_event_check' in context or waiting_after_move_reward)
    observe_interval = state['phase'] in {'rest_area', 'next_plane_wait'}
    bridge = app.controller.bridge
    args = (formation_policy,) if formation_policy else ()
    read_options = {'observe_event': True} if observe_event or observe_interval else {}
    snapshot = await _owned(asyncio.to_thread(bridge.read_deep_dive_screen, *args, **read_options))
    scene = snapshot['scene']
    observation = dict(
        valid=True, scene=scene, source='bridge', player_turn=snapshot['player_turn'],
        enemy_turn=scene == 'enemy_turn', event_board=scene in BOARD_SCENES,
        event_type=snapshot.get('event_type'), panel_url=snapshot.get('panel_url'), map_id=snapshot.get('map_id'),
    )
    if observe_interval:
        trace = snapshot.get('event_trace') or {}
        observation['interval_continue_sent'] = any(
            record.get('protocol') == 'cube.end_rest' and record.get('stage') == 'send'
            for record in trace.get('records', ())
        )
    resolved = None
    if observe_event:
        observation['move_event_trace'] = snapshot.get('event_trace')
        resolved = _read_entered_node_event(state, context, snapshot.get('event_trace') or {})
        if resolved:
            observation['resolved_node_event'] = resolved
    if snapshot['kind'] == 'cleanup' and snapshot.get('page') in {'settlement_summary', 'settlement_details'}:
        observation.update(scene='settlement', outcome=snapshot.get('outcome') or 'unknown')
    elif (restart and snapshot['kind'] == 'cleanup' and snapshot['status'] == 'ready'
          and snapshot.get('page') in NODE_EVENT_RESTART_STEPS and snapshot.get('subject_id') == restart['map_id']):
        page = snapshot['page']
        rows = [row for row in snapshot['rows'] if not row['disabled']
                and row['action'] == NODE_EVENT_RESTART_STEPS[page] and row['id'] == restart['map_id']]
        if len(rows) == 1:
            observation['restart_page'] = page
            observation['restart_target'] = dict(
                command='confirm', kind='cleanup', revision=snapshot['revision'], subject_id=restart['map_id'],
                index=rows[0]['index'], id=rows[0]['id'], recovery_map_id=restart['map_id'],
            )
    elif snapshot['kind'] != 'cleanup':
        event_type = (resolved['event_type'] if resolved else
                      'vortex' if _family(state) == 'vortex' else context.get('event_type'))
        if rotating:
            landing = _read_rotation_event(state.get('layout'), move, snapshot, stack)
            if snapshot['kind'] == 'options' and snapshot['status'] == 'ready':
                if landing is None:
                    reason = f"rotation_event_unverified:{snapshot.get('subject_id')}"
                    observation.update(scene='native_choice_wait', native_choice_reason=reason)
                    return observation, snapshot.get('turn') or {}
                observation['rotation_event'] = landing
                event_type = landing.get('event_type', 'healing')
        observation = observe_choice(observation, snapshot, event_type)
        native = observation.get('native')
        if native and native['kind'] in {'formation_start', 'formation_fill', *FORMATION_SETTLEMENT_STEPS}:
            native.update(formation_policy)
    return observation, snapshot.get('turn') or {}


async def _read_runtime_hud(app, image, ocr, observation):
    turn = None
    if observation.get('scene') in BOARD_SCENES:
        try:
            turn = await _owned(asyncio.to_thread(app.controller.bridge.read_deep_dive_turn))
        except TargetRuntimeError as error:
            if error.code not in {'deep_dive_board_unavailable', 'deep_dive_turn_unavailable'}:
                raise
            # An unloaded board or incomplete counters cannot authorize input.
            turn = {}
    return await _owned(asyncio.to_thread(read_hud, image, ocr, observation=observation, native_turn=turn))


async def _fresh_click(state, app, point, expected, image, *, action=None, intent=None):
    """A mapped selection cannot be sent after an overlay or camera transition."""
    read_operation_options = action is not None
    fresh, observed = await _capture(app, _family(state), read_operation_options)
    if _terminal(state, fresh, observed):
        return False
    layout = state.get('layout') or {}
    if not read_operation_options and layout.get('coordinate_frame', 'native_board') == 'native_board':
        snapshot = await _owned(asyncio.to_thread(app.controller.bridge.read_deep_dive_choice))
        if snapshot['status'] != 'absent':
            state['input_guard_reason'] = 'native_choice_panel_active'
            return False
    ocr = _RUN_OCR.get()
    guard_hud = action is not None and expected.get('scene') in {'board', 'choose_move', 'choose_rotate'}
    if guard_hud or (ocr is not None and expected.get('scene') in {'event_entry', 'rest_area'}):
        raw = await _read_runtime_hud(app, fresh, ocr, observed)
        observed = enrich_observation(observed, raw)
        if guard_hud:
            expected_hud = action.get('before_hud') or state.get('scan_start_hud') or {}
            if any(type(raw.get(key)) is not int for key in HUD_KEYS):
                state['input_guard_reason'] = 'fresh_hud_unresolved'
                return False
            if not _hud_unchanged(expected_hud, raw):
                _stop(state, 'game_state_changed_before_input', fresh)
                return False
            # OCR can take time. Reacquire the input frame after that work,
            # while retaining the numeric read as an additional state guard.
            fresh, observed = await _capture(app, _family(state), read_operation_options)
            if _terminal(state, fresh, observed):
                return False
    if not observed.get('valid') or observed.get('scene') != expected.get('scene'):
        state['input_guard_reason'] = 'scene_changed_before_input'
        return False
    if observed.get('scene') in {'settlement', 'uncertain_settlement', 'insufficient_battle_roles', 'enemy_turn'}:
        return False
    fresh_point = list(point)
    name = (intent or {}).get('action')
    selecting = name in {'select_move', 'select_rotate'}
    if selecting:
        if action is None or action['snapshot_version'] != directed.snapshot_version(_snapshot(state)):
            state['input_guard_reason'] = 'selection_snapshot_changed'
            return False
        if action['kind'] == 'move' and len(observed.get('raw_move_options', [])) > 4:
            _stop(state, 'unmodelled_move_candidates', fresh)
            return False
        registered = await _owned(asyncio.to_thread(
            build_operation_frame, fresh, state['layout'], action['kind'],
            scan_epoch=state['scan_epoch'], map_revision=state['map_revision'],
            view_epoch=state['pose_epoch'],
            registration_frame=action.get('registration_frame') if action['kind'] == 'move' else None,
            target_detector=_entity_detector_callable()))
        if registered.get('status') != 'ready':
            state['input_guard_reason'] = registered.get('reason', 'fresh_mapping_unresolved')
            if registered.get('status') == 'blocked':
                _stop(state, state['input_guard_reason'], fresh)
            return False
        previous = action.get('frame') or {}
        old_grid, new_grid = previous.get('stability_signature'), registered.get('stability_signature')
        if old_grid is None or new_grid is None or np.max(np.linalg.norm(
                np.asarray(old_grid) - np.asarray(new_grid), axis=1)) > 6:
            state['input_guard_reason'] = 'operation_view_still_moving'
            return False
        if action['kind'] == 'move':
            binding = bind_move(registered, action['destination_slot'])
        elif (action.get('binding') or {}).get('probe'):
            label = action['binding']['candidate'].get('arrow_label')
            matches = [row for row in registered['candidates'] if row.get('arrow_label') == label]
            binding = (dict(status='ready', point=matches[0]['point'], candidate=matches[0], probe=True)
                       if len(matches) == 1 else dict(status='blocked', reason='probe_arrow_changed'))
        else:
            binding = bind_rotation(registered, action['rotation_id'])
        if binding.get('status') != 'ready':
            state['input_guard_reason'] = binding.get('reason', 'fresh_target_unresolved')
            return False
        # Keep the safe interior point from the fresh logical binding. A pawn
        # can cover the cyan candidate centre, which is not a safe substitute.
        fresh_point = binding['point']
        action.update(frame=registered, binding=binding)
    elif name in {'confirm_rotation', 'cancel_rotation'}:
        if name == 'confirm_rotation':
            verification = verify_rotation_preview(fresh, state['layout'], action['rotation_id'], action['frame'],
                                                   target_detector=_entity_detector_callable())
            if verification.get('status') != 'matched':
                state['input_guard_reason'] = 'preview_changed_before_confirm'
                return False
            fresh_point = observed.get('rotate_confirm_point')
        else:
            fresh_point = observed.get('rotate_cancel_point')
    elif observed.get('scene') == 'event_entry':
        if observed.get('event_type') != expected.get('event_type'):
            state['input_guard_reason'] = 'entry_changed_before_input'
            return False
        fresh_point = observed.get('click')
    elif observed.get('scene') == 'rest_area':
        fresh_point = observed.get('next_point')
    elif observed.get('scene') == ITEM_REPLACEMENT:
        fresh_point = fresh_discard_point(expected, observed)
    elif observed.get('scene') in {'rotate_preview', 'shop', 'battle_formation', 'battle_victory',
                                  'event_result', 'reward_obtained'}:
        fresh_point = observed.get('click', fresh_point)
    elif observed.get('scene') in {'event_card_selection', 'battle_reward_selection'}:
        old_cards = [(round(r['point'][0] / 20), bool(r.get('selected'))) for r in expected.get('cards', [])]
        new_cards = [(round(r['point'][0] / 20), bool(r.get('selected'))) for r in observed.get('cards', [])]
        if old_cards != new_cards:
            return False
    elif observed.get('scene') == 'event_options':
        old_options = [(r.get('group'), r.get('state')) for r in expected.get('event_options', [])]
        new_options = [(r.get('group'), r.get('state')) for r in observed.get('event_options', [])]
        if old_options != new_options:
            return False
    if not isinstance(fresh_point, (list, tuple)) or len(fresh_point) != 2:
        return False
    x, y = map(int, fresh_point)
    if not 0 <= x < 1280 or not 0 <= y < 720:
        raise ValueError('input_point_out_of_client')
    state['input_inflight'] = dict(point=[x, y], at=time.time(), scene=observed['scene'],
                                   action_id=action.get('action_id') if action else None,
                                   intent=_jsonable(intent), transaction=_jsonable(action))
    if logger.is_debug_enabled():
        _frame(state, fresh, 'before_input')
    _cancel_check()
    await _click_owned(state, app, x, y)
    _cancel_check()
    state['input_inflight'] = None
    state.pop('input_guard_reason', None)
    _log(state, 'input', point=[x, y], scene=observed['scene'],
         action=intent.get('action') if intent else None)
    return True


def _hud_unchanged(first, second):
    return all(first.get(key) == second.get(key) for key in HUD_KEYS)


def _inspiration_consistency(layout, hud):
    """Free sprites cannot exceed the actual HUD's uncollected total.

    The boss may swallow inspiration, so fewer free sprites are valid.
    """
    collected, total = hud.get('collected_count'), hud.get('inspiration_total')
    if type(collected) is not int or type(total) is not int or not 0 <= collected <= total:
        return dict(valid=False, reason='inspiration_hud_unresolved')
    occupants = {(row.get('face'), row.get('row'), row.get('col'))
                 for row in layout.get('cells', []) if row.get('occupant') == 'inspiration'}
    count = max(len(occupants), len(layout.get('inspiration_cells') or []))
    upper_bound = total - collected
    return dict(valid=count <= upper_bound, free_count=count, upper_bound=upper_bound,
                reason='inspiration_count_exceeds_hud' if count > upper_bound else '')


def _accept_scan_candidate(state, hud, image=None):
    candidate = state.get('scan_candidate') or {}
    consistency = _inspiration_consistency(candidate, hud)
    state['inspiration_consistency'] = consistency
    if not consistency['valid']:
        signature = [hud.get(key) for key in HUD_KEYS]
        retry = state.get('inspiration_conflict_retry') or {}
        attempts = retry.get('attempts', 0) if retry.get('hud_signature') == signature else 0
        _log(state, 'scan_inspiration_conflict', evidence=consistency, rescan_attempts=attempts)
        if consistency['reason'] == 'inspiration_hud_unresolved' or attempts >= 1:
            _stop(state, consistency['reason'], image)
        else:
            _invalidate(state, consistency['reason'])
            state['inspiration_conflict_retry'] = dict(hud_signature=signature, attempts=attempts + 1)
            _phase(state, 'scan_turn')
        return False
    state.pop('inspiration_conflict_retry', None)
    state['layout'] = state.pop('scan_candidate')
    state['layout']['inspiration_consistency'] = deepcopy(consistency)
    desktop_board.remember_board(state)
    return True


async def _scan_turn(state, app, state_store, event_bus, hud):
    if hud is None:
        return
    state.pop('resume_after_reward', None)
    _adopt_plane(state, hud)
    if state['turns_completed'] >= state['safety_round_limit']:
        _stop(state, 'safety_round_limit_reached')
        return
    if _quotas_exhausted(hud):
        _enemy_wait(state, actions_exhausted=True)
        return
    if hud['rounds_remaining'] == 0:
        _enemy_wait(state)
        return
    started = time.monotonic()
    try:
        board = await _owned(asyncio.to_thread(app.controller.bridge.read_deep_dive_board))
    except TargetRuntimeError as error:
        if error.code == 'deep_dive_board_busy':
            return
        raise
    _cancel_check()
    if any(board['turn'][key] != hud[key] for key in TURN_FIELDS):
        state['hud_stable'] = 0
        state.pop('hud_signature', None)
        return
    if board['size'] not in SUPPORTED_CUBE_SIZES:
        _stop(state, '关卡内移动和层转规划仅支持三阶、四阶和五阶魔方')
        return
    distance = board['turn'].get('move_distance')
    if type(distance) is not int or distance < 1:
        _stop(state, '当前移动距离不可确认')
        return
    layout = layout_from_board(board)
    if not layout['layout_complete'] or layout['singularity_cell'] is None:
        _stop(state, 'native_board_not_ready')
        return
    if any(obj['type'] == 'inspiration' and obj['quantity'] != 1
           for cell in layout['cells'] for obj in cell.get('objects', ())):
        _stop(state, 'unsupported_inspiration_stack')
        return
    _progress_ledger(state, hud)
    state['scan_epoch'] += 1
    state.update(scan_start_hud=deepcopy(hud), input_owner=None, known_cells=layout['known_cells'],
                 layout=None, plan=None, operation_frame=None)
    snapshot = _remember_json(state, f"scans/{state['scan_epoch']:04d}/layout.json", layout)
    state['recognition_elapsed_sec'] = time.monotonic() - started
    state['latest_scan'] = dict(status=layout['status'], recognition_backend='bridge',
                                known_cells=layout['known_cells'], json_path=snapshot,
                                total_elapsed_sec=state['recognition_elapsed_sec'])
    state['post_scan_recognition_elapsed_sec'] = 0.
    state['scan_candidate'] = _compact_layout(layout, state)
    state.pop('hud_signature', None)
    state['hud_stable'] = 0
    _phase(state, 'accept_scan')


async def _plan(state, state_store, event_bus):
    if (state['layout'].get('coordinate_frame') != 'native_board'
            and (state.get('wide_reference') or {}).get('status') != 'ready'):
        _stop(state, 'wide_reference_required_before_planning')
        return
    hud = state['hud']
    recovery = state.get('node_event_rotation')
    if recovery:
        layout = state['layout']
        before = recovery['turn']
        same_plane = ((layout.get('native_board') or {}).get('map_id') == recovery['map_id']
                      and hud['plane_index'] == before['plane_index'])
        if same_plane and _next_round_confirmed(before, hud):
            state.pop('node_event_rotation')
            _next_player_round(state, hud, 'node_event_recovered_before_rotation')
            return
        if not same_plane or any(hud[key] != before[key] for key in TURN_FIELDS):
            _stop(state, 'node_event_recovery_board_changed')
            return
        size = layout['size']
        actor = cell_to_slot(layout['player_cell'], cube_size=size)
        rotation_id = geometry(size).actor_rotations[actor][0]
        _begin_planned_action(state, rotation_dict(rotation_id, actor, cube_size=size))
        state['pending_action']['node_event_recovery'] = True
        state.pop('node_event_rotation')
        _log(state, 'node_event_recovery_rotation', rotation_id=int(rotation_id))
        return
    layout = deepcopy(state['layout'])
    consistency = _inspiration_consistency(layout, hud)
    if not consistency['valid']:
        state['inspiration_consistency'] = consistency
        _stop(state, consistency['reason'])
        return
    quota = dict(rounds_remaining=hud['rounds_remaining'], moves_left=max(0, hud['moves_total']-hud['moves_used']),
                 rotations_left=max(0, hud['rotations_total']-hud['rotations_used']),
                 collected_count=state['collected_count'], move_distance=layout.get('move_distance', 1))
    layout['planning_state'] = quota
    state['input_owner'] = None
    state['strategy'] = normalize_run_strategy(state.get('strategy', ENCOUNTER_THEN_INSPIRATION))
    await _save(state, state_store, event_bus)
    cancellation = threading.Event()
    def cancel():
        return cancellation.is_set() or is_current_task_cancel_requested()
    result = await _owned(asyncio.to_thread(plan_current_state, layout,
                                             strategy=state['strategy'],
                                             rounds_remaining=quota['rounds_remaining'],
                                             moves_left=quota['moves_left'], rotations_left=quota['rotations_left'],
                                             collected_count=quota['collected_count'],
                                             time_budget_sec=state['planning_time_budget_sec'], cancel_check=cancel,
                                             realtime=True),
                          cancellation)
    _cancel_check()
    result = _jsonable(result)
    result['snapshot_version'] = directed.snapshot_version(_snapshot(state))
    # Supplemental recognition can rebind an executable primitive to a newer
    # map. Its original probability and move sequence still describe this map.
    result['evidence_version'] = dict(result['snapshot_version'])
    snapshot = _remember_json(state, f"plans/{state['scan_epoch']:04d}.json", result)
    state['latest_plan'] = dict(status=result.get('status'), metrics=result.get('metrics'),
                                solver=result.get('solver'), computation_elapsed_sec=result.get('computation_elapsed_sec'),
                                next_action=result.get('next_action'), json_path=snapshot)
    if result.get('status') == 'waiting_enemy':
        _enemy_wait(state, actions_exhausted=True)
        return
    if not result.get('success') or result.get('status') != 'solved' or not result.get('next_action'):
        _stop(state, 'planning_not_actionable:' + str(result.get('reason', result.get('status'))))
        return
    # The inspector must not interrupt a valid first action when an optional
    # solver trace is absent or uses a different representation.
    try:
        result['encounter_route'] = _encounter_route(result, layout)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        result['encounter_route'] = None
    state['plan'] = result
    primitive = result['next_action']
    required = check_required_cells(state['layout'], primitive)
    if not required['ready']:
        if state.get('observation_backend') == 'bridge':
            _stop(state, 'native_board_required_cells_unresolved')
            return
        state['required_cells'] = required['required_cells']
        state['required_cell_votes'] = {}
        state['required_reference_stability'] = {}
        _phase(state, 'supplement_cells')
        return
    _begin_planned_action(state, primitive)


def _encounter_route(plan, layout):
    """Count current-turn moves only when the final destination is the observed boss tile."""
    sequence = plan.get('player_turn_actions') or []
    if not plan.get('player_turn_terminal') or not sequence or sequence[-1].get('kind') != 'move':
        return None
    size = layout.get('size', 3)
    actor = cell_to_slot(layout['player_cell'], cube_size=size)
    boss = cell_to_slot(plan['boss_cell'], cube_size=size)
    moves = rotations = cells = 0
    for primitive in sequence:
        if primitive['kind'] == 'move':
            start, end = primitive['origin'], primitive['destination']
            if cell_to_slot(start, cube_size=size) != actor or start['face'] != end['face']:
                return None
            actor = cell_to_slot(end, cube_size=size)
            moves += 1
            cells += abs(start['row'] - end['row']) + abs(start['col'] - end['col'])
        elif primitive['kind'] == 'rotate_layer':
            permutation = geometry(size).rotations[primitive['rotation_id']]
            actor, boss = int(permutation[actor]), int(permutation[boss])
            rotations += 1
        else:
            return None
    return dict(moves=moves, cells=cells, rotations=rotations) if actor == boss and cells else None


def _begin_planned_action(state, primitive):
    hud = state['hud']
    layout = state['layout']
    cube_size = layout.get('size', 3)
    actor = cell_to_slot(layout['player_cell'], cube_size=cube_size)
    snapshot = _snapshot(state)
    if primitive['kind'] == 'move':
        if cell_to_slot(primitive['origin'], cube_size=cube_size) != actor:
            raise ValueError('planned_actor_mismatch')
        destination = cell_to_slot(primitive['destination'], cube_size=cube_size)
        action = directed.begin_move(destination, actor, snapshot)
    elif primitive['kind'] == 'rotate_layer':
        action = directed.begin_layer_rotation(primitive['rotation_id'], actor, snapshot)
    else:
        raise ValueError('unsupported_planned_primitive')
    action['before_hud'] = deepcopy(hud)
    state['pending_action'] = _jsonable(action)
    state['pose_epoch'] += 1
    _phase(state, 'operation')
    board = state.get('desktop_board')
    if board and state.get('plan'):
        candidate = _summary(state, for_desktop=True).get('current_plan')
        if candidate:
            state['desktop_plan'] = dict(desktop_board.compact_plan(candidate), source_key=board['source_key'],
                                         plane_index=board['plane_index'])


def _native_action_parameters(state, action):
    layout = state['layout']
    cube_size = layout.get('size', 3)
    actor = action['expected_actor_slot']
    parameters = dict(map_id=layout['native_board']['map_id'], cube_size=cube_size,
                      move_distance=layout.get('move_distance', 1),
                      actor=native_cell_for_slot(actor, cube_size=cube_size), turn=action['before_hud'])
    if action['kind'] == 'move':
        parameters.update(native_cell_for_slot(action['destination_slot'], cube_size=cube_size))
    else:
        parameters['face'] = _rotation_destination(layout, action)['face']
    return parameters


async def _begin_node(state, app, image, observation, action):
    kind = observation.get('event_type')
    if kind not in {'empty', 'shop', 'battle', 'elite_battle', 'boss_battle', 'healing', 'item', 'vortex'}:
        _stop(state, 'unsupported_node_entry:' + str(kind), image)
        return
    occupant = action.get('target_occupant')
    boss_target = occupant == 'singularity'
    if boss_target != (kind == 'boss_battle'):
        _stop(state, 'boss_target_entry_mismatch', image)
        return
    expected = action.get('target_node_kind') or NODE_EVENT_TYPES.get(action.get('target_icon_id'))
    if occupant not in ('singularity', 'inspiration') and expected and expected != kind:
        _stop(state, 'target_node_entry_type_mismatch', image)
        return
    owner = 'player_move_encounter' if boss_target else 'player_move_node'
    native_layout = state['layout'].get('coordinate_frame') == 'native_board'
    if observation.get('source') == 'bridge':
        observed, _ = await _read_bridge_observation(state, app)
        if _terminal(state, None, observed) or observed['scene'] != 'event_entry' or observed['event_type'] != kind:
            return
    elif native_layout:
        fresh, observed = await _capture(app, _family(state))
        if _terminal(state, fresh, observed) or not observed.get('valid'):
            return
        if (boss_target and observed.get('event_type') != kind
                and observed.get('scene') in {'event_entry', 'ambiguous_event_entry'}):
            # The polling path can establish this title from OCR. Read the
            # fresh card too before authorizing the native confirmation.
            raw_hud = await _read_runtime_hud(app, fresh, _RUN_OCR.get(), observed)
            observed = enrich_observation(observed, raw_hud)
        if observed.get('scene') != 'event_entry' or observed.get('event_type') != kind:
            return

    if native_layout:
        status = await _execute_native_action(app, 'confirm_move', **_native_action_parameters(state, action))
        if status == 'waiting':
            return
        if status != 'submitted':
            raise RuntimeError('unexpected_native_move_confirmation:' + status)
        observation = dict(observation, native_entry_submitted=True)
        action['selection_evidence'] = 'native_selected_destination'
    elif not await _fresh_click(state, app, observation['click'], observation, image):
        return

    context = create_context(kind, owner, business_monotonic(time.monotonic), source_action_id=action['action_id'],
                             resume='plane_transition' if boss_target else 'verify_move', observation=observation)
    context['last_player_action'] = _last_action(action['before_hud'], 'move')
    if native_layout:
        context['native_entry_submitted'] = True
        if owner == 'player_move_node' and observation.get('source') == 'bridge':
            context['entry_event_check'] = {}
        if kind in {'healing', 'vortex'} and occupant == 'none' and observation.get('source') == 'bridge':
            context['node_event_probe'] = {}
    state['event_stack'].append(context)
    state['pending_action']['phase'] = 'node_entered'
    _phase(state, 'event_dispatch')
    _log(state, 'node_entered', event_type=kind, owner=owner, action_id=action['action_id'],
         destination_slot=action.get('destination_slot'), target_occupant=occupant,
         native_cell=(action.get('binding') or {}).get('native_cell'),
         native_entry_submitted=context.get('native_entry_submitted', False))


async def _operate_native(state, app, image, observation, action):
    if action['snapshot_version'] != directed.snapshot_version(_snapshot(state)):
        _stop(state, 'stale_layout', image)
        return
    if business_monotonic(time.monotonic) - action['started'] > 90:
        _stop(state, 'directed_operation_timeout:' + action['phase'], image)
        return
    if not observation.get('valid'):
        state['scene_stable'] = 0
        return
    scene = observation['scene']
    if action['phase'] == 'move_selection_wait':
        if scene == 'event_entry' and _stable_scene(state, observation):
            await _begin_node(state, app, image, observation, action)
        elif scene != 'event_entry':
            state['scene_stable'] = 0
        return
    preview = action['phase'] == 'rotation_preview_wait'
    if not ((scene in PLAYER_BOARD_SCENES and observation.get('player_turn'))
            or (preview and scene == 'rotate_preview')):
        return
    commands = {'move': 'prepare_move', 'rotate': 'prepare_rotate'}
    command = 'confirm_rotate' if preview else commands[action['kind']]
    parameters = _native_action_parameters(state, action)
    status = await _execute_native_action(app, command, **parameters)
    if status == 'waiting':
        return
    if status == 'mode_changed':
        state['pose_epoch'] += 1
    elif status == 'move_selected':
        action['phase'] = 'move_selection_wait'
        action['binding'] = dict(native_cell={key: parameters[key] for key in ('face', 'row', 'col')},
                                 destination_slot=action['destination_slot'], source='bridge')
    elif status == 'rotation_previewed':
        action['phase'] = 'rotation_preview_wait'
    elif status == 'submitted' and preview:
        action.update(phase='outcome_wait', submitted=True,
                      preview_evidence=dict(status='matched', source='bridge', next_face=parameters['face']))
        _phase(state, 'operation_outcome')
    else:
        _stop(state, 'native_operation:' + status, image)
        return
    action['evidence'].append(dict(source='bridge', command=command, status=status, at=time.time()))
    _remember_json(state, f"operations/{action['action_id']}/action.json", action)


async def _operation(state, app, image, observation):
    action = state.get('pending_action')
    if action is None:
        raise RuntimeError('missing_directed_transaction')
    if state['layout'].get('coordinate_frame') == 'native_board':
        await _operate_native(state, app, image, observation, action)
        return
    working = deepcopy(action)
    step = directed.advance_operation(working, image, observation, _snapshot(state),
                                     target_detector=_entity_detector_callable())
    status = step['status']
    if status == 'blocked':
        state['pending_action'] = _jsonable(working)
        _stop(state, step.get('reason', 'directed_operation_blocked'), image)
        return
    if status == 'input_requested':
        if await _fresh_click(state, app, step['point'], observation, image, action=working, intent=step):
            if step.get('action') in {'open_move', 'open_rotate', 'open_reference_rotate'}:
                state['pose_epoch'] += 1
                working.setdefault('view_transitions', []).append(dict(
                    view_epoch=state['pose_epoch'], from_scene=observation['scene'],
                    action=step['action'], at=time.time(), hud=deepcopy(working['before_hud'])))
            state['pending_action'] = _jsonable(working)
            if working.get('frame'):
                state['operation_frame'] = _jsonable(working['frame'])
            _remember_json(state, f"operations/{working['action_id']}/action.json", working)
        return
    state['pending_action'] = _jsonable(working)
    if status == 'entry_selected':
        await _begin_node(state, app, image, observation, working)
    elif status == 'outcome_pending':
        _phase(state, 'operation_outcome')


def _action_outcome(state, image, observation, hud):
    action = state.get('pending_action')
    if action is None:
        _invalidate(state, 'missing_outcome_transaction')
        _phase(state, 'scan_turn')
        return
    before = action['before_hud']
    kind = action['kind']
    expected_spent = 'moves_used' if kind == 'move' else 'rotations_used'
    other_spent = 'rotations_used' if kind == 'move' else 'moves_used'
    last_player_action = _last_action(before, kind)
    recovery_rotation = (kind == 'rotate' and action.get('node_event_recovery') and action.get('submitted')
                         and (action.get('preview_evidence') or {}).get('status') == 'matched')
    enemy = observation.get('scene') == 'enemy_turn'
    boss_entry = observation.get('scene') == 'event_entry' and observation.get('event_type') == 'boss_battle'
    if (enemy or boss_entry) and (last_player_action or recovery_rotation or action.get('event_quota_options')):
        _commit_action(state, dict(accepted_stage=observation['scene'],
                                   bound_target=kind == 'move', verified_preview=kind == 'rotate'))
        _enemy_wait(state, before=before, observed=True)
        return
    if hud is None:
        return
    if hud['plane_index'] != before['plane_index']:
        _stop(state, 'unexpected_plane_during_action_outcome', image)
        return
    player_board = observation.get('scene') == 'board' and observation.get('player_turn')
    quota_changed = bool(action.get('event_quota_options'))
    if quota_changed and 'rounds_used' not in before:
        native_turn = ((state.get('layout') or {}).get('native_board') or {}).get('turn') or {}
        before = dict(before, rounds_used=native_turn.get('rounds_used'))
    receipt = action.get('move_receipt')
    delta = _round_delta(before, hud)
    # verify_move is reached when the node's event and rewards have closed.
    move_returned = state.get('phase') == 'verify_move' and kind == 'move' and player_board and bool(receipt)
    if move_returned and (observation.get('map_id') != receipt['map_id']
                          or hud['moves_used'] > hud['moves_total']
                          or hud['rotations_used'] > hud['rotations_total']):
        return  # Require settled counters from the map that accepted the move.
    next_round = (player_board and (move_returned or last_player_action or recovery_rotation or quota_changed)
                  and _next_round_confirmed(before, hud, allow_remaining=not quota_changed))
    if not (next_round or move_returned and delta == 0):
        if hud[expected_spent] != before[expected_spent] + 1 or delta not in (None, 0):
            return
        if hud[other_spent] != before[other_spent]:
            _stop(state, 'action_quota_changed_unexpectedly', image)
            return
    evidence = dict(registered_selection=True, verified_preview=kind == 'rotate')
    if next_round:
        evidence['new_round'] = hud
    else:
        evidence.update(quota=hud, node_completed=kind == 'move')
    if move_returned:
        evidence['move_receipt'] = receipt
    _commit_action(state, evidence)
    _progress_ledger(state, hud)
    if next_round and hud['rounds_remaining'] > 0:
        _next_player_round(state, hud, 'action_outcome')
    elif next_round or _quotas_exhausted(hud):
        _enemy_wait(state, before=before, actions_exhausted=not next_round)
    else:
        _invalidate(state, 'own_action_completed')
        _phase(state, 'scan_turn')


async def _direct_boss_formation_cell(state, app, observation, *, map_id=None):
    if map_id is None:
        map_id = ((state.get('layout') or {}).get('native_board') or {}).get('map_id')
    if map_id is None:
        return None
    if not is_formation_page(observation) or not _stable_scene(state, observation):
        return None
    try:
        board = await _owned(asyncio.to_thread(app.controller.bridge.read_deep_dive_board))
    except TargetRuntimeError as error:
        if error.code in {'deep_dive_board_busy', 'deep_dive_board_unavailable', 'deep_dive_turn_unavailable'}:
            return None
        raise
    if (board.get('map_id') != map_id or
            board['turn']['plane_index'] != state['plane_index'] or
            board['turn']['moves_left'] != 0 or board['turn']['rotations_left'] != 0):
        return None
    # When the singularity reaches the player, the client can open formation
    # directly after the final action, skipping the encounter card.
    actors = {obj['type']: {key: obj[key] for key in ('face', 'row', 'col')}
              for obj in board['objects'] if obj['type'] in {'player', 'singularity'}}
    player = actors.get('player')
    return player if player == actors.get('singularity') else None


async def _boss_formation_after_reward(state, app, observation, context):
    action = state.get('pending_action') or {}
    destination = (action.get('binding') or {}).get('native_cell')
    if not (context['owner'] == 'player_move_node' and context.get('last_player_action')
            and context['phase'] == 'battle_rewards' and context.get('victory')
            and destination and action.get('kind') == 'move'
            and action['action_id'] == context.get('source_action_id')):
        return False
    return destination == await _direct_boss_formation_cell(state, app, observation)


def _formation_level(observation):
    return observation.get('formation_level_id') or (observation.get('native') or {}).get('subject_id')


def _handoff_to_enemy_boss_formation(state, observation, **evidence):
    battle_level = _formation_level(observation)
    _commit_action(state, dict(accepted_stage='enemy_boss_formation', **evidence))
    _invalidate(state, 'enemy_boss_formation')
    now = business_monotonic(time.monotonic)
    context = create_context('boss_battle', 'enemy_move_encounter', now, resume='plane_transition')
    if battle_level is not None:
        context['battle_level'] = battle_level
    state['event_stack'].append(context)
    _phase(state, 'event_dispatch')
    state['phase_started'] = now
    _log(state, 'enemy_boss_formation_confirmed', level_id=battle_level)


async def _battle_node_consumed_after_reward(state, app, observation, context, now):
    """A normal battle node can resolve through rewards before formation opens."""
    reward = context.get('reward') or {}
    action = state.get('pending_action') or {}
    destination = (action.get('binding') or {}).get('native_cell')
    if not (context['event_type'] in {'battle', 'elite_battle'} and context['owner'] == 'player_move_node'
            and context['phase'] == 'entry_wait' and reward.get('seen') and reward.get('between')
            and now - reward['progress_at'] >= 5 and context.get('native_entry_submitted')
            and action.get('kind') == 'move' and context.get('source_action_id') == action.get('action_id')
            and destination and observation.get('scene') == 'board' and observation.get('player_turn')
            and _stable_scene(state, observation)):
        return False
    try:
        board = await _owned(asyncio.to_thread(app.controller.bridge.read_deep_dive_board))
    except TargetRuntimeError as error:
        if error.code in {'deep_dive_board_busy', 'deep_dive_board_unavailable', 'deep_dive_turn_unavailable'}:
            return False
        raise
    before = action['before_hud']
    turn = board['turn']
    map_id = state['layout']['native_board']['map_id']
    if board['map_id'] != map_id or turn['plane_index'] != before['plane_index']:
        return False
    delta = _round_delta(before, turn)
    same_round = delta == 0 or (delta is None and turn['rounds_remaining'] == before['rounds_remaining'])
    same_round_move = (same_round
                       and turn['moves_used'] == before['moves_used'] + 1
                       and turn['rotations_used'] == before['rotations_used'])
    next_round = _last_action(before, 'move') and _next_round_confirmed(before, turn)
    if not (same_round_move or next_round):
        return False
    receipt = action.get('move_receipt') or {}
    trace = observation.get('move_event_trace') or {}
    trace_active = trace.get('status') == 'active'
    if trace_active and not _event_trace_idle(trace):
        return False
    # The enemy turn can rearrange the cube after the last move. Use the move
    # receipt and the settled new round before checking the old coordinates.
    if (next_round and delta == 1 and turn['rounds_remaining'] > 0
            and receipt.get('map_id') == map_id and receipt.get('native_cell') == destination
            and trace_active and trace.get('map_id') == map_id
            and trace.get('round') == turn['rounds_used']
            and trace.get('moves') == trace.get('rotations') == 0):
        return True
    face, row, col = (destination[key] for key in ('face', 'row', 'col'))
    node = board['faces'][face - 1]['rows'][row - 1][col - 1]
    return node['type'] == 'empty' and any(
        obj.get('type') == 'player' and all(obj.get(key) == value for key, value in destination.items())
        for obj in board['objects']
    )


def _event_trace_quiet(trace):
    return (trace.get('pending_rewards') == 0
            and all(trace.get(flag) is False for flag in ('network_busy', 'role_moving', 'option_panel_visible',
                                                          'option_controls_visible', 'awaiting_reward_trigger')))


def _event_trace_idle(trace):
    return trace.get('need_start_round') is False and _event_trace_quiet(trace)


async def _recover_missing_node_event(state, app, context, observation, hud, now):
    probe = context.get('node_event_probe')
    if probe is None or context['flow'].get('event_seen'):
        return False
    trace = observation.get('move_event_trace') or {}
    if trace.get('status') != 'active' or trace.get('response_tracking') is not True:
        probe.pop('quiet_since', None)
        return False
    move = state.get('pending_action') or {}
    destination = (move.get('binding') or {}).get('native_cell')
    if not destination or move.get('action_id') != context['source_action_id']:
        return False
    refresh = probe.get('vortex_refresh')
    if refresh:
        outcome = trace.get('vortex_recovery_outcome')
        if trace.get('vortex_recovery_request') != refresh['request'] or outcome == 'refresh_pending':
            return False
        if outcome != refresh.get('outcome'):
            refresh['outcome'] = outcome
            _log(state, 'vortex_refresh_result', request=refresh['request'], outcome=outcome, native_cell=destination)
        if outcome != 'round_end':
            return False
        hud = refresh['hud']
        _confirm_missing_node_event(state, context, destination, refresh['request'], hud, 'round_end')
        _enemy_wait(state, before=hud, actions_exhausted=True)
        return True

    # Requests are collected after the verified move submission and matched to this cell.
    coord = '{row}:{col}:{face}'.format(**destination)
    for row in trace.get('records', ()):
        if row.get('coord') != coord:
            continue
        stage, protocol = row.get('stage'), row.get('protocol')
        sequence = row.get('sequence')
        if protocol == 'cube.move':
            if stage == 'send' and type(sequence) is int:
                probe['move_request'] = sequence
            elif (stage == 'callback_returned' and 'move_request' in probe
                  and row.get('request') == probe['move_request']):
                probe['move_finished'] = True
        if protocol != 'cube.event' or 'move_request' not in probe:
            continue
        if stage == 'send' and type(sequence) is int:
            probe.update(request=sequence, response=False, callback_finished=False)
            probe.pop('quiet_since', None)
        elif 'request' in probe and row.get('request') == probe['request']:
            if row.get('event_id'):
                probe['saw_event'] = True
            if stage == 'response_received':
                probe['response'] = row.get('response_code') in {None, 'ok', '0'}
            elif stage == 'callback_returned':
                probe['callback_finished'] = True

    player = trace.get('player') or {}
    if (trace.get('option_event_id') or trace.get('option_panel_visible') or player.get('event_id')
            or trace.get('pending_rewards') or trace.get('awaiting_reward_trigger')):
        probe['saw_event'] = True
    before = move['before_hud']
    map_id = ((state.get('layout') or {}).get('native_board') or {}).get('map_id')
    idle = (observation['scene'] == 'board' and observation.get('player_turn') is True
            and trace.get('need_start_round') is False)
    template_id = player.get('template_id')
    round_end = (context['event_type'] == 'vortex' and observation['scene'] == 'unknown'
                 and trace.get('panel_url') == 'UI/CubeRogue/Main/CubeRogueMain'
                 and trace.get('need_start_round') is True and trace.get('need_trigger_round_end') is True
                 and type(template_id) is int and template_id > 0
                 and type(trace.get('round')) is int and trace['round'] == hud.get('rounds_used')
                 and trace.get('moves') == hud.get('moves_used') == hud.get('moves_total')
                 and trace.get('rotations') == hud.get('rotations_used') == hud.get('rotations_total'))
    if not (probe.get('move_finished') and probe.get('response') and probe.get('callback_finished')
            and not probe.get('saw_event') and (idle or round_end) and _event_trace_quiet(trace)
            and type(map_id) is int and map_id > 0 and observation.get('map_id') == map_id
            and trace.get('map_id') == map_id
            and all(player.get(key) == value for key, value in destination.items())
            and all(type(hud.get(key)) is int for key in HUD_KEYS)
            and all(hud[key] == before[key] for key in TURN_FIELDS if key != 'moves_used')
            and hud['moves_used'] == before['moves_used'] + 1):
        probe.pop('quiet_since', None)
        return False
    if now - probe.setdefault('quiet_since', now) < 2.0:
        return False

    if round_end:
        status = await _execute_native_action(
            app, 'recover_missing_vortex', **destination, map_id=map_id, round=trace['round'],
            move_request=probe['move_request'], event_request=probe['request'], template_id=template_id)
        if status == 'submitted':
            probe['vortex_refresh'] = dict(request=probe['request'], hud=hud)
            context['flow']['vortex_progress_at'] = now
            state['phase_started'] = now
            _log(state, 'vortex_refresh_requested', request=probe['request'], native_cell=destination)
        return False

    rotate = hud['rotations_used'] < hud['rotations_total']
    _confirm_missing_node_event(state, context, destination, probe['request'], hud, 'rotate' if rotate else 'restart')
    turn = {key: hud[key] for key in (*TURN_FIELDS, 'rounds_used') if key in hud}
    if rotate:
        state['node_event_rotation'] = dict(map_id=map_id, turn=turn)
        _invalidate(state, 'node_event_missing')
        _phase(state, 'scan_turn')
    else:
        state['node_event_restart'] = dict(map_id=map_id, turn=turn, submitted=[])
        _phase(state, 'node_event_restart')
    return True


def _confirm_missing_node_event(state, context, destination, request, hud, recovery):
    state['event_stack'].pop()
    state['event_history'].append(dict(context_id=context['context_id'], event_type=context['event_type'],
                                       owner=context['owner'], source_action_id=context['source_action_id'],
                                       outcome='node_event_missing', request=request))
    _commit_action(state, dict(quota=hud, registered_selection=True, node_event_missing=True))
    _progress_ledger(state, hud)
    _log(state, 'node_event_missing', native_cell=destination, request=request, recovery=recovery)


def _apply_entered_node_event(state, context, resolved, now):
    expected = context['event_type']
    actual = resolved['event_type']
    if actual != expected:
        boss = actual == 'boss_battle'
        updated = create_context(actual, 'player_move_encounter' if boss else context['owner'], now,
                                 source_action_id=context['source_action_id'],
                                 resume='plane_transition' if boss else context['resume'],
                                 observation={'native_entry_submitted': True})
        updated.update(context_id=context['context_id'], started=context['started'],
                       last_player_action=context['last_player_action'], native_entry_submitted=True,
                       trace=context['trace'])
        state['event_stack'][-1] = context = updated
    context.pop('entry_event_check', None)
    context['desktop_event_id'] = resolved.get('event_id')
    if actual in BATTLES:
        context['battle_level'] = resolved['level_id']
    _log(state, 'node_event_reclassified' if actual != expected else 'node_event_confirmed',
         expected_event_type=expected, source_action_id=context['source_action_id'], **resolved)
    return context


async def _events(state, app, image, observation, hud=None):
    context = state['event_stack'][-1]
    desktop_choice.observe(state, context, {})
    now = business_monotonic(time.monotonic)
    if 'entry_event_check' in context and observation.get('resolved_node_event'):
        context = _apply_entered_node_event(state, context, observation['resolved_node_event'], now)
    if await _recover_missing_node_event(state, app, context, observation, hud or {}, now):
        return
    flow = context['flow']
    pending = flow.get('vortex_pending') or {}
    formation_level = _formation_level(observation)
    formation_seen = is_formation_page(observation)
    move = state.get('pending_action') or {}
    if (context['event_type'] == 'vortex' and pending.get('kind') == 'option_submit'
            and pending.get('battle_level') and formation_seen and formation_level is not None
            and _stable_scene(state, observation)):
        if formation_level != pending['battle_level']:
            _stop(state, 'vortex_battle_level_mismatch', image)
            return
        desktop_choice.option_battle_confirmed(state, context, pending)
        flow.pop('vortex_pending')
        flow.update(vortex_submitted=True, vortex_progress_at=now)
        if pending['native'].get('subject_id') is not None:
            flow['vortex_submitted_event_id'] = pending['native']['subject_id']
        child = create_context('battle', 'vortex_sub_battle', now, source_action_id=context['source_action_id'])
        child['battle_level'] = pending['battle_level']
        if pending.get('next_event_id'):
            flow['vortex_next_event_id'] = child['next_event_id'] = pending['next_event_id']
        state['event_stack'].append(child)
        _log(state, 'vortex_battle_started', level_id=pending['battle_level'],
             choice_id=pending['native']['id'])
        return
    if (context['phase'] == 'entry_wait' and context['owner'] == 'player_move_node'
            and context['event_type'] in {'battle', 'elite_battle'} and context.get('last_player_action')
            and formation_seen and formation_level is not None and observation.get('formation_boss_encounter') is True
            and move.get('kind') == 'move' and move['action_id'] == context.get('source_action_id')):
        if _stable_scene(state, observation):
            state['event_stack'].pop()
            _handoff_to_enemy_boss_formation(state, observation, node_completed=True)
        return
    if (context.get('battle_level') and context['phase'] == 'entry_wait' and formation_seen
            and formation_level is not None and formation_level != context['battle_level']):
        if _stable_scene(state, observation):
            reason = ('boss_formation_level_mismatch' if context['event_type'] == 'boss_battle'
                      else 'vortex_battle_level_mismatch' if context['owner'] == 'vortex_sub_battle'
                      else 'node_battle_level_mismatch')
            _stop(state, reason, image)
        return
    if (context['event_type'] in {'battle', 'elite_battle', 'boss_battle'}
            and context['phase'] == 'entry_wait'
            and (observation.get('native') or {}).get('kind') == 'formation_leave'):
        await _settle_shortage(state, app, image, observation, phase='formation_shortage_settlement')
        return
    working = deepcopy(context)
    if state.get('battle_retry_limit'):
        working['battle_retry_limit'] = state['battle_retry_limit']
    if working['event_type'] == 'shop':
        working['shop_policy'] = state.get('shop_policy') or normalize_shop_policy()
    direct_boss = await _boss_formation_after_reward(state, app, observation, context)
    if await _battle_node_consumed_after_reward(state, app, observation, context, now):
        observation = dict(observation, move_node_returned=True)
    step = ({'status': 'completed'} if direct_boss else
            advance_context(
                working, observation, now, event_option_policy=state.get('event_option_policy'),
                battle_timeout_sec=state.get('battle_timeout_sec', DEFAULT_BATTLE_TIMEOUT_SEC),
            ))
    desktop_choice.accepted(state, context, working, observation)
    desktop_choice.observe(state, working, observation)
    if step['status'] == 'input_requested':
        if 'native' in step:
            target = step['native']
            if (step['action'] == 'battle_start' and state.get('interval_policy', {}).get('fixed_party')
                    and not state.get('initial_party') and len(observation.get('battle_party') or []) != 5):
                _stop(state, 'initial_deep_dive_party_unverified', image)
                return
            status = await _execute_native_choice(app, target)
            if status in {'applied', 'submitted'}:
                desktop_choice.submitted(state, working, target)
                if status == 'submitted' and target['kind'] == 'options':
                    _record_quota_option(state, working, observation, target)
                if step['action'] in {'battle_start', 'battle_retry_confirm'}:
                    state['phase_started'] = now
                if (step['action'] == 'battle_start' and status == 'submitted'
                        and state.get('interval_policy', {}).get('fixed_party') and not state.get('initial_party')):
                    state['initial_party'] = list(observation['battle_party'])
                    _log(state, 'fixed_party_recorded', roles=state['initial_party'])
                state['event_stack'][-1] = _jsonable(working)
                decision = working['flow'].get('option_decision')
                _log(state, 'native_event_choice', action=step['action'], choice_id=target['id'],
                     panel=target['kind'], revision=target['revision'], status=status,
                     **({'option_decision': decision} if target['kind'] == 'options' and decision else {}),
                     **observation.get('formation', {}))
        elif state.get('observation_backend') == 'bridge':
            _stop(state, 'event_native_control_unavailable:' + step['action'], image)
        elif await _fresh_click(state, app, step['point'], observation, image):
            state['event_stack'][-1] = _jsonable(working)
        return
    state['event_stack'][-1] = _jsonable(working)
    if step['status'] == 'blocked':
        _stop(state, step.get('reason', 'event_blocked'), image)
        return
    if step['status'] != 'completed':
        return
    desktop_choice.finish(state, working, step.get('evidence'))
    if observation.get('move_node_returned'):
        working['trace'].append(dict(action='battle_node_consumed_after_reward', at=now))
        _log(state, 'battle_node_consumed_after_reward', event_type=context['event_type'])
    state['event_stack'].pop()
    state['event_history'].append({key: deepcopy(working.get(key)) for key in (
        'context_id', 'event_type', 'owner', 'source_action_id', 'victory', 'trace', 'battle_retries', 'shop_purchases')})
    _log(state, 'event_completed', owner=working['owner'], event_type=working['event_type'])
    if working['owner'] == 'vortex_sub_battle':
        parent = state['event_stack'][-1]
        parent['started'] += now - working['started']
        parent['flow'].update(vortex_battle_completed=True, vortex_progress_at=now)
        _log(state, 'vortex_battle_completed')
    elif working['owner'] in {'player_move_encounter', 'enemy_move_encounter'}:
        if not working.get('victory'):
            _stop(state, 'boss_battle_not_verified_victory', image)
            return
        if working['owner'] == 'player_move_encounter':
            _commit_action(state, dict(boss_battle_victory=True, context_id=working['context_id']))
        state['awaiting_plane_end'] = True
        _invalidate(state, 'boss_battle_completed')
        _phase(state, 'plane_transition')
    elif working['owner'] == 'player_move_node':
        if direct_boss:
            _handoff_to_enemy_boss_formation(state, observation, node_completed=True)
        else:
            state['hud_stable'] = 0
            _phase(state, 'verify_move')
    else:
        if state['event_stack']:
            _phase(state, 'event_dispatch')
        else:
            _phase(state, working.get('resume', 'scan_turn'))


async def _boss_from_enemy(state, app, image, observation):
    if not _stable_scene(state, observation):
        return
    context = create_context('boss_battle', 'enemy_move_encounter', business_monotonic(time.monotonic),
                             resume='plane_transition', observation=observation)
    if observation.get('native'):
        submitted = await _execute_native_choice(app, dict(observation['native'], command='confirm')) == 'submitted'
    elif observation.get('source') == 'bridge':
        return
    else:
        submitted = await _fresh_click(state, app, observation['click'], observation, image)
    if submitted:
        state['event_stack'].append(context)
        _phase(state, 'event_dispatch')


async def _rest(state, app, image, observation):
    if state.get('awaiting_plane_end'):
        _complete_plane(state)
    if state['phase'] not in {'rest_area', 'next_plane_wait'}:
        _phase(state, 'rest_area')
    if 'interval' in observation:
        if state['phase'] == 'rest_area':
            await _manage_interval(state, app, image, observation['interval'])
        return
    if (observation.get('native') or {}).get('kind') == 'rest_shortage':
        await _settle_shortage(state, app, image, observation, phase='shortage_settlement')
        return
    if state.get('interval_policy') or observation.get('source') == 'bridge':
        return
    if not _stable_scene(state, observation):
        return
    pending = state.get('rest_pending')
    now = business_monotonic(time.monotonic)
    if pending and now - pending['at'] < 2:
        return
    if pending and pending['tries'] >= 3:
        _stop(state, 'next_plane_control_no_progress', image)
        return
    if await _fresh_click(state, app, observation['next_point'], observation, image):
        state['rest_pending'] = dict(at=now, tries=1 if pending is None else pending['tries'] + 1)
        _wait_for_next_plane(state)


def _wait_for_next_plane(state):
    (state.get('interval_work') or {}).pop('continue_retry', None)
    state['expected_next_plane'] = state['plane_index'] + 1 if state.get('plane_index') else None
    _invalidate(state, 'rest_continue_requested')
    _phase(state, 'next_plane_wait')


async def _continue_interval(state, app, image, work, snapshot, control):
    if not control:
        return
    retry = work.get('continue_retry')
    target = dict(native_control(snapshot, control), command='confirm')
    now = business_monotonic(time.monotonic)
    if retry:
        if now < retry['at']:
            return
        if native_key(target) != native_key(retry['target']):
            _stop(state, 'interval_continue_panel_changed', image)
            return
    status = await _execute_native_choice(app, dict(target, retry_continue=True) if retry else target)
    _log(state, 'interval_continue_retried' if retry else 'interval_continue_result',
         revision=target['revision'], status=status,
         available_count=snapshot.get('available_count'), bridge_available_count=snapshot.get('bridge_available_count'))
    if status in {'submitted', 'applied'}:
        if not retry:
            _log(state, 'interval_action', operation=None, action='continue', id=target['id'], status=status)
        _wait_for_next_plane(state)
    elif status == 'not_started' and retry:
        _stop(state, 'interval_continue_no_progress', image)
    elif retry or status == 'not_started':
        now = business_monotonic(time.monotonic)
        if not retry:
            state['phase_started'] = now
        work['continue_retry'] = dict(target=target, at=now + INTERVAL_CONTINUE_RETRY_DELAY)


def _interval_revive_batch(rows, balance, limit, initial_party):
    batch = []
    total = 0
    unaffordable = None
    for row in rows:
        if len(batch) >= limit:
            break
        if (row['action'] != 'buy' or row['disabled']
                or (initial_party is not None and row['id'] not in initial_party)):
            continue
        if total + row['price'] > balance:
            unaffordable = unaffordable or row
            continue
        batch.append(row)
        total += row['price']
    return batch, total, unaffordable if len(batch) < limit else None


async def _manage_interval(state, app, image, snapshot):
    policy = state['interval_policy']
    subject, kind = snapshot['subject_id'], snapshot['kind']
    work = state.get('interval_work')
    if work is None:
        if kind != 'rest_main':
            _stop(state, 'deep_dive_interval_parent_unverified', image)
            return
        work = state['interval_work'] = dict(subject=subject, position=0, purchases={}, operation=None)
    if work['subject'] != subject:
        _stop(state, 'deep_dive_interval_changed', image)
        return
    signature = [kind, snapshot['revision']]
    stable = work.get('seen') == signature
    work['seen'] = signature
    if not stable or snapshot['status'] != 'ready':
        return
    rows = snapshot['rows']
    controls = {row['action']: row for row in rows if row['action'] != 'buy' and not row['disabled']}
    row = controls.get('dismiss')
    initial = state.get('initial_party') if policy['fixed_party'] else None
    operation = work['operation']
    revive_purchase = None
    if kind == 'rest_main':
        if work.get('pending'):
            _stop(state, 'deep_dive_interval_purchase_unverified', image)
            return
        if policy['fixed_party'] and initial is None:
            # In-level entry can start at the first interval after manual play.
            if len(snapshot.get('party') or []) != 5:
                _stop(state, 'initial_deep_dive_party_unverified', image)
                return
            initial = state['initial_party'] = list(snapshot['party'])
            _log(state, 'fixed_party_recorded_from_saved_deck', roles=initial)
        alive = set(snapshot['roster'])
        missing = len(set(initial) - alive) if initial else 0
        available_count = snapshot.get('available_count', len(alive))
        required_count = snapshot.get('required_count', 5)
        enough_roles = available_count >= required_count
        if work.get('continue_retry'):
            if enough_roles and not missing:
                await _continue_interval(state, app, image, work, snapshot, controls.get('continue'))
                return
            work.pop('continue_retry')
        revive_limit = policy['revive']['limit']
        revive_left = work['purchases'].get('revive', 0)
        remaining = policy['order'][work['position']:] if not work.get('budget_exhausted') else []
        revive_possible = ('revive' in remaining and policy['revive']['enabled'] and 'revive' in controls
                           and (not revive_limit or missing <= revive_limit - revive_left))
        if missing and not revive_possible:
            row = controls['quit']
            work['restart_reason'] = 'fixed_party_unrecoverable_settled'
        else:
            for candidate in remaining:
                options = policy[candidate]
                if options['enabled'] and candidate in controls and (candidate != 'revive' or not initial or missing):
                    row = controls[candidate]
                    break
                work['position'] += 1
        if row is None:
            can_fill = len(alive) >= 5 if policy['fill_party'] else len(alive.intersection(snapshot['party'])) >= 5
            ready = enough_roles and (not missing if initial else can_fill)
            row = controls.get('continue') if ready else controls['quit']
            if not ready:
                work['restart_reason'] = 'interval_shortage_settled'
                _log(state, 'interval_continue_shortage', available_count=available_count,
                     required_count=required_count, bridge_available_count=snapshot.get('bridge_available_count'))
    elif row is None:
        if operation is None or kind != 'rest_' + operation:
            _stop(state, 'deep_dive_interval_unexpected_panel', image)
            return
        pending = work.get('pending')
        if pending:
            if snapshot['balance'] > pending['balance'] - pending['price']:
                return
            role_ids = pending.get('role_ids')
            if role_ids:
                if not set(role_ids).isdisjoint(row['id'] for row in rows if row['action'] == 'buy'):
                    return
                work['revive_batch_completed'] = True
                if pending['budget_exhausted']:
                    work['budget_exhausted'] = True
            elif not purchase_observed(pending, rows):
                return
            work['purchases'][operation] = work['purchases'].get(operation, 0) + (len(role_ids) if role_ids else 1)
            work.pop('pending')
            _log(state, 'interval_purchase_confirmed', operation=operation, id=pending['id'],
                 price=pending['price'], balance=snapshot['balance'],
                 **({'role_ids': role_ids} if role_ids else {}))
            state['phase_started'] = business_monotonic(time.monotonic)
        options = policy[operation]
        limit = options['limit']
        remaining = limit - work['purchases'].get(operation, 0) if limit else len(rows)
        if operation == 'revive':
            if not work.get('revive_batch_completed'):
                batch, total, unaffordable = _interval_revive_batch(rows, snapshot['balance'], remaining, initial)
                if batch:
                    row = batch[0]
                    revive_purchase = dict(id=row['id'], role_ids=[member['id'] for member in batch],
                                           price=total, balance=snapshot['balance'],
                                           budget_exhausted=unaffordable is not None)
                elif unaffordable:
                    work['budget_exhausted'] = True
                    _log(state, 'interval_budget_exhausted', operation=operation, id=unaffordable['id'],
                         price=unaffordable['price'], balance=snapshot['balance'])
        elif remaining > 0:
            row = interval_candidate(operation, options, rows, work.get('focused'), initial)
        if row and row['price'] > snapshot['balance']:
            _log(state, 'interval_budget_exhausted', operation=operation, id=row['id'],
                 price=row['price'], balance=snapshot['balance'])
            work['budget_exhausted'] = True
            row = None
        if row is None:
            row = controls['back']

    if row is None:
        return
    action = row['action']
    if action == 'continue':
        await _continue_interval(state, app, image, work, snapshot, row)
        return
    target = dict(native_control(snapshot, row), command='confirm')
    if revive_purchase:
        target.update(command='confirm_revive', role_ids=revive_purchase['role_ids'])
    status = await _execute_native_choice(app, target)
    if status not in {'submitted', 'applied'}:
        return
    state['phase_started'] = business_monotonic(time.monotonic)
    _log(state, 'interval_action', operation=operation, action=action, id=row['id'], status=status,
         **({'role_ids': revive_purchase['role_ids']} if revive_purchase else {}))
    if action in policy['order']:
        work['operation'] = action
    elif action == 'buy':
        work['pending'] = revive_purchase or dict(row, balance=snapshot['balance'])
        if operation == 'awake':
            work['focused'] = row['id']
    elif action == 'back':
        work['position'] += 1
        work['operation'] = None
    elif action == 'quit':
        state['shortage_settlement'] = dict(rest_id=subject, submitted=['rest_shortage'],
                                           reason=work['restart_reason'])
        _phase(state, 'shortage_settlement')


async def _settle_shortage(state, app, image, observation, *, phase):
    formation = phase == 'formation_shortage_settlement'
    steps = FORMATION_SETTLEMENT_STEPS if formation else REST_SETTLEMENT_STEPS
    subject_key = 'level_id' if formation else 'rest_id'
    target = observation.get('native') or {}
    kind = target.get('kind')
    settlement = state.get(phase)
    submitted = settlement['submitted'] if settlement else []
    # The host can also verify a rest finish page that was opened manually.
    expected = steps[len(submitted):len(submitted) + 1] if formation or submitted else steps
    if kind not in expected or steps[-1] in submitted or not _stable_scene(state, observation):
        return
    subject = target['subject_id']
    if settlement and subject != settlement[subject_key]:
        _stop(state, 'formation_changed_before_settlement' if formation else 'rest_changed_before_settlement', image)
        return
    if await _execute_native_choice(app, dict(target, command='confirm')) != 'submitted':
        return
    if settlement is None:
        state[phase] = {subject_key: subject, 'submitted': submitted}
    submitted.append(kind)
    _phase(state, phase)
    evidence = {subject_key: subject}
    if formation:
        evidence.update(observation.get('formation', {}))
    _log(state, phase if formation else 'rest_shortage_settlement', step=kind, **evidence)


async def _settle_for_node_event_restart(state, app, observation, hud):
    restart = state['node_event_restart']
    remaining = tuple(NODE_EVENT_RESTART_STEPS)[len(restart['submitted']):]
    target = observation.get('restart_target')
    page = observation.get('restart_page')
    if (not target or not remaining or page != remaining[0]
            or page == 'restart_quit' and any(hud.get(key) != restart['turn'][key] for key in TURN_FIELDS)):
        restart.pop('previous_target', None)
        return
    previous = restart.get('previous_target')
    restart['previous_target'] = target
    if target == previous and await _execute_native_choice(app, target) == 'submitted':
        restart['submitted'].append(page)
        restart.pop('previous_target', None)
        _log(state, 'node_event_restart_submitted', page=page, map_id=restart['map_id'])


async def _advance_state(state, app, state_store, event_bus, image, observation, raw_hud):
    scene = observation.get('scene')
    if observation.get('valid'):
        interval = observation.get('interval') or {}
        formation = scene == 'battle_formation'
        party = observation.get('battle_party') if formation else interval.get('party')
        if isinstance(party, list) and all(type(member) is int and member > 0 for member in party):
            state['observed_party'] = dict(members=party, source='formation' if formation else 'interval',
                                           plane_index=state.get('plane_index'))
        level = observation.get('formation_level_id')
        if formation and type(level) is int and level > 0:
            boss = observation.get('formation_boss_encounter') is True
            state['observed_formation'] = dict(level_id=level, boss=boss)
            if boss:
                state['encounter_level'] = level
    waiting_for_player = state['phase'] == 'enemy_wait'
    player_board = scene == 'board' and observation.get('player_turn')
    if waiting_for_player and not player_board:
        state['hud_stable'] = 0
    if _terminal(state, image, observation):
        return
    if scene == 'uncertain_settlement':
        state.setdefault('uncertain_terminal_since', business_monotonic(time.monotonic))
        if business_monotonic(time.monotonic) - state['uncertain_terminal_since'] >= 20:
            _stop(state, 'settlement_layout_unconfirmed', image)
        return
    state.pop('uncertain_terminal_since', None)
    if not observation.get('valid'):
        state['hud_stable'] = 0
        state['scene_stable'] = 0
        return
    if observation.get('interval_continue_sent') and (state.get('interval_work') or {}).get('continue_retry'):
        _wait_for_next_plane(state)
    if state['phase'] == 'node_event_restart':
        await _settle_for_node_event_restart(state, app, observation, raw_hud)
        return
    phase = state['phase']
    if phase in {'formation_shortage_settlement', 'shortage_settlement'}:
        await _settle_shortage(state, app, image, observation, phase=phase)
        return
    if (scene == 'rest_finish' and not state.get('event_stack')
            and phase in {'rest_area', 'next_plane_wait', 'plane_transition'}):
        await _settle_shortage(state, app, image, observation, phase='shortage_settlement')
        return
    if scene == 'insufficient_battle_roles':
        if state['phase'] in {'rest_area', 'next_plane_wait', 'plane_transition'}:
            return  # Wait for the native rest panel or the temporary notice to close.
        if _stable_scene(state, observation):
            _stop(state, 'insufficient_battle_roles', image)
        return
    if scene in {'battle_defeat', 'battle_retry_confirm'} and not state.get('event_stack'):
        _stop(state, 'battle_defeat_without_owner', image)
        return
    choice_reason = observation.get('native_choice_reason')
    if choice_reason:
        _stop(state, choice_reason, image)
        return
    action = state.get('pending_action') or {}
    landing = observation.get('rotation_event')
    if scene == 'event_options' and landing and not action.get('landing_event_dispatched'):
        stack = state['event_stack']
        if not stack or (len(stack) == 1 and stack[0]['event_type'] == 'passive_reward'
                         and stack[0]['resume'] == 'operation_outcome'):
            source = action['action_id']
            owner_name = 'recovery_rotation' if action.get('node_event_recovery') else 'rotation_node'
            kind = landing.get('event_type', 'healing')
            owner = create_context(kind, owner_name, business_monotonic(time.monotonic), source_action_id=source,
                                   resume='operation_outcome', observation={'native_entry_submitted': True})
            # A seen reward finishes through its normal stable-page check, then
            # returns to this node. A popup that already vanished has no pending input.
            if stack and not (stack[0].get('reward') or {}).get('seen'):
                stack.pop()
            stack.insert(0, owner)
            action['landing_event_dispatched'] = True
            _phase(state, 'event_dispatch')
            _log(state, 'rotation_node_event', owner=owner_name, event_type=kind,
                 source_action_id=source, event_id=landing['event_id'],
                 request=landing['request'], native_cell=landing['native_cell'])
    if scene == 'event_options' and not state.get('event_stack'):
        _stop(state, 'event_owner_unknown', image)
        return
    if state.get('event_stack'):
        state['input_owner'] = 'event'
        await _events(state, app, image, observation, raw_hud)
        return
    hud = None
    if scene in {'board', 'choose_move', 'choose_rotate'} and (not waiting_for_player or player_board):
        hud = _hud_consensus(state, raw_hud)
        if state.get('hud_rule_error'):
            _stop(state, state['hud_rule_error'], image)
            return
    if scene in REWARD:
        resume = state.pop('resume_after_reward', state['phase'])
        if resume == 'operation' and (state.get('pending_action') or {}).get('submitted'):
            resume = 'operation_outcome'
        context = create_context('passive_reward', 'plane_entry' if state['phase'] in {
            'plane_transition', 'next_plane_wait'} else 'passive_reward', business_monotonic(time.monotonic), resume=resume)
        state['event_stack'].append(context)
        _phase(state, 'event_dispatch')
        return
    if scene in {'rest_area', 'rest_service'}:
        if state['phase'] not in {'plane_transition', 'rest_area', 'next_plane_wait'}:
            _stop(state, 'unexpected_rest_area_without_boss_owner', image)
        else:
            await _rest(state, app, image, observation)
        return
    if state['phase'] in {'operation_outcome', 'verify_move'}:
        if action.get('landing_event') and not action.get('landing_event_dispatched'):
            # The callback can arrive before the option controls. Keep the
            # rotation open across intervening board frames and panel animation.
            return
        if is_formation_page(observation):
            if (action.get('kind') == 'rotate' and action.get('submitted')
                    and (_last_action(action['before_hud'], 'rotate') or action.get('node_event_recovery'))
                    and (action.get('preview_evidence') or {}).get('status') == 'matched'
                    and await _direct_boss_formation_cell(state, app, observation)):
                _handoff_to_enemy_boss_formation(state, observation, verified_preview=True)
                return
        _action_outcome(state, image, observation, hud)
        # A boss card reached immediately after the last action is handled on
        # the next fresh poll by its independent enemy owner.
        return
    if state['phase'] == 'operation':
        state['input_owner'] = 'operation'
        await _operation(state, app, image, observation)
        return
    if scene == 'event_entry':
        if observation.get('event_type') == 'boss_battle' and state['phase'] == 'enemy_wait':
            await _boss_from_enemy(state, app, image, observation)
        else:
            _stop(state, 'event_owner_unknown', image)
        return
    if waiting_for_player and state.get('waiting_map_id') is not None and is_formation_page(observation):
        if _formation_level(observation) is not None and await _direct_boss_formation_cell(
                state, app, observation, map_id=state['waiting_map_id']):
            _handoff_to_enemy_boss_formation(state, observation)
        return
    if scene in {'battle_formation', 'battle_victory'}:
        _stop(state, 'battle_owner_unknown', image)
        return
    if scene == 'enemy_turn':
        if state['phase'] == 'enemy_wait':
            state['enemy_seen'] = True
        else:
            _stop(state, 'unexpected_enemy_stage', image)
        return
    if state['phase'] == 'enemy_wait':
        if (player_board and hud and hud['plane_index'] == state['plane_index']
                and hud['rounds_remaining'] > 0 and hud['moves_used'] == hud['rotations_used'] == 0):
            before = state.get('waiting_turn') or {'rounds_remaining': state.get('waiting_round')}
            if _round_delta(before, hud) is not None:
                if _next_round_confirmed(before, hud):
                    _next_player_round(state, hud, 'round_counter_advanced')
            elif state.get('enemy_seen'):
                _next_player_round(state, hud, 'enemy_phase_seen')
            elif _next_round_confirmed(before, hud):
                _next_player_round(state, hud, 'round_count_decreased')
            elif state.get('waiting_actions_exhausted'):
                _next_player_round(state, hud, 'action_quota_reset')
        return
    if state['phase'] in {'next_plane_wait', 'plane_transition'}:
        if player_board and hud:
            expected = state.get('expected_next_plane')
            old = state.get('plane_index')
            if expected is not None and hud['plane_index'] != expected:
                return
            if old is not None and hud['plane_index'] == old:
                return
            _adopt_plane(state, hud)
            state.pop('rest_pending', None)
            state.pop('interval_work', None)
            state.pop('expected_next_plane', None)
            _invalidate(state, 'new_plane_observed')
            _phase(state, 'scan_turn')
        return
    if state['phase'] == 'scan_turn':
        if scene == 'board' and observation.get('player_turn'):
            await _scan_turn(state, app, state_store, event_bus, hud)
        return
    if state['phase'] == 'accept_scan':
        if hud is None or scene != 'board':
            return
        if not _hud_unchanged(state['scan_start_hud'], hud):
            _stop(state, 'game_state_changed_during_scan', image)
            return
        if not _accept_scan_candidate(state, hud, image):
            return
        state['layout']['planning_state'] = dict(moves_left=max(0, hud['moves_total']-hud['moves_used']),
                                                 rotations_left=max(0, hud['rotations_total']-hud['rotations_used']),
                                                 move_distance=state['layout'].get('move_distance', 1),
                                                 rounds_remaining=hud['rounds_remaining'],
                                                 collected_count=state['collected_count'])
        _phase(state, 'planning' if state['layout'].get('coordinate_frame') == 'native_board' else 'reset_wide')
        return
    if state['phase'] == 'reset_wide':
        if scene != 'board' or hud is None:
            return
        if not _hud_unchanged(state['scan_start_hud'], hud):
            _stop(state, 'game_state_changed_before_wide_reset', image)
            return
        state['input_owner'] = 'wide_reset'
        try:
            reset = await reset_layout_view(
                app, snapshot_scope=f"{_snapshot_scope(state)}/wide_reference/{state['scan_epoch']:04d}",
                time_budget_sec=10, observe_fn=observe, cancel_check=_cancel_check)
        finally:
            state['input_owner'] = None
        state['wide_reset'] = _jsonable(reset)
        if reset.get('success') is False or reset.get('status') in {'blocked', 'interrupted', 'cancelled'}:
            _stop(state, reset.get('reason', 'wide_reset_unconfirmed'), image,
                  status='cancelled' if reset.get('status') == 'cancelled' else 'blocked')
            return
        state['pose_epoch'] += 1
        state['wide_reference'] = None
        state.pop('wide_reference_stability', None)
        _phase(state, 'wide_reference')
        return
    if state['phase'] == 'wide_reference':
        if scene != 'board' or hud is None:
            return
        if not _hud_unchanged(state['scan_start_hud'], hud):
            _stop(state, 'game_state_changed_during_wide_reference', image)
            return
        reference = await _owned(asyncio.to_thread(
            build_wide_reference_frame, image, state['layout'],
            scan_epoch=state['scan_epoch'], map_revision=state['map_revision'],
            view_epoch=state['pose_epoch'], target_detector=_entity_detector_callable()))
        if reference.get('status') != 'ready':
            state['last_mapping_reason'] = reference.get('reason', 'wide_reference_unconfirmed')
            if reference.get('status') == 'blocked':
                _stop(state, state['last_mapping_reason'], image)
            elif (state['last_mapping_reason'] == 'wide_three_face_geometry_or_content_unconfirmed'
                  and targets_readiness(state['layout'])['ready']):
                state['registration_anchor_votes'] = {}
                _phase(state, 'read_registration_anchors')
            return
        stability = state.setdefault('wide_reference_stability', {})
        if not _stable_current_reference(stability, reference, observation.get('_capture_source')):
            return
        state['wide_reference'] = _jsonable(reference)
        state.pop('wide_reference_stability', None)
        state.pop('last_mapping_reason', None)
        _remember_json(state, f"wide_reference/{state['scan_epoch']:04d}.json", reference)
        _frame(state, image, 'wide_reference')
        _phase(state, 'planning')
        return
    if state['phase'] == 'read_registration_anchors':
        if scene != 'board' or hud is None:
            return
        if not _hud_unchanged(state['scan_start_hud'], hud):
            _stop(state, 'game_state_changed_during_registration_anchor_read', image)
            return
        reading = _RUN_ANCHOR_READ.get()
        if reading is None:
            reading = await _owned(asyncio.to_thread(_read_anchor_frame, image, state, observation))
        state['last_registration_anchor_read'] = _jsonable(reading)
        state['last_mapping_reason'] = reading.get('reason', 'registration_anchors_unknown')
        if (reading.get('proposal') or {}).get('status') == 'reading_only' and 'proposal_session' in reading:
            state['registration_anchor_proposal'] = reading['proposal']
            state['registration_anchor_session'] = reading['proposal_session']
            state['registration_anchor_votes'] = {}
        if not reading.get('ready'):
            return
        updates = {cell_to_slot(row): row for row in reading['cells']}
        state['layout']['cells'] = [updates.get(cell_to_slot(row), row) for row in state['layout']['cells']]
        state['map_revision'] += 1
        state.pop('registration_anchor_votes', None)
        state.pop('registration_anchor_proposal', None)
        state.pop('registration_anchor_session', None)
        state['wide_reference'] = None
        state.pop('wide_reference_stability', None)
        _remember_json(state, f"wide_reference/{state['scan_epoch']:04d}_anchor_reads.json", reading)
        # reading_only cannot authorize an action: rebuild with all original
        # three-face known-anchor and fresh-stability gates on the new atlas.
        _phase(state, 'wide_reference')
        return
    if state['phase'] == 'supplement_cells':
        if scene != 'board' or hud is None:
            return
        if not _hud_unchanged(state['scan_start_hud'], hud):
            _stop(state, 'game_state_changed_during_requested_node_read', image)
            return
        reference = await _owned(asyncio.to_thread(
            build_wide_reference_frame, image, state['layout'],
            scan_epoch=state['scan_epoch'], map_revision=state['map_revision'],
            view_epoch=state['pose_epoch'], target_detector=_entity_detector_callable()))
        detector = _RUN_DETECTOR.get()
        if detector is None:
            _stop(state, 'entity_detector_required_for_requested_node_read', image)
            return
        packet = await _owned(asyncio.to_thread(detector.detect_packet, image))
        if not packet.get('coverage_valid'):
            _stop(state, 'requested_node_entity_coverage_invalid', image)
            return
        source = observation.get('_capture_source')
        if not source:
            _stop(state, 'requested_node_fresh_source_missing', image)
            return
        reading = read_required_cells(image, state['layout'], reference,
            state['required_cells'], state['required_cell_votes'],
            source_id=f"{source['session_id']}:{source['generation']}",
            source_time=source['frame_time'], source_session=source['session_id'], targets=packet['targets'])
        state['last_node_read'] = _jsonable(reading)
        stable = (reference.get('status') == 'ready' and _stable_current_reference(
            state.setdefault('required_reference_stability', {}), reference, source))
        if not reading['ready'] or not stable:
            return
        promoted = promote_read_reference(reference, state['layout'], reading['cells'],
                                          map_revision=state['map_revision']+1)
        updates = {cell_to_slot(row): row for row in reading['cells']}
        state['layout']['cells'] = [updates.get(cell_to_slot(row), row)
                                    for row in state['layout']['cells']]
        state['map_revision'] += 1
        state['wide_reference'] = _jsonable(promoted)
        state.pop('required_cell_votes', None)
        state.pop('required_cells', None)
        state.pop('required_reference_stability', None)
        state['plan']['snapshot_version'] = directed.snapshot_version(_snapshot(state))
        _remember_json(state, f"wide_reference/{state['scan_epoch']:04d}_requested.json", promoted)
        _begin_planned_action(state, state['plan']['next_action'])
        return
    if state['phase'] == 'planning':
        if hud is None:
            return
        if not _hud_unchanged(state['scan_start_hud'], hud):
            _stop(state, 'game_state_changed_before_planning', image)
            return
        primitive = state.pop('resume_planned_action', None)
        if primitive is not None:
            state['plan']['snapshot_version'] = directed.snapshot_version(_snapshot(state))
            _begin_planned_action(state, primitive)
        else:
            await _plan(state, state_store, event_bus)
        return


async def _release_owned_input(state, app):
    if state.get('input_maybe_held'):
        try:
            await _owned(app.controller.mouse_up_async('left'), propagate_cancel=False)
        except Exception as exc:
            state['release_error'] = str(exc)
            logger.warning('Planned run input release failed: %s', exc)
        state['input_maybe_held'] = False
    state['input_owner'] = None


def _report(state):
    summary = _summary(state)
    rows = [('状态', summary['status']), ('阶段', summary['phase']), ('策略', summary['strategy']),
            ('位面', summary['plane_index']), ('完成回合', summary['turns_completed']),
            ('实际剩余回合', summary['rounds_remaining']), ('终点', summary['terminal']),
            ('游戏结果', summary['outcome']), ('原因', summary['reason'])]
    text = '# 识海深潜关卡内运行记录\n\n| 项目 | 值 |\n|---|---|\n'
    text += '\n'.join('| ' + str(label) + ' | ' + str(value).replace('|', '\\|') + ' |'
                      for label, value in rows)
    text += '\n\n本记录描述本次自动流程状态；到达结算与游戏通关分别记录。\n'
    text += '\n灵感账本依据已确认的地图灵感任务进度，不代表全部战斗货币奖励。\n'
    from packages.aura_core.observability.logging.coordinator import get_current_log_path
    text += f"\n- 动作与事件：统一日志 {get_current_log_path() or '未配置'}，CID {state.get('cid')}\n"
    frame = summary.get('final_frame') or summary.get('last_frame')
    if frame:
        text += f'\n![最后画面]({frame})\n'
    state['report_path'] = store_snapshot(text.encode('utf-8'), name='report.md', scope=_snapshot_scope(state))


def _record_formation_wait(state, observation):
    formation_wait = None
    roster_detail = observation.get('formation_roster_detail')
    if observation.get('native_choice_status') == 'waiting' and (is_formation_page(observation) or roster_detail):
        formation_wait = dict(reason=observation.get('native_wait_reason'),
                              level_id=observation.get('formation_level_id'),
                              **observation.get('formation', {}))
        if roster_detail:
            formation_wait.update(roster_detail=roster_detail, panel=observation.get('native_choice_kind'))
    if formation_wait != state.get('last_formation_wait'):
        state['last_formation_wait'] = formation_wait
        if formation_wait:
            _log(state, 'native_formation_wait', **formation_wait)


def _check_phase_timeout(state, image=None):
    if state['status'] != 'running':
        return
    limit = PHASE_LIMITS.get(state['phase'], 45)
    if state['phase'] == 'scan_turn':
        board_timeout = state.get('board_read_timeout_sec')
        if state.get('observation_backend') == 'bridge' and board_timeout is not None:
            limit = board_timeout
        else:
            limit = max(limit, resolve_scan_budget(state.get('scan_route', 'cells'), state['scan_time_budget_sec']) + 30)
    elif state['phase'] == 'planning':
        limit = max(limit, state['planning_time_budget_sec'] + 15)
    if business_monotonic(time.monotonic) - state['phase_started'] >= limit:
        details = (state.get('last_hud_unknown') or state.get('last_mapping_reason')
                   or (state.get('pending_action') or {}).get('last_mapping_reason')
                   or (state.get('last_formation_wait') or {}).get('reason')
                   or state.get('last_scene'))
        _stop(state, 'phase_timeout:' + state['phase'] + ':' + str(details), image)


@action_info(name='resonance_pc.deep_dive_planned_run_advance', public=True,
             read_only=False, timeout=-1, description='Advance one owned in-level stage or bounded complete scan.')
@requires_services(app='plans/aura_base/app', state_store='core/state_store', event_bus='core/event_bus')
async def advance_deep_dive_planned_run(session_key: str, app: Any = None,
                                       state_store: Any = None, event_bus: Any = None):
    state = await _load(session_key, state_store)
    if state['status'] != 'running':
        return _summary(state)
    try:
        _cancel_check()
        state['observation_backend'] = 'bridge'
        if (state['phase'] in {'reset_wide', 'wide_reference', 'read_registration_anchors', 'supplement_cells'}
                or any(layout and layout.get('coordinate_frame') != 'native_board'
                       for layout in (state.get('layout'), state.get('scan_candidate')))):
            _stop(state, 'visual_session_restart_required')
        else:
            observation, turn = await _read_bridge_observation(state, app)
            state.update(last_scene=observation['scene'], last_panel_url=observation.get('panel_url'),
                         last_hud_read=_jsonable(turn))
            _record_formation_wait(state, observation)
            await _advance_state(state, app, state_store, event_bus, None, observation, turn)
            _check_phase_timeout(state)
        if state['status'] == 'running':
            await business_sleep(POLL)
        elif state['terminal_reached']:
            state['final_frame'] = await _capture_run_evidence(state, app, 'settlement')
        else:
            await _capture_run_evidence(state, app, state['status'])
    except InputNotSent:
        # The next advance reads a new native snapshot before choosing input.
        await business_sleep(POLL)
    except (asyncio.CancelledError, StopTaskException):
        _stop(state, 'cancel_requested', status='cancelled')
    except Exception as exc:
        logger.warning('Deep Dive planned run blocked: %s', exc)
        _stop(state, f'{type(exc).__name__}: {exc}')
    finally:
        if state['status'] != 'running':
            await _release_owned_input(state, app)
            _report(state)
        await _owned(_save(state, state_store, event_bus), propagate_cancel=False)
    return _summary(state)


async def _advance_deep_dive_planned_run_visual(session_key: str, app: Any = None, ocr: Any = None,
                                               state_store: Any = None, event_bus: Any = None,
                                               entity_detector: Any = None):
    state = await _load(session_key, state_store)
    if state['status'] != 'running':
        return _summary(state)
    image = None
    recognition_phase = state['phase'] in {'reset_wide', 'wide_reference', 'read_registration_anchors', 'supplement_cells'}
    recognition_started = time.monotonic()
    token = _RUN_OCR.set(ocr)
    detector_token = _RUN_DETECTOR.set(entity_detector)
    anchor_token = _RUN_ANCHOR_READ.set(None)
    anchor_task = None
    try:
        _cancel_check()
        recognition_limit, recognition_elapsed = post_scan_recognition_budget(state)
        if recognition_phase and recognition_elapsed >= recognition_limit-3.:
            _stop(state, 'recognition_time_budget_exhausted', image)
            return _summary(state)
        if tuple(app.get_window_size() or ()) != (1280, 720):
            raise ValueError('client_resolution_changed')
        layout = state.get('layout')
        read_operation_options = bool(layout and layout.get('coordinate_frame') != 'native_board')
        image, observation = await _capture(app, _family(state), read_operation_options)
        if (not read_operation_options and image is not None
                and observation.get('scene') not in {'settlement', 'uncertain_settlement'}):
            bridge = app.controller.bridge
            policy = state.get('interval_policy') or {}
            formation_policy = {}
            if policy.get('fill_party') is False:
                formation_policy['formation_fill_enabled'] = False
            if policy.get('fixed_party') and state.get('initial_party'):
                formation_policy['initial_party'] = state['initial_party']
            args = (formation_policy,) if formation_policy else ()
            snapshot = await _owned(asyncio.to_thread(bridge.read_deep_dive_choice, *args))
            stack = state.get('event_stack') or []
            event_type = 'vortex' if _family(state) == 'vortex' else stack[-1]['event_type'] if stack else None
            observation = observe_choice(observation, snapshot, event_type)
            native = observation.get('native')
            if native and native['kind'] in {'formation_start', 'formation_fill', *FORMATION_SETTLEMENT_STEPS}:
                native.update(formation_policy)
        if state['phase'] == 'read_registration_anchors' and image is not None:
            anchor_task = asyncio.create_task(_owned(asyncio.to_thread(_read_anchor_frame, image, state, observation)))
        raw_hud = {key: None for key in HUD_KEYS}
        native_kind = observation.get('native_choice_kind')
        if (observation.get('valid')
                and observation.get('scene') not in {'settlement', 'uncertain_settlement'}
                and native_kind not in {'rest_shortage', 'rest_finish', 'formation_fill', 'formation_start',
                                        'battle_retry_confirm', 'shop', *INTERVAL_PANELS,
                                        *FORMATION_SETTLEMENT_STEPS}):
            raw_hud = await _read_runtime_hud(app, image, ocr, observation)
            observation = enrich_observation(observation, raw_hud)
        if anchor_task is not None:
            _RUN_ANCHOR_READ.set(await anchor_task)
        state['last_scene'] = observation.get('scene', 'unknown')
        state['last_hud_read'] = _jsonable(raw_hud)
        _record_formation_wait(state, observation)
        await _advance_state(state, app, state_store, event_bus, image, observation, raw_hud)
        _check_phase_timeout(state, image)
        if state['status'] == 'running':
            await asyncio.sleep(POLL)
    except (asyncio.CancelledError, StopTaskException):
        _stop(state, 'cancel_requested', image, status='cancelled')
    except Exception as exc:
        logger.warning('Deep Dive planned run blocked: %s', exc)
        _stop(state, f'{type(exc).__name__}: {exc}', image)
    finally:
        if anchor_task is not None and not anchor_task.done():
            await _owned(anchor_task, propagate_cancel=False)
        if recognition_phase:
            elapsed = time.monotonic()-recognition_started
            state['recognition_elapsed_sec'] = state.get('recognition_elapsed_sec', 0.) + elapsed
            state['post_scan_recognition_elapsed_sec'] = state.get('post_scan_recognition_elapsed_sec', 0.) + elapsed
        _RUN_OCR.reset(token)
        _RUN_DETECTOR.reset(detector_token)
        _RUN_ANCHOR_READ.reset(anchor_token)
        if state['status'] != 'running':
            await _release_owned_input(state, app)
            _report(state)
        await _owned(_save(state, state_store, event_bus), propagate_cancel=False)
    return _summary(state)


@action_info(name='resonance_pc.deep_dive_planned_run_finish', public=True,
             read_only=False, timeout=-1, description='Persist an in-level result without settlement clicks or restart.')
@requires_services(app='plans/aura_base/app', state_store='core/state_store', event_bus='core/event_bus')
async def finish_deep_dive_planned_run(session_key: str, app: Any = None,
                                      state_store: Any = None, event_bus: Any = None):
    state = await _load(session_key, state_store)
    if state['status'] == 'running':
        _stop(state, 'scheduler_iteration_limit_reached')
    await _release_owned_input(state, app)
    _report(state)
    await _save(state, state_store, event_bus)
    result = _summary(state)
    try:
        result['desktop_progress'] = _progress_payload(state)
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        logger.warning('Deep Dive final desktop snapshot unavailable: %s', exc)
    return result
