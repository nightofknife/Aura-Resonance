import asyncio
from collections import deque
from contextlib import ExitStack, asynccontextmanager
import time
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest

from packages.aura_core.scheduler.cancellation import clear_task_cancel, request_task_cancel
from packages.aura_core.scheduler.operation_scope import OperationScope
from packages.aura_core.scheduler.run_control import InputNotSent, RunControl, current_run_control, get_pause_snapshot
from plans.aura_base.src.platform.contracts import CaptureResult
from plans.aura_base.src.services.interaction_service import InputSession, send_input
from plans.aura_base.src.services.observation_service import Frame, Observation, ObservationService
from plans.resonance_pc.src.services import _reconnect_rule as reconnect
from plans.resonance_pc.src.services.status_observation_service import (
    StatusObservationRun, StatusRule, capture_interval,
)


class Clock:
    value = 100.

    def __call__(self):
        return self.value


def _capture(rect, frame_id, *, stale=False):
    return CaptureResult(True, np.zeros((rect[3], rect[2], 3), dtype=np.uint8), relative_rect=rect,
                         frame_id=frame_id, stale=stale)


def test_config_uses_the_current_root_task_override():
    task = 'tasks:auto_cycle_trade_pc.yaml:auto_cycle_trade_pc'
    config = {'fallback_capture_interval_sec': 30, 'tasks': {task: {'fallback_capture_interval_sec': 12.5}}}
    assert capture_interval(config, task) == 12.5
    assert capture_interval(config, 'tasks:daily_rewards_pc.yaml:collect_rewards_pc') == 30
    assert capture_interval({}, task) == 30
    for value in [True, -1, 0, float('inf'), float('nan'), '20']:
        with pytest.raises(ValueError, match='positive finite seconds'):
            capture_interval({'fallback_capture_interval_sec': value}, task)


def test_one_fallback_services_both_rules_and_preserves_per_rule_freshness():
    async def run():
        seen = []
        triggered = asyncio.Event()
        clock = Clock()
        loop = asyncio.get_running_loop()
        target = (42, 9, 1280, 720)

        def probe(rule, frame):
            seen.append((rule, frame.id, frame.roi))
            if frame.id == 'shared' and rule == 'two':
                loop.call_soon_threadsafe(triggered.set)
            return Observation('absent')

        def capture(rect):
            assert rect == (0, 0, 30, 20)
            return _capture(rect, 'shared'), target, lambda _region: True

        one = StatusRule('one', (0, 0, 10, 10), lambda f: probe('one', f))
        two = StatusRule('two', (20, 10, 10, 10), lambda f: probe('two', f))
        with RunControl(uuid4().hex).bind() as control:
            watcher = StatusObservationRun(control, SimpleNamespace(capture_for_status=capture),
                                           ObservationService(), (one, two), 10, monotonic=clock)
            clock.value = 105
            partial = _capture(one.region, 'partial')
            watcher.offer(partial, target, lambda _region: True)
            watcher.offer(partial, target, lambda _region: True)
            watcher.offer(_capture(two.region, 'occluded'), target, lambda _region: False)
            watcher.offer(_capture(two.region, 'stale', stale=True), target, lambda _region: True)
            assert seen == [('one', 'partial', one.region)]
            clock.value = 110
            task = asyncio.create_task(watcher.run())
            try:
                await asyncio.wait_for(triggered.wait(), 2)
                assert seen == [('one', 'partial', one.region), ('one', 'shared', one.region),
                                ('two', 'shared', two.region)]
            finally:
                await watcher.close(task)

    asyncio.run(run())


