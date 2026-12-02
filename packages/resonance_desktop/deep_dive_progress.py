"""Build the independent-task inspector from Deep Dive worker snapshots."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
import json
from math import isfinite

from .paths import resolve_application_root


_LOOP_STAGES = {'ready': '检查活动首页', 'entry': '进入活动', 'single': '单局运行',
                'cleanup': '结算收尾', 'activity_home': '已回到活动首页'}
_PHASES = {
    'check': '检查关卡', 'initializing': '检查关卡', 'scan_turn': '读取棋盘', 'accept_scan': '核对棋盘',
    'reset_wide': '重置视角', 'wide_reference': '定位棋盘', 'read_registration_anchors': '补读定位图案',
    'supplement_cells': '补读目标格', 'planning': '计算行动方案', 'operation': '执行玩家行动',
    'operation_outcome': '确认行动结果', 'verify_move': '核验玩家位置', 'event_dispatch': '处理节点事件',
    'enemy_wait': '等待奇点行动', 'plane_transition': '等待位面转换', 'rest_area': '处理位面间隙',
    'next_plane_wait': '等待下一位面', 'shortage_settlement': '缺员结算',
    'formation_shortage_settlement': '编队缺员结算', 'node_event_restart': '处理本局重开', 'stopped': '已停止',
}
_OPENING = {'source': '源流之策', 'waxing_waning': '盈缺之策', 'revival': '回生之策', 'defense': '捍卫之策'}
_OUTCOMES = {'victory': '胜利', 'failure': '失败', 'unknown': '胜负未确认'}


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _natural(value):
    return type(value) is int and value >= 0


@lru_cache(maxsize=1)
def _member_names():
    catalog = resolve_application_root() / 'plans/resonance_pc/data/meta/love_bento.json'
    try:
        data = json.loads(catalog.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        return {}
    roles = _mapping(data).get('roles')
    if not isinstance(roles, list):
        return {}
    return {row['id']: row['name'] for row in roles
            if isinstance(row, Mapping) and type(row.get('id')) is int and isinstance(row.get('name'), str)}


def _party_text(snapshot):
    party = _mapping(snapshot.get('observed_party'))
    members = party.get('members')
    if not isinstance(members, list):
        return '尚未取得编队或位面间隙的名单'
    if not members:
        return '上次读取时未选成员'
    names = _member_names()
    return '、'.join(names.get(member, f'角色 #{member}') for member in members if type(member) is int)


def _plan_rows(plan):
    if not plan:
        return []
    rows = []
    route = _mapping(plan.get('encounter_route'))
    if _natural(route.get('moves')) and route['moves'] > 0 and _natural(route.get('cells')):
        rotation = f"，另需层转 {route['rotations']} 次" if route.get('rotations') else ''
        rows.append(('预计接触奇点', f"本回合再移动 {route['moves']} 步（共 {route['cells']} 格{rotation}）可接触"))
    metrics, solver = _mapping(plan.get('metrics')), _mapping(plan.get('solver'))
    probability = metrics.get('deadline_encounter_probability')
    remaining = plan.get('remaining')
    horizon = solver.get('completed_horizon', remaining)
    if type(probability) in (int, float) and 0 <= probability <= 1 and _natural(horizon):
        chance = f'{probability:.1%}'
        if 0 < probability < 1:
            if chance == '100.0%':
                chance = '>99.9%'
            elif chance == '0.0%':
                chance = '<0.1%'
        rows.append((f'{horizon} 回合内相遇概率', chance))
        if _natural(remaining) and horizon < remaining:
            rows.append(('已求解范围', f'{horizon} / {remaining} 个剩余回合'))
    turns = metrics.get('expected_encounter_turns_given_deadline')
    if type(turns) in (int, float) and isfinite(turns) and turns >= 0:
        rows.append(('限时内相遇时的平均回合', f'{turns:.2f} 回合'))
    elif not route and rows:
        rows.append(('预计相遇回合', '本次方案未给出估计'))
    seconds = plan.get('solve_seconds')
    if type(seconds) in (int, float) and isfinite(seconds) and seconds >= 0:
        rows.append(('本次求解耗时', f'{seconds:.2f} 秒'))
    return rows


def _inspector_focus(sample, plan_rows, running):
    if sample.get('encounter_confirmed') is True:
        return ['本位面奇点', '已确认接触', '已识别奇点战编队']
    if running:
        metrics = dict(plan_rows)
        if '预计接触奇点' in metrics:
            route = sample['current_plan']['encounter_route']
            extra = f"，另需层转 {route['rotations']} 次" if route.get('rotations') else ''
            return ['预计接触奇点', f"再移动 {route['moves']} 步", f"本回合方案共移动 {route['cells']} 格{extra}，等待执行确认"]
        if '限时内相遇时的平均回合' in metrics:
            return ['预计接触奇点', metrics['限时内相遇时的平均回合'], '仅统计在期限内相遇的情形']
    remaining = sample.get('rounds_remaining')
    if _natural(remaining):
        return ['最近读取的剩余回合', f'{remaining} 回合', '当前位面的棋盘读数']
    return None


def deep_dive_view(payload: Mapping, *, mode: str, state: str) -> dict:
    """Return (label, value) rows. A child snapshot belongs to one loop attempt."""
    data = _mapping(_mapping(payload).get('payload', payload))
    loop = mode == 'loop'
    if state == 'idle':
        return {'headline': '等待从活动首页开始' if loop else '等待从当前关卡开始', 'rows': []}
    rows, loop_rows, progress_rows = [], [], []
    meter = None
    stage = data.get('stage')
    sample = data
    if loop:
        index, completed, target = (data.get(key) for key in ('run_index', 'completed_runs', 'loop_count'))
        if _natural(index) and index:
            loop_rows.append(('当前局次', f'第 {index} 局'))
        if _natural(completed) and _natural(target):
            if target:
                meter = ['已计入循环', completed, target, '局']
            else:
                loop_rows.append(('已计入循环', f'{completed} 局 · 持续循环'))
        if data.get('dive_depth') in range(1, 8):
            loop_rows.append(('下潜深度', str(data['dive_depth'])))
        if data.get('opening_strategy') in _OPENING:
            loop_rows.append(('开局策略', _OPENING[data['opening_strategy']]))
        sample = {}
        if stage == 'single':
            child = _mapping(data.get('planned_run'))
            if data.get('cycle_cid') and child.get('parent_cid') == data['cycle_cid']:
                sample = child
        if stage in ('cleanup', 'activity_home') or state != 'running':
            last = _mapping(data.get('last_result'))
            if not sample or any(key in last for key in ('plane_index', 'turns_completed', 'outcome')):
                sample = last

    phase = sample.get('phase')
    running_board = state == 'running' and sample.get('status') == 'running' and (not loop or stage == 'single')
    if sample:
        plane = sample.get('plane_index')
        if _natural(plane) and plane:
            rows.append(('最近确认位面', f'第 {plane} 位面'))
        elif running_board:
            rows.append(('当前位面', '等待读取棋盘'))
        rows.append(('最近出战编队', _party_text(sample)))
        remaining = sample.get('rounds_remaining')
        if _natural(remaining):
            rows.append(('最近读取的剩余回合', f'{remaining} 回合'))
        elif running_board:
            rows.append(('剩余回合', '尚未读取'))
        if _natural(sample.get('turns_completed')):
            rows.append(('本局累计已完成', f"{sample['turns_completed']} 回合"))
        formation = _mapping(sample.get('observed_formation'))
        if _natural(formation.get('level_id')) and formation['level_id'] > 0:
            prefix = '奇点战 · ' if formation.get('boss') else ''
            rows.append(('最近战斗关卡', f"{prefix}关卡 #{formation['level_id']}"))
        if phase and phase != 'stopped':
            rows.append(('关卡阶段', _PHASES.get(phase, str(phase))))
        if phase == 'scan_turn':
            angle = _mapping(sample.get('scan_progress')).get('view_index')
            if type(angle) is int and 1 <= angle <= 4:
                rows.append(('正在采集视角', f'{angle} / 4'))
        if sample.get('encounter_confirmed') is True:
            rows.append(('本位面奇点', '已确认接触 · 已识别奇点战编队'))
        elif running_board:
            rows.append(('本位面奇点', '尚未确认接触'))
            progress_rows = _plan_rows(_mapping(sample.get('current_plan')))
        outcome = _OUTCOMES.get(sample.get('outcome'))
        if outcome and (sample.get('terminal_reached') or stage in ('cleanup', 'activity_home')):
            rows.append(('最近一局结果' if loop else '本局结算', outcome))

    title = _LOOP_STAGES.get(stage, '检查活动首页') if loop else _PHASES.get(phase, '准备关卡内运行')
    if state == 'success':
        title = '循环完成，已回到活动首页' if loop else '已到达关卡结算'
    elif state == 'cancelled':
        title = '完整循环已取消' if loop else '关卡内运行已取消'
    elif state == 'failed':
        title = '完整循环已中止' if loop else '关卡内运行已中止'
    result = {'headline': title, 'rows': rows}
    focus = _inspector_focus(sample, progress_rows, running_board)
    if focus:
        result['focus'] = focus
    if meter:
        result['meter'] = meter
    groups = []
    if progress_rows:
        groups.append({'title': '本回合行动规划', 'rows': progress_rows})
    if loop_rows:
        groups.append({'title': '本次循环', 'rows': loop_rows})
    if groups:
        result['groups'] = groups
    if state in ('failed', 'cancelled'):
        reason = data.get('reason') or sample.get('reason') or data.get('message')
        if reason:
            result['note'] = str(reason)
    return result
