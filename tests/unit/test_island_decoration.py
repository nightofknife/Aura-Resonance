import pytest

from plans.resonance_pc.src.actions.island_decoration_pc_actions import (
    ISLAND_CONFIGS,
    PRESETS,
    _shopping_rows,
    run_island_decoration,
)


def _stock(furniture_id, *, available=0, placed=None, can_store=True):
    return {
        "furniture_id": furniture_id, "available": available, "placed_by_room": placed or {},
        "can_store": can_store,
    }


def _summary(stock):
    return {
        "status": "ready",
        "islands": [{"config_id": config, "room_id": f"room-{number}"}
                    for number, config in enumerate(ISLAND_CONFIGS[:3], 1)],
        "inventory": stock,
    }


class Shop:
    def __init__(self, stock):
        self.stock = stock
        self.buys = []
        self.sells = []
        self.listed_types = []

    def read_island_shop_page(self):
        return {"status": "ready", "page": "shop"}

    def read_island_inventory_summary(self):
        return _summary(self.stock)


def _run(shop, *, operation="restock", preset="garbage", islands=(1, 2, 3), recycle_enabled=False):
    return run_island_decoration(shop, operation=operation, preset=preset, islands=islands,
                                 recycle_enabled=recycle_enabled, checkpoint=lambda: None)


def test_preset_purchasable_totals_and_selected_rooms():
    rooms = {n: f"room-{n}" for n in range(1, 7)}
    for preset, expected in (("garbage", 587), ("non_garbage", 217)):
        rows = _shopping_rows({}, rooms, preset)
        assert sum(row["target"] for row in rows if row["commodity_id"] is not None) == expected

    aquarium = 81300560
    stock = {aquarium: _stock(aquarium, available=2, placed={"room-1": 3, "room-2": 40, "room-3": 50})}
    shop = Shop(list(stock.values()))
    shop.buy_island_commodity = lambda **_: {"status": "blocked", "reason": "commodity_locked"}
    result = _run(shop, islands=(1, 3, 6))
    row = next(row for row in result["rows"] if row["furniture_id"] == aquarium)
    assert result["islands"] == [1, 3]
    assert (row["target"], row["owned"], row["remaining"]) == (114, 55, 59)


def test_restock_retries_at_shop_limit_and_moves_to_another_commodity():
    rooms = {1: "room-1", 2: "room-2"}
    tank, toilet = 81300561, 81300450
    stock = [_stock(row["furniture_id"], available=row["target"])
             for row in _shopping_rows({}, rooms, "non_garbage") if row["furniture_id"] not in (tank, toilet)]
    shop = Shop(stock)
    tank_bought = 0

    def buy(*, commodity_id, quantity, expected_furniture_id):
        nonlocal tank_bought
        shop.buys.append((commodity_id, quantity, expected_furniture_id))
        if expected_furniture_id == tank and quantity > 3 and not tank_bought:
            return {"status": "blocked", "reason": "quantity_unavailable", "max_quantity": 3}
        if expected_furniture_id == tank and tank_bought:
            return {"status": "blocked", "reason": "insufficient_balance"}
        if expected_furniture_id == tank:
            tank_bought += quantity
        return {
            "status": "confirmed", "quantity": quantity, "furniture_id": expected_furniture_id,
            "instance_ids": [f"new-{i}" for i in range(quantity)],
            "expected_wallet_delta": {"gold": -1000 * quantity, "vouchers": -10 * quantity},
        }

    shop.buy_island_commodity = buy
    result = _run(shop, preset="non_garbage", islands=(1, 2))
    assert result["success"] and result["status"] == "partial"
    assert result["bought"] == 5 and result["wallet_delta"] == {"gold": -5000, "vouchers": -50}
    assert shop.buys[:2] == [(40201208, 14, tank), (40201208, 3, tank)]
    assert shop.buys[-1] == (40200944, 2, toilet)
    tank_row = next(row for row in result["rows"] if row["furniture_id"] == tank)
    assert tank_row["remaining"] == 11 and tank_row["reason"] == "insufficient_balance"


