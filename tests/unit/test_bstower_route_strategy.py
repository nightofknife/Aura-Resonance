"""Winter Tower decisions on small corridors embedded in a native 8 by 8 board."""

import pytest

from plans.resonance_pc.src.actions._bstower_events import choose_event
from plans.resonance_pc.src.actions._bstower_route import (
    _battle_cost, _defense_priority, _free_heal_available, _free_heal_target, _route_locks,
    choose_route, prepare_route,
)
from plans.resonance_pc.src.actions._bstower_run import TowerRun


def _board(strategy="balanced", *, hp=100, depth=6, tonics=10, **fields):
    tiles = [{"kind": "wall", "can_transit": False} for _ in range(64)]
    s = {
        "scene": "map", "ui": {}, "strategy": strategy, "floor": depth - 1, "pos": 0, "progress": {},
        "player": {"hp": hp, "max_hp": 100, "keys": {}, "supplies": {"tonics": tonics}},
        "map": {"tiles": tiles, "gateOpen": True, "gate_ready": True, "exit": 1, **fields},
    }
    _place(s, 0, "empty")
    _place(s, 1, "up")
    return s


def _place(s, p, kind, **fields):
    walk = kind in {"empty", "key", "potion", "gem", "orbCase", "orb", "altar"}
    s["map"]["tiles"][p] = {"kind": kind, "p": p, "can_transit": walk, **fields}


def _enemy(s, p, loss, gold=20, **fields):
    hp = s["player"]["hp"]
    slash = {"battleEnds": True, "loss": loss, "remainingHp": max(0, hp - loss), "lethal": loss >= hp}
    _place(s, p, "enemy", gold=gold, preview={"modes": {"slash": slash}}, **fields)


def test_full_bag_seeks_a_second_healing_cast_and_swaps_the_surplus_color():
    s = _board(depth=27, terminalRoom="ash")
    _place(s, 1, "mabelRest")
    colors = ["light"] * 9 + ["lightning"] * 7 + ["fire"] * 4 + ["dark"] * 3 + ["ice"]
    books = {"butterflyDance": ["ice", "lightning", "fire"], "banner": ["light", "light", "ice"],
             "awakening": ["light"] * 5, "cinderRift": ["fire", "fire", "dark", "dark"]}
    s["player"].update(orbCapacity=24, orbs=[dict(key=i + 1, value=c) for i, c in enumerate(colors)],
                       learned=[dict(value=k, item=dict(id=k, sequence=v)) for k, v in books.items()])
    _place(s, 8, "orb", element="ice")
    assert choose_route(s) == "cell8"
    rows = [dict(index=i + 1, action=dict(kind="replaceGroundOrb", p=8, slot=i)) for i in range(24)]
    s["ui"] = {"choices": rows + [dict(index=25, label="leaveOrb")],
               "controls": [f"choice{i + 1}" for i in range(25)]}
    assert choose_event(s) == "choice10"
    s["player"]["orbs"][9]["value"] = "ice"
    s["map"]["tiles"][8]["element"] = "lightning"
    assert choose_event(s) == "choice25"
    s["ui"] = {}
    assert choose_route(s) == "cell1"


@pytest.mark.parametrize("strategy", ["balanced", "fast"])
def test_free_light_completes_the_first_star_rain_without_trading_back(strategy):
    # The high-tier fourth floor had one light next to a full pack.
    s = _board(strategy, depth=4)
    s["difficulty_index"] = 4
    colors = ["ice", "ice", "light", "light", "fire", "fire", "dark", "lightning"]
    sequence = ["light", "light", "light", "dark", "ice"]
    s["player"].update(orbCapacity=8, orbs=[dict(key=i + 1, value=c) for i, c in enumerate(colors)],
                       learned=[dict(value="starRain", item=dict(id="starRain", sequence=sequence))])
    _place(s, 8, "orb", element="light")
    assert choose_route(s) == "cell8"
    rows = [dict(index=i + 1, action=dict(kind="replaceGroundOrb", p=8, slot=i)) for i in range(8)]
    s["ui"] = {"choices": rows, "controls": [f"choice{i + 1}" for i in range(8)]}
    assert choose_event(s) in {"choice1", "choice2", "choice5", "choice6"}
    s["ui"] = {}
    s["player"]["orbs"][0]["value"] = "light"
    _place(s, 8, "orb", element="ice")
    assert choose_route(s) == "cell1"
    s["player"]["orbs"][0]["value"] = "ice"
    _place(s, 8, "orb", element="light")
    s["player"]["learned"].clear()
    assert choose_route(s) == "cell1"


def test_no_orb_exchange_after_the_last_fight():
    s = _board(depth=28, terminalRoom="blood")
    s["player"].update(orbCapacity=24, orbs=[dict(key=i + 1, value="lightning") for i in range(24)])
    _place(s, 8, "orb", element="fire")
    assert choose_route(s) == "cell1"


