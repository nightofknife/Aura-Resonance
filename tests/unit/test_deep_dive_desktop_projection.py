import asyncio
import json

import pytest

from plans.resonance_pc.src.actions import _deep_dive_board_progress as boards
from plans.resonance_pc.src.actions import _deep_dive_choice_progress as choices
from plans.resonance_pc.src.actions import consciousness_deep_dive_loop_pc_actions as loop
from plans.resonance_pc.src.actions import consciousness_deep_dive_planned_run_pc_actions as run
from plans.resonance_pc.src.actions._deep_dive_native_choices import observe_choice
from plans.resonance_pc.src.actions._deep_dive_planner_rules import coord_dict, geometry, rotation_dict


def board_state(size=3):
    layout = dict(size=size, coordinate_frame='native_board', player_cell=coord_dict(0, size),
                  singularity_cell=coord_dict(2, size), inspiration_cells=[coord_dict(5, size)],
                  native_board={'map_id': 37, 'private_frame': 'C:/sensitive.png'}, cells=[
                      dict(coord_dict(slot, size), node_kind='empty', node_status='known',
                           occupant={0: 'player', 2: 'singularity', 5: 'inspiration'}.get(slot, 'none'),
                           evidence=['secret-capture']) for slot in range(6 * size**2)])
    state = dict(status='running', schema=run.SCHEMA, cid='child', parent_cid='cycle', sequence=1,
                 phase='planning', plane_epoch='plane', plane_index=1, scan_epoch=4, map_revision=6,
                 hud={'plane_index': 1, 'moves_used': 0}, layout=layout, terminal_reached=False)
    boards.remember_board(state)
    return state


@pytest.mark.parametrize('size', (3, 4, 5))
def test_faces_rotation_geometry_and_source_identity(size):
    state = board_state(size)
    view = run._progress_payload(state)
    board = view['board']
    assert len(board['cells']) == 6 * size**2
    assert [board[k]['slot'] for k in ('player', 'singularity')] == [0, 2]
    assert board['inspirations'] == [coord_dict(5, size)]
    assert len(json.dumps(view)) < 35000
    assert 'private_frame' not in json.dumps(view) and 'secret-capture' not in json.dumps(view)
    g = geometry(size)
    for index in g.actor_rotations[0]:
        action = dict(kind='rotate', action_id='turn', rotation_id=int(index), expected_actor_slot=0,
                      snapshot_version=dict(plane_epoch='plane', scan_epoch=4, map_revision=6))
        state['pending_action'] = action
        spec = rotation_dict(index, 0, cube_size=size)
        observed = run._progress_payload(state)['action']
        assert (observed['axis'], observed['layer'], observed['sign'], observed['angle_degrees']) == (
            spec['world_axis'], spec['layer'], spec['sign'], spec['angle_degrees'])
        assert observed['to'] == coord_dict(int(g.rotations[index, 0]), size)
        assert observed['source_key'] == board['source_key'] and observed['state'] == 'planned'
    action.update(submitted=True, desktop_landing='rotation_event_and_player')
    before = run._progress_payload(state)
    assert before['board'] is None and before['display_board']['stale']
    assert before['action']['landing_confirmed'] and before['action']['state'] == 'submitted'
    state['pending_action']['confirmed'] = True
    state['desktop_last_action'] = boards.action_progress(action, board)
    state.update(scan_epoch=5, map_revision=7, pending_action=None)
    boards.remember_board(state)
    after = run._progress_payload(state)
    assert after['board']['source_key'] != after['last_action']['source_key']
    state['plane_epoch'] = 'other'
    changed = run._progress_payload(state)
    assert changed['board'] is changed['display_board'] is changed['last_action'] is None


