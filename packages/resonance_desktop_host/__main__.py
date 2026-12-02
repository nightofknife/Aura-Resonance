"""Run the headless desktop host over UTF-8 newline-delimited JSON."""

from __future__ import annotations

import asyncio
import json
import math
import multiprocessing
import os
import sys
import threading
from pathlib import Path
from typing import Any, BinaryIO


def _set_windows_std_handle(which: int, fd: int) -> None:
    import ctypes
    from ctypes import wintypes
    import msvcrt

    set_std_handle = ctypes.WinDLL("kernel32", use_last_error=True).SetStdHandle
    set_std_handle.argtypes = (wintypes.DWORD, wintypes.HANDLE)
    set_std_handle.restype = wintypes.BOOL
    if not set_std_handle(which, msvcrt.get_osfhandle(fd)):
        raise ctypes.WinError(ctypes.get_last_error())


def _protocol_input() -> int:
    stdin_fd = sys.stdin.fileno()
    if sys.platform != "win32":
        return os.dup(stdin_fd)

    import msvcrt

    # Windows spawn can probe the parent's standard input while our reader
    # holds a pending read on that pipe. Give the worker NUL as standard input
    # and reserve the non-inheritable duplicate for the JSON reader.
    protocol_fd = os.dup(stdin_fd)
    try:
        os.set_inheritable(protocol_fd, False)
        msvcrt.setmode(protocol_fd, os.O_BINARY)
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), stdin_fd)
        _set_windows_std_handle(-10, stdin_fd)  # STD_INPUT_HANDLE
    except OSError:
        os.close(protocol_fd)
        raise
    return protocol_fd


def _protocol_stream() -> BinaryIO:
    # Limit the protocol pipe to this writer. Python imports, native libraries,
    # and the spawned runner inherit stderr as their diagnostic destination.
    stdout_fd = sys.stdout.fileno()
    sys.stdout.flush()
    protocol_fd = os.dup(stdout_fd)
    try:
        os.dup2(sys.stderr.fileno(), stdout_fd)
        if sys.platform == "win32":
            import msvcrt

            os.set_inheritable(protocol_fd, False)
            msvcrt.setmode(protocol_fd, os.O_BINARY)
            _set_windows_std_handle(-11, stdout_fd)  # STD_OUTPUT_HANDLE
        # A failed send must not leave buffered bytes to flush again on close.
        return os.fdopen(protocol_fd, "wb", buffering=0)
    except OSError:
        os.close(protocol_fd)
        raise


def _json_value(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_value(item) for item in value]
    return value


def _reject_constant(token: str) -> None:
    raise ValueError(f"无效的 JSON 数值：{token}")


def _read_requests(stdin_fd: int, submit, disconnected) -> None:
    def receive(line: bytes | bytearray) -> None:
        if not line.strip():
            return
        try:
            request = json.loads(line.decode("utf-8-sig"), parse_constant=_reject_constant)
        except (UnicodeError, ValueError, RecursionError):
            # No valid request ID is available for malformed JSON.
            request = {"id": None, "command": None}
        submit(request)

    partial = bytearray()
    try:
        # Use the descriptor directly so the daemon cannot hold an IO buffer's
        # lock during interpreter shutdown while the controller's stdin is open.
        while chunk := os.read(stdin_fd, 65_536):
            lines = chunk.split(b"\n")
            if len(lines) == 1:
                partial.extend(chunk)
                continue
            partial.extend(lines[0])
            receive(partial)
            for line in lines[1:-1]:
                receive(line)
            partial = bytearray(lines[-1])
        if partial:
            receive(partial)
    except (OSError, RuntimeError):
        pass
    finally:
        os.close(stdin_fd)
        try:
            disconnected()
        except RuntimeError:
            pass


async def _serve(root: Path, send, stdin_fd: int) -> int:
    from packages.aura_core.observability.logging.stream_capture import install_asyncio_capture
    from .host import DesktopHost

    loop = asyncio.get_running_loop()
    install_asyncio_capture(loop)
    host = DesktopHost(root, send, loop=loop)
    reader = threading.Thread(
        target=_read_requests, name="desktop-ipc-reader", daemon=True,
        args=(stdin_fd, lambda request: loop.call_soon_threadsafe(host._receive, request),
              lambda: loop.call_soon_threadsafe(host._on_disconnect)),
    )
    reader.start()
    host.start_update_check()
    await host.closed.wait()
    return 0 if host._closed else 1


def main() -> int:
    multiprocessing.freeze_support()
    with _protocol_stream() as protocol:
        from packages.aura_core.observability.logging.coordinator import close_session
        from packages.aura_core.observability.logging.core_logger import logger
        from packages.resonance_desktop.paths import resolve_application_root

        def send(message: dict[str, Any]) -> None:
            line = json.dumps(_json_value(message), ensure_ascii=False, allow_nan=False, default=str)
            pending = memoryview((line + "\n").encode("utf-8", errors="backslashreplace"))
            while pending:
                written = protocol.write(pending)
                if not written:
                    raise BrokenPipeError("Desktop protocol pipe is unavailable")
                pending = pending[written:]

        logger.setup(console_level=None)
        try:
            return asyncio.run(_serve(resolve_application_root(), send, _protocol_input()))
        finally:
            close_session()


if __name__ == "__main__":
    raise SystemExit(main())
