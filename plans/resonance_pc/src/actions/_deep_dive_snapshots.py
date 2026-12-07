"""Bounded process-local storage for Deep Dive runtime snapshots."""
from collections import OrderedDict
from threading import Lock
from uuid import uuid4

import cv2

from packages.aura_core.observability.logging.core_logger import logger


_MAX_BYTES = 64 * 1024 * 1024
_MAX_ENTRIES = 1024
_snapshots: OrderedDict[str, bytes] = OrderedDict()
_size = 0
_lock = Lock()


def store_snapshot(data: bytes, *, name: str, scope: str | None = None) -> str | None:
    """Keep a snapshot in the current process and return its reference."""
    global _size
    if len(data) > _MAX_BYTES:
        return None
    reference = f"memory://{scope or uuid4().hex}/{name}"
    with _lock:
        previous = _snapshots.pop(reference, None)
        if previous is not None:
            _size -= len(previous)
        _snapshots[reference] = data
        _size += len(data)
        while _size > _MAX_BYTES or len(_snapshots) > _MAX_ENTRIES:
            _, expired = _snapshots.popitem(last=False)
            _size -= len(expired)
    return reference


def read_snapshot(reference: str) -> bytes | None:
    """Read a snapshot while it is still retained in this process."""
    with _lock:
        return _snapshots.get(reference)


def remember_frame(image, name, *, scope=None):
    if image is None:
        return None
    try:
        ok, png = cv2.imencode('.png', cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
        if ok:
            return store_snapshot(png.tobytes(), name=name, scope=scope)
    except cv2.error as exc:
        logger.debug('Deep Dive screenshot encoding failed: %s', exc)
    return None
