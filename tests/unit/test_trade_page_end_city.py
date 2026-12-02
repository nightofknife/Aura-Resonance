"""Smoke checks for optional PC trade end-city selection."""

from __future__ import annotations

from packages.resonance_desktop.portable_settings import PortableSettings


from packages.resonance_desktop.config_repository import ResonanceConfigRepository


def test_trade_inputs_retain_invalid_end_city_for_explicit_correction(tmp_path) -> None:
    settings = PortableSettings(str(tmp_path / "trade.ini"))
    repository = ResonanceConfigRepository(settings)

    repository.save_trade_inputs(
        {
            "available_city_ids": ["1", "2"],
            "required_end_city_ids": ["11"],
        }
    )

    loaded = repository.load_trade_inputs()
    assert loaded["available_city_ids"] == ["1", "2"]
    assert loaded["required_end_city_ids"] == ["11"]
