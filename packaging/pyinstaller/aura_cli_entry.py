"""Frozen entry point for the Aura CLI and its multiprocessing workers."""

import multiprocessing


if __name__ == "__main__":
    multiprocessing.freeze_support()

    from cli import aura

    aura()
