"""Bounds shared by the Deep Dive settings and runtime."""

from numbers import Integral


DEFAULT_BATTLE_TIMEOUT_SEC = 180
DEFAULT_BOARD_READ_TIMEOUT_SEC = 120
MAX_TIMEOUT_SEC = 600


def validate_timeout_sec(value: int, label: str) -> int:
    if type(value) is not int or not 1 <= value <= MAX_TIMEOUT_SEC:
        raise ValueError(f"{label}必须是 1～{MAX_TIMEOUT_SEC} 的整数秒。")
    return value


def validate_safety_round_limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, Integral) or not 1 <= value <= 100:
        raise ValueError("safety_round_limit must be an integer from 1 to 100")
    return int(value)
