import json
from types import SimpleNamespace

import pytest

from packages.aura_core.context.plan import current_plan_name
from packages.aura_core.observability import failure_evidence
from plans.aura_base.src.services import target_runtime_service as runtime


@pytest.fixture
def service(monkeypatch):
    monkeypatch.delenv("AURA_GUI_TARGET_EXE", raising=False)
    monkeypatch.setattr(runtime, "register_diagnostic_provider", lambda *_: None)
    monkeypatch.setattr(failure_evidence, "register_capture_provider", lambda *_: None)
    monkeypatch.setattr(runtime, "update_runtime", lambda *_: None)
    monkeypatch.setattr(runtime, "log_event", lambda *args, **kwargs: None)
    config = {
        "runtime": {
            "provider": "windows",
            "target": {"mode": "hwnd", "hwnd": 11},
            "capture": {
                "backend": "wgc",
                "windows": {"dirty_region": True},
                "candidates": [{"backend": "gdi", "options": {"visible": True}}],
            },
            "input": {"windows": {"enabled": True}},
        },
    }
    token = current_plan_name.set("resonance_pc")
    try:
        yield runtime.TargetRuntimeService(config)
    finally:
        current_plan_name.reset(token)


def test_key_reuses_canonical_serialization_and_invalidates_on_scope_and_config_changes(service, monkeypatch):
    original = runtime.ResolvedRuntimeConfig.to_dict
    serialized = []

    def count(resolved):
        serialized.append(resolved)
        return original(resolved)

    def key():
        resolved = service._resolve_runtime_config()
        actual = service._build_session_key(resolved)
        expected = {"game_scope": current_plan_name.get(), "runtime": original(resolved)}
        assert actual == json.dumps(expected, ensure_ascii=True, sort_keys=True)
        return actual

    monkeypatch.setattr(runtime.ResolvedRuntimeConfig, "to_dict", count)
    first = key()
    assert key() == first
    assert len(serialized) == 1
    service.config["runtime"]["target"]["hwnd"] = 12
    second = key()
    assert first != second
    monkeypatch.setenv("AURA_GUI_TARGET_EXE", r"C:\Fake\测试\client.exe")
    selected = key()
    assert json.loads(selected)["runtime"]["target"]["mode"] == "process"
    monkeypatch.delenv("AURA_GUI_TARGET_EXE")
    assert key() == second
    current_plan_name.set("another_plan")
    assert key() != second
    assert len(serialized) == 5


def test_key_tracks_in_place_edits_even_when_python_compares_values_as_equal(service):
    resolved = service._resolve_runtime_config()
    previous = service._build_session_key(resolved)
    for options, name in (
        (resolved.capture.windows, "dirty_region"),
        (resolved.capture.candidates[0]["options"], "visible"),
        (resolved.input.windows, "enabled"),
    ):
        options[name] = 1
        key = service._build_session_key(resolved)
        assert key != previous
        payload = {"game_scope": current_plan_name.get(), "runtime": resolved.to_dict()}
        assert key == json.dumps(payload, ensure_ascii=True, sort_keys=True)
        previous = key


def test_session_reuse_still_reads_the_current_target_binding(service, monkeypatch):
    created, closed = [], []

    def build(resolved):
        binding = SimpleNamespace(pid=101, hwnd=resolved.target.hwnd)
        target = SimpleNamespace(binding=binding, to_summary=lambda: vars(binding))
        created.append(target)
        return SimpleNamespace(target=target, close=lambda: closed.append(target))

    monkeypatch.setattr(service, "_build_session", build)
    assert service.target_summary() == {"pid": 101, "hwnd": 11}
    created[0].binding.pid = 202
    assert service.target_summary() == {"pid": 202, "hwnd": 11}
    assert len(created) == 1 and not closed
    service.config["runtime"]["target"]["hwnd"] = 12
    assert service.target_summary() == {"pid": 101, "hwnd": 12}
    assert len(created) == 2 and closed == [created[0]]
