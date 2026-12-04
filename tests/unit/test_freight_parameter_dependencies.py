"""Active-field projection is identical for GUI and offline task boundaries."""
from copy import deepcopy

import pytest

from plans.resonance_pc.src.services.resonance_pc_freight_parameters import effective_freight_inputs
from plans.resonance_pc.src.actions._freight_contract import normalize_planning_inputs


def test_projection_keeps_draft_values_while_removing_inactive_runtime_fields():
    draft = dict(trade_mode="free", book_budget=0, book_policy="fill", book_profit_threshold=123,
        target_profit_enabled=False, target_profit=9000000, fixed_route_city_ids=["1", "2"],
        reposition_to_route=True, negotiation_policy="disabled", negotiation_max_attempts=6,
        auto_sparkling_water=False, auto_bento=False, bento_priority=["love_bentos"],
        sparkling_water_start_threshold=601, sparkling_water_stop_threshold=200,
        bento_start_threshold=700, bento_stop_threshold=231, base_fatigue_reserve=456, use_fatigue_medicine=False,
        allowed_fatigue_medicines=["提神棒棒糖"], fatigue_medicine_max_uses=2)
    original = deepcopy(draft)
    result = effective_freight_inputs(draft)
    assert draft == original
    assert result == dict(trade_mode="free", book_budget=0, negotiation_policy="disabled",
                          auto_sparkling_water=False, auto_bento=False, use_fatigue_medicine=False)
    canonical = normalize_planning_inputs(draft)
    assert canonical["trade_mode"] == "free" and canonical["book_budget"] == 0
    assert "target_profit" not in canonical and "fixed_route_city_ids" not in canonical


@pytest.mark.parametrize("books", [2])
@pytest.mark.parametrize("mode", ["free"])
def test_fill_policy_remains_independent_of_negotiation_and_books(mode, books):
    request = dict(trade_mode=mode, book_budget=books, book_policy="fill",
                   book_profit_threshold=500000, negotiation_policy="disabled",
                   fixed_route_city_ids=["1", "2", "1"])
    result = normalize_planning_inputs(request)
    assert result["book_budget"] == books
    assert result["book_policy"] == "fill"
    assert result["negotiation_policy"] == "disabled"
    assert result["book_profit_threshold"] == 0


def test_fill_removes_inactive_threshold_without_mutating_saved_form():
    books = 1
    draft = dict(trade_mode="free", book_budget=books, book_policy="fill",
                 book_profit_threshold=10**12)
    original = deepcopy(draft)
    assert "book_profit_threshold" not in effective_freight_inputs(draft)
    result = normalize_planning_inputs(draft)
    assert result["book_profit_threshold"] == 0
    assert result["book_budget"] == books
    assert draft == original
    draft["book_policy"] = "profit"
    assert normalize_planning_inputs(draft)["book_profit_threshold"] == 10**12


def test_target_is_optional_for_free_and_irrelevant_to_fixed():
    assert "target_profit" not in normalize_planning_inputs({"trade_mode": "free", "target_profit": None})
    assert normalize_planning_inputs({"trade_mode": "free", "target_profit": 5000000})["target_profit"] == 5000000
    fixed = normalize_planning_inputs({"trade_mode": "fixed", "fixed_route_city_ids": ["1", "2"],
                                      "target_profit": "inactive malformed draft"})
    assert "target_profit" not in fixed


def test_fill_ignores_inactive_profit_threshold_and_preserves_waste_limit():
    books = 1
    draft = dict(book_budget=books, book_policy="fill", book_profit_threshold="inactive",
                 book_waste_limit=200)
    result = normalize_planning_inputs(draft)
    assert result["book_waste_limit"] == 200
    assert result["book_profit_threshold"] == 0
    assert "book_profit_threshold" not in effective_freight_inputs(draft)
    assert draft["book_profit_threshold"] == "inactive"


def test_profit_and_no_books_ignore_inactive_waste_limit():
    for books in (0, 2, None):
        request = dict(book_budget=books, book_policy="profit", book_waste_limit="inactive")
        assert "book_waste_limit" not in effective_freight_inputs(request)
        assert normalize_planning_inputs(request)["book_waste_limit"] == 0


@pytest.mark.parametrize("water", [False])
@pytest.mark.parametrize("bento", [False])
@pytest.mark.parametrize("medicine", [False])
def test_recovery_threshold_projection_is_independent(water, bento, medicine):
    from packages.resonance_shared.freight_parameters import FREIGHT_RECOVERY_THRESHOLD_KEYS
    draft = dict(auto_sparkling_water=water, auto_bento=bento, use_fatigue_medicine=medicine,
                 sparkling_water_start_threshold=600, sparkling_water_stop_threshold=300,
                 bento_start_threshold=700, bento_stop_threshold=200,
                 fatigue_medicine_start_threshold=500, fatigue_medicine_stop_threshold=100)
    projected = effective_freight_inputs(draft)
    for key in FREIGHT_RECOVERY_THRESHOLD_KEYS:
        prefix = key.rsplit("_", 2)[0]
        assert (key in projected) is {"sparkling_water": water, "bento": bento, "fatigue_medicine": medicine}[prefix]
        assert draft[key] is not None


@pytest.mark.parametrize("start,stop", [(200, 200)])
def test_active_recovery_thresholds_are_strict_integers(start, stop):
    from packages.resonance_shared.freight_parameters import validate_freight_recovery_thresholds
    with pytest.raises(ValueError, match="气泡水"):
        validate_freight_recovery_thresholds(dict(auto_sparkling_water=True,
            sparkling_water_start_threshold=start, sparkling_water_stop_threshold=stop))
    validate_freight_recovery_thresholds(dict(auto_sparkling_water=False,
        sparkling_water_start_threshold=start, sparkling_water_stop_threshold=stop))
