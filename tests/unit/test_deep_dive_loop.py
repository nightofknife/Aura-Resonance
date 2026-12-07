import asyncio
import copy
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pytest
import yaml
from packages.aura_core.context.execution import ExecutionContext
from packages.aura_core.engine.node_executor import NodeExecutor
from packages.aura_core.engine.execution_engine import ExecutionEngine
from packages.aura_core.config.template import TemplateRenderer
from plans.resonance_pc.src.actions import consciousness_deep_dive_loop_pc_actions as loop
from plans.resonance_pc.src.actions import consciousness_deep_dive_pc_actions as entry
from plans.resonance_pc.src.actions import consciousness_deep_dive_cleanup_pc_actions as cleanup
from plans.resonance_pc.src.actions import _deep_dive_cleanup_vision as cleanup_vision
from plans.resonance_pc.src.actions._deep_dive_opening_vision import OpeningChoice
from plans.resonance_pc.src.actions._deep_dive_runtime_events import advance_context, create_context
from plans.resonance_pc.src.actions._deep_dive_snapshots import read_snapshot


class Store:
    _initialized=True
    def __init__(self):self.data={}
    async def get(self,k):return copy.deepcopy(self.data.get(k))
    async def set(self,k,v,*,persist=True):self.data[k]=copy.deepcopy(v)
    async def delete(self,k):self.data.pop(k,None)
    async def get_all_data(self):return copy.deepcopy(self.data)


def child(stage, ok=True, *, outcome='victory', reason=None):
    p={'success':ok,'status':'completed' if ok else 'blocked','reason':reason or ('settlement_observed' if ok else 'sample blocked'),
       'page_state':'deep_dive_board' if stage=='entry' else 'deep_dive_activity_home',
       'terminal':'settlement','terminal_reached':ok,'outcome':outcome,
       'game_success':{'victory':True,'failure':False}.get(outcome),
       'last_frame':'saved.png','turns_completed':6}
    return {{'entry':'deep_dive','single':'deep_dive_planned_run','cleanup':'deep_dive_cleanup'}[stage]:p}


def seed(count):
    return {'schema':loop.SCHEMA,'session_key':'test','cid':'test','sequence':0,'loop_count':count,
            'completed_runs':0,'run_index':0,'stage':'ready','status':'running','reason':'',
            'last_frame':'','last_result':{}}


def test_cycles_count_after_cleanup_only():
    count = 1
    async def run():
        store=Store();await store.set('test',seed(loop.validate_count(count)))
        for i in range(count or 2):
            await loop.begin_loop_run('test',state_store=store)
            for stage in ['entry','single']:
                await loop.checkpoint_loop('test',stage,child(stage),state_store=store)
                assert (await store.get('test'))['completed_runs']==i
            await loop.checkpoint_loop('test','cleanup',child('cleanup'),state_store=store)
            assert (await store.get('test'))['completed_runs']==i+1
        result=await loop.loop_result('test',state_store=store)
        assert result['status']==('running' if count==0 else 'completed')
        assert result['loop_count'] == count
    asyncio.run(run())


def test_existing_unlimited_session_uses_zero_in_status():
    async def run():
        store = Store()
        await store.set('test', seed(-1))
        result = await loop.loop_result('test', state_store=store)
        assert result['loop_count'] == 0
        assert result['count_failed_runs'] is False
        assert result['status'] == 'running'

    asyncio.run(run())


def test_business_blocked_stops_without_count():
    failed_stage = 'entry'
    async def run():
        store=Store();await store.set('test',dict(seed(0), count_failed_runs=True))
        await loop.begin_loop_run('test',state_store=store)
        for stage in ['entry','single','cleanup']:
            r=await loop.checkpoint_loop('test',stage,child(stage,stage!=failed_stage),state_store=store)
            if stage==failed_stage:
                assert not r['ok'];break
        s=await store.get('test');assert s['status']=='blocked' and s['completed_runs']==0
        assert s['last_frame']=='saved.png'
        assert not (await loop.begin_loop_run('test',state_store=store))['ok']
    asyncio.run(run())


@pytest.mark.parametrize('record_failures,outcome,reason,expected', [
    (False, 'victory', 'fixed_party_unrecoverable_settled', 0),
    (True, 'unknown', 'interval_shortage_settled', 1),
])
def test_settlement_without_normal_win_or_loss(record_failures, outcome, reason, expected):
    async def run():
        store = Store()
        await store.set('test', dict(seed(1), count_failed_runs=record_failures))
        await loop.begin_loop_run('test', state_store=store)
        await loop.checkpoint_loop('test', 'entry', child('entry'), state_store=store)
        await loop.checkpoint_loop('test', 'single', child('single', outcome=outcome, reason=reason), state_store=store)
        await loop.checkpoint_loop('test', 'cleanup', child('cleanup'), state_store=store)
        result = await loop.loop_result('test', state_store=store)
        assert result['completed_runs'] == expected
        assert result['status'] == ('completed' if expected else 'running')

    asyncio.run(run())