def test_recycle_requires_opt_in_and_stops_at_unconfirmed_exact_instance():
    # Common, annex-only, alternate preset, placed-only, and an immovable item.
    shop = Shop([_stock(81300426, available=10), _stock(81300397, available=1),
                 _stock(81300561, available=3), _stock(81300411, placed={"room-2": 1}),
                 _stock(81300441, available=2, can_store=False)])

    def instances(furniture_id):
        shop.listed_types.append(furniture_id)
        return {"status": "ready", "instance_ids": ["first", "second", "third"]}

    def sell(*, instance_id):
        shop.sells.append(instance_id)
        if instance_id == "second":
            return {"status": "pending", "request_id": "pending-sale"}
        return {"status": "confirmed", "furniture_id": 81300561, "instance_ids": [instance_id],
                "expected_wallet_delta": {"gold": 800, "vouchers": 8}}

    shop.read_island_stored_instances = instances
    shop.sell_island_instance = sell
    denied = _run(None, operation="recycle")
    assert denied["reason"] == "recycle_disabled"
    result = _run(shop, operation="recycle", islands=(), recycle_enabled=True)
    assert not result["success"] and result["request_id"] == "pending-sale"
    assert result["sold"] == 1 and result["wallet_delta"] == {"gold": 800, "vouchers": 8}
    assert shop.listed_types == [81300561] and shop.sells == ["first", "second"]


def test_locked_selected_islands_make_no_trades():
    shop = Shop([])
    result = _run(shop, islands=(5, 6))
    assert result["success"] and result["status"] == "nothing_to_do"
    assert result["islands"] == [] and not shop.buys and not shop.sells


def test_previous_trade_is_reconciled_before_counting_new_stock():
    shop = Shop([])
    shop.read_island_shop_page = lambda: {"status": "ready", "page": "shop", "pending_request_id": "old"}
    shop.read_island_inventory_summary = lambda: pytest.fail("Used inventory before reconciling a trade")
    shop.read_island_shop_trade = lambda _: {"status": "pending"}
    assert _run(shop)["request_id"] == "old"
    shop.read_island_shop_trade = lambda _: {"status": "confirmed"}
    shop.read_island_inventory_summary = lambda: _summary([])
    assert _run(shop, islands=(6,))["status"] == "nothing_to_do"


def test_shop_host_requires_recycle_opt_in():
    from packages.resonance_desktop_host.tasks import prepare_tool

    class Settings:
        def input_bridge_enabled(self):
            return True

    with pytest.raises(ValueError, match="请先开启一键回收"):
        prepare_tool(Settings(), "island_decoration", "recycle", {"islands": [1]})
    request = prepare_tool(Settings(), "island_decoration", "recycle",
                           {"preset": "garbage", "islands": [1], "recycle_enabled": True})
    assert request.task_ref.endswith(":recycle_island_decoration_pc")
    assert request.inputs == {"preset": "garbage", "islands": [1], "recycle_enabled": True}


def test_desktop_persists_island_selection_without_recycle_enable(tmp_path):
    from packages.resonance_desktop_host.settings import Settings

    settings = Settings(tmp_path)
    assert settings.get("tools", "island_decoration") == {
        "preset": "non_garbage", "islands": [1, 2, 3, 4, 5, 6],
    }
    settings.save("tools", {"preset": "garbage", "islands": [4, 1], "recycle_enabled": True}, "island_decoration")
    assert Settings(tmp_path).get("tools", "island_decoration") == {"preset": "garbage", "islands": [1, 4]}


