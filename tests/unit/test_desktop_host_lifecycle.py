"""Desktop JSONL and runner ownership without a game or graphical toolkit."""

import asyncio
from collections import deque
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from packages.resonance_desktop import logic
from packages.resonance_desktop.config_repository import PORTABLE_SETTINGS_FILENAME
from packages.resonance_desktop_host import bridge as bridge_module
from packages.resonance_desktop_host.bridge import RunnerBridge
from packages.resonance_desktop_host.host import DesktopHost
from packages.resonance_desktop_host.tasks import RunRequest


def test_terminal_poll_drains_freight_events_created_during_status_query():
    pending = deque()
    observed = []
    queried = False
    cid = "last-freight-batch"

    def events(*, limit, timeout_sec):
        return [pending.popleft() for _ in range(min(limit, len(pending)))]

    def status(run_id):
        nonlocal queried
        assert run_id == cid
        if not queried:
            queried = True
            pending.extend({"name": logic.TRADE_PROGRESS_EVENT, "payload": {
                "schema": logic.TRADE_PROGRESS_SCHEMA, "cid": cid, "sequence": number,
            }} for number in range(451))
        return {"cid": cid, "status": "success"}

    runner = SimpleNamespace(poll_events=events, get_run=status, list_runs=lambda **kw: [],
                             target_status=lambda **kw: {})
    bridge = RunnerBridge(lambda: runner)
    bridge._current_item = {"task_ref": logic.PC_TRADE_TASK_REF, "label": "货运", "kind": "trade_run"}
    bridge._busy, bridge._current_cid = True, cid
    bridge.on("tradeProgress", lambda event: observed.append(event["payload"]["sequence"]))
    bridge.on("taskFinished", lambda _: observed.append("finished"))
    bridge.poll_current()
    assert bridge.busy and observed == list(range(200))
    bridge.poll_current()
    assert not bridge.busy and observed == [*range(451), "finished"]
    bridge.close()


def test_committed_log_runs_on_host_loop(monkeypatch, desktop_loop):
    subscribers = []
    owner = threading.get_ident()
    delivered = []
    monkeypatch.setattr(bridge_module, "get_session_descriptor", lambda: {})
    monkeypatch.setattr(bridge_module, "subscribe", lambda callback: subscribers.append(callback) or subscribers.clear)
    bridge = RunnerBridge(loop=desktop_loop)
    bridge.on("logMessage", lambda text: delivered.append((threading.get_ident(), text)))
    record = SimpleNamespace(gui_display_id=bridge._log_display_id, gui_display_message="已写入日志")
    producer = threading.Thread(target=subscribers[0], args=(record,))
    producer.start()
    producer.join(2)
    assert not producer.is_alive() and not delivered
    desktop_loop.run_until_complete(asyncio.sleep(0))
    assert delivered == [(owner, "已写入日志")]
    bridge.close()
    assert not subscribers


def test_disconnect_waits_for_final_receipt_and_closes_once(tmp_path, desktop_loop):
    actions = []
    pending = True
    cid = "stopping-freight"
    host = DesktopHost(tmp_path, lambda msg: None, loop=desktop_loop)
    bridge = host._bridge
    host._active = RunRequest(logic.PC_TRADE_TASK_REF, "货运", kind="trade_run", step="trade")
    host._cid, bridge._current_cid, bridge._busy = cid, cid, True
    bridge._current_item = {"task_ref": logic.PC_TRADE_TASK_REF, "game_name": "resonance_pc", "label": "货运"}
    bridge._runner = SimpleNamespace(cancel_task=lambda c: actions.append(("cancel", c)) or {"status": "success"},
        poll_events=lambda **kw: [], get_run=lambda c: {"cid": c, "status": "cancelled", "execution_pending": pending},
        list_runs=lambda **kw: [], target_status=lambda **kw: {}, close=lambda: actions.append("closed"))
    bridge.on("taskFinished", lambda _: actions.append("receipt"))
    host._on_disconnect()
    host._on_disconnect()
    bridge.poll_current()
    assert actions == [("cancel", cid)] and not host.closed.is_set()
    pending = False
    bridge.poll_current()
    desktop_loop.run_until_complete(asyncio.wait_for(host.closed.wait(), 2))
    assert actions == [("cancel", cid), "receipt", "closed"]


def test_deferred_dispatch_failure_releases_workflow(tmp_path, monkeypatch, desktop_loop):
    messages = []
    host = DesktopHost(tmp_path, messages.append, loop=desktop_loop)
    monkeypatch.setattr(host._bridge, "run_pc_task", lambda *args: (_ for _ in ()).throw(RuntimeError("test dispatch failed")))
    host._workflow_active = True
    host._pending.append(RunRequest("mock:first", "模拟任务", step="startup"))
    host._pending.append(RunRequest("mock:next", "下一任务", step="trade"))
    desktop_loop.call_soon(host._advance)
    desktop_loop.run_until_complete(asyncio.sleep(0))
    assert any(msg.get("event") == "failure" and msg["data"]["error"] == "test dispatch failed" for msg in messages)
    assert not host._workflow_active and not host._busy() and not host._pending


def test_cancel_before_dispatch_cannot_start_its_replacement_twice(tmp_path, monkeypatch, desktop_loop):
    host = DesktopHost(tmp_path, lambda msg: None, loop=desktop_loop)
    launched = []
    monkeypatch.setattr(host, "_dispatch_request", lambda request: launched.append(request.task_ref))
    host._accept_run(RunRequest("mock:cancelled", "首项"))
    assert host._cancel({})["accepted"]
    host._accept_run(RunRequest("mock:replacement", "接续项"))
    desktop_loop.run_until_complete(asyncio.sleep(0))
    assert launched == ["mock:replacement"]