def test_real_template_pixels_identify_prompt_and_confirm_button():
    rule = reconnect.reconnect_rule(StatusRule)
    x, y, w, h = rule.region
    image = np.full((h, w, 3), (23, 28, 35), dtype=np.uint8)
    prompt = reconnect._template('reconnect_prompt')
    button = reconnect._template('reconnect_confirm')

    def paste(px, py, template):
        height, width = template.shape
        image[py-y:py-y+height, px-x:px-x+width] = template[:, :, None]

    image[261-y:264-y, :380] = (53, 101, 201)
    paste(905, 479, button)
    assert rule.probe(Frame.from_image(image, roi=rule.region)).state == 'absent'
    paste(485, 346, prompt)
    hit = rule.probe(Frame.from_image(image, roi=rule.region))
    assert hit.state == 'present'
    assert hit.client_center == (956, 503)
    assert rule.probe(Frame.from_image(np.zeros_like(image), roi=rule.region)).state == 'unknown'


def test_manual_wait_and_fresh_absence_with_bounded_confirmations(monkeypatch):
    async def run():
        clock = Clock()
        clicked = []
        states = []
        present = Observation('present', frame_id='popup', client_center=(956, 503))
        observations = deque([Observation('absent', frame_id='clear-one'),
                              Observation('unknown', reason='occluded'),
                              Observation('absent', frame_id='clear-two'),
                              Observation('absent', frame_id='clear-two'),
                              Observation('absent', frame_id='clear-three')])

        async def sleep(seconds):
            clock.value += seconds

        async def confirm(*args):
            clicked.append(clock.value)
            return True

        async def sample(*args):
            return present if clock.value < 121 else observations.popleft()

        monkeypatch.setattr(reconnect, 'asyncio', SimpleNamespace(sleep=sleep))
        control = SimpleNamespace(stopped=False, in_flight=False, pause=lambda state: states.append(state))
        watcher = SimpleNamespace(now=clock, closed=False, control=control, confirm=confirm, sample=sample)
        await reconnect._handle(watcher, SimpleNamespace(name='reconnect'), (1, 2, 1280, 720), present)
        assert clicked == [100, 105, 110]
        assert set(states) == {'waiting_manual_reconnect'}
        assert not observations

    asyncio.run(run())


def test_pause_holds_root_and_child_budgets_and_cancel_wakes_waiter():
    async def run():
        cid = uuid4().hex
        try:
            async with asyncio.timeout(.08) as deadline:
                with RunControl(cid, deadline=deadline).bind() as control:
                    child = OperationScope(.5).child()
                    assert control.pause('reconnecting')
                    remaining = child.remaining
                    assert deadline.when() is None
                    await asyncio.sleep(.12)
                    assert child.remaining == remaining
                    assert get_pause_snapshot(cid)['paused_seconds'] >= .08
                    control.resume()
                    assert deadline.when() is not None
                    assert get_pause_snapshot(cid)['state'] == 'running'
            assert get_pause_snapshot(cid) is None
            with RunControl(cid).bind() as control:
                control.pause('waiting_manual_reconnect')
                wait = asyncio.create_task(control.wait())
                request_task_cancel(cid)
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(wait, 1)
        finally:
            clear_task_cancel(cid)

    asyncio.run(run())


def test_recovery_never_marks_an_invalidated_input_as_sent():
    async def run():
        clock = Clock()
        sent = []
        with RunControl(uuid4().hex, monotonic=clock).bind() as control:
            scope = OperationScope()
            receipts = InputSession()
            prior = send_input(lambda: sent.append('business'), scope=scope, session=receipts)
            assert prior.sent
            old_epoch = control.epoch
            control.pause('reconnecting')
            with pytest.raises(InputNotSent):
                send_input(lambda: sent.append('obsolete'), scope=scope, session=receipts)
            with control.recovery_io(), control.admission():
                sent.append('confirm')
            control.resume()
            with pytest.raises(InputNotSent):
                control.validate_input(old_epoch)
            assert sent == ['business', 'confirm']
            assert receipts.receipts == [prior]

    asyncio.run(run())


