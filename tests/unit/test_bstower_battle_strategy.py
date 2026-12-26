"""Winter Tower combat choices from native forecast shapes, without the game."""

import pytest

from plans.resonance_pc.src.actions._bstower_battle import _attack, _orb_controls, choose_battle


def _hit(damage, after, loss=0, **fields):
    return dict(total=damage, remainingHp=after, loss=loss, lethal=after <= 0) | fields


def _cast(slots, damage, after, loss=0, **fields):
    return _hit(damage, after, loss, slots=slots, slot=slots[0] if len(slots) == 1 else None, **fields)


def _battle(hp, slash, *, target=10000, colors=(), spells=(), **modes):
    controls = ["turn.slash", "inv.battle"] + [f"orb{i}" for i in range(len(colors))]
    controls.extend("turn." + name for name in ("defend", "evade", "break") if name in modes)
    return {
        "scene": "battle",
        "ui": {"controls": controls},
        "player": {
            "hp": hp, "max_hp": 900, "stats": {"atk": 400, "def": 200},
            "orbs": [dict(key=i + 1, value=color) for i, color in enumerate(colors)],
            "supplies": {},
        },
        "battle": {
            "enemy": {"guardian": True, "type": "worm", "hp": target},
            "chosen": [], "orb_previews": list(spells),
        },
        "preview": {"modes": {"slash": slash, **modes}},
    }


def _select(s, slots, row):
    s["battle"]["chosen"] = [{"key": i + 1, "value": slot} for i, slot in enumerate(slots)]
    modes = s["preview"]["modes"]
    modes.pop("slash", None)
    modes["enchanted"] = row
    controls = s["ui"]["controls"]
    if "turn.slash" in controls:
        controls.remove("turn.slash")
        controls.append("turn.enchanted")


def _inventory(s, *items):
    s["ui"].update(menu="inventory", controls=["inv.close"], inventory=[])
    for index, item in enumerate(items, 1):
        s["ui"]["controls"].append(f"inv.use.{index}")
        s["ui"]["inventory"].append({"index": index, "id": item, "use": "itemUse"})


def _ordinary(colors, spells, **books):
    s = _battle(900, _hit(160, 865, 35), target=1000, colors=colors, spells=spells)
    s["battle"]["enemy"].update(guardian=False, type="birchBud", atk=235)
    s["player"]["learned"] = [
        {"item": {"id": name, "sequence": seq}} for name, seq in books.items()
    ]
    return s


def test_prison_route_saves_both_five_orb_casts_and_one_heal_against_ordinary_enemies():
    colors = ["light"] * 7 + ["dark"] * 2 + ["ice"] * 2 + ["lightning"] + ["fire"] * 3
    s = _ordinary(colors, [
        _cast([0], 1100, 900, battleEnds=True),
        _cast([12], 500, 865, 35),
        _cast([12, 13], 1420, 900, recipe="firebreak", battleEnds=True),
    ], heavySoulVolley=["light", "light", "dark", "light", "light"],
       starRain=["light", "light", "light", "dark", "ice"],
       butterflyDance=["ice", "lightning", "fire"], firebreak=["fire", "fire"])
    s["battle"]["reserve_volley"] = True
    assert choose_battle(s) == "orb12"
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [12], _hit(500, 865, 35))
    assert choose_battle(s) == "orb13"
    _select(s, [12, 13], _hit(1420, 900, battleEnds=True))
    assert choose_battle(s) == "turn.enchanted"


def test_full_bag_does_not_spend_a_light_shared_by_two_planned_casts():
    colors = ["light"] * 7 + ["dark"] * 2 + ["ice"] * 2
    s = _ordinary(colors, [_cast([0], 220, 900, battleEnds=True)],
                  heavySoulVolley=["light", "light", "dark", "light", "light"],
                  starRain=["light", "light", "light", "dark", "ice"])
    s["player"]["orbCapacity"] = len(colors)
    s["battle"].update(reserve_volley=True, enemy={"type": "slime", "hp": 210, "atk": 205})
    assert choose_battle(s) == "turn.slash"


def test_spare_color_can_change_without_extending_on_the_next_snapshot():
    fire = _cast([0], 529, 873, 27)
    ice = _cast([6], 452, 865, 35)
    pair = _cast([0, 1], 1200, 900, recipe="firebreak")
    s = _ordinary(["fire"] * 6 + ["ice"], [fire, ice, pair], firebreak=["fire"] * 2)
    assert choose_battle(s) == "orb0"
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [0], _hit(529, 873, 27))
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("colors,books", [
    (["fire"] * 4, {"firebreak": ["fire"] * 2}),
    (["dark"] * 4, {"blackSlash": ["dark"] * 4}),
    (["light"] * 2 + ["fire"] * 4,
     {"cure": ["light"] * 2, "finalWaltz": ["light", "light", "fire", "fire"],
      "fireStorm": ["fire"] * 4}),
])
def test_swap_preserves_the_first_two_core_casts_and_the_last_large_burst(colors, books):
    ice = len(colors)
    s = _ordinary(colors + ["ice"], [_cast([0], 827, 900), _cast([ice], 357, 900)], **books)
    assert choose_battle(s) == f"orb{ice}"


def test_birch_bud_weakness_can_use_dark_while_retaining_dark_vortex_and_healing():
    # D2 F23, turn 5611. Black Slash and Dark Vortex overlap in the same stock.
    colors = ["dark", "dark", "lightning", "fire", "fire", "fire", "ice", "dark", "fire", "dark"]
    s = _ordinary(colors, [_cast([0], 830, 810), _cast([3], 549, 810), _cast([6], 645, 810)],
                  blackSlash=["dark"] * 4, darkVortex=["dark"] * 3 + ["fire"],
                  butterflyDance=["ice", "lightning", "fire"], firebreak=["fire", "fire"])
    s["player"].update(hp=810, max_hp=810, stats={"atk": 286, "def": 188})
    s["battle"]["enemy"].update(atk=225, hp=995, exposed=True, weakness="dark")
    s["preview"]["modes"]["slash"] = _hit(315, 810, exposed=True)
    assert choose_battle(s) == "orb0"
    s["battle"]["orb_previews"] = s["battle"]["orb_previews"][1:]
    assert choose_battle(s) == "orb3"


