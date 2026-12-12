"""Offline DesktopHost protocol and readiness tests. No target or input services."""

import asyncio
from types import SimpleNamespace
from threading import Event, get_ident

import pytest

from packages.resonance_desktop_host.bridge import RunnerBridge
from packages.resonance_desktop_host import host as host_module
from packages.resonance_desktop_host.host import DesktopHost
from packages.resonance_desktop_host.settings import Settings
from packages.resonance_desktop_host.tasks import RunRequest, TOOLS, TOOL_PROGRESS_SIGNALS


def _send(host, key, command, **args):
    host._receive({"id": key, "command": command, "args": args})


def _response(messages, key):
    response, = [m for m in messages if m.get("id") == key]
    return response


def _fake_worker(**methods):
    defaults = {
        "list_tasks": lambda game: [{"task_ref": "example"}],
        "start": lambda: {"ready": True},
        "target_status": lambda **kw: {"ok": False},
        "list_runs": lambda **kw: [],
        "close": lambda: None,
    }
    return SimpleNamespace(**{**defaults, **methods})


def test_single_settings_read_matches_sections_and_expires_on_save(tmp_path, monkeypatch):
    settings = Settings(tmp_path)
    original = settings.repository.load_trade_inputs
    calls = []

    def trade():
        calls.append("trade")
        return original()

    monkeypatch.setattr(settings.repository, "load_trade_inputs", trade)
    initial = settings.startup_config()
    assert calls == ["trade"]
    assert initial == {key: settings.get(key) for key in ("trade", "game", "workflow", "settings")}
    settings.save("settings", {"history_limit": 21})
    assert settings.startup_config()["settings"]["history_limit"] == 21
    assert initial["settings"]["history_limit"] != 21


def test_desktop_timing_logs_only_known_numbers_and_first_dispatch(tmp_path, desktop_loop, monkeypatch):
    messages, records = [], []
    host = DesktopHost(tmp_path, messages.append, loop=desktop_loop)
    monkeypatch.setattr(host_module, "logger", SimpleNamespace(info=lambda fmt, *args: records.append(fmt % args)))
    _send(host, 1, "startup_timings", process_init=123, battle_ready=456, workflow_editable=True,
          freight_failed=-42, notes="private", hotkeys_finished="567")
    assert records == ["[Startup] phase=wpf milestones_ms={'process_init': 123, 'battle_ready': 456}"]
    host._commands["run_tool"] = lambda _: {"accepted": True}
    _send(host, 2, "run_tool", inputs={"secret": "private"})
    host._dispatched({"cid": "test-one"})
    host._dispatched({"cid": "test-two"})
    assert len(records) == 2 and records[1].startswith("[Workflow] phase=first_dispatch command=run_tool elapsed_ms=")
    assert "private" not in records[1]
    host._bridge.close()


def test_config_and_run_guards_during_startup_are_independent_of_worker(tmp_path, desktop_loop):
    messages, seen = [], []
    owner = get_ident()

    def send(packet):
        assert get_ident() == owner
        messages.append(packet)

    host = DesktopHost(tmp_path, send, loop=desktop_loop)
    warming, release = asyncio.Event(), Event()

    def warm():
        assert get_ident() != owner
        seen.append("warm")
        desktop_loop.call_soon_threadsafe(warming.set)
        assert release.wait(5)
        return {"ready": True}

    def target(**kwargs):
        seen.append("target")
        raise RuntimeError("window missing")

    def history(**kwargs):
        seen.append("history")
        return []

    host._bridge._runner_factory = lambda: _fake_worker(start=warm, target_status=target, list_runs=history)

    async def exercise():
        _send(host, 1, "get_state", desktop_startup=True)
        first = _response(messages, 1)["result"]
        assert not first["busy"] and first["runtime_preparing"] and not first["tasks"]
        assert "workflow" in first["initial_config"]
        preparation = host._preparation
        try:
            await asyncio.wait_for(warming.wait(), 3)
            assert any(m.get("event") == "state" and m["data"]["tasks"] for m in messages)
            _send(host, 2, "get_state", desktop_startup=True)
            _send(host, 3, "get_config", section="game")
            _send(host, 4, "history")
            _send(host, 5, "save_config", section="settings", value={"history_limit": 99})
            _send(host, 6, "save_config", section="game",
                  value={"target_executable_path": host._settings.target_executable_path()})
            assert host._preparation is preparation
            assert _response(messages, 2)["result"]["tasks"] == [{"task_ref": "example"}]
            assert "initial_config" not in _response(messages, 2)["result"]
            assert _response(messages, 3)["ok"] and _response(messages, 5)["ok"]
            for key in ("run_tool", "run_workflow", "run_trade", "run_battle", "preview_trade", "bridge_reinstall"):
                _send(host, key, key)
                assert "正在初始化" in _response(messages, key)["error"]
            assert _response(messages, 6)["ok"]
            assert not any(m.get("id") == 4 for m in messages)
            assert seen == ["warm"]
        finally:
            release.set()
            await asyncio.wait_for(preparation, 3)
        await asyncio.sleep(0)
        assert seen == ["warm", "target", "history"]
        assert _response(messages, 4)["result"]["rows"] == []
        assert not any(m.get("event") == "history" for m in messages)
        assert host._target["error"] == "window missing"
        assert not host._preparation_error and not host._busy()
        ready = [m["data"] for m in messages if m.get("event") == "state"][-1]
        assert not ready["runtime_preparing"] and "tasks" not in ready
        assert not host._bridge._history_auto_refresh
        host._bridge.close()

    desktop_loop.run_until_complete(exercise())


