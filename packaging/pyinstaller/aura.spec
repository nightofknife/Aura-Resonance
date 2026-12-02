# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for zero-framework-change Aura packaging.

This spec intentionally keeps plans external in the assembled release root
so users can edit them. GUI packaging is optional and controlled by
AURA_PKG_INCLUDE_GUI. AURA_PKG_INCLUDE_DESKTOP_HOST adds the headless desktop
protocol host to the same onedir runtime.
"""

from __future__ import annotations

import os
from importlib import metadata
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_all,
    collect_submodules,
    copy_metadata,
)

from scripts.release.pyinstaller_filters import excluded_data_globs, should_collect_submodule


# PyInstaller executes spec files via `exec`, so `__file__` is not guaranteed.
# The build wrapper runs PyInstaller from the repository root.
ROOT = Path.cwd().resolve()
ENTRYPOINT = ROOT / "packaging" / "pyinstaller" / "aura_cli_entry.py"
GUI_ENTRYPOINT = ROOT / "packages" / "resonance_gui" / "__main__.py"
DESKTOP_HOST_ENTRYPOINT = ROOT / "packaging" / "pyinstaller" / "aura_desktop_host_entry.py"
APP_ICON = ROOT / "packaging" / "assets" / "aura_resonance_chibi_icon-optimized.ico"


def _enabled(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


INCLUDE_GUI = _enabled("AURA_PKG_INCLUDE_GUI")
INCLUDE_DESKTOP_HOST = _enabled("AURA_PKG_INCLUDE_DESKTOP_HOST")
if INCLUDE_DESKTOP_HOST and not INCLUDE_GUI:
    raise SystemExit("AURA_PKG_INCLUDE_DESKTOP_HOST requires AURA_PKG_INCLUDE_GUI")


def _installed_distributions(*names: str) -> list[str]:
    resolved: list[str] = []
    seen: set[str] = set()
    for name in names:
        normalized = str(name).strip()
        if not normalized:
            continue
        key = normalized.lower()
        if key in seen:
            continue
        try:
            metadata.version(normalized)
        except metadata.PackageNotFoundError:
            continue
        resolved.append(normalized)
        seen.add(key)
    return resolved


datas = []
binaries = []
hiddenimports = [
    "win32timezone",
    "packages.aura_core.observability.logging.coordinator",
    "packages.aura_core.observability.logging.transport",
    "packages.aura_core.observability.logging.stream_capture",
]
datas.append((str(ROOT / "docs" / "schemas" / "task-schema.json"), "docs/schemas"))
market_mirror_config = os.environ.get("AURA_PKG_MARKET_MIRROR_FILE")
if market_mirror_config:
    datas.append((market_mirror_config, "."))

# Aura uses several lazy package-level exports and importlib-based lookups.
# Packaging the full framework submodule graph is simpler and more reliable
# than chasing each delayed import one by one.
hiddenimports += collect_submodules("packages.aura_core")
hiddenimports += collect_submodules("packages.aura_game")
# External plans also import these pure contracts in CLI-only builds.
hiddenimports += collect_submodules("packages.resonance_shared")
hiddenimports += [
    "PIL.ImageGrab",
    "wave",
    "win32api",
    "win32con",
    "win32gui",
    "win32ui",
    "win32process",
    # External Plan bridge code is not analyzed/frozen by PyInstaller.
    "win32event",
    "win32file",
    "win32pipe",
    "winerror",
    "pythoncom",
    "pywintypes",
]
if INCLUDE_GUI:
    if not APP_ICON.is_file():
        raise SystemExit(f"Aura Resonance application icon is missing: {APP_ICON}")
    datas.append((str(APP_ICON), "packaging/assets"))
    update_resources = os.environ.get("AURA_PKG_UPDATE_MIRROR_RESOURCES", "")
    datas.extend((path, ".") for path in update_resources.split(os.pathsep) if path)
    hiddenimports += collect_submodules("packages.resonance_desktop")
    hiddenimports += collect_submodules("packages.resonance_gui")


def _collect_optional_package(name: str) -> None:
    global datas, binaries, hiddenimports
    try:
        pkg_datas, pkg_binaries, pkg_hiddenimports = collect_all(
            name,
            include_py_files=False,
            filter_submodules=lambda module_name: should_collect_submodule(name, module_name),
            exclude_datas=list(excluded_data_globs(name)),
        )
    except Exception:
        return
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hiddenimports


optional_packages = [
    "onnxruntime",
    "numpy",
    "cv2",
    # Loaded dynamically by the Windows WGC backend via importlib.
    "windows_capture",
    "dxcam",
    "screeninfo",
    "dotenv",
    "yaml",
]

for optional_pkg in optional_packages:
    _collect_optional_package(optional_pkg)

# Do not collect_all("PySide6") or collect_all("shiboken6") here. Analysis of
# the GUI entrypoint and its hidden imports activates PyInstaller's standard
# Qt hooks for the QtCore/QtGui/QtWidgets modules that this application uses.
# collect_all would also bundle unrelated QML, WebEngine, examples, and Qt
# build intermediates, including paths that Windows Explorer cannot extract.

metadata_distributions = [
    "onnxruntime-gpu",
    "onnxruntime",
    "numpy",
    "opencv-python",
    "pywin32",
    "screeninfo",
    "psutil",
    "watchdog",
    "cachetools",
    "fastjsonschema",
    "python-dotenv",
    "prompt_toolkit",
]
if INCLUDE_GUI:
    metadata_distributions += [
        "PySide6",
        "shiboken6",
    ]

for dist_name in _installed_distributions(*metadata_distributions):
    datas += copy_metadata(dist_name)

analysis_entrypoints = [str(ENTRYPOINT)]
if INCLUDE_GUI:
    analysis_entrypoints.append(str(GUI_ENTRYPOINT))
if INCLUDE_DESKTOP_HOST:
    analysis_entrypoints.append(str(DESKTOP_HOST_ENTRYPOINT))

excluded_modules = [
    "paddle",
    "paddleocr",
    "paddlex",
    "torch",
    "torchvision",
    "ultralytics",
    "matplotlib",
    "pandas",
    "scipy",
    "tests",
]
if not INCLUDE_GUI:
    excluded_modules += [
        "PySide6",
        "shiboken6",
        "packages.resonance_gui",
    ]

a = Analysis(
    analysis_entrypoints,
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(ROOT / "packaging" / "pyinstaller" / "rthook_aura_external_plans.py")],
    excludes=excluded_modules,
    noarchive=False,
    optimize=0,
)

bundled_plan_modules = sorted(
    name for name, *_ in a.pure if name == "plans" or name.startswith("plans.")
)
if bundled_plan_modules:
    raise SystemExit(
        "External Plan modules were unexpectedly bundled by PyInstaller: "
        + ", ".join(bundled_plan_modules[:20])
    )

pyz = PYZ(a.pure)

entrypoint_paths = {Path(path).resolve() for path in analysis_entrypoints}
entrypoint_scripts = {}
runtime_scripts = []
for script in a.scripts:
    source = Path(script[1]).resolve()
    if source in entrypoint_paths:
        entrypoint_scripts[source] = script
    else:
        runtime_scripts.append(script)


def _scripts_for(entrypoint: Path):
    target = entrypoint.resolve()
    script = entrypoint_scripts.get(target)
    if script is None:
        raise SystemExit(f"PyInstaller script entrypoint was not analyzed: {target}")
    # Each executable needs the analyzed hooks before its own application script.
    # In particular, the multiprocessing hook dispatches the frozen Action worker.
    return [*runtime_scripts, script]


exe = EXE(
    pyz,
    _scripts_for(ENTRYPOINT),
    [],
    exclude_binaries=True,
    name="aura",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

collected_executables = [exe]

if INCLUDE_GUI:
    gui_exe = EXE(
        pyz,
        _scripts_for(GUI_ENTRYPOINT),
        [],
        exclude_binaries=True,
        name="AuraResonanceRuntime",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        icon=str(APP_ICON),
    )
    collected_executables.append(gui_exe)

if INCLUDE_DESKTOP_HOST:
    desktop_host_exe = EXE(
        pyz,
        _scripts_for(DESKTOP_HOST_ENTRYPOINT),
        # Frozen Python ignores the parent interpreter's environment options.
        [("X utf8", None, "OPTION"), ("u", None, "OPTION")],
        exclude_binaries=True,
        name="AuraDesktopHost",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        # The WPF controller starts this with redirected pipes and no window.
        console=True,
        disable_windowed_traceback=False,
        icon=str(APP_ICON),
    )
    collected_executables.append(desktop_host_exe)

coll = COLLECT(
    *collected_executables,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="aura",
)
