"""Winter Tower settings shared by the desktop host and the task runner."""
from __future__ import annotations

BSTOWER_DEFAULTS = {
    "run_count": 1,
    "difficulty": 1,
    "strategy": "balanced",
    "clarity_reserve": 0,
    "soul_target": 0,
}
DIFFICULTY_NAMES = ("最高已解锁", "蒙昧", "迷醉", "噩梦", "痴愚")


def normalize_bstower_options(values: dict) -> dict:
    """Keep legacy run_count-only saves, without coercing an invalid count to continuous play."""
    if not isinstance(values, dict) or values.keys() - BSTOWER_DEFAULTS.keys():
        raise ValueError("冬之塔配置中有不支持的参数。")
    options = {**BSTOWER_DEFAULTS, **values}
    for key, label in (("run_count", "运行轮数"), ("clarity_reserve", "保留澄明度"),
                       ("soul_target", "目标观测者之魂")):
        if type(options[key]) is not int or not 0 <= options[key] <= 2_147_483_647:
            raise ValueError(f"{label}必须是 0～2147483647 的整数。")
    if type(options["difficulty"]) is not int or not 0 <= options["difficulty"] < len(DIFFICULTY_NAMES):
        raise ValueError("请选择最高已解锁或指定的冬之塔难度。")
    if options["strategy"] not in ("fast", "balanced", "rewards"):
        raise ValueError("爬塔策略必须是快速通关、均衡探索或收益优先。")
    return options