@pytest.mark.parametrize("stage", ["catalog", "ocr", "not_ready", "target_timeout", "broken_pipe"])
def test_startup_retry_uses_a_fresh_worker(tmp_path, desktop_loop, stage):
    messages, closed = [], []
    host = DesktopHost(tmp_path, messages.append, loop=desktop_loop)

    def failed(*args):
        raise RuntimeError(stage)

    failed_worker = _fake_worker(close=lambda: closed.append(1))
    if stage == "catalog":
        failed_worker.list_tasks = failed
    elif stage in ("target_timeout", "broken_pipe"):
        def lost_worker(**kwargs):
            raise (TimeoutError if stage == "target_timeout" else BrokenPipeError)(stage)
        failed_worker.target_status = lost_worker
    else:
        failed_worker.start = failed if stage == "ocr" else lambda: {"ready": False}
    attempts = iter([failed_worker, _fake_worker()])
    host._bridge._runner_factory = lambda: next(attempts)

    async def exercise():
        _send(host, 1, "get_state", desktop_startup=True)
        _send(host, "pending", "bridge_status")
        await host._preparation
        await asyncio.sleep(0)
        assert host._preparation_error and closed == [1]
        assert not _response(messages, "pending")["ok"]
        for command in ("target", "history", "bridge_status", "bridge_reinstall"):
            _send(host, command, command)
            assert "初始化失败" in _response(messages, command)["error"]
        _send(host, 2, "run_tool")
        assert "初始化失败" in _response(messages, 2)["error"]
        _send(host, 3, "get_state")
        assert _response(messages, 3)["result"]["runtime_error"]
        _send(host, "refresh", "get_state", refresh_tasks=True)
        assert _response(messages, "refresh")["result"]["runtime_error"]
        assert host._bridge._runner is None
        assert host._preparation is None
        _send(host, 4, "get_state", retry_startup=True)
        state = _response(messages, 4)["result"]
        assert state["runtime_preparing"] and not state["runtime_error"] and not state["tasks_error"]
        await host._preparation
        assert not host._preparation_error and host._tasks == [{"task_ref": "example"}]
        host._bridge.close()

    desktop_loop.run_until_complete(exercise())


@pytest.mark.parametrize("close_now", [True, False])
def test_target_save_during_preparation_is_persisted_before_shutdown(tmp_path, desktop_loop, close_now):
    messages, seen = [], []
    host = DesktopHost(tmp_path, messages.append, loop=desktop_loop)
    entered, release = asyncio.Event(), Event()
    new_path = str(tmp_path / "OtherClient.exe")

    def warm():
        desktop_loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return {"ready": True}

    workers = iter([
        _fake_worker(start=warm, target_status=lambda **kw: seen.append("stale"), close=lambda: seen.append("closed")),
        _fake_worker(target_status=lambda **kw: {"ok": False, "error": "latest"}),
    ])
    host._bridge._runner_factory = lambda: next(workers)

    async def exercise():
        _send(host, 1, "get_state", desktop_startup=True)
        task = host._preparation
        try:
            await asyncio.wait_for(entered.wait(), 3)
            _send(host, 2, "save_config", section="settings",
                  value={"target_executable_path": new_path, "history_limit": 75})
            assert _response(messages, 2)["ok"] and not seen
            assert Settings(tmp_path).target_executable_path() == new_path
            if close_now:
                _send(host, 3, "shutdown")
        finally:
            release.set()
        await asyncio.wait_for(task, 3)
        assert seen == ["closed"]
        if close_now:
            assert host.closed.is_set()
        else:
            assert host._bridge._runner_target_executable_path == new_path
            assert host._target["error"] == "latest"
            host._bridge.close()

    desktop_loop.run_until_complete(exercise())


def test_shutdown_in_same_turn_as_start_never_spawns_worker(tmp_path, desktop_loop):
    host = DesktopHost(tmp_path, lambda _: None, loop=desktop_loop)
    host._bridge._runner_factory = lambda: pytest.fail("Started a worker after shutdown")

    async def exercise():
        _send(host, 1, "get_state", desktop_startup=True)
        _send(host, 2, "shutdown")
        await asyncio.wait_for(host.closed.wait(), 3)

    desktop_loop.run_until_complete(exercise())