@pytest.mark.parametrize("strategy", ["balanced", "fast", "rewards"])
def test_eye_rescue_skips_combat_loot_and_unequipped_gear_only_after_clear(strategy):
    s = _board(strategy, hp=5, depth=28, terminalRoom="blood", exit=2)
    _place(s, 1, "ironMaiden")
    _place(s, 2, "up")
    _place(s, 8, "potion")
    _place(s, 9, "orb", element="fire")
    _place(s, 16, "gem", color="blue", gem_gain=3)
    s["player"].update(orbCapacity=25, gear=[{"item": {"slot": "weapon", "id": "sword", "atk": 90}}])
    s["ui"]["controls"] = ["gear.weapon", "inv.bag", "cell1", "cell2", "cell8"]
    run = TowerRun(None, None, "")
    run.options["strategy"] = strategy
    assert run.plan(s) == "cell1"
    _place(s, 1, "empty")
    assert run.plan(s) == "cell2"
    _enemy(s, 17, 30, guardian=True, type="abyssEye")
    assert run.plan(s) == "inv.bag"
    s["player"]["hp"] = 100
    assert run.plan(s) == "gear.weapon"


def test_full_bag_does_not_break_its_last_spell_for_another_color():
    s = _board(depth=26)
    s["player"].update(orbCapacity=4, orbs=[dict(key=i + 1, value="dark") for i in range(4)],
                       learned=[dict(value="blackSlash", item=dict(id="blackSlash", sequence=["dark"] * 4))])
    _place(s, 8, "orb", element="ice")
    assert choose_route(s) == "cell1"
    s["player"]["orbCapacity"] = 5
    assert choose_route(s) == "cell8"


def test_fast_route_collects_accessible_candy_until_the_shield_is_funded():
    s = _board("fast", depth=11)
    _place(s, 8, "empty")
    _place(s, 16, "empty")
    _place(s, 24, "rabbitDrop", id="candy", can_transit=True)
    s["player"]["supplies"]["candies"] = 48
    assert choose_route(s) == "cell24"
    s["player"]["supplies"]["candies"] = 49
    assert choose_route(s) == "cell1"
    s["player"]["supplies"]["candies"] = 0
    s["player"]["gear"] = [{"value": "neroShield"}]
    assert choose_route(s) == "cell1"
    s["player"]["gear"] = []
    _enemy(s, 16, 65)
    assert choose_route(s) == "cell1"


def test_fast_route_takes_missing_ingredients_on_an_empty_bag_before_leaving():
    s = _board("fast", depth=14)
    s["player"].update(orbs=[], orbCapacity=17)
    for pos in range(8, 56, 8):
        _place(s, pos, "empty")
    _place(s, 56, "orb", element="dark")
    assert choose_route(s) == "cell56"
    s["player"]["orbs"] = [{"key": i + 1, "value": "dark"} for i in range(7)]
    assert choose_route(s) == "cell1"


@pytest.mark.parametrize("kind", ["fallenHero", "karlLetter"])
def test_fast_high_tier_searches_nearby_rewards_before_the_late_smith(kind):
    s = _board("fast", depth=17)
    s["difficulty_index"] = 4
    _place(s, 8, "empty")
    _place(s, 16, kind)
    assert choose_route(s) == "cell16"
    s["map"]["tiles"][16]["searched"] = True
    assert choose_route(s) == "cell1"
    _place(s, 16, kind)
    s["map"]["campLit"] = True
    s["progress"]["deepest"] = 19
    assert choose_route(s) == "cell1"
    s["progress"].clear()
    _enemy(s, 8, 20)
    assert choose_route(s) == "cell1"
    _place(s, 8, "empty")
    _place(s, 16, "empty")
    _place(s, 24, kind)
    assert choose_route(s) == "cell1"


@pytest.mark.parametrize("kind", ["fallenHero", "karlLetter"])
def test_fast_high_tier_inspects_adjacent_rewards_before_walking_away_for_gems(kind):
    s = _board("fast", depth=17, exit=2)
    s["difficulty_index"] = 4
    _place(s, 8, kind)
    _place(s, 1, "gem")
    _place(s, 2, "up")
    assert choose_route(s) == "cell8"
    assert choose_route(s | {"difficulty_index": 2}) == "cell1"
    assert choose_route(s | {"prepare_guardian": True}) == "cell1"
    s["player"]["hp"] = 65
    assert choose_route(s) == "cell1"
    s["map"]["tiles"][8]["searched"] = True
    s["player"]["hp"] = 100
    assert choose_route(s) == "cell1"


def test_fast_high_tier_takes_short_cash_detour_before_last_market():
    s = _board("fast", depth=16, tonics=18)
    s["difficulty_index"] = 4
    s["player"].update(gold=140, orbCapacity=18, orbs=[{"value": "fire"}] * 7)
    _place(s, 8, "empty")
    _place(s, 16, "empty")
    _place(s, 24, "goldChest", chest_cost=0)
    assert choose_route(s) == "cell24"
    s["player"]["gold"] = 500
    assert choose_route(s) == "cell1"
    s["player"]["gold"] = 100
    s["player"]["hp"] = 65
    assert choose_route(s) == "cell1"
    s["player"]["hp"] = 100
    _enemy(s, 16, 45)
    assert choose_route(s) == "cell1"
    _place(s, 16, "empty")
    _place(s, 24, "empty")
    _place(s, 32, "goldChest", chest_cost=0)
    assert choose_route(s) == "cell1"