def test_event_and_multiselect_receipts_remain_in_their_owner():
    state = board_state()
    ctx = dict(context_id='owner', event_type='healing', flow={})
    state['event_stack'] = [ctx]
    options = dict(kind='options', status='ready', subject_id=89800014, revision=11,
                   rows=[dict(id=ident, index=i + 1, selected=i == 0, disabled=False)
                         for i, ident in enumerate([86100276, 86100277])])
    obs = observe_choice({}, options, 'healing')
    choices.observe(state, ctx, obs)
    panel = choices.panels(state)['event']
    assert panel['name'] == '八音石' and panel['options'][0]['description']
    target = dict(obs['event_options'][0]['native'], command='confirm')
    choices.submitted(state, ctx, target)
    assert panel['state'] == 'submitted' and not panel['confirmed_ids']
    ctx['flow'] = {'event_pending': {'kind': 'option_submit', 'native': target}, 'event_trace': []}
    choices.accepted(state, ctx, dict(flow={'event_trace': [{'confirmed': 'option_submit'}]}), {})
    assert panel['confirmed_ids'] == [86100276]
    assert panel['receipt_sequence'] == 2
    ids = [89500080, 89500061, 89500128]
    cards = dict(kind='cards', status='ready', subject_id=86100276, revision=22, required_count=2,
                 rows=[dict(id=v, index=i + 1, selected=i != 1, disabled=False) for i, v in enumerate(ids)])
    obs = observe_choice({}, cards, None)
    choices.observe(state, ctx, obs)
    reward = choices.panels(state)['reward']
    picked = [ids[0], ids[2]]
    assert reward['selected_ids'] == picked and reward['claimed_ids'] == []
    assert reward['selected_indices'] == [1, 3]
    control = dict(obs['cards'][0]['native'], command='confirm')
    choices.submitted(state, ctx, control)
    assert reward['state'] == 'submitted'
    working = dict(reward={'desktop_ack': {'action': 'confirm_reward', 'control': control}})
    state['sequence'] = 8
    choices.accepted(state, ctx, working, dict(scene='item_replacement'))
    choices.observe(state, ctx, dict(scene='item_replacement', native={'kind': 'replacement', 'subject_id': 123}))
    assert reward['confirmed_ids'] == picked and reward['claimed_ids'] == []
    assert reward['confirmed_indices'] == [1, 3] and reward['receipt_sequence'] == 9
    state['sequence'] = 9
    choices.observe(state, ctx, {})
    assert reward['receipt_sequence'] == 9 and panel['receipt_sequence'] == 2
    discard = dict(kind='replacement', command='discard', id=123, subject_id=123)
    choices.submitted(state, ctx, discard)
    assert reward['state'] == 'discard_submitted' and not reward['claimed_ids']
    choices.accepted(state, ctx, dict(reward={'desktop_ack': {'action': 'discard_new_item', 'control': discard}}), {})
    choices.finish(state, ctx)
    assert reward['state'] == 'discarded' and not reward['claimed_ids']
    assert reward['receipt_sequence'] == 10
    state['event_stack'] = []
    assert choices.panels(state)['reward'] is None and choices.panels(state)['last_reward']['state'] == 'discarded'


def test_move_callback_and_forecast_are_scoped_to_the_observed_board():
    state = board_state()
    board = state['desktop_board']
    state.update(reason=r'OSError: C:\private\capture.png',
                 latest_scan={'json_path': 'private/scan.json', 'diagnostics': 'x' * 100000})
    action = dict(kind='move', action_id='m', expected_actor_slot=0, destination_slot=1,
                  selection_evidence='native_selected_destination', phase='node_entered',
                  binding={'native_cell': {'face': 1, 'row': 2, 'col': 3}},
                  snapshot_version=dict(plane_epoch='plane', scan_epoch=4, map_revision=6))
    state['pending_action'] = action
    state['desktop_plan'] = dict(metrics={'deadline_encounter_probability': .5}, solver={'completed_horizon': 2},
                                 plane_index=1, source_key=board['source_key'])
    view = run._progress_payload(state)
    assert view['action']['to']['slot'] == 1 and view['action']['state'] == 'submitted'
    assert 'landing_confirmed' not in view['action'] and view['last_plan']['stale']
    assert view['current_plan'] is None and 'private' not in json.dumps(view)
    ctx = dict(context_id='ctx', event_type='healing', source_action_id='m', entry_event_check={})
    state['event_stack'] = [ctx]
    trace = dict(map_id=37, status='active', records=[
        dict(coord='2:3:1', stage='callback_returned', protocol='cube.move')])
    run._read_entered_node_event(state, ctx, trace)
    choices.observe(state, ctx, {})
    landed = run._progress_payload(state)
    assert landed['action']['landing_confirmed'] and landed['event']['cell'] == coord_dict(1)
    assert run._progress_payload(state)['action'] == landed['action']
    action['destination_slot'] = 9
    assert run._progress_payload(state)['action'] is None


@pytest.mark.parametrize('mutate', [
    lambda layout: layout['cells'][4].pop('row'),
    lambda layout: layout['cells'][4].update(col=10),
    lambda layout: layout.update(player_cell={'face': 'F', 'row': -1, 'col': 0}),
    lambda layout: layout.update(inspiration_cells=['invalid']),
])
def test_invalid_display_coordinates_never_stop_the_business_scan(mutate):
    state = board_state()
    mutate(state['layout'])
    boards.remember_board(state)
    assert run._progress_payload(state)['board'] is None