@pytest.mark.parametrize("candidate", [
    _cast([0], 600, 864, 36),
    _cast([0], 600, 900, lethal=True),
    _cast([0], 600, 900, selfHeal=200),
    _cast([0, 1], 1200, 900),
    _cast([9], 1000, 900),
])
def test_swap_cannot_trade_health_or_extra_orbs_for_a_larger_damage_display(candidate):
    s = _ordinary(["fire"] * 6 + ["ice"],
                  [_cast([6], 452, 865, 35), candidate], firebreak=["fire"] * 2)
    assert choose_battle(s) == "orb6"


def test_multi_orb_swap_keeps_the_full_forecast_and_only_changes_the_last_tap():
    first = _cast([6], 220, 865, 35)
    original = _cast([6, 7], 450, 865, 35)
    alternate = _cast([6, 0], 700, 865, 35)
    different_prefix = _cast([0, 6], 850, 865, 35)
    extra = _cast([6, 0, 1], 1100, 900)
    s = _ordinary(["fire"] * 6 + ["ice"] * 2,
                  [first, original, alternate, different_prefix, extra], firebreak=["fire"] * 2)
    battle, player = s["battle"], s["player"]
    orbs = _orb_controls(player, set(s["ui"]["controls"]))
    slash = s["preview"]["modes"]["slash"]
    assert _attack(battle, orbs, [], slash, player) == ("orb6", alternate)
    assert choose_battle(s) == "orb6"
    battle["slash_preview"] = slash
    battle["orb_previews"].remove(different_prefix)
    _select(s, [6], _hit(220, 865, 35))
    assert choose_battle(s) == "orb0"
    battle["orb_previews"] = [first, extra]
    _select(s, [6, 0], _hit(700, 865, 35))
    assert choose_battle(s) == "turn.enchanted"


def test_same_cost_alternative_cannot_overwrite_a_named_spell_or_initiate_a_cast():
    original = _cast([6, 7], 500, 865, 35, recipe="iceLance")
    alternate = _cast([6, 0], 700, 865, 35)
    s = _ordinary(["fire"] * 6 + ["ice"] * 2,
                  [original, alternate], firebreak=["fire"] * 2)
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [6], _hit(220, 865, 35))
    assert choose_battle(s) == "orb7"
    s = _ordinary(["fire"] * 6 + ["ice"], [_cast([0], 800, 900)], firebreak=["fire"] * 2)
    assert choose_battle(s) == "turn.slash"


def test_ash_finale_passes_instead_of_triggering_the_billion_damage_counter():
    # Archived turns 7081 and 7086. A wine and a Requiem would still leave 0 HP.
    fatal = _hit(336, 0, 10**9, stance="finale")
    s = _battle(864, fatal, colors=["light", "dark", "ice"], defend=_hit(0, 864),
                evade=_hit(0, 864), spells=[_cast([0, 1, 2], 9, 0, 10**9, lethal=False, recipe="requiem")])
    s["battle"]["enemy"]["type"] = "ashMabel"
    s["player"]["supplies"]["wines"] = 1
    assert choose_battle(s) == "turn.defend"
    s["ui"]["controls"].append("ash.blackGoat")
    assert choose_battle(s) == "ash.blackGoat"
    _select(s, [0], fatal)
    assert choose_battle(s) == "orb0"


def test_mirror_break_then_defend_without_consuming_box_on_cooldown():
    s = _battle(450, _hit(0, 320, 130, stance="charge"), defend=_hit(0, 410, 40),
                starOrbBox=_hit(0, 450), **{"break": _hit(0, 450, interrupt=True)})
    s["battle"]["enemy"].update(type="oldKing", mirrorsLeft=6)
    assert choose_battle(s) == "turn.break"
    s["preview"]["modes"]["break"] = {"error": "breakCooling"}
    assert choose_battle(s) == "turn.defend"
    s["player"]["supplies"]["watches"] = 2
    s["battle"]["enemy"].update(watchLeft=1, watchUses=1)
    assert choose_battle(s) == "inv.battle"
    s["battle"]["enemy"]["watchLeft"] = 0
    assert choose_battle(s) == "turn.defend"


@pytest.mark.parametrize("remaining,chance,expected", [
    (72, 65, "turn.defend"),
    (72, None, "turn.defend"),
    (73, 65, "turn.break"),
    (72, 100, "turn.break"),
])
def test_sleep_god_resistance_can_add_a_counter_missing_from_the_break_preview(remaining, chance, expected):
    # At depth 14 two interrupted-looking previews lost 72 more HP on commit.
    interrupt = _hit(0, remaining, interrupt=True, stance="charge", counter=0)
    if chance is not None:
        interrupt["breakChance"] = chance
    s = _battle(remaining - 10, _hit(157, max(0, remaining - 72), 72, counter=72, stance="charge"),
                defend=_hit(0, remaining - 18, 18), **{"break": interrupt})
    s["battle"]["enemy"]["type"] = "sleepGod"
    assert choose_battle(s) == expected


def test_resisted_draw_counts_bleed_once_in_addition_to_the_counter():
    # At depth 18 the slash showed a 52 counter, but losing the interrupt
    # changed 706 HP to 644. Requiem can also keep a zero-HP slash available.
    strike = _hit(129, 0, 62, counter=52, stance="charge", charged=True, lethal=False)
    interrupt = _hit(0, 62, interrupt=True, breakChance=50)
    s = _battle(52, strike, defend=_hit(0, 37, 25), **{"break": interrupt})
    assert choose_battle(s) == "turn.defend"
    interrupt["loss"] = 10
    assert choose_battle(s) == "turn.break"


def test_risky_break_remains_an_escape_when_no_defense_or_healing_survives():
    s = _battle(55, _hit(157, 0, 72, counter=72), defend=_hit(0, 0, 60),
                **{"break": _hit(0, 65, interrupt=True, breakChance=80)})
    assert choose_battle(s) == "turn.break"
    s["preview"]["modes"]["tonic"] = _hit(0, 250, 72)
    assert choose_battle(s) == "inv.battle"


def test_active_requiem_protects_against_a_resisted_break_until_it_expires():
    interrupt = _hit(0, 0, interrupt=True, breakChance=80, songLeft=2, lethal=False)
    s = _battle(0, _hit(157, 0, 72, counter=72), defend=_hit(0, 30), **{"break": interrupt})
    assert choose_battle(s) == "turn.break"
    interrupt["songExpires"] = True
    assert choose_battle(s) == "turn.defend"


