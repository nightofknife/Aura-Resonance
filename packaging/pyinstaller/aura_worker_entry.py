"""Dispatch a frozen multiprocessing worker without opening a console window."""

import multiprocessing


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit("This worker must be started by Aura Desktop Host.")
