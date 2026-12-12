# -*- coding: utf-8 -*-
"""Task definition loader with cache, parsing and normalization only."""

from __future__ import annotations

import hashlib
import threading
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

try:
    from cachetools import TTLCache
except ImportError:
    TTLCache = None  # type: ignore

from packages.aura_core.config.loader import get_config_value
from packages.aura_core.observability.logging.core_logger import logger

from .task_validator import TaskDefinitionValidator, TaskValidationError
from ..manifest.parser import PlanYamlReads, read_plan_yaml


@dataclass(frozen=True, slots=True)
class TaskLoadErrorRecord:
    """Structured task file load failure."""

    plan_name: str
    source_file: str
    task_refs: tuple[str, ...]
    error_code: str
    message: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_name": self.plan_name,
            "source_file": self.source_file,
            "task_refs": list(self.task_refs),
            "error_code": self.error_code,
            "message": self.message,
        }


@dataclass(slots=True)
class _TaskSource:
    """Only the catalog copy receives schema defaults and task metadata."""

    version: tuple[int, ...]
    digest: bytes
    raw: Any
    catalog: dict[str, Any] | None = None


class TaskLoader:
    """Load and cache task yaml files for one plan."""

    _global_cache_version = 0
    _version_lock = threading.Lock()

    def __init__(self, plan_name: str, plan_path: Path, manifest: Optional[Any] = None):
        self.plan_name = plan_name

        if manifest and hasattr(manifest, "task_config"):
            self.task_paths = [plan_path / path for path in manifest.task_config.task_paths]
        else:
            self.task_paths = [plan_path / "tasks"]

        self.task_paths = [path for path in self.task_paths if path.is_dir()]
        self.tasks_dir = self.task_paths[0] if self.task_paths else plan_path / "tasks"

        cache_maxsize = int(get_config_value("task_loader.cache_maxsize", 1024))
        cache_ttl = int(get_config_value("task_loader.cache_ttl_sec", 300))
        self._cache_enabled = TTLCache is not None and cache_maxsize > 0 and cache_ttl > 0
        self.cache = TTLCache(maxsize=cache_maxsize, ttl=cache_ttl) if self._cache_enabled else {}
        # Execution reads may run on a worker while the catalog is reloading.
        # TTLCache mutates its LRU even for hits on different files.
        self._cache_lock = threading.RLock()

        with TaskLoader._version_lock:
            self.cache_version = TaskLoader._global_cache_version

        enable_schema_validation = get_config_value("task_loader.enable_schema_validation", True)
        strict_validation = get_config_value("task_loader.strict_validation", False)
        self.task_validator = TaskDefinitionValidator(
            plan_name=self.plan_name,
            enable_schema_validation=enable_schema_validation,
            strict_validation=strict_validation,
        )
        self._task_load_errors: Dict[str, TaskLoadErrorRecord] = {}

    @classmethod
    def invalidate_all_caches(cls):
        with cls._version_lock:
            cls._global_cache_version += 1
            logger.info("Task loader caches invalidated, version=%s", cls._global_cache_version)

    @staticmethod
    def _source_version(path: Path) -> tuple[int, ...]:
        stat = path.stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    def _read_source_locked(self, path: Path, reads: PlanYamlReads | None = None) -> _TaskSource:
        with TaskLoader._version_lock:
            if self.cache_version != TaskLoader._global_cache_version:
                self.cache.clear()
                self.cache_version = TaskLoader._global_cache_version

        try:
            version = self._source_version(path)
            # On Windows an in-place edit can preserve every stat field.
            # Hash the bytes that will actually be parsed, without a second read.
            contents = path.read_bytes()
            digest = hashlib.sha256(contents).digest()
        except OSError:
            self.cache.pop(path, None)
            raise
        entry = self.cache.get(path)
        changed = entry is None or entry.version != version or entry.digest != digest
        if changed:
            self.cache.pop(path, None)
            entry = _TaskSource(version, digest, read_plan_yaml(path, reads, contents))
        # Never retain or execute a parse overlapping an editor's write.
        if self._source_version(path) != version:
            raise OSError(f"Task file changed while loading: {path}")
        if changed and self._cache_enabled:
            self.cache[path] = entry
        return entry

    def load_for_execution(self, path: Path, task_key: str | None = None) -> Any:
        """Return a private YAML snapshot. The orchestrator supplies a resolved path."""
        with self._cache_lock:
            raw = self._read_source_locked(path).raw
        # A battle batch can invoke one task from a large multi-task file many
        # times. Only copy that task, keeping the original missing-key behavior.
        if task_key and isinstance(raw, dict) and task_key in raw:
            return {task_key: deepcopy(raw[task_key])}
        return deepcopy(raw)

    @staticmethod
    def _format_raw_data_preview(raw_data: Any, *, max_chars: int = 4000) -> str:
        if raw_data is None:
            return "<none>"
        try:
            dumped = yaml.safe_dump(
                raw_data,
                allow_unicode=True,
                sort_keys=False,
                default_flow_style=False,
            )
        except Exception as exc:  # noqa: BLE001
            return f"<failed to serialize raw_data: {exc}>"
        dumped = dumped.strip()
        if len(dumped) > max_chars:
            return dumped[:max_chars] + "\n...<truncated>"
        return dumped

    def _load_and_parse_file(self, file_path: Path, reads: PlanYamlReads | None = None) -> Dict[str, Any]:
        with self._cache_lock:
            try:
                # Catalog metadata belongs to the logical task name. A file
                # alias must not inherit the source path or ref of its target.
                entry = self._read_source_locked(file_path.absolute(), reads)
                if entry.catalog is not None:
                    return entry.catalog
                data = entry.raw
                result = deepcopy(data) if isinstance(data, dict) else {}
                self.task_validator.validate_file(result, file_path)

                for task_def in result.values():
                    if isinstance(task_def, dict):
                        task_def.setdefault("execution_mode", "sync")

                entry.catalog = result
                self._clear_file_error(file_path)
                return result
            except (FileNotFoundError, IsADirectoryError):
                self._clear_file_error(file_path)
                return {}
            except yaml.YAMLError as exc:
                error = self._make_error_record(
                    file_path=file_path,
                    error_code="yaml_parse_failed",
                    message=f"Failed to parse YAML file '{file_path.name}': {exc}",
                    raw_data=None,
                )
                self._record_file_error(file_path, error)
                logger.error("Failed to parse task file '%s': %s", file_path, exc)
                return {}
            except TaskValidationError as exc:
                raw_data = locals().get("result", None) or locals().get("data", None)
                error = self._make_error_record(
                    file_path=file_path,
                    error_code=exc.code,
                    message=str(exc),
                    raw_data=raw_data,
                )
                self._record_file_error(file_path, error)
                logger.error(
                    "Task file validation failed '%s' [code=%s]: %s",
                    file_path,
                    exc.code,
                    exc,
                )
                logger.error(
                    "Task file validation raw_data preview '%s':\n%s",
                    file_path,
                    self._format_raw_data_preview(raw_data),
                )
                return {}
            except Exception as exc:
                error = self._make_error_record(
                    file_path=file_path,
                    error_code="task_load_failed",
                    message=f"Failed to load task file '{file_path.name}': {exc}",
                    raw_data=locals().get("result", None) or locals().get("data", None),
                )
                self._record_file_error(file_path, error)
                logger.error("Failed to load task file '%s': %s", file_path, exc)
                return {}

    def _record_file_error(self, file_path: Path, error: TaskLoadErrorRecord) -> None:
        relative_path = self._to_relative_source_file(file_path)
        self._task_load_errors[relative_path] = error

    def _clear_file_error(self, file_path: Path) -> None:
        relative_path = self._to_relative_source_file(file_path)
        self._task_load_errors.pop(relative_path, None)

    def _to_relative_source_file(self, file_path: Path) -> str:
        resolved = file_path.resolve()
        for task_dir in self.task_paths:
            try:
                return resolved.relative_to(task_dir.resolve()).as_posix()
            except Exception:
                continue
        return file_path.name

    def _infer_task_refs_from_data(self, file_path: Path, raw_data: Any) -> List[str]:
        relative_path = self._to_relative_source_file(file_path)
        base_ref = f"tasks:{relative_path.replace('/', ':')}"
        refs: List[str] = []

        if isinstance(raw_data, dict):
            if isinstance(raw_data.get("steps"), dict):
                refs.append(base_ref)
            for task_name, task_def in raw_data.items():
                if isinstance(task_def, dict) and isinstance(task_def.get("steps"), dict):
                    refs.append(f"{base_ref}:{task_name}")
        return sorted(set(refs))

    def _make_error_record(
        self,
        *,
        file_path: Path,
        error_code: str,
        message: str,
        raw_data: Any,
    ) -> TaskLoadErrorRecord:
        return TaskLoadErrorRecord(
            plan_name=self.plan_name,
            source_file=self._to_relative_source_file(file_path),
            task_refs=tuple(self._infer_task_refs_from_data(file_path, raw_data)),
            error_code=error_code,
            message=message,
        )

    def get_task_load_errors(self) -> List[Dict[str, Any]]:
        return [record.to_dict() for _, record in sorted(self._task_load_errors.items())]

    def find_task_load_error(self, task_name_in_plan: str) -> Optional[Dict[str, Any]]:
        parts = [part for part in str(task_name_in_plan or "").split("/") if part]
        if not parts:
            return None

        candidate_files = set()
        direct_file = "/".join(parts) + ".yaml"
        candidate_files.add(direct_file)

        file_path_parts = parts[:-1] if len(parts) > 1 else parts
        candidate_files.add("/".join(file_path_parts) + ".yaml")

        for candidate in candidate_files:
            record = self._task_load_errors.get(candidate)
            if record is not None:
                return record.to_dict()
        return None

    def get_task_data(self, task_name_in_plan: str) -> Optional[Dict[str, Any]]:
        """Resolve explicit file/key paths; file-only refs require a root task file."""
        parts = [part for part in str(task_name_in_plan).split("/") if part]
        if not parts or any(part in {".", ".."} for part in parts):
            return None
        for task_dir in self.task_paths:
            if len(parts) > 1:
                keyed_path = task_dir.joinpath(*parts[:-1]).with_suffix(".yaml")
                if keyed_path.is_file():
                    task_data = self._load_and_parse_file(keyed_path).get(parts[-1])
                    if isinstance(task_data, dict) and "steps" in task_data:
                        return self._normalize_task_concurrency(task_data)
            root_path = task_dir.joinpath(*parts).with_suffix(".yaml")
            if root_path.is_file():
                task_data = self._load_and_parse_file(root_path)
                if isinstance(task_data, dict) and isinstance(task_data.get("steps"), (list, dict)):
                    return self._normalize_task_concurrency(task_data)
        logger.warning("Task definition not found in plan '%s': '%s'", self.plan_name, task_name_in_plan)
        return None

    def _iter_task_definitions(self, task_file_data: Dict[str, Any], file_path: Path):
        return self.task_validator._iter_task_definitions(task_file_data, file_path)

    def _validate_removed_step_fields(self, task_file_data: Dict[str, Any], file_path: Path) -> None:
        self.task_validator._validate_removed_step_fields(task_file_data, file_path)

    def _validate_depends_on_syntax(
        self,
        spec: Any,
        *,
        file_path: Path,
        task_name: str,
        step_id: str,
        field_path: str,
    ) -> None:
        self.task_validator._validate_depends_on_syntax(
            spec,
            file_path=file_path,
            task_name=task_name,
            step_id=step_id,
            field_path=field_path,
        )

    def _normalize_task_concurrency(self, task_data: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(task_data, dict):
            return task_data

        meta = task_data.get("meta", {})
        if not isinstance(meta, dict):
            return task_data

        meta["__normalized_concurrency__"] = self._normalize_concurrency(meta.get("concurrency"))
        return task_data

    def _normalize_concurrency(self, concurrency: Any) -> Dict[str, Any]:
        if concurrency is None:
            return {
                "mode": "exclusive",
                "resources": [],
                "mutex_group": None,
                "max_instances": None,
            }

        if isinstance(concurrency, str):
            return {
                "mode": concurrency,
                "resources": [],
                "mutex_group": None,
                "max_instances": None,
            }

        if isinstance(concurrency, dict):
            mode = concurrency.get("mode")
            resources = concurrency.get("resources", [])
            mutex_group = concurrency.get("mutex_group")
            max_instances = concurrency.get("max_instances")

            if not mode and (resources or mutex_group):
                mode = "shared"
            if not mode:
                mode = "shared"

            return {
                "mode": mode,
                "resources": resources if isinstance(resources, list) else [resources] if resources else [],
                "mutex_group": mutex_group,
                "max_instances": max_instances,
            }

        logger.warning("Unknown concurrency spec '%s', fallback to exclusive", concurrency)
        return self._normalize_concurrency(None)

    def get_all_task_definitions(self, *, reads: PlanYamlReads | None = None) -> Dict[str, Any]:
        all_definitions: Dict[str, Any] = {}
        self._task_load_errors.clear()

        for task_dir in self.task_paths:
            if not task_dir.is_dir():
                continue

            for task_file_path in task_dir.rglob("*.yaml"):
                all_tasks_in_file = self._load_and_parse_file(task_file_path, reads)
                relative_path = task_file_path.relative_to(task_dir).with_suffix("").as_posix()
                canonical_file_ref = f"tasks:{relative_path.replace('/', ':')}.yaml"

                if isinstance(all_tasks_in_file, dict) and isinstance(all_tasks_in_file.get("steps"), (list, dict)):
                    all_tasks_in_file.setdefault("__task_source_file__", f"{relative_path}.yaml")
                    all_tasks_in_file.setdefault("__task_ref__", canonical_file_ref)
                    all_definitions[relative_path] = all_tasks_in_file
                    continue

                for task_key, task_definition in all_tasks_in_file.items():
                    if isinstance(task_definition, dict) and "steps" in task_definition:
                        task_definition.setdefault("__task_source_file__", f"{relative_path}.yaml")
                        task_definition.setdefault(
                            "__task_ref__",
                            f"{canonical_file_ref}:{task_key}",
                        )
                        task_id = f"{relative_path}/{task_key}"
                        all_definitions[task_id] = task_definition

        return all_definitions

    def reload_task_file(self, file_path: Path) -> None:
        with self._cache_lock:
            self.cache.pop(file_path.absolute(), None)
            self.cache.pop(file_path.resolve(), None)
            self._load_and_parse_file(file_path)
        logger.info("[TaskLoader] reloaded task file: %s", file_path.name)