def test_lone_orb_waits_for_pair_only_on_a_safe_long_fight():
    s = _battle(505, _hit(158, 493, 12), colors=["fire"],
                spells=[_cast([0], 307, 493, 12)], starOrbBox=_hit(0, 465, 40))
    s["player"]["learned"] = [{"item": {"id": "firebreak", "sequence": ["fire", "fire"]}}]
    assert choose_battle(s) == "turn.slash"
    s["preview"]["modes"]["starOrbBox"] = _hit(0, 505)
    assert choose_battle(s) == "inv.battle"
    s["preview"]["modes"]["slash"]["exposed"] = True
    assert choose_battle(s) == "orb0"
    s["preview"]["modes"]["slash"]["exposed"] = False
    s["battle"]["enemy"]["hp"] = 250
    assert choose_battle(s) == "orb0"


def _goat_with_low_stock():
    s = _battle(780, _hit(140, 772, 30, stance="lockedCharge", charged=True),
                colors=["light", "lightning"], target=27000, spells=[
                    _cast([0], 400, 797, 30), _cast([1], 330, 772, 30),
                    _cast([0, 1], 538, 772, 30),
                ])
    s["battle"]["enemy"]["type"] = "blackGoat"
    s["player"].update(max_hp=840, orbCapacity=25, stats={"atk": 315, "def": 222},
                       learned=[{"item": {"id": "natureEcho", "sequence": ["light", "lightning", "light"]}}])
    return s


def test_long_fight_builds_a_triple_instead_of_casting_each_drop():
    s = _goat_with_low_stock()
    assert choose_battle(s) == "turn.slash"
    s["ui"]["controls"].append("orb2")
    s["player"]["orbs"].append({"key": 3, "value": "light"})
    s["battle"]["orb_previews"].append(_cast([0, 1, 2], 1610, 772, 30, recipe="natureEcho"))
    assert choose_battle(s) == "orb0"
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [0], _hit(400, 797, 30))
    assert choose_battle(s) == "orb1"
    _select(s, [0, 1], _hit(538, 772, 30))
    assert choose_battle(s) == "orb2"
    _select(s, [0, 1, 2], _hit(1610, 772, 30))
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("case", ["wounded", "short", "ward", "high_gain", "pair", "inventory", "no_recipe"])
def test_building_a_triple_is_bounded_and_does_not_block_better_moves(case):
    s = _goat_with_low_stock()
    if case == "wounded":
        s["player"]["hp"] = 450
    elif case == "short":
        s["battle"]["enemy"]["hp"] = 1900
    elif case == "ward":
        s["battle"]["enemy"]["orbWard"] = 100
    elif case == "high_gain":
        s["battle"]["orb_previews"][0]["remainingHp"] = 837
    elif case == "pair":
        s["battle"]["orb_previews"][2]["total"] = 988
    elif case == "inventory":
        for i in range(2, 5):
            s["ui"]["controls"].append(f"orb{i}")
            s["player"]["orbs"].append({"key": i + 1, "value": "ice"})
    else:
        s["player"]["learned"] = []
    assert choose_battle(s) == "orb0"


def _last_three_drops():
    s = _battle(767, _hit(125, 770), target=41891, colors=["dark", "lightning", "ice"], spells=[
        _cast([0], 306, 770), _cast([1], 293, 770), _cast([2], 292, 770),
        _cast([0, 1, 2], 648, 770), _cast([2, 1], 603, 770, recipe="nova"),
    ])
    s["battle"]["enemy"]["type"] = "blackGoat"
    s["player"].update(max_hp=840, orbCapacity=24, stats={"atk": 336, "def": 218}, learned=[
        {"item": {"id": "nova", "sequence": ["ice", "lightning"]}},
        {"item": {"id": "jackMask", "sequence": ["lightning", "light", "dark"], "doubleUses": 2}},
    ])
    return s


def test_nearly_equal_pair_keeps_dark_orb_for_next_mask():
    s = _last_three_drops()
    assert choose_battle(s) == "orb2"
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [2], _hit(292, 770))
    assert choose_battle(s) == "orb1"
    _select(s, [2, 1], _hit(603, 770, recipe="nova"))
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("case", ["hurt", "weak", "unnamed", "named_triple", "learned_triple"])
def test_keep_triple_for_health_damage_or_recipe(case):
    s = _last_three_drops()
    triple, pair = s["battle"]["orb_previews"][-2:]
    if case == "hurt":
        pair.update(remainingHp=745)
    elif case == "weak":
        pair.update(total=510)
    elif case == "unnamed":
        pair.pop("recipe")
    elif case == "named_triple":
        triple.update(recipe="combo")
    else:
        s["player"]["learned"].append({"item": {"id": "combo", "sequence": ["dark", "lightning", "ice"]}})
    assert choose_battle(s) == "orb0"


def test_kaiser_waiting_turn_preserves_firebreak_instead_of_dumping_four_orbs():
    # Run 03, turn 1018. A free 129-damage swing is available between bursts.
    s = _battle(503, _hit(129, 510, healing=7, stance="waiting"), target=1017,
                colors=["fire", "fire", "fire", "lightning"], spells=[
                    _cast([0], 243, 510), _cast([3], 301, 510),
                    _cast([0, 1], 493, 510, recipe="firebreak"),
                    _cast([0, 1, 2], 624, 510), _cast([0, 1, 2, 3], 932, 510),
                ])
    s["battle"]["enemy"]["type"] = "kaiser"
    s["player"].update(max_hp=510, stats={"atk": 144, "def": 102},
                       learned=[{"item": {"id": "firebreak", "sequence": ["fire", "fire"]}}])
    assert choose_battle(s) == "orb3"


