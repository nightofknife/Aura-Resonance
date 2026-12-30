"""Selections and fresh player data for the start of a freight run."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from .passenger_parameters import DEFAULT_PASSENGER_SETTINGS, PASSENGER_AVAILABLE


PROFILE_DETAIL_LABELS = {
    "trade_level": "贸易等级",
    "passenger_level": "客运等级",
    "manufacturing_level": "制造等级",
    "city_reputation": "城市声望",
    "environmental_reputation": "环保声望",
}
FREIGHT_STARTUP_FIELDS = {
    "cargo": "货舱容量",
    "fatigue": "疲劳",
    **PROFILE_DETAIL_LABELS,
    "sparkling_water": "气泡水剩余次数",
    "bento_count": "便当总数",
    "carriages": "列车和车库",
    "passenger": "客运信息",
}
PROFILE_REFRESH_FIELDS = ("cargo", "fatigue", *PROFILE_DETAIL_LABELS, "sparkling_water", "bento_count")
_STATUS_FIELDS = ("cargo", "fatigue", *PROFILE_DETAIL_LABELS)


def normalize_startup_refresh(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(
        not isinstance(field, str) or field not in FREIGHT_STARTUP_FIELDS for field in value
    ):
        raise ValueError("开局识别选择包含未知项目。")
    return [field for field in FREIGHT_STARTUP_FIELDS if field in value]


def passenger_startup_skip_reason(settings: Mapping[str, Any]) -> str | None:
    if settings.get("max_flyers", DEFAULT_PASSENGER_SETTINGS["max_flyers"]) == 0:
        return "max_flyers_zero"
    if settings.get("recruitment_city_ids") == []:
        return "no_recruitment_cities"
    return None


def required_startup_refresh(inputs: Mapping[str, Any]) -> set[str]:
    water = inputs.get("auto_sparkling_water") or inputs.get("plan_sparkling_water")
    bento = inputs.get("auto_bento")
    passenger = (PASSENGER_AVAILABLE and inputs.get("trade_mode", "free") == "free"
                 and inputs.get("auto_passenger"))
    return {
        field for field, required in (
            ("fatigue", water or bento or inputs.get("use_fatigue_medicine")),
            ("sparkling_water", water),
            ("bento_count", bento),
            ("carriages", passenger),
            ("passenger", passenger and passenger_startup_skip_reason(inputs.get("passenger_options") or {}) is None),
        ) if required
    }


def startup_profile_sections(inputs: Mapping[str, Any]) -> list[str]:
    selected = required_startup_refresh(inputs).union(normalize_startup_refresh(inputs.get("startup_refresh")))
    return [field for field in PROFILE_REFRESH_FIELDS if field in selected]


def _confirmed_profile_metadata(player: Any) -> Mapping[str, Any]:
    if not isinstance(player, Mapping):
        raise ValueError("货运前数据刷新未返回用户数据。")
    metadata = player.get("metadata")
    if not isinstance(metadata, Mapping) or metadata.get("persisted") is not True:
        raise ValueError("货运前数据刷新未确认数据已保存。")
    return metadata


def validate_startup_snapshot(player: Any, selected: list[str]) -> None:
    """Require the values selected for this run, including in the dispatch payload."""
    _confirmed_profile_metadata(player)
    status = player.get("status")
    status = status if isinstance(status, Mapping) else {}
    recovery = player.get("recovery")
    for field in ("cargo", "fatigue"):
        if field not in selected:
            continue
        label = FREIGHT_STARTUP_FIELDS[field]
        pair = status.get(field)
        if not isinstance(pair, Mapping):
            raise ValueError(f"货运前数据刷新缺少{label}结果。")
        current, maximum = pair.get("current"), pair.get("max")
        if type(current) is not int or type(maximum) is not int or current < 0 or maximum <= 0:
            raise ValueError(f"{label}读数或上限无效。")
    for field in PROFILE_DETAIL_LABELS:
        if field not in selected:
            continue
        value = status.get(field)
        if field == "city_reputation":
            valid = isinstance(value, Mapping) and bool(value) and all(
                isinstance(name, str) and bool(name.strip()) and type(points) is int and points >= 0
                for name, points in value.items()
            )
        else:
            valid = type(value) is int and value >= 0
        if not valid:
            raise ValueError(f"货运前数据刷新缺少有效的{PROFILE_DETAIL_LABELS[field]}。")
    if {"sparkling_water", "bento_count"}.intersection(selected) and not isinstance(recovery, Mapping):
        raise ValueError("货运前数据刷新缺少恢复资源结果。")
    if "sparkling_water" in selected:
        water = recovery.get("sparkling_water")
        if not isinstance(water, Mapping):
            raise ValueError("货运前数据刷新缺少气泡水结果。")
        remaining, limit = water.get("remaining_free_uses"), water.get("daily_free_limit")
        if (type(remaining) is not int or type(limit) is not int
                or not 1 <= limit <= 6 or not 0 <= remaining <= limit
                or water.get("requires_refresh") is True):
            raise ValueError("气泡水剩余次数或每日上限无效。")
    if "bento_count" in selected:
        bento = recovery.get("bento_count")
        if (not isinstance(bento, Mapping) or type(bento.get("count")) is not int
                or not 0 <= bento["count"] <= 12 or bento.get("requires_refresh") is True):
            raise ValueError("便当总数无效，应为 0–12 份。")


def validate_recovery_refresh(
    result: Mapping[str, Any], expected_sections: list[str] | None = None,
) -> dict[str, Any]:
    """Validate that this refresh saved the requested fields."""
    player = result.get("player_data")
    metadata = _confirmed_profile_metadata(player)
    executed = metadata.get("executed_profile_sections")
    if expected_sections is not None:
        if not isinstance(executed, list) or not set(expected_sections).issubset(executed):
            raise ValueError("货运前数据刷新未执行本次勾选的全部项目。")
        selected = expected_sections
    else:
        recovery = player.get("recovery")
        selected = ["fatigue", *(executed if isinstance(executed, list)
                                 else recovery if isinstance(recovery, Mapping) else ())]
    validate_startup_snapshot(player, selected)
    return deepcopy({key: value for key, value in player.items() if key != "prison_products"})


def recovery_snapshot_task_input(player: Mapping[str, Any]) -> dict[str, Any]:
    """Project this run's profile fields onto the freight task's input schema."""
    status = player.get("status") or {}
    recovery = player.get("recovery") or {}
    metadata = player["metadata"]
    executed = metadata.get("executed_profile_sections")
    selected = executed if isinstance(executed, list) else PROFILE_REFRESH_FIELDS
    projected = {"recovery": {}, "metadata": {"persisted": metadata["persisted"]}}
    seen = {}
    for key in _STATUS_FIELDS:
        if key in selected and key in status:
            value = status[key]
            seen[key] = {part: value[part] for part in ("current", "max")} if key in ("cargo", "fatigue") else deepcopy(value)
    if seen:
        projected["status"] = seen
    profile_times = metadata.get("profile_section_updated_at") or {}
    for field in ("fatigue", "cargo"):
        if field not in seen:
            continue
        window = metadata.get(f"{field}_window")
        observed_at = profile_times.get(field) if isinstance(profile_times, Mapping) else None
        if isinstance(window, str) and window and isinstance(observed_at, str) and observed_at:
            projected["metadata"][f"{field}_window"] = window
            projected["metadata"][f"{field}_observed_at"] = observed_at
    if "sparkling_water" in selected and "sparkling_water" in recovery:
        water = recovery["sparkling_water"]
        projected["recovery"]["sparkling_water"] = {
            "remaining_free_uses": water["remaining_free_uses"],
            "daily_free_limit": water["daily_free_limit"],
            "requires_refresh": water.get("requires_refresh", False),
        }
    if "bento_count" in selected and "bento_count" in recovery:
        projected["recovery"]["bento_count"] = {"count": recovery["bento_count"]["count"]}
    return projected


def startup_profile_summary(player: Mapping[str, Any], sections: list[str]) -> str:
    resources = []
    if "cargo" in sections:
        resources.append(f"货舱容量 {player['status']['cargo']['max']}")
    if "fatigue" in sections:
        fatigue = player["status"]["fatigue"]
        resources.append(f"疲劳 {fatigue['current']}/{fatigue['max']}")
    for field, label in PROFILE_DETAIL_LABELS.items():
        if field in sections:
            value = player["status"][field]
            resources.append(f"{label} {len(value)} 座城市" if field == "city_reputation" else f"{label} {value}")
    if "sparkling_water" in sections:
        water = player["recovery"]["sparkling_water"]
        resources.append(f"气泡水 {water['remaining_free_uses']}/{water['daily_free_limit']} 次")
    if "bento_count" in sections:
        resources.append(f"便当 {player['recovery']['bento_count']['count']} 份")
    return "，".join(resources)
