"""Frozen entry point for the Aura CLI and its multiprocessing workers."""

import multiprocessing
import sys


if __name__ == "__main__":
    multiprocessing.freeze_support()

    # PyInstaller ignores PYTHONIOENCODING. A redirected Windows pipe can
    # otherwise use an ANSI code page that cannot represent the task catalog.
    if sys.stdout is not None and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")

    from cli import aura

    aura()
