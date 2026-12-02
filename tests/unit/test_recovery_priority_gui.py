"""Recovery defaults preserve bento type order and ignore obsolete resource order."""


import pytest

from packages.resonance_shared.freight_parameters import (
    DEFAULT_RECOVERY_THRESHOLDS, effective_freight_inputs, validate_freight_recovery_thresholds,
)


def test_threshold_validation_uses_new_missing_defaults_but_keeps_explicit_unset_invalid():
    enabled = {"auto_sparkling_water": True, "auto_bento": True, "use_fatigue_medicine": True}
    validate_freight_recovery_thresholds(enabled)
    for key in DEFAULT_RECOVERY_THRESHOLDS:
        with pytest.raises(ValueError):
            validate_freight_recovery_thresholds({**enabled, key: None})


def test_inactive_obsolete_order_is_always_removed_without_mutating_input():
    source = {"auto_bento": False, "auto_sparkling_water": False, "recovery_priority": "invalid"}
    assert "recovery_priority" not in effective_freight_inputs(source)
    assert source["recovery_priority"] == "invalid"
