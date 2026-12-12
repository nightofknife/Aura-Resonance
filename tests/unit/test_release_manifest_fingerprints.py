"""Release fingerprints only skip the first sync for an exact staged plan."""

import json
import os
import sys

import pytest
import yaml

from packages.aura_core.packaging.core.package_manager import PackageManager
from packages.aura_core.packaging.core.task_loader import TaskLoader
from packages.aura_core.packaging.manifest.fingerprints import FINGERPRINT_FILE
from packages.aura_core.packaging.manifest.generator import ManifestGenerator
from packages.aura_core.packaging.manifest.parser import PlanYamlReads
from scripts.release.assemble_release_plans import collect_plan_files, prepare_release_manifests, stage_plan_tree


@pytest.fixture
def release(tmp_path, monkeypatch):
    source = tmp_path / "source/plans"
    for name in ("aura_base", "resonance_pc"):
        plan = source / name
        (plan / "src/actions").mkdir(parents=True)
        (plan / "__init__.py").touch()
        (plan / "manifest.yaml").write_text(
            f"package: {{name: '@plans/{name}', version: 1.0.0, description: fixture, license: MIT}}\n",
            encoding="utf-8",
        )
        (plan / "src/actions/a.py").write_text(
            "raise RuntimeError('never import')\n@action_info\ndef echo(): pass\n", encoding="utf-8"
        )
    plan = source / "resonance_pc"
    (plan / "tasks").mkdir()
    (plan / "tasks/example.yaml").write_text(
        "run:\n  meta: {role: internal}\n  steps: {step: {action: echo}}\n"
        "dev:\n  meta: {role: developer}\n  steps: {step: {action: echo}}\n", encoding="utf-8"
    )
    plans = tmp_path / "release/plans"
    stage_plan_tree(collect_plan_files(source), plans)
    prepare_release_manifests(plans)
    manager = PackageManager(plans.parent / "packages", plans)
    manager.auto_sync_manifest = True
    manager.manifest_mode = "strict"
    scanned = []
    original = ManifestGenerator.generate

    def record(generator, *args, **kwargs):
        scanned.append(generator.package_path.name)
        return original(generator, *args, **kwargs)

    monkeypatch.setattr(ManifestGenerator, "generate", record)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    return manager, scanned


def test_verified_release_skips_only_initial_sync_and_keeps_registration_and_validation(release, monkeypatch):
    manager, scanned = release
    registered = []
    monkeypatch.setattr(manager, "_register_actions", lambda m: registered.append(m.package.canonical_id))
    reads = PlanYamlReads()
    manager.load_all_packages(reads=reads)
    assert scanned == []
    assert set(registered) == {"plans/aura_base", "plans/resonance_pc"}
    manifest = manager.loaded_packages["plans/resonance_pc"]
    assert [action.name for action in manifest.exports.actions] == ["echo"]
    assert [task.id for task in manifest.exports.tasks] == ["example/run"]
    loader = TaskLoader("resonance_pc", manifest.path, manifest)
    assert set(loader.get_all_task_definitions(reads=reads)) == {"example/run"}
    assert not loader.get_task_load_errors()
    assert reads.reused == 0
    assert reads.accelerated == (3 if hasattr(yaml, "CSafeLoader") else 0)
    manager._auto_sync_manifests()
    assert sorted(scanned) == ["aura_base", "resonance_pc"]


def test_development_load_always_scans_even_if_fingerprints_are_present(release, monkeypatch):
    manager, scanned = release
    monkeypatch.setattr(sys, "frozen", False)
    manager._auto_sync_manifests()
    assert sorted(scanned) == ["aura_base", "resonance_pc"]


@pytest.mark.parametrize(("path", "contents"), [
    ("src/actions/a.py", "@action_info\ndef changed(): pass"),
    ("src/actions/a.py", None),
    ("src/actions/new.py", "x = 1"),
    ("tasks/example.yaml", None),
    ("tasks/another.yaml", "{}"),
    ("manifest.yaml", None),
    ("__init__.py", "# changed"),
])
def test_changed_added_or_deleted_inputs_rescan_only_the_affected_plan(release, path, contents):
    manager, scanned = release
    target = manager.plans_dir / "resonance_pc" / path
    if contents is None:
        target.unlink()
    else:
        target.write_text(contents, encoding="utf-8")
    manager._auto_sync_manifests()
    assert scanned == ["resonance_pc"]


