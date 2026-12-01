"""Build the PC vortex catalog from game factories or an expanded export."""
import argparse
import json
import re
import shutil
from pathlib import Path


NATIVE_BATTLE_LEVELS = {
    (89800039, 86100250): 20101954,
    (89800042, 86100259): 20101959,  # 狭路相逢 · 手下败将不足为惧
    (89800040, 86100252): 20101955,  # 防御系统故障 · 原地迎战
    (89800085, 86100297): 20101977,  # 原型机 · 测一下！
    (89800078, 86100178): 20101997,  # 扭蛋机后段 · 什么？！
}


def _dust_reward(minimum, maximum):
    return ('Reward', ((11400607, minimum, maximum),), ((11400607, None, None, None, None),), 1)


_NATIVE_OPTION_EFFECTS = {
    # 防御系统故障 · 找个地方躲起来
    (89800040, 86100253): (('Recover', 'Present', -0.2), _dust_reward(50, 150)),
    # 地板塌陷 · 快速通过
    (89800027, 86100210): (('Recover', 'Present', -0.1), _dust_reward(100, 100)),
    # 求真者 · 观察她
    (89800011, 86100120): (
        ('Reward', ((86100287, 1, 1), (86100282, 1, 1)),
         ((86100287, 'Equip', 'Random', 1, 1), (86100282, 'Buff', 'Random', 1, 1)), 1),
    ),
    # 原型机 · 为啥要帮你啊？！
    (89800085, 86100298): (
        ('Reward', ((86100167, 1, 1),), ((86100167, 'Equip', 'Random', 1, 1),), 1),
        ('Event', 89800086),
    ),
    # 骑士的承诺 · 有什么有用的东西吗？
    (89800076, 86100339): (_dust_reward(100, 100),),
    # 狭路相逢 · 以和为贵
    (89800042, 86100258): (
        ('Discard', ((11400607, 100),), 1, True),
        ('Reward', ((86100162, 1, 1),), ((86100162, 'Buff', 'Random', 2, 2),), 1),
    ),
}


def _effect_signature(effect):
    kind = effect['orderType']
    if kind == 'Recover':
        return kind, effect.get('recoverType'), effect.get('param')
    if kind == 'Reward':
        rewards = tuple((row['id'], row.get('numMin'), row.get('numMax'))
                        for row in effect.get('rewardList', []))
        packages = tuple((row['id'], row.get('packageType'), row.get('func'),
                          row.get('refreshNum'), row.get('selectNum')) for row in effect.get('packages', []))
        return kind, rewards, packages, effect.get('probability', 1)
    if kind == 'Discard':
        costs = tuple((row['id'], row['num']) for row in effect.get('discardList', []))
        return kind, costs, effect.get('param'), effect.get('isEnough')
    if kind == 'Event':
        return kind, effect.get('eventId')
    return kind,


def option_policy(effects, single=False, recurring=False):
    """Classify paths supported by the original visual event reader."""
    if not effects:
        return dict(group='End',blocked=False,supported=True,
                    unsupported_reasons=[],priority=-10)
    blocked=False; reasons=[]; groups=[]
    if single:reasons.append('单选项事件布局')
    if recurring:reasons.append('跨次遭遇事件')
    for e in effects:
        typ=e['orderType']
        if typ in ('Action','StepNum') or typ=='SpinNum' and e.get('param',0)>0:
            blocked=True
        if typ=='Recover':groups.append('Recover+' if e['param']>0 else 'Recover-')
        elif typ=='Reward':
            packages=e.get('packages',[])
            refs=e.get('rewardList',[])
            if (len(refs)==1 and refs[0].get('id')==11400607
                    and 0 < refs[0].get('numMin',0) <= refs[0].get('numMax',0)):
                groups.append('Reward.Currency')
                if len(effects)!=1:reasons.append('尘埃组合效果')
                continue
            if len(packages)!=1:reasons.append('多件或混合奖励')
            if any(r.get('numMax',1)!=1 or r.get('numMin',1)!=1 for r in refs):
                reasons.append('奖励数量或货币')
            for p in packages:
                if p.get('packageType') not in ('Buff','Equip'):
                    reasons.append('尘埃或未知奖励')
                elif not (p.get('selectNum')==1 and
                          (p.get('func')=='Random' and p.get('refreshNum')==1 or
                           p.get('func')=='Select' and p.get('refreshNum')==3)):
                    reasons.append('多件或特殊奖励包')
                groups.append('Reward.'+str(p.get('packageType'))+'.'+str(p.get('func')))
        else:
            groups.append(typ)
            if typ in ('LoseBuff','LoseEquip'):
                if e.get('loseType')!='Select' or e.get('param')!=1:reasons.append('随机或多件丢弃')
            elif typ=='Intensify':
                if e.get('param')!=1:reasons.append('多目标强化')
            elif typ not in ('Action','StepNum','SpinNum'):
                reasons.append({'Level':'事件内战斗','Event':'下一组选项','Discard':'尘埃扣除'}.get(typ,'未知效果'))
    group=':'.join(groups) or 'End'
    return dict(group=group,blocked=blocked,supported=not reasons,
                unsupported_reasons=sorted(set(reasons)),
                priority=0 if group=='Recover+' else 20 if group=='End' else 10)


