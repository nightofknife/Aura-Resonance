import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from plans.resonance_pc.src.actions import consciousness_deep_dive_pc_actions as entry
from plans.resonance_pc.src.actions._deep_dive_choice_progress import opening_reward
from plans.resonance_pc.src.actions._deep_dive_snapshots import read_snapshot


class Replay:
    ids = [89500080, 89500061, 89500128]

    def __init__(self):
        self.selected = []
        self.calls = []

    def read_deep_dive_choice(self):
        self.calls.append('read')
        return dict(kind='cards', status='ready', subject_id=86100156, revision=14, required_count=2,
                    rows=[dict(index=i, id=value, selected=value in self.selected, disabled=False)
                          for i, value in enumerate(self.ids, 1)])

    def execute_deep_dive_choice(self, target):
        self.calls.append((target['command'], target['id']))
        if target['command'] == 'select':
            self.selected.append(target['id'])
            return 'applied'
        return 'submitted'


@pytest.mark.parametrize('arrives', [True, False])
def test_opening_public_action_publishes_observed_choices_and_terminal_receipt(monkeypatch, arrives):
    for name in ('_open_depth_page', '_start_at_depth', '_confirm_opening_strategy', '_click_until_original_absent'):
        monkeypatch.setattr(entry, name, AsyncMock(return_value={}))
    monkeypatch.setattr(entry, 'aura_sleep', AsyncMock())
    if arrives:
        destination = AsyncMock(return_value=(entry._BOARD_READY, SimpleNamespace(found=True)))
    else:
        destination = AsyncMock(side_effect=entry.ConsciousnessDeepDiveError('board_unconfirmed', '尚未确认棋盘'))
    monkeypatch.setattr(entry, '_wait_for_boon_destination', destination)
    replay = Replay()
    bus = SimpleNamespace(publish=AsyncMock())
    capture = SimpleNamespace(success=True, image=np.zeros((32, 32, 3), dtype=np.uint8))
    app = SimpleNamespace(controller=SimpleNamespace(bridge=replay), capture_async=AsyncMock(return_value=capture))
    scope = SimpleNamespace(data={'cid': 'entry', 'parent_cid': 'cycle'})
    result = asyncio.run(entry.resonance_pc_consciousness_deep_dive_enter_stage(
        app=app, engine=object(), vision=object(), context=scope, event_bus=bus))
    events = [call.args[0] for call in bus.publish.await_args_list]
    assert {e.name for e in events} == {'task.resonance_pc_deep_dive_opening_progress'}
    payloads = [e.payload for e in events]
    for idx, data in enumerate(payloads, 1):
        assert (data['schema'], data['cid'], data['parent_cid'], data['sequence']) == (
            'resonance_pc.deep_dive_opening.v1', 'entry', 'cycle', idx)
        assert data['reward']['owner_id'] == 'cycle'
        assert [row['id'] for row in data['reward']['options']] == replay.ids
        assert data['reward']['claimed_ids'] == []
    panels = [p['reward'] for p in payloads]
    assert [p['state'] for p in panels] == ['offered', 'selected', 'selected', 'submitted'] + (['confirmed'] if arrives else [])
    assert [len(p['selected_ids']) for p in panels[:4]] == [0, 1, 2, 2]
    assert panels[3]['confirmed_ids'] == []
    if arrives:
        receipt = panels[-1]
        assert receipt['selected_ids'] == receipt['confirmed_ids'] == [value for value in replay.ids if value in replay.selected]
        assert receipt['selected_indices'] == receipt['confirmed_indices']
        assert receipt['receipt_sequence'] == payloads[-1]['sequence']
        recovered = opening_reward(result, 'cycle')
        assert {k: v for k, v in receipt.items() if k != 'receipt_sequence'} == recovered
    else:
        assert result['status'] == 'blocked' and panels[-1]['state'] == 'submitted'
        assert read_snapshot(result['last_frame']).startswith(b'\x89PNG\r\n\x1a\n')
    # Publishing / restoring the same observations adds no calls to the current interaction loop.
    baseline = Replay()
    asyncio.run(entry._submit_opening_boon(baseline))
    assert baseline.calls == replay.calls


def test_repeated_opening_panel_does_not_advance_sequence():
    bus = SimpleNamespace(publish=AsyncMock())
    report = entry._OpeningProgress(bus, 'a', 'parent')
    panel = {'state': 'selected', 'selected_ids': [89500080]}
    async def observe():
        for _ in range(3):
            await report.emit(dict(panel))
    asyncio.run(observe())
    bus.publish.assert_awaited_once()
    assert report.sequence == 1


def test_opening_duplicate_selected_ids_retain_slots_and_one_feedback_does_not_grant_two():
    item = 89500080
    result = {'transitions': [
        {'step': 'confirm_boon', 'boon_ids': [item, item], 'offer': {
            'selected_ids': [item, item], 'selected_indices': [1, 3],
            'options': [{'id': item, 'index': i} for i in (1, 3)]},
         'next_state': {'found': True, 'key': 'reward_marker'}},
        {'step': 'dismiss_reward', 'reward_id': item},
    ]}
    panel = opening_reward(result, 'owner')
    assert panel['confirmed_indices'] == [1, 3] and panel['confirmed_ids'] == [item, item]
    assert panel['claimed_ids'] == [item] and panel['state'] == 'confirmed'