def test_unconfirmed_battle_close_stops_timer_while_retaining_identity(desktop_loop):
    bridge = RunnerBridge(loop=desktop_loop)
    bridge._current_cid = "holding-cleanup-lock"
    bridge._current_item = {"task_ref": logic.PC_BATTLE_TASK_REF, "label": "作战"}
    bridge._close_after_battle = bridge._busy = True
    bridge._runner = SimpleNamespace(poll_events=lambda **kwargs: [],
                                     get_run=lambda cid: {"cid": cid, "status": "failed"})
    failures = []
    bridge.on("closeFailed", failures.append)
    bridge._start_polling()
    desktop_loop.run_until_complete(asyncio.sleep(1.1))
    assert bridge.busy and bridge.current_cid == "holding-cleanup-lock"
    assert len(failures) == 1 and bridge._poll_timer is None
    bridge._reset_current()
    bridge.close()


@pytest.mark.parametrize("shutdown", [True, False], ids=["shutdown-with-open-stdin", "eof"])
def test_real_host_jsonl_without_qt(tmp_path, shutdown):
    # Children use this path as well. An optional import caught in production must still fail this check.
    marker = tmp_path / "gui-import.txt"
    (tmp_path / "sitecustomize.py").write_text('''import os, sys
class RejectGui:
    def find_spec(self, fullname, *args):
        if fullname.split('.')[0] in {'PySide6', 'shiboken6', 'PyQt6'}:
            with open(os.environ['QT_ATTEMPT_FILE'], 'a') as output:
                print(fullname, file=output)
            raise ImportError(fullname)
sys.meta_path.insert(0, RejectGui())
def local_only(event, args):
    if event == 'socket.getaddrinfo' and args[0] not in ('localhost', '127.0.0.1', '::1', None):
        raise OSError('offline test')
sys.addaudithook(local_only)
''', encoding="utf-8")
    env = {**os.environ, "AURA_BASE_PATH": str(tmp_path), "AURA_LOG_ROOT": str(tmp_path / "logs"),
           "QT_ATTEMPT_FILE": str(marker), "PYTHONPATH": os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")])}
    for key in ("AURA_LOG_DESCRIPTOR", "AURA_LOG_SESSION_ID"):
        env.pop(key, None)
    packets = []
    with subprocess.Popen([sys.executable, "-m", "packages.resonance_desktop_host"], cwd=Path(__file__).parents[2],
                          env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            proc.stdin.write(b'{invalid}\n' + json.dumps({"id": 1, "command": "get_config", "args": {"section": "game"}}).encode() + b'\n')
            if shutdown:
                proc.stdin.write(b'{"id":"exit","command":"shutdown"}\n')
                proc.stdin.flush()
            else:
                proc.stdin.close()
            assert proc.wait(30) == 0, proc.stderr.read().decode(errors="replace")
            packets = [json.loads(line) for line in proc.stdout]
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(5)
    replies = [p for p in packets if "id" in p]
    assert [p["id"] for p in replies] == ([None, 1, "exit"] if shutdown else [None, 1])
    assert replies[0]["ok"] is False and replies[1]["ok"] is True
    if shutdown:
        assert replies[2]["result"]["accepted"] is True
    assert not marker.exists()


def test_deep_dive_advanced_options_survive_host_restart(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = {
        **os.environ,
        "AURA_BASE_PATH": str(tmp_path),
        "AURA_LOG_ROOT": str(tmp_path / "logs"),
    }
    for key in ("AURA_LOG_DESCRIPTOR", "AURA_LOG_SESSION_ID"):
        env.pop(key, None)

    get_config = {"id": "config", "command": "get_config", "args": {"section": "tools"}}
    shutdown = {"id": "exit", "command": "shutdown"}

    def run_host(*requests):
        completed = subprocess.run(
            [sys.executable, "-B", "-m", "packages.resonance_desktop_host"],
            cwd=root,
            env=env,
            input="".join(json.dumps(request) + "\n" for request in (*requests, shutdown)).encode(),
            capture_output=True,
            timeout=30,
        )
        assert completed.returncode == 0, completed.stderr.decode(errors="replace")
        replies = [json.loads(line) for line in completed.stdout.splitlines()]
        results = {reply["id"]: reply for reply in replies if "id" in reply}
        assert set(results) == {request["id"] for request in (*requests, shutdown)}
        assert all(reply["ok"] for reply in results.values()), results
        assert results["exit"]["result"]["accepted"]
        return results["config"]["result"]["value"]["deep_dive"]

    # Preserve the existing retry preference also found in older installations.
    settings = tmp_path / PORTABLE_SETTINGS_FILENAME
    settings.write_text("[deep_dive]\nbattle_retry_limit=2\n", encoding="utf-8")
    values = {"battle_timeout_sec": 360, "board_read_timeout_sec": 150, "safety_round_limit": 73}

    save_config = {
        "id": "save",
        "command": "save_config",
        "args": {"section": "tools", "value": {"deep_dive": values}},
    }
    before_restart = run_host(get_config, save_config)
    assert {key: before_restart[key] for key in values} == {
        "battle_timeout_sec": 180, "board_read_timeout_sec": 120, "safety_round_limit": 100,
    }
    after_restart = run_host(get_config)
    assert {key: after_restart[key] for key in values} == values
    assert after_restart["battle_retry_limit"] == 2
