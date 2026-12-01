from __future__ import annotations

import os
from pathlib import Path
import sys


def resolve_application_root() -> Path:
    """Resolve the portable Aura installation/workspace root."""
    configured = str(os.environ.get("AURA_BASE_PATH") or "").strip()
    if configured:
        return Path(configured).resolve()

    if getattr(sys, "frozen", False):
        executable_dir = Path(sys.executable).resolve().parent
        for candidate in (executable_dir, executable_dir.parent):
            if (candidate / "config.yaml").is_file() or (candidate / "plans").is_dir():
                return candidate.resolve()
        return executable_dir

    return Path(__file__).resolve().parents[2]


def resolve_pc_meta_path(filename: str, *, description: str) -> Path:
    """Find a PC metadata file across configured, workspace and portable roots."""
    relative = Path("plans/resonance_pc/data/meta") / filename
    configured = str(os.environ.get("AURA_BASE_PATH") or "").strip()
    roots = [Path(configured)] if configured else []
    roots.extend((
        Path.cwd(),
        Path(__file__).resolve().parents[2],
        Path(sys.executable).resolve().parent.parent,
    ))
    candidates = dict.fromkeys((root / relative).resolve() for root in roots)
    for path in candidates:
        if path.is_file():
            return path
    searched = "\n".join(str(path) for path in candidates)
    raise FileNotFoundError(f"找不到{description} {filename}，已搜索：\n{searched}")
