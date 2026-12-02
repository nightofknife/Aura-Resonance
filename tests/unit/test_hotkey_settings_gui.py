"""Settings persistence and task controls without sending game input."""

from unittest.mock import Mock


import pytest
from packages.resonance_desktop.portable_settings import PortableSettings

from packages.resonance_desktop.config_repository import ResonanceConfigRepository


@pytest.fixture
def repository(tmp_path):
    yield ResonanceConfigRepository(PortableSettings(str(tmp_path / "hotkeys.ini")))


def test_pair_storage_failure_restores_previous_values(repository, monkeypatch):
    repository.save_hotkeys("Ctrl+F8", "Ctrl+F9")
    monkeypatch.setattr(repository, "sync_checked", Mock(side_effect=OSError("不可写")))
    with pytest.raises(OSError):
        repository.save_hotkeys("Ctrl+F10", "Ctrl+F11")
    assert repository.load_hotkeys() == {"start": "Ctrl+F8", "stop": "Ctrl+F9"}