def test_schema_completion_not_framework_success():
    assert loop.child_output('single',{'status':'SUCCESS'})=={}
    assert not loop.successful('single',{})
    assert not loop.successful('cleanup',{'success':True,'status':'completed','page_state':'deep_dive_board'})


def card_pack_frame(*anchors):
    frame = np.full((720, 1280, 3), 25, np.uint8)
    for name in anchors:
        template = cleanup_vision.template(name)
        x, y, _, _ = cleanup_vision.REGIONS[name]
        h, w = template.shape
        frame[y:y + h, x:x + w] = template[..., None]
    return frame


def test_card_pack_ends_cleanup_and_unlimited_loop_without_clicking(monkeypatch):
    screenshot = card_pack_frame('card_pack_swipe_prompt', 'card_pack_deep_dive_logo')
    inputs = []
    captures = []
    bridge = SimpleNamespace(
        read_deep_dive_screen=lambda: dict(kind='cleanup', page='card_pack', status='waiting',
                                          scene='unknown', player_turn=False),
        execute_deep_dive_choice=inputs.append,
    )

    def capture():
        captures.append(True)
        return SimpleNamespace(success=True, image=screenshot)

    app = SimpleNamespace(controller=SimpleNamespace(bridge=bridge), capture=capture)

    async def pause(_):
        pass

    monkeypatch.setattr(cleanup, 'aura_click', lambda **kwargs: inputs.append(kwargs))
    monkeypatch.setattr(cleanup.asyncio, 'sleep', pause)

    async def run():
        store = Store()
        key = (await cleanup.initialize_cleanup(state_store=store))['session_key']
        first = await cleanup.advance_cleanup(key, app, store)
        assert first == {'status': 'running', 'scene': 'card_pack', 'action': 'wait'}
        assert not captures
        second = await cleanup.advance_cleanup(key, app, store)
        assert second == {'status': 'blocked', 'scene': 'card_pack', 'action': 'blocked'}
        result = await cleanup.finish_cleanup(key, store)
        assert not result['success']
        assert result['reason_code'] == 'deep_dive_card_pack_requires_manual_open'
        assert read_snapshot(result['last_frame']).startswith(b'\x89PNG\r\n\x1a\n')
        assert len(captures) == 1
        assert not inputs

        await store.set('test', dict(seed(0), stage='cleanup', run_index=1))
        child_result = {'session_key': key, 'deep_dive_cleanup': result}
        await loop.checkpoint_loop('test', 'cleanup', child_result, state_store=store)
        outcome = await loop.loop_result('test', state_store=store)
        assert outcome['status'] == 'blocked' and outcome['completed_runs'] == 0
        assert '手动滑动开启' in outcome['reason']
        assert outcome['reason_code'] == result['reason_code']
        assert outcome['last_frame'] == result['last_frame']
        assert not (await loop.begin_loop_run('test', state_store=store))['ok']

    asyncio.run(run())


@pytest.mark.parametrize("depth", [6])
@pytest.mark.parametrize("locked", [False])
def test_entry_reveals_high_depth_and_respects_the_game_lock(monkeypatch, depth, locked):
    target = (773, 431) if depth == 6 else (992, 212)
    start_button = (1065, 640)
    drags = []
    clicks = []
    selected_reads = []

    async def opening_frame(_):
        if not drags:
            choices = {5: OpeningChoice((901, 212), "selected")}
        else:
            state = "selected" if clicks else "available"
            choices = {depth: OpeningChoice(target, "locked" if locked else state)}
            if state == "selected":
                selected_reads.append(target)
        return SimpleNamespace(depth_page=lambda: True, depths=lambda: choices, start_game=lambda: start_button)

    async def pause(_):
        pass

    monkeypatch.setattr(entry, "_opening_frame", opening_frame)
    monkeypatch.setattr(entry, "aura_sleep", pause)
    monkeypatch.setattr(entry, "aura_drag", lambda *, start_x, end_x, **_: drags.append((start_x, end_x)))
    monkeypatch.setattr(entry, "aura_click", lambda *, x, y, **_: clicks.append((x, y)))
    assert entry.validate_opening_options(depth, "source") == (depth, "source")
    if locked:
        with pytest.raises(entry.ConsciousnessDeepDiveError, match="尚未解锁"):
            asyncio.run(entry._start_at_depth(None, depth))
        assert not clicks
    else:
        result = asyncio.run(entry._start_at_depth(None, depth))
        assert result["dive_depth"] == depth and result["selected_center"] == target
        assert clicks == [target, start_button]
        assert len(selected_reads) == 2
    assert len(drags) == 1 and drags[0][0] > drags[0][1]


