"""User-authorized rolling stock for ordinary freight runs."""

from collections.abc import Mapping

from .carriage_capacities import CARRIAGE_CAPACITIES

# The cab is permanently mounted. The mining coach belongs to Train Battle.
CARRIAGE_TYPES = tuple(name for name in CARRIAGE_CAPACITIES if name not in {"车长室", "采矿车厢"})


def _count(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} 应为非负整数")
    return value


def normalize_carriage_pool(pool):
    """A scalar is the total authorized stock; a split protects other mounted cars."""
    if pool is None:
        return {}
    if not isinstance(pool, Mapping):
        raise ValueError("可换车厢应按游戏车型名称填写数量")
    result = {}
    for name, value in pool.items():
        if name not in CARRIAGE_TYPES:
            raise ValueError(f"不可调度的跑商车型「{name}」")
        if isinstance(value, Mapping):
            if set(value) != {"mounted", "reserve"}:
                raise ValueError(f"「{name}」需要同时填写 mounted 和 reserve")
            split = {key: _count(value[key], f"{name}.{key}") for key in ("mounted", "reserve")}
            if any(split.values()):
                result[name] = split
        elif _count(value, name):
            result[name] = value
    return result
