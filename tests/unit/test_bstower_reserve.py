"""Stock-aware choices for the final floors with real combat preview shapes."""

import pytest

from plans.resonance_pc.src.actions._bstower_battle import choose_battle
from plans.resonance_pc.src.actions._bstower_reserve import opening_spell_cost, ration_orbs
from plans.resonance_pc.src.actions._bstower_route import _routes


def _held(colors):
    return [{"key": i + 1, "value": value} for i, value in enumerate(colors)]


def _spell(slots, name, damage, hp, loss=0, **fields):
    return dict(slots=slots, recipe=name, total=damage, remainingHp=hp, lethal=False, loss=loss,
                slot=slots[0] if len(slots) == 1 else None) | fields


def _frame(colors, slash, rows, player_hp, maximum, **enemy):
    return {
        "scene": "battle",
        "player": {"hp": player_hp, "max_hp": maximum, "stats": {"atk": 436, "def": 200},
                   "orbCapacity": 24, "orbs": _held(colors)},
        "ui": {"controls": ["turn.slash", "inv.battle", *(f"orb{i}" for i in range(len(colors)))]},
        "preview": {"modes": {"slash": slash}},
        "battle": {"enemy": enemy, "orb_previews": rows, "chosen": []},
    }


def _select(s, slots, forecast):
    modes, battle = s["preview"]["modes"], s["battle"]
    if "slash" in modes:
        battle["slash_preview"] = modes.pop("slash")
    modes["enchanted"] = forecast
    s["ui"]["controls"][0] = "turn.enchanted"
    battle["chosen"] = [{"key": i + 1, "value": k} for i, k in enumerate(slots)]
    battle["orb_previews"] = [r for r in battle["orb_previews"] if len(r["slots"]) == 1
                              or len(r["slots"]) > len(slots) and r["slots"][:len(slots)] == slots]


def _lake():
    # Tier 2, depth 27. Ten light and ten lightning orbs blocked all new drops.
    colors = ["light"] * 10 + ["lightning"] * 10 + ["dark"] * 3 + ["fire"]
    slash = dict(total=375, remainingHp=311, loss=59, lethal=False, stance="ritual")
    rows = [_spell([0], "starGleam", 11, 341, 59), _spell([0, 1], "cure", 24, 341, 59),
            _spell([0, 1, 2, 3, 4], "awakening", 86, 400)]
    return _frame(colors, slash, rows, 360, 1008, type="lakeGod", hp=7666, atk=249)


def test_full_bag_opens_slots_and_follows_the_five_light_cast_to_completion():
    s = _lake()
    for i in range(5):
        assert choose_battle(s) == f"orb{i}"
        _select(s, list(range(i + 1)), dict(remainingHp=341 if i < 4 else 400, total=11, lethal=False))
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("case", ["room", "active", "lethal", "costly", "finish", "free"])
def test_awakening_does_not_override_better_or_unsafe_turns(case):
    s = _lake()
    if case == "room":
        s["player"]["orbs"] = s["player"]["orbs"][:15]
    elif case == "active":
        s["battle"]["enemy"]["regenTurns"] = 1
    elif case == "lethal":
        s["battle"]["orb_previews"][-1]["lethal"] = True
    elif case == "costly":
        s["battle"]["orb_previews"][-1]["loss"] = 40
    elif case == "finish":
        s["preview"]["modes"]["slash"]["battleEnds"] = True
    else:
        s["preview"]["modes"]["slash"].update(loss=0, remainingHp=370)
    assert choose_battle(s) == "turn.slash"


def test_pulses_beat_an_immediate_five_orb_heal_against_magic_resistance():
    s = _lake()
    s["player"].update(hp=387, orbs=_held(["light"] * 21 + ["ice", "lightning", "fire"]))
    s["preview"]["modes"]["slash"].update(remainingHp=297, loss=100)
    s["battle"]["orb_previews"][-1]["remainingHp"] = 427
    s["battle"]["orb_previews"].append(_spell([21, 22, 23], "butterflyDance", 29, 406, 91))
    s["player"]["learned"] = [{"item": {"id": "butterflyDance", "regenRate": 10,
                                        "regenTurns": 3, "sequence": ["ice", "lightning", "fire"]}}]
    assert choose_battle(s) == "orb21"


def _knight():
    slash = dict(total=190, remainingHp=810, loss=0, exposed=True, lethal=False)
    colors = ["dark", "fire", "fire", "fire", "light", "light", "ice", "lightning"]
    rows = [_spell([1, 2, 3], "firePillar", 3341, 810, battleEnds=True),
            _spell([0, 1], "margielaDrain", 1653, 810)]
    s = _frame(colors, slash, rows, 810, 810, type="knight", hp=1736, atk=302, **{"def": 99})
    s["player"]["stats"] = {"atk": 286, "def": 192}
    s["battle"]["ration_orbs"] = True
    return s


