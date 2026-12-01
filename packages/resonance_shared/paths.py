"""Portable metadata lookup for Resonance desktop and plan code."""
import os
from pathlib import Path
import sys


def resolve_pc_plan_file(relative: Path, *, description: str) -> Path:
    """Find a PC plan file across configured, workspace and portable roots."""
    relative = Path("plans/resonance_pc") / relative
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
    raise FileNotFoundError(f"找不到{description} {relative}，已搜索：\n{searched}")


def resolve_pc_meta_path(filename: str, *, description: str) -> Path:
    return resolve_pc_plan_file(Path("data/meta") / filename, description=description)