def test_startup_cleanup_failure_retains_worker_until_retry(tmp_path, desktop_loop):
    host = DesktopHost(tmp_path, lambda _: None, loop=desktop_loop)
    closes = []

    def close():
        closes.append(1)
        if len(closes) == 1:
            raise RuntimeError("still running")

    failed = _fake_worker(start=lambda: {"ready": False}, close=close)
    replacement = _fake_worker()
    workers = iter([failed, replacement])
    host._bridge._runner_factory = lambda: next(workers)

    async def exercise():
        _send(host, 1, "get_state", desktop_startup=True)
        await host._preparation
        assert host._preparation_error == "still running" and host._bridge._runner is failed
        _send(host, 2, "get_state", retry_startup=True)
        await host._preparation
        assert closes == [1, 1] and host._bridge._runner is replacement and not host._preparation_error
        host._bridge.close()

    desktop_loop.run_until_complete(exercise())


@pytest.mark.parametrize("force", [False, True])
def test_shutdown_waits_for_the_startup_pipe_owner(tmp_path, desktop_loop, force):
    messages, seen = [], []
    host = DesktopHost(tmp_path, messages.append, loop=desktop_loop)
    entered, release = asyncio.Event(), Event()

    def catalog(game):
        desktop_loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        seen.append("left catalog")
        return []

    host._bridge._runner_factory = lambda: _fake_worker(
        list_tasks=catalog, start=lambda: seen.append("must not start"), close=lambda: seen.append("closed"),
    )

    async def exercise():
        _send(host, 1, "get_state", desktop_startup=True)
        try:
            await asyncio.wait_for(entered.wait(), 3)
            _send(host, 2, "history")
            _send(host, 3, "shutdown", force=force)
            await asyncio.sleep(0)
            assert _response(messages, 3)["result"]["accepted"]
            assert not host.closed.is_set() and not seen
        finally:
            release.set()
        await asyncio.wait_for(host.closed.wait(), 3)
        await asyncio.sleep(0)
        assert not _response(messages, 2)["ok"]
        assert seen == ["left catalog", "closed"]

    desktop_loop.run_until_complete(exercise())


def test_desktop_snapshots_ignore_only_clocks_and_keep_pause_transitions(tmp_path, desktop_loop):
    packets = []
    host = DesktopHost(tmp_path, packets.append, loop=desktop_loop)
    host._desktop_startup = True
    host._set_active(RunRequest("mock", "stub"))
    host._cid = "root"
    pause = {"cid": "root", "sequence": 1, "state": "paused", "paused_seconds": 1.0}
    snapshot = {"cid": "root", "status": "running", "pause": pause}
    host._run_updated(snapshot)
    host._run_updated({**snapshot, "pause": {**pause, "paused_seconds": 2.5}})
    assert len(packets) == 1 and host._state()["pause"]["paused_seconds"] == 2.5
    host._run_updated({**snapshot, "pause": {**pause, "sequence": 2, "state": "running"}})
    assert len(packets) == 2
    terminal = {"cid": "root", "status": "success", "nodes": [{"node": "A"}], "execution_pending": True}
    for activity in ("A", "A", "B"):
        host._run_updated({**terminal, "pending_activities": [{"id": activity, "elapsed_ms": len(packets)}]})
    assert len(packets) == 4
    assert "nodes" not in packets[-1]["data"] and "payload" not in packets[-1]["data"]
    host._run_updated({**terminal, "execution_pending": False})
    assert len(packets) == 5 and not packets[-1]["data"]["execution_pending"]
    host._result({**terminal, "execution_pending": False})
    assert packets[-1]["event"] == "result" and packets[-1]["data"]["nodes"] == terminal["nodes"]
    host._bridge.close()


@pytest.mark.parametrize("tool", [tool for tool in TOOLS if tool.progress], ids=lambda t: f"{t.task_id}-{t.mode}")
def test_each_tool_progress_stream_enforces_schema_identity_and_monotonicity(tool):
    observed = []
    bridge = RunnerBridge()
    for signal in TOOL_PROGRESS_SIGNALS:
        bridge.on(signal, lambda event, signal=signal: observed.append((signal, event["payload"]["sequence"])))
    bridge._current_cid = "one"
    bridge._current_item = {"task_ref": tool.task_ref}
    stream = tool.progress
    first = stream.initial_sequence + 1

    def packet(**params):
        return {"name": stream.event, "payload": {"schema": stream.schema, "cid": "one", "sequence": first, **params}}

    bridge._consume_events([packet(sequence=True), packet(cid="other"), packet(schema="other"),
                            packet(sequence=first-1), packet(), packet(), packet(sequence=first+1)])
    assert observed == [(stream.signal, first), (stream.signal, first+1)]
    bridge._reset_current()
    bridge._current_cid = "two"
    bridge._current_item = {"task_ref": tool.task_ref}
    bridge._consume_events([packet(cid="two")])
    assert observed[-1] == (stream.signal, first)
    bridge.close()
