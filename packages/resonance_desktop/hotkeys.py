"""Portable shortcut text and physical Windows keys used by both desktop clients."""

import re

MOD_ALT, MOD_CONTROL, MOD_SHIFT = 0x1, 0x2, 0x4
_MODIFIERS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT}
_SPECIAL = {"Backspace": 0x08, "Tab": 0x09, "Backtab": 0x09, "Return": 0x0D, "Enter": 0x0D,
            "Pause": 0x13, "CapsLock": 0x14, "Esc": 0x1B, "Space": 0x20,
            "PgUp": 0x21, "PgDown": 0x22, "End": 0x23, "Home": 0x24, "Left": 0x25,
            "Up": 0x26, "Right": 0x27, "Down": 0x28, "Ins": 0x2D, "Del": 0x2E,
            "NumLock": 0x90, "ScrollLock": 0x91}
_NAMES = {name.lower(): name for name in _SPECIAL}
_NAMES.update(escape="Esc", insert="Ins", delete="Del", pageup="PgUp", pagedown="PgDown")
# RegisterHotKey needs a virtual key, not the printable character produced by it.
_PUNCTUATION = {
    ";": (0xBA, 0), ":": (0xBA, MOD_SHIFT), "=": (0xBB, 0), "+": (0xBB, MOD_SHIFT),
    ",": (0xBC, 0), "<": (0xBC, MOD_SHIFT), "-": (0xBD, 0), "_": (0xBD, MOD_SHIFT),
    ".": (0xBE, 0), ">": (0xBE, MOD_SHIFT), "/": (0xBF, 0), "?": (0xBF, MOD_SHIFT),
    "`": (0xC0, 0), "~": (0xC0, MOD_SHIFT), "[": (0xDB, 0), "{": (0xDB, MOD_SHIFT),
    "\\": (0xDC, 0), "|": (0xDC, MOD_SHIFT), "]": (0xDD, 0), "}": (0xDD, MOD_SHIFT),
    "'": (0xDE, 0), '"': (0xDE, MOD_SHIFT),
    **{symbol: (ord(digit), MOD_SHIFT) for symbol, digit in zip("!@#$%^&*()", "1234567890")},
}


def shortcut_spec(value: str) -> tuple[str, int, int]:
    if not isinstance(value, str):
        raise ValueError("快捷键必须是文本")
    remaining = value.strip()
    if not remaining:
        return "", 0, 0
    mods = 0
    while remaining.find("+") > 0:
        prefix, _, remaining = remaining.partition("+")
        modifier = _MODIFIERS.get(prefix.strip().lower())
        if modifier is None:
            raise ValueError("不支持此快捷键修饰键")
        mods |= modifier
        remaining = remaining.strip()
    display = "".join(label + "+" for flag, label in
                      ((MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift")) if mods & flag)
    key = _NAMES.get(remaining.lower(), remaining.upper())
    if key in ("F12", "PRINT", "PRINTSCREEN"):
        raise ValueError("F12 与 PrintScreen 是系统保留按键")
    if key in _SPECIAL:
        vk = _SPECIAL[key]
        if key == "Backtab":
            mods |= MOD_SHIFT
    elif re.fullmatch(r"F(?:[1-9]|1[0-9]|2[0-4])", key):
        vk = 0x6F + int(key[1:])
    elif re.fullmatch("[A-Z0-9]", key):
        vk = ord(key)
    elif key in _PUNCTUATION:
        vk, implicit = _PUNCTUATION[key]
        mods |= implicit
    else:
        raise ValueError("快捷键需要一个 Windows 全局快捷键支持的主键")
    if (mods & MOD_ALT and vk in {0x09, 0x1B, 0x20, 0x73}) or (
        mods & MOD_CONTROL and vk == 0x1B
    ) or (mods & MOD_CONTROL and mods & MOD_ALT and vk == 0x2E):
        raise ValueError("此组合为 Windows 系统保留快捷键")
    return display + key, mods, vk


def validate_hotkeys(start: str, stop: str) -> tuple[str, str]:
    first, second = shortcut_spec(start), shortcut_spec(stop)
    if first[0] and second[0] and first[1:] == second[1:]:
        raise ValueError("开始与停止快捷键不能相同")
    return first[0], second[0]