def test_compensated_hit_saves_a_slow_mixed_cast_but_respects_native_minimum_damage():
    # Run 03, turn 1573. Healing exactly covers the beak's 3 damage. A
    # five-tap cast saves fewer regular swings than the taps it needs.
    slash = _hit(248, 537, 3, healing=3, stance="breaker")
    s = _battle(537, slash, target=2540, colors=["ice", "ice", "dark", "lightning", "dark", "ice"],
                spells=[_cast([0], 229, 538, 2), _cast([0, 1], 483, 539, 1),
                        _cast([0, 1, 5, 2, 4], 805, 538, 2)])
    s["battle"]["enemy"].update(type="dullEagle", atk=137)
    s["player"].update(max_hp=540, stats={"atk": 171, "def": 132})
    assert choose_battle(s) == "turn.slash"
    # Even a stronger defense stat cannot override a native hit.
    s["player"]["stats"]["def"] = 150
    slash.update(healing=0, loss=7, remainingHp=530)
    assert choose_battle(s) == "orb0"
    slash.update(exposed=True, loss=0, remainingHp=537)
    assert choose_battle(s) == "orb0"


def test_zero_damage_does_not_delay_a_large_efficient_burst():
    # Run 03, turn 1563. Three orbs save over eleven 88-damage swings.
    s = _battle(540, _hit(88, 540, stance="waiting"), target=4500,
                colors=["fire", "dark", "fire"], spells=[_cast([0, 1, 2], 1112, 540, recipe="kingMask")])
    s["player"].update(max_hp=540, stats={"atk": 171, "def": 132})
    assert choose_battle(s) == "orb0"


def _resistant_boss():
    # D2 black goat turn 7402. The spell itself barely hits, but each of
    # the next two ordinary attacks gains another 352 damage.
    colors = ["lightning", "light", "dark"] + ["ice", "lightning", "fire"] * 2 + ["light"] * 3
    s = _battle(523, _hit(352, 504, 19, stance="ritual"), target=32499, colors=colors, spells=[
        _cast([0], 8, 504, 19), _cast([0, 1, 2], 50, 504, 19, recipe="jackMask"),
    ])
    s["battle"]["enemy"]["type"] = "blackGoat"
    s["player"].update(max_hp=1008, orbCapacity=12, learned=[
        {"item": {"id": "jackMask", "sequence": colors[:3], "doubleUses": 2}},
        {"item": {"id": "butterflyDance", "sequence": colors[3:6]}},
    ])
    return s


def test_resistant_boss_can_cast_a_double_slash_buff_through_a_weak_prefix():
    s = _resistant_boss()
    battle = s["battle"]
    assert choose_battle(s) == "orb0"
    battle["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [0], _hit(8, 504, 19))
    assert choose_battle(s) == "orb1"
    _select(s, [0, 1], _hit(16, 504, 19))
    assert choose_battle(s) == "orb2"
    _select(s, [0, 1, 2], _hit(50, 504, 19))
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("enemy", [
    {"doubleUses": 1}, {"doubleTurns": 2}, {"hp": 750}, {"type": "ashMabel"},
])
def test_double_slash_does_not_refresh_early_or_waste_a_scripted_turn(enemy):
    s = _resistant_boss()
    s["battle"]["enemy"].update(enemy)
    assert choose_battle(s) == "turn.slash"


def test_double_slash_needs_confirmed_effect_and_two_available_healing_sets_are_protected():
    s = _resistant_boss()
    del s["player"]["learned"][0]["item"]["doubleUses"]
    assert choose_battle(s) == "turn.slash"
    s["player"]["learned"][0]["item"]["doubleTurns"] = 2
    assert choose_battle(s) == "orb0"
    s["player"]["orbs"][4]["value"] = "light"
    assert choose_battle(s) == "turn.slash"


def _boss_with_banner():
    s = _resistant_boss()
    s["player"].update(hp=930)
    s["preview"]["modes"]["slash"]["remainingHp"] = 911
    for row in s["battle"]["orb_previews"]:
        row["remainingHp"] = 911
    s["player"]["orbs"][4]["value"] = "light"
    s["player"]["learned"].append({"item": {"id": "banner", "sequence": ["light", "light", "ice"]}})
    banner = _cast([1, 4, 3], 0, 1008, recipe="banner", bannerTurns=3)
    s["battle"]["orb_previews"].append(banner)
    return s, banner


def test_banner_and_dance_can_protect_two_heals_without_locking_up_both_lightning_orbs():
    s, banner = _boss_with_banner()
    assert choose_battle(s) == "orb0"
    s["battle"]["orb_previews"].remove(banner)
    assert choose_battle(s) == "turn.slash"
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [0], _hit(8, 911, 19))
    assert choose_battle(s) == "orb1"
    _select(s, [0, 1], _hit(16, 911, 19))
    assert choose_battle(s) == "orb2"


@pytest.mark.parametrize("cause", ["missing_light", "dangerous", "cooldown", "active"])
def test_unavailable_banner_cannot_replace_a_dance_in_the_reserve(cause):
    s, banner = _boss_with_banner()
    if cause == "missing_light":
        for orb in s["player"]["orbs"][-3:]:
            orb["value"] = "fire"
    elif cause == "dangerous":
        banner["lethal"] = True
    elif cause == "cooldown":
        banner["error"] = "bannerCooldown"
    else:
        s["preview"]["modes"]["slash"]["bannerTurns"] = 2
    assert choose_battle(s) == "turn.slash"


def test_resisted_long_fight_can_use_spare_mask_when_half_full():
    s = _resistant_boss()
    s["player"]["orbCapacity"] = 24
    assert choose_battle(s) == "orb0"
    s["player"]["orbCapacity"] = 25
    assert choose_battle(s) == "turn.slash"


def _ice_pack():
    colors = ["ice"] * 21 + ["lightning", "dark"]
    s = _battle(812, _hit(405, 806, 16, stance="ritual"), target=31617, colors=colors, spells=[
        _cast([0], 10, 810, 12), _cast([0, 1, 2, 3], 50, 822, 0, recipe="iceRampart"),
    ])
    s["battle"]["enemy"].update(type="blackGoat", guardian=False)
    s["player"].update(orbCapacity=23, learned=[
        {"item": {"id": "iceRampart", "sequence": ["ice"] * 4}}])
    return s


