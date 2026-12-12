"""Summarize the first desktop launch in each Aura session log without keeping business logs in memory."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Iterable


_TIMING = re.compile(r"\[Startup\] phase=([a-z_]+) elapsed_ms=(\d{1,10}(?:\.\d+)?)\b")
_MILESTONE = re.compile(r"""['"]([a-z_]+)['"]:\s*(\d{1,10})\b""")
_UI_KEYS = (
    "window_created", "first_render", "host_connected", "hotkeys_finished",
    "workflow_config", "freight_ready", "battle_ready", "workflow_editable",
    "editors_finished", "runtime_finished",
)
_FAILED = {"workflow_failed", "freight_failed", "battle_failed", "hotkeys_failed"}
_PHASES = (
    "worker_spawn", "manifest_sync", "manifest_discovery", "package_registration", "task_catalog",
    "runtime_created", "worker_catalog", "services_preloaded", "scheduler_ready", "target", "desktop_runtime",
)


def _read_launch(path: Path) -> tuple[str, dict[str, int], dict[str, float]]:
    durations = {}
    ui = {}
    ready = False
    with path.open(encoding="utf-8-sig", errors="replace") as source:
        for line in source:
            if "[Startup]" not in line:
                continue
            if "[Startup] phase=wpf milestones_ms=" in line:
                ui = {key: int(value) for key, value in _MILESTONE.findall(line)
                      if key in _UI_KEYS or key in _FAILED or key == "process_init"}
                if _FAILED.intersection(ui):
                    return "failed", {}, {}
                if ready:
                    break
            if match := _TIMING.search(line):
                phase, value = match.groups()
                if phase in _PHASES:
                    durations.setdefault(phase, float(value))
                if phase == "desktop_runtime" and not ready:
                    if "ready=False" in line:
                        # An explicit retry in the same session is a separate operation.
                        return "failed", {}, {}
                    if "ready=True" in line:
                        ready = True
                        if ui:
                            break
    if not ready or not {"first_render", "workflow_editable", "runtime_finished"}.issubset(ui):
        return "incomplete", {}, {}
    ui["editable_and_ready"] = max(ui["workflow_editable"], ui["runtime_finished"])
    return "complete", ui, durations


def summarize_startups(paths: Iterable[Path]) -> dict:
    counts = {"complete": 0, "failed": 0, "incomplete": 0}
    milestones = defaultdict(list)
    process = defaultdict(list)
    phases = defaultdict(list)
    for path in paths:
        status, ui, durations = _read_launch(path)
        counts[status] += 1
        offset = ui.pop("process_init", None)
        for key, value in ui.items():
            milestones[key].append(value)
            if offset is not None:
                process[key].append(offset + value)
        for key, value in durations.items():
            phases[key].append(value)

    def stats(series, keys):
        return {
            key: {"n": len(series[key]), "median_ms": round(median(series[key]), 2)}
            for key in keys if series[key]
        }

    keys = (*_UI_KEYS, "editable_and_ready")
    return {"sessions": counts, "process": stats(process, keys), "wpf": stats(milestones, keys),
            "phases": stats(phases, _PHASES)}


def format_startup_report(report: dict) -> str:
    lines = ["Desktop startup   " + "   ".join(f"{key}={value}" for key, value in report["sessions"].items())]
    for section, label in (("process", "From WPF process creation"), ("wpf", "From App.OnStartup"),
                           ("phases", "Overlapping phase durations")):
        if report[section]:
            lines.append(f"{label:<30}  median (ms)     n")
            for name, stats in report[section].items():
                lines.append(f"  {name:<28}  {stats['median_ms']:11.2f}  {stats['n']:4d}")
    return "\n".join(lines)
