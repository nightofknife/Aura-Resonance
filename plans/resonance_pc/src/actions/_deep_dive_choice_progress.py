"""Observed, owner-scoped desktop choice panels. Control coordinates never leave the task."""
from copy import deepcopy

from ._deep_dive_board_progress import action_progress
from ._deep_dive_node_rewards import ITEM_REPLACEMENT


def _positive(value):
    return type(value) is int and value > 0


def _entry(state, context):
    owner = context.get('context_id')
    if not owner:
        return {}
    store = state.setdefault('desktop_panels', {})
    active = {ctx.get('context_id') for ctx in state.get('event_stack', ())}
    for key in list(store):
        if key not in active and key != owner:
            del store[key]
    return store.setdefault(owner, {})


def _rows(observed, cards):
    rows = []
    for item in observed[:1024]:  # existing maximum number of native choices
        control = item.get('native') or {}
        ident = control.get('id')
        if not _positive(ident):  # A visual slot or row number is not an item ID.
            continue
        row = dict(id=ident, index=control.get('index'),
                   state=('selected' if item.get('selected') else 'normal') if cards else item.get('state'))
        if cards:
            row['recommended'] = item.get('recommended') is True
        else:
            for name, key in (('name', 'title'), ('description', 'description')):
                if isinstance(item.get(key), str):
                    row[name] = item[key][:300]
        if _positive(item.get('quantity')):
            row['quantity'] = item['quantity']
        rows.append(row)
    return rows


def _panel(owner, kind, ident=None):
    return dict(owner_id=owner, kind=kind, id=ident, state='offered', options=[], selected_ids=[], confirmed_ids=[])


def _select(panel, rows):
    panel['options'] = rows
    panel['option_count'] = len(rows)
    if panel['state'] in {'offered', 'selected'}:
        panel['selected_ids'] = [row['id'] for row in rows if row.get('state') == 'selected']
        panel['selected_indices'] = [row['index'] for row in rows if row.get('state') == 'selected']
        panel['state'] = 'selected' if panel['selected_ids'] else 'offered'


def observe(state, context, observation):
    owner = context.get('context_id')
    if not owner:
        return
    entry = _entry(state, context)
    event = entry.setdefault('event', _panel(owner, context.get('event_type')))
    event['kind'] = context.get('event_type')
    if _positive(context.get('battle_level')):
        event['level_id'] = context['battle_level']
    board = state.get('desktop_board')
    action = action_progress(state.get('pending_action'), board) or state.get('desktop_last_action')
    if action and action['id'] == context.get('source_action_id'):
        event['source_key'] = action['source_key']
        event['cell' if action.get('landing_confirmed') or action['state'] == 'confirmed' else 'target_cell'] = action['to']
    if context.get('desktop_event_id') and not event.get('id'):
        event['id'] = context['desktop_event_id']
    scene = observation.get('scene')
    if scene == 'event_options':
        if (entry.get('reward') or {}).get('state') in {'claimed', 'discarded'}:
            entry['last_reward'] = entry.pop('reward')
        ident = observation.get('event_option_id')
        if event.get('options') and ident != event.get('id'):
            entry['last_event'] = deepcopy(event)
            event = entry['event'] = dict(_panel(owner, context.get('event_type'), ident),
                                          **{k: event[k] for k in ('source_key', 'cell') if k in event})
        event.update(id=ident, name=str(observation.get('event_option_name') or '')[:120])
        _select(event, _rows(observation.get('event_options') or [], False))
    cards = observation.get('cards') or []
    control = observation.get('native') or {}
    reward = entry.get('reward')
    if cards:
        rows = _rows(cards, True)
        first = cards[0].get('native') or {}
        identity = [first.get('subject_id'), first.get('revision')]
        if not reward or reward.get('panel_key') != identity:
            if reward:
                entry['last_reward'] = deepcopy(reward)
            reward = entry['reward'] = _panel(owner, 'cards', first.get('subject_id'))
            reward.update(panel_key=identity, claimed_ids=[])
        _select(reward, rows)
        reward['required_count'] = observation.get('card_count_required', 1)
    elif control.get('kind') in {'replacement', 'item_feedback'}:
        kind = control['kind']
        if not reward or (reward.get('kind') != 'cards' and reward.get('state') in {'claimed', 'discarded'} and
                          reward.get('feedback_id') != control.get('subject_id')):
            if reward:
                entry['last_reward'] = deepcopy(reward)
            reward = entry['reward'] = _panel(owner, kind)
            reward['claimed_ids'] = []
        if kind == 'replacement':
            reward['replacement'] = True
        elif _positive(control.get('subject_id')):
            if control['subject_id'] != reward.get('feedback_id'):
                reward.pop('feedback_submitted', None)
            reward['feedback_id'] = control['subject_id']
            if reward['kind'] == 'item_feedback':
                reward['id'] = control['subject_id']


