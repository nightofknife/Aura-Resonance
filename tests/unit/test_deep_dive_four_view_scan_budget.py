"""Four-view route protection and public task forwarding; no game resources."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from packages.aura_core.context.persistence.store_service import StateStoreService, volatile_state_owner
from packages.aura_core.scheduler.validation import InputValidator
from plans.resonance_pc.src.actions import consciousness_deep_dive_planned_run_pc_actions as flow
from plans.resonance_pc.src.actions._deep_dive_scan_budget import (
    SCAN_ROUTES, resolve_scan_budget, post_scan_recognition_budget,
)
from plans.resonance_pc.src.actions._deep_dive_snapshots import read_snapshot


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('route', SCAN_ROUTES[:-1])
def test_legacy_routes_keep_90_second_cap(route):
    assert resolve_scan_budget(route) == 60.
    assert resolve_scan_budget(route, 300) == 90.
    assert resolve_scan_budget(route, 30) == 30.
    assert post_scan_recognition_budget(dict(scan_route=route, scan_time_budget_sec=300,
                                            recognition_elapsed_sec=91)) == (90., 91)


@pytest.mark.parametrize('task_name,budget_name,node', [
    ('consciousness_deep_dive_scan_pc', 'time_budget_sec', 'scan'),
])
def test_public_tasks_allow_four_views_and_forward_route(task_name, budget_name, node):
    task = yaml.safe_load((ROOT / 'plans/resonance_pc/tasks' / f'{task_name}.yaml').read_text('utf-8'))[task_name]
    schema = task['meta']['inputs']
    inputs = {row['name']: row for row in schema}
    assert inputs['scan_route']['enum'] == list(SCAN_ROUTES)
    assert inputs[budget_name]['default'] == 300 and inputs[budget_name]['max'] == 900
    assert task['steps'][node]['params']['scan_route'] == '{{ inputs.scan_route }}'
    valid, normalized = InputValidator(None).validate_inputs_against_meta(schema,
        {'scan_route': 'four_views', budget_name: 900})
    assert valid and normalized['scan_route'] == 'four_views' and normalized[budget_name] == 900
    valid, _ = InputValidator(None).validate_inputs_against_meta(schema, {'scan_route': 'unknown'})
    assert not valid


async def _nothing(*_args, **_kwargs):
    pass


class WindowSizeOnly:
    def get_window_size(self):
        return 1280, 720


@pytest.mark.parametrize('route,expected', [('cells', 90.), ('four_views', 300.)])
@pytest.mark.parametrize('debug', [False])
def test_initialize_keeps_normalized_budget_in_memory(tmp_path, monkeypatch, route, expected, debug):
    bridge_calls = []

    def read_screen(*_args):
        bridge_calls.append('read_screen')
        return dict(kind='none', status='absent', scene='board', player_turn=True)

    def execute(command, **_kwargs):
        bridge_calls.append(command)
        return 'ready'

    async def capture_evidence():
        bridge_calls.append('capture')
        return SimpleNamespace(success=False)

    bridge = SimpleNamespace(read_deep_dive_screen=read_screen, execute_deep_dive_action=execute)
    app = SimpleNamespace(controller=SimpleNamespace(bridge=bridge), capture_async=capture_evidence)
    monkeypatch.setattr(flow.logger, 'is_debug_enabled', lambda: debug)
    store_path = tmp_path / 'state.json'
    store = StateStoreService({'state_store': {'type': 'file', 'path': str(store_path)}})

    async def run():
        token = volatile_state_owner.set('planned_run')
        try:
            outcome = await flow.initialize_deep_dive_planned_run(scan_route=route, app=app, state_store=store)
        finally:
            volatile_state_owner.reset(token)
        key = outcome['session_key']
        state = await store.get(key)
        assert outcome['status'] == 'running'
        assert (await store.get_all_data())[key] == state
        assert not store_path.exists()
        token = volatile_state_owner.set('child')
        try:
            await store.set(key, state, persist=False)
        finally:
            volatile_state_owner.reset(token)
        await store.release_volatile('child')
        assert await store.get(key) == state
        await store.set('unrelated', {'enabled': True})
        assert key not in store_path.read_text(encoding='utf-8')
        await store.release_volatile('planned_run')
        assert await store.get(key) is None
        return state

    state = asyncio.run(run())
    expected_calls = ['read_screen', 'normalize']
    if debug:
        expected_calls.append('capture')
    assert bridge_calls == expected_calls
    assert state['observation_backend'] == 'bridge'
    assert state['scan_route'] == route and state['scan_time_budget_sec'] == expected
    assert state['post_scan_recognition_elapsed_sec'] == 0.


@pytest.mark.parametrize('route', ['cells'])
@pytest.mark.parametrize('changed', [False])
def test_scan_turn_uses_native_board_with_legacy_route_settings(tmp_path, monkeypatch, route, changed):
    received = []
    hud = dict(moves_used=0, moves_total=1, rotations_used=0, rotations_total=1,
               plane_index=1, rounds_remaining=5, inspiration_total=2, collected_count=0)
    def read():
        received.append(True)
        player_row = 1 if len(received) == 1 else 2
        return dict(schema='resonance_pc.deep_dive_board.v1', coordinate_base=1, size=3,
                    turn=dict(hud, rounds_remaining=4 if changed else hud['rounds_remaining'], move_distance=3),
                    faces=[dict(face=face, rows=[[dict(type='empty') for _ in range(3)]
                                                 for _ in range(3)]) for face in range(1, 7)],
                    objects=[dict(type='player', face=2, row=player_row, col=2),
                             dict(type='singularity', face=2, row=3, col=2)])
    state = dict(status='running', scan_route=route, scan_time_budget_sec=300., scan_epoch=0,
                 plane_index=hud['plane_index'],
                 safety_round_limit=100, turns_completed=0, output_dir=str(tmp_path), plane_epoch='fixture')
    monkeypatch.setattr(flow, '_adopt_plane', lambda *_args: None)
    monkeypatch.setattr(flow, '_progress_ledger', lambda *_args: None)
    monkeypatch.setattr(flow, '_save', _nothing)
    monkeypatch.setattr(flow, '_stop', lambda state, reason, *_args, **_kw:
                        state.update(status='blocked', reason=reason))
    app = SimpleNamespace(controller=SimpleNamespace(bridge=SimpleNamespace(read_deep_dive_board=read)))
    asyncio.run(flow._scan_turn(state, app, None, None, hud))
    assert received == [True]
    if changed:
        assert state['scan_epoch'] == 0 and state['hud_stable'] == 0
        assert 'scan_candidate' not in state
        return
    assert state['phase'] == 'accept_scan' and state['scan_candidate']['coordinate_frame'] == 'native_board'
    assert state['scan_candidate']['move_distance'] == 3
    assert state['scan_candidate']['player_cell'] == dict(face='F', row=1, col=0)
    assert state['scan_candidate']['singularity_cell'] == dict(face='F', row=1, col=2)
    assert state['layout'] is None and state['input_owner'] is None
    first_scan = state['latest_scan']['json_path']
    assert json.loads(read_snapshot(first_scan))['player_cell'] == dict(face='F', row=1, col=0)
    state.update(phase='enemy_wait', waiting_round=5, plane_turns=0, map_revision=0, pose_epoch=0,
                 layout=state['scan_candidate'], plan={'status': 'solved'})
    hud['rounds_remaining'] = 4
    observation = dict(scene='board', valid=True, player_turn=True)

    async def next_turn():
        for _ in range(4):
            await flow._advance_state(state, app, None, None, None, observation, hud)

    asyncio.run(next_turn())
    assert received == [True, True] and state['scan_epoch'] == 2
    assert state['phase'] == 'accept_scan' and state['turns_completed'] == 1
    assert state['layout'] is None and state['plan'] is None
    assert state['scan_candidate']['player_cell'] == dict(face='F', row=1, col=1)
    assert state['scan_candidate']['native_board']['turn']['rounds_remaining'] == 4
    assert state['latest_scan']['json_path'] != first_scan
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('route,captures', [('four_views', 1)])
def test_retained_visual_post_scan_stage_honors_its_budget(monkeypatch, route, captures):
    seen = []
    state = dict(status='running', phase='reset_wide', phase_started=flow.time.monotonic(),
                 terminal_reached=False, recognition_elapsed_sec=102.6,
                 post_scan_recognition_elapsed_sec=0., scan_route=route, scan_time_budget_sec=300.)
    async def load(*_args):
        return state
    async def capture(*_args):
        seen.append(True)
        return None, dict(valid=False, scene='board')
    monkeypatch.setattr(flow, '_load', load)
    monkeypatch.setattr(flow, '_capture', capture)
    monkeypatch.setattr(flow, '_advance_state', _nothing)
    monkeypatch.setattr(flow, '_save', _nothing)
    monkeypatch.setattr(flow, '_release_owned_input', _nothing)
    monkeypatch.setattr(flow, '_report', lambda *_args: None)
    monkeypatch.setattr(flow, '_cancel_check', lambda: None)
    monkeypatch.setattr(flow, '_stop', lambda state, reason, *_args, **_kw:
                        state.update(status='blocked', reason=reason))
    monkeypatch.setattr(flow.asyncio, 'sleep', _nothing)
    asyncio.run(flow._advance_deep_dive_planned_run_visual('fixture', app=WindowSizeOnly()))
    assert len(seen) == captures
    assert state['post_scan_recognition_elapsed_sec'] >= 0
    if route == 'cells':
        assert state['reason'] == 'recognition_time_budget_exhausted'
    else:
        assert state['status'] == 'running'


def test_native_advance_requires_restart_for_saved_visual_session(monkeypatch):
    state = dict(status='running', phase='reset_wide', terminal_reached=False)

    async def load(*_args):
        return state

    async def unexpected_capture(*_args):
        pytest.fail('The native entrypoint should not resume the visual scan')

    monkeypatch.setattr(flow, '_load', load)
    monkeypatch.setattr(flow, '_capture', unexpected_capture)
    monkeypatch.setattr(flow, '_capture_run_evidence', _nothing)
    monkeypatch.setattr(flow, '_save', _nothing)
    monkeypatch.setattr(flow, '_release_owned_input', _nothing)
    monkeypatch.setattr(flow, '_report', lambda *_args: None)
    outcome = asyncio.run(flow.advance_deep_dive_planned_run('fixture', app=object()))

    assert outcome['status'] == 'blocked'
    assert outcome['reason'] == 'visual_session_restart_required'
