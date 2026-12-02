"""Run an imported scheme against the current native PC battle."""

import time
from collections import Counter
from dataclasses import dataclass

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.scheduler.operation_scope import current_operation_scope

from ._native_battle_scheme import Decision, decide, import_scheme, prepare_rules


POLL_SECONDS = 0.12
ACK_SECONDS = 3.0
SETTLEMENT_PANEL = 'UI/Settlement/Settlement'


@dataclass
class PendingAction:
    decision: Decision
    before: dict
    deadline: float
    discard_confirmed: bool = False

    def acknowledged(self, snapshot):
        if self.decision.command == 'discard_hand':
            old = self.before['discard_pile']
            new = snapshot['discard_pile']
            if new.get('confirmation_open'):
                return False
            return (old.get('ready') is True and new.get('ready') is False
                    or new.get('count', 0) > old.get('count', 0))
        before = self.before.get('recorded_card_count')
        after = snapshot.get('recorded_card_count')
        is_captain = self.decision.command == 'captain'
        hand_left = not is_captain and not any(
            card.get('instance_id') == self.decision.hand_instance_id and card.get('state') == 'InHand'
            for card in snapshot['hand'])
        if type(before) is int and type(after) is int:
            if after <= before:
                return False
            if is_captain:
                card_before = self.before['captain'].get('card') or {}
            else:
                card_before = next((card for card in self.before['hand']
                                    if card.get('instance_id') == self.decision.hand_instance_id), {})
            owner = card_before.get('owner_id')
            records = snapshot.get('recent_card_records')
            if records is None:
                records = [dict(snapshot.get('last_recorded_card') or {}, sequence=after)]
            # The log marks some cards from the hand with the captain icon as well.
            return any(record['sequence'] > before
                       and record.get('card_id') == self.decision.card_id
                       and (owner is None or record.get('owner_id', owner) == owner)
                       and (record.get('has_captain_card_sign', record.get('is_captain')) is is_captain
                            or hand_left)
                       for record in records)
        if is_captain:
            progress = snapshot['captain'].get('progress')
            return progress is not None and progress < self.before['captain']['progress']
        return hand_left


