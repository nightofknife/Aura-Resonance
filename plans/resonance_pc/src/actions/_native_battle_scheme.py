"""Import the game's scheme code and choose actions from native combat snapshots."""

import base64
import binascii
import json
import random
import zlib
from collections.abc import Callable
from dataclasses import dataclass


DISCARD_CARD_ID = 10600474
MAX_SCHEME_BYTES = 256 * 1024
MAX_SCHEME_CARDS = 128


def _integer(value, label, minimum, maximum=2_147_483_647):
    if isinstance(value, str) and len(value) <= 11:
        digits = value.removeprefix('-')
        if digits.isascii() and digits.isdecimal():
            value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"自律方案中的 {label} 无效")
    return value


def _number(value):
    return type(value) in (int, float) and abs(value) <= 2_147_483_647


@dataclass(frozen=True)
class CardRule:
    card_id: int
    use_type: int
    parameter: float | None


@dataclass(frozen=True)
class Scheme:
    roles: tuple[int, ...]
    captain_id: int
    cards: tuple[CardRule, ...]
    discard: int
    keep_cards: int
    other_cards: int
    prefer_captain: bool
    prefer_special: bool


def import_scheme(code: str) -> Scheme:
    if not isinstance(code, str) or len(code) > MAX_SCHEME_BYTES * 2:
        raise ValueError("自律方案码无效或过长")
    try:
        compressed = base64.b64decode(''.join(code.split()), validate=True)
        reader = zlib.decompressobj(-zlib.MAX_WBITS)
        raw = reader.decompress(compressed, MAX_SCHEME_BYTES + 1)
        if len(raw) > MAX_SCHEME_BYTES or not reader.eof or reader.unused_data:
            raise ValueError("自律方案压缩数据不完整或过长")
        data = json.loads(raw.decode('utf-8-sig'))
    except (binascii.Error, zlib.error, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("无法解码游戏自律方案码") from exc
    if not isinstance(data, dict):
        raise ValueError("自律方案缺少配置对象")
    roles = data.get('roleList')
    rows = data.get('cardList')
    if not isinstance(roles, list) or not 1 <= len(roles) <= 5:
        raise ValueError("自律方案缺少有效的编队角色")
    roles = tuple(_integer(role, 'roleList', -1) for role in roles)
    roles = tuple(role for role in roles if role not in (-1, 0))
    captain = _integer(data.get('header'), 'header', 1)
    if captain not in roles or len(set(roles)) != len(roles):
        raise ValueError("自律方案的队长或编队角色无效")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_SCHEME_CARDS:
        raise ValueError("自律方案缺少有效的出牌列表")
    rules = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("自律方案中的卡牌设置无效")
        card_id = _integer(row.get('id'), 'cardList.id', 1)
        if card_id in seen:
            raise ValueError(f"自律方案包含重复卡牌 {card_id}")
        seen.add(card_id)
        parameter = row.get('useParam')
        if not _number(parameter):
            parameter = None
        rules.append(CardRule(card_id, _integer(row.get('useType'), 'useType', 1, 128), parameter))

    def flag(key):
        value = data.get(key)
        if type(value) is not bool:
            raise ValueError(f"自律方案中的 {key} 无效")
        return value

    return Scheme(roles, captain, tuple(rules),
                  _integer(data.get('discardType'), 'discardType', 1, 3),
                  _integer(data.get('keepCardNum'), 'keepCardNum', 0, 64),
                  _integer(data.get('otherCard'), 'otherCard', 0, 2),
                  flag('isLeaderCardOn'), flag('isSpCardOn'))


@dataclass(frozen=True)
class Decision:
    command: str
    card_id: int | None = None
    hand_instance_id: int | None = None
    target_instance_id: str | None = None

    def parameters(self, battle_id: int) -> dict:
        params = {'battle_id': battle_id}
        if self.hand_instance_id is not None:
            params['hand_instance_id'] = self.hand_instance_id
        if self.target_instance_id is not None:
            params['target_instance_id'] = self.target_instance_id
        return params


@dataclass(frozen=True)
class ConditionContext:
    snapshot: dict
    card: dict
    parameter: float | None


@dataclass(frozen=True)
class Condition:
    matches: Callable[[ConditionContext], bool]
    needs_parameter: bool = True


def _energy(ctx):
    return (ctx.snapshot.get('energy') or {}).get('current')


def _low_ally_hp(ctx):
    return any(unit.get('alive') and _number(unit.get('hp_ratio')) and unit['hp_ratio'] < ctx.parameter
               for unit in ctx.snapshot['allies'] + ctx.snapshot.get('additional_allies', []))


# Each handler receives the snapshot, live card and decoded parameter.
CONDITIONS = {
    96200026: Condition(lambda ctx: len(ctx.snapshot['hand']) > ctx.parameter),
    96200028: Condition(_low_ally_hp),
    96200029: Condition(lambda ctx: _number(_energy(ctx)) and _energy(ctx) < ctx.parameter),
    96200030: Condition(lambda ctx: _number(_energy(ctx)) and _energy(ctx) >= ctx.parameter),
    96200031: Condition(lambda ctx: len(ctx.snapshot['hand']) <= ctx.parameter),
}

# The ExActList can replace the card's normal target selector.
TARGET_ACTIONS = {
    96300001: ('both', 'nearest'),
    96300002: ('enemies', 'random'),
    96300003: ('allies', 'lowest_hp_ratio'),
    96300004: ('both', 'random'),
    96300005: ('enemies', 'farthest'),
    96300007: ('allies', 'self'),
    96300008: ('allies', 'random'),
    96300009: ('allies', 'captain'),
    96300010: ('allies', 'highest_attack'),
    96300012: ('allies', 'highest_hp'),
    96300015: ('allies', 'highest_other_attack'),
    96300016: ('allies', 'highest_other_hp'),
    96300017: ('allies', 'lowest_other_hp_ratio'),
    96300018: ('allies', 'slot'),
}


@dataclass(frozen=True)
class PreparedRule:
    use: str
    priority: int
    rule_id: int | None = None
    parameter: float | None = None


def prepare_rules(scheme, catalog: dict) -> tuple[dict[int, PreparedRule], list[dict]]:
    rules, aliases, unsupported = {}, {}, []
    for rank, card in enumerate(scheme.cards):
        data = catalog.get(str(card.card_id)) or {}
        if card.card_id == DISCARD_CARD_ID:
            continue
        if card.use_type <= 2:
            rule = PreparedRule('play' if card.use_type == 1 else 'disabled', rank)
        else:
            conditions = data.get('conditions', [])
            actions = data.get('actions', [])
            choices = [('condition', item) for item in conditions] + [('target', item) for item in actions]
            index = card.use_type - 3
            use, descriptor = choices[index] if index < len(choices) else ('missing', {})
            rule_id = descriptor.get('id')
            parameter = card.parameter
            if parameter is not None and descriptor.get('parameter_type') == 'percent':
                parameter /= 100
            condition = CONDITIONS.get(rule_id)
            invalid_condition = use == 'condition' and (condition is None or condition.needs_parameter and parameter is None)
            invalid_target = use == 'target' and (rule_id not in TARGET_ACTIONS or rule_id == 96300018
                                                  and parameter not in (1, 2, 3, 4, 5))
            if invalid_condition or invalid_target or use == 'missing':
                unsupported.append({'card_id': card.card_id, 'use_type': card.use_type, 'rule_id': rule_id})
                use = 'disabled'
            rule = PreparedRule(use, rank, rule_id, parameter)
        rules[card.card_id] = rule
        for linked_id in data.get('linked_card_ids', []):
            aliases.setdefault(linked_id, rule)
    # Explicit entries override options inherited from a card that can transform into them.
    return {**aliases, **rules}, unsupported


def _target(snapshot, card, scheme, rule):
    if not card.get('requires_target') and rule.use != 'target':
        return ''
    mask = card.get('target_mask', 0)
    if type(mask) is not int or mask == 0:
        return None
    if rule.use == 'target':
        side, selector = TARGET_ACTIONS[rule.rule_id]
    elif card.get('target_color') == 'HealTest':
        side, selector = 'allies', 'lowest_hp_ratio'
    else:
        side, selector = 'both', 'nearest'
    allies = snapshot['allies'] + snapshot.get('additional_allies', [])
    units = {'allies': allies, 'enemies': snapshot['enemies'], 'both': allies + snapshot['enemies']}[side]
    candidates = [unit for unit in units if unit.get('alive') and unit.get('instance_id')
                  and (unit.get('self_mask') or 0) & mask]
    owner = card.get('owner_instance_id')
    if selector == 'self':
        candidates = [unit for unit in candidates if unit['instance_id'] == owner]
    elif selector == 'captain':
        candidates = [unit for unit in candidates if unit.get('unit_id') == scheme.captain_id]
    elif selector == 'slot':
        candidates = [unit for unit in candidates if unit.get('role_index') == rule.parameter]
    elif '_other_' in selector:
        candidates = [unit for unit in candidates if unit['instance_id'] != owner]
        selector = selector.replace('_other_', '_')
    if not candidates:
        return None
    if selector == 'random':
        return random.choice(candidates)['instance_id']
    if selector in ('self', 'captain', 'slot'):
        return candidates[0]['instance_id']
    if selector in ('nearest', 'farthest'):
        caster = next((unit for unit in allies if unit.get('instance_id') == owner), {})
        if not all(_number(caster.get(axis)) for axis in ('x', 'z')):
            return candidates[0]['instance_id'] if rule.use != 'target' else None
        candidates = [unit for unit in candidates if all(_number(unit.get(axis)) for axis in ('x', 'z'))]
        pick = min if selector == 'nearest' else max
        return pick(candidates, key=lambda unit: (unit['x'] - caster['x']) ** 2
                    + (unit['z'] - caster['z']) ** 2)['instance_id'] if candidates else None
    field, sort = {'lowest_hp_ratio': ('hp_ratio', min), 'highest_attack': ('attack', max),
                   'highest_hp': ('hp', max)}[selector]
    candidates = [unit for unit in candidates if _number(unit.get(field))]
    return sort(candidates, key=lambda unit: unit[field])['instance_id'] if candidates else None


def decide(snapshot: dict, scheme, rules, skipped=frozenset()) -> list[Decision]:
    hand = snapshot['hand']
    discard = snapshot['discard_pile']
    if discard.get('confirmation_open'):
        return []
    discard_ready = discard.get('can_activate') is True and ('discard_hand', None) not in skipped
    choices = []
    captain = snapshot['captain']
    captain_card = captain.get('card') or {}
    ready_captain = captain.get('enabled') is True and (captain.get('progress') or 0) >= 1
    cards = [('play_card', card) for card in hand if card.get('state') == 'InHand']
    if ready_captain and captain_card.get('owner_id') == scheme.captain_id:
        cards.append(('captain', captain_card))
    for command, card in cards:
        instance = card.get('instance_id') if command == 'play_card' else None
        if (command, instance) in skipped or not card.get('owner_alive') or not card.get('affordable'):
            continue
        if command == 'play_card' and (type(instance) is not int or instance <= 0 or len(hand) <= scheme.keep_cards):
            continue
        rule = rules.get(card.get('card_id'))
        if rule is None:
            if scheme.other_cards == 2 and command != 'captain':
                continue
            rule = PreparedRule('play', -1 if scheme.other_cards == 0 else MAX_SCHEME_CARDS)
        if rule.use == 'disabled' or (rule.use == 'condition' and not CONDITIONS[rule.rule_id].matches(
                ConditionContext(snapshot, card, rule.parameter))):
            continue
        target = _target(snapshot, card, scheme, rule)
        if target is None:
            continue
        priority = rule.priority
        if command == 'captain' and scheme.prefer_captain:
            priority = -4
        elif scheme.prefer_special and card.get('is_special'):
            priority = -3
        choices.append((priority, Decision(command, card.get('card_id'), instance, target or None)))
    if discard_ready and scheme.discard in (2, 3):
        discard_row = next(((rank, card) for rank, card in enumerate(scheme.cards)
                            if card.card_id == DISCARD_CARD_ID), None)
        rank, rule = discard_row or (0, None)
        if rule is None or rule.use_type != 2:
            if scheme.discard == 2 or (rule is not None and rule.use_type == 4):
                choices.append((rank, Decision('discard_hand')))
            elif not choices:
                choices.append((rank, Decision('discard_hand')))
    return [decision for _, decision in sorted(choices, key=lambda choice: choice[0])]