@pytest.mark.parametrize("held", ["light", "dark"])
def test_full_ice_pack_blocks_a_hit_to_make_room_for_missing_colors(held):
    s = _ice_pack()
    s["player"]["orbs"][-1]["value"] = held
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    for i in range(4):
        assert choose_battle(s) == f"orb{i}"
        _select(s, list(range(i + 1)), _hit(10 * (i + 1), 810, 12))
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("reason", ["fire", "light", "loss", "room", "buff", "short"])
def test_no_ice_clear_when_it_would_displace_a_better_turn(reason):
    s = _ice_pack()
    if reason in ("fire", "light"):
        s["player"]["orbs"][15]["value"] = reason
    elif reason == "loss":
        s["battle"]["orb_previews"][-1].update(loss=16, remainingHp=806)
    elif reason == "room":
        s["player"]["orbCapacity"] = 24
    elif reason == "buff":
        s["battle"]["enemy"]["doubleUses"] = 1
    else:
        s["battle"]["enemy"]["hp"] = 2300
    assert choose_battle(s) == "turn.slash"


def _dance_with_spare_lightning():
    # Fourth run, floor 27. Dark cannot drop into a full bag.
    colors = ["ice"] * 10 + ["fire"] * 7 + ["lightning"] * 4 + ["light"] * 3
    s = _battle(923, _hit(408, 920, 13, stance="ritual"), target=38883, colors=colors, spells=[
        _cast([0], 10, 923, 10), _cast([0, 17, 10], 35, 998, 10, recipe="butterflyDance"),
    ])
    s["battle"]["enemy"].update(type="blackGoat", guardian=False)
    s["player"].update(max_hp=1008, orbCapacity=24, stats={"atk": 501, "def": 257}, learned=[
        {"item": {"id": "butterflyDance", "sequence": ["ice", "lightning", "fire"],
                  "regenRate": 10, "regenTurns": 3}},
        {"item": {"id": "jackMask", "sequence": ["lightning", "light", "dark"], "doubleUses": 2}},
    ])
    return s


def test_spare_dance_opens_three_slots_and_keeps_next_mask_and_two_heals():
    s = _dance_with_spare_lightning()
    assert choose_battle(s) == "orb0"
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [0], _hit(10, 923, 10))
    assert choose_battle(s) == "orb17"
    _select(s, [0, 17], _hit(20, 923, 10))
    assert choose_battle(s) == "orb10"
    _select(s, [0, 17, 10], _hit(35, 998, 10))
    s["battle"]["orb_previews"] = [_cast([0, 17, 10, 1], 91, 925, 10)]
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("case", ["no_gain", "lightning", "room", "buff", "regen", "healthy", "dark", "no_mask"])
def test_no_early_dance_without_refill_or_surplus(case):
    s = _dance_with_spare_lightning()
    player, battle = s["player"], s["battle"]
    if case == "no_gain":
        battle["orb_previews"][-1]["remainingHp"] = 923
    elif case == "lightning":
        player["orbs"][20]["value"] = "fire"
    elif case == "room":
        player["orbCapacity"] = 25
    elif case == "buff":
        battle["enemy"]["doubleUses"] = 1
    elif case == "regen":
        battle["enemy"]["regenTurns"] = 1
    elif case == "healthy":
        player["hp"] = 978
    elif case == "dark":
        player["orbs"][-1]["value"] = "dark"
    else:
        player["learned"].pop()
    assert choose_battle(s) == "turn.slash"


def _full_bag_missing_dark():
    # D4, floor 27. No Jack until something makes room for a dark drop.
    colors = ["ice"] * 11 + ["fire"] * 7 + ["light"] * 5 + ["lightning"] * 2
    s = _battle(943, _hit(407, 936, 17, stance="ritual"), target=19684, colors=colors, spells=[
        _cast([18], 11, 936, 17), _cast([18, 19, 0], 0, 1035, 1, recipe="banner", bannerTurns=3),
    ])
    s["battle"]["enemy"].update(type="blackGoat", guardian=False)
    s["player"].update(max_hp=1044, orbCapacity=25, learned=[
        {"item": {"id": "banner", "sequence": ["light", "light", "ice"]}}])
    return s


def test_full_bag_can_spend_spare_banner_before_drops_are_lost():
    s = _full_bag_missing_dark()
    assert choose_battle(s) == "orb18"
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [18], _hit(11, 936, 17))
    assert choose_battle(s) == "orb19"
    _select(s, [18, 19], _hit(22, 936, 17))
    assert choose_battle(s) == "orb0"
    _select(s, [18, 19, 0], _hit(0, 1035, 1, recipe="banner", bannerTurns=3))
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("reason", ["dark", "light", "room", "active", "minor", "short", "buff"])
def test_no_early_banner_without_a_useful_refill(reason):
    s = _full_bag_missing_dark()
    player, battle = s["player"], s["battle"]
    if reason == "dark":
        player["orbs"][11]["value"] = "dark"
    elif reason == "light":
        player["orbs"][22]["value"] = "fire"
    elif reason == "room":
        player["orbCapacity"] = 26
    elif reason == "active":
        s["preview"]["modes"]["slash"]["bannerTurns"] = 2
    elif reason == "minor":
        battle["orb_previews"][-1]["remainingHp"] = 956
    elif reason == "short":
        battle["enemy"]["hp"] = 3000
    else:
        battle["enemy"]["doubleUses"] = 1
    assert choose_battle(s) == "turn.slash"


@pytest.mark.parametrize("tonics,remaining,enemy,choice", [
    (16, 911, "worm", "orb0"), (15, 911, "worm", "turn.slash"),
    (25, 500, "lakeGod", "turn.slash"), (25, 911, "abyssEye", "turn.slash"),
])
def test_spare_medicine_can_cover_the_second_heal_but_not_the_last(tonics, remaining, enemy, choice):
    s, banner = _boss_with_banner()
    s["battle"]["orb_previews"].remove(banner)
    s["battle"]["enemy"]["type"] = enemy
    s["player"]["supplies"].update(tonics=tonics, largeTonics=1)
    s["player"]["hp"] = remaining + 19
    s["preview"]["modes"]["slash"]["remainingHp"] = remaining
    for row in s["battle"]["orb_previews"]:
        row["remainingHp"] = remaining
    assert choose_battle(s) == choice
    s["player"]["orbs"][7]["value"] = "light"
    assert choose_battle(s) == "turn.slash"


