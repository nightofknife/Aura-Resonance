import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from packages.resonance_shared.deep_dive_event_options import load_event_option_groups
from plans.resonance_pc.src.actions import consciousness_deep_dive_planned_run_pc_actions as run
from plans.resonance_pc.src.actions._deep_dive_native_choices import observe_choice
from plans.resonance_pc.src.actions._deep_dive_runtime_events import create_context
from plans.resonance_pc.src.actions._deep_dive_vortex_vision import catalog


BEFORE = dict(plane_index=1, rounds_remaining=4, rounds_used=2,
              moves_used=0, moves_total=1, rotations_used=1, rotations_total=1,
              inspiration_total=3, collected_count=0)


def options(event_id, *, selected=None, disabled=()):
    event = next(event for event in catalog()['events'] if event['id'] == event_id)
    rows = [dict(index=i, id=id_, selected=id_ == selected, disabled=id_ in disabled)
            for i, id_ in enumerate(event['options'], 1)]
    return observe_choice(dict(source='bridge'), dict(kind='options', status='ready',
                          subject_id=event_id, revision=1, rows=rows), 'vortex')


@pytest.mark.parametrize('event_id,choice,disabled,kind,after', [
    # Adding a round and immediately spending it leaves the displayed remaining count unchanged.
    (89800021, 86100195, [86100194], 'move', dict(rounds_used=3, rotations_used=0)),
    # The game has already deducted one round but has not begun the next turn.
    (89800047, 86100272, [], 'move', dict(rounds_remaining=3, moves_used=1, moves_total=3)),
    (89800027, 86100211, [], 'move', dict(moves_used=1, moves_total=2)),
    (89800020, 86100150, [], 'rotate', dict(rotations_used=1, rotations_total=2)),
])
def test_confirmed_quota_option_replans_from_real_turn(tmp_path, monkeypatch, event_id, choice,
                                                      disabled, kind, after):
    now = 0.
    clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now)
    monkeypatch.setattr(run, 'time', clock)
    send = AsyncMock(side_effect=lambda _, target: 'submitted' if target['command'] == 'confirm' else 'applied')
    monkeypatch.setattr(run, '_execute_native_choice', send)
    initial = dict(BEFORE)
    if kind == 'rotate':
        initial.update(moves_used=1, rotations_used=0)
    action = dict(kind=kind, action_id='current', submitted=True, before_hud=initial)
    owner = 'player_move_node' if kind == 'move' else 'rotation_node'
    context = create_context('vortex', owner, now, source_action_id='current',
                             resume='verify_move' if kind == 'move' else 'operation_outcome',
                             observation={'native_entry_submitted': True})
    page = options(event_id, disabled=disabled)
    preferences = {} if disabled else {page['event_option_name']: {'order': [choice]}}
    state = dict(status='running', phase='event_dispatch', event_stack=[context], pending_action=action,
                 observation_backend='bridge', layout={'native_board': {'map_id': 123}}, plan={'old': True},
                 output_dir=str(tmp_path), event_option_policy=preferences, event_history=[], actions=[],
                 map_revision=1, pose_epoch=1, turns_completed=2, plane_turns=2, reward_ledger={})

    async def poll(observation, hud=None):
        nonlocal now
        now += .5
        await run._advance_state(state, None, None, None, None, observation, hud or {})

    async def play():
        await poll(page)
        await poll(page)
        selected = options(event_id, selected=choice, disabled=disabled)
        for _ in range(8):
            await poll(selected)
        assert [call.args[1]['command'] for call in send.await_args_list] == ['select', 'confirm']
        assert [row['option_id'] for row in action['event_quota_options']] == [choice]

        ending = observe_choice({}, dict(kind='event_end', status='ready', subject_id=event_id,
                                revision=2, rows=[dict(index=1, id=event_id, disabled=False)]), 'vortex')
        for _ in range(5):
            await poll(ending)
        real_hud = dict(initial, **after)
        board = dict(valid=True, scene='board', event_board=True, player_turn=True, source='bridge')
        for _ in range(10):
            await poll(board, real_hud)
            if state['pending_action'] is None:
                break
        assert state['status'] == 'running'
        assert state['phase'] == 'scan_turn'
        assert state['hud'] == real_hud
        assert state['layout'] is state['plan'] is None
        assert state['turns_completed'] == real_hud['rounds_used']
        assert len(state['actions']) == 1
        evidence = state['actions'][0]['confirmation_evidence']
        assert evidence['event_quota_options'][0]['option_id'] == choice
        assert evidence.get('quota', evidence.get('new_round')) == real_hud

    asyncio.run(play())


