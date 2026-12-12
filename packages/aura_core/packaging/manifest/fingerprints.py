"""Content checks for manifests generated from filtered, staged release plans."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterable

import yaml


FINGERPRINT_FILE = "manifest-inputs.json"
# Bump when scanner, generator or release-filter rules change the exports.
_RULES_VERSION = "manifest-inputs-v3"


def _input_hashes(plan: Path) -> dict[str, str]:
    """Only standard task roots are eligible. Models and runtime data are unrelated."""
    files = [
        plan / "manifest.yaml",
        *plan.glob("*.py"),
        *(plan / "src").rglob("*.py"),
        *(plan / "tasks").rglob("*.yaml"),
        *(plan / "tasks").rglob("*.yml"),
    ]
    return {
        path.relative_to(plan).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in files
    }


def _same_yaml_values(plan: Path, files: dict[str, str]) -> bool:
    """Gate the optional C parser on equivalence for these exact release bytes."""
    if not hasattr(yaml, "CSafeLoader"):
        return True
    for name, digest in files.items():
        if not name.endswith((".yaml", ".yml")):
            continue
        contents = (plan / name).read_bytes()
        if hashlib.sha256(contents).hexdigest() != digest:
            return False
        try:
            standard = yaml.safe_load(contents.decode("utf-8"))
            accelerated = yaml.load(contents, Loader=yaml.CSafeLoader)
            # Include scalar types, aliases and mapping order in the comparison.
            if yaml.safe_dump(standard, sort_keys=False) != yaml.safe_dump(accelerated, sort_keys=False):
                return False
        except (yaml.YAMLError, ValueError, RecursionError, OverflowError):
            return False
    return True


def write_release_fingerprints(plans_dir: Path, plans: Iterable[Path]) -> None:
    """Called by the release assembler after the staged manifests have been verified."""
    verified = {}
    for plan in plans:
        files = _input_hashes(plan)
        if _same_yaml_values(plan, files):
            verified[plan.relative_to(plans_dir.parent).as_posix()] = files
    payload = {
        "rules": _RULES_VERSION,
        "pyyaml": yaml.__version__,
        "libyaml": hasattr(yaml, "CSafeLoader"),
        "plans": verified,
    }
    (plans_dir / FINGERPRINT_FILE).write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )


def read_release_fingerprints(plans_dir: Path) -> dict[str, dict[str, str]]:
    """A missing or invalid optional index always falls back to a normal scan."""
    try:
        payload = json.loads((plans_dir / FINGERPRINT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if (not isinstance(payload, dict) or payload.get("rules") != _RULES_VERSION
            or payload.get("pyyaml") != yaml.__version__
            or payload.get("libyaml") is not hasattr(yaml, "CSafeLoader")):
        return {}
    plans = payload.get("plans")
    return plans if isinstance(plans, dict) else {}


def verified_release_inputs(plan: Path, fingerprints: dict[str, dict[str, str]]) -> dict[str, str] | None:
    expected = fingerprints.get(plan.relative_to(plan.parent.parent).as_posix())
    if not isinstance(expected, dict) or not expected:
        return None
    try:
        return expected if _input_hashes(plan) == expected else None
    except OSError:
        return None