def test_full_bag_prices_cast_time_separately_from_each_orb_tap():
    s = _battle(900, _hit(180, 900), colors=["fire"] * 9, spells=[
        _cast([0], 130, 900), _cast([0, 1, 2], 420, 900),
    ])
    assert choose_battle(s) == "turn.slash"
    s["player"]["orbCapacity"] = 9
    assert choose_battle(s) == "orb0"
    s["battle"]["orb_previews"][-1]["total"] = 220
    assert choose_battle(s) == "turn.slash"


def test_spear_cast_uses_enemy_preview_and_does_not_replace_its_active_effect():
    s = _battle(900, _hit(300, 900), colors=["lightning"] * 10, spells=[
        _cast([0], 120, 900), _cast([0, 1, 2], 250, 900, recipe="runningThunder"),
    ])
    s["player"].update(orbCapacity=10, learned=[
        {"item": {"id": "runningThunder", "sequence": ["lightning"] * 3, "spearTurns": 3}},
    ])
    assert choose_battle(s) == "orb0"
    s["battle"]["enemy"]["spearTurns"] = 1
    assert choose_battle(s) == "turn.slash"
    s["battle"]["enemy"]["spearTurns"] = 0
    s["battle"]["orb_previews"][1]["total"] = 25
    assert choose_battle(s) == "turn.slash"


def test_full_bag_uses_one_duplicate_to_finish_a_two_swing_fight():
    # D3 raven, turn 63. Use the duplicate instead of a unique color.
    s = _ordinary(["light", "lightning", "lightning", "fire", "dark"], [
        _cast([0], 199, 900, battleEnds=True), _cast([1], 196, 900, battleEnds=True),
    ])
    s["preview"]["modes"]["slash"] = _hit(84, 886, 14)
    s["battle"]["enemy"]["hp"] = 99
    s["player"]["orbCapacity"] = 5
    assert choose_battle(s) == "orb1"
    s["player"]["orbCapacity"] = 6
    assert choose_battle(s) == "turn.slash"


def test_full_bag_pair_finishes_a_longer_fight_but_not_a_two_swing_fight():
    s = _ordinary(["ice"] * 5 + ["dark"], [_cast([0, 1], 880, 900, battleEnds=True)])
    s["player"]["orbCapacity"] = 6
    s["preview"]["modes"]["slash"] = _hit(110, 888, 12)
    s["battle"]["enemy"]["hp"] = 220
    assert choose_battle(s) == "turn.slash"
    s["battle"]["enemy"]["hp"] = 411
    assert choose_battle(s) == "orb0"
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [0], _hit(380, 888, 12))
    assert choose_battle(s) == "orb1"
    _select(s, [0, 1], _hit(880, 900, battleEnds=True))
    assert choose_battle(s) == "turn.enchanted"


def _charged_skeleton():
    # Folly, depth 3. The break prevents damage but still needs a second turn.
    s = _ordinary(["lightning", "ice", "light", "fire", "dark", "lightning", "fire"],
                  [_cast([0], 297, 414, battleEnds=True)],
                  queenMask=["dark", "light", "ice"], firebreak=["fire", "fire"])
    s["player"].update(hp=404, max_hp=420, orbCapacity=7)
    s["battle"]["enemy"].update(type="skeleton", hp=147)
    s["preview"]["modes"] = {"slash": _hit(137, 398, 16, stance="charge"),
                              "break": _hit(0, 414, interrupt=True, stance="charge")}
    s["ui"]["controls"].append("turn.break")
    return s


def test_full_bag_can_finish_before_the_break_and_commits_only_after_preview():
    s = _charged_skeleton()
    assert choose_battle(s) == "orb0"
    s["battle"]["slash_preview"] = s["preview"]["modes"]["slash"]
    _select(s, [0], _hit(297, 414, battleEnds=True))
    assert choose_battle(s) == "turn.enchanted"


@pytest.mark.parametrize("case", ["boss", "tutorial", "ward", "space", "ration", "loss", "not_final", "break_kill"])
def test_single_orb_finish_does_not_replace_a_needed_break(case):
    s = _charged_skeleton()
    if case == "boss":
        s["battle"]["enemy"]["guardian"] = True
    elif case == "tutorial":
        s["progress"] = {"breakGuidePending": True}
    elif case == "ward":
        s["battle"]["enemy"]["orbWard"] = 100
    elif case == "space":
        s["player"]["orbCapacity"] = 8
    elif case == "ration":
        s["battle"]["ration_orbs"] = True
    elif case == "loss":
        s["battle"]["orb_previews"][0]["remainingHp"] = 413
    elif case == "not_final":
        s["battle"]["orb_previews"][0]["battleEnds"] = False
    else:
        s["preview"]["modes"]["break"]["battleEnds"] = True
    assert choose_battle(s) == "turn.break"


def test_full_bag_can_use_a_duplicate_after_reserving_two_complete_casts():
    s = _ordinary(["fire"] * 6, [_cast([0], 680, 900, battleEnds=True)], firebreak=["fire", "fire"])
    s["battle"]["enemy"]["hp"] = 290
    s["player"]["orbCapacity"] = 6
    assert choose_battle(s) == "orb0"
    s["player"]["orbs"] = s["player"]["orbs"][:4]
    s["player"]["orbCapacity"] = 4
    assert choose_battle(s) == "turn.slash"


@pytest.mark.parametrize("fields", [
    {}, {"battleEnds": False}, {"battleEnds": True, "lethal": True},
    {"battleEnds": True, "remainingHp": 800}, {"battleEnds": True, "error": "blocked"},
])
def test_full_bag_never_trades_hp_or_guesses_at_unconfirmed_kills(fields):
    row = _cast([0], 700, 900) | fields
    s = _ordinary(["light"] * 6, [row])
    s["player"]["orbCapacity"] = 6
    s["battle"]["enemy"]["hp"] = 390
    assert choose_battle(s) == "turn.slash"


def test_full_bag_shortcut_keeps_both_sustained_heals_and_the_next_double_slash():
    colors = ["fire", "fire", "lightning", "lightning", "ice", "ice", "light", "dark"]
    s = _ordinary(colors, [_cast([0], 600, 900, battleEnds=True), _cast([7], 600, 900, battleEnds=True)],
                  butterflyDance=["ice", "lightning", "fire"], jackMask=["lightning", "light", "dark"])
    s["battle"]["enemy"]["hp"] = 390
    s["player"]["orbCapacity"] = len(colors)
    assert choose_battle(s) == "turn.slash"


