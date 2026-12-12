"""Read-only rollups must not mutate or duplicate trade receipts."""

from copy import deepcopy

from plans.resonance_pc.src.actions import _freight_receipts as receipts
from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as actions


def test_negotiations_and_investments_keep_leg_order_and_include_the_final_sale_once():
    leg = {
        "current_city": "A",
        "buy": {"negotiation": {"attempts_used": 2, "actual_fatigue_used": 3}},
        "trade_goods_investment": {"triggered": True, "transaction_count": 2, "upgraded_levels": 1},
    }
    execution = {"leg_results": [{"index": 0, "city_trade": leg}, {"index": 1, "city_trade": {}}]}
    endpoint = {
        "current_city": "B", "trade_goods_investment": {"triggered": True, "transaction_count": 1},
        "sell": {"negotiation": {"attempts_used": 1, "requested_to_cap": True, "stop_reason": "attempts_exhausted"}},
    }
    original = deepcopy((execution, endpoint))
    assert actions._summarize_negotiation_execution is receipts._summarize_negotiation_execution
    assert actions._summarize_goods_investment is receipts._summarize_goods_investment
    negotiation = actions._summarize_negotiation_execution(execution, endpoint)
    assert [r["operation"] for r in negotiation["negotiation_results"]] == ["bargain", "raise"]
    assert negotiation["negotiation_attempts_used_total"] == 3
    assert negotiation["negotiation_actual_fatigue_used"] == 3
    assert negotiation["negotiation_cap_miss_count"] == 1 and negotiation["negotiation_degraded"]
    assert len(negotiation["warnings"]) == 1 and "B" in negotiation["warnings"][0]
    investment = actions._summarize_goods_investment(execution, endpoint, enabled=True, mode=2)
    assert [r["city_index"] for r in investment["visits"]] == [0, 2]
    assert investment["triggered_count"] == 2 and investment["transaction_count"] == 3
    assert investment["upgraded_levels"] == 1
    assert (execution, endpoint) == original