@pytest.mark.parametrize("depth,tier,hp,tonics,expected", [
    (18, 3, 82, 8, True), (22, 4, 70, 9, True), (21, 4, 63, 10, False),
    (20, 4, 88, 7, False), (19, 2, 100, 18, False), (23, 4, 100, 9, False),
])
def test_only_reserve_volley_on_provisioned_approach_to_high_tier_guardians(depth, tier, hp, tonics, expected):
    s = _board("fast", hp=hp, depth=depth, tonics=tonics)
    s.update(difficulty_index=tier, scene="battle", battle={"enemy": {"type": "slime"}})
    prepare_route(s, {})
    assert bool(s["battle"].get("reserve_volley")) is expected


@pytest.mark.parametrize("strategy", ["balanced", "fast", "rewards"])
def test_every_strategy_takes_a_cheap_fight_for_permanent_stats(strategy):
    s = _board(strategy)
    _enemy(s, 8, 5)
    _place(s, 16, "gem")
    assert choose_route(s) == "cell8"
    _enemy(s, 8, 36)
    _enemy(s, 16, 36)
    _place(s, 24, "gem")
    assert choose_route(s) == "cell1"


@pytest.mark.parametrize("strategy", ["balanced", "fast", "rewards"])
def test_blue_gem_priority_carries_through_a_door_and_cheap_monster(strategy):
    s = _board(strategy, gateOpen=False, gate_ready=False)
    _place(s, 1, "lever")
    s["player"]["keys"]["gold"] = 1
    _place(s, 8, "door", color="gold", available_key="gold")
    _enemy(s, 16, 6)
    _place(s, 24, "gem", color="blue", gem_gain=5)
    assert choose_route(s) == "cell8"
    _place(s, 8, "empty")
    assert choose_route(s) == "cell16"
    _place(s, 16, "empty")
    _place(s, 9, "gem", color="red", gem_gain=6)
    assert choose_route(s) == "cell24"


@pytest.mark.parametrize("constraint, expected", [
    ("none", "cell8"), ("no_medicine", "cell1"), ("no_floor_heal", "cell1"),
    ("no_orbs", "cell1"), ("fast", "cell1"), ("red", "cell1"), ("fatal", "cell1"),
    ("reserved", "cell1"),
])
def test_spend_spare_recovery_on_defense_after_clearing_the_floor(constraint, expected):
    # Depth 17 had a blood door and a knight blocking a +5 blue gem.
    s = _board(depth=17, hp=720, tonics=22)
    s["pos"] = 9
    _place(s, 9, "empty")
    s["player"].update(max_hp=720, keys={"blood": 5}, tonic_heal=216, potion_heal=78,
                       orbs=[{"key": i + 1, "value": "lightning"} for i in range(13)])
    _place(s, 8, "door", color="blood", available_key="blood")
    _enemy(s, 16, 552 if constraint != "fatal" else 719)
    _place(s, 24, "gem", color="red" if constraint == "red" else "blue", gem_gain=5)
    if constraint != "no_floor_heal":
        _place(s, 10, "potion")
    if constraint == "no_medicine":
        s["player"]["supplies"]["tonics"] = 2
    elif constraint == "no_orbs":
        s["player"]["orbs"] = []
    elif constraint == "fast":
        s["strategy"] = "fast"
    elif constraint == "reserved":
        s["player"]["keys"]["blood"] = 1
        _place(s, 63, "door", route_lock=True, color="blood")
    assert choose_route(s) == expected
    if constraint == "none":
        _place(s, 8, "empty")
        s["pos"] = 8
        assert choose_route(s) == "cell16"


def test_native_finisher_opens_a_gem_branch_but_never_a_double_fight_on_one_cast():
    s = _board(hp=720, depth=17)
    s["player"].update(max_hp=720, tonic_heal=216, orbs=[{"key": k, "value": "fire"} for k in range(1, 9)])
    _enemy(s, 8, 590, hp=1600)
    _place(s, 16, "gem", color="blue", gem_gain=5)
    assert choose_route(s) == "cell1"
    spell = {"slots": [0, 1, 2], "total": 1800, "remainingHp": 720}
    s["map"]["tiles"][8]["preview"]["finishers"] = [spell]
    assert choose_route(s) == "cell8"
    _enemy(s, 16, 590, hp=1600)
    s["map"]["tiles"][16]["preview"]["finishers"] = [spell]
    _place(s, 24, "gem", color="blue", gem_gain=5)
    assert choose_route(s) == "cell1"


