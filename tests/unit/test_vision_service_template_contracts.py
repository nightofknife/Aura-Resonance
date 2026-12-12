"""Public template API contracts using small, deterministic OpenCV images."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import threading

import cv2
import numpy as np
import pytest

from packages.aura_core.api.registries import ServiceRegistry
from plans.aura_base.src.services import _vision_timing as timing_module
from plans.aura_base.src.services import vision_service as vision
from plans.aura_base.src.services.vision_service import MatchResult, MultiMatchResult, VisionService


OPERATIONS = (
    "find_template",
    "find_all_templates",
    "find_templates_batch",
    "find_all_templates_batch",
)
BATCH_OPERATIONS = OPERATIONS[2:]


@pytest.fixture(autouse=True)
def isolated_timing(monkeypatch):
    # Do not depend on the developer's process-level sampling setting or counters.
    monkeypatch.setattr(timing_module, "_SAMPLE_EVERY", 0)
    monkeypatch.setattr(timing_module, "_sample_counts", defaultdict(int))


@pytest.fixture
def scene():
    source = np.random.default_rng(731).integers(20, 236, (28, 40, 3), dtype=np.uint8)
    positions = [(3, 2), (14, 2), (3, 15), (22, 17)]
    templates = [source[y:y + 5, x:x + 6].copy() for x, y in positions]
    return source, templates, positions


@pytest.fixture
def service():
    instance = VisionService()
    try:
        yield instance
    finally:
        instance.shutdown()


def _arguments(operation, scene):
    source, templates, _ = scene
    arguments = {
        "source_image": source,
        "threshold": 0.9999,
        "use_grayscale": False,
        "match_method": cv2.TM_CCOEFF_NORMED,
        "preprocess": "none",
    }
    if operation in BATCH_OPERATIONS:
        arguments["template_images"] = templates
    else:
        arguments["template_image"] = templates[0]
    return arguments


def _invoke(service, operation, execution, arguments):
    method = getattr(service, operation + ("_async" if execution == "async" else ""))
    if execution == "async":
        return asyncio.run(method(**arguments))
    return method(**arguments)


def _matches(operation, result):
    results = result if operation in BATCH_OPERATIONS else [result]
    if operation in ("find_all_templates", "find_all_templates_batch"):
        for item in results:
            assert isinstance(item, MultiMatchResult)
            assert item.count == len(item.matches) == 1
        return [item.matches[0] for item in results]
    return results


def _assert_hits(operation, result, scene):
    matches = _matches(operation, result)
    positions = scene[2] if operation in BATCH_OPERATIONS else scene[2][:1]
    assert len(matches) == len(positions)
    for match, (x, y) in zip(matches, positions):
        assert isinstance(match, MatchResult)
        assert match.found is True
        assert match.top_left == (x, y)
        assert match.center_point == (x + 3, y + 2)
        assert match.rect == (x, y, 6, 5)
        assert match.confidence == pytest.approx(1.0, abs=1e-5)


@pytest.mark.parametrize("operation,execution", [
    ("find_template", "sync"),
    ("find_all_templates_batch", "async"),
])
def test_real_matches_keep_coordinates_and_inputs(operation, execution, scene):
    source_before = scene[0].copy()
    templates_before = [image.copy() for image in scene[1]]
    result = _invoke(VisionService(), operation, execution, _arguments(operation, scene))
    _assert_hits(operation, result, scene)
    np.testing.assert_array_equal(scene[0], source_before)
    for actual, expected in zip(scene[1], templates_before):
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("operation,execution,error_type,failure_stage", [
    ("find_template", "sync", FileNotFoundError, "prepare"),
    ("find_all_templates_batch", "async", ValueError, "match"),
])
def test_handled_errors_keep_single_and_batch_failure_shapes(
    monkeypatch, operation, execution, error_type, failure_stage, scene,
):
    service = VisionService()

    def fail(*args, **kwargs):
        raise error_type("injected template failure")

    if failure_stage == "prepare":
        monkeypatch.setattr(service, "_prepare_image", fail)
    else:
        monkeypatch.setattr(cv2, "matchTemplate", fail)
    result = _invoke(service, operation, execution, _arguments(operation, scene))
    results = result if operation in BATCH_OPERATIONS else [result]
    assert len(results) == (len(scene[1]) if operation in BATCH_OPERATIONS else 1)
    for item in results:
        if operation in ("find_all_templates", "find_all_templates_batch"):
            assert item == MultiMatchResult()
        else:
            assert item == MatchResult(debug_info={"error": "injected template failure"})


def test_mask_count_error_escapes_before_image_work(monkeypatch, scene):
    service = VisionService()

    def unexpected_preparation(*args, **kwargs):
        raise AssertionError("invalid mask count must be rejected before preparation")

    monkeypatch.setattr(service, "_prepare_image", unexpected_preparation)
    arguments = _arguments("find_templates_batch", scene)
    arguments["mask_images"] = [None] * (len(scene[1]) - 1)
    with pytest.raises(ValueError, match="mask_images length must match template_images length"):
        service.find_templates_batch(**arguments)


def test_opencv_error_propagates_unchanged(monkeypatch, scene):
    error = cv2.error("injected OpenCV failure")
    monkeypatch.setattr(timing_module, "_SAMPLE_EVERY", 1)
    monkeypatch.setattr(timing_module, "log_event", lambda *args, **kwargs: None)

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(cv2, "matchTemplate", fail)
    with pytest.raises(cv2.error) as raised:
        VisionService().find_template(**_arguments("find_template", scene))
    assert raised.value is error


def test_parallel_batch_returns_input_order_when_workers_finish_in_reverse(monkeypatch, scene):
    operation = "find_templates_batch"
    service = VisionService()
    original = service._match_template_prepared
    template_indices = {id(image): index for index, image in enumerate(scene[1])}
    barrier = threading.Barrier(len(scene[1]), timeout=5)
    finished = [threading.Event() for _ in scene[1]]
    completion_order = []
    completion_lock = threading.Lock()

    def reverse_completion(source, template, *args, **kwargs):
        index = template_indices[id(template)]
        result = original(source, template, *args, **kwargs)
        # A serial implementation cannot pass this barrier. Events enforce order
        # without relying on short sleeps or the operating system's scheduling.
        barrier.wait()
        if index < len(finished) - 1:
            assert finished[index + 1].wait(timeout=5), "later template worker did not finish"
        with completion_lock:
            completion_order.append(index)
        finished[index].set()
        return result

    monkeypatch.setattr(service, "_match_template_prepared", reverse_completion)
    result = service.find_templates_batch(**_arguments(operation, scene))
    assert completion_order == [3, 2, 1, 0]
    _assert_hits(operation, result, scene)


def test_pool_is_lazy_shared_across_batch_apis_and_reopens_after_shutdown(service, scene):
    source, templates, _ = scene
    service.find_templates_batch(source, templates[:3])
    assert service._batch_pool is None
    for operation, execution in zip(BATCH_OPERATIONS, ("sync", "async")):
        result = _invoke(service, operation, execution, _arguments(operation, scene))
        _assert_hits(operation, result, scene)
        if execution == "sync":
            pool = service._batch_pool
            assert pool is not None
        else:
            assert service._batch_pool is pool
    service.shutdown()
    service.shutdown()
    assert service._batch_pool is None
    with pytest.raises(RuntimeError):
        pool.submit(lambda: None)
    service.find_templates_batch(source, templates)
    assert service._batch_pool is not None and service._batch_pool is not pool


def test_registry_clear_closes_instantiated_vision_pool(service, scene):
    registry = ServiceRegistry()
    registry.register_instance("vision", service)
    registry.get_service_instance("vision").find_templates_batch(*scene[:2])
    assert service._batch_pool is not None
    registry.clear()
    assert service._batch_pool is None


def test_concurrent_requests_bound_workers_and_queued_work(service, scene, monkeypatch):
    workers = set()
    lock = threading.Lock()
    release = threading.Event()
    saturated = threading.Event()
    full = threading.Event()
    workers_busy = threading.Event()
    original = service._match_template_prepared
    acquire = service._batch_slots.acquire
    slots = 0

    def observe_capacity():
        nonlocal slots
        if not acquire(blocking=False):
            saturated.set()
            assert acquire(timeout=5)
        with lock:
            slots += 1
            if slots == 2 * service._BATCH_MATCH_MAX_WORKERS:
                full.set()

    def hold(*args, **kwargs):
        with lock:
            workers.add(threading.current_thread())
            if len(workers) == service._BATCH_MATCH_MAX_WORKERS:
                workers_busy.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(service._batch_slots, "acquire", observe_capacity)
    monkeypatch.setattr(service, "_match_template_prepared", hold)
    arguments = _arguments("find_templates_batch", scene)
    with ThreadPoolExecutor(max_workers=6) as callers:
        requests = [callers.submit(service.find_templates_batch, **arguments) for _ in range(6)]
        try:
            assert workers_busy.wait(5) and saturated.wait(5) and full.wait(5)
            assert slots == 2 * service._BATCH_MATCH_MAX_WORKERS
        finally:
            release.set()
        for request in requests:
            _assert_hits("find_templates_batch", request.result(timeout=5), scene)
    service.shutdown()
    assert len(workers) == service._BATCH_MATCH_MAX_WORKERS
    assert not any(worker.is_alive() for worker in workers)


def test_failed_batch_drains_its_own_readers_and_keeps_other_batches_running(service, scene, monkeypatch):
    operation = "find_templates_batch"
    arguments = _arguments(operation, scene)
    error = cv2.error("failed batch")
    started, release, drained, waiting = (threading.Event() for _ in range(4))
    original = service._match_template_prepared
    original_wait = vision.wait

    def fail_or_hold(source, template, *args, **kwargs):
        if template is scene[1][0]:
            assert started.wait(5)
            raise error
        if template is scene[1][1]:
            started.set()
            assert release.wait(5)
            drained.set()
        return original(source, template, *args, **kwargs)

    def on_drain(futures):
        waiting.set()
        return original_wait(futures)

    monkeypatch.setattr(service, "_match_template_prepared", fail_or_hold)
    monkeypatch.setattr(vision, "wait", on_drain)
    with ThreadPoolExecutor(max_workers=1) as caller:
        request = caller.submit(service.find_templates_batch, **arguments)
        try:
            assert waiting.wait(5) and not request.done()
            other = dict(arguments, template_images=[t.copy() for t in scene[1]])
            _assert_hits(operation, service.find_templates_batch(**other), scene)
        finally:
            release.set()
        with pytest.raises(cv2.error) as exc:
            request.result(timeout=5)
        assert exc.value is error and drained.is_set()


def test_failed_submission_closes_pool_and_next_batch_can_retry(service, scene, monkeypatch):
    arguments = _arguments("find_templates_batch", scene)
    service.find_templates_batch(**arguments)
    pool = service._batch_pool
    submit = pool.submit
    submitted = []

    def fail_after_enqueue(*args):
        submitted.append(submit(*args))
        if len(submitted) == 2:
            raise RuntimeError("worker start failed")
        return submitted[-1]

    monkeypatch.setattr(pool, "submit", fail_after_enqueue)
    with pytest.raises(RuntimeError, match="worker start failed"):
        service.find_templates_batch(**arguments)
    assert all(future.done() for future in submitted)
    assert service._batch_pool is None
    _assert_hits("find_templates_batch", service.find_templates_batch(**arguments), scene)


def test_shutdown_includes_a_batch_still_preparing_images(service, scene, monkeypatch):
    started, release, closing = (threading.Event() for _ in range(3))
    original = service._prepare_template_batch
    wait_for = service._batch_lock.wait_for

    def prepare(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    def observe_close(predicate):
        if service._batch_closing:
            closing.set()
        return wait_for(predicate)

    monkeypatch.setattr(service, "_prepare_template_batch", prepare)
    monkeypatch.setattr(service._batch_lock, "wait_for", observe_close)
    with ThreadPoolExecutor(max_workers=2) as callers:
        request = callers.submit(service.find_templates_batch, **_arguments("find_templates_batch", scene))
        try:
            assert started.wait(5)
            closed = callers.submit(service.shutdown)
            assert closing.wait(5) and not closed.done()
        finally:
            release.set()
        _assert_hits("find_templates_batch", request.result(timeout=5), scene)
        closed.result(timeout=5)
    assert service._batch_pool is None


@pytest.mark.parametrize("operation", BATCH_OPERATIONS)
def test_async_cancellation_waits_for_release_of_borrowed_pixels(service, scene, monkeypatch, operation):
    async def exercise():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        finished = []
        original = cv2.matchTemplate

        def match(*args, **kwargs):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            result = original(*args, **kwargs)
            finished.append(True)
            return result

        monkeypatch.setattr(cv2, "matchTemplate", match)
        request = asyncio.create_task(getattr(service, operation + "_async")(**_arguments(operation, scene)))
        try:
            await asyncio.wait_for(started.wait(), 5)
            for reason in ("initial cancellation", "second cancellation"):
                request.cancel(reason)
                await asyncio.sleep(0)
                assert not request.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError, match="initial cancellation"):
            await request
        assert len(finished) == len(scene[1])

    asyncio.run(exercise())


@pytest.mark.parametrize("stop", ["cancel", "shutdown"])
def test_async_cancellation_before_dispatch_skips_image_reads(service, scene, monkeypatch, stop):
    async def exercise():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        release = threading.Event()
        blocker = loop.run_in_executor(None, release.wait, 5)
        reads = []
        monkeypatch.setattr(service, "_prepare_template_batch", lambda *args, **kwargs: reads.append(True))
        request = asyncio.create_task(service.find_templates_batch_async(**_arguments("find_templates_batch", scene)))
        try:
            await asyncio.sleep(0)
            if stop == "shutdown":
                service.shutdown()
                release.set()
            else:
                request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        finally:
            release.set()
        assert await blocker
        await asyncio.to_thread(lambda: None)
        assert not reads and service._batch_pool is None

    asyncio.run(exercise())


def test_sync_call_rejects_scheduler_loop_before_preparation(monkeypatch, scene):
    operation = "find_template"
    service = VisionService()

    def unexpected_preparation(*args, **kwargs):
        raise AssertionError("loop-thread misuse must be rejected before preparation")

    monkeypatch.setattr(service, "_prepare_image", unexpected_preparation)

    async def call_from_scheduler_loop():
        service._loop = asyncio.get_running_loop()
        with pytest.raises(RuntimeError, match="sync API called from event loop thread"):
            getattr(service, operation)(**_arguments(operation, scene))

    asyncio.run(call_from_scheduler_loop())


def test_sampling_does_not_change_matches_or_debug_data(monkeypatch, scene):
    operation = "find_template"
    service = VisionService()
    events = []
    monkeypatch.setattr(timing_module, "log_event", lambda event, **fields: events.append((event, fields)))
    arguments = _arguments(operation, scene)
    baseline = service.find_template(**arguments)
    assert events == []

    monkeypatch.setattr(timing_module, "_SAMPLE_EVERY", 1)
    sampled = service.find_template(**arguments)
    _assert_hits(operation, sampled, scene)
    for before, after in zip(_matches(operation, baseline), _matches(operation, sampled)):
        assert after.found == before.found
        assert after.top_left == before.top_left
        assert after.center_point == before.center_point
        assert after.rect == before.rect
        assert after.confidence == pytest.approx(before.confidence, abs=1e-6)
        assert after.debug_info == before.debug_info
    assert len(events) == 1
    event, fields = events[0]
    assert event == "vision.timing"
    assert fields["operation"] == operation
    assert fields["status"] == "completed"
    assert fields["stage_calls"]["match_sum"] == 1
