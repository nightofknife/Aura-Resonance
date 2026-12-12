"""Read-only summaries of completed freight transactions."""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def _summarize_goods_investment(execution: Dict[str, Any], final_sale: Optional[Dict[str, Any]],
                                *, enabled: bool, mode: int) -> Dict[str, Any]:
    visits = []
    for leg in execution.get("leg_results") or []:
        investment = (leg.get("city_trade") or {}).get("trade_goods_investment") or {}
        if investment.get("triggered"):
            visits.append({"city_index": int(leg.get("index") or 0), **investment})
    endpoint = (final_sale or {}).get("trade_goods_investment") or {}
    if endpoint.get("triggered"):
        visits.append({"city_index": len(execution.get("leg_results") or []), **endpoint})
    return {"enabled": enabled, "mode": mode, "target_level": mode, "visits": visits,
            "triggered_count": len(visits),
            "transaction_count": sum(int(visit.get("transaction_count") or 0) for visit in visits),
            "upgraded_levels": sum(int(visit.get("upgraded_levels") or 0) for visit in visits)}


def _summarize_negotiation_execution(
    execution: Dict[str, Any],
    final_sale: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    entries: List[Dict[str, Any]] = []

    def append_city_trade(city_trade: Any) -> None:
        if not isinstance(city_trade, dict):
            return
        city = str(city_trade.get("current_city") or "")
        for result_key, operation in (("sell", "raise"), ("buy", "bargain")):
            operation_result = city_trade.get(result_key)
            if not isinstance(operation_result, dict):
                continue
            negotiation = operation_result.get("negotiation")
            if not isinstance(negotiation, dict):
                continue
            entries.append(
                {
                    "city": city,
                    "operation": operation,
                    **dict(negotiation),
                }
            )

    for leg_result in execution.get("leg_results") or []:
        if isinstance(leg_result, dict):
            append_city_trade(leg_result.get("city_trade"))
    append_city_trade(final_sale)

    degraded_entries = [
        entry
        for entry in entries
        if bool(entry.get("requested_to_cap"))
        and str(entry.get("stop_reason") or "") in {
            "attempt_limit_reached", "attempts_exhausted",
        }
    ]
    warnings = []
    for entry in degraded_entries:
        operation_name = "买入砍价" if entry.get("operation") == "bargain" else "卖出抬价"
        city_prefix = f"{entry.get('city')} " if entry.get("city") else ""
        attempts = int(entry.get("attempts_used") or 0)
        if entry.get("stop_reason") == "attempts_exhausted":
            warnings.append(
                f"{city_prefix}{operation_name}次数已耗尽，本次尝试 {attempts} 次且未达到 20%，"
                "已按当前价格继续成交。"
            )
        else:
            warnings.append(
                f"{city_prefix}{operation_name}尝试 {attempts} 次仍未达到 20%，"
                "已按当前价格继续成交。"
            )
    return {
        "negotiation_results": entries,
        "negotiation_attempts_used_total": sum(
            int(entry.get("attempts_used") or 0) for entry in entries
        ),
        "negotiation_actual_fatigue_used": sum(
            int(entry.get("actual_fatigue_used") or 0) for entry in entries
        ),
        "negotiation_cap_miss_count": len(degraded_entries),
        "negotiation_degraded": bool(degraded_entries),
        "warnings": warnings,
    }