@pytest.mark.parametrize("source", ["drop", "guard", "last_key"])
def test_tutorial_route_does_not_hide_an_affordable_spell_for_a_blue_gem(source):
    s = _board(hp=720, depth=17, openingLessonRoute={})
    s["player"].update(max_hp=720, tonic_heal=216, orbs=[{"key": k, "value": "fire"} for k in range(1, 9)])
    p = 16 if source == "last_key" else 8
    if source == "last_key":
        s["player"]["keys"]["blue"] = 1
        _place(s, 8, "door", color="blue", available_key="blue")
        _place(s, 2, "door", color="blue", available_key="blue")
        _place(s, 3, "gem", color="red", gem_gain=4)
    _enemy(s, p, 590, hp=1600)
    enemy = s["map"]["tiles"][p]
    if source == "guard":
        _place(s, 16, "gem", color="blue", guard=p, gem_gain=5)
    else:
        enemy.update(drop_kind="gem", drop_color="blue", drop_gain=5)
    assert choose_route(s) != "cell8"
    enemy["preview"]["finishers"] = [{"slots": [0, 1, 2], "total": 1800, "remainingHp": 720}]
    assert choose_route(s) == "cell8"


def test_take_larger_defense_bonus_before_a_nearer_stat_gem():
    s = _board()
    _place(s, 8, "gem", color="blue", gem_gain=3)
    _place(s, 16, "gem", color="blue", gem_gain=5)
    assert choose_route(s) == "cell16"


@pytest.mark.parametrize("strategy", ["balanced", "fast", "rewards"])
def test_affordable_enemy_with_a_blue_drop_beats_an_open_exit(strategy):
    s = _board(strategy)
    drop = {"drop_kind": "gem", "drop_color": "blue", "drop_gain": 5}
    _enemy(s, 8, 19, gold=1)
    assert choose_route(s) == "cell1"
    _enemy(s, 8, 19, gold=1, **drop)
    assert choose_route(s) == "cell8"
    _enemy(s, 8, 19, gold=1, lootClaimed=True, **drop)
    assert choose_route(s) == "cell1"
    _enemy(s, 8, 100, gold=1, **drop)
    assert choose_route(s) == "cell1"


def test_longer_corridor_with_two_cheap_fights_beats_one_costly_blocker():
    s = _board(exit=2)
    _place(s, 2, "up")
    _enemy(s, 1, 34, gold=0)
    _enemy(s, 8, 6, gold=0)
    _enemy(s, 9, 6, gold=0)
    _place(s, 10, "empty")
    assert choose_route(s) == "cell8"


def test_last_spare_key_prioritizes_defense_but_cannot_override_a_route_lock():
    s = _board()
    s["pos"] = 9
    _place(s, 9, "empty")
    s["player"]["keys"]["gold"] = 1
    for p in (8, 10):
        _place(s, p, "door", color="gold", available_key="gold")
    _place(s, 16, "gem", color="red")
    _place(s, 11, "gem", color="blue")
    assert choose_route(s) == "cell10"
    s["map"]["tiles"][8]["route_lock"] = True
    assert choose_route(s) == "cell8"


def test_native_counter_floor_survives_a_defense_crossing():
    # Depth 12, archived token 2722. The skeleton still dealt seven points
    # per normal reply despite the four-point blue gem raising DEF to 125.
    tile = {"hp": 210, "atk": 122, "counter_floor": 10, "preview": {"modes": {
        "slash": {"total": 100, "stance": "attack", "counter": 7, "remainingHp": 413},
    }}}
    assert _battle_cost(tile, {"hp": 420, "stats": {"atk": 198, "def": 125}}) == 14


@pytest.mark.parametrize("chance,loss", [(0, 72), (50, 36), (100, 0)])
def test_route_prices_an_enemy_resisting_the_opening_break(chance, loss):
    player = {"hp": 200, "stats": {"atk": 100, "def": 100}}
    modes = {"slash": {"total": 100, "remainingHp": 128, "stance": "charge", "counter": 72},
             "break": {"interrupt": True, "breakChance": chance, "loss": 0}}
    tile = {"hp": 150, "atk": 142, "preview": {"modes": modes}}
    assert _battle_cost(tile, player) == loss
    player["hp"] = 70
    modes["slash"].update(remainingHp=0, lethal=True)
    assert _battle_cost(tile, player) == (0 if chance == 100 else 70)


def test_only_fallback_replies_use_the_raw_mob_floor():
    player = {"hp": 420, "stats": {"atk": 100, "def": 125}}
    tile = {"hp": 210, "atk": 122, "counter_floor": 10}
    assert _battle_cost(tile, player) == 20
    assert _battle_cost(dict(tile, counter_floor=0), player) == 0
    tile["preview"] = {"modes": {"slash": {"total": 100, "stance": "attack", "counter": 0, "loss": 0}}}
    assert _battle_cost(tile, player) == 0