def reviewed_option_policy(event_id, option_id, effects, single=False, recurring=False):
    visual = option_policy(effects, single, recurring)
    key = event_id, option_id
    previously_supported = (visual['supported'] and not visual['blocked']
                            or tuple(map(_effect_signature, effects)) == _NATIVE_OPTION_EFFECTS.get(key))
    policy = dict(group=visual['group'], blocked=False, supported=True, unsupported_reasons=[],
                  priority=visual['priority'])
    if visual['blocked'] or not visual['supported']:
        policy['native_only'] = True

    for effect in effects:
        kind = effect['orderType']
        if kind in {'Level', 'Event'}:
            field, source = ('battle_level', 'levelId') if kind == 'Level' else ('next_event_id', 'eventId')
            target = effect.get(source)
            if type(target) is not int or target <= 0 or field in policy:
                raise ValueError(f'Invalid {kind} effect for option {option_id}: {effect}')
            policy[field] = target
        elif kind == 'Reward':
            _validate_reward(effect)
        elif kind not in {'Recover', 'LoseBuff', 'LoseEquip', 'Intensify', 'Discard', 'Action', 'StepNum', 'SpinNum'}:
            raise ValueError(f'Unknown vortex effect {kind!r} on option {option_id}')

    if not (previously_supported or (key in NATIVE_BATTLE_LEVELS and
                                     NATIVE_BATTLE_LEVELS[key] == policy.get('battle_level'))):
        policy['default_fallback'] = True
    return policy


def _validate_reward(effect):
    refs = effect['rewardList']
    packages = effect['packages']
    if not refs or [p['id'] for p in packages] != [r['id'] for r in refs]:
        raise ValueError(f"Missing reward definition for {effect['id']}")
    for ref, package in zip(refs, packages):
        if not (0 < ref['numMin'] <= ref['numMax']):
            raise ValueError(f"Invalid reward quantity on {effect['id']}")
        if ref['id'] == 11400607:
            continue
        mode = package.get('func'), package.get('refreshNum'), package.get('selectNum')
        if package.get('packageType') not in {'Buff', 'Equip'} or mode not in {
                ('Random', 1, 1), ('Random', 2, 2), ('Select', 3, 1)}:
            raise ValueError(f"Unknown reward package {ref['id']} on {effect['id']}")


def expand_game_factories(config, previous_events):
    # The template builder is also executable directly from tools/.
    if __package__:
        from .build_deep_dive_event_templates import decode_factory
    else:
        from build_deep_dive_event_templates import decode_factory

    factories, hashes = {}, {}
    for name in ('RogueEventFactory', 'ActivityListFactory', 'RogueOrderFactory'):
        records, hashes[name] = decode_factory(config, name)
        factories[name] = {row['id']: row for row in records}
    pages = {id_: row for id_, row in factories['RogueEventFactory'].items()
             if row.get('func') == 'Options' and row.get('typeId') == 12601616 and not row.get('isInformalData')}
    # Keep the display order of known pages across game updates.
    ordered_ids = dict.fromkeys([event['id'] for event in previous_events] + list(pages))
    activity = factories['ActivityListFactory']
    expanded = []
    for event_id in ordered_ids:
        if event_id not in pages:
            continue
        event = dict(pages[event_id], options_expanded=[])
        for ref in event['optionList']:
            option = dict(activity[ref['id']], effects=[])
            for order in option['optionFuncList']:
                effect = dict(factories['RogueOrderFactory'][order['id']])
                if effect['orderType'] == 'Reward':
                    effect['packages'] = [activity.get(r['id'], r) for r in effect['rewardList']]
                option['effects'].append(effect)
            event['options_expanded'].append(option)
        expanded.append(event)
    return expanded, hashes


