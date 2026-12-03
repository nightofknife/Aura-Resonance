"""Replay the post-rotation 八音石 from the 2026-11-29 20:59 session."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.resonance_pc.src.actions import consciousness_deep_dive_planned_run_pc_actions as runtime
from plans.resonance_pc.src.actions import _deep_dive_vortex_vision as vortex


MAP = 89400016
STONE = 89800097
REST = 86100435
ITEM = 89600024
MAIN_PANEL = 'UI/CubeRogue/Main/CubeRogueMain'
BEFORE = dict(plane_index=1, rounds_remaining=5, moves_used=1, moves_total=1,
              rotations_used=0, rotations_total=1, collected_count=0, inspiration_total=3)
NEXT_TURN = dict(BEFORE, rounds_remaining=4, moves_used=0, rotations_used=0)


def screen(scene='unknown', kind='none', status='absent', **fields):
    # The host includes the outer map_id only on the player's board. On a
    # choice panel the current map comes exclusively from the event trace.
    if scene == 'board':
        fields['map_id'] = MAP
    return dict(scene=scene, player_turn=scene == 'board', kind=kind, status=status,
                panel_url=MAIN_PANEL, **fields)


def rows(*ids, selected=None):
    return [dict(index=i, id=id_, selected=id_ == selected, disabled=False)
            for i, id_ in enumerate(ids, start=1)]


def event_trace(stage=0, *, callback=False, callback_coord='2:2:1', callback_id=STONE):
    # The bridge returns protocol records only once, nested under event_trace.
    player = dict(col=2, row=2, face=1, has_template=True, has_special_item=False, template_id=86100139)
    trace = dict(status='active', response_tracking=True, map_id=MAP, round=1, moves=1, rotations=1,
                 role_moving=False, network_busy=False, need_start_round=True, need_trigger_round_end=True,
                 option_panel_visible=bool(stage), option_controls_visible=stage >= 3,
                 awaiting_reward_trigger=False, pending_rewards=0, panel_url=MAIN_PANEL, records=[])
    if stage:
        trace.update(option_event_id=STONE, option_state=stage)
        player['event_id'] = STONE
    trace.update(player=player, selected=player.copy())
    if callback:
        base = dict(protocol='cube.event', coord=callback_coord)
        trace['records'] = [
            dict(base, sequence=437, stage='send'),
            dict(base, sequence=438, stage='response_received', request=437),
            dict(base, sequence=439, stage='reply', request=437, event_id=callback_id),
            dict(base, sequence=440, stage='callback_returned', request=437,
                 event_id=callback_id, node_type='healing'),
        ]
    return trace


def options(*, selected=None):
    return screen(kind='options', status='ready', subject_id=STONE, revision=554,
                  rows=rows(86100110, REST, selected=selected), event_trace=event_trace(4))


class Replay:
    def __init__(self, monkeypatch, tmp_path, *, recovery=True):
        self.now = 10.
        monkeypatch.setattr(runtime, 'time', SimpleNamespace(monotonic=lambda: self.now, time=lambda: self.now))
        version = dict(plane_epoch='first-plane', scan_epoch=4, map_revision=7)
        rotation = dict(action_id='recovery-rotate', kind='rotate', phase='rotation_preview_wait',
                        node_event_recovery=recovery, expected_actor_slot=13, rotation_id=14,
                        started=self.now, before_hud=BEFORE.copy(), evidence=[], snapshot_version=version.copy())
        self.state = dict(status='running', phase='operation', observation_backend='bridge', **version,
                          plane_index=1, turns_completed=1, plane_turns=1, pose_epoch=5, reward_ledger={},
                          output_dir=str(tmp_path), event_stack=[], event_history=[], pending_action=rotation,
                          layout=dict(coordinate_frame='native_board', size=3, native_board={'map_id': MAP}),
                          actions=[dict(kind='move', action_id='old-move', destination_slot=13,
                                        confirmation_evidence={'node_event_missing': True})])
        self.action = Mock(return_value='submitted')
        self.choice = Mock(side_effect=lambda target: 'applied' if target['command'] == 'select' else 'submitted')
        bridge = SimpleNamespace(read_deep_dive_screen=self.read_screen, execute_deep_dive_action=self.action,
                                 execute_deep_dive_choice=self.choice)
        self.app = SimpleNamespace(controller=SimpleNamespace(bridge=bridge))
        self.feed(screen('rotate_preview'))
        assert self.action.call_args.args == ('confirm_rotate',)
        assert self.action.call_args.kwargs['face'] == 1

    def read_screen(self, *, observe_event=False):
        result = deepcopy(self.frame)
        if not observe_event:
            result.pop('event_trace', None)
        return result

    def feed(self, frame):
        async def tick():
            observation, hud = await runtime._read_bridge_observation(self.state, self.app)
            await runtime._advance_state(self.state, self.app, None, None, None, observation, hud)
        self.now += .4
        self.frame = frame
        asyncio.run(tick())

    def until(self, frame, condition):
        for _ in range(24):
            if condition() or self.state['status'] != 'running':
                break
            self.feed(frame)
        assert self.state['status'] == 'running', self.state.get('reason')
        assert condition()

    def commands(self):
        targets = [call.args[0] for call in self.choice.call_args_list]
        return [(target['kind'], target['command'], target['id']) for target in targets]

    def dismiss_reward(self):
        trace = event_trace()
        trace['panel_url'] = 'UI/CubeRogue/ItemGet/ItemGet'
        reward = screen(kind='item_feedback', status='ready', revision=553, subject_id=ITEM,
                        rows=rows(ITEM), event_trace=trace)
        reward['panel_url'] = trace['panel_url']
        self.until(reward, lambda: self.commands() == [('item_feedback', 'confirm', ITEM)])

    def open_stone(self, **callback):
        self.feed(screen(event_trace=event_trace(1, callback=True, **callback)))
        self.feed(screen(event_trace=event_trace(2)))
        self.feed(screen(kind='options', status='waiting', event_trace=event_trace(3)))

    def verify_next_turn(self):
        self.until(screen('board', turn=NEXT_TURN), lambda: self.state['phase'] == 'scan_turn')
        assert self.state['turns_completed'] == 2
        assert self.state['pending_action'] is None and self.state['event_stack'] == []
        assert [entry['action_id'] for entry in self.state['actions']] == ['old-move', 'recovery-rotate']
        assert self.state['actions'][0]['confirmation_evidence'] == {'node_event_missing': True}
        self.action.assert_called_once()


@pytest.mark.parametrize('with_reward, see_enemy', [(True, True), (True, False), (False, True)])
def test_recovery_rotation_dispatches_stone_then_resumes_next_turn(monkeypatch, tmp_path, with_reward, see_enemy):
    replay = Replay(monkeypatch, tmp_path)
    if with_reward:
        replay.dismiss_reward()
    replay.open_stone()
    replay.until(options(), lambda: ('options', 'select', REST) in replay.commands())
    replay.until(options(selected=REST), lambda: ('options', 'confirm', REST) in replay.commands())
    selected = runtime.desktop_choice.panels(replay.state)['event']
    assert selected['id'] == STONE and selected['state'] == 'submitted'
    assert selected['selected_ids'] == [REST] and selected['confirmed_ids'] == []
    for _ in range(12):  # Longer than the retry interval while the submitted option is still visible.
        replay.feed(options(selected=REST))
    ending = screen('event_ending', 'event_end', 'ready', subject_id=STONE, revision=555, rows=rows(STONE))
    replay.until(ending, lambda: ('event_end', 'confirm', STONE) in replay.commands())
    confirmed = runtime.desktop_choice.panels(replay.state)['event']
    assert confirmed['state'] == 'confirmed' and confirmed['confirmed_ids'] == [REST]
    if see_enemy:
        replay.until(screen('enemy_turn'), lambda: replay.state['phase'] == 'enemy_wait')
    replay.verify_next_turn()
    expected = [('item_feedback', 'confirm', ITEM)] if with_reward else []
    assert replay.commands() == [*expected, ('options', 'select', REST), ('options', 'confirm', REST),
                                 ('event_end', 'confirm', STONE)]
    stone, = [event for event in replay.state['event_history'] if event['event_type'] == 'healing']
    assert stone['source_action_id'] == 'recovery-rotate'


@pytest.mark.parametrize('callback,wrong_map', [
    ({'callback_coord': '2:2:3'}, False), ({'callback_id': 89800014}, False), ({}, True),
])
def test_unmatched_stone_reply_cannot_authorize_a_choice(monkeypatch, tmp_path, callback, wrong_map):
    replay = Replay(monkeypatch, tmp_path)
    replay.dismiss_reward()
    replay.open_stone(**callback)
    panel = options()
    if wrong_map:
        panel['event_trace']['map_id'] += 1
    for _ in range(12):
        if replay.state['status'] != 'running':
            break
        replay.feed(panel)
    assert replay.commands() == [('item_feedback', 'confirm', ITEM)]
    assert [entry['action_id'] for entry in replay.state['actions']] == ['old-move']
    replay.action.assert_called_once()


def test_player_moving_off_landing_after_selection_prevents_submit(monkeypatch, tmp_path):
    replay = Replay(monkeypatch, tmp_path)
    replay.open_stone()
    replay.until(options(), lambda: ('options', 'select', REST) in replay.commands())
    panel = options(selected=REST)
    panel['event_trace']['player']['row'] = 1
    replay.feed(panel)
    assert replay.state['status'] == 'blocked'
    assert replay.commands() == [('options', 'select', REST)]


def test_board_between_landing_callback_and_option_panel_keeps_rotation_pending(monkeypatch, tmp_path):
    replay = Replay(monkeypatch, tmp_path)
    replay.feed(screen(event_trace=event_trace(callback=True)))
    debited = dict(BEFORE, rotations_used=1)
    for _ in range(3):
        replay.feed(screen('board', turn=debited, event_trace=event_trace()))
    assert [entry['action_id'] for entry in replay.state['actions']] == ['old-move']
    replay.until(options(), lambda: ('options', 'select', REST) in replay.commands())


def test_rotation_reward_without_event_still_resumes_the_board(monkeypatch, tmp_path):
    replay = Replay(monkeypatch, tmp_path)
    replay.dismiss_reward()
    replay.verify_next_turn()
    assert replay.commands() == [('item_feedback', 'confirm', ITEM)]
    assert all(event['event_type'] == 'passive_reward' for event in replay.state['event_history'])


def vortex_panel(page_id, revision, *, selected=None):
    page = next(event for event in vortex.catalog()['events'] if event['id'] == page_id)
    trace = event_trace(4)
    trace['option_event_id'] = page_id
    # The landing tile retains its root event while the panel opens child pages.
    trace['player']['event_id'] = 89800091
    return screen(kind='options', status='ready', subject_id=page_id, revision=revision,
                  rows=rows(*page['options'], selected=selected), event_trace=trace)


@pytest.mark.parametrize('recovery', [True, False])
def test_rotated_vortex_returns_from_sub_battle_to_its_third_page(monkeypatch, tmp_path, recovery):
    replay = Replay(monkeypatch, tmp_path, recovery=recovery)
    replay.state['event_option_policy'] = {'坚守者': {'order': [86100309, 86100311, 86100317]}}
    replay.dismiss_reward()
    trace = event_trace(callback=True, callback_id=89800091)
    trace['records'][-1]['node_type'] = 'adventure'
    replay.feed(screen(event_trace=trace))

    def submit(page_id, revision, option):
        replay.until(vortex_panel(page_id, revision), lambda: ('options', 'select', option) in replay.commands())
        selected = vortex_panel(page_id, revision, selected=option)
        replay.until(selected, lambda: ('options', 'confirm', option) in replay.commands())
        for _ in range(4):
            replay.feed(selected)

    submit(89800091, 554, 86100309)
    submit(89800092, 555, 86100311)
    level = 20101978
    for kind, revision in [('formation_start', 556), ('battle_victory', 557)]:
        panel = screen(kind=kind, status='ready', subject_id=level, revision=revision, rows=rows(level))
        replay.until(panel, lambda: (kind, 'confirm', level) in replay.commands())
    submit(89800090, 558, 86100317)
    end = screen('event_ending', 'event_end', 'ready', subject_id=89800090, revision=559, rows=rows(89800090))
    replay.until(end, lambda: ('event_end', 'confirm', 89800090) in replay.commands())
    replay.until(screen('enemy_turn'), lambda: replay.state['phase'] == 'enemy_wait')
    replay.verify_next_turn()
    assert [entry for kind, command, entry in replay.commands() if kind == 'options' and command == 'confirm'] == [
        86100309, 86100311, 86100317,
    ]
    assert replay.commands().count(('formation_start', 'confirm', level)) == 1
    assert replay.commands().count(('battle_victory', 'confirm', level)) == 1
    assert [(ctx['event_type'], ctx['owner']) for ctx in replay.state['event_history']] == [
        ('passive_reward', 'passive_reward'), ('battle', 'vortex_sub_battle'),
        ('vortex', 'recovery_rotation' if recovery else 'rotation_node'),
    ]
