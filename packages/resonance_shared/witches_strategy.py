"""Witches2 run settings shared by the desktop host and the game plan."""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from typing import Any

from .paths import resolve_pc_meta_path


BOSS_TARGETS = (20_000_000, 100_000_000, 500_000_000, 1_000_000_000, 5_000_000_000, 10_000_000_000)
_LISTS = {
    "route_priority": ("routes", "路线优先级"),
    "book_priority": ("books", "选书优先级"),
    "upgrade_priority": ("books", "装帧优先级"),
    "blocked_books": ("books", "禁止装配"),
    "flame_priority": ("flames", "火焰优先级"),
    "tea_priority": ("tea", "茶歇优先级"),
}


def validate_witches_run_count(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= 9999:
        raise ValueError("巡游局数必须是 1～9999 的整数。")
    return value


@lru_cache(maxsize=4)
def _catalog(items: Path, policies: Path) -> dict:
    data = json.loads(items.read_text(encoding="utf-8"))
    presets = json.loads(policies.read_text(encoding="utf-8"))
    return {
        key: {row["id"]: row for row in source[key]}
        for source, groups in ((data, ("books", "flames", "tea")), (presets, ("routes", "presets")))
        for key in groups
    }


def witches_catalog() -> dict:
    """Return the shared read-only lookup by group and native ID."""
    try:
        return _catalog(
            resolve_pc_meta_path("witches.json", description="书林迷津图鉴"),
            resolve_pc_meta_path("witches_presets.json", description="书林迷津预设"),
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("无法读取书林迷津图鉴或策略预设，请检查活动数据。") from exc


def normalize_witches_strategy(value: Any = None, *, saved: dict | None = None) -> dict:
    """Materialize a complete, independent snapshot, keeping unspecified ranks automatic.

    Selecting a preset replaces the entire prior arrangement. A partial edit
    without a preset keeps the saved settings and their independent upgrade order.
    """
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("书林迷津策略必须是对象。")
    if saved and ("preset" not in value or value["preset"] == "custom"):
        value = {**saved, **value}

    catalog = witches_catalog()
    presets = catalog["presets"]
    preset = value.get("preset", "balanced")
    if not isinstance(preset, str) or (preset != "custom" and preset not in presets):
        raise ValueError("未知的书林迷津策略预设。")
    defaults = presets["balanced" if preset == "custom" else preset]["strategy"]
    if value.keys() - defaults.keys():
        raise ValueError("书林迷津策略包含未支持的设置。")
    result = {**defaults, **value}
    for key, (group, label) in _LISTS.items():
        ids = result[key]
        allowed = catalog[group]
        expected = str if group == "routes" else int
        if not isinstance(ids, list) or any(type(item) is not expected or item not in allowed for item in ids):
            raise ValueError(f"书林迷津「{label}」需要当前活动中的有效选项列表。")
        if key == "upgrade_priority" and any(not allowed[item]["safe"] for item in ids):
            raise ValueError("仅入库的书籍不能加入装帧优先级。")
        result[key] = list(dict.fromkeys(ids))

    if type(result["upgrade_follow_books"]) is not bool or type(result["free_refresh"]) is not bool:
        raise ValueError("装帧跟随选书、允许免费换书必须使用布尔值。")
    if type(result["boss_attempts"]) is not int or not 1 <= result["boss_attempts"] <= 3:
        raise ValueError("首领挑战上限须为 1 至 3 次。")
    if result["boss_mode"] not in ("score", "target"):
        raise ValueError("请选择尽量冲高分或达标即停。")
    if type(result["boss_target"]) is not int or result["boss_target"] not in BOSS_TARGETS:
        raise ValueError("请选择当前活动中的首领伤害奖励档位。")
    if result != defaults:
        result["preset"] = "custom"
    return result
