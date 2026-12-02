"""Execution-only freight trailer options; no game input or global style changes."""


import pytest
from packages.resonance_desktop.portable_settings import PortableSettings

from packages.resonance_desktop.config_repository import ResonanceConfigRepository, TRADE_INPUTS_KEY
from packages.resonance_desktop.logic import normalize_trade_task_inputs

KEYS = {"auto_trailer", "trailer_daily_first_n", "trailer_payment"}


@pytest.fixture
def repository(tmp_path):
    return ResonanceConfigRepository(PortableSettings(str(tmp_path / "trailer.ini")))


@pytest.mark.parametrize("key,value", [
    ("trailer_daily_first_n", value) for value in (0, -1, True, False, 1.0, "2", None, [], {})
] + [("trailer_payment", value) for value in ("coin", "", None, 1, [])]
  + [("auto_trailer", value) for value in ("true", 1, None)])
def test_strict_validation_and_failed_save_preserves_configuration(repository, key, value):
    repository.save_trade_inputs({})
    previous = repository.settings.value(TRADE_INPUTS_KEY)
    with pytest.raises(ValueError, match="拖车"):
        repository.save_trade_inputs({key: value})
    assert repository.settings.value(TRADE_INPUTS_KEY) == previous
    with pytest.raises(ValueError, match="拖车"):
        normalize_trade_task_inputs({key: value})
