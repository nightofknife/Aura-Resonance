"""Hotkey registration tests inject a backend and never reserve system keys."""


import pytest

from packages.resonance_desktop.hotkeys import validate_hotkeys


def test_portable_text_normalization_and_empty_defaults():
    assert validate_hotkeys(" ctrl+alt+s ", "f8") == ("Ctrl+Alt+S", "F8")
    assert validate_hotkeys("", "") == ("", "")
    assert validate_hotkeys("", "F9") == ("", "F9")


@pytest.mark.parametrize("value", ["Ctrl", "Shift", "Alt", "Ctrl+Shift", "Ctrl+K, Ctrl+C",
                                    "F12", "Ctrl+F12", "Alt+Tab", "Ctrl+Alt+Del", "Alt+F4",
                                    "Ctrl+Esc", "Ctrl+Shift+Esc", "Alt+Space", "Meta+S", "Print",
                                    "Num+1", "nonsense", "Ctrl+Unknown"])
def test_invalid_or_reserved_hotkeys_are_rejected(value):
    with pytest.raises(ValueError):
        validate_hotkeys(value, "")


@pytest.mark.parametrize("first,second", [("ctrl+s", "Ctrl+S"), ("Return", "Enter"), ("Ctrl++", "Ctrl+Shift+=" )])
def test_same_physical_hotkeys_are_rejected(first, second):
    with pytest.raises(ValueError, match="不能相同"):
        validate_hotkeys(first, second)