def test_free_swing_budget_keeps_the_last_healing_sequence_by_element():
    # Both pairs leave three orbs. Only the second pair leaves ice, lightning
    # and fire available for Butterfly Dance.
    s = _battle(900, _hit(100, 900), target=1000,
                colors=["ice", "lightning", "fire", "dark", "dark"],
                spells=[_cast([0, 1], 455, 900), _cast([3, 4], 380, 900)])
    s["player"].update(stats={"atk": 140, "def": 150}, learned=[
        {"item": {"id": "butterflyDance", "sequence": ["ice", "lightning", "fire"]}},
    ])
    assert choose_battle(s) == "orb3"


def test_a_box_is_not_worth_a_full_incoming_hit_for_one_more_orb():
    # Archived dullEagle turn 1355. The box took 42 HP against 69 slash damage.
    s = _battle(320, _hit(69, 278, 42, stance="breaker"), target=4253,
                starOrbBox=_hit(0, 278, 42))
    s["player"]["max_hp"] = 360
    assert choose_battle(s) == "turn.slash"
    s["battle"]["enemy"]["orbWard"] = 4253
    s["preview"]["modes"]["slash"].update(total=0, requiresOrbs=True)
    assert choose_battle(s) == "inv.battle"
    _inventory(s, "tonic", "starOrbBox")
    assert choose_battle(s) == "inv.use.2"


@pytest.mark.parametrize("reason", ["slashSealed", "unbeatable", "orbWardActive"])
def test_no_orbs_and_a_blocked_slash_can_recover_without_defending_forever(reason):
    s = _battle(500, {"unavailable": True, "error": reason}, defend=_hit(0, 490, 10),
                starOrbBox=_hit(0, 450, 50))
    s["battle"]["enemy"]["guardian"] = False
    assert choose_battle(s) == "inv.battle"


def test_old_king_has_time_for_a_box_before_the_mirror_phase():
    # The old king's late second phase repeatedly offered a 33 HP counter.
    s = _battle(596, _hit(230, 563, 33), target=6773, starOrbBox=_hit(0, 563, 33))
    s["battle"]["enemy"]["type"] = "oldKing"
    s["player"]["max_hp"] = 720
    assert choose_battle(s) == "inv.battle"
    s["battle"]["enemy"]["hp"] = 738
    assert choose_battle(s) == "turn.slash"


def test_high_defense_finishes_the_last_oni_hits_without_refilling():
    s = _battle(780, _hit(141, 777, 3), target=1243, starOrbBox=_hit(0, 777, 3))
    s["player"]["max_hp"] = 780
    s["battle"]["enemy"].update(atk=163, type="oniWarrior", maxHp=16000)
    assert choose_battle(s) == "turn.slash"
    s["preview"]["modes"]["slash"].update(total=0, requiresOrbs=True)
    assert choose_battle(s) == "inv.battle"


def test_last_boxes_survive_cheap_black_goat_replies_but_not_a_seal():
    s = _battle(922, _hit(153, 911, 19), target=2592, starOrbBox=_hit(0, 903, 19))
    s["player"].update(max_hp=930, supplies={"starOrbBoxes": 2})
    s["battle"]["enemy"].update(type="blackGoat", maxHp=24999)
    assert choose_battle(s) == "turn.slash"
    s["player"]["supplies"]["starOrbBoxes"] = 3
    assert choose_battle(s) == "inv.battle"
    s["player"]["supplies"]["starOrbBoxes"] = 1
    s["preview"]["modes"]["slash"].update(total=0, requiresOrbs=True)
    assert choose_battle(s) == "inv.battle"


def test_ward_cut_counts_even_when_the_larger_displayed_hit_is_physical():
    s = _battle(700, _hit(180, 680, 20, orbWardAfter=700), target=900,
                colors=["light", "dark", "fire"], spells=[
                    _cast([2], 140, 680, 20, orbWardAfter=560),
                    _cast([0, 1], 125, 680, 20, orbWardAfter=325, recipe="soulArrow"),
                ])
    s["battle"]["enemy"].update(orbWard=700, guardian=False)
    assert choose_battle(s) == "orb0"


def test_ward_only_progress_is_preferred_over_repeating_a_zero_damage_attack():
    s = _battle(600, _hit(0, 600, requiresOrbs=True, orbWardAfter=500), target=500,
                colors=["light", "dark"], spells=[
                    _cast([0], 0, 600, orbWardAfter=500),
                    _cast([0, 1], 0, 585, 15, orbWardAfter=495, recipe="soulArrow"),
                ])
    s["battle"]["enemy"]["orbWard"] = 500
    assert choose_battle(s) == "orb0"


def test_selected_prefix_uses_the_same_slash_budget_as_the_first_orb():
    # Turn 4263. Looking at the first light orb as the baseline would
    # overestimate the free physical damage and stop one orb before the kill.
    slash = _hit(143, 454, 32)
    first = _cast([0], 360, 470, 32)
    second = _cast([0, 1], 782, 502, battleEnds=True, recipe="cure")
    s = _battle(486, slash, target=756, colors=["light", "light", "ice", "dark"],
                spells=[first, second])
    s["battle"]["enemy"].update(type="yellowSoul", guardian=False, atk=195)
    s["player"].update(max_hp=540, stats={"atk": 240, "def": 154}, learned=[
        {"item": {"id": "queenMask", "sequence": ["dark", "light", "ice"]}},
        {"item": {"id": "cure", "sequence": ["light", "light"]}},
    ])
    assert choose_battle(s) == "orb0"
    s["battle"]["slash_preview"] = slash
    _select(s, [0], first)
    assert choose_battle(s) == "orb1"
    _select(s, [0, 1], second)
    assert choose_battle(s) == "turn.enchanted"


def test_spell_advances_through_a_lethal_prefix_but_can_undo_a_dead_end():
    fatal = _hit(50, 0, 280)
    s = _battle(100, fatal, target=400, colors=["light", "dark", "ice"],
                spells=[_cast([0, 1, 2], 440, 30, 70, battleEnds=True)])
    assert choose_battle(s) == "orb0"
    _select(s, [0], fatal)
    assert choose_battle(s) == "orb1"
    _select(s, [0, 1], fatal)
    assert choose_battle(s) == "orb2"
    _select(s, [0, 1, 2], _hit(440, 30, 70, battleEnds=True))
    assert choose_battle(s) == "turn.enchanted"
    _select(s, [1, 0], fatal)
    assert choose_battle(s) == "orb0"


