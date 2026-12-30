"""Pure parameter dependencies shared by freight UI and task boundaries."""
from __future__ import annotations

from typing import Any, Mapping

FREIGHT_MODES = ("free", "fixed", "jiaozi")
WULIN_CITY_ID = "21"
JIAOZI_DEFAULTS = {
    "allow_empty_return": True,
    "book_min_jiaozi_gain": 0,
}
DEFAULT_CAPE_ISLAND_ACTION = "invest"
CAPE_ISLAND_ACTION_PHASES = {
    "collect_garbage": "cape_island_garbage",
    "collect_income": "cape_island_income",
    "invest": "investment",
}
DEFAULT_NEGOTIATION_MAX_ATTEMPTS = 5
MAX_NEGOTIATION_MAX_ATTEMPTS = 6
RUBBISH_RECYCLING_UNREACHABLE = "rubbish_recycling_unreachable"
RUBBISH_RECYCLING_UNREACHABLE_MESSAGE = "当前疲劳预算不支持『倒一次垃圾』选项。"
FATIGUE_MEDICINES = {
    "lollipop": "提神棒棒糖",
    "gum": "提神口香糖",
    "cactus": "仙人掌提神跳糖",
}
FATIGUE_MEDICINE_LIMIT_MAX = 100_000
DEFAULT_RECOVERY_THRESHOLDS = {
    "sparkling_water_start_threshold": 600,
    "sparkling_water_stop_threshold": 100,
    "bento_start_threshold": 600,
    "bento_stop_threshold": 100,
    "fatigue_medicine_start_threshold": 600,
    "fatigue_medicine_stop_threshold": 100,
}
FREIGHT_RECOVERY_THRESHOLD_KEYS = (
    "sparkling_water_start_threshold", "sparkling_water_stop_threshold",
    "bento_start_threshold", "bento_stop_threshold",
    "fatigue_medicine_start_threshold", "fatigue_medicine_stop_threshold",
)


def validate_cape_island_action(value: Any) -> str:
    if value not in ("invest", "collect_income"):
        raise ValueError("海岛操作必须为投资（invest）或领取收益（collect_income）。")
    return value


def normalize_cape_island_actions(actions: Any, legacy_action: Any = DEFAULT_CAPE_ISLAND_ACTION) -> list[str]:
    if actions is None:
        return [validate_cape_island_action(legacy_action)]
    if not isinstance(actions, list) or any(
        not isinstance(action, str) or action not in CAPE_ISLAND_ACTION_PHASES for action in actions
    ):
        raise ValueError("海岛操作必须为由 collect_garbage、collect_income、invest 组成的列表。")
    return [key for key in CAPE_ISLAND_ACTION_PHASES if key in actions]


def cape_island_phase(actions: list[str] | None) -> str | None:
    selected = normalize_cape_island_actions(actions)
    if not selected:
        return None
    return CAPE_ISLAND_ACTION_PHASES[selected[0]] if len(selected) == 1 else "cape_island_visit"


def validate_freight_recovery_thresholds(source: Mapping[str, Any]) -> None:
    """Validate enabled runtime recovery settings; incomplete drafts stay editable."""
    for enabled, prefix, label in (
        ("auto_sparkling_water", "sparkling_water", "气泡水"),
        ("auto_bento", "bento", "便当"),
        ("use_fatigue_medicine", "fatigue_medicine", "疲劳药"),
    ):
        if not source.get(enabled):
            continue
        start_key, stop_key = f"{prefix}_start_threshold", f"{prefix}_stop_threshold"
        start = source.get(start_key, DEFAULT_RECOVERY_THRESHOLDS[start_key])
        stop = source.get(stop_key, DEFAULT_RECOVERY_THRESHOLDS[stop_key])
        if type(start) is not int or type(stop) is not int or not start > stop >= 0:
            raise ValueError(f"{label}启动阈值和停止下限必须为整数，且启动阈值大于停止下限、停止下限不小于0。")


def validate_book_limit_per_stop(value: Any) -> int | None:
    """Accept zero or a legacy null as an unlimited single stop."""
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("单站用书上限（book_limit_per_stop）必须为非负整数。")
    return value or None


