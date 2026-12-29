"""Resonance PC capture and geometry routed through its input bridge session."""
import asyncio
from dataclasses import replace
import time

import win32gui

from packages.aura_core.api import service_info
from packages.aura_core.context.plan import current_plan_name
from packages.aura_core.observability.logging.core_logger import current_cid
from packages.aura_core.observability.runtime_trace import activity, current_root_cid, log_event
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.scheduler.operation_scope import current_operation_scope, target_operation_guard
from packages.aura_core.scheduler.run_control import current_run_control

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.windows.window_selector import describe_window, resolve_window_candidate
from ....aura_base.src.services.target_runtime_service import TargetRuntimeService, _INPUT_METHODS, _RELEASE_METHODS
from ..bridge.frame_stream import BACKEND
from .input_bridge_service import seconds
from ._status_window import roi_visible, system_binding

_INITIAL_FRAME_WAIT_SEC = 1.0
_CAPTURE_RECOVERY_SEC = 4.0
_FRAME_POLL_SEC = .005


@service_info(alias="target_runtime", replace="plans/aura_base/target_runtime", public=False,
              deps={"config": "core/config", "bridge": "resonance_pc_input_bridge"})
class ResonancePcTargetRuntimeService(TargetRuntimeService):
    def __init__(self, config, bridge):
        self.bridge = bridge
        bridge.target_runtime = self
        super().__init__(config)

    @property
    def _use_bridge(self):
        return current_plan_name.get() == "resonance_pc" and self.bridge.enabled

    def open_frame_stream(self):
        if not self._use_bridge:
            stream = super().open_frame_stream()
        else:
            with target_operation_guard(self):
                stream = self.bridge.open_frame_stream()
        control = current_run_control()
        return (_ObservedStream(self, stream, control) if control is not None and control.observer is not None
                else stream)

    def capture(self, rect=None, backend=None, *, allow_stale=False):
        control = current_run_control()
        if control is None or control.observer is None or control.recovery:
            return self._capture_unobserved(rect, backend, allow_stale=allow_stale)
        scope = current_operation_scope()
        while True:
            control.wait_sync(scope.check_cancelled if scope is not None else None)
            epoch = control.epoch
            session = None if self._use_bridge else self._get_or_create_session()
            before = self._system_binding(session)
            result = self._capture_unobserved(rect, backend, allow_stale=allow_stale)
            self._offer_capture(control, result, session, before)
            if control.epoch == epoch:
                if scope is not None and result.success and not result.stale:
                    scope.input_epoch = epoch
                return result

    @staticmethod
    def _system_binding(session):
        try:
            return system_binding(session)
        except (TargetRuntimeError, win32gui.error):
            return None

    def _observation_packet(self, capture, session=None, before=None):
        if self._use_bridge:
            bridge_identity = self.bridge._identity
            if not bridge_identity or not capture.window_rect:
                return None
            identity = (*bridge_identity[:2], *capture.window_rect[2:])
            return capture, identity, lambda _region: True
        after = self._system_binding(session)
        if before is None or before != after or self._session is not session:
            return None
        identity, screen = after

        def visible(region):
            try:
                return capture.backend not in {"gdi", "dxgi"} or roi_visible(identity, screen, region)
            except win32gui.error:
                return False

        return capture, identity, visible

    def _offer_capture(self, control, capture, session=None, before=None):
        if control.observer is not None and (packet := self._observation_packet(capture, session, before)):
            control.observer.offer(*packet)

    def capture_for_status(self, rect):
        """One passive crop of the existing runtime binding."""
        control = current_run_control()
        if self._use_bridge:
            if not self.bridge._identity or self.bridge._session_root_cid != control.cid:
                return None
            with target_operation_guard(self):
                before = self.bridge._identity
                packet = self.bridge.capture_status_frame(control.cid)
                if packet is None or self.bridge._identity != before:
                    return None
                capture = packet["capture"]
                if not _contains_rect(capture.relative_rect, rect):
                    return None
                return self._observation_packet(self._crop_capture(capture, rect))
        with target_operation_guard(self):
            session = self._session
            if self._session_key != self._build_session_key(self._resolve_runtime_config()):
                return None
            before = self._system_binding(session)
            if before is None or not _contains_rect((0, 0, *before[0][2:]), rect):
                return None
            if session.capture_backend.backend_name in {"gdi", "dxgi"} and not roi_visible(*before, rect):
                return None
            result = session.capture_passive(rect)
            return self._observation_packet(result, session, before)

    def confirm_status(self, identity, locate):
        control = current_run_control()
        if control is None or not control.recovery:
            return False
        control.check_stopped()
        if self._use_bridge:
            if control.observer is None or not self.bridge._identity:
                return False
            current = (*self.bridge._identity[:2], self.bridge._viewport["width"], self.bridge._viewport["height"])
            if current != identity or not control.observer.target_matches(current):
                return False
            self.bridge.release_all()
            point = locate()
            if point is None:
                return False
            self.bridge.click(*point)
            return True
        session = self._session
        before = self._system_binding(session)
        if before is None or before[0] != identity:
            return False
        session.release_all()
        if not session.focus():
            return False
        point = locate()
        after = self._system_binding(session)
        if point is None or after is None or after[0] != identity or self._session is not session:
            return False
        if not roi_visible(identity, after[1], (*point, 1, 1)):
            return False
        with control.admission():
            session.target.ensure_valid()
            session.click(*point)
        return True

    def _call_session_guarded(self, method_name, *args, **kwargs):
        control = current_run_control()
        if control is None or method_name not in _INPUT_METHODS or method_name in _RELEASE_METHODS:
            return super()._call_session_guarded(method_name, *args, **kwargs)
        scope = current_operation_scope()
        with control.admission(scope.input_epoch if scope is not None else None):
            return super()._call_session_guarded(method_name, *args, **kwargs)

    def _capture_unobserved(self, rect, backend, *, allow_stale):
        if not self._use_bridge:
            return super().capture(rect=rect, backend=backend)
        if backend is not None:
            self.set_capture_backend(backend)
        with target_operation_guard(self), activity("capture", "bridge.capture") as operation_id:
            stream = self.bridge.open_frame_stream()
            if rect is not None:
                rect = x, y, width, height = tuple(map(int, rect))
                w, h = self.bridge._viewport["width"], self.bridge._viewport["height"]
                if x < 0 or y < 0 or width <= 0 or height <= 0 or x + width > w or y + height > h:
                    raise TargetRuntimeError("capture_rect_invalid", "Capture rect is outside the current window client area.",
                                             {"rect": [x, y, width, height], "viewport": [0, 0, w, h]})
            return self._capture_with_recovery(stream, rect, allow_stale=allow_stale, operation_id=operation_id)

    def _capture_with_recovery(self, stream, rect, *, allow_stale, operation_id):
        scope = current_operation_scope()

        def checkpoint():
            if scope is not None:
                scope.checkpoint()
            elif is_current_task_cancel_requested():
                raise asyncio.CancelledError("Bridge capture cancelled")

        requested_at = time.monotonic()
        wait = stream.begin_capture_wait(requested_at, stream.diagnostic_snapshot())
        deadline = wait.started_at + _CAPTURE_RECOVERY_SEC
        fallback_at = requested_at + _INITIAL_FRAME_WAIT_SEC
        try:
            generation = -1
            while True:
                checkpoint()
                if time.monotonic() >= deadline:
                    break
                packet = stream.capture_stream_frame(after_generation=generation)
                checkpoint()
                now = time.monotonic()
                if now >= deadline:
                    break
                if packet is not None:
                    generation = packet["generation"]
                    if packet["arrived_at_monotonic"] > requested_at:
                        capture = self._crop_capture(packet["capture"], rect)
                        used_stale_fallback = wait.stale_observation is not None
                        stream.end_capture_wait(wait, "recovered")
                        if now - wait.started_at >= _INITIAL_FRAME_WAIT_SEC:
                            log_event("capture.bridge_recovered", **self._capture_diagnostics(stream, wait),
                                      returned_frame_id=capture.frame_id, returned_generation=capture.frame_generation,
                                      used_stale_fallback=used_stale_fallback)
                        return capture
                if allow_stale and now >= fallback_at:
                    self.bridge.validate_frame_cache(stream)
                    cached = stream.capture_stream_frame(allow_stale=True)
                    checkpoint()
                    if cached is not None and time.monotonic() < deadline:
                        capture = self._crop_capture(cached["capture"], rect)
                        observation = self._capture_diagnostics(stream, wait)
                        # Only elapsed times and the calling activity may differ
                        # inside a group. Keep those values for every return.
                        sample = {key: observation.pop(key) for key in
                                  ("wait_ms", "last_frame_age_ms", "native_capture_in_progress_ms")}
                        sample.update(operation_id=operation_id,
                                      requested_after_ms=round((requested_at - wait.started_at) * 1000, 1))
                        observation.update(
                            cid=current_cid(), root_cid=current_root_cid(), rect=capture.relative_rect,
                            returned_frame_id=capture.frame_id, returned_generation=capture.frame_generation,
                            returned_unity_frame=cached["unity_frame"], captured_at_monotonic=capture.captured_at_monotonic,
                            capture_in_progress=sample["native_capture_in_progress_ms"] is not None,
                        )
                        stream.record_stale_return(wait, observation, sample)
                        return capture
                    # With no cached frame, the request keeps waiting for a fresh one.
                    fallback_at = deadline
                time.sleep(min(_FRAME_POLL_SEC, max(0., deadline - time.monotonic())))
            self.bridge.validate_frame_cache(stream)
            checkpoint()
            details = self._capture_diagnostics(stream, wait)
            stream.end_capture_wait(wait, "bridge_capture_timeout")
            log_event("capture.bridge_timeout", **details)
            raise TargetRuntimeError("bridge_capture_timeout", "Unity did not publish a fresh frame within four seconds",
                                     details)
        except BaseException as exc:
            stream.end_capture_wait(wait, getattr(exc, "code", type(exc).__name__))
            raise

    @staticmethod
    def _crop_capture(capture, rect):
        if rect is None:
            return capture
        x, y, width, height = rect
        return replace(capture, image=capture.image[y:y + height, x:x + width].copy(), relative_rect=rect)

    @staticmethod
    def _capture_diagnostics(stream, wait):
        initial = wait.initial_diagnostics
        latest = stream.diagnostic_snapshot()
        before, after = initial.get("generation"), latest.get("generation")
        return {
            "stream_id": stream.session_id,
            "wait_started_at_monotonic": wait.started_at,
            "wait_ms": round((time.monotonic() - wait.started_at) * 1000, 1),
            "frame_generation_start": before,
            "frame_generation_end": after,
            "frame_generation_changed": before != after if before is not None and after is not None else None,
            "last_unity_frame": latest.get("last_unity_frame"),
            "last_frame_age_ms": latest.get("last_frame_age_ms"),
            "native_capture_attempts_start": initial.get("native_capture_attempts"),
            "native_capture_attempts_end": latest.get("native_capture_attempts"),
            "last_native_capture_ms": latest.get("last_native_capture_ms"),
            "native_capture_in_progress_ms": latest.get("native_capture_in_progress_ms"),
        }

    def get_client_rect(self):
        if not self._use_bridge:
            return super().get_client_rect()
        with target_operation_guard(self):
            return self.bridge.viewport()

    def get_pixel_color_at(self, x, y):
        if not self._use_bridge:
            return super().get_pixel_color_at(x, y)
        return tuple(self.capture((int(x), int(y), 1, 1)).image[0, 0].tolist())

    def focus(self):
        if not self._use_bridge:
            return super().focus()
        with target_operation_guard(self):
            self.bridge.ensure_ready()
        return True

    def focus_with_input(self, click_delay=.3):
        if not self._use_bridge:
            return super().focus_with_input(click_delay)
        delay = int(seconds(click_delay) * 1000.0) / 1000.0
        self.focus()
        time.sleep(delay)
        return True

    def interaction_target_identity(self):
        if not self._use_bridge:
            return super().target_summary()
        with target_operation_guard(self):
            return self.bridge.interaction_target_identity()

    def target_summary(self):
        if not self._use_bridge:
            return super().target_summary()
        # The GUI polls this outside the task. It must not acquire input.
        identity = self.bridge._identity
        viewport = self.bridge._viewport
        candidate = (describe_window(identity[1]) if identity else
                     resolve_window_candidate(self._resolve_runtime_config().target))
        summary = candidate.to_dict()
        summary["minimized"] = bool(win32gui.IsIconic(candidate.hwnd))
        if identity and candidate.pid == identity[0] and viewport.get("width", 0) > 0:
            summary["client_rect"] = [0, 0, viewport["width"], viewport["height"]]
        return summary

    def input_bridge_status(self, target):
        return self.bridge.loaded_version(target.get("pid"))

    def list_capture_backends(self):
        if not self._use_bridge:
            return super().list_capture_backends()
        return {"available": [BACKEND], "enabled": [BACKEND], "default": BACKEND, "configured": True}

    def set_capture_backend(self, backend):
        if not self._use_bridge:
            return super().set_capture_backend(backend)
        if str(backend).strip().lower() != BACKEND:
            raise TargetRuntimeError("backend_runtime_switch_unsupported", "Bridge mode uses Unity capture")

    def self_check(self):
        if not self._use_bridge:
            return super().self_check()
        try:
            target = self.target_summary()
        except TargetRuntimeError as error:
            return {"ok": False, **error.to_dict()}
        return {"ok": True, "provider": "windows", "family": "windows_desktop", "target": target,
                "capture": {"backend": BACKEND, "health": {"stream_open": self.bridge._frame_stream is not None}},
                "input": {"backend": "bridge", "capabilities": dict(self.bridge._capabilities)}}

    def _capture_failure_png(self, request):
        if "auto_prison_management_pc" in str(request.get("task") or "") and (
                request.get("plan") != "resonance_pc" or self.bridge._mode != "bridge"):
            raise TargetRuntimeError("diagnostic_unsupported", "Prison management requires bridge capture.")
        if request.get("plan") != "resonance_pc" or self.bridge._mode != "bridge":
            return super()._capture_failure_png(request)
        stream = self.bridge.active_frame_stream(request.get("root_cid") or current_root_cid())
        packet = stream.capture_stream_frame() if stream is not None else None
        if packet is None and stream is not None:
            self.bridge.validate_frame_cache(stream)
            packet = stream.capture_stream_frame(allow_stale=True)
        if packet is None:
            raise TargetRuntimeError("diagnostic_capture_failed", "No fresh frame from the active bridge session")
        capture = packet["capture"]
        return {**self._encode_failure_capture(capture), "stale": capture.stale,
                "frame_generation": capture.frame_generation,
                "frame_age_ms": round(max(0., time.monotonic() - capture.captured_at_monotonic) * 1000, 1)}


