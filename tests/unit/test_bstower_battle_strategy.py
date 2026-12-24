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
