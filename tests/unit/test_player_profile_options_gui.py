"""Independent profile choices, migration and partial snapshot display."""
from __future__ import annotations

import json

import pytest
from packages.resonance_desktop.portable_settings import PortableSettings

from packages.resonance_desktop.config_repository import (
    DEFAULT_PROFILE_SECTIONS,
    PLAYER_DATA_INPUTS_SCHEMA_VERSION,
    ResonanceConfigRepository,
)


@pytest.mark.parametrize("stages,categories", [(["profile"], ["items"]), (["inventory"], ["materials", "equipment"])])
def test_version_three_migration_adds_only_original_three_and_runs_once(tmp_path, stages, categories):
    settings = PortableSettings(tmp_path / "settings.ini")
    settings.setValue("player_data/inputs_schema_version", 3)
    settings.setValue("player_data/inputs_json", json.dumps({"stages": stages, "inventory_categories": categories}))
    repository = ResonanceConfigRepository(settings)
    migrated = repository.load_player_data_inputs()
    assert migrated == {"stages": stages, "inventory_categories": categories, "profile_sections": list(DEFAULT_PROFILE_SECTIONS)}
    assert int(settings.value("player_data/inputs_schema_version")) == PLAYER_DATA_INPUTS_SCHEMA_VERSION
    repository.save_player_data_inputs({**migrated, "profile_sections": ["work_meals", "love_bentos"]})
    assert repository.load_player_data_inputs()["profile_sections"] == ["bento_count"]