def test_reliable_gear_healing_only_discounts_followup_counters():
    player = {"hp": 900, "stats": {"atk": 183, "def": 209}, "equipped": [
        {"key": "head", "item": {"combatPerk": {"kind": "nightSky", "regenFlat": 10}}},
        {"key": "weapon", "item": {"id": "moonGreatsword", "traits": {"heal": 12}}},
    ]}
    # A full-HP opener absorbs the entire 30. Later swings cost at least
    # 15 each, even with 22 recovery. The last hit does not earn a refund.
    slash = {"stance": "attack", "total": 167, "counter": 30, "remainingHp": 870, "healing": 0}
    tile = {"hp": 830, "atk": 239, "preview": {"modes": {"slash": slash}}}
    assert _battle_cost(tile, player) == 75
    assert _battle_cost(dict(tile, guardian=True), player) == 120
    assert _battle_cost(dict(tile, hp=300), player) == 30
    player["equipped"].pop()
    assert _battle_cost(tile, player) == 90
    slash.update(lethal=True, remainingHp=0)
    assert _battle_cost(tile, player) >= player["hp"]


def test_defense_bonus_distinguishes_zero_from_reaching_the_mob_floor():
    def rank(attack, floor):
        tiles = [{"kind": "door"}, {"kind": "enemy", "atk": attack, "counter_floor": floor}]
        return _defense_priority({"stats": {"def": 100}}, tiles, gain=5, first=0)

    assert rank(104, 0) > rank(114, 10) > rank(116, 10)
    assert rank(110, 10) == rank(116, 10)


def test_blue_gem_in_a_single_entrance_pocket_depends_on_approach_loss():
    # Depth 21, token 5206. The deep one above the gem is inside the same
    # pocket. Only the blood door and storm bug below it provide access.
    s = _board(hp=471, depth=21, tonics=15, gateOpen=False, gate_ready=False, exit=48)
    s["pos"] = 52
    s["player"].update(max_hp=630, keys={"blood": 5}, stats={"atk": 243, "def": 175})
    for p in (49, 50, 51, 52, 53, 61):
        _place(s, p, "empty")
    _place(s, 48, "up", base_kind="enemy")
    _place(s, 62, "lever")
    _place(s, 45, "door", color="blood", available_key="blood")
    slash = {"total": 116, "counter": 58, "remainingHp": 413, "stance": "attack"}
    _place(s, 37, "enemy", type="stormBug", hp=1005, atk=262, preview={"modes": {"slash": slash}})
    _place(s, 29, "gem", color="blue")
    _enemy(s, 21, 3, type="deepOne")
    assert _battle_cost(s["map"]["tiles"][37], s["player"]) == 464
    assert choose_route(s) == "cell62"
    slash.update(counter=16, remainingHp=455)
    assert choose_route(s) == "cell45"


def test_cellar_drink_beats_the_trial_at_full_health():
    s = _board(depth=27, terminalRoom="ash", cellar=True, gate_ready=False)
    _place(s, 1, "mabelRest")
    _place(s, 8, "wall", cellarProp=14)
    assert choose_route(s) == "cell8"
    s["map"]["tiles"][8]["drained"] = True
    assert choose_route(s) == "cell1"


def test_altar_detour_reserves_its_own_health_cost():
    s = _board("fast", hp=70)
    _enemy(s, 8, 7, gold=1)
    _place(s, 16, "altar")
    assert choose_route(s) == "cell8"
    s["player"]["hp"] = 64
    _enemy(s, 8, 7, gold=1)
    assert choose_route(s) == "cell1"


@pytest.mark.parametrize("strategy,expected", [
    ("balanced", "cell1"), ("fast", "cell1"), ("rewards", "cell8"),
])
def test_farm_budget_distinguishes_gold_fights_from_growth(strategy, expected):
    s = _board(strategy)
    _enemy(s, 8, 20, gold=28)
    assert choose_route(s) == expected
    _enemy(s, 8, 20, gold=1)
    assert choose_route(s) == "cell1"
    _enemy(s, 8, 20, gold=28, lootClaimed=True)
    assert choose_route(s) == "cell1"


def test_growth_detour_requires_a_reserve_for_the_next_floor():
    s = _board(depth=13)
    _enemy(s, 8, 25)
    _enemy(s, 16, 24)
    _place(s, 24, "gem")
    _place(s, 25, "book")
    assert choose_route(s) == "cell8"
    s["player"]["supplies"]["tonics"] = 1
    assert choose_route(s) == "cell1"


def test_liev_healing_is_conditional_and_cannot_save_a_lethal_hit():
    s = _board(hp=70, depth=16)
    _enemy(s, 8, 14, gold=10)
    assert choose_route(s) == "cell1"
    s["progress"] = {"lievJoined": True, "lievHealPercent": 5}
    assert choose_route(s) == "cell8"
    s["progress"]["lievWaiting"] = True
    assert choose_route(s) == "cell1"
    s.update(progress={"lievJoined": True}, floor=14)
    assert choose_route(s) == "cell1"
    s.update(floor=16)
    s["player"]["hp"] = 5
    _enemy(s, 8, 4)
    assert choose_route(s) == "cell1"
    _enemy(s, 8, 5)
    assert choose_route(s) == "cell1"