def _contains_rect(outer, inner):
    return all(outer[i] <= inner[i] and inner[i] + inner[i + 2] <= outer[i] + outer[i + 2]
               for i in (0, 1))


class _ObservedStream:
    def __init__(self, runtime, source, control):
        self._runtime = runtime
        self._source = source
        self._control = control
        self._plan = current_plan_name.get()

    def __getattr__(self, name):
        return getattr(self._source, name)

    def capture_stream_frame(self, *args, **kwargs):
        token = current_plan_name.set(self._plan)
        try:
            with self._control.context():
                return self._read_observed(*args, **kwargs)
        finally:
            current_plan_name.reset(token)

    def _read_observed(self, *args, **kwargs):
        scope = current_operation_scope()
        self._control.check_stopped()
        if self._control.paused:
            return None
        epoch = self._control.epoch
        session = self._source if not self._runtime._use_bridge else None
        before = self._runtime._system_binding(session)
        packet = self._source.capture_stream_frame(*args, **kwargs)
        if packet is not None:
            capture = packet["capture"]
            if capture.frame_id is None and packet.get("session_id") is not None:
                capture = replace(capture, frame_id=f"{packet['session_id']}:{packet['generation']}",
                                  frame_generation=packet["generation"],
                                  captured_at_monotonic=packet["arrived_at_monotonic"])
            self._runtime._offer_capture(self._control, capture, session, before)
        if self._control.epoch != epoch:
            return None
        if packet is not None and scope is not None and not capture.stale:
            scope.input_epoch = epoch
        return packet