def submitted(state, context, control):
    if control.get('command') not in {'confirm', 'discard'}:
        return
    entry = _entry(state, context)
    kind = control.get('kind')
    panel = entry.get('event' if kind == 'options' else 'reward')
    if not panel:
        return
    if kind in {'cards', 'options'} and control.get('id') in panel['selected_ids']:
        panel['state'] = 'submitted'
    elif kind == 'replacement' and control['command'] == 'discard':
        panel['state'] = 'discard_submitted'
    elif kind == 'item_feedback' and control.get('subject_id') == panel.get('feedback_id'):
        panel.update(state='submitted', feedback_submitted=True)


def _receipt(panel, sequence, **changes):
    if any(panel.get(key) != value for key, value in changes.items()):
        panel.update(changes, receipt_sequence=sequence)


def _ack(entry, action, control, scene, sequence):
    if not control:
        return
    if action == 'option_submit':
        event = entry.get('event')
        if (event and event['id'] == control.get('subject_id') and control.get('id') in event['selected_ids']
                and control.get('index') in event.get('selected_indices', [])):
            _receipt(event, sequence, state='confirmed', confirmed_ids=[control['id']], confirmed_indices=[control['index']])
        return
    reward = entry.get('reward')
    if not reward:
        return
    if (action in {'card_confirm', 'confirm_reward'} and control.get('id') in reward['selected_ids'] and
            control.get('index') in reward.get('selected_indices', [])):
        _receipt(reward, sequence, state='confirmed', confirmed_ids=list(reward['selected_ids']),
                 confirmed_indices=list(reward['selected_indices']))
        if scene == ITEM_REPLACEMENT:
            reward['replacement'] = True
    elif action == 'discard_new_item' and control.get('kind') == 'replacement':
        _receipt(reward, sequence, state='discarded')
    elif (action in {'dismiss_result', 'dismiss_reward'} and control.get('kind') == 'item_feedback'
          and not reward.get('replacement') and _positive(control.get('subject_id'))):
        _claim_feedback(reward, control['subject_id'], sequence)


def accepted(state, context, working, observation):
    entry = _entry(state, context)
    sequence = state.get('sequence', 0) + 1
    for prefix in ('event', 'vortex'):
        old, new = context.get('flow') or {}, working.get('flow') or {}
        pending = old.get(prefix + '_pending') or {}
        previous = len(old.get(prefix + '_trace') or ())
        for record in (new.get(prefix + '_trace') or ())[previous:]:
            if record.get('confirmed') and record['confirmed'] == pending.get('kind'):
                _ack(entry, record['confirmed'], pending.get('native'), observation.get('scene'), sequence)
    reward_ack = (working.get('reward') or {}).get('desktop_ack')
    if reward_ack and reward_ack != (context.get('reward') or {}).get('desktop_ack'):
        _ack(entry, reward_ack['action'], reward_ack['control'], observation.get('scene'), sequence)
    if context.get('reward') and not working.get('reward'):
        # _reward_step releases its owner only after a stable return to the allowed scene.
        _returned_reward(entry.get('reward'), sequence)