def test_worker_keeps_transaction_scope_through_the_reconnect_handler(monkeypatch):
    async def run():
        target = (42, 9, 1280, 720)
        clock = Clock()
        transactions = []
        confirms = []
        received = 0
        rule = StatusRule('reconnect', (0, 0, 10, 10),
                          lambda frame: Observation('absent' if confirms else 'present', client_center=(5, 5)),
                          handler=reconnect._handle, pause_state='reconnecting')

        def capture(rect):
            nonlocal received
            received += 1
            return _capture(rect, f'capture:{received}'), target, lambda _region: True

        def confirm(identity, locate):
            assert identity == target and locate() == (5, 5)
            with control.admission():
                confirms.append('confirmed')
            return True

        real_sleep = asyncio.sleep

        async def short_reconnect_sleep(_seconds):
            clock.value += .1
            await real_sleep(0)

        monkeypatch.setattr(reconnect, 'asyncio', SimpleNamespace(sleep=short_reconnect_sleep))
        runtime = SimpleNamespace(capture_for_status=capture, confirm_status=confirm)
        async with asyncio.timeout(1) as deadline:
            with RunControl(uuid4().hex, deadline=deadline, monotonic=clock).bind() as control:
                watcher = StatusObservationRun(control, runtime, ObservationService(), (rule,), 30, monotonic=clock)
                task = asyncio.create_task(watcher.run())

                def business(scope):
                    send_input(lambda: transactions.append('buy submitted'), scope=scope)
                    remaining = scope.remaining
                    watcher.offer(*capture(rule.region))
                    scope.wait_if_paused()
                    assert scope.remaining == pytest.approx(remaining)
                    transactions.append('existing receipt observed')

                scope = OperationScope(.08)
                try:
                    await scope.run_async(business, scope)
                    assert transactions == ['buy submitted', 'existing receipt observed']
                    assert confirms == ['confirmed']
                    assert control.snapshot()['paused_seconds'] == pytest.approx(.2)
                    assert not scope.cancelled
                finally:
                    await watcher.close(task)

    asyncio.run(run())


def test_stopping_paused_battle_uses_core_cancellation(monkeypatch):
    from packages.aura_game.runner import EmbeddedGameRunner

    runner = EmbeddedGameRunner()
    monkeypatch.setattr(runner, 'get_run', lambda cid: {
        'cid': cid, 'plan_name': 'resonance_pc', 'status': 'running',
        'task_name': 'resonance_pc/auto_battle_dispatch_pc/auto_battle_dispatch_pc',
        'pause': {'state': 'waiting_manual_reconnect'},
    })
    cancelled = []
    monkeypatch.setattr(runner, 'cancel_task', lambda cid: cancelled.append(cid) or {'status': 'success'})
    assert runner.request_battle_stop('battle')['paused_cancel_requested'] is True
    assert cancelled == ['battle']


def test_root_task_ref_and_control_inherit_through_orchestrator():
    from packages.aura_core.observability.failure_evidence import task_completion_scope
    from packages.aura_core.scheduler.orchestrator import Orchestrator

    async def run():
        entered = []

        @asynccontextmanager
        async def observe(control, ref):
            entered.append((control.cid, ref))
            yield

        root = uuid4().hex
        orchestrator = object.__new__(Orchestrator)
        orchestrator.config_service = SimpleNamespace(get=lambda key: 'observer')
        orchestrator.resolve_service = lambda name: SimpleNamespace(observe_run=observe)
        async with asyncio.timeout(1) as deadline:
            with ExitStack() as stack:
                token = task_completion_scope.set({'cid': root, 'deadline': deadline, 'run_context': stack})
                try:
                    async with orchestrator._observe_run(root, None, 'tasks/sub/flow.yaml', 'run'):
                        bound = current_run_control()
                        async with orchestrator._observe_run('child', root, 'tasks/child.yaml', 'child'):
                            assert current_run_control() is bound
                    assert get_pause_snapshot(root)['cid'] == root
                finally:
                    task_completion_scope.reset(token)
        assert entered == [(root, 'tasks:sub:flow.yaml:run')]
        assert current_run_control() is None and get_pause_snapshot(root) is None

    asyncio.run(run())


