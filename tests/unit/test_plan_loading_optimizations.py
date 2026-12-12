"""Offline coverage for one-pass scans and YAML reuse across the loading pipeline."""

import ast
import asyncio
import sys
import threading
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from packages.aura_core.packaging.core import task_loader
from packages.aura_core.packaging.core.plan_manager import PlanManager
from packages.aura_core.packaging.core.plan_registry import PlanRegistry
from packages.aura_core.packaging.core.task_loader import TaskLoader
from packages.aura_core.packaging.manifest.fingerprints import write_release_fingerprints
from packages.aura_core.packaging.manifest.generator import ManifestGenerator
from packages.aura_core.packaging.manifest.parser import PlanYamlReads
from packages.aura_core.packaging.manifest.scanner import ExportScanner, ManifestScanError
from packages.aura_core.scheduler.orchestrator import Orchestrator


TASKS = """first:
  meta: {title: Example, role: internal}
  steps:
    echo: {action: example.echo, params: {items: [1, 2]}}
second:
  meta: {title: Another, role: internal}
  steps:
    echo: {action: example.echo}
"""


def write(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")
    return path


@pytest.fixture
def plan(tmp_path):
    plan = tmp_path / "plans/example"
    write(plan / "tasks/batch.yaml", TASKS)
    return plan


def services():
    return {"event_bus": object(), "state_store": object(), "config": {}}


def test_scanner_parses_each_source_once_and_preserves_declaration_order(plan, monkeypatch):
    src = plan / "src"
    write(src / "services/clock.py", '@service_info\nclass WallClockService:\n    """Clock."""')
    write(src / "actions/z.py", "@action_info\ndef last(): pass")
    write(src / "actions/a.py", """@api.action_info("first", timeout=20)
@requires_services("core/clock")
async def run(context, clock, count, items=[1]):
    '''Run.
    Extra description.'''
@action_info
def another(): pass
""")
    write(src / "helper.py", "x = 42")
    write(src / "__init__.py", "raise RuntimeError()")
    parsed = []
    original = ast.parse

    def track(source, filename="<unknown>", *args, **kwargs):
        if Path(filename).is_relative_to(src):
            parsed.append(Path(filename).relative_to(src).as_posix())
        return original(source, filename, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", track)
    scanner = ExportScanner(plan, {})
    actions = scanner.scan_actions()
    assert [item["name"] for item in actions] == ["first", "another", "last"]
    assert actions[0]["description"] == "Run."
    assert actions[0]["parameters"] == [
        {"name": "count", "type": "Any", "required": True, "default": None},
        {"name": "items", "type": "Any", "required": False, "default": [1]},
    ]
    assert scanner.scan_services()[0]["name"] == "wall_clock"
    actions[0]["parameters"][1]["default"].append(2)
    assert scanner.scan_actions()[0]["parameters"][1]["default"] == [1]
    assert parsed == ["actions/a.py", "actions/z.py", "helper.py", "services/clock.py"]
    write(src / "actions/z.py", "@action_info\ndef updated(): pass")
    assert ManifestGenerator(plan).generate()["exports"]["actions"][-1]["name"] == "updated"


@pytest.mark.parametrize(("path", "source", "error"), [
    ("helper.py", "from plans.other import value", "relative imports"),
    ("actions/a.py", "def outer():\n    @action_info\n    def run(): pass", "Nested decorated"),
    ("actions/a.py", "@action_info\nclass Invalid: pass", "top-level function"),
    ("actions/a.py", "@service_info\nclass Invalid: pass", "under src/services"),
    ("services/s.py", "@service_info('x')\nclass A: pass\n@service_info('x')\nclass B: pass", "Duplicate service"),
    ("services/s.py", "@service_info(deps={'x': 'other/x'})\nclass A: pass", "not declared"),
])
def test_scanner_keeps_validation_for_the_entire_source_tree(plan, path, source, error):
    write(plan / "src" / path, source)
    with pytest.raises(ManifestScanError, match=error):
        ExportScanner(plan, {}).scan_services()


def test_service_scan_does_not_evaluate_unrelated_action_metadata(plan):
    write(plan / "src/actions/a.py", "@action_info(name=dynamic())\ndef run(): pass")
    scanner = ExportScanner(plan, {})
    assert scanner.scan_services() == []
    with pytest.raises(ManifestScanError, match="literal"):
        scanner.scan_actions()


def test_registry_reuses_unchanged_yaml_once_per_load_and_keeps_files_separate(plan, monkeypatch):
    write(plan / "tasks/nested/other.yaml", TASKS)
    write(plan / "config.yaml", "example_setting: 123")
    generator = ManifestGenerator(plan)
    generator.save(generator.generate())
    manager = PlanManager(str(plan.parents[1]), asyncio.Event(), services, orchestrator_factory=Orchestrator)
    manager.package_manager.auto_sync_manifest = True
    manager.package_manager.manifest_mode = "strict"
    configs = {}
    state = SimpleNamespace(clear_plan_runtime_data=lambda: None, all_tasks_definitions={}, task_load_errors={})
    registry = PlanRegistry(SimpleNamespace(
        plan_manager=manager, state=state, fallback_lock=threading.RLock(),
        config_service=SimpleNamespace(register_plan_config=configs.__setitem__),
    ))
    loaded = Counter()
    original = yaml.safe_load

    def track(source):
        data = original(source)
        if isinstance(data, dict):
            loaded.update(set(data) & {"first", "example_setting", "exports"})
        return data

    monkeypatch.setattr(yaml, "safe_load", track)
    registry.load_all()
    assert not state.task_load_errors
    assert loaded == {"first": 2, "example_setting": 1, "exports": 1}
    assert configs == {"example": {"example_setting": 123}}
    for stem in ("batch", "nested/other"):
        item = state.all_tasks_definitions[f"example/{stem}/first"]
        assert item["__task_ref__"] == f"tasks:{stem.replace('/', ':')}.yaml:first"
    write(plan / "tasks/batch.yaml", TASKS.replace("Example", "Updated"))
    registry.load_all()
    assert state.all_tasks_definitions["example/batch/first"]["meta"]["title"] == "Updated"
    assert state.all_tasks_definitions["example/nested/other/first"]["meta"]["title"] == "Example"


@pytest.mark.parametrize("edit", ["replace", "add", "delete", "unchanged"])
def test_release_edits_during_registration_resynchronize_before_dispatch(plan, monkeypatch, edit):
    generator = ManifestGenerator(plan)
    generator.save(generator.generate())
    write_release_fingerprints(plan.parent, [plan])
    manager = PlanManager(str(plan.parents[1]), asyncio.Event(), services, orchestrator_factory=Orchestrator)
    manager.package_manager.auto_sync_manifest = True
    manager.package_manager.manifest_mode = "strict"
    state = SimpleNamespace(clear_plan_runtime_data=lambda: None, all_tasks_definitions={}, task_load_errors={})
    registry = PlanRegistry(SimpleNamespace(
        plan_manager=manager, state=state, fallback_lock=threading.RLock(), config_service=SimpleNamespace(),
    ))
    original = manager.initialize
    attempts = []

    def load(**kwargs):
        original(**kwargs)
        attempts.append(1)
        if len(attempts) == 1:
            source = plan / "tasks/batch.yaml"
            if edit == "delete":
                source.unlink()
            elif edit == "add":
                write(plan / "tasks/extra.yaml", TASKS)
            elif edit == "replace":
                write(source, TASKS.replace("first:", "third:"))

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(manager, "initialize", load)
    registry.load_all()
    exports = manager.plans["example"].loaded_package.exports.tasks
    assert len(attempts) == (1 if edit == "unchanged" else 2)
    assert {"example/" + task.id for task in exports} == set(state.all_tasks_definitions)
    assert not state.task_load_errors


def test_yaml_handoff_checks_contents_and_isolates_mutable_values(plan):
    reads = PlanYamlReads()
    path = plan / "tasks/batch.yaml"
    reads.read(path)["first"]["meta"].clear()
    assert reads.read(path)["first"]["meta"]["title"] == "Example"
    assert reads.reused == 1
    reads.read(path)
    write(path, TASKS.replace("Example", "Updated"))
    assert reads.read(path)["first"]["meta"]["title"] == "Updated"
    assert reads.reused == 1


def test_catalog_and_concurrent_execution_share_only_the_pristine_parse(plan, monkeypatch):
    orchestrator = Orchestrator(str(plan.parents[1]), "example", asyncio.Event(), runtime_services=services())
    loader = orchestrator.task_loader
    original = task_loader.read_plan_yaml
    threads = []

    def track(*args):
        threads.append(threading.get_ident())
        return original(*args)

    monkeypatch.setattr(task_loader, "read_plan_yaml", track)
    catalog = loader.get_all_task_definitions()
    task = loader.get_task_data("batch/first")
    assert task is catalog["batch/first"]
    assert task["execution_mode"] == "sync"
    assert "__normalized_concurrency__" in task["meta"]
    task["steps"]["echo"]["params"]["items"].append(3)

    async def run():
        load = orchestrator._load_task_file
        expected = yaml.safe_load(TASKS)
        selected = await load("tasks/batch.yaml", "first")
        assert selected == {"first": expected["first"]}
        assert await load("tasks/batch", "missing") == expected
        assert threads == [threading.get_ident()]
        TaskLoader.invalidate_all_caches()
        snapshots = await asyncio.gather(*(load("tasks/batch.yaml") for _ in range(4)))
        assert len(threads) == 2 and threads[-1] != threading.get_ident()
        snapshots[0]["first"]["meta"].clear()
        assert snapshots[1] == await load("tasks/batch.yaml") == expected
        with pytest.raises(ValueError, match="Invalid task file path"):
            await load("../example-other/tasks/batch.yaml")

    asyncio.run(run())


def test_reload_file_version_failure_and_recovery(plan, monkeypatch):
    loader = TaskLoader("example", plan)
    path = (plan / "tasks/batch.yaml").resolve()
    assert loader.load_for_execution(path)["first"]["meta"]["title"] == "Example"
    # Equal-length edits can preserve every timestamp on Windows and network drives.
    with monkeypatch.context() as patch:
        version = TaskLoader._source_version(path)
        patch.setattr(loader, "_source_version", lambda _: version)
        write(path, TASKS.replace("Example", "Updated"))
        assert loader.load_for_execution(path)["first"]["meta"]["title"] == "Updated"
        assert loader.get_task_data("batch/first")["meta"]["title"] == "Updated"
        write(path, TASKS.replace("Example", "Another"))
        loader.reload_task_file(path)
        assert loader.load_for_execution(path)["first"]["meta"]["title"] == "Another"
    write(path, "broken: [")
    with pytest.raises(yaml.YAMLError):
        loader.load_for_execution(path)
    assert loader.get_task_data("batch/first") is None
    assert loader.find_task_load_error("batch/first")["error_code"] == "yaml_parse_failed"
    write(path, TASKS)
    assert loader.get_task_data("batch/first")["meta"]["title"] == "Example"
    assert loader.get_task_load_errors() == []
    path.unlink()
    with pytest.raises(FileNotFoundError):
        loader.load_for_execution(path)


def test_disabled_cache_preserves_execution_isolation(plan, monkeypatch):
    monkeypatch.setattr(task_loader, "TTLCache", None)
    loader = TaskLoader("example", plan)
    path = (plan / "tasks/batch.yaml").resolve()
    loader.get_all_task_definitions()
    assert loader.load_for_execution(path) == yaml.safe_load(TASKS)
    assert not loader.cache


def test_task_alias_has_independent_catalog_metadata(plan, monkeypatch):
    original = plan / "tasks/batch.yaml"
    alias = plan / "tasks/alias.yaml"
    write(alias, TASKS)
    resolve = Path.resolve
    # Model a file symlink without requiring a Windows symlink privilege.
    monkeypatch.setattr(Path, "resolve", lambda p, *a, **kw: resolve(original if p == alias else p, *a, **kw))
    catalog = TaskLoader("example", plan).get_all_task_definitions()
    for name in ("batch", "alias"):
        task = catalog[f"{name}/first"]
        assert task["__task_ref__"] == f"tasks:{name}.yaml:first"
        assert task["__task_source_file__"] == f"{name}.yaml"
