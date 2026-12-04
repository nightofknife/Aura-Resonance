"""Exercise the PC choice reader and both node flows with the shipped catalog."""
import json
from pathlib import Path

import pytest

from plans.resonance_pc.src.actions._deep_dive_native_choices import observe_choice
from plans.resonance_pc.src.actions._deep_dive_runtime_events import advance_context, create_context


DATA = Path(__file__).resolve().parents[2] / 'plans/resonance_pc/data'
HEALING = json.loads((DATA / 'deep_dive_events/healing.json').read_text(encoding='utf8'))
VORTEX = json.loads((DATA / 'deep_dive_vortex/catalog.json').read_text(encoding='utf8'))
HEALING_PAGES = {page['id']: page for page in HEALING['events']}
VORTEX_PAGES = {page['id']: page for page in VORTEX['events']}
VORTEX_OPTIONS = {option['id']: option for option in VORTEX['options']}
ENTRY = {'native_entry_submitted': True}


def option_panel(family, page, selected=None, revision=1):
    rows = [dict(index=i, id=oid, selected=oid == selected, disabled=False)
            for i, oid in enumerate(page['options'], 1)]
    return observe_choice({'source': 'bridge'}, dict(kind='options', status='ready', rows=rows,
                                                    revision=revision, subject_id=page['id']), family)


def select_and_confirm(context, family, page, option_id, preferences, *, revision=1, now=0):
    start = option_panel(family, page, revision=revision)
    assert start['scene'] == 'event_options' and start['event_option_id'] == page['id']
    assert [row['id'] for row in start['event_options']] == page['options']
    assert all(row.get('supported', True) and not row['blocked'] for row in start['event_options'])
    chosen = option_panel(family, page, selected=option_id, revision=revision)
    base = dict(kind='options', subject_id=page['id'], revision=revision,
                index=page['options'].index(option_id) + 1, id=option_id)
    for offset, frame, command in [(1, start, 'select'), (2, chosen, 'confirm')]:
        assert advance_context(context, frame, now + offset, event_option_policy=preferences)['status'] == 'waiting'
        step = advance_context(context, frame, now + offset + .4, event_option_policy=preferences)
        assert step['status'] == 'input_requested' and step['native'] == dict(base, command=command)
    assert context['flow']['option_decision']['selected_id'] == option_id
    # Keep presenting the submitted native selection past the retry interval.
    for offset in (3, 3.4, 6, 8, 10):
        assert advance_context(context, chosen, now + offset, event_option_policy=preferences)['status'] == 'waiting'


@pytest.mark.parametrize('family,page,option_id', [
    pytest.param('healing', HEALING_PAGES[89800014], 86100276, id='first-healing-option'),
    pytest.param('healing', HEALING_PAGES[89800014], 86100277, id='last-healing-option'),
    pytest.param('vortex', VORTEX_PAGES[89800021], 86100195, id='native-fallback'),
    pytest.param('vortex', VORTEX_PAGES[89800092], 86100311, id='battle-with-followup'),
    pytest.param('vortex', VORTEX_PAGES[89800092], 86100314, id='fourth-option'),
])
def test_native_choice_selects_and_submits_the_configured_option_once(family, page, option_id):
    context = create_context(family, 'player_move_node', 0, source_action_id='move', observation=ENTRY)
    select_and_confirm(context, family, page, option_id, {page['name']: {'order': [option_id]}})


def complete_encounter(context, page, preferences):
    ending = observe_choice({'source': 'bridge'}, dict(kind='event_end', status='ready', revision=2,
                            subject_id=page['id'], rows=[{'index': 1, 'id': page['id']}]), 'vortex')
    for now in (11, 12.2):
        step = advance_context(context, ending, now, event_option_policy=preferences)
    assert step['status'] == 'input_requested' and step['native']['kind'] == 'event_end'
    board = dict(valid=True, source='bridge', scene='board', player_turn=True, event_board=True)
    assert advance_context(context, board, 13, event_option_policy=preferences)['status'] == 'waiting'
    assert advance_context(context, board, 13.4, event_option_policy=preferences)['status'] == 'completed'


@pytest.mark.parametrize('first_id,later_id', [
    (89800069, 89800070), (89800070, 89800071), (89800072, 89800073),
    (89800073, 89800074), (89800075, 89800076),
])
def test_recurring_pages_close_then_start_as_a_new_node(first_id, later_id):
    first, later = VORTEX_PAGES[first_id], VORTEX_PAGES[later_id]
    assert first['next_encounter_id'] == later_id
    continuation = next(oid for oid in first['options']
                        if not VORTEX_OPTIONS[oid]['finishes_encounter_chain'])
    subsequent = later['options'][-1]
    preferences = {first['name']: {'order': [continuation]}, later['name']: {'order': [subsequent]}}
    original = create_context('vortex', 'player_move_node', 0, source_action_id='first-move', observation=ENTRY)
    select_and_confirm(original, 'vortex', first, continuation, preferences)
    complete_encounter(original, first, preferences)

    fresh = create_context('vortex', 'player_move_node', 60, source_action_id='later-move', observation=ENTRY)
    select_and_confirm(fresh, 'vortex', later, subsequent, preferences, revision=8, now=60)
    assert fresh['flow']['option_decision']['event'] == later['name']