def test_desktop_timeout_counts_only_active_time(monkeypatch):
    from packages.resonance_desktop_host.bridge import RunnerBridge

    gui = RunnerBridge()
    gui._current_cid = 'trade'
    gui._current_item = {'game_name': 'resonance_pc', 'timeout_sec': 10}
    gui._started_monotonic = time.monotonic() - 30
    snapshot = {'cid': 'trade', 'status': 'running',
                'pause': {'cid': 'trade', 'state': 'reconnecting', 'paused_seconds': 25}}
    gui._runner = SimpleNamespace(poll_events=lambda **kw: [], get_run=lambda cid: snapshot)
    cancel = []
    monkeypatch.setattr(gui, '_request_cancel', lambda **kwargs: cancel.append(kwargs['reason']))
    gui.poll_current()
    snapshot['pause']['state'] = 'running'
    gui.poll_current()
    assert cancel == []
    gui._started_monotonic -= 6
    gui.poll_current()
    assert cancel == ['timeout']


def test_system_reconnect_rechecks_window_after_focus_and_skips_occluded_gdi(monkeypatch):
    from plans.resonance_pc.src.services import bridge_target_runtime_service as target_runtime

    async def run():
        identity = (42, 9, 1280, 720)
        screen = (20, 30, 1280, 720)
        captured = []
        clicked = []
        platform = SimpleNamespace(
            target=SimpleNamespace(ensure_valid=lambda: None),
            capture_backend=SimpleNamespace(backend_name='gdi'),
            capture_passive=lambda region: captured.append(region) or _capture(region, 'gdi'),
            release_all=lambda: None,
            focus=lambda: True,
            click=lambda x, y: clicked.append((x, y)),
        )
        runtime = object.__new__(target_runtime.ResonancePcTargetRuntimeService)
        runtime._session = platform
        runtime._session_key = 'game'
        runtime._build_session_key = lambda config: 'game'
        runtime._resolve_runtime_config = lambda: None
        runtime._system_binding = lambda session: (identity, screen)
        monkeypatch.setattr(target_runtime, 'roi_visible', lambda *args: False)
        region = (450, 248, 560, 294)
        with RunControl(uuid4().hex).bind() as control, control.recovery_io():
            assert runtime.capture_for_status(region) is None
            assert captured == []
            monkeypatch.setattr(target_runtime, 'roi_visible', lambda *args: True)
            assert runtime.capture_for_status(region)[1] == identity

            def changed_target():
                runtime._system_binding = lambda session: ((99, 10, 1280, 720), screen)
                return 956, 503

            assert not runtime.confirm_status(identity, changed_target)
            assert clicked == []
            runtime._system_binding = lambda session: (identity, screen)
            assert runtime.confirm_status(identity, lambda: (956, 503))
            assert clicked == [(956, 503)]

    asyncio.run(run())


def test_lower_priority_handler_reobserves_after_the_first_handler():
    async def run():
        identity = (42, 9, 1280, 720)
        handled = []
        rect = (0, 0, 10, 10)

        async def handler(watcher, rule, target, hit):
            assert target == identity and watcher.control.paused
            handled.append((rule.name, hit.frame_id))

        low = StatusRule('sign_in', rect, lambda frame: Observation('present'), handler=handler)
        high = StatusRule('reconnect', rect,
                          lambda frame: Observation('present' if frame.id == 'original' else 'absent'),
                          handler=handler, priority=100)

        def capture(region):
            return _capture(region, 'after_reconnect'), identity, lambda _: True

        with RunControl(uuid4().hex).bind() as control:
            watcher = StatusObservationRun(control, SimpleNamespace(capture_for_status=capture),
                                           ObservationService(), (low, high), 30)
            watcher.offer(_capture(rect, 'original'), identity, lambda _: True)
            task = asyncio.create_task(watcher.run())
            try:
                await asyncio.wait_for(control.wait(), 1)
                assert handled == [('reconnect', 'original'), ('sign_in', 'after_reconnect')]
            finally:
                await watcher.close(task)

    asyncio.run(run())