def test_extra_attack_does_not_spend_a_watch_or_interrupt_before_the_followup():
    s = _battle(120, _hit(280, 120, stance="charge", extra=True), tonic=_hit(0, 400),
                **{"break": _hit(0, 120, interrupt=True)})
    s["battle"]["enemy"]["wineTurn"] = "ready"
    assert choose_battle(s) == "turn.slash"
    s["battle"]["enemy"]["wineTurn"] = "followup"
    s["preview"]["modes"]["slash"].update(extra=False, remainingHp=40, loss=80)
    assert choose_battle(s) == "turn.break"
    s["preview"]["modes"]["break"] = {"error": "breakCooling"}
    s["player"]["supplies"].update(watches=1, wines=1)
    assert choose_battle(s) == "turn.slash"
    del s["battle"]["enemy"]["wineTurn"]
    s["preview"]["modes"]["tonic"] = {"error": "followupBusy"}
    assert choose_battle(s) == "turn.slash"


def test_wine_limit_comes_from_the_host_and_does_not_reopen_an_empty_inventory():
    s = _battle(80, _hit(150, 0, 110), defend=_hit(0, 20, 60))
    s["player"]["supplies"]["wines"] = 3
    s["battle"]["enemy"].update(wineUses=1, wineLeft=1)
    assert choose_battle(s) == "inv.battle"
    s["battle"]["enemy"]["wineLeft"] = 0
    assert choose_battle(s) == "turn.defend"


@pytest.mark.parametrize(("small_after", "button"), [(380, "inv.use.2"), (195, "inv.use.1")])
def test_dose_accounts_for_the_counter_and_uses_the_smallest_effective_tonic(small_after, button):
    s = _battle(160, _hit(120, 55, 105), tonic=_hit(0, small_after, 105),
                largeTonic=_hit(0, 520, 105))
    assert choose_battle(s) == "inv.battle"
    _inventory(s, "largeTonic", "tonic")
    assert choose_battle(s) == button
    for row in s["ui"]["inventory"]:
        row["reason"] = "unavailable"
    assert choose_battle(s) == "inv.close"


def test_short_fight_does_not_take_an_extra_hit_to_top_up():
    s = _battle(245, _hit(350, 228, 17), target=650, tonic=_hit(0, 498, 17))
    assert choose_battle(s) == "turn.slash"


def test_low_potion_yield_can_wait_for_a_quieter_turn():
    s = _battle(270, _hit(240, 190, 80), tonic=_hit(0, 290, 80))
    s["player"]["tonic_heal"] = 100
    assert choose_battle(s) == "turn.slash"
    s["preview"]["modes"]["tonic"] = _hit(0, 370)
    assert choose_battle(s) == "inv.battle"


@pytest.mark.parametrize(("count", "damage", "action"), [
    (14, 550, "turn.slash"),  # A critical slash can erase this small advantage.
    (8, 850, "turn.slash"),   # Keep a complete five-orb cast available.
    (9, 850, "orb0"),
])
def test_resisted_damage_needs_a_meaningful_payoff_and_orbs_in_reserve(count, damage, action):
    s = _battle(650, _hit(400, 610, 40), colors=["fire", "fire", "dark", "dark"] + ["ice"] * (count - 4),
                spells=[_cast([0], 8, 610, 40), _cast([0, 1, 2, 3], damage, 610, 40, recipe="cinderRift")])
    assert choose_battle(s) == action


def test_banner_can_replace_a_tonic_against_high_spell_resistance():
    # Archived worm turn 6759. The banner also pulses on subsequent turns.
    s = _battle(273, _hit(417, 250, 23), colors=["light", "light", "ice"], tonic=_hit(0, 509, 23),
                spells=[_cast([0], 8, 270, 23), _cast([0, 1, 2], 0, 333, 23, recipe="banner", bannerTurns=3)])
    assert choose_battle(s) == "orb0"


def test_butterfly_dance_heals_over_time_and_can_expire_before_another_cast():
    # Turn 7559. Three 90 HP pulses beat a smaller spell and leave a
    # physical attack available while regeneration is already running.
    s = _battle(290, _hit(645, 290, exposed=True), target=44876,
                colors=["ice", "lightning", "fire", "light", "light"],
                tonic=_hit(0, 560), spells=[
                    _cast([3], 9, 290),
                    _cast([3, 4, 0], 0, 362, recipe="banner", bannerTurns=3),
                    _cast([0, 1, 2], 32, 380, recipe="butterflyDance"),
                ])
    s["player"]["learned"] = [{"item": {"id": "butterflyDance", "regenRate": 10,
                                        "regenTurns": 3, "sequence": ["ice", "lightning", "fire"]}}]
    assert choose_battle(s) == "orb0"
    s["battle"]["enemy"].update(regenTurns=2, regenRate=10)
    s["preview"]["modes"]["slash"].update(remainingHp=347, healing=90, loss=33)
    assert choose_battle(s) == "turn.slash"


def test_requiem_expiring_at_zero_prioritizes_enough_hp_for_the_next_turn():
    s = _battle(0, _hit(350, 63, 6, songExpires=True, stance="ritual"),
                tonic=_hit(0, 322, 6), largeTonic=_hit(0, 581, 6))
    assert choose_battle(s) == "inv.battle"
    s["preview"]["modes"]["slash"].update(songLeft=2, songExpires=False)
    assert choose_battle(s) == "turn.slash"


def test_owl_uses_the_larger_tonic_before_twenty_uninterrupted_hits():
    s = _battle(420, _hit(330, 390, 30), target=5100, tonic=_hit(0, 610, 30),
                largeTonic=_hit(0, 865, 30))
    s["battle"]["enemy"].update(type="owl", prisonLord=True, maxHp=10000, opening_hit=30)
    assert choose_battle(s) == "inv.battle"
    _inventory(s, "tonic", "largeTonic")
    assert choose_battle(s) == "inv.use.2"
    s["battle"]["enemy"]["owlRenewed"] = True
    assert choose_battle(s) == "inv.close"
