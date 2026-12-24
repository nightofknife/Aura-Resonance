"""Deterministic Winter Tower travel, revival and pre-battle inventory decisions."""
from copy import deepcopy

import pytest

from plans.resonance_pc.src.actions._bstower_route import (
    _guardian_setup, _improved, prepare_move, prepare_route, remember_field_action,
)
from plans.resonance_pc.src.actions._bstower_run import TowerRun
from plans.resonance_pc.src.actions._bstower_supply import (
    continue_trip, observe_camps, start_trip,
)


def _frame(depth=22, *, gold=500, hp=600, tonic=0, large=0):
    floor = depth - 1
    camps = sorted({0, 4, 7, 10, 12, floor})
    vendors = [{"floor": 4, "p": 18, "kind": "mabelRest"},
               {"floor": 12, "p": 21, "kind": "mabelRest"},
               {"floor": 7, "p": 15, "kind": "merchant"},
               {"floor": 10, "p": 36, "kind": "polarBear"}]
    tiles = [{"kind": "empty", "can_transit": True, "p": p} for p in range(64)]
    tiles[32]["kind"] = "campfire"
    for vendor in vendors:
        if floor == vendor["floor"]:
            tiles[vendor["p"]]["kind"] = vendor["kind"]
    return {
        "floor": floor, "pos": 33, "scene": "map", "ui": {"controls": ["inv.bag"]},
        "progress": {"deathCount": 0, "deepest": 21},
        "player": {"gold": gold, "hp": hp, "max_hp": 600, "stats": {"atk": 200, "def": 150},
                   "supplies": {"tonics": tonic, "largeTonics": large},
                   "tonic_heal": 180, "large_tonic_heal": 360, "orbCapacity": 16},
        "map": {"campLit": True, "camp_position": 32, "camps": camps, "highest_camp": 21,
                "camp_destinations": [f for f in camps if f != floor],
                "tiles": tiles, "shops": vendors, "vendor_stock": {}},
    }


@pytest.mark.parametrize("change,expected", [
    ("unchanged", "choice1"), ("improved", "choice2"), ("other", "choice2"),
    ("disabled_cancel", "challengeClose"),
])
def test_challenge_popup_obeys_the_same_retry_limit_as_the_map(change, expected):
    s = _frame(depth=9)
    s["map"]["tiles"][33].update(kind="enemy", type="dullEagle", guardian=True)
    s["pos"] = 41
    run = TowerRun(None, None, "")
    lost = (_guardian_setup(s["player"]), None)
    run.route_state["failures"] = {(8, 33, "dullEagle"): [lost, lost]}
    if change == "improved":
        s["player"]["stats"]["def"] += 4
    # The confirmation is visible before a map guardian battle begins.
    target = 34 if change == "other" else 33
    s["ui"] = {"controls": ["challengeClose", "choice1", "choice2"], "inspected": target, "choices": [
        {"index": 1, "label": "cancel", "disabled": change == "disabled_cancel"},
        {"index": 2, "label": "confirmBossChallenge", "action": {"kind": "acceptChallenge", "p": target}},
    ]}
    assert run.plan(s) == expected
    assert not s.get("blocked_guardian")


@pytest.mark.parametrize("dismiss", [True, False])
def test_no_repeat_fight_when_the_same_undamaged_monster_is_already_selected(dismiss):
    s = _frame(depth=9)
    s["map"]["tiles"][0].update(kind="enemy", type="vultureBug", hp=400)
    s["map"]["tiles"][1]["anchor"] = 0
    run = TowerRun(None, None, "")
    lost = (_guardian_setup(s["player"]), 400)
    run.route_state["failures"] = {(8, 0, "vultureBug"): [lost, lost]}
    s["ui"] = {"encounter": 1, "controls": ["fight", "retreat"]}
    if dismiss:
        s["ui"]["controls"].append("dismissEncounter")
    assert run.plan(s) == ("dismissEncounter" if dismiss else None)
    assert s.get("blocked_guardian") == (None if dismiss else "vultureBug")


@pytest.mark.parametrize("offer", [
    {"price": 30, "remaining": 0},
    {"price": 30, "remaining": 2, "locked": True},
    {"price": 501, "remaining": 2},
])
def test_never_travel_for_sold_out_locked_or_unaffordable_stock(offer):
    s, state = _frame(), {}
    s["map"]["vendor_stock"] = {"mabelRest": {"tonic": offer}}
    observe_camps(s, state)
    assert not start_trip(s, state, "guard", 22)
    assert "target_floor" not in s


def test_native_travel_options_win_over_the_list_of_lit_camps():
    s, state = _frame(), {}
    s["map"]["camp_destinations"] = [7]
    s["map"]["vendor_stock"] = {
        "merchant": {"tonic": {"price": 30, "remaining": 1}},
        "mabelRest": {"largeTonic": {"price": 60, "remaining": 3}},
    }
    observe_camps(s, state)
    assert start_trip(s, state, "guard", 22)
    assert s["target_floor"] == 7