def normalize_fatigue_medicine_limits(value: Any) -> dict[str, int]:
    if value is None:
        value = {}
    if not isinstance(value, Mapping) or value.keys() - FATIGUE_MEDICINES.keys():
        raise ValueError("疲劳药上限只接受棒棒糖、口香糖和跳糖的设置。")
    limits = {key: value.get(key, 0) for key in FATIGUE_MEDICINES}
    for key, count in limits.items():
        if type(count) is not int or not 0 <= count <= FATIGUE_MEDICINE_LIMIT_MAX:
            raise ValueError(f"{FATIGUE_MEDICINES[key]}上限必须是 0 至 {FATIGUE_MEDICINE_LIMIT_MAX} 的整数。")
    return limits


def validate_fixed_end_city(city_id: Any, route: list[str] | tuple[str, ...]) -> str | None:
    if city_id is None:
        return None
    normalized = str(city_id).strip() if type(city_id) in (str, int) else ""
    if normalized not in route:
        raise ValueError("固定线路终点必须从线路中已有的城市选择。")
    return normalized


def validate_jiaozi_options(source: Mapping[str, Any], *, draft: bool = False) -> None:
    """Drafts retain the settings for all three modes."""
    if not draft and source.get("trade_mode") != "jiaozi":
        return
    if type(source.get("allow_empty_return", True)) is not bool:
        raise ValueError("空返选项必须为布尔值。")
    value = source.get("book_min_jiaozi_gain", 0)
    if type(value) is not int or value < 0:
        raise ValueError("去程单本收益下限（交子）必须为非负整数。")


def jiaozi_planning_cities(cities: Any) -> list[str]:
    """Keep the chosen supplier order without mutating the saved selection."""
    if not isinstance(cities, list) or any(not isinstance(city, str) or not city.strip() for city in cities):
        raise ValueError("交子模式的供货城市必须为城市 ID 列表。")
    selected = list(dict.fromkeys(city.strip() for city in cities))
    if WULIN_CITY_ID not in selected:
        selected.append(WULIN_CITY_ID)
    if len(selected) < 2:
        raise ValueError("交子模式至少需要选择一座武林源以外的供货城市。")
    return selected


FREIGHT_PLANNING_KEYS = (
    *JIAOZI_DEFAULTS,
    "trade_mode", "fatigue_budget", "cargo_capacity", "book_budget", "book_limit_per_stop",
    "book_profit_threshold", "book_waste_limit", "book_policy", "negotiation_policy", "negotiation_max_attempts",
    "fixed_route_city_ids", "fixed_end_city_id", "reposition_to_route",
    "available_city_ids", "required_end_city_ids", "city_prestige", "city_tax_rates_bps",
    "required_arrivals", "ignore_unmet_arrivals", "require_rubbish_recycling",
    "product_unlocks", "bargain_success_rates_bps", "bargain_step_bps",
    "raise_success_rates_bps", "raise_step_bps",
)


def migrate_legacy_freight_inputs(values: dict[str, Any]) -> None:
    """Upgrade saved forms and old task calls before selecting the active fields."""
    if values.pop("profit_objective", None) == "jiaozi" and values.get("trade_mode", "free") == "free":
        values["trade_mode"] = "jiaozi"
    for retired in ("target_profit", "target_profit_enabled",
                    "target_jiaozi", "iron_purchase_limit", "opening_jiaozi_allowance"):
        values.pop(retired, None)


