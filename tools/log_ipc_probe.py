"""Exercise the log transport with launcher, desktop host and worker processes."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from functools import wraps
import json
import multiprocessing
import multiprocessing.connection as mp_connection
import os
from pathlib import Path
import platform
import subprocess
import sys
import threading
import time
import traceback
from zipfile import ZIP_DEFLATED, ZipFile

from packages.aura_core.observability.logging import coordinator, stream_capture, transport
from packages.aura_core.observability.logging.core_logger import logger


_PROBE_DIR = "AURA_LOG_PROBE_DIR"
_WORKER_ATTEMPTS = 3


class Trace:
    """Write directly to one file per process, independent of the log writer."""

    def __init__(self, directory: Path, role: str):
        self.path = directory / f"{role}-{os.getpid()}.jsonl"
        self.lock = threading.Lock()
        self.event(
            "process.entry",
            role=role,
            parent_pid=os.getppid(),
            executable=Path(sys.executable).name,
            python=platform.python_version(),
            windows=platform.version(),
            stdout_present=sys.stdout is not None,
            stderr_present=sys.stderr is not None,
            original_stderr_present=sys.__stderr__ is not None,
        )

    def event(self, name: str, **fields):
        row = {"utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
               "pid": os.getpid(), "thread": threading.current_thread().name,
               "event": name, **fields}
        with self.lock, self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")

    def failure(self, name: str, exc: Exception, **fields):
        self.event(name, exception=type(exc).__name__, message=str(exc),
                   errno=getattr(exc, "errno", None), winerror=getattr(exc, "winerror", None),
                   traceback=traceback.format_exc(), **fields)

    def observe(self, name, function, details=None):
        @wraps(function)
        def observed(*args, **kwargs):
            self.event(name + ".begin")
            start = time.monotonic()
            try:
                result = function(*args, **kwargs)
            except Exception as exc:
                self.failure(name + ".error", exc, seconds=round(time.monotonic() - start, 3))
                raise
            self.event(name + ".end", seconds=round(time.monotonic() - start, 3),
                       **(details(args, result) if details else {}))
            return result
        return observed


def instrument(trace: Trace) -> None:
    make_listener = coordinator.make_listener
    emergency = transport.emergency

    def traced_listener():
        listener, endpoint = make_listener()
        trace.event("listener.ready", family=endpoint["family"])
        listener.accept = trace.observe("listener.accept", listener.accept)
        return listener, endpoint

    def traced_emergency(message):
        trace.event("transport.emergency", message=message)
        emergency(message)

    def barrier_details(args, result):
        return {"operation": args[1], "ok": result, "transport_error": args[0].error}

    def writer_details(args, result):
        return {"ok": result, "writer_error": args[0].error}

    def trace_receive(side, receive):
        @wraps(receive)
        def traced_receive(connection):
            try:
                packet = receive(connection)
            except (EOFError, OSError) as exc:
                trace.failure(side + ".receive.closed", exc)
                raise
            if packet.get("op") in {"flush", "subscribe", "subscribed"} or "ok" in packet:
                trace.event(side + ".receive", operation=packet.get("op"),
                            ok=packet.get("ok"), error=packet.get("error"))
            return packet
        return traced_receive

    coordinator.make_listener = trace.observe("listener.create", traced_listener)
    coordinator.receive = trace_receive("writer", coordinator.receive)
    transport.receive = trace_receive("client", transport.receive)
    coordinator.emergency = transport.emergency = stream_capture.emergency = traced_emergency
    coordinator.LocalWriter.flush = trace.observe(
        "writer.flush", coordinator.LocalWriter.flush, writer_details,
    )
    transport.RemoteProducer._barrier = trace.observe(
        "producer.barrier", transport.RemoteProducer._barrier, barrier_details,
    )
    if os.name == "nt":
        mp_connection.PipeClient = trace.observe("pipe.open", mp_connection.PipeClient)
    mp_connection.deliver_challenge = trace.observe(
        "auth.deliver_challenge", mp_connection.deliver_challenge,
    )
    mp_connection.answer_challenge = trace.observe(
        "auth.answer_challenge", mp_connection.answer_challenge,
    )


def send_marker(trace: Trace, role: str) -> None:
    logger.info("[LogIpcProbe] role=%s pid=%s", role, os.getpid())
    ok = coordinator.flush()
    trace.event("marker.flush", ok=ok)
    if not ok:
        raise ConnectionError(f"{role} marker could not be flushed")


def worker_entry(directory: Path, connection, descriptor, attempt: int) -> None:
    trace = Trace(directory, "worker")
    instrument(trace)
    trace.event("worker.attempt", attempt=attempt)
    try:
        logger.setup(console_level=None)
        trace.observe("session.attach", coordinator.attach_session)(descriptor, role="worker")
        stream_capture.install_capture(native_stderr=True)
        if connection.recv() != "probe":
            raise ValueError("Unexpected test request")
        send_marker(trace, "worker")
        connection.send("ok")
    except Exception as exc:
        trace.failure("worker.failed", exc)
        # A numeric exit keeps multiprocessing from printing to a missing stderr.
        raise SystemExit(1) from exc
    finally:
        connection.close()
        coordinator.close_session()
        trace.event("process.cleanup")


def exercise_worker(directory: Path, trace: Trace, descriptor, attempt: int) -> bool:
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(
        target=worker_entry, args=(directory, child, descriptor, attempt), daemon=True,
    )
    try:
        process.start()
        child.close()
        trace.event("worker.spawned", attempt=attempt, worker_pid=process.pid)
        try:
            parent.send("probe")
            acknowledged = parent.poll(12) and parent.recv() == "ok"
        except (EOFError, OSError) as exc:
            trace.failure("worker.rpc.error", exc, attempt=attempt)
            acknowledged = False
        process.join(2)
        trace.event("worker.result", attempt=attempt, ack=acknowledged, exitcode=process.exitcode)
        return acknowledged and process.exitcode == 0
    finally:
        parent.close()
        child.close()
        if process.pid is not None:
            if process.is_alive():
                trace.event("worker.terminate", attempt=attempt, worker_pid=process.pid)
                process.kill()
                process.join(2)
            if not process.is_alive():
                process.close()


def host_main(directory: Path) -> int:
    trace = Trace(directory, "runner_host")
    instrument(trace)
    try:
        descriptor = trace.observe("session.start", coordinator.start_session)(
            directory / "logs", role="runner_host",
        )
        stream_capture.install_capture(native_stderr=True)
        seen = threading.Event()

        def accept_marker(record):
            if record.getMessage().startswith("[LogIpcProbe] role=runner_host "):
                seen.set()

        unsubscribe = coordinator.subscribe(accept_marker)
        try:
            send_marker(trace, "runner_host")
            display_ok = seen.wait(2)
            trace.event("display.marker", received=display_ok)
            results = [exercise_worker(directory, trace, descriptor, attempt)
                       for attempt in range(1, _WORKER_ATTEMPTS + 1)]
        finally:
            unsubscribe()
        return 0 if display_ok and all(results) else 1
    except Exception as exc:
        trace.failure("host.failed", exc)
        return 1
    finally:
        coordinator.close_session()
        trace.event("process.cleanup")


def launch_host(directory: Path, trace: Trace) -> int:
    env = os.environ | coordinator.session_environment() | {
        _PROBE_DIR: str(directory), "AURA_BASE_PATH": str(directory.parent), "PYTHONNOUSERSITE": "1",
    }
    command = [sys.executable, "-m", "tools.log_ipc_probe", "--probe-host"]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=flags) as host:
        trace.event("host.spawned", host_pid=host.pid)
        try:
            _, stderr = host.communicate(timeout=65)
        except subprocess.TimeoutExpired:
            trace.event("host.timeout", host_pid=host.pid)
            host.kill()
            _, stderr = host.communicate()
        if stderr:
            (directory / "host-stderr.txt").write_bytes(stderr)
        trace.event("host.exited", host_pid=host.pid, exitcode=host.returncode)
        return host.returncode


def make_output_directory(base: Path) -> Path:
    name = f"AuraLogProbe-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    directory = base / name
    directory.mkdir(parents=True)
    return directory


def launcher_main(base: Path) -> tuple[Path, bool]:
    directory = make_output_directory(base)
    trace = Trace(directory, "launcher")
    instrument(trace)
    success = False
    try:
        trace.observe("session.start", coordinator.start_session)(
            directory / "logs", descriptor={}, role="launcher",
        )
        stream_capture.install_capture(native_stderr=True)
        send_marker(trace, "launcher")
        success = launch_host(directory, trace) == 0
    except Exception as exc:
        trace.failure("launcher.failed", exc)
    finally:
        coordinator.close_session()
        trace.event("probe.result", ok=success)
    report = directory.with_suffix(".zip")
    with ZipFile(report, "x", compression=ZIP_DEFLATED) as archive:
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(directory))
    return report, success


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path(".runtime/log-ipc"))
    parser.add_argument("--probe-host", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe_host:
        return host_main(Path(os.environ[_PROBE_DIR]))
    try:
        report, success = launcher_main(args.output_dir.absolute())
    except Exception as exc:
        print(f"无法生成日志诊断压缩包。{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    result = "日志链路测试通过" if success else "日志链路测试检测到异常"
    print(f"{result}。诊断压缩包：{report}")
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
