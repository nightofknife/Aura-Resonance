"""Run the desktop host with its package imports intact in a frozen build."""

import multiprocessing
from pathlib import Path
import sys

from packages.resonance_desktop_host.__main__ import main


if __name__ == "__main__":
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        # Windows spawn uses default process creation flags. The windowed
        # runtime handles --multiprocessing-fork before it launches its GUI.
        worker_executable = Path(sys.executable).with_name("AuraResonanceRuntime.exe")
        if not worker_executable.is_file():
            raise SystemExit(f"Bundled Action worker executable is missing: {worker_executable}")
        multiprocessing.set_executable(worker_executable)
    raise SystemExit(main())