def test_entry_switches_strategy_even_if_confirm_is_already_visible(monkeypatch):
    target = (164, 386)
    confirm = (1056, 633)
    clicks = []
    reads = []

    async def opening_frame(_):
        state = 'selected' if clicks else 'available'
        reads.append(state)

        def strategy(key):
            assert key == 'revival'
            return OpeningChoice(target, state)

        return SimpleNamespace(strategy_page=lambda: True, strategy=strategy, confirm_strategy=lambda: confirm)

    async def pause(_):
        pass

    monkeypatch.setattr(entry, '_opening_frame', opening_frame)
    monkeypatch.setattr(entry, 'aura_click', lambda *, x, y, **_: clicks.append((x, y)))
    monkeypatch.setattr(entry, 'aura_sleep', pause)
    result = asyncio.run(entry._confirm_opening_strategy(None, 'revival'))

    assert result['opening_strategy'] == 'revival'
    assert clicks == [target, confirm]
    assert reads == ['available', 'available', 'selected', 'selected']


def test_entry_returns_to_depth_selector_if_start_reopens_formation(monkeypatch):
    scenes = iter(['formation', 'formation', 'depth', 'depth'])
    clicks = []

    async def wait_for_start(*_, **__):
        return SimpleNamespace(center_point=(640, 568))

    async def opening_frame(_):
        scene = next(scenes)
        return SimpleNamespace(depth_page=lambda: scene == 'depth', strategy_page=lambda: False,
                               formation_page=lambda: scene == 'formation', back=lambda: (87, 35))

    async def pause(_):
        pass

    monkeypatch.setattr(entry, '_wait_for_target', wait_for_start)
    monkeypatch.setattr(entry, '_opening_frame', opening_frame)
    monkeypatch.setattr(entry, 'aura_click', lambda *, x, y, **_: clicks.append((x, y)))
    monkeypatch.setattr(entry, 'aura_sleep', pause)

    result = asyncio.run(entry._open_depth_page(None, None, None))

    assert result['returned_from_draft'] == ['formation']
    assert clicks == [(640, 568), (87, 35)]


def test_defeat_advances_to_the_run_settlement_once():
    context = create_context('elite_battle', 'player_move_node', 0)
    context['phase'] = 'battle_wait'
    target = dict(kind='battle_defeat', revision=1, subject_id=123, index=1, id=123)
    observation = dict(scene='battle_defeat', valid=True, native=target)
    assert advance_context(context, observation, 1)['status'] == 'waiting'
    step = advance_context(context, observation, 2)
    assert step['native'] == dict(target, command='confirm')
    assert context['phase'] == 'defeat_return' and not context['victory']
    assert advance_context(context, observation, 5)['status'] == 'waiting'


def test_infinite_loop_responds_to_async_cancellation():
    async def run():
        executor=NodeExecutor(SimpleNamespace(state_store=Store()));ready=asyncio.Event()
        async def action(*args):ready.set();return None
        executor.execute_single_action=action
        task=asyncio.create_task(executor.execute_loop('x',{},ExecutionContext(),
            {'while':True,'max_iterations':-1,'retain_last':0}))
        await ready.wait();task.cancel()
        with pytest.raises(asyncio.CancelledError):await task
    asyncio.run(run())


def test_deep_dive_tasks_gate_their_first_step_on_bridge():
    root = Path(__file__).resolve().parents[2] / 'plans/resonance_pc/tasks'
    for path in root.glob('consciousness_deep_dive*.yaml'):
        for key, task in yaml.safe_load(path.read_text('utf8')).items():
            steps = task['steps']
            if key in {'consciousness_deep_dive_scan_pc', 'consciousness_deep_dive_read_board_pc'}:
                # Both first actions call the guarded bridge reader directly.
                assert len(steps) == 1
                continue
            roots = [step for step in steps.values() if not step.get('depends_on')]
            assert [step['action'] for step in roots] == ['resonance_pc.require_deep_dive_bridge'], key


