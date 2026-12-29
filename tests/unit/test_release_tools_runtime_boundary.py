"""Release metadata and smoke commands describe the supported PC runtime."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.release import validate_release, write_build_info
from scripts.release.release_contract import load_contract, parse_hashed_lock


ROOT = Path(__file__).resolve().parents[2]


def test_build_information_uses_only_current_asset_fingerprints(tmp_path, monkeypatch):
    lock = tmp_path / "runtime.lock"
    lock.write_text("numpy==2.0.0 --hash=sha256:" + "a" * 64 + "\n", encoding="utf-8")
    ocr = tmp_path / "ocr"
    ocr.mkdir()
    (ocr / "model.onnx").write_bytes(b"fixture model")
    monkeypatch.setattr(write_build_info, "_installed_version", lambda name: "fixture")
    information = write_build_info.build_information(
        profile="cpu", label="v1.2.3", source_commit="a" * 40, source_dirty=False,
        contract_path=ROOT / "packaging/release-contract.json", lock_path=lock, ocr_root=ocr,
    )
    assert information["ocr_fingerprint"]
    assert information["dependencies"] == {"numpy": "2.0.0"}
    assert "mumu_lock_sha256" not in information
    path = write_build_info.write_information(tmp_path / "release", information)
    assert json.loads(path.read_text("utf-8")) == information


def test_stable_cpu_requires_exact_copy_of_wpf_launcher_for_old_updaters(tmp_path):
    contract = load_contract()
    alias = tmp_path / "runtime/AuraResonanceRuntime.exe"
    alias.parent.mkdir()
    (tmp_path / "AuraResonanceGui.exe").write_bytes(b"wpf")
    for content in (None, b"old runtime"):
        if content is not None:
            alias.write_bytes(content)
        with pytest.raises(ValueError, match="identical WPF launcher"):
            validate_release.validate_launcher_alias(tmp_path, profile="cpu", label="v1.13.0", contract=contract)
    alias.write_bytes(b"wpf")
    validate_release.validate_launcher_alias(tmp_path, profile="cpu", label="v1.13.0", contract=contract)


@pytest.mark.parametrize("profile,label", [("cpu", "v1.13.0-E.1"), ("cpu", "local"), ("gpu", "v1.13.0")])
def test_other_builds_exclude_legacy_launcher_path(tmp_path, profile, label):
    contract = load_contract()
    validate_release.validate_launcher_alias(tmp_path, profile=profile, label=label, contract=contract)
    alias = tmp_path / "runtime/AuraResonanceRuntime.exe"
    alias.parent.mkdir()
    alias.write_bytes(b"legacy")
    with pytest.raises(ValueError, match="forbidden path"):
        validate_release.validate_launcher_alias(tmp_path, profile=profile, label=label, contract=contract)


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-8", "cp936"])
def test_smoke_reads_chinese_output_in_utf8_or_the_windows_code_page(tmp_path, monkeypatch, encoding):
    output = '[{"title":"办理入住"}]'
    monkeypatch.setattr(validate_release.locale, "getencoding", lambda: "cp936")
    def run(args, **kwargs):
        assert not kwargs.get("text")
        return validate_release.subprocess.CompletedProcess(args, 0, output.encode(encoding), b"")
    monkeypatch.setattr(validate_release.subprocess, "run", run)
    assert validate_release._run_checked(["probe"], cwd=tmp_path, env={}) == output


def test_frozen_cli_entry_prints_utf8_json_on_a_western_windows_pipe(tmp_path):
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="cp1252", AURA_LOG_ROOT=str(tmp_path / "logs"))
    proc = subprocess.run(
        [sys.executable, "-B", "packaging/pyinstaller/aura_cli_entry.py", "tasks", "resonance_pc"],
        cwd=ROOT, env=env, capture_output=True, timeout=90, check=True,
    )
    tasks = json.loads(proc.stdout.decode("utf-8"))
    assert any(row.get("title") == "冬之塔" for row in tasks)


def test_release_smoke_queries_pc_without_executing_game_operations(tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr(validate_release, "_resolve_powershell_executable", lambda: "pwsh")
    def invoke(command, **kwargs):
        commands.append(command)
        if "tasks" in command:
            return '[{"game_name": "resonance_pc", "task_ref": "tasks:bstower_pc.yaml:bstower_pc"}]'
        return '[{"game_name": "resonance_pc"}]' if "games" in command else "ok"
    monkeypatch.setattr(validate_release, "_run_checked", invoke)
    alias = tmp_path / "release/runtime/AuraResonanceRuntime.exe"
    alias.parent.mkdir(parents=True)
    alias.touch()
    validate_release.run_runtime_smoke(tmp_path / "release")
    task_queries = [command for command in commands if "tasks" in command]
    assert len(task_queries) == 1
    assert task_queries[0][-1] == "resonance_pc"
    assert [str((tmp_path / "release/AuraResonanceGui.exe").resolve()), "--runtime-self-check"] in commands
    assert [str(alias.resolve()), "--self-check"] in commands
    assert all("run" not in command for command in commands)
    assert not any("aura_benchmark" in command or "resonance" in command for command in commands)


def test_release_locks_drop_retired_video_decoder_consistently():
    cpu = parse_hashed_lock(ROOT / "requirements/release-cpu.lock.txt")
    gpu = parse_hashed_lock(ROOT / "requirements/release-gpu.lock.txt")
    assert "av" not in cpu
    assert "av" not in gpu
    cpu.pop("onnxruntime")
    gpu.pop("onnxruntime-gpu")
    assert cpu == gpu
