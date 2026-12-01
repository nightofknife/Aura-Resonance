import json
from pathlib import Path
import sys

import pytest

from tools.build_deep_dive_vortex_catalog import build_catalog, main, reviewed_option_policy


def test_catalog_native_paths_match_ordered_game_effects():
    catalog = json.loads(Path('plans/resonance_pc/data/deep_dive_vortex/catalog.json').read_text(encoding='utf8'))
    pages = {page['id']: page for page in catalog['events']}
    options = {option['id']: option for option in catalog['options']}
    assert len(pages) == 62 and len(options) == 168
    assert {oid for page in pages.values() for oid in page['options']} == options.keys()
    assert sum(option.get('default_fallback', False) for option in options.values()) == 72
    for option in options.values():
        assert option['supported'] and not option['blocked']
        if option.get('default_fallback'):
            assert option['native_only']
        levels = [effect['levelId'] for effect in option['effects'] if effect['orderType'] == 'Level']
        followups = [effect['eventId'] for effect in option['effects'] if effect['orderType'] == 'Event']
        assert levels == ([option['battle_level']] if 'battle_level' in option else [])
        assert followups == ([option['next_event_id']] if 'next_event_id' in option else [])
        assert all(id_ in pages for id_ in followups)
    assert (options[86100311]['battle_level'], options[86100311]['next_event_id']) == (20101978, 89800090)
    assert options[86100195]['default_fallback'] and options[86100195]['effects'][0]['param'] == 1


def test_recurring_events_keep_game_continuation_apart_from_option_followup():
    first = dict(id=1, name='理财产品', idCN='奇遇事件/多次触发/娃娃鱼理财/01理财产品', nextEvent=2)
    second = dict(id=2, name='售后纠纷', idCN='奇遇事件/多次触发/娃娃鱼理财/02售后纠纷', nextEvent=-1)
    first['options_expanded'] = [
        dict(id=10, optionName='大胆尝试', optionDes='', effects=[], isFinishEvent=False),
        dict(id=11, optionName='听起来就不靠谱', optionDes='', effects=[], isFinishEvent=True),
    ]
    second['options_expanded'] = [dict(id=20, optionName='自认倒霉', optionDes='', effects=[], isFinishEvent=True)]
    refs = {id_: {'text_key': str(id_)} for id_ in (10, 11, 20)}
    data = build_catalog([first, second], refs, {})
    assert data['events'][0]['next_encounter_id'] == 2
    assert 'next_encounter_id' not in data['events'][1]
    assert [option['finishes_encounter_chain'] for option in data['options']] == [False, True, True]
    assert all('next_event_id' not in option for option in data['options'])
    with pytest.raises(ValueError, match='Unknown next vortex page'):
        build_catalog([first], refs, {})


@pytest.mark.parametrize('effects', [
    [{'orderType': 'Level', 'levelId': -1}],
    [{'orderType': 'Event', 'eventId': 2}, {'orderType': 'Event', 'eventId': 3}],
    [{'orderType': 'Unknown'}],
    [{'id': 1, 'orderType': 'Reward', 'rewardList': [{'id': 1, 'numMin': 1, 'numMax': 1}],
      'packages': [{'id': 1, 'packageType': 'Equip', 'func': 'Select', 'refreshNum': 4, 'selectNum': 3}]}],
])
def test_unknown_game_effects_do_not_generate_runnable_choices(effects):
    with pytest.raises(ValueError):
        reviewed_option_policy(1, 10, effects)


@pytest.mark.parametrize('have_previous', [False, True])
def test_legacy_expanded_export_preserves_only_known_recurring_metadata(tmp_path, monkeypatch, have_previous):
    review = tmp_path / 'review'
    review.mkdir()
    refs = [dict(id=oid, text_key=f'text_{oid}') for oid in [10, 11, 20]]
    (review / 'catalog.json').write_text(json.dumps(dict(options=refs, source_hashes={})), encoding='utf8')
    for ref in refs:
        for state in ('normal', 'selected', 'disabled'):
            (review / f"{ref['text_key']}_{state}.png").write_bytes(b'reviewed template')
    choice = lambda oid: dict(id=oid, optionName=str(oid), optionDes='', effects=[])
    pages = [
        dict(id=1, name='一', idCN='奇遇事件/多次触发/一', options_expanded=[choice(10), choice(11)]),
        dict(id=2, name='二', idCN='奇遇事件/多次触发/二', options_expanded=[choice(20)], nextEvent=-1),
    ]
    pages[0]['options_expanded'][1]['isFinishEvent'] = False
    exported = tmp_path / 'expanded.json'
    exported.write_text(json.dumps(pages), encoding='utf8')
    plan = tmp_path / 'plan'
    output = plan / 'data/deep_dive_vortex/catalog.json'
    if have_previous:
        output.parent.mkdir(parents=True)
        previous = dict(events=[dict(id=1, next_encounter_id=2, options=[10, 11]),
                                dict(id=2, next_encounter_id=1, options=[])],
                        options=[dict(id=oid, finishes_encounter_chain=True) for oid in (10, 11, 20)])
        output.write_text(json.dumps(previous), encoding='utf8')
    monkeypatch.setattr(sys, 'argv', ['build', '--expanded', str(exported), '--review', str(review), '--plan', str(plan)])
    main()
    data = json.loads(output.read_text(encoding='utf8'))
    first, second = data['events']
    continued, explicit, unknown = data['options']
    if have_previous:
        assert first['next_encounter_id'] == 2
        assert continued['finishes_encounter_chain'] is True
    else:
        assert 'next_encounter_id' not in first
        assert 'finishes_encounter_chain' not in continued
    assert 'next_encounter_id' not in second and explicit['finishes_encounter_chain'] is False
    assert 'finishes_encounter_chain' not in unknown