def test_expensive_guard_is_only_worth_fighting_for_growth():
    s = _board()
    _enemy(s, 8, 24)
    _place(s, 16, "woodChest", guard=8)
    assert choose_route(s) == "cell1"
    _place(s, 16, "gem", guard=8)
    assert choose_route(s) == "cell8"


def test_deferred_guardian_does_not_force_an_unprofitable_fight():
    s = _board(gate_ready=False, boss_guards_gate=True)
    _enemy(s, 1, 100, guardian=True)
    s["defer_guardians"] = {1: "dullEagle"}
    _enemy(s, 8, 3)
    assert choose_route(s) == "cell8"
    _enemy(s, 8, 57)
    assert choose_route(s) is None
    assert s["blocked_guardian"] == "dullEagle"


def test_ordinary_enemy_requires_two_losses_without_reducing_its_health():
    state = {}
    for attempt, hp in enumerate((100, 70, 40, 40, 40)):
        s = _board()
        s["progress"]["deathCount"] = attempt
        _enemy(s, 8, 90, type="stormBug", hp=hp)
        prepare_route(s, state)
        if attempt == 4:
            assert s["defer_guardians"] == {8: "stormBug"}
            break
        assert not s.get("defer_guardians")
        s.update(scene="battle", battle={"p": 8, "enemy": {"type": "stormBug", "hp": hp}})
        prepare_route(s, state)
        s.update(scene="death", battle=None)
        prepare_route(s, state)


def _recovery_frame(depth, deaths=1):
    s = _board(depth=depth, campLit=True, camps=[0, 2, 4, 7], highest_camp=7)
    s["progress"].update(deepest=8, deathCount=deaths)
    if depth in (3, 5, 8):
        _place(s, 8, "gem", color="blue")
    return s


def test_a_warp_or_death_cannot_consume_unvisited_sweep_targets():
    state = {"deaths": 0, "unfinished": {2: (8,), 4: (8,), 7: (8,)}}
    revived = _recovery_frame(1)
    prepare_route(revived, state)
    assert revived["target_floor"] == 2
    assert not state.get("recovered")
    # Archived tokens 1410–1413. The actual camp can differ from the plan.
    prepare_route(_recovery_frame(8), state)
    assert not state.get("recovered")
    revived = _recovery_frame(1, deaths=2)
    prepare_route(revived, state)
    assert revived["target_floor"] == 2


def test_only_the_completed_floor_of_an_interrupted_sweep_is_deduplicated():
    state = {"deaths": 0, "unfinished": {2: (8,), 4: (8,), 7: (8,)}}
    for depth in (1, 3, 4, 5):
        prepare_route(_recovery_frame(depth), state)
    assert state["recovered"] == {(2, (8,))}
    revived = _recovery_frame(1, deaths=2)
    prepare_route(revived, state)
    assert revived["target_floor"] == 4
    # A camp transfer to an adjacent floor also skips the normal stair.
    prepare_route(_recovery_frame(5, deaths=2), state)
    state["travel"] = (4, 5)
    prepare_route(_recovery_frame(6, deaths=2), state)
    assert state["recovered"] == {(2, (8,))}


def test_known_blue_drops_count_as_unfinished_growth():
    state, s = {}, _board(depth=5)
    _enemy(s, 8, 20, drop_kind="gem", drop_color="blue")
    prepare_route(s, state)
    assert state["unfinished"] == {4: (8,)}


@pytest.mark.parametrize("key,deepest,expected", [
    (True, 10, "cell8"), (False, 22, "cell1"), (None, 19, "cell1"), (None, 20, "cell8"),
])
def test_watch_requires_the_key_unless_the_bridge_lacks_the_field(key, deepest, expected):
    s = _board("fast", depth=11)
    _place(s, 8, "nordenWatch")
    s["progress"]["deepest"] = deepest
    if key is not None:
        s["player"]["rabbitKey"] = key
    assert choose_route(s) == expected


@pytest.mark.parametrize("item", ["rabbitKey", "rabbitWatch"])
@pytest.mark.parametrize("strategy", ["balanced", "fast"])
def test_rabbit_quest_pickups_beat_nearer_candy(strategy, item):
    s = _board(strategy)
    _place(s, 8, "rabbitDrop", id="candy", can_transit=True)
    _place(s, 16, "rabbitDrop", id=item)
    assert choose_route(s) == "cell16"


def test_fast_route_opens_the_rabbit_key_chest_with_a_spare_blue_key():
    s = _board("fast", depth=21)
    s["player"]["keys"]["blue"] = 1
    _place(s, 8, "sealedChest", chest_key="blue", chest_cost=1, rabbitKey=True)
    assert choose_route(s) == "cell8"


def test_gate_key_order_is_provable_with_a_visible_key_beyond_the_second_door():
    s = _board(gateOpen=False, gate_ready=False, exit=3, routeLocksVersion=1)
    s["player"]["keys"]["gold"] = 1
    for p in (1, 8):
        _place(s, p, "door", available_key="gold", color="gold", route_lock=True)
    _place(s, 2, "gem")
    _place(s, 3, "up")
    _place(s, 16, "key", color="gold")
    _place(s, 24, "lever")
    assert choose_route(s) == "cell8"


