import sys

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows input bridge")


def test_buy_polls_readback_without_submitting_again_after_lost_reply(monkeypatch):
    from plans.aura_base.src.platform.contracts import TargetRuntimeError
    from plans.resonance_pc.src.services.input_bridge_service import ResonancePcInputBridgeService

    service = ResonancePcInputBridgeService(config={})
    monkeypatch.setattr(service, "_require_island_shop_bridge", lambda: None)
    calls = []

    def receipt(status):
        return {"status": status, "request_id": "buy-1"}

    def change(args):
        calls.append(args)
        if args["phase"] == "commit":
            raise TargetRuntimeError("island_shop_failed", "Native callback result unavailable")
        return receipt("prepared")

    statuses = iter(("blocked", "pending", "confirmed"))

    def read(request_id):
        assert request_id == "buy-1"
        return receipt(next(statuses))

    monkeypatch.setattr(service, "_change_island_shop", change)
    monkeypatch.setattr(service, "read_island_shop_trade", read)
    assert service.buy_island_commodity(commodity_id=40201035, quantity=3, request_id="buy-1") == receipt("confirmed")
    assert calls == [
        {"command": "buy", "commodity_id": 40201035, "quantity": 3, "request_id": "buy-1", "phase": phase}
        for phase in ("prepare", "commit")
    ]


def test_blocked_sale_does_not_submit_or_poll(monkeypatch):
    from plans.resonance_pc.src.services.input_bridge_service import ResonancePcInputBridgeService

    service = ResonancePcInputBridgeService(config={})
    monkeypatch.setattr(service, "_require_island_shop_bridge", lambda: None)
    instance_id = "200001010000000000002"
    receipt = {"status": "blocked", "reason": "instance_not_available", "request_id": "sell-1"}

    def change(args):
        assert args == {"command": "sell", "instance_id": instance_id, "request_id": "sell-1", "phase": "prepare"}
        return receipt

    monkeypatch.setattr(service, "_change_island_shop", change)
    monkeypatch.setattr(service, "read_island_shop_trade", lambda _: pytest.fail("Unexpected trade readback"))
    assert service.sell_island_instance(instance_id=instance_id, request_id="sell-1") == receipt
