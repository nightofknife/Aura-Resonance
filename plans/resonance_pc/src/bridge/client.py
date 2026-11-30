"""Bounded local RPC transport. No request is replayed after an uncertain result."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager

from packages.aura_core.observability.logging.core_logger import logger
from ....aura_base.src.platform.contracts import TargetRuntimeError
from .request_log import BridgeRequestLog


class NamedPipeTransport:
    MAX_MESSAGE = 64 * 1024

    def __init__(self, pid: int):
        self.pid = pid

    def exchange(self, pipe: str, request: dict, timeout: float) -> dict:
        if os.name != "nt":
            raise TargetRuntimeError("input_bridge_platform_unsupported", "Bridge requires Windows.")
        import pywintypes
        import win32con
        import win32event
        import win32file
        import win32pipe
        import winerror

        deadline = time.monotonic() + timeout
        handle = None
        sent = False

        @contextmanager
        def transfer(data_or_size, *, write=False):
            event = win32event.CreateEvent(None, True, False, None)
            overlapped = pywintypes.OVERLAPPED()
            overlapped.hEvent = event
            status = 0
            try:
                if write:
                    status, buffer = win32file.WriteFile(handle, data_or_size, overlapped)
                else:
                    status, buffer = win32file.ReadFile(handle, data_or_size, overlapped)

                def finish():
                    remaining = max(int((deadline - time.monotonic()) * 1000), 0)
                    if win32event.WaitForSingleObject(event, remaining) != win32con.WAIT_OBJECT_0:
                        raise TimeoutError("Bridge response deadline expired")
                    count = win32file.GetOverlappedResult(handle, overlapped, False)
                    return count if write else bytes(buffer[:count])

                yield finish
            finally:
                try:
                    if (status == winerror.ERROR_IO_PENDING
                            and win32event.WaitForSingleObject(event, 0) != win32con.WAIT_OBJECT_0):
                        # This exchange owns the handle and submits all I/O on this thread.
                        win32file.CancelIo(handle)
                        # Keep the OVERLAPPED and buffer alive until cancellation completes.
                        win32event.WaitForSingleObject(event, win32event.INFINITE)
                finally:
                    event.Close()

        try:
            win32pipe.WaitNamedPipe(pipe, max(int(timeout * 1000), 1))
            handle = win32file.CreateFile(pipe, win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                                          0, None, win32con.OPEN_EXISTING,
                                          win32con.FILE_FLAG_OVERLAPPED, None)
            if win32pipe.GetNamedPipeServerProcessId(handle) != self.pid:
                raise TargetRuntimeError("input_bridge_target_mismatch", "The bridge pipe belongs to another process.")
            payload = json.dumps(request, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode() + b"\n"
            if len(payload) > self.MAX_MESSAGE:
                raise ValueError("Bridge request too large")
            # The bootstrap disconnects immediately after writing. Have a read
            # pending before the request can trigger a reply.
            with transfer(self.MAX_MESSAGE + 1) as receive:
                sent = True
                offset = 0
                while offset < len(payload):
                    with transfer(payload[offset:], write=True) as send:
                        count = send()
                    if count <= 0:
                        raise OSError("Bridge pipe closed during write")
                    offset += count
                chunk = receive()
            chunks = bytearray()
            while True:
                if not chunk:
                    raise OSError("Bridge pipe closed before completion")
                chunks.extend(chunk)
                if len(chunks) > self.MAX_MESSAGE:
                    raise ValueError("Bridge response too large")
                if b"\n" in chunk:
                    break
                with transfer(self.MAX_MESSAGE - len(chunks) + 1) as receive:
                    chunk = receive()
            result = json.loads(chunks.split(b"\n", 1)[0])
            if not isinstance(result, dict):
                raise ValueError("Bridge response is not an object")
            return result
        except TargetRuntimeError:
            raise
        except Exception as exc:
            code = "input_result_unknown" if sent else "input_bridge_unavailable"
            raise TargetRuntimeError(code, str(exc), {
                "sequence": request["sequence"], "winerror": getattr(exc, "winerror", None),
            }) from exc
        finally:
            if handle is not None:
                handle.Close()


class BridgeClient:
    def __init__(self, pid: int, transport=None, *, record_requests=True):
        self.pid = int(pid)
        self.pipe = rf"\\.\pipe\resonance-input-bridge-{self.pid}"
        self.session = uuid.uuid4().hex
        self.transport = transport or NamedPipeTransport(self.pid)
        self._sequence = 0
        self._lock = threading.Lock()
        self.uncertain = False
        self.process_created = None
        self.host_instance = None
        self._log = BridgeRequestLog(self.pid, NamedPipeTransport.MAX_MESSAGE) if record_requests else None

    def _log_failure(self, exc):
        self._log = None
        try:
            logger.warning("Bridge request logging failed: %s", exc)
        except Exception:
            pass  # An unavailable log sink must not replace the transport outcome.

    def flush_request_log(self):
        if self._log is not None:
            try:
                self._log.flush()
            except Exception as exc:
                self._log_failure(exc)

    def request(self, op: str, args=None, viewport=None, timeout=10.0, cancel_token=None):
        # Only sequence allocation is locked: cancel must run alongside active input RPC.
        with self._lock:
            if cancel_token is not None and cancel_token.is_set():
                raise TargetRuntimeError("input_cancelled", "Queued input was cancelled.")
            self._sequence += 1
            sequence = self._sequence
        request = {"version": 1, "session": self.session, "sequence": sequence,
                   "op": op, "args": args or {}, "viewport": viewport or {},
                   "timeout_ms": max(int(timeout * 1000), 1)}
        if self.process_created is not None:
            request["process_created"] = self.process_created
        if self.host_instance is not None:
            request["host_instance"] = self.host_instance
        call = None
        if self._log is not None:
            try:
                call = self._log.begin(request)
            except Exception as exc:
                self._log_failure(exc)
        reply = failure = None
        try:
            reply = self.transport.exchange(self.pipe, request, timeout)
            if reply.get("version") != 1 or reply.get("sequence") != sequence or reply.get("session") != self.session:
                raise TargetRuntimeError("input_result_unknown", "Mismatched bridge response.")
            created = reply.get("process_created")
            if reply.get("pid") != self.pid or not isinstance(created, str) or not created.isdecimal():
                raise TargetRuntimeError("input_result_unknown", "Missing or invalid bridge process identity.")
            if self.process_created is not None and created != self.process_created:
                raise TargetRuntimeError("input_result_unknown", "Target process was replaced; old session cannot continue.")
            self.process_created = created
            if reply.get("status") != "completed":
                if reply.get("status") == "unknown":
                    self.uncertain = True
                error = reply.get("error") or {}
                if not isinstance(error, dict):
                    error = {"message": str(error)}
                code = error.get("code") or reply.get("code") or (
                    "input_result_unknown" if reply.get("status") == "unknown" else "input_bridge_rejected")
                raise TargetRuntimeError(code, error.get("message") or reply.get("message") or code, reply)
            return reply
        except BaseException as exc:
            failure = exc
            if isinstance(exc, TargetRuntimeError) and exc.code == "input_result_unknown":
                self.uncertain = True
            raise
        finally:
            if call is not None and self._log is not None:
                try:
                    self._log.finish(request, call, reply, error=failure)
                except Exception as exc:
                    self._log_failure(exc)