def test_progress_publisher_failure_does_not_escape(monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    bus = SimpleNamespace(publish=AsyncMock())
    def invalid(_):
        raise ValueError('invalid legacy progress state')
    monkeypatch.setattr(run, '_progress_payload', invalid)
    asyncio.run(run._publish({}, bus))
    bus.publish.assert_not_awaited()


def test_positive_feedback_requires_its_owner_and_acknowledged_return():
    state = board_state()
    ctx = dict(context_id='passive', event_type='passive_reward', flow={})
    state['event_stack'] = [ctx]
    control = dict(kind='item_feedback', command='confirm', id=11400607, subject_id=11400607)
    choices.observe(state, ctx, dict(scene='event_result', native=control))
    choices.submitted(state, ctx, control)
    choices.finish(state, ctx)  # forced transition alone cannot grant an item
    assert choices.panels(state)['reward']['claimed_ids'] == []
    choices.finish(state, ctx, 'reward_chain_returned_to_owner')
    assert choices.panels(state)['reward']['claimed_ids'] == [11400607]
    ctx['context_id'] = 'new'
    assert choices.panels(state)['reward'] is None


@pytest.mark.parametrize('count', [49, 1024])
def test_full_native_offer_and_confirmed_choice_without_item_receipt(count):
    state = board_state()
    ctx = dict(context_id='offer', event_type='healing')
    state['event_stack'] = [ctx]
    ids = [89500000 + n for n in range(count)]
    snapshot = dict(kind='cards', status='ready', subject_id=86100276, revision=21,
                    rows=[dict(index=i + 1, id=id_, selected=i == count - 1, disabled=False)
                          for i, id_ in enumerate(ids)])
    obs = observe_choice({}, snapshot, None)
    choices.observe(state, ctx, obs)
    reward = choices.panels(state)['reward']
    assert [row['id'] for row in reward['options']] == ids and reward['selected_ids'] == [ids[-1]]
    target = dict(obs['cards'][-1]['native'], command='confirm')
    choices.submitted(state, ctx, target)
    choices.accepted(state, ctx, dict(reward={'desktop_ack': {'action': 'confirm_reward', 'control': target}}),
                     dict(scene='event_ending'))
    choices.finish(state, ctx, 'node_flow_returned')
    assert reward['state'] == 'confirmed' and reward['confirmed_ids'] == [ids[-1]]
    assert reward['claimed_ids'] == []


def test_opening_boon_records_only_confirmed_business_ids():
    step = dict(step='confirm_boon', boon_slot=2, recommended_slots=[1],
                next_state={'found': True, 'key': 'board_ready'})
    result = {'transitions': [dict(step='dismiss_reward', reward_id=77), step]}
    assert choices.opening_reward(result, 'cycle') is None
    step.update(boon_id=89500080, boon_ids=[89500080, 89500128])
    assert choices.opening_reward(result, 'cycle')['claimed_ids'] == []
    result['transitions'].append(dict(step='dismiss_reward', reward_id=11400607))
    receipt = choices.opening_reward(result, 'cycle')
    assert receipt['state'] == 'confirmed' and receipt['confirmed_ids'] == [89500080, 89500128]
    assert receipt['claimed_ids'] == [11400607]


def test_loop_victory_counts_only_a_verified_win_even_when_failures_count():
    class Store:
        def __init__(self):
            self.s = dict(schema=loop.SCHEMA, session_key='s', cid='loop', sequence=0, loop_count=0,
                          count_failed_runs=True, opening_strategy='source', strategy='score', dive_depth=1,
                          stage='ready', status='running', run_index=0, attempt_index=0, wins=0,
                          completed_runs=0, reason='', reason_code='', last_frame='', last_result={})
        async def get(self, key): return self.s
        async def set(self, key, value, *, persist=True): self.s = value

    async def replay():
        store = Store()
        for round_index, won in enumerate((False, True), 1):
            await loop.begin_loop_run('s', state_store=store)
            assert store.s['attempt_index'] == round_index
            assert 'desktop_child' not in store.s
            store.s['cycle_cid'] = str(round_index)
            child = run._progress_payload(board_state())
            child.update(parent_cid=str(round_index) if won else 'previous', status='completed', terminal_reached=True)
            for stage, field, values in (
                ('entry', 'deep_dive', dict(page_state='deep_dive_board')),
                ('single', 'deep_dive_planned_run', dict(terminal='settlement', terminal_reached=True, game_success=won,
                                                          desktop_progress=child)),
                ('cleanup', 'deep_dive_cleanup', dict(page_state='deep_dive_activity_home')),
            ):
                await loop.checkpoint_loop('s', stage, {field: dict(success=True, status='completed', **values)}, state_store=store)
            restored = await loop.loop_result('s', state_store=store)
            assert ('planned_run' in restored) == won
            if won:
                assert restored['cycle_cid'] == restored['planned_run']['parent_cid']
        assert (store.s['completed_runs'], store.s['wins']) == (2, 1)
    asyncio.run(replay())
