"""Collect game-native recruit history without opening the recruitment UI."""

from __future__ import annotations

import json
from pathlib import Path
import time
from uuid import uuid4

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.scheduler.utils import resolve_base_path
from packages.aura_core.utils.exceptions import StopTaskException
from ....aura_base.src.platform.contracts import TargetRuntimeError


def check_cancelled() -> None:
    if is_current_task_cancel_requested():
        raise StopTaskException("已取消抽卡数据同步。", success=False)


def _cache_avatar(bridge, root: Path, snapshot: dict) -> None:
    """Keep only a circular crop, never the surrounding UID or player name."""
    from PIL import Image, ImageDraw

    avatar_id = snapshot["avatar"].get("id", "")
    if not avatar_id.isascii() or not avatar_id.isdecimal() or int(avatar_id) <= 0:
        return
    target = root / "recruit-avatars" / f"{avatar_id}.png"
    if target.is_file():
        return
    # A fresh frame must be bracketed by two confirmed MainUI snapshots.
    stream = bridge.open_frame_stream()
    start = time.monotonic()
    while time.monotonic() - start < 0.7:
        frame = stream.capture_stream_frame()
        if frame and frame["arrived_at_monotonic"] >= start:
            break
        time.sleep(0.04)
    else:
        return
    current = bridge.read_recruit_history()
    if (current.get("reason") or current.get("account_id") != snapshot["account_id"]
            or current.get("avatar") != snapshot["avatar"]):
        return
    image = frame["capture"].image
    if image.shape != (720, 1280, 3):
        return
    # Shift the centre slightly up/left to exclude the level and red dot.
    portrait = Image.fromarray(image[629:685, 128:184].copy())
    if portrait.convert("L").getextrema()[1] < 65:
        return
    mask = Image.new("L", portrait.size)
    ImageDraw.Draw(mask).ellipse((0, 0, 55, 55), fill=255)
    portrait.putalpha(mask)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(f".{uuid4().hex}.tmp")
    try:
        portrait.save(temp, format="PNG")
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


@action_info(name="resonance_pc.recruit_history", public=True, read_only=False, timeout=300,
             description="Read recruit history and the active avatar from the game main page.")
@requires_services(app="plans/aura_base/app")
def recruit_history(app=None) -> dict:
    bridge = getattr(getattr(app, "controller", None), "bridge", None)
    if not getattr(bridge, "enabled", False):
        raise StopTaskException("同步招募记录需要开启桥接输入器。", success=False)
    try:
        snapshot = bridge.collect_recruit_history(cancel_check=check_cancelled)
    except TargetRuntimeError as exc:
        if not exc.code.startswith("recruit_history_"):
            raise
        raise StopTaskException(str(exc), success=False) from exc
    check_cancelled()
    root = resolve_base_path() / "user-data"
    try:
        _cache_avatar(bridge, root, snapshot)
    except (TargetRuntimeError, OSError, ValueError, TypeError, ImportError, KeyError, AttributeError):
        # The optional picture is not part of the transaction for pull records.
        pass
    check_cancelled()
    # Task outputs are stored in run history. Send the private records only
    # through a single-use local handoff consumed by the desktop host.
    directory = root / "recruit-inbox"
    directory.mkdir(parents=True, exist_ok=True)
    token = uuid4().hex
    path = directory / f"{token}.json"
    output = path.open("x", encoding="utf-8")
    try:
        with output as file:
            json.dump(snapshot, file, ensure_ascii=False, separators=(",", ":"))
        check_cancelled()
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"transfer": token, "count": sum(map(len, snapshot["groups"].values()))}