def option_battle_confirmed(state, context, pending):
    _ack(_entry(state, context), 'option_submit', pending.get('native'), 'battle_formation', state.get('sequence', 0) + 1)


def _claim_feedback(reward, item_id, sequence):
    ids = list(reward.get('claimed_ids', []))
    if item_id not in ids and len(ids) < 1024:
        ids.append(item_id)
    _receipt(reward, sequence, state='claimed', claimed_ids=ids)


def _returned_reward(reward, sequence):
    if not reward:
        return
    if reward['state'] == 'discard_submitted':
        _receipt(reward, sequence, state='discarded')
    elif not reward.get('replacement') and reward.get('feedback_submitted') and _positive(reward.get('feedback_id')):
        _claim_feedback(reward, reward['feedback_id'], sequence)


def finish(state, context, evidence=None):
    entry = _entry(state, context)
    if evidence in {'node_flow_returned', 'reward_chain_returned_to_owner', 'shop_tail_rewards_returned'}:
        _returned_reward(entry.get('reward'), state.get('sequence', 0) + 1)
    last = state.setdefault('desktop_last_choices', {})
    for key in ('event', 'reward'):
        candidates = [panel for panel in (last.get(key), entry.get('last_' + key), entry.get(key)) if panel]
        if candidates:
            last[key] = deepcopy(max(reversed(candidates), key=lambda panel: panel.get('receipt_sequence', -1)))


def panels(state):
    stack = state.get('event_stack') or []
    entry = ((state.get('desktop_panels') or {}).get(stack[-1].get('context_id'), {}) if stack else {})
    last = state.get('desktop_last_choices') or {}
    event = entry.get('event')
    if stack and event is None:
        event = _panel(stack[-1].get('context_id'), stack[-1].get('event_type'))
    return dict(event=event, reward=entry.get('reward'), last_event=entry.get('last_event', last.get('event')),
                last_reward=entry.get('last_reward', last.get('reward')))


def opening_offer(observation, owner):
    cards = observation.get('cards') or []
    if not cards:
        return None
    rows = _rows(cards, True)
    if not rows:
        return None
    first = cards[0].get('native') or {}
    subject = first.get('subject_id')
    panel = _panel(owner, 'opening_boon', subject)
    panel.update(panel_key=[subject, first.get('revision')], required_count=observation.get('card_count_required', 1),
                 claimed_ids=[])
    _select(panel, rows)
    return panel


def opening_reward(result, owner):
    steps = result.get('transitions') or []
    for index, step in enumerate(steps):
        destination = step.get('next_state') or {}
        if (step.get('step') != 'confirm_boon' or destination.get('found') is not True or
                destination.get('key') not in {'board_ready', 'reward_marker'}):
            continue
        ids = step.get('boon_ids') or [step.get('boon_id')]
        ids = [value for value in ids if _positive(value)]
        if ids:
            claimed = list(dict.fromkeys(record['reward_id'] for record in steps[index + 1:]
                           if record.get('step') == 'dismiss_reward' and _positive(record.get('reward_id'))))
            panel = _panel(owner, 'opening_boon')
            offer = step.get('offer') or {}
            for key in ('id', 'panel_key', 'options', 'option_count', 'required_count', 'selected_indices'):
                if key in offer:
                    panel[key] = deepcopy(offer[key])
            indices = panel.get('selected_indices')
            if indices is not None and offer.get('selected_ids') == ids:
                panel['confirmed_indices'] = list(indices)
            all_claimed = len(ids) == len(set(ids)) and set(ids) <= set(claimed)
            panel.update(state='claimed' if all_claimed else 'confirmed', selected_ids=ids,
                         confirmed_ids=ids, claimed_ids=claimed)
            return panel
    return None
