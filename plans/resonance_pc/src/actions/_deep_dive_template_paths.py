"""Resolve recognition names to their original Deep Dive PNG assets."""
from functools import lru_cache
import json
from pathlib import Path


@lru_cache(maxsize=None)
def _aliases(root: Path) -> dict[str, str]:
    return json.loads((root / "template_aliases.json").read_text(encoding="utf-8"))


def template_path(directory: Path, name: str) -> Path:
    root = directory.parent
    relative = f"{directory.name}/{name}.png"
    return root / _aliases(root).get(relative, relative)