def test_incomplete_restock_still_arranges_available_main_island_furniture():
    from plans.resonance_pc.src.actions._island_arrangement import plan_available_furniture

    chair, tank, fixed_id = 81300537, 81300560, 81300441
    snapshot = {
        "status": "ready", "room_id": "room-1", "revision": 2, "unsaved": False,
        "floor_width": 30, "floor_depth": 15, "cell_width": 2, "cell_depth": 2,
        "inventory": [
            {"furniture_id": chair, "available": 1, "width": 1, "depth": 1, "removable": True},
            {"furniture_id": tank, "available": 2, "width": 2, "depth": 2, "removable": True},
        ],
        "placements": [
            {"instance_id": "400", "furniture_id": fixed_id, "x": 21, "y": 0, "width": 9, "depth": 9, "removable": False},
        ],
    }
    proposed, missing, _ = plan_available_furniture(snapshot, PRESETS["non_garbage"], main=True)
    assert proposed == [
        {"furniture_id": chair, "x": 1, "y": 12},
        {"furniture_id": tank, "x": 0, "y": 8},
        {"furniture_id": tank, "x": 0, "y": 8, "layer": 1},
    ]
    assert any(row["furniture_id"] == tank and row["quantity"] == 22 for row in missing)

    shop = Shop([_stock(chair, available=1), _stock(tank, available=2)])
    panel = "island"
    def read_page():
        return {"status": "ready", "page": panel}
    def open_shop():
        nonlocal panel
        panel = "shop"
        return read_page()
    def close_shop():
        nonlocal panel
        panel = "island"
        return read_page()
    shop.read_island_shop_page = read_page
    shop.open_island_decoration_shop = open_shop
    shop.close_island_decoration_shop = close_shop
    shop.buy_island_commodity = lambda **_: {"status": "blocked", "reason": "insufficient_balance"}
    shop.read_island_inventory = lambda: snapshot
    shop.close_island_editor = lambda **_: {"status": "closed"}

    def arrange(*, room_id, revision, placements):
        assert (room_id, revision, placements) == ("room-1", 2, proposed)
        return {"status": "submitted", "operation_id": 17}

    shop.arrange_island = arrange
    saved = [dict(row, instance_id=str(i), z=row.get("layer", 0)) for i, row in enumerate(proposed)]

    def placement_status(operation_id):
        snapshot["placements"].extend(
            dict(row, stack_size=2) if row["furniture_id"] == tank else row for row in saved
        )
        return {"status": "applied", "operation_id": operation_id, "placed": saved}

    shop.read_island_placement_status = placement_status
    result = run_island_decoration(shop, operation="restock", preset="non_garbage", islands=[1],
                                  arrange=True, checkpoint=lambda: None)
    assert result["success"] and result["status"] == "partial"
    for row in missing:
        row["message"] = "库存不足"
    assert result["bought"] == 0 and result["arrangements"] == [
        {"island": 1, "placed": saved, "moved": [], "stored": [], "missing": missing, "status": "applied",
         "save_operation_id": 17, "save_verified": True},
    ]


def test_plan_moves_the_nonstorable_garbage_station_by_instance():
    from plans.resonance_pc.src.actions._island_arrangement import plan_available_furniture

    snapshot = {"floor_width": 30, "floor_depth": 15, "cell_width": 2, "cell_depth": 2,
                "inventory": [], "placements": [
        {"name": "海岛垃圾站", "furniture_id": 81300505, "instance_id": "301", "x": 16, "y": 13,
         "width": 3, "depth": 2, "movable": True, "removable": False},
        {"name": "海岛管理处", "furniture_id": 81300441, "instance_id": "302", "x": 21, "y": 0,
         "width": 9, "depth": 9, "movable": False, "removable": False},
    ]}
    plan, _, _ = plan_available_furniture(snapshot, PRESETS["non_garbage"], main=True)
    assert plan == [{"instance_id": "301", "furniture_id": 81300505, "x": 10, "y": 13}]


@pytest.mark.parametrize("annex", (None, "garbage", "non_garbage"))
def test_island_layouts_cover_the_grid_and_match_preset_quantities(annex):
    from plans.resonance_pc.src.actions._island_arrangement import _ANNEX_LAYOUTS, _MAIN_LAYOUT

    layout = _MAIN_LAYOUT if annex is None else _ANNEX_LAYOUTS[annex]
    grid = layout["grid"]
    floor = {(x, y) for x in range(grid["width"]) for y in range(grid["depth"])}
    occupied = set()
    target_counts = {}
    for row in layout["furniture"]:
        w, d = row["footprint"]
        for x, y in row["positions"]:
            cells = {(column, line) for column in range(x, x + w) for line in range(y, y + d)}
            assert cells <= floor and occupied.isdisjoint(cells), row["name"]
            occupied.update(cells)
        target_counts[row["furniture_id"]] = len(row["positions"]) * row.get("stack_height", 1)
    for row in layout["built_in"]:
        x, y = row["position"]
        w, d = row["footprint"]
        cells = {(column, line) for column in range(x, x + w) for line in range(y, y + d)}
        if row["mode"] == "outside_design_area":
            assert floor.isdisjoint(cells)
        else:
            assert cells <= floor and occupied.isdisjoint(cells), row["name"]
            occupied.update(cells)
    assert occupied == floor
    for preset_name in layout["presets"]:
        preset = PRESETS[preset_name]
        counts = {entry.furniture_id: entry.main if annex is None else entry.annex for entry in preset}
        assert {furniture_id: count for furniture_id, count in counts.items() if count} == target_counts