def test_route_version_and_gate_dependencies():
    s = _board(route=[1, 8])
    _place(s, 1, "door", color="blood", route_lock=True, after_gate=2)
    _place(s, 2, "door", color="gold")
    _place(s, 8, "door", color="blue")
    _place(s, 9, "door", color="blue", prisonGate=True, route_lock=True)
    assert _route_locks(s["map"]) == {1, 2, 8}
    s["map"]["routeLocksVersion"] = 1
    assert _route_locks(s["map"]) == {1, 2}


@pytest.mark.parametrize("strategy", ["balanced", "fast", "rewards"])
def test_save_last_key_for_the_mandatory_door(strategy):
    s = _board(strategy, exit=2)
    s["player"]["keys"]["gold"] = 1
    _place(s, 1, "door", available_key="gold", color="gold", route_lock=True)
    _place(s, 2, "up")
    _place(s, 8, "goldChest", chest_key="gold", chest_cost=1)
    assert choose_route(s) == "cell1"


def test_do_not_spend_one_key_twice_on_a_door_and_chest():
    s = _board()
    s["player"]["keys"]["blue"] = 1
    _place(s, 8, "door", available_key="blue", color="blue")
    _place(s, 16, "sealedChest", chest_key="blue", chest_cost=1)
    assert choose_route(s) == "cell1"


def test_reserve_last_blue_key_for_two_gems_beyond_guardian():
    # Archived depth 14. A cheap detour to a wooden chest spent the key
    # before the compulsory guardian and made the two gems unreachable.
    s = _board(depth=14, gate_ready=False, boss_guards_gate=True)
    s["player"]["keys"]["blue"] = 1
    _enemy(s, 1, 100, guardian=True)
    for p in (2, 8):
        _place(s, p, "door", available_key="blue", color="blue")
    _place(s, 3, "gem")
    _place(s, 4, "gem")
    _place(s, 16, "woodChest")
    assert choose_route(s) == "cell1"
    _place(s, 1, "empty")
    assert choose_route(s) == "cell2"


@pytest.mark.parametrize("strategy", ["balanced", "fast", "rewards"])
def test_clear_lever_side_before_a_separate_guardian(strategy):
    s = _board(strategy, depth=9, gateOpen=False, gate_ready=False, boss_guards_gate=True)
    _enemy(s, 1, 100, guardian=True)
    _enemy(s, 8, 100)
    _place(s, 16, "lever")
    assert choose_route(s) == "cell8"
    s["map"]["gateOpen"] = True
    assert choose_route(s) == "cell1"


def test_supply_trip_and_store_override_an_upgrade_even_on_fast():
    s = _board("fast", campLit=True, camp_position=0)
    _place(s, 0, "down")
    _place(s, 8, "gem")
    _place(s, 9, "mabelRest")
    s["target_floor"] = 0
    assert choose_route(s) == "cell0"
    s.pop("target_floor")
    s["supply_store"] = 9
    assert choose_route(s) == "cell9"


@pytest.mark.parametrize("strategy", ["balanced", "fast", "rewards"])
def test_detour_for_an_ingredient_before_the_store_and_before_leaving(strategy):
    s = _board(strategy, depth=8, campLit=True, camp_position=0)
    s["player"]["orbCapacity"] = 12
    _place(s, 0, "campfire")
    s["map"]["tiles"][0]["can_transit"] = True
    _place(s, 1, "merchant")
    _place(s, 8, "orb", element="lightning")
    s["supply_store"] = 1
    assert choose_route(s) == "cell8"
    s.pop("supply_store")
    s["target_floor"] = 19
    assert choose_route(s) == "cell8"
    s["player"]["orbs"] = [{"value": "lightning"}] * 2
    assert choose_route(s) == "cell0"


@pytest.mark.parametrize("capacity,distance,expected", [(22, 1, "cell8"), (15, 1, "cell0"), (22, 2, "cell0")])
def test_supply_return_collects_neighbor_only_with_spare_room(capacity, distance, expected):
    s = _board(depth=8, campLit=True, camp_position=0)
    s.update(supply_depth=21, target_floor=19)
    colors = ["light", "dark", "ice", "light", "fire", "lightning"] * 2 + ["light", "dark"]
    s["player"].update(orbCapacity=capacity, orbs=[{"value": c} for c in colors])
    _place(s, 0, "campfire", can_transit=True)
    _place(s, 8, "empty")
    _place(s, 8 * distance, "orb", element="dark")
    assert choose_route(s) == expected


