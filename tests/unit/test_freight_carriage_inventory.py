from types import SimpleNamespace

import pytest

from packages.aura_core.utils.exceptions import StopTaskException
from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as trade
from plans.resonance_pc.src.actions._freight_carriage import CarriageStock
from plans.resonance_pc.src.actions._train_carriage_catalog import CARRIAGE_NAMES
from plans.resonance_pc.src.actions.train_formation_pc_actions import TrainFormationBrowser, VIEW
from tests.unit.test_resonance_pc_sparkling_water_trade import harness, run_full


def _snapshot(garage_capacity=4):
    counts = dict.fromkeys(CARRIAGE_NAMES, 0)
    return {
        "success": True, "page_state": "city_main", "train_capacity": 5, "total_carriages": 5,
        "carriage_counts": {**counts, "车长室": 1, "重型货厢": 2, "基础客厢": 1, "标准货厢": 1},
        "protected_carriage_counts": {"车长室": 1, "重型货厢": 1, "基础客厢": 1, "标准货厢": 1},
        "garage_counts": {**counts, "基础客厢": 1, "标准货厢": 1},
        "garage_used": 2, "garage_capacity": garage_capacity,
    }


def test_default_stock_plans_with_the_spare_and_respects_both_capacities():
    stock = CarriageStock(_snapshot(), {}, cargo_capacity=1000, seat_capacity=64)
    chosen, = [c for c in stock.candidates() if c["mounted"]["基础客厢"] == 2
               and c["mounted"]["重型货厢"] == 1 and c["mounted"]["标准货厢"] == 1]
    assert (chosen["cargo_capacity"], chosen["seat_capacity"], chosen["swap_count"]) == (930, 128, 1)
    assert all(c["mounted"]["标准货厢"] >= 1 and 4 <= sum(c["mounted"].values()) <= 5
               for c in stock.candidates())

    full = CarriageStock(_snapshot(garage_capacity=2), {}, cargo_capacity=1000)
    assert [c["id"] for c in full.candidates()] == [full.current_id]


def test_limits_clip_to_stock_and_preserve_unlisted_carriages():
    pool = {"基础客厢": {"mounted": 0, "reserve": 9}, "重型货厢": {"mounted": 1, "reserve": 6}}
    stock = CarriageStock(_snapshot(), pool, cargo_capacity=1000)
    assert {(c["mounted"]["基础客厢"], c["mounted"]["重型货厢"], c["mounted"]["标准货厢"])
            for c in stock.candidates()} == {(1, 2, 1), (1, 1, 1), (2, 1, 1)}
    disabled = CarriageStock(_snapshot(), {"基础客厢": 0}, cargo_capacity=1000)
    assert [c["id"] for c in disabled.candidates()] == [disabled.current_id]


def test_pure_freight_uses_opening_inventory_with_no_user_limits(harness, monkeypatch):
    requests = []

    def planner(**params):
        requests.append(params)
        return {"status": "no_plan", "route": []}

    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", planner)
    run_full(preflight_carriage_snapshot=_snapshot(), auto_sparkling_water=False)
    request, = requests
    assert any(c["mounted"]["基础客厢"] == 2 for c in request["formation_candidates"])
    assert any(c["id"] == request["current_formation_id"] for c in request["formation_candidates"])


def test_incomplete_garage_snapshot_cannot_supply_model_stock():
    snapshot = {**_snapshot(), "garage_used": 3}
    with pytest.raises(ValueError, match="车库盘点不完整"):
        CarriageStock(snapshot, {"基础客厢": 4}, cargo_capacity=1000)


@pytest.mark.parametrize("legacy_protected", [None, {"车长室": 1, "重型货厢": 1, "基础客厢": 1}])
def test_older_inventory_without_the_fourth_carriage_does_not_plan_unloads(legacy_protected):
    snapshot = _snapshot()
    snapshot.pop("protected_carriage_counts")
    if legacy_protected is not None:
        snapshot["protected_carriage_counts"] = legacy_protected

    stock = CarriageStock(snapshot, {}, cargo_capacity=1000)

    assert [c["id"] for c in stock.candidates()] == [stock.current_id]


class _GarageReplay(TrainFormationBrowser):
    def __init__(self, names, *, reported_used=None):
        super().__init__(None, None, SimpleNamespace(sleep=lambda interval: None))
        self.names = names
        self.reported_used = len(names) if reported_used is None else reported_used
        self.left = min(163, self.max_scroll)
        self.selected = False

    @property
    def max_scroll(self):
        return max(0, 92 + (len(self.names) - 1) * 190 - 1160)

    def observe(self, contents):
        self.frame = {"page": VIEW, "all_selected": self.selected, "buttons": {"garage_all": (94, 498)},
                      "garage_used": self.reported_used, "garage_capacity": 12,
                      "garage": [{"point": (x, 617), "name": name} for i, name in enumerate(self.names)
                                 if 80 <= (x := 92 + i * 190 - self.left) <= 1199]}

    def wait(self, message, key, *, contents=False):
        self.observe(contents)
        if key(self.frame) is None:
            self.fail(message)

    def click(self, point):
        self.selected = True

    def pan(self, y, delta, **kwargs):
        assert y == 601
        self.left = min(self.max_scroll, max(0, self.left - delta))


def test_garage_replay_counts_identical_cards_once_from_a_scrolled_position():
    names = ["基础客厢", *["重型货厢"] * 8, "标准客厢"]
    seen, used, capacity = _GarageReplay(names).read_garage()
    assert sorted(seen) == sorted(names)
    assert (used, capacity) == (10, 12)
    assert _GarageReplay([]).read_garage() == ([], 0, 12)


def test_garage_replay_does_not_turn_an_unread_card_into_missing_stock():
    with pytest.raises(StopTaskException, match="仅确认了 7 节"):
        _GarageReplay(["基础客厢"] * 7 + [None]).read_garage()
