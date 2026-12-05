"""Input contract for Eternal Scuffle priority lists."""

from typing import Any

PRIORITY_LABELS = {
    "character_priority": "角色优先级",
    "equipment_priority": "装备优先级",
}


def normalize_priority_ids(value: Any, label: str) -> list[int]:
    if not isinstance(value, list) or any(type(item) is not int or item <= 0 for item in value):
        raise ValueError(f"{label}必须是正整数 ID 列表。")
    return list(dict.fromkeys(value))
