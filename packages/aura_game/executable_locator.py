"""Read-only helpers for validating and locating installed Windows programs."""

from __future__ import annotations

import ntpath
import os
from pathlib import Path, PureWindowsPath
from typing import Any


def normalize_windows_executable_path(value: Any) -> str | None:
    """Return a normalized, fully qualified Windows EXE path, preserving its case."""
    if not isinstance(value, str):
        return None
    text = value.strip().replace("/", "\\")
    if not text:
        return None
    # Win32 may report an extended-length prefix for the same DOS or UNC path.
    if text.lower().startswith("\\\\?\\unc\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    if text.startswith("\\\\.\\") or text.endswith("\\"):
        return None
    drive, tail = ntpath.splitdrive(text)
    colonless_path = text if drive.startswith("\\\\") else tail
    if any(ord(char) < 32 or char in '<>:"|?*' for char in colonless_path):
        return None
    path = PureWindowsPath(ntpath.normpath(text))
    if not path.is_absolute() or path.suffix.lower() != ".exe":
        return None
    if not drive.startswith("\\\\") and (len(drive) != 2 or not drive[0].isascii() or not drive[0].isalpha()):
        return None
    return str(path)


def windows_executable_paths_match(actual: Any, expected: Any) -> bool:
    actual_path = normalize_windows_executable_path(actual)
    expected_path = normalize_windows_executable_path(expected)
    return bool(actual_path and expected_path and ntpath.normcase(actual_path) == ntpath.normcase(expected_path))


def validate_executable_path(value: str | Path | None, *, executable_name: str) -> Path | None:
    text = str(value or "").strip().strip('"')
    if not text:
        return None
    candidate = Path(os.path.expandvars(os.path.expanduser(text)))
    if not candidate.is_file() or candidate.name.casefold() != executable_name.casefold():
        return None
    return candidate.resolve()


def find_registry_executables(
    *,
    display_name_fragment: str,
    executable_name: str,
) -> tuple[Path, ...]:
    if os.name != "nt":
        return ()
    import winreg

    roots = (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    matches: dict[str, Path] = {}
    for hive, key_path in roots:
        try:
            with winreg.OpenKey(hive, key_path) as root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, index)) as entry:
                            display_name = str(winreg.QueryValueEx(entry, "DisplayName")[0] or "")
                            if display_name_fragment.casefold() not in display_name.casefold():
                                continue
                            raw_candidates: list[Path] = []
                            try:
                                display_icon = str(winreg.QueryValueEx(entry, "DisplayIcon")[0] or "")
                            except OSError:
                                display_icon = ""
                            try:
                                install_location = str(
                                    winreg.QueryValueEx(entry, "InstallLocation")[0] or ""
                                )
                            except OSError:
                                install_location = ""
                            if display_icon:
                                raw_candidates.append(
                                    Path(display_icon.strip().strip('"').split(",", 1)[0])
                                )
                            if install_location:
                                raw_candidates.append(Path(install_location.strip().strip('"')) / executable_name)
                            for candidate in raw_candidates:
                                validated = validate_executable_path(
                                    candidate, executable_name=executable_name
                                )
                                if validated is not None:
                                    matches[str(validated).casefold()] = validated
                    except OSError:
                        continue
        except OSError:
            continue
    return tuple(matches.values())


__all__ = [
    "find_registry_executables",
    "normalize_windows_executable_path",
    "validate_executable_path",
    "windows_executable_paths_match",
]