def test_preparation_keeps_existing_stack_layers_and_final_plan_completes_the_stack():
    from plans.resonance_pc.src.actions._island_arrangement import plan_available_furniture

    tank = 81300560
    retained = [{"furniture_id": tank, "x": 4, "y": 8, "layer": layer, "removable": True} for layer in (0, 1)]
    snapshot = {"floor_width": 30, "floor_depth": 15, "cell_width": 2, "cell_depth": 2,
                "placements": retained, "inventory": [
        {"furniture_id": tank, "available": 1, "width": 2, "depth": 2, "removable": True},
    ]}
    kept, _, _ = plan_available_furniture(snapshot, PRESETS["garbage"], main=True, existing_only=True)
    filled, _, _ = plan_available_furniture(snapshot, PRESETS["garbage"], main=True)
    assert [row.get("layer", 0) for row in kept] == [0, 1]
    assert [row.get("layer", 0) for row in filled] == [0, 1, 2]
    assert {(row["x"], row["y"]) for row in filled} == {(4, 8)}


def test_wrong_furniture_is_reusable_and_does_not_displace_the_preset():
    from plans.resonance_pc.src.actions._island_arrangement import plan_available_furniture

    noodle_stand = 81300429
    snapshot = {"floor_width": 30, "floor_depth": 15, "cell_width": 2, "cell_depth": 2,
                "blocked_floor_cells": [], "placements": [
                    {"furniture_id": 81300428, "x": 6, "y": 4, "removable": True},
                    {"furniture_id": noodle_stand, "x": 0, "y": 4, "removable": True},
                ], "inventory": [
                    {"furniture_id": noodle_stand, "available": 0, "width": 6, "depth": 5, "removable": True},
                ]}
    preset = tuple(entry for entry in PRESETS["non_garbage"] if entry.furniture_id == noodle_stand)
    plan, missing, _ = plan_available_furniture(snapshot, preset, main=True)
    assert plan == [{"furniture_id": noodle_stand, "x": 6, "y": 4}]
    assert not missing

    snapshot["blocked_floor_cells"] = [{"x": 6, "y": 4}]
    plan, missing, _ = plan_available_furniture(snapshot, preset, main=True)
    assert not plan
    assert missing == [{"furniture_id": noodle_stand, "quantity": 1, "reason": "preset_position_unavailable"}]


def test_arrangement_returns_off_preset_furniture_even_when_no_preset_item_can_be_placed():
    from plans.resonance_pc.src.actions._island_arrangement import arrange_available_islands

    shop = Shop([])
    shop.read_island_shop_page = lambda: {"status": "ready", "page": "island"}
    snapshot = {
        "status": "ready", "room_id": "room-1", "revision": 2, "unsaved": False,
        "floor_width": 30, "floor_depth": 15, "cell_width": 2, "cell_depth": 2,
        "placements": [{"instance_id": "501", "furniture_id": 81300410, "x": 6, "y": 4, "removable": True}],
        "inventory": [],
    }
    shop.read_island_inventory = lambda: snapshot
    shop.close_island_editor = lambda **_: {"status": "closed"}

    def arrange(*, room_id, revision, placements):
        assert (room_id, revision, placements) == ("room-1", 2, [])
        return {"status": "submitted", "operation_id": 17}

    shop.arrange_island = arrange

    def placement_status(operation_id):
        snapshot["placements"] = []
        return {"status": "applied", "operation_id": operation_id, "stored": ["501"]}

    shop.read_island_placement_status = placement_status
    report = []
    assert arrange_available_islands(shop, {1: "room-1"}, PRESETS["non_garbage"], report, lambda: None) is None
    assert report[0]["status"] == "applied" and report[0]["save_verified"] is True


def test_save_readback_detects_an_unstacked_aquarium(monkeypatch):
    from plans.resonance_pc.src.actions import _island_arrangement

    placed = [
        {"instance_id": str(layer), "furniture_id": 81300560, "x": 0, "y": 8, "z": layer}
        for layer in range(3)
    ]
    monkeypatch.setattr(_island_arrangement, "_open_editor", lambda *_: {
        "status": "ready", "placements": [dict(item, stack_size=1) for item in placed],
    })
    result = _island_arrangement.verify_saved_island(object(), "room-1", {"placed": placed}, lambda: None)
    assert result == {"status": "blocked", "reason": "island_saved_stack_mismatch"}
