from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Callable

from packages.aura_core.release_manifest import release_version_key
from packages.aura_core.update_route import NoChannelRelease, UpdateChannel, UpdateRoute, is_newer_release

from . import __version__
from .paths import resolve_application_root


@dataclass(frozen=True)
class UpdateCheckResult:
    current_tag: str
    latest_tag: str
    update_available: bool


def _canonical_version(value: Any) -> str:
    parsed = release_version_key(value, allow_unprefixed=True)
    if parsed is None:
        return ""
    major, minor, patch, stable, serial = parsed
    suffix = ""
    if not stable:
        suffix = f"-E.{serial}" if serial else "-E"
    return f"v{major}.{minor}.{patch}{suffix}"


def _read_current_tag(root: Path) -> str:
    info_path = root / "BUILD-INFO.json"
    if not info_path.is_file():
        return ""
    payload = json.loads(info_path.read_text(encoding="utf-8-sig"))
    return str(payload.get("release_label") or "").strip()


def current_version_label(*, base_path: Path | None = None) -> str:
    """Return the canonical release label, including the test build suffix.

    Historical source builds could record a bare numeric version. Keep accepting
    those builds for updates, but normalize every user-facing label to include
    the canonical ``v`` prefix.
    """

    root = Path(base_path).resolve() if base_path is not None else resolve_application_root()
    try:
        packaged_tag = _read_current_tag(root)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        packaged_tag = ""
    packaged_version = _canonical_version(packaged_tag)
    if packaged_version:
        return packaged_version
    return _canonical_version(__version__)


def check_for_update(
    *,
    base_path: Path | None = None,
    opener: Callable[..., Any] | None = None,
    timeout_sec: float = 5.0,
    channel: UpdateChannel | None = None,
) -> UpdateCheckResult | None:
    root = Path(base_path).resolve() if base_path is not None else resolve_application_root()
    current_tag = _canonical_version(_read_current_tag(root))
    current_version = release_version_key(current_tag)
    if current_version is None:
        return None

    selected_channel = channel or ("stable" if current_version.stable else "experimental")
    try:
        latest = UpdateRoute(selected_channel, opener=opener, timeout_sec=timeout_sec).latest()
    except NoChannelRelease:
        return None
    return UpdateCheckResult(
        current_tag=current_tag,
        latest_tag=latest.tag,
        update_available=is_newer_release(current_tag, latest.tag, selected_channel),
    )


def find_available_update(*, base_path: Path | None = None) -> str:
    try:
        result = check_for_update(base_path=base_path)
    except Exception:
        return ""
    if result is None or not result.update_available:
        return ""
    return result.latest_tag