@pytest.mark.parametrize(("path", "old", "new"), [
    ("src/actions/a.py", b"echo", b"send"),
    ("tasks/example.yaml", b"echo", b"send"),
    ("manifest.yaml", b"1.0.0", b"1.0.1"),
])
def test_same_size_and_timestamp_do_not_mask_edits(release, path, old, new):
    manager, scanned = release
    target = manager.plans_dir / "resonance_pc" / path
    before = target.stat()
    original = target.read_bytes()
    assert old in original
    target.write_bytes(original.replace(old, new))
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    manager._auto_sync_manifests()
    assert scanned == ["resonance_pc"]


@pytest.mark.parametrize("problem", ["missing", "invalid", "rules", "path", "pyyaml", "libyaml"])
def test_missing_corrupt_obsolete_or_moved_fingerprint_cannot_skip_sync(release, problem):
    manager, scanned = release
    path = manager.plans_dir / FINGERPRINT_FILE
    index = json.loads(path.read_text(encoding="utf-8"))
    if problem == "missing":
        path.unlink()
    elif problem == "invalid":
        path.write_bytes(b"not json")
    else:
        if problem == "rules":
            index["rules"] = "previous-version"
        elif problem == "pyyaml":
            index["pyyaml"] = "previous-version"
        elif problem == "libyaml":
            index["libyaml"] = not index["libyaml"]
        else:
            index["plans"] = {name.replace("plans/", "other/"): files for name, files in index["plans"].items()}
        path.write_text(json.dumps(index), encoding="utf-8")
    manager._auto_sync_manifests()
    assert sorted(scanned) == ["aura_base", "resonance_pc"]


def test_edit_after_fingerprint_check_uses_the_standard_reader(release):
    manager, scanned = release
    reads = PlanYamlReads()
    manager._auto_sync_manifests(reads)
    reads.finish_sync()
    task = manager.plans_dir / "resonance_pc/tasks/example.yaml"
    task.write_text("new_task: {steps: {}}", encoding="utf-8")
    assert reads.read(task) == {"new_task": {"steps": {}}}
    assert reads.accelerated == 0 and not scanned


@pytest.mark.skipif(not hasattr(yaml, "CSafeLoader"), reason="libyaml is optional")
def test_packaging_does_not_index_non_equivalent_parses(release, monkeypatch):
    from packages.aura_core.packaging.manifest.fingerprints import write_release_fingerprints

    manager, scanned = release
    plans = manager.plans_dir
    load = yaml.load

    def different(source, Loader):
        if Loader is yaml.CSafeLoader:
            return {"wrong": True}
        return load(source, Loader=Loader)

    with monkeypatch.context() as patch:
        patch.setattr(yaml, "load", different)
        write_release_fingerprints(plans, [plans / "aura_base", plans / "resonance_pc"])
    manager._auto_sync_manifests()
    assert sorted(scanned) == ["aura_base", "resonance_pc"]


def test_new_external_package_is_discovered_and_checked(release):
    manager, scanned = release
    external = manager.plans_dir / "external"
    (external / "src").mkdir(parents=True)
    (external / "__init__.py").touch()
    (external / "src/module.py").write_text("value = 1", encoding="utf-8")
    manager._auto_sync_manifests()
    assert scanned == ["external"]
    assert "plans/external" in manager._discover_packages()


def test_root_development_task_is_not_staged_or_fingerprinted(release, tmp_path):
    manager, _ = release
    source = tmp_path / "source/plans"
    folder = source / "resonance_pc/tasks"
    (folder / "probe.yaml").write_text(
        "meta: {role: developer}\nsteps: {step: {action: echo}}\n", encoding="utf-8"
    )
    destination = manager.plans_dir
    stage_plan_tree(collect_plan_files(source), destination)
    prepare_release_manifests(destination)
    assert not (destination / "resonance_pc/tasks/probe.yaml").exists()
    index = json.loads((destination / FINGERPRINT_FILE).read_text(encoding="utf-8"))
    assert "tasks/probe.yaml" not in index["plans"]["plans/resonance_pc"]


@pytest.mark.parametrize(("role", "message"), [
    ("user_task", "Invalid staged tasks"),
    ("developer", "Developer task"),
])
def test_release_rejects_ineligible_tasks_before_writing_fingerprints(release, role, message):
    manager, _ = release
    destination = manager.plans_dir
    (destination / FINGERPRINT_FILE).unlink()
    (destination / "resonance_pc/tasks/invalid.yaml").write_text(
        f"extra:\n  meta: {{role: {role}}}\n  steps: {{step: {{action: echo}}}}\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match=message):
        prepare_release_manifests(destination)
    assert not (destination / FINGERPRINT_FILE).exists()
