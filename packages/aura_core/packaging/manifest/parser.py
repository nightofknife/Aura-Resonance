"""Manifest parser and validator."""

from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
from typing import Any, List

import yaml
from packaging.version import Version

from .schema import (
    BuildConfig,
    ConfigurationSpec,
    DependencySpec,
    Exports,
    ExportedAction,
    ExportedService,
    ExportedTask,
    LifecycleHooks,
    PackageInfo,
    PluginManifest,
    ResourceMapping,
    TaskConfiguration,
    TrustInfo,
)


class PlanYamlReads:
    """Hand off unchanged YAML once, from manifest sync to discovery/indexing."""

    def __init__(self):
        self._pending: dict[Path, tuple[bytes, Any]] = {}
        self._verified: dict[Path, str] = {}
        self._verified_task_dirs: set[Path] = set()
        self._release_changed = False
        self._syncing = True
        self.reused = 0
        self.accelerated = 0

    def accept_verified_inputs(self, plan: Path, files: dict[str, str]) -> None:
        self._verified_task_dirs.add((plan / "tasks").resolve())
        self._verified.update({
            (plan / name).resolve(): digest for name, digest in files.items()
            if name.endswith(".yaml")
        })

    @property
    def release_changed(self) -> bool:
        # Unread entries include files deleted between sync and indexing.
        return self._release_changed or bool(self._verified)

    def finish_sync(self) -> None:
        # Discovery and indexing only consume existing snapshots. A release
        # fingerprint hit never needs a second copy of the parsed YAML.
        self._syncing = False

    def read(self, path: Path, contents: bytes | None = None) -> Any:
        # Always re-read external files. A generated manifest or an editor may
        # have changed the contents in between, even with matching timestamps.
        key = path.resolve()
        if contents is None:
            contents = path.read_bytes()
        digest = self._verified.pop(key, None)
        if digest is not None:
            if hashlib.sha256(contents).hexdigest() != digest:
                self._release_changed = True
            elif hasattr(yaml, "CSafeLoader"):
                try:
                    parsed = yaml.load(contents, Loader=yaml.CSafeLoader)
                except (yaml.YAMLError, ValueError, RecursionError, OverflowError):
                    pass
                else:
                    self.accelerated += 1
                    return parsed
            return yaml.safe_load(contents.decode("utf-8"))

        if any(key.is_relative_to(root) for root in self._verified_task_dirs):
            self._release_changed = True  # New task file since the fingerprint check.
        previous = self._pending.pop(key, None)
        if previous is not None and previous[0] == contents:
            self.reused += 1
            return previous[1]

        parsed = yaml.safe_load(contents.decode("utf-8"))
        if self._syncing and len(self._pending) < 128:
            self._pending[key] = (contents, deepcopy(parsed))
        return parsed


def read_plan_yaml(path: Path, reads: PlanYamlReads | None = None, contents: bytes | None = None) -> Any:
    if reads is not None:
        return reads.read(path, contents)
    if contents is None:
        contents = path.read_bytes()
    return yaml.safe_load(contents.decode("utf-8"))


class ManifestParser:
    """Parse and validate ``manifest.yaml`` files."""

    @staticmethod
    def parse(manifest_path: Path, *, reads: PlanYamlReads | None = None) -> PluginManifest:
        data = read_plan_yaml(manifest_path, reads) or {}

        package = PackageInfo(**data["package"])

        dependencies = {}
        for name, spec in data.get("dependencies", {}).items():
            if isinstance(spec, dict):
                if "path" in spec and spec["path"]:
                    spec["path"] = Path(spec["path"])
                dependencies[name] = DependencySpec(name=name, **spec)
            else:
                dependencies[name] = DependencySpec(name=name, version=spec, source="local")

        exports_data = data.get("exports", {})
        exports = Exports(
            services=[ManifestParser._parse_service(item) for item in exports_data.get("services", [])],
            actions=[ManifestParser._parse_action(item) for item in exports_data.get("actions", [])],
            tasks=[ExportedTask(**item) for item in exports_data.get("tasks", [])],
        )

        lifecycle = LifecycleHooks(**data.get("lifecycle", {}))
        configuration = ConfigurationSpec(**data.get("configuration", {}))
        resources = ResourceMapping(**data.get("resources", {}))
        build = BuildConfig(**data.get("build", {}))
        trust = TrustInfo(**data.get("trust", {}))
        task_config_data = data.get("task_paths", ["tasks"])
        task_config = TaskConfiguration(
            task_paths=task_config_data if isinstance(task_config_data, list) else ["tasks"]
        )
        task_config.validate()

        return PluginManifest(
            package=package,
            requires=data.get("requires", {}),
            dependencies=dependencies,
            pypi_dependencies=data.get("pypi-dependencies", {}),
            exports=exports,
            extends=data.get("extends", []),
            overrides=data.get("overrides", []),
            lifecycle=lifecycle,
            configuration=configuration,
            resources=resources,
            build=build,
            trust=trust,
            task_config=task_config,
            metadata=data.get("metadata", {}),
            path=manifest_path.parent,
        )

    @staticmethod
    def _parse_service(item: dict) -> ExportedService:
        payload = dict(item)
        if "source" in payload and ("module" not in payload or "class" not in payload):
            module, class_name = str(payload.pop("source")).split(":", 1)
            payload["module"] = module
            payload["class"] = class_name
        if "visibility" in payload and "public" not in payload:
            payload["public"] = payload.pop("visibility") == "public"
        payload["class_name"] = payload.pop("class", payload.pop("class_name", None))
        return ExportedService(**payload)

    @staticmethod
    def _parse_action(item: dict) -> ExportedAction:
        payload = dict(item)
        if "source" in payload and ("module" not in payload or "function" not in payload):
            module, function_name = str(payload.pop("source")).split(":", 1)
            payload["module"] = module
            payload["function"] = function_name
        if "visibility" in payload and "public" not in payload:
            payload["public"] = payload.pop("visibility") == "public"
        payload["function_name"] = payload.pop("function", payload.pop("function_name", None))
        return ExportedAction(**payload)

    @staticmethod
    def validate(manifest: PluginManifest) -> List[str]:
        errors = []
        if not manifest.package.name:
            errors.append("package.name is required")
        if not manifest.package.version:
            errors.append("package.version is required")

        try:
            Version(manifest.package.version)
        except Exception:
            errors.append(f"Invalid version: {manifest.package.version}")

        for dep_name, dep in manifest.dependencies.items():
            if dep.source == "local" and not dep.path:
                errors.append(f"Dependency {dep_name}: local source requires 'path'")
            if dep.source == "git" and not dep.git_url:
                errors.append(f"Dependency {dep_name}: git source requires 'git_url'")

        for service in manifest.exports.services:
            if not service.module:
                errors.append(f"Service '{service.name}' missing module")
            if not service.class_name:
                errors.append(f"Service '{service.name}' missing class")

        for action in manifest.exports.actions:
            if not action.module:
                errors.append(f"Action '{action.name}' missing module")
            if not action.function_name:
                errors.append(f"Action '{action.name}' missing function")

        return errors