def effective_freight_inputs(source: Mapping[str, Any]) -> dict[str, Any]:
    """Project a saved form onto active task fields without changing the form."""
    result = dict(source)
    migrate_legacy_freight_inputs(result)
    mode = result.get("trade_mode", "free")
    if mode not in FREIGHT_MODES:
        raise ValueError("trade_mode must be free, fixed or jiaozi")
    result["trade_mode"] = mode
    if mode == "jiaozi":
        validate_jiaozi_options(result)
        for key, default in JIAOZI_DEFAULTS.items():
            result.setdefault(key, default)
        if result.get("available_city_ids") is not None:
            result["available_city_ids"] = jiaozi_planning_cities(result["available_city_ids"])
        if result["allow_empty_return"]:
            result["required_end_city_ids"] = [WULIN_CITY_ID]
            result.pop("book_profit_threshold", None)
    else:
        for key in JIAOZI_DEFAULTS:
            result.pop(key, None)
    if {"auto_cape_island_investment", "cape_island_actions", "cape_island_action"} & result.keys():
        result["cape_island_actions"] = normalize_cape_island_actions(
            result.get("cape_island_actions"), result.pop("cape_island_action", DEFAULT_CAPE_ISLAND_ACTION)
        )
    if type(result.get("plan_sparkling_water", False)) is not bool:
        raise ValueError("至少喝一次气泡水开关必须为布尔值。")
    if not result.get("plan_sparkling_water"):
        result.pop("plan_sparkling_water", None)
    if mode == "fixed":
        for key in ("available_city_ids", "required_end_city_ids",
                    "required_arrivals", "ignore_unmet_arrivals", "require_rubbish_recycling"):
            result.pop(key, None)
    else:
        for key in ("fixed_route_city_ids", "fixed_end_city_id", "reposition_to_route"):
            result.pop(key, None)
        if result.get("required_arrivals") in (None, {}):
            result.pop("required_arrivals", None)
            result.pop("ignore_unmet_arrivals", None)
        require_rubbish_recycling = result.get("require_rubbish_recycling", False)
        if type(require_rubbish_recycling) is not bool:
            raise ValueError("倒一次垃圾开关必须为布尔值。")
        if not require_rubbish_recycling:
            result.pop("require_rubbish_recycling", None)
    result.pop("book_limit_per_stop_draft", None)
    if type(result.get("book_budget")) is int and result["book_budget"] == 0:
        result.pop("book_policy", None)
        result.pop("book_profit_threshold", None)
        result.pop("book_min_jiaozi_gain", None)
        result.pop("book_waste_limit", None)
        result.pop("book_limit_per_stop", None)
    elif result.get("book_policy", "profit") == "fill":
        result.pop("book_profit_threshold", None)
        result.pop("book_min_jiaozi_gain", None)
    else:
        result.pop("book_waste_limit", None)
    if validate_book_limit_per_stop(result.get("book_limit_per_stop")) is None:
        result.pop("book_limit_per_stop", None)
    if result.get("negotiation_policy") == "disabled":
        result.pop("negotiation_max_attempts", None)
    if result.get("auto_bento") is False:
        result.pop("bento_priority", None)
        result.pop("bento_start_threshold", None)
        result.pop("bento_stop_threshold", None)
    if result.get("auto_sparkling_water") is False:
        result.pop("sparkling_water_start_threshold", None)
        result.pop("sparkling_water_stop_threshold", None)
    result.pop("recovery_priority", None)
    result.pop("base_fatigue_reserve", None)
    result.pop("allowed_fatigue_medicines", None)
    result.pop("fatigue_medicine_max_uses", None)
    if result.get("use_fatigue_medicine") is False:
        result.pop("fatigue_medicine_limits", None)
        result.pop("fatigue_medicine_start_threshold", None)
        result.pop("fatigue_medicine_stop_threshold", None)
    return result


def freight_control_state(*, mode: str, book_usage: str,
                          negotiation: str, water: bool, bento: bool, medicine: bool,
                          book_policy: str = "profit", allow_empty_return: bool = True) -> dict[str, bool]:
    """All enable/visibility dependencies; a busy form applies one outer lock."""
    thresholds = book_usage != "none" and book_policy == "profit"
    iron_threshold = thresholds and (mode != "jiaozi" or not allow_empty_return)
    return {"fixed": mode == "fixed", "free": mode == "free", "jiaozi": mode == "jiaozi",
            "book_count": book_usage == "finite", "book_rules": book_usage != "none",
            "book_threshold": iron_threshold, "book_profit_threshold": iron_threshold,
            "book_min_jiaozi_gain": thresholds and mode == "jiaozi",
            "book_waste_limit": book_usage != "none" and book_policy == "fill",
            "negotiation_attempts": negotiation != "disabled",
            "water": water, "bento": bento, "medicine": medicine}