def test_two_orbs_and_a_safe_finishing_blow_instead_of_spending_three():
    s = _knight()
    assert choose_battle(s) == "orb0"
    _select(s, [0], dict(remainingHp=810, total=731, lethal=False))
    assert choose_battle(s) == "orb1"
    _select(s, [0, 1], dict(remainingHp=810, total=1653, lethal=False))
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("case", ["plenty", "damage", "risk", "ward", "reserve", "no_finish"])
def test_shorter_cast_cannot_sacrifice_health_a_combat_ward_or_the_only_cure(case):
    s = _knight()
    if case == "plenty":
        s["battle"]["ration_orbs"] = False
    elif case == "damage":
        s["battle"]["orb_previews"][1]["remainingHp"] -= 100
    elif case == "risk":
        s["player"]["hp"] = 300
    elif case == "ward":
        s["battle"]["enemy"]["orbWard"] = 470
    elif case == "reserve":
        s["battle"]["orb_previews"][1]["slots"] = [4, 5]
        s["player"]["learned"] = [{"item": {"id": "cure", "sequence": ["light", "light"]}}]
    else:
        s["battle"]["orb_previews"][1]["total"] = 1200
    assert choose_battle(s) == "orb1"


def test_stock_quota_is_per_vendor_and_the_mabel_gap_does_not_depend_on_shelves():
    shelves = {"merchant": {"orb-ice": {"remaining": 3}, "orb-light": {"remaining": 3}}}
    assert ration_orbs({"floor": 19}, shelves)
    shelves["livia"] = {"orb-light": {"remaining": 2}}
    assert not ration_orbs({"floor": 19}, shelves)
    assert ration_orbs({"floor": 22}, {})
    assert not ration_orbs({"floor": 12}, {})


def test_only_confirmed_board_finishers_receive_a_discount_and_the_orbs_are_not_free():
    p = _knight()["player"]
    hit = {"slots": [1, 2, 3], "total": 1810, "remainingHp": 810}
    tile = {"kind": "enemy", "type": "knight", "hp": 1736, "preview": {"finishers": [hit]}}
    assert opening_spell_cost(tile, p, 880) == 120
    assert opening_spell_cost(dict(tile, guardian=True), p, 880) == 880
    assert opening_spell_cost(dict(tile, hp=1900), p, 880) == 880
    assert opening_spell_cost(tile, dict(p, orbs=p["orbs"][:-1]), 880) == 880
    p["learned"] = [{"item": {"id": "butterflyDance", "sequence": ["ice", "lightning", "fire"]}}]
    assert opening_spell_cost(tile, p, 880) == 880


def test_another_four_orb_kill_can_keep_the_last_requiem():
    p = _knight()["player"]
    p["orbs"] = _held(["dark", "dark", "fire", "fire", "ice", "dark",
                       "fire", "dark", "light", "light", "fire", "ice"])
    p["learned"] = [{"item": {"id": "requiem", "sequence": ["light", "dark", "ice"]}}]
    slash = dict(slots=[0, 1, 5, 7], total=1794, remainingHp=810)
    rift = dict(slots=[2, 3, 0, 1], total=1853, remainingHp=810)
    tile = dict(type="knight", hp=1736, preview={"finishers": [slash]})
    assert opening_spell_cost(tile, p, 880) == 880
    tile["preview"]["finishers"].append(rift)
    assert opening_spell_cost(tile, p, 880) == 160
    frame = _frame([r["value"] for r in p["orbs"]], dict(total=63, remainingHp=810),
                   [dict(r, battleEnds=True, lethal=False) for r in (slash, rift)],
                   810, 810, type="knight", hp=1736, atk=302)
    frame["player"] = p
    assert choose_battle(frame) == "orb2"


@pytest.mark.parametrize("invalid", [
    dict(remainingHp=-1), dict(total=None), dict(lethal=True), dict(battleEnds=False),
    dict(error="pending"), dict(unavailable=True), dict(slots=[1, 1]), dict(slots=[0, 8]),
])
def test_invalid_forecast_cannot_open_a_detour(invalid):
    cast = dict(slots=[1, 2, 3], total=1810, remainingHp=810) | invalid
    tile = dict(type="knight", hp=1736, preview={"finishers": [cast]})
    assert opening_spell_cost(tile, _knight()["player"], 880) == 880


def test_a_corridor_never_receives_the_same_hand_of_orbs_twice():
    tiles = [{"kind": "wall", "can_transit": False} for _ in range(64)]
    for p, kind in enumerate(("empty", "door", "enemy", "enemy", "gem")):
        tiles[p] = {"kind": kind, "can_transit": kind in ("empty", "gem")}
    targets = _routes(tiles, 0, {1: 32, 2: 5, 3: 5, 4: 245}, {2: 600, 3: 500}, 720, {2: 100, 3: 100})
    assert targets[4] == (4, 1, 600)
