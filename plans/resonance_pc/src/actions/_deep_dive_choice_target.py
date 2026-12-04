"""Carry the identity of a client choice through selection and confirmation."""
import math
import random

from ._deep_dive_node_rewards import ITEM_REPLACEMENT, result_changed


def native_key(choice):
    return ([choice[key] for key in ('revision', 'kind', 'subject_id', 'index', 'id')]
            if choice is not None else None)


def native_control(snapshot, row):
    return dict(kind=snapshot['kind'], revision=snapshot['revision'], subject_id=snapshot['subject_id'],
                index=row['index'], id=row['id'])


def choice_signature(observation):
    return [observation['scene'], observation.get('card_count_required', 1),
            [[r['group'], r['state'], native_key(r.get('native'))]
             for r in observation.get('event_options', [])],
            [[native_key(r['native']) if 'native' in r else round(r['point'][0] / 10),
              r['selected'], r.get('recommended', False)]
             for r in observation.get('cards', [])], native_key(observation.get('native'))]


def option_set(rows):
    return [[row['title'], row['group'], native_key(row['native'])] if 'native' in row
            else [row['title'], row['group']] for row in rows]


def choice_target(row, command, point):
    if 'native' in row:
        return dict(row['native'], command=command)
    return point


def target_fields(target):
    return {'native': dict(target)} if isinstance(target, dict) else {'point': list(target)}


def pending_target(pending):
    return dict(pending['native']) if 'native' in pending else list(pending['point'])


def can_retry(pending):
    native = pending.get('native')
    return native is None or native['command'] == 'select'


def same_choice(row, pending):
    native = pending.get('native')
    return native is None or native_key(native) == native_key(row.get('native'))


def ordered_cards(rows):
    if any('native' in row for row in rows):
        return rows if all('native' in row for row in rows) else []
    return sorted(rows, key=lambda row: row['point'][0])


def preferred_card(cards):
    recommended = [card for card in cards if card.get('recommended') is True]
    return random.choice(recommended) if recommended else cards[1 if len(cards) == 3 else 0]


def next_card(observation, confirmed=None):
    """Choose one addition or the final confirmation on the current panel."""
    cards = ordered_cards(observation.get('cards', []))
    required = observation.get('card_count_required', 1)
    limit = 1024 if 'card_count_required' in observation and all('native' in card for card in cards) else 3
    if type(required) is not int or not 1 <= required <= len(cards) <= limit:
        return None, 'unsupported_reward_card_count'
    selected = [card for card in cards if card['selected']]
    if len(selected) > required:
        return None, 'native_reward_selection_changed'
    if required > 1:
        if len(selected) == required:
            return confirmed or selected[0], None
        return preferred_card([card for card in cards if not card['selected']]), None
    target = confirmed or preferred_card(cards)
    if not target.get('recommended') and any(card is not target for card in selected):
        return None, 'non_target_reward_selected'
    return target, None


def selected_before_pick(observation):
    if observation.get('card_count_required', 1) > 1:
        return {'previous_selection': [row['native']['id'] for row in observation['cards'] if row['selected']]}
    return {}


def card_pick_changed(cards, pending, target):
    if 'native' not in pending:
        return False
    if target is None:
        return True
    # Single-choice recommendations can replace the previous choice on select.
    others = {card['native']['id'] for card in cards if card['selected'] and card is not target}
    return others != set(pending.get('previous_selection', ()))


def matching_card(rows, pending):
    if 'native' in pending:
        return next((row for row in rows if same_choice(row, pending)), None)
    point = pending.get('target')
    if point is not None:
        return next((row for row in rows if 'point' in row and math.dist(row['point'], point) < 20), None)


def new_card_panel(rows, pending):
    native = pending.get('native')
    return native is not None and any('native' in row and row['native']['revision'] != native['revision']
                                      for row in rows)


def result_progress(pending, observation):
    native = pending.get('native')
    current = observation.get('native')
    if current is not None and native is not None:
        return current['revision'] != native['revision']
    if observation['scene'] == ITEM_REPLACEMENT and native is not None:
        return False
    return result_changed(pending.get('result_scene'), pending.get('visual'), observation)
