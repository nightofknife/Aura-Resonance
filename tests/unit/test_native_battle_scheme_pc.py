import base64
import json
import zlib

import pytest

from plans.resonance_pc.src.actions._native_battle_scheme import (
    DISCARD_CARD_ID, decide, import_scheme, prepare_rules,
)
from plans.resonance_pc.src.actions.native_battle_scheme_pc_actions import _run_scheme


def export(data):
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return base64.b64encode(compressor.compress(json.dumps(data).encode()) + compressor.flush()).decode()


def scheme(**overrides):
    return import_scheme(export({'roleList': ['10000854', -1, -1, -1, -1], 'header': 10000854,
                                 'discardType': 1, 'keepCardNum': 0, 'otherCard': 1,
                                 'isLeaderCardOn': True, 'isSpCardOn': False,
                                 'cardList': [{'id': '10600611', 'useType': 1, 'useParam': -1}], **overrides}))


def card(card_id, instance_id=501, **overrides):
    return {'card_id': card_id, 'instance_id': instance_id, 'owner_id': 10000854,
            'owner_instance_id': 'captain', 'owner_alive': True, 'affordable': True,
            'state': 'InHand', 'requires_target': False, **overrides}


def snapshot(*, discard=None, captain=None, **overrides):
    return {'battle_id': -72, 'phase': 'Fight', 'status': 'ready', 'native_auto': False, 'battle_frame': 41,
            'hand': [card(10600611)], 'energy': {'current': 6},
            'captain': {'enabled': False, 'card': card(10600613, -1), **(captain or {})},
            'discard_pile': {'ready': False, 'count': 0, 'confirmation_open': False, **(discard or {})},
            'allies': [{'unit_id': 10000854, 'instance_id': 'captain', 'alive': True, 'hp_ratio': .8, 'self_mask': 1}],
            'enemies': [], 'recorded_card_count': 0, 'card_rules': {}, **overrides}


def test_import_preserves_game_order_and_rejects_unreadable_code():
    imported = scheme(cardList=[{'id': '10600613', 'useType': 3, 'useParam': 5},
                                {'id': 10600611, 'useType': 2}, {'id': DISCARD_CARD_ID, 'useType': 1}])
    assert imported.roles == (10000854,)
    assert [(row.card_id, row.use_type, row.parameter) for row in imported.cards] == [
        (10600613, 3, 5), (10600611, 2, None), (DISCARD_CARD_ID, 1, None),
    ]
    with pytest.raises(ValueError, match='解码'):
        import_scheme('invalid code')
    with pytest.raises(ValueError, match='过长'):
        import_scheme(export({'padding': 'x' * (256 * 1024)}))


def test_conditions_preserve_order_and_linked_card_settings():
    strategy = scheme(cardList=[{'id': 10600610, 'useType': 3, 'useParam': 75},
                                {'id': 10600611, 'useType': 1}, {'id': 10600612, 'useType': 2}])
    rules, unsupported = prepare_rules(strategy, {'10600610': {
        'conditions': [{'id': 96200028, 'parameter_type': 'percent'}], 'linked_card_ids': [10600614],
    }})
    assert unsupported == []
    frame = snapshot(hand=[card(10600611), card(10600614, 502), card(10600612, 503)])
    assert [choice.hand_instance_id for choice in decide(frame, strategy, rules)] == [501]
    frame['allies'][0]['hp_ratio'] = .5
    assert [choice.hand_instance_id for choice in decide(frame, strategy, rules)] == [502, 501]


def test_target_rule_uses_native_mask_and_lowest_eligible_hp():
    strategy = scheme(cardList=[{'id': 10600611, 'useType': 4}])
    rules, unsupported = prepare_rules(strategy, {'10600611': {
        'conditions': [{'id': 96200031}], 'actions': [{'id': 96300003}],
    }})
    frame = snapshot(hand=[card(10600611, requires_target=True, target_mask=1)])
    frame['allies'].extend([{'instance_id': 'low-hp', 'alive': True, 'self_mask': 1, 'hp_ratio': .3},
                            {'instance_id': 'ineligible', 'alive': True, 'self_mask': 2, 'hp_ratio': .1}])
    assert unsupported == []
    assert decide(frame, strategy, rules)[0].parameters(-72) == {
        'battle_id': -72, 'hand_instance_id': 501, 'target_instance_id': 'low-hp',
    }


def test_unsupported_condition_is_reported_and_card_remains_held():
    strategy = scheme(otherCard=0, cardList=[{'id': 10600611, 'useType': 3, 'useParam': 1}])
    rules, unsupported = prepare_rules(strategy, {'10600611': {'conditions': [{'id': 99999}]}})
    assert unsupported == [{'card_id': 10600611, 'use_type': 3, 'rule_id': 99999}]
    assert decide(snapshot(), strategy, rules) == []


def test_discard_rank_and_keep_count_allow_a_ready_captain():
    strategy = scheme(discardType=2, keepCardNum=1, cardList=[{'id': DISCARD_CARD_ID, 'useType': 1},
                                                           {'id': 10600611, 'useType': 1}])
    rules, _ = prepare_rules(strategy, {})
    frame = snapshot(discard={'can_activate': True}, captain={'enabled': True, 'progress': 1})

    assert [choice.command for choice in decide(frame, strategy, rules)] == ['captain', 'discard_hand']