def test_real_cycle_dag_skips_later_children_on_business_failure():
    failed_stage = 'entry'
    root=Path(__file__).resolve().parents[2]
    task=yaml.safe_load((root/'plans/resonance_pc/tasks/consciousness_deep_dive_loop_pc.yaml').read_text(encoding='utf8'))['deep_dive_cycle_pc']
    async def run():
        store=Store();await store.set('test',seed(1));calls=[]
        engine=ExecutionEngine(SimpleNamespace(services={'state_store':store},debug_mode=False),None)
        async def execute(node,ctx):
            params=await TemplateRenderer(ctx,store).render(node.get('params',{}))
            name=node['action']
            if name=='resonance_pc.require_deep_dive_bridge':return True
            if name=='aura.run_task':
                ref=params['task_ref']
                stage='cleanup' if 'cleanup' in ref else 'single' if 'planned_run' in ref else 'entry'
                calls.append(stage)
                return child(stage,stage!=failed_stage)
            if name.endswith('loop_begin'):return await loop.begin_loop_run(**params,state_store=store)
            if name.endswith('loop_checkpoint'):return await loop.checkpoint_loop(**params,state_store=store)
            return await loop.loop_result(**params,state_store=store)
        engine.node_executor.execute_single_action=execute
        context=await engine.run(task,'cycle',ExecutionContext(inputs={'session_key':'test'}))
        output=context.data['nodes']['finish']['output']
        assert output['completed_runs']==(1 if failed_stage is None else 0)
        expected=['entry','single','cleanup']
        if failed_stage:expected=expected[:expected.index(failed_stage)+1]
        assert calls==expected
    asyncio.run(run())


@pytest.mark.parametrize('count,record_failures,attempts', [(2, False, 3)])
def test_full_outer_dag_stops_at_finite_count_or_blocked_cycle(count, record_failures, attempts):
    root=Path(__file__).resolve().parents[2]
    tasks=yaml.safe_load((root/'plans/resonance_pc/tasks/consciousness_deep_dive_loop_pc.yaml').read_text(encoding='utf8'))
    async def run():
        store=Store();calls=[];entry_inputs=[];single_strategies=[]
        async def run_task(key,inputs):
            engine=ExecutionEngine(SimpleNamespace(services={'state_store':store},debug_mode=False),None)
            async def execute(node,ctx):
                params=await TemplateRenderer(ctx,store).render(node.get('params',{}))
                name=node['action']
                if name in {'resonance_pc.require_deep_dive_bridge', 'resonance_pc.require_client_resolution'}:return True
                if name.endswith('loop_initialize'):
                    await store.set('test',dict(seed(params['loop_count']),
                        count_failed_runs=params['count_failed_runs'],
                        dive_depth=params['dive_depth'], opening_strategy=params['opening_strategy'],
                        strategy=params['strategy']))
                    return {'session_key':'test','status':'running'}
                if name=='aura.run_task':
                    ref=params['task_ref']
                    if ref.endswith(':deep_dive_cycle_pc'):
                        return (await run_task('deep_dive_cycle_pc',params['inputs'])).data
                    stage='cleanup' if 'cleanup' in ref else 'single' if 'planned_run' in ref else 'entry'
                    if stage == 'entry':
                        entry_inputs.append(params['inputs'])
                    if stage == 'single':
                        single_strategies.append(params['inputs']['strategy'])
                    calls.append(stage)
                    return child(stage, not (count == 0 and stage == 'cleanup' and len(entry_inputs) == attempts),
                                 outcome='failure' if len(entry_inputs) == 1 else 'victory')
                if name.endswith('loop_begin'):return await loop.begin_loop_run(**params,state_store=store)
                if name.endswith('loop_checkpoint'):return await loop.checkpoint_loop(**params,state_store=store)
                return await loop.loop_result(**params,state_store=store)
            engine.node_executor.execute_single_action=execute
            return await engine.run(tasks[key],key,ExecutionContext(inputs=inputs))
        context=await run_task('consciousness_deep_dive_loop_pc',
                               {'loop_count':count,'count_failed_runs':record_failures,
                                'dive_depth':7,'opening_strategy':'revival','strategy':'score'})
        result=context.data['nodes']['finish']['output']
        assert result['status'] == ('completed' if count else 'blocked')
        assert result['completed_runs'] == 2
        assert result['count_failed_runs'] is record_failures
        assert calls==['entry','single','cleanup']*attempts
        assert entry_inputs==[{'dive_depth':7,'opening_strategy':'revival'}]*attempts
        assert single_strategies==['score']*attempts
        assert len(context.data['nodes']['cycles']['output'])==1
        assert await store.get('test') is None
    asyncio.run(run())


@pytest.mark.parametrize("payload", [{}])
def test_malformed_cleanup_return_blocks_without_crashing(payload):
    async def run():
        store=Store(); state=seed(1); state['stage']='cleanup'; await store.set('test',state)
        result=await loop.checkpoint_loop('test','cleanup',payload,state_store=store)
        assert not result['ok']
        assert (await store.get('test'))['completed_runs']==0
        assert (await store.get('test'))['status']=='blocked'
    asyncio.run(run())