def _run_scheme(scheme, bridge, timeout_seconds, *, now=time.monotonic, sleep=time.sleep):
    stop_at = now() + timeout_seconds
    battle_id = None
    rules = None
    rule_ids = tuple(card.card_id for card in scheme.cards)
    unsupported = []
    submitted, confirmed, blocked = Counter(), Counter(), Counter()
    unavailable_until = {}
    last_confirmed = None
    pending = None
    snapshot = {}

    def finish(status, **extra):
        return {'status': status, 'battle_id': battle_id, 'phase': snapshot.get('phase'),
                'panel': snapshot.get('panel'),
                'submitted': dict(submitted), 'confirmed': dict(confirmed), 'blocked': dict(blocked),
                'last_confirmed': last_confirmed, 'unsupported_rules': unsupported, **extra}

    while now() < stop_at:
        snapshot = bridge.read_combat_snapshot(strategy=True, rule_card_ids=rule_ids if rules is None else ())
        phase = snapshot.get('phase')
        if snapshot.get('native_auto') is True:
            return finish('native_auto_enabled')
        current_id = snapshot.get('battle_id')
        if battle_id is not None and current_id is not None and current_id != battle_id:
            return finish('battle_changed')
        ready = snapshot.get('status') == 'ready' and type(current_id) is int
        if ready and pending and pending.acknowledged(snapshot):
            action = pending.decision
            confirmed[action.command] += 1
            last_confirmed = {'command': action.command, 'card_id': action.card_id,
                              'hand_instance_id': action.hand_instance_id, 'battle_frame': snapshot.get('battle_frame')}
            pending = None
        if snapshot.get('panel') == SETTLEMENT_PANEL and battle_id is None:
            return finish('battle_already_ended')
        if battle_id is not None and (phase in ('FightEnd', 'Victory') or snapshot.get('panel') == SETTLEMENT_PANEL):
            return finish('battle_ended', unconfirmed_action=pending.decision.command if pending else None)
        if battle_id is not None and snapshot.get('wait_reason') == 'battle_manager_unavailable':
            return finish('battle_left', unconfirmed_action=pending.decision.command if pending else None)
        if pending and now() >= pending.deadline:
            return finish('action_unconfirmed', command=pending.decision.command, card_id=pending.decision.card_id)
        if not ready or phase != 'Fight':
            sleep(POLL_SECONDS)
            continue
        if snapshot.get('native_auto') is not False:
            return finish('native_auto_state_unknown')
        if rules is None:
            battle_id = current_id
            live_roster = {unit.get('unit_id') for unit in snapshot['allies']}
            live_captain = (snapshot['captain'].get('card') or {}).get('owner_id')
            if live_roster != set(scheme.roles) or (live_captain is not None and live_captain != scheme.captain_id):
                return finish('formation_mismatch', live_roster=sorted(role for role in live_roster if role is not None),
                              live_captain=live_captain, scheme_roster=list(scheme.roles),
                              scheme_captain=scheme.captain_id)
            catalog = snapshot.get('card_rules')
            if not isinstance(catalog, dict):
                return finish('rule_catalog_unavailable')
            rules, unsupported = prepare_rules(scheme, catalog)
        if pending:
            if (pending.decision.command == 'discard_hand' and not pending.discard_confirmed
                    and snapshot['discard_pile'].get('confirmation_open')):
                receipt = bridge.execute_combat_action('confirm_discard', battle_id=battle_id)
                if receipt.get('status') == 'submitted' and receipt.get('input_sent') is True:
                    submitted['confirm_discard'] += 1
                    pending.discard_confirmed = True
                    pending.deadline = now() + ACK_SECONDS
                elif receipt.get('status') != 'blocked' or receipt.get('input_sent') is not False:
                    return finish('action_unconfirmed', command='confirm_discard')
            sleep(POLL_SECONDS)
            continue

        unavailable_until = {key: until for key, until in unavailable_until.items() if now() < until}
        for action in decide(snapshot, scheme, rules, unavailable_until):
            parameters = action.parameters(battle_id)
            if action.command == 'captain':
                parameters['captain_owner_id'] = scheme.captain_id
            receipt = bridge.execute_combat_action(action.command, **parameters)
            if receipt.get('status') == 'submitted' and receipt.get('input_sent') is True:
                submitted[action.command] += 1
                pending = PendingAction(action, snapshot, now() + ACK_SECONDS)
                break
            if receipt.get('status') != 'blocked' or receipt.get('input_sent') is not False:
                return finish('action_unconfirmed', command=action.command, card_id=action.card_id)
            reason = receipt.get('reason', 'unknown')
            blocked[reason] += 1
            if reason in ('battle_changed', 'battle_unavailable', 'manual_battle_unavailable'):
                break
            unavailable_until[action.command, action.hand_instance_id] = now() + 0.5
        sleep(POLL_SECONDS)

    if pending:
        return finish('action_unconfirmed', command=pending.decision.command, card_id=pending.decision.card_id)
    return finish('timeout' if battle_id is not None else 'battle_not_ready')


@action_info(name='resonance_pc.run_native_battle_scheme', public=False, visibility="private", read_only=False,
             description='Import a game auto-battle code and run its rules through the native combat bridge.')
@requires_services(bridge='resonance_pc_input_bridge')
def run_native_battle_scheme(scheme_code: str, timeout_seconds: int = 300, bridge=None) -> dict:
    if isinstance(timeout_seconds, bool) or int(timeout_seconds) != timeout_seconds or not 1 <= timeout_seconds <= 1800:
        raise ValueError('战斗时限须为 1 到 1800 秒之间的整数')
    scheme = import_scheme(scheme_code)
    scope = current_operation_scope()
    return _run_scheme(scheme, bridge, timeout_seconds, sleep=scope.sleep if scope else time.sleep)