def test_crow_unlock_uses_real_progress_not_next_floor_and_rechecks_inventory():
    s, state = _frame(depth=18, gold=0), {}
    s["map"]["shops"].append({"floor": 14, "p": 1, "kind": "whiteCrow"})
    s["map"]["camp_destinations"].append(14)
    s["player"]["supplies"]["candies"] = 52
    s["progress"]["deepest"] = 17
    shield = {"price": 49, "depth": 19, "locked": True}
    s["map"]["vendor_stock"] = {"whiteCrow": {"neroShield": shield}}
    observe_camps(s, state)
    assert not start_trip(s, state, "exit", 19)
    shield["locked"] = False
    assert not start_trip(s, state, "exit", 19)
    s["progress"]["deepest"] = 18
    assert start_trip(s, state, "exit", 19)
    assert s["target_floor"] == 14
    shield["owned"] = True
    state = {}
    observe_camps(s, state)
    assert not start_trip(s, state, "exit", 19)


def test_shared_inventory_is_visited_once_then_return_to_original_camp():
    start, state = _frame(), {}
    start["map"]["vendor_stock"] = {"mabelRest": {"tonic": {"price": 30, "remaining": 1}}}
    observe_camps(start, state)
    assert start_trip(start, state, "guard", 22)
    assert start["target_floor"] == 12

    away = _frame(13)
    continue_trip(away, state)
    assert away["supply_store"] == 21 and away["supply_depth"] == 22
    shopping = _frame(13)
    shopping["ui"]["vendor"] = "mabelRest"
    continue_trip(shopping, state)
    # Even a failed purchase should not send us to depth 5 for the same stock.
    leaving = _frame(13)
    leaving["map"]["camp_destinations"] = []  # player still standing at the shop
    continue_trip(leaving, state)
    assert leaving["target_floor"] == 21
    home = _frame()
    continue_trip(home, state)
    assert "trip" not in state and not start_trip(home, state, "guard", 22)


def test_leave_guardian_square_to_restock_then_check_actual_camp_options():
    s, state = _frame(depth=18), {}
    s["map"]["vendor_stock"] = {"mabelRest": {"tonic": {"price": 30, "remaining": 4}}}
    s["map"]["camp_destinations"] = []
    s["map"]["tiles"][39]["kind"] = "up"
    prepare_route(s, state)
    assert prepare_move(s, state, "cell39") == "cell32"
    assert s["target_floor"] == 12

    at_camp = deepcopy(s)
    at_camp["pos"] = at_camp["map"]["camp_position"]
    del at_camp["target_floor"]
    continue_trip(at_camp, state)
    assert "trip" not in state and "target_floor" not in at_camp
    assert not start_trip(at_camp, state, "guard", 18)


def test_use_available_full_heal_when_tonic_stock_is_gone():
    s, state = _frame(hp=120, gold=40), {}
    s["player"].update(mabel_heal_cost=40, mabel_heals_left=1)
    s["map"]["vendor_stock"] = {"mabelRest": {"tonic": {"price": 30, "remaining": 0}}}
    observe_camps(s, state)
    assert start_trip(s, state, "guard", 22)
    assert s["target_floor"] == 12
    other = _frame(hp=120, gold=40)
    other["player"].update(mabel_heal_cost=40, mabel_heals_left=0)
    assert not start_trip(other, state, "exit", 23)


def test_free_watch_trip_opens_chest_then_takes_revealed_item_before_returning():
    s, state = _frame(depth=25, gold=0), {}
    s["map"]["watch"] = {"floor": 10, "p": 44}
    s["player"]["rabbitKey"] = True
    observe_camps(s, state)
    assert start_trip(s, state, "guard", 25) and s["target_floor"] == 10
    for kind, has_key in (("nordenWatch", True), ("rabbitDrop", False)):
        away = _frame(11, gold=0)
        away["map"]["watch"] = s["map"]["watch"]
        away["player"]["rabbitKey"] = has_key
        away["map"]["tiles"][44].update(kind=kind, id="rabbitWatch" if not has_key else None)
        observe_camps(away, state)
        continue_trip(away, state)
        assert away["supply_store"] == 44 and "target_floor" not in away
    leaving = _frame(11, gold=0)
    leaving["map"]["camp_destinations"] = []
    leaving["player"]["supplies"]["watches"] = 1
    observe_camps(leaving, state)
    continue_trip(leaving, state)
    assert leaving["target_floor"] == 24


def test_prepare_before_challenge_but_use_free_potion_without_opening_a_bag():
    s, state = _frame(hp=300, gold=0, tonic=2), {}
    s["map"]["tiles"][35].update(kind="enemy", guardian=True, type="oldKing")
    s["map"]["tiles"][34].update(kind="potion")
    prepare_route(s, state)
    assert prepare_move(s, state, "cell35") == "cell34"
    assert s["field_recovery"] and s["prepare_guardian"]