def test_losing_a_round_cannot_confirm_a_move_from_reset_counters():
    before = dict(BEFORE, rounds_remaining=2, rounds_used=4)
    action = dict(kind='move', action_id='current', before_hud=before,
                  event_quota_options=[dict(option_id=86100246, effects={'Action': -2})])
    state = dict(phase='verify_move', pending_action=action, actions=[])
    board = dict(scene='board', player_turn=True)
    hud = dict(before, rounds_remaining=0, rotations_used=0)
    run._action_outcome(state, None, board, hud)
    assert state['phase'] == 'verify_move'
    assert not state['actions']


@pytest.mark.parametrize('callback_request,rounds_used,moves_total', [(229, 7, 1), (229, 8, 2), (228, 7, 1)])
def test_elite_battle_move_replans_from_the_returned_board(
        tmp_path, monkeypatch, callback_request, rounds_used, moves_total):
    now = 0.
    monkeypatch.setattr(run, 'time', SimpleNamespace(time=lambda: now, monotonic=lambda: now))
    before = dict(BEFORE, plane_index=3, rounds_used=7, rounds_remaining=3, rotations_used=0,
                  collected_count=2, inspiration_total=2)
    destination = dict(face=4, row=1, col=3)
    action = dict(action_id='move', kind='move', phase='node_entered', before_hud=before,
                  binding={'native_cell': destination})
    context = create_context('elite_battle', 'player_move_node', now, source_action_id='move')
    context.update(native_entry_submitted=True, entry_event_check={})
    map_id = 89400010
    state = dict(status='running', phase='event_dispatch', pending_action=action, event_stack=[context],
                 observation_backend='bridge', layout={'native_board': {'map_id': map_id}}, plan={'old': True},
                 output_dir=str(tmp_path), event_history=[], actions=[], reward_ledger={}, scan_epoch=31,
                 plane_index=3, plane_epoch='third', map_revision=80, pose_epoch=0, turns_completed=13,
                 plane_turns=7, safety_round_limit=25)
    trace = dict(status='active', map_id=map_id, player=destination, records=[
        dict(protocol='cube.move', coord='1:3:4', stage='send', sequence=229),
        dict(protocol='cube.move', coord='1:3:4', stage='callback_returned', request=callback_request),
    ])
    run._read_entered_node_event(state, context, trace)
    context.update(phase='battle_rewards', victory=True)
    board = dict(valid=True, scene='board', player_turn=True, source='bridge', map_id=map_id)
    enemy = dict(board, scene='enemy_turn', player_turn=False, enemy_turn=True)
    fresh = dict(before, rounds_used=rounds_used, moves_total=moves_total)
    native_board = dict(map_id=map_id, size=4, turn=dict(fresh, move_distance=1))
    bridge = SimpleNamespace(read_deep_dive_board=lambda: native_board)
    app = SimpleNamespace(controller=SimpleNamespace(bridge=bridge))
    layout = dict(coordinate_frame='native_board', status='complete', layout_complete=True, cells=[],
                  singularity_cell=dict(face=1, row=1, col=1), player_cell=destination, known_cells=96,
                  native_board=native_board)
    monkeypatch.setattr(run, 'layout_from_board', lambda _board: layout)

    async def poll(observation, hud=None):
        nonlocal now
        now += .5
        await run._advance_state(state, app, None, None, None, observation, hud or {})

    async def play():
        for _ in range(4):
            await poll(enemy)
        assert state['phase'] == 'verify_move' and not state['actions']
        for _ in range(4):
            await poll(board, dict(before, moves_used=2, rotations_used=1))
        assert state['phase'] == 'verify_move' and not state['actions']
        await poll(board, fresh)
        assert state['phase'] == 'verify_move' and not state['actions']
        await poll(board, fresh)
        if callback_request != 229:
            assert state['phase'] == 'verify_move' and not state['actions']
            return
        assert state['phase'] == 'scan_turn'
        assert state['layout'] is state['plan'] is None
        assert state['turns_completed'] == 13 + (rounds_used - 7)
        assert state['actions'][0]['confirmation_evidence']['move_receipt']['request'] == 229
        for _ in range(4):
            await poll(board, fresh)
        assert state['phase'] == 'planning'
        assert state['layout']['planning_state']['moves_left'] == moves_total
        assert state['layout']['planning_state']['rotations_left'] == 1
        assert len(state['actions']) == 1

    asyncio.run(play())


def test_priority_editor_exposes_the_power_outage_fallback_in_default_order():
    plan = Path(__file__).resolve().parents[2] / 'plans/resonance_pc'
    options = load_event_option_groups(plan)['突发停电']
    assert [row['id'] for row in options] == [86100194, 86100195]
    assert all(row['supported'] and not row['blocked'] for row in options)
