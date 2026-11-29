"""Translate the client's event choice panels into the existing event policies."""
from functools import lru_cache
import json
from pathlib import Path

from packages.resonance_shared.deep_dive_event_options import supports_native_event_option
from packages.resonance_shared.deep_dive_interval import INTERVAL_PANELS

from ._deep_dive_node_rewards import ITEM_REPLACEMENT


FORMATION_KINDS = {'formation_fill', 'formation_start', 'formation_leave'}
EVENT_CATALOGS = {'healing': 'deep_dive_events/healing.json', 'vortex': 'deep_dive_vortex/catalog.json'}


def is_formation_page(observation):
    scene = observation.get('scene')
    return scene == 'battle_formation' or (
        scene == 'native_choice_wait' and observation.get('formation_seen') is True)


@lru_cache(maxsize=2)
def _policy(event_type):
    relative_path = EVENT_CATALOGS.get(event_type)
    if relative_path is None:
        return {}, {}
    path = Path(__file__).resolve().parents[2] / 'data' / relative_path
    data = json.loads(path.read_text(encoding='utf8'))
    return ({event['id']: event for event in data['events']},
            {option['id']: option for option in data['options']})


def observe_choice(observation, snapshot, event_type):
    kind = snapshot['kind']
    status = snapshot['status']
    if status == 'absent':
        return observation
    current = dict(observation, valid=True, scene='native_choice_wait', native_choice_kind=kind,
                   native_choice_reason=snapshot.get('reason'), native_choice_status=status)
    current.pop('click', None)
    current.pop('native', None)
    subject_id = snapshot['subject_id'] if status == 'ready' else snapshot.get('subject_id')
    if kind in FORMATION_KINDS and type(subject_id) is int and subject_id > 0:
        current['formation_level_id'] = subject_id
        if snapshot.get('boss_encounter') is True:
            current['formation_boss_encounter'] = True
    wait_reason = snapshot.get('wait_reason')
    visual_formation = observation.get('scene') == 'battle_formation' and (
        kind == 'none' or kind in FORMATION_KINDS or wait_reason == 'network_busy')
    counts = {key: snapshot[key] for key in ('selected_count', 'available_count', 'required_count')
              if key in snapshot}
    if status == 'waiting':
        current['native_wait_reason'] = wait_reason
        if wait_reason == 'formation_roster_unavailable' and isinstance(snapshot.get('roster_detail'), str):
            current['formation_roster_detail'] = snapshot['roster_detail']
        if 'formation_level_id' in current or visual_formation:
            current.update(formation_seen=True, formation=counts)
    if kind in INTERVAL_PANELS and status in {'ready', 'submitted'}:
        return dict(current, scene='rest_area' if kind == 'rest_main' else 'rest_service',
                    interval=snapshot)
    if kind == 'shop':
        if status == 'waiting':
            if wait_reason != 'network_busy' and observation.get('scene') == 'shop':
                return dict(current, scene='shop', click=observation.get('click'))
            return current
        return dict(current, scene='shop', shop=snapshot)
    if status != 'ready':
        return current

    revision = snapshot['revision']
    rows = snapshot['rows']
    controls = [dict(kind=kind, revision=revision, subject_id=subject_id,
                     index=row['index'], id=row['id']) for row in rows]
    if kind == 'replacement':
        return dict(current, scene=ITEM_REPLACEMENT, native=controls[0])
    if kind == 'battle_defeat':
        retry = next((control for row, control in zip(rows, controls)
                      if row.get('action') == 'retry' and not row['disabled']), None)
        return dict(current, scene=kind, native=controls[0], battle_retry=retry)
    if kind == 'shop_feedback':
        return dict(current, scene='reward_obtained', native=controls[0])
    if kind == 'item_feedback':
        return dict(current, scene='event_result', native=controls[0])
    if kind == 'boss_entry':
        return dict(current, scene='event_entry', event_type='boss_battle', native=controls[0])
    if kind == 'event_end':
        return dict(current, scene='event_ending', native=controls[0])
    if kind in {'battle_victory', 'battle_retry_confirm'}:
        return dict(current, scene=kind, native=controls[0])
    if kind in FORMATION_KINDS:
        return dict(current, scene='battle_formation', native=controls[0], formation=counts,
                    battle_party=snapshot.get('party'))
    if kind in {'formation_quit', 'formation_finish'}:
        return dict(current, scene=kind, native=controls[0])
    if kind in {'rest_shortage', 'rest_finish'}:
        return dict(current, scene='rest_area' if kind == 'rest_shortage' else 'rest_finish', native=controls[0])
    if kind == 'cards':
        cards = [dict(native=control, selected=row['selected'], recommended=row.get('recommended') is True)
                 for row, control in zip(rows, controls)]
        return dict(current, scene='event_card_selection', cards=cards,
                    card_count_required=snapshot.get('required_count', 1))

    if kind != 'options':
        return current
    events, options = _policy(event_type)
    event = events.get(subject_id)
    if not event or any(row['id'] not in event['options'] or row['id'] not in options for row in rows):
        return dict(current, native_choice_reason=f'unknown_native_event_options:{subject_id}')
    event_options = []
    for row, control in zip(rows, controls):
        state = 'disabled' if row['disabled'] else 'selected' if row['selected'] else 'normal'
        option = dict(options[row['id']], state=state, native=control)
        if option.get('next_event_id') is not None:
            option['followup_paths'] = _followup_paths(option['next_event_id'], events, options, {subject_id})
        event_options.append(option)
    return dict(current, scene='event_options', event_options=event_options,
                event_option_name=event['name'], event_option_id=subject_id)


def _followup_paths(event_id, events, options, visited):
    """Catalogued choices from this page through the end of the current encounter."""
    if event_id in visited or event_id not in events:
        return []
    visited = visited | {event_id}
    paths = []
    for option_id in events[event_id]['options']:
        option = options[option_id]
        if not supports_native_event_option(option):
            continue
        next_page = option.get('next_event_id')
        if next_page is None:
            paths.append((option_id,))
        else:
            continuations = _followup_paths(next_page, events, options, visited)
            paths.extend((option_id, *rest) for rest in continuations)
    return paths