class ReplayBridge:
    def __init__(self, frames):
        self.frames = iter(frames)
        self.last = None
        self.actions = []
        self.reads = []
        self.elapsed = 0.0

    def read_combat_snapshot(self, **options):
        self.reads.append(options)
        self.last = next(self.frames, self.last)
        return self.last

    def execute_combat_action(self, command, **params):
        self.actions.append((command, params))
        return {'status': 'submitted', 'input_sent': True}

    def run(self, strategy, seconds=5):
        return _run_scheme(strategy, self, seconds, now=lambda: self.elapsed, sleep=self.advance)

    def advance(self, seconds):
        self.elapsed += seconds


def test_runner_waits_for_native_record_before_next_action():
    unready = {'enabled': True, 'progress': .8}
    ready = {'enabled': True, 'progress': 1}
    after_card = snapshot(hand=[], recorded_card_count=1, captain=ready,
                          last_recorded_card={'card_id': 10600611, 'is_captain': False})
    after_captain = snapshot(hand=[], recorded_card_count=2, captain=unready, phase='Victory',
                             last_recorded_card={'card_id': 10600613, 'is_captain': True})
    bridge = ReplayBridge([snapshot(captain=unready), snapshot(captain=ready), after_card, after_captain])

    result = bridge.run(scheme())

    assert result['status'] == 'battle_ended'
    assert result['confirmed'] == {'play_card': 1, 'captain': 1}
    assert bridge.actions == [('play_card', {'battle_id': -72, 'hand_instance_id': 501}),
                              ('captain', {'battle_id': -72, 'captain_owner_id': 10000854})]
    assert bridge.reads[0] == {'strategy': True, 'rule_card_ids': (10600611,)}
    assert all(options == {'strategy': True, 'rule_card_ids': ()} for options in bridge.reads[1:])


def test_runner_confirms_a_hand_card_marked_as_captain_after_a_triggered_record():
    borrowed = card(10600618, 157001, owner_id=10001478, is_role_captain_card=True)
    recorded = {'sequence': 1, 'card_id': 10600618, 'owner_id': 10001478, 'has_captain_card_sign': True}
    triggered = {'sequence': 2, 'card_id': 10600614, 'owner_id': 10000854, 'is_captain': False}
    frame = snapshot(hand=[], recorded_card_count=2, last_recorded_card=triggered,
                     recent_card_records=[recorded, triggered], phase='FightEnd')
    bridge = ReplayBridge([snapshot(hand=[borrowed]), frame])

    result = bridge.run(scheme(cardList=[{'id': 10600618, 'useType': 1}]))

    assert result['confirmed'] == {'play_card': 1}
    assert result['unconfirmed_action'] is None
    assert bridge.actions == [('play_card', {'battle_id': -72, 'hand_instance_id': 157001})]


def test_only_the_formation_captain_can_use_the_captain_slot():
    strategy = scheme()
    rules, _ = prepare_rules(strategy, {})
    other_role_card = card(10600618, 157001, owner_id=10001478, is_role_captain_card=True)
    frame = snapshot(hand=[other_role_card], captain={'enabled': True, 'progress': 1,
                                                     'card': card(10600618, -1, owner_id=10001478)})

    assert [(decision.command, decision.hand_instance_id) for decision in decide(frame, strategy, rules)] == [
        ('play_card', 157001),
    ]


def test_runner_confirms_only_the_discard_it_started():
    prompt = snapshot(discard={'ready': True, 'confirmation_open': True})
    available = snapshot(discard={'ready': True, 'can_activate': True}, hand=[card(99999)])
    after = snapshot(discard={'count': 1}, hand=[], phase='FightEnd')
    bridge = ReplayBridge([prompt, available, prompt, prompt, after])

    result = bridge.run(scheme(discardType=3, otherCard=2))

    assert bridge.actions == [('discard_hand', {'battle_id': -72}), ('confirm_discard', {'battle_id': -72})]
    assert result['confirmed'] == {'discard_hand': 1}
    assert result['submitted']['confirm_discard'] == 1


def test_runner_exits_when_game_auto_is_enabled_or_battle_changes():
    bridge = ReplayBridge([snapshot(native_auto=True)])
    assert bridge.run(scheme())['status'] == 'native_auto_enabled'
    assert bridge.actions == []
    bridge = ReplayBridge([snapshot(), snapshot(battle_id=-90)])
    assert bridge.run(scheme())['status'] == 'battle_changed'
    assert len(bridge.actions) == 1


def test_runner_does_not_repeat_unconfirmed_native_operation():
    bridge = ReplayBridge([snapshot()])
    result = bridge.run(scheme())
    assert result['status'] == 'action_unconfirmed'
    assert result['confirmed'] == {}
    assert len(bridge.actions) == 1


def test_runner_requires_the_scheme_formation_before_sending_input():
    bridge = ReplayBridge([snapshot(allies=[{'unit_id': 10000855}])])
    result = bridge.run(scheme())
    assert result['status'] == 'formation_mismatch'
    assert result['battle_id'] == -72
    assert bridge.actions == []


def test_runner_stops_on_settlement_when_the_combat_phase_still_says_fight():
    settled = snapshot(panel='UI/Settlement/Settlement', recorded_card_count=1,
                       last_recorded_card={'card_id': 10600611, 'is_captain': False})
    bridge = ReplayBridge([snapshot(), settled])
    result = bridge.run(scheme())
    assert result['status'] == 'battle_ended'
    assert result['phase'] == 'Fight'
    assert result['confirmed'] == {'play_card': 1}
    assert bridge.actions == [('play_card', {'battle_id': -72, 'hand_instance_id': 501})]

    bridge = ReplayBridge([settled])
    assert bridge.run(scheme())['status'] == 'battle_already_ended'
    assert bridge.actions == []