def build_catalog(source, refs, hashes, previous=None):
    previous = previous or {}
    old_pages = {page['id']: page for page in previous.get('events', [])}
    old_options = {opt['id']: opt for opt in previous.get('options', [])}
    ids = {event['id'] for event in source}
    events, options = [], {}
    for event in source:
        choices = event['options_expanded']
        recurring = '/多次触发/' in event['idCN']
        page = dict(id=event['id'], name=event['name'], variant=event['idCN'],
                    options=[o['id'] for o in choices])
        old_page = old_pages.get(event['id'], {})
        if recurring:
            next_id = event.get('nextEvent')
            if 'nextEvent' not in event and old_page.get('next_encounter_id') in ids:
                next_id = old_page['next_encounter_id']
            if next_id is not None and next_id > 0:
                page['next_encounter_id'] = next_id
        events.append(page)
        for option in choices:
            option_id = option['id']
            effects = option['effects']
            policy = reviewed_option_policy(
                event['id'], option_id, effects, single=len(choices) == 1, recurring=recurring,
            )
            if recurring:
                finished = option.get('isFinishEvent')
                if 'isFinishEvent' not in option and option_id in old_page.get('options', []):
                    finished = old_options.get(option_id, {}).get('finishes_encounter_chain')
                if finished is not None:
                    policy['finishes_encounter_chain'] = finished
            options[option_id] = dict(id=option_id, title=option['optionName'],
                                      description=re.sub('<[^>]+>', '', option['optionDes']),
                                      effects=effects, text_key=refs[option_id]['text_key'], **policy)
    targets = {o['next_event_id'] for o in options.values() if 'next_event_id' in o}
    targets.update(e['next_encounter_id'] for e in events if 'next_encounter_id' in e)
    if targets - ids:
        raise ValueError(f'Unknown next vortex page(s): {sorted(targets - ids)}')
    return dict(source_hashes=hashes, events=events, options=list(options.values()))


def publish_option_templates(plan: Path, review: Path, keys: set[str]) -> None:
    root = plan / 'templates/deep_dive'
    output = root / 'deep_dive_vortex'
    output.mkdir(parents=True, exist_ok=True)
    manifest = root / 'template_aliases.json'
    source = manifest if manifest.is_file() else (
        Path(__file__).resolve().parents[1] / 'plans/resonance_pc/templates/deep_dive/template_aliases.json'
    )
    aliases = json.loads(source.read_text(encoding='utf-8'))
    shared_copies = []
    for key in sorted(keys):
        if not key or Path(key).name != key:
            raise ValueError(f'Invalid reviewed text key: {key!r}')
        for state in ('normal', 'disabled', 'selected'):
            name = f'{key}_{state}.png'
            reviewed = review / name
            private = output / name
            shared_name = f'deep_dive_events/{name}'
            shared = root / shared_name
            alias = f'deep_dive_vortex/{name}'
            if shared.is_file() and reviewed.read_bytes() == shared.read_bytes():
                aliases[alias] = shared_name
                shared_copies.append(private)
            else:
                aliases.pop(alias, None)
                shutil.copyfile(reviewed, private)
    manifest.write_text(json.dumps(aliases, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    for path in shared_copies:
        path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--expanded', type=Path)
    inputs.add_argument('--config', type=Path, help="Game's Patch/BinaryConfig directory")
    parser.add_argument('--review', type=Path, help='Reviewed catalog and PNGs, when updating visual templates')
    parser.add_argument('--plan', type=Path, default=Path('plans/resonance_pc'))
    args = parser.parse_args()
    output = args.plan / 'data/deep_dive_vortex/catalog.json'
    review_file = args.review / 'catalog.json' if args.review else output
    review = json.loads(review_file.read_text(encoding='utf8'))
    if args.config:
        source, hashes = expand_game_factories(args.config, review['events'])
    else:
        source = json.loads(args.expanded.read_text(encoding='utf8'))
        hashes = review['source_hashes']
    previous = review
    if args.expanded and args.review and output.is_file():
        previous = json.loads(output.read_text(encoding='utf8'))
    data = build_catalog(source, {o['id']: o for o in review['options']}, hashes, previous)
    if args.review:
        publish_option_templates(args.plan, args.review, {o['text_key'] for o in data['options']})
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf8', newline='\n')
    print(f"{len(data['events'])} events, {len(data['options'])} options")


if __name__=='__main__':main()