def test_do_not_reopen_unusable_bag_and_reset_after_material_change():
    s, state = _frame(hp=240, tonic=2), {}
    s["prepare_guardian"] = True
    remember_field_action(s, state, "inv.bag")
    menu = _frame(hp=240, tonic=2)
    menu.update(scene="menu", ui={"menu": "inventory"})
    prepare_route(menu, state)
    assert menu["prepare_guardian"]
    remember_field_action(menu, state, "inv.close")
    again = _frame(hp=240, tonic=2)
    prepare_route(again, state)
    assert again["skip_field_heal"]
    changed = _frame(hp=180, tonic=2)
    prepare_route(changed, state)
    assert not changed.get("skip_field_heal")


def test_inferior_post_revive_stock_is_not_an_upgrade():
    before = _frame(hp=420, tonic=4)["player"]
    after = deepcopy(before)
    after["hp"] = 600
    after["supplies"]["tonics"] = 0
    assert not _improved(after, _guardian_setup(before))
    after["stats"]["def"] += 6
    assert _improved(after, _guardian_setup(before))


def test_retry_only_credits_an_additional_cast_with_the_existing_recovery_intact():
    before = _frame(depth=27, tonic=2)["player"]
    colors = ["ice", "fire", "lightning", "fire", "lightning", "lightning", "light", "light"]
    before["orbs"] = [{"value": color} for color in colors]
    before["learned"] = [{"item": {"id": "butterflyDance", "sequence": ["ice", "lightning", "fire"]}},
                         {"item": {"id": "cure", "sequence": ["light", "light"]}}]
    failed = _guardian_setup(before)
    after = deepcopy(before)
    after["orbs"].reverse()
    assert not _improved(after, failed)
    after["orbs"][0]["value"] = "ice"  # Lose the only Cure.
    assert not _improved(after, failed)
    after["orbs"][0]["value"] = "light"
    after["orbs"][2]["value"] = "ice"  # Now there are two complete Butterfly Dances.
    assert _improved(after, failed)
    assert not _improved(before, _guardian_setup(after))
    after["supplies"]["tonics"] = 0
    assert not _improved(after, failed)


def test_retry_compares_the_actual_restoration_of_each_tonic_size():
    before = _frame(hp=600, large=1)["player"]
    before.update(tonic_heal=180, large_tonic_heal=270)
    after = deepcopy(before)
    after["supplies"].update(largeTonics=0, tonics=2)
    assert _improved(after, _guardian_setup(before))
    assert not _improved(before, _guardian_setup(after))


def test_a_revival_sweep_cannot_disable_resupply_at_the_failed_guardian():
    s, state = _frame(), {"sweep_to": 21, "deaths": 1}
    s["progress"]["deathCount"] = 1
    s["map"]["vendor_stock"] = {"polarBear": {"largeTonic": {"price": 60, "remaining": 2}}}
    s["map"]["tiles"][35].update(kind="enemy", type="oldKing", guardian=True)
    prepare_route(s, state)
    assert "sweep" not in s
    assert prepare_move(s, state, "cell35") == "cell32"
    assert s["target_floor"] == 10


@pytest.mark.parametrize("kind,enemy", [
    ("enemy", {"type": "dullEagle", "guardian": True}),
    ("enemy", {"type": "stormBug"}),
    ("up", {"type": "miranda", "portalChallenge": "accepted"}),
    ("mabelRest", {"type": "ashMabel", "ashTrial": True}),
])
def test_same_enemy_twice_without_growth_requires_a_new_plan(kind, enemy):
    base, state = _frame(gold=0, tonic=2), {}
    tile = base["map"]["tiles"][34]
    tile.update(kind=kind, can_transit=False)
    if kind == "up":
        tile.update(base_kind="enemy")
    elif kind == "mabelRest":
        base["map"]["terminalRoom"] = "ash"
    else:
        tile.update(enemy)
    for attempt in range(2):
        base["progress"]["deathCount"] = attempt
        before = deepcopy(base)
        prepare_route(before, state)
        assert not before.get("defer_guardians")
        fight = deepcopy(base)
        fight.update(scene="battle", battle={"p": 34, "enemy": dict(enemy)})
        prepare_route(fight, state)
        # Spending supplies during the fight must not lower the saved baseline.
        fight["player"]["supplies"]["tonics"] = 0
        if kind == "mabelRest":
            fight["battle"]["enemy"] = {"type": "lakeGod"}
        prepare_route(fight, state)
        dead = deepcopy(base)
        dead.update(scene="death")
        dead["player"]["hp"] = 0
        prepare_route(dead, state)
        prepare_route(dead, state)
    base["progress"]["deathCount"] = 2
    retry = deepcopy(base)
    prepare_route(retry, state)
    assert retry["defer_guardians"] == {34: enemy["type"]}
    improved = deepcopy(base)
    improved["player"]["stats"]["def"] += 4
    prepare_route(improved, state)
    assert not improved.get("defer_guardians")
    if kind == "mabelRest":
        base["progress"]["rushCleared"] = True
        prepare_route(base, state)
        assert not base.get("defer_guardians")