@pytest.mark.parametrize("reason", ["guard", "enemy", "door", "avoid", "full", "far", "trigger", "own_cell"])
def test_shopping_detours_never_cost_health_a_key_or_an_excessive_walk(reason):
    s = _board(depth=8, campLit=True, camp_position=0)
    s["player"]["orbCapacity"] = 12
    _place(s, 1, "merchant")
    s["supply_store"] = 1
    _place(s, 8, "empty")
    _place(s, 16, "orb", element="lightning")
    if reason == "guard":
        s["map"]["tiles"][16]["guard"] = 0
    elif reason == "enemy":
        _enemy(s, 8, 0)
    elif reason == "door":
        s["player"]["keys"]["gold"] = 1
        _place(s, 8, "door", color="gold", available_key="gold")
    elif reason == "avoid":
        s["avoid_cells"] = [16]
    elif reason == "full":
        s["player"]["orbs"] = [{"value": "light"}] * 12
    elif reason == "far":
        for p in (16, 24, 32):
            _place(s, p, "empty")
        _place(s, 40, "orb", element="lightning")
    elif reason == "trigger":
        s["map"]["exit"] = 9
        _place(s, 9, "up", base_kind="enemy")
    else:
        s["pos"] = 16
    assert choose_route(s) == "cell1"


def test_last_slot_goes_to_the_missing_color_instead_of_a_redundant_orb():
    s = _board(depth=8)
    s["player"].update(orbCapacity=6, orbs=[{"value": c} for c in ("fire", "fire", "light", "ice", "fire")])
    _place(s, 8, "orb", element="fire")
    _place(s, 1, "empty")
    _place(s, 2, "orb", element="lightning")
    assert choose_route(s) == "cell2"


@pytest.mark.parametrize("blocker", ["enemy", "door", "wall"])
def test_free_healing_never_requires_winning_a_fight_or_opening_a_door(blocker):
    s = _board(hp=39)
    _place(s, 8, blocker)
    _place(s, 16, "potion")
    assert not _free_heal_available(s)
    _place(s, 8, "empty")
    _place(s, 9, "gem")
    assert _free_heal_available(s)
    assert choose_route(s) == "cell16"
    s["avoid_cells"] = [16]
    assert not _free_heal_available(s)
    s["avoid_cells"] = []
    _place(s, 16, "potion", guard=0)
    assert not _free_heal_available(s)
    _place(s, 16, "campfire")
    assert _free_heal_available(s)
    s["map"]["campLit"] = True
    assert not _free_heal_available(s)


def test_avoid_auto_fight_even_if_potion_is_past_the_portal():
    s = _board(hp=40, exit=9)
    _place(s, 1, "wall")
    _place(s, 9, "up", base_kind="enemy")
    _place(s, 8, "empty")
    _place(s, 16, "potion")
    assert not _free_heal_available(s)
    assert choose_route(s) == "cell9"
    s["defer_guardians"] = {9: "portal"}
    assert choose_route(s) is None
    assert s["blocked_guardian"] == "portal"


def test_keep_free_pickup_when_all_shortest_walks_avoid_the_portal():
    s = _board(hp=40, exit=9)
    _place(s, 1, "wall")
    _place(s, 9, "up", base_kind="enemy")
    for p in (8, 16, 24, 25, 26, 27, 19):
        _place(s, p, "empty")
    s["pos"] = 16
    _place(s, 11, "potion")
    # Going via the trigger at 8 fails because the intervening walls block
    # the nominally shorter Manhattan route. The lower corridor is safe.
    assert _free_heal_available(s)
    assert choose_route(s) == "cell11"


def test_adjacent_mary_trigger_is_unsafe_while_guardian_is_deferred():
    s = _board(hp=40, terminalRoom="mary", marySeat=28, gate_ready=False)
    s.update(pos=44, defer_guardians={28: "worm"})
    _place(s, 44, "empty")
    _place(s, 36, "potion")
    _enemy(s, 28, 100, type="worm", guardian=True)
    assert not _free_heal_available(s)
    assert choose_route(s) is None
    assert s["blocked_guardian"] == "worm"


def test_altar_can_use_one_large_tonic_or_the_next_camp():
    s = _board(tonics=0)
    _place(s, 8, "altar")
    assert choose_route(s) == "cell1"
    s["player"]["supplies"]["largeTonics"] = 1
    assert choose_route(s) == "cell8"
    s["player"]["supplies"]["largeTonics"] = 0
    _place(s, 9, "campfire")
    assert not _free_heal_available(s)
    assert _free_heal_target(s, allow_full=True) == 9
    s["altar_recovery"] = True
    assert choose_route(s) == "cell8"


def test_skip_optional_yellow_soul_at_the_collection_or_crit_limit():
    s = _board()
    _enemy(s, 8, 7, gold=0, type="yellowSoul")
    assert choose_route(s) == "cell8"
    s["player"].update(yellowSoulsCollected=4, yellowSoulLimit=4)
    assert choose_route(s) == "cell1"
    s["player"].update(yellowSoulsCollected=3, stats={"critChance": 100})
    assert choose_route(s) == "cell1"


def test_fallback_guard_break_uses_native_hit_without_repeating_exposure():
    tile = {"hp": 338, "atk": 87, "def": 27, "preview": {"modes": {
        "slash": {"stance": "guard", "total": 30, "remainingHp": 360},
        "break": {"interrupt": True, "total": 104, "loss": 0},
    }}}
    assert _battle_cost(tile, {"hp": 360, "atk": 81, "def": 45}) == 42
