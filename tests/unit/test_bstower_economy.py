"""Offline Winter Tower shop, equipment and pre-fight decisions."""

import pytest

from plans.resonance_pc.src.actions._bstower_events import choose_event, forge_ready, supply_budget, supply_needs
from plans.resonance_pc.src.actions._bstower_gear import choose_gear, gear_score
from plans.resonance_pc.src.actions._bstower_route import prepare_route


def _snapshot(depth=9, **player):
    return {
        "scene": "map", "floor": depth - 1, "ui": {"controls": ["inv.bag"]},
        "player": {"gold": 610, "hp": 360, "max_hp": 360, "orbCapacity": 12, **player},
    }


def test_optional_orbs_do_not_send_a_stocked_party_to_one_more_camp():
    colors = ["light", "dark", "ice", "light", "fire", "lightning"] * 2
    s = _snapshot(depth=20, orbCapacity=20, orbs=[{"value": c} for c in colors])
    assert not any(k.startswith("orb-") for k in supply_needs(s, travel=True))
    assert supply_needs(s)["orb-light"] == supply_needs(s)["orb-dark"] == 1
    # The same count of the wrong colors cannot fund the opening casts.
    s["player"]["orbs"] = [{"value": "fire"} for _ in colors]
    assert supply_needs(s, travel=True)["orb-light"] >= 1
    s["player"]["orbs"] = [{"value": c} for c in colors + colors[:5]]
    s["floor"] = 21
    assert supply_needs(s, travel=True)["orb-lightning"] == 1


def _shop(s, *rows, tab="buySupplies", vendor="mabelRest"):
    choices = [dict(row, index=i, tab=tab) for i, row in enumerate(rows, 1)]
    choices.append({"label": "leave", "index": len(choices) + 1})
    s["ui"] = {"choices": choices, "vendor": vendor, "service_tab": tab,
               "controls": [f"choice{r['index']}" for r in choices if not r.get("disabled")]}


def _product(name, price, kind="supply", **attrs):
    return {"action": {"kind": "buy", "id": name},
            "product": {"kind": kind, "id": name, "price": price, **attrs}}


def _service(item, price):
    action = {"kind": "rest"} if item == "rest" else {"kind": "trade", "id": item}
    return {"action": action, "cost": price, "confirmService": True}


def _bag(s, *ids):
    s["ui"] = {"menu": "inventory", "inventory_tab": "supplies",
               "inventory": [{"id": key, "index": i, "use": "itemUse"} for i, key in enumerate(ids, 1)],
               "controls": ["inv.close", *(f"inv.use.{i + 1}" for i in range(len(ids)))]}


def _book(name, *sequence):
    return {"value": name, "item": {"id": name, "sequence": list(sequence)}}


def test_first_guardian_completes_fire_casts_without_overfilling():
    # Recorded successful rematch on F9. Four additional fire orbs
    # complete two Calamity Moons and a Butterfly Dance.
    held = ("dark", "light", "ice", "lightning", "fire", "ice", "lightning", "light")
    s = _snapshot(8, gold=162, supplies={"tonics": 8, "starOrbBoxes": 1},
                  orbs=[{"value": elem} for elem in held],
                  learned=[_book("calamityMoon", "fire", "fire", "light"),
                           _book("butterflyDance", "ice", "lightning", "fire"),
                           _book("queenMask", "dark", "light", "ice")])
    s["progress"] = {"deepest": 8}
    _shop(s, _product("tonic", 30), _product("orb-fire", 25, remaining=15), vendor="merchant")
    assert supply_needs(s)["orb-fire"] == 4
    assert choose_event(s) == "choice2"
    ui = s["ui"]
    ui["purchase"] = {"index": 2, "cost": 25, "quantity": 1, "limit": 4}
    ui["controls"] += ["purchase.ok", "purchase.max", "purchase.cancel"]
    assert choose_event(s) == "purchase.max"
    ui["purchase"].update(cost=100, quantity=4)
    assert choose_event(s) == "purchase.ok"
    ui["purchase"].update(cost=125)
    assert choose_event(s) == "purchase.cancel"


def test_high_tier_lake_and_prison_plan_two_five_orb_casts_on_the_same_budget():
    volley = _book("heavySoulVolley", "light", "light", "dark", "light", "light")
    rain = _book("starRain", "light", "light", "light", "dark", "ice")
    dance = _book("butterflyDance", "ice", "lightning", "fire")
    arrow = _book("heavySoulArrow", "light", "light", "dark", "light")
    s = _snapshot(13, orbCapacity=20, learned=[volley, rain, dance, arrow],
                  supplies={"tonics": 22, "largeTonics": 5})
    s.update(supply_depth=21, difficulty_index=4)

    def needs():
        return {k[4:]: n for k, n in supply_needs(s).items() if k.startswith("orb-")}

    assert needs() == {"light": 8, "dark": 2, "ice": 2, "lightning": 1, "fire": 1}
    s["shop_pickups"] = ["light", "dark"]
    assert needs() == {"light": 7, "dark": 1, "ice": 2, "lightning": 1, "fire": 1}
    s.pop("shop_pickups")
    s["supply_depth"] = 18
    assert needs() == {"light": 5, "dark": 1, "ice": 1, "lightning": 1, "fire": 1}
    s["supply_depth"] = 21
    s["difficulty_index"] = 2
    earlier = needs()
    s["difficulty_index"] = 4
    s["player"]["learned"].remove(volley)
    assert needs() == earlier


def test_shop_quota_finishes_a_spell_before_buying_duplicate_light():
    s = _snapshot(13, orbCapacity=23, supplies={"tonics": 14, "largeTonics": 5},
                  learned=[_book("heavySoulArrow", "light", "light", "dark", "light"),
                           _book("queenMask", "dark", "light", "ice")])
    s["supply_depth"] = 22
    _shop(s, _product("orb-light", 25, remaining=4), _product("orb-dark", 25, remaining=4))
    assert choose_event(s) == "choice1"
    # The shared four-orb quota has room for three light plus one dark.
    ui = s["ui"]
    ui["purchase"] = {"index": 1, "cost": 75, "quantity": 3, "limit": 4}
    ui["controls"] += ["purchase.ok", "purchase.max", "purchase.cancel"]
    assert choose_event(s) == "purchase.ok"
    ui.pop("purchase")
    ui["controls"] = ["choice1", "choice2", "choice3"]
    s["player"]["orbs"] = [{"value": "light"}, {"value": "light"}]
    assert choose_event(s) == "choice2"
    s["player"]["orbs"].append({"value": "dark"})
    assert choose_event(s) == "choice1"
    s["player"]["orbs"] *= 8
    assert choose_event(s) == "choice3"


def test_checkout_reserves_the_missing_ground_color_and_cancels_an_excess_order():
    # A saved game can resume at the quantity selector beside a loose orb.
    s = _snapshot(8, orbCapacity=6, supplies={"tonics": 12, "largeTonics": 2},
                  orbs=[{"value": c} for c in ("light", "fire", "ice", "lightning")])
    s["pos"] = 3
    tiles = [{"kind": "empty", "p": p, "can_transit": True} for p in range(64)]
    tiles[2].update(kind="orb", element="fire")
    s["map"] = {"tiles": tiles}
    _shop(s, _product("orb-fire", 25, remaining=10), vendor="merchant")
    s["ui"].update(purchase={"index": 1, "cost": 50, "quantity": 2, "limit": 2},
                   controls=["purchase.ok", "purchase.cancel"])
    budget = supply_budget(s)
    prepare_route(s, {})
    assert supply_needs(s)["orb-fire"] == 1 and supply_budget(s) == budget
    assert choose_event(s) == "purchase.cancel"
    s["ui"]["purchase"].update(cost=25, quantity=1)
    assert choose_event(s) == "purchase.ok"
    tiles[2]["guard"] = 0
    prepare_route(s, {})
    assert supply_needs(s)["orb-fire"] == 2


@pytest.mark.parametrize("depth", [25, 26, 27, 28])
def test_late_orb_plan_protects_two_heals_then_two_masks_even_above_stock_target(depth):
    books = [_book("butterflyDance", "ice", "lightning", "fire"),
             _book("jackMask", "lightning", "light", "dark")]
    colors = ["light"] * 10 + ["lightning"] * 7 + ["fire"] * 4
    s = _snapshot(depth, orbCapacity=24, orbs=[{"value": c} for c in colors], learned=books)
    needs = supply_needs(s)
    assert needs["orb-ice"] == 2 and needs["orb-dark"] == 1
    s["player"]["orbs"].pop()
    needs = supply_needs(s)
    assert needs["orb-ice"] == 2 and needs["orb-dark"] == 2
    s["player"]["orbs"] += [{"value": c} for c in ("ice", "ice", "dark", "dark")]
    assert not any(item.startswith("orb-") for item in supply_needs(s))


def test_resupply_uses_target_depth_and_counts_large_tonics_twice():
    s = _snapshot(1, gold=0, supplies={"tonics": 8, "largeTonics": 2}, level_cost=252)
    s["progress"] = {"deepest": 21}
    needs = supply_needs(s)
    assert needs["tonic"] == 12 and needs["largeTonic"] == 6 and needs["level"] == 1
    assert all(type(n) is int and n > 0 for n in needs.values())
    s["player"]["supplies"]["largeTonics"] += 6
    assert not {"tonic", "largeTonic"}.intersection(supply_needs(s))
    s["supply_depth"] = 9
    assert supply_needs(s)["starOrbBox"] == 1


def test_late_burst_damage_needs_a_large_dose_even_with_many_small_tonics():
    s = _snapshot(22, supplies={"tonics": 27, "largeTonics": 1})
    assert "tonic" not in supply_needs(s)
    assert supply_needs(s)["largeTonic"] == 1
    _shop(s, _product("largeTonic", 60, remaining=2))
    assert choose_event(s) == "choice1"
    s["player"]["supplies"]["largeTonics"] = 2
    assert "largeTonic" not in supply_needs(s)


def test_tonic_precedes_orbs_and_out_of_stock_items_are_skipped():
    s = _snapshot(22, gold=100, supplies={})
    _shop(s, _product("orb-light", 25), _product("tonic", 30), _product("largeTonic", 60, locked=True))
    assert choose_event(s) == "choice2"
    s["ui"]["choices"][1]["product"]["remaining"] = 0
    assert choose_event(s) == "choice1"
    s["ui"]["choices"][0]["disabled"] = True
    assert choose_event(s) == "choice4"


def test_protect_key_for_route_door_but_not_prison():
    s = _snapshot(15, gold=124, keys={"blue": 0})
    s["map"] = {"route": [1], "tiles": [{"kind": "door", "color": "blue", "p": 1}]}
    _shop(s, _product("tonic", 30), _product("masterKey", 124))
    assert choose_event(s) == "choice2"
    s["map"]["tiles"][0]["prisonGate"] = True
    assert choose_event(s) == "choice1"


def test_smith_preserves_opening_casts_and_recovery():
    sword = {"slot": "weapon", "id": "wyvernSword", "qualityStars": 3,
             "forgeCost": 64, "forgeLimit": 5, "forged": 0}
    s = _snapshot(11, equipped=[{"key": "weapon", "value": sword["id"], "item": sword}])
    _shop(s, _service("forge", 64), tab="forge", vendor="polarBear")
    s["player"]["gold"] = supply_budget(s) + 63
    assert choose_event(s) == "choice2"
    s["player"]["gold"] += 1
    assert choose_event(s) == "choice1"
    sword.update(forged=5)
    assert "forge" not in supply_needs(s)
    assert choose_event(s) == "choice2"


def test_temporary_weapon_does_not_take_third_forge_before_dull_eagle():
    staff = {"id": "mageStaff", "qualityStars": 2, "forgeCost": 192, "forgeLimit": 5, "forged": 2}
    s = _snapshot(5, equipped=[{"key": "weapon", "item": staff}])
    _shop(s, _service("forge", 192), tab="forge")
    assert choose_event(s) == "choice2"


def test_early_smith_saves_second_forge_until_needed_for_progress():
    weapon = {"id": "knightSword", "qualityStars": 2, "forgeCost": 128, "forgeLimit": 5, "forged": 1}
    s = _snapshot(5, equipped=[{"key": "weapon", "item": weapon}])
    _shop(s, _service("forge", 128), tab="forge")
    assert not forge_ready(s) and "forge" not in supply_needs(s)
    assert choose_event(s) == "choice2"
    for progress in ({"deathCount": 1}, {"deepest": 6}):
        s["progress"] = progress
        s["player"]["gold"] = supply_budget(s) + 128
        assert forge_ready(s) and choose_event(s) == "choice1"
        s["player"]["gold"] -= 1
        assert not forge_ready(s) and choose_event(s) == "choice2"
    s["progress"] = {}
    weapon.update(id="wyvernSword", qualityStars=3)
    s["player"]["gold"] = supply_budget(s) + 128
    assert forge_ready(s)


def test_fast_high_tier_defers_expensive_temporary_forges_without_disabling_upgrades():
    weapon = {"id": "wyvernSword", "qualityStars": 3, "forgeCost": 256, "forgeLimit": 5, "forged": 3}
    s = _snapshot(11, gold=2000, equipped=[{"key": "weapon", "item": weapon}])
    s.update(strategy="fast", difficulty_index=4)
    _shop(s, _service("forge", 256), tab="forge")
    assert not forge_ready(s) and "forge" not in supply_needs(s)
    assert choose_event(s) == "choice2"
    for change in ({"strategy": "balanced"}, {"difficulty_index": 2},
                   {"supply_depth": 20}, {"progress": {"deathCount": 1}}):
        assert forge_ready(s | change)
    weapon.update(forged=2, forgeCost=192)
    assert forge_ready(s)
    weapon.update(id="uchigatana", forged=4, forgeCost=320)
    assert forge_ready(s)


def test_fast_high_tier_funds_next_casts_even_when_arriving_with_a_full_bag():
    s = _snapshot(13, orbs=[{"value": c} for c in ["fire", "light", "dark", "ice"] * 3],
                  supplies={"tonics": 9, "starOrbBoxes": 0})
    s.update(strategy="fast", difficulty_index=3)
    assert supply_budget(s) == 6 * 25 + 3 * 30 + 2 * 40
    assert supply_budget(s, include_boxes=False) == 6 * 25 + 3 * 30
    assert supply_budget(s | {"strategy": "balanced"}) == 0
    assert supply_budget(s | {"difficulty_index": 2}) == 0
    s["player"]["supplies"].update(tonics=12, starOrbBoxes=2)
    assert supply_budget(s) == 6 * 25


def test_fast_route_releases_prison_stock_after_equipping_the_shield():
    # F25 had 17 tonic equivalents but visited three shops to top up.
    s = _snapshot(25, orbCapacity=23, supplies={"tonics": 7, "largeTonics": 5, "starOrbBoxes": 2},
                  equipped=[{"key": "armor", "value": "neroShield"}],
                  learned=[_book("butterflyDance", "ice", "lightning", "fire"),
                           _book("jackMask", "lightning", "light", "dark")])
    s.update(strategy="fast", difficulty_index=4)
    assert "tonic" not in supply_needs(s)
    assert "starOrbBox" not in supply_needs(s)
    assert "tonic" in supply_needs(s | {"progress": {"deathCount": 1}})
    assert "tonic" in supply_needs(s | {"strategy": "balanced"})
    assert "tonic" in supply_needs(s | {"floor": 21})
    assert "tonic" in supply_needs(s | {"player": s["player"] | {"equipped": []}})
    colors = ["ice", "lightning", "fire"] * 2
    s["player"]["orbs"] = [{"value": c} for c in colors]
    assert not any(k.startswith("orb-") for k in supply_needs(s, travel=True))
    assert {k: n for k, n in supply_needs(s).items() if k.startswith("orb-")} == {
        "orb-lightning": 2, "orb-light": 2, "orb-dark": 2,
    }
    s["player"]["supplies"] = {"tonics": 2}
    assert supply_needs(s, travel=True)["tonic"] == 12


def test_returning_from_last_tab_does_not_open_the_same_service():
    s = _snapshot()
    s["shop_tabs"] = s["shop_tabs_visited"] = ["buySupplies", "forge"]
    _shop(s, _product("tonic", 30, remaining=0), {"label": "back"})
    assert choose_event(s) == "choice3"
    s["ui"] = {"choices": [{"tab": "buySupplies"}, {"tab": "forge"}, {"label": "leave"}],
               "controls": ["choice1", "choice2", "choice3"]}
    assert choose_event(s) == "choice3"


def test_shop_does_not_reverse_scroll_for_missing_hit_inside_visible_rows():
    s = _snapshot()
    _shop(s, _product("orb-fire", 25), _product("tonic", 30), _product("orb-ice", 25))
    s["ui"].update(service_offset=128, service_max=465,
                   controls=["service.scroll", "choice1", "choice3", "choice4"])
    assert choose_event(s) == "choice1"


def test_rest_weighs_current_price_and_remaining_uses():
    s = _snapshot(22, hp=180, mabel_heals_left=5, mabel_heal_cost=40, supplies={"tonics": 4})
    _shop(s, _service("rest", 40), _product("tonic", 30))
    assert choose_event(s) == "choice1"
    s["ui"]["choices"][0]["cost"] = 80
    assert choose_event(s) == "choice2"
    s["player"]["mabel_heals_left"] = 0
    assert "rest" not in supply_needs(s)


def test_early_hp_training_only_uses_gold_above_recovery_budget():
    s = _snapshot(13, level_cost=84)
    _shop(s, _service("level", 84))
    s["player"]["gold"] = supply_budget(s) + 84
    assert choose_event(s) == "choice1"
    s["player"]["gold"] -= 1
    assert choose_event(s) == "choice2"


def test_fast_route_saves_last_forge_fee_before_buying_optional_health():
    s = _snapshot(20, level_cost=252, supplies={"tonics": 12, "starOrbBoxes": 3})
    s.update(strategy="fast", difficulty_index=4)
    _shop(s, _service("level", 252))
    s["player"]["gold"] = supply_budget(s) + 252 + 319
    assert choose_event(s) == "choice2"
    for change in ({"strategy": "balanced"}, {"progress": {"deathCount": 1}}, {"supply_depth": 25}):
        assert choose_event(s | change) == "choice1"
    s["player"]["gold"] += 1
    assert choose_event(s) == "choice1"
    s["player"]["supplies"]["tonics"] = 11
    s["player"]["gold"] = supply_budget(s) + 252
    assert choose_event(s) == "choice1"


def test_fifth_training_preserves_the_unpaid_blade_ranks_only_on_stocked_fast_runs():
    s = _snapshot(13, gold=1028, level_cost=420, supplies={"tonics": 12, "starOrbBoxes": 2})
    s.update(strategy="fast", difficulty_index=4, progress={"deepest": 17})
    _shop(s, _service("level", 420))
    assert choose_event(s) == "choice2"
    for change in ({"strategy": "balanced"}, {"difficulty_index": 2}, {"supply_depth": 25},
                   {"progress": {"deepest": 17, "deathCount": 1}}):
        assert choose_event(s | change) == "choice1"
    p = s["player"]
    p["gold"] = supply_budget(s) + 420 + 960
    assert choose_event(s) == "choice1"
    p["gold"] -= 1
    assert choose_event(s) == "choice2"
    p["gear"] = [{"value": "uchigatana", "item": {"id": "uchigatana", "forged": 3, "forgeCost": 256}}]
    p["gold"] = supply_budget(s) + 420 + 256 + 320
    assert choose_event(s) == "choice1"
    p["gold"] -= 1
    assert choose_event(s) == "choice2"
    p["gear"] = [{"value": "kishinBlade"}]
    assert choose_event(s) == "choice1"


def test_skip_supply_tab_when_only_remaining_upgrade_would_spend_the_blade_budget():
    s = _snapshot(18, level_cost=420, supplies={"tonics": 24, "largeTonics": 4, "starOrbBoxes": 5},
                  orbs=[{"value": c} for c in ["ice", "fire", "dark", "light", "lightning"] * 4],
                  orbCapacity=20)
    s.update(strategy="fast", difficulty_index=4)
    s["ui"] = {"choices": [{"tab": "buySupplies"}, {"label": "leave"}], "vendor": "mabelRest",
               "controls": ["choice1", "choice2"]}
    s["player"]["gold"] = supply_budget(s) + 420 + 959
    assert choose_event(s) == "choice2"
    s["player"]["gold"] += 1
    assert choose_event(s) == "choice1"
    s["player"].update(gold=80, supplies={"tonics": 1})
    assert choose_event(s) == "choice1"


def test_temporary_weapon_keeps_first_upgrade_and_reserves_owned_blade_cost():
    sword = {"id": "moonGreatsword", "forgeLimit": 5, "forged": 1, "forgeCost": 128}
    blade = {"id": "uchigatana", "forged": 0, "forgeCost": 64}
    s = _snapshot(20, supplies={"tonics": 10, "largeTonics": 4},
                  equipped=[{"key": "weapon", "item": sword}], gear=[{"value": "uchigatana", "item": blade}])
    s.update(strategy="fast", difficulty_index=4)
    assert not forge_ready(s, spare=128 + 959)
    assert forge_ready(s, spare=128 + 960)
    assert forge_ready(s | {"supply_depth": 25}, spare=128)
    assert forge_ready(s | {"strategy": "balanced"}, spare=128)
    assert forge_ready(s | {"player": s["player"] | {"gear": []}}, spare=128)
    sword.update(forged=0, forgeCost=64)
    assert forge_ready(s, spare=64)
    blade["forgeLimit"] = 5
    s["player"]["equipped"][0]["item"] = blade
    assert forge_ready(s, spare=64)


def test_sold_out_stores_free_gold_for_growth_and_emergency_rest():
    s = _snapshot(24, gold=252, level_cost=252, mabel_heals_left=2, mabel_heal_cost=160)
    s["map"] = {"vendor_stock": {"mabelRest": {
        "tonic": {"remaining": 0}, "largeTonic": {"remaining": 0}, "starOrbBox": {"remaining": 0},
        "orb-dark": {"remaining": 0}, "orb-light": {"remaining": 0},
    }}}
    _shop(s, _service("level", 252), _service("rest", 160))
    assert "tonic" in supply_needs(s)
    assert supply_budget(s) == 0
    assert choose_event(s) == "choice1"
    s["player"]["hp"] = 120
    assert supply_budget(s) == 160
    assert choose_event(s) == "choice2"


def test_reserve_only_buys_remaining_shared_orbs_once():
    s = _snapshot(22, supplies={"tonics": 3})
    s["map"] = {"vendor_stock": {"polarBear": {
        "tonic": {"remaining": 1}, "largeTonic": {"remaining": 2, "locked": True},
        "orb-light": {"remaining": 2}, "orb-dark": {"remaining": 2},
    }}}
    assert supply_budget(s) == 30 + 2 * 25


def test_king_trip_keeps_the_following_shopping_stop_affordable():
    # Remaining balance after the first five HP upgrades in the recorded run.
    s = _snapshot(13, gold=843, level_cost=504, supplies={"tonics": 10, "largeTonics": 5,
                  "starOrbBoxes": 9}, orbCapacity=23, orbs=[{"value": "fire"}] * 12)
    s["supply_depth"] = 22
    _shop(s, _service("level", 504))
    assert choose_event(s) == "choice2"
    s["player"]["gold"] = 1300
    assert choose_event(s) == "choice1"


def test_full_bag_before_lake_does_not_spend_next_refill_on_training():
    # Lake approach, 21 orbs in the bag and 822 gold after the first level.
    s = _snapshot(13, gold=822, level_cost=672, orbCapacity=21,
                  orbs=[{"value": "fire"}] * 21,
                  supplies={"tonics": 27, "largeTonics": 2, "starOrbBoxes": 5})
    s["supply_depth"] = 20
    shop = {"orb-" + kind: {"price": 25, "remaining": 15}
            for kind in ("ice", "fire", "lightning", "light", "dark")}
    s["map"] = {"vendor_stock": {"mabelRest": shop}}
    _shop(s, _service("level", 672))
    assert supply_budget(s) == 300 and choose_event(s) == "choice2"
    for offer in shop.values():
        offer["remaining"] = 3
    assert supply_budget(s) == 75 and choose_event(s) == "choice1"


def test_last_mabel_trip_reserves_boxes_while_smithing_then_releases_money_at_checkout():
    sword = {"id": "moonGreatsword", "qualityStars": 4, "forgeLimit": 5,
             "forged": 3, "forgeCost": 256}
    s = _snapshot(13, gold=520, orbCapacity=23, orbs=[{"value": "dark"}] * 9,
                  supplies={"tonics": 30, "largeTonics": 5, "starOrbBoxes": 5},
                  equipped=[{"key": "weapon", "item": sword}])
    s.update(progress={"deepest": 21}, supply_depth=23)
    s["map"] = {"vendor_stock": {"mabelRest": {
        "starOrbBox": {"price": 40, "remaining": 10},
        **{"orb-" + kind: {"price": 25, "remaining": 8}
           for kind in ("ice", "fire", "lightning", "light", "dark")},
    }}}
    _shop(s, _service("forge", 256), tab="forge")
    assert supply_budget(s) == 150 + 5 * 40
    assert choose_event(s) == "choice2"
    _shop(s, _product("starOrbBox", 40, remaining=10))
    s["player"]["gold"] = 350
    assert choose_event(s) == "choice1"
    s["ui"].update(purchase={"index": 1, "cost": 200, "quantity": 5, "limit": 8})
    s["ui"]["controls"] += ["purchase.ok", "purchase.cancel"]
    assert choose_event(s) == "purchase.ok"
    s["map"]["vendor_stock"]["mabelRest"]["starOrbBox"]["remaining"] = 0
    assert supply_budget(s) == 150


def test_plenty_of_wrong_orbs_does_not_prevent_completing_queen_mask():
    s = _snapshot(15, orbs=[{"value": "fire"}] * 9,
                  learned=[_book("queenMask", "dark", "light", "ice")])
    needs = supply_needs(s)
    assert {k for k in needs if k.startswith("orb-")} == {"orb-dark", "orb-light", "orb-ice"}


def test_candy_reserved_for_shield():
    s = _snapshot(15, supplies={"candies": 48})
    _shop(s, _product("cloverWishRing", 5, "gear", candy=True, item={"slot": "ring", "atk": 5}),
          _product("neroShield", 49, "gear", candy=True, item={"slot": "armor", "def": 21}),
          tab="candyExchange", vendor="whiteCrow")
    assert choose_event(s) == "choice3"
    s["player"]["supplies"]["candies"] = 49
    assert choose_event(s) == "choice2"


def _defense_choice():
    life = {"slot": "head", "id": "halo", "statBonus": {"atk": 10, "def": 15},
            "combatPerk": {"kind": "haloLife", "value": 15}}
    helm = {"slot": "head", "id": "helm", "statBonus": {"atk": 0, "def": 20}}
    s = _snapshot(14, stats={"atk": 220, "def": 151}, atk=120,
                  equipped=[{"key": "head", "value": life["id"], "item": life}],
                  gear=[{"item": life}, {"item": helm}])
    s["map"] = {"tiles": [{"kind": "enemy", "guardian": True, "atk": 155, "hp": 4000,
                           "counter_floor": 0}]}
    s["ui"]["controls"] = ["gear.head"]
    return s, life, helm


def test_guardian_defense_breakpoint_beats_more_hp_and_remains_stable_after_equip():
    s, life, helm = _defense_choice()
    assert gear_score(life) > gear_score(helm)
    assert choose_gear(s) == "gear.head"
    s["player"]["stats"].update(atk=210, **{"def": 156})
    s["player"]["equipped"][0].update(value="helm", item=helm)
    assert choose_gear(s) is None


def test_defense_above_mob_minimum_is_not_credited_as_damage_blocked():
    s, _, _ = _defense_choice()
    s["map"]["tiles"][0].update(guardian=False, counter_floor=10)
    assert choose_gear(s) is None


def test_reward_and_shop_use_the_same_defense_breakpoint_as_the_bag():
    s, life, helm = _defense_choice()
    s["player"]["gear"].pop()
    s["ui"] = {"choices": [{"label": "gearKeep"}, {"label": "gearReplace"}],
               "controls": ["choice1", "choice2"], "gear_reward": {"worn": life, "item": helm}}
    assert choose_event(s) == "choice2"
    _shop(s, _product("helm", 50, "gear", item=helm), tab="shopGear", vendor="merchant")
    assert choose_event(s) == "choice1"
    s["player"]["gear"].append({"item": helm})
    assert choose_event(s) == "choice2"


def test_inspect_armor_before_optional_hp_but_keep_emergency_heals_first():
    s = _snapshot(14, level_cost=252, supplies={"tonics": 12},
                  equipped=[{"key": "armor", "value": "coat"}])
    s["ui"] = {"choices": [{"tab": "buySupplies"}, {"tab": "shopGear"}],
               "controls": ["choice1", "choice2"]}
    assert choose_event(s) == "choice2"
    s["player"]["supplies"]["tonics"] = 0
    assert choose_event(s) == "choice1"


@pytest.mark.parametrize(("hp", "expected"), [(108, "inv.use.2"), (252, "inv.use.1"), (333, "inv.close")])
def test_drink_before_guardian_with_little_overheal(hp, expected):
    s = _snapshot(hp=hp, supplies={"tonics": 2, "largeTonics": 2})
    s["prepare_guardian"] = True
    _bag(s, "tonic", "largeTonic")
    assert choose_event(s) == expected


def test_free_recovery_or_failed_bag_access_defers_tonic():
    s = _snapshot(hp=120, supplies={"tonics": 1})
    assert choose_event(s) == "inv.bag"
    s["field_recovery"] = True
    assert choose_event(s) is None
    s.update(field_recovery=False, skip_field_heal=True)
    assert choose_event(s) is None
    _bag(s, "tonic")
    assert choose_event(s) == "inv.close"


def test_last_station_skips_field_tonics_only_after_the_eye_is_gone():
    s = _snapshot(depth=28, hp=31, max_hp=1152, supplies={"tonics": 37, "largeTonics": 8})
    tiles = [{"kind": "empty"} for _ in range(64)]
    tiles[3] = {"kind": "up"}
    tiles[11] = {"kind": "ironMaiden"}
    s["map"] = {"terminalRoom": "blood", "gate_ready": True, "tiles": tiles}
    assert choose_event(s) is None
    tiles[27] = {"kind": "enemy", "type": "abyssEye"}
    assert choose_event(s) == "inv.bag"
    tiles[27] = {"kind": "empty"}
    tiles[3]["portalChallenge"] = "waiting"
    assert choose_event(s) == "inv.bag"


def test_boxes_only_work_in_battle_and_meat_requires_positive_growth():
    s = _snapshot(hp=90, supplies={"mysteryMeats": 3, "starOrbBoxes": 3})
    s["prepare_guardian"] = True
    assert choose_event(s) is None
    s["player"]["meat_bonus"] = {"hpGain": 30, "atkGain": -5}
    assert choose_event(s) is None
    s["player"]["meat_bonus"] = {"hpGain": 30}
    assert choose_event(s) == "inv.bag"
    _bag(s, "starOrbBox", "mysteryMeat")
    assert choose_event(s) == "inv.use.2"
    s["ui"]["inventory"][1]["reason"] = "unavailable"
    assert choose_event(s) == "inv.close"


def test_altar_can_spend_half_health_with_free_healing_or_one_large_tonic():
    s = _snapshot(11, hp=230, supplies={})
    s["ui"] = {"controls": ["choice1", "choice2"],
               "choices": [{"label": "confirmAltar"}, {"label": "altarLeave"}]}
    assert choose_event(s) == "choice2"
    s["altar_recovery"] = True
    assert choose_event(s) == "choice1"
    s["altar_recovery"] = False
    s["player"]["supplies"]["largeTonics"] = 1
    assert choose_event(s) == "choice1"


def test_free_book_precedes_fallback_and_gets_confirmed():
    s = _snapshot(16)
    s["ui"] = {"road": True, "controls": ["choice1", "choice2", "choice3"], "choices": [
        {"action": {"kind": "readBook", "id": "nova"}},
        {"action": {"kind": "readBook", "id": "requiem"}},
        {"label": "leave"},
    ]}
    assert choose_event(s) == "choice2"
    s["ui"]["controls"].append("road.take")
    assert choose_event(s) == "road.take"


def test_per_turn_recovery_and_healing_penalties_affect_gear():
    sky = {"slot": "head", "id": "nightSkyHelm", "combatPerk": {"kind": "nightSky", "regenFlat": 10},
           "statBonus": {"atk": 27, "def": 20}}
    mask = {"id": "igorMask", "statBonus": {"atk": 44, "def": 15}, "evadeBonus": -10}
    assert gear_score(sky) > gear_score(mask)
    assert gear_score({"atk": 12, "combatPerk": {"kind": "bloodTrade"}}) < gear_score({})
    assert gear_score({"id": "polarBearRing", "atk": 15, "critChance": 100}) < gear_score({})
    assert gear_score({"id": "moonGreatsword", "atk": 32, "traits": {"heal": 12}}) > gear_score({"atk": 42})
    s = _snapshot(28, equipped=[{"key": "head", "item": mask}], gear=[{"item": sky}])
    s["ui"]["controls"] = ["gear.head"]
    assert choose_gear(s) == "gear.head"
    s["ui"].update(menu="inventory", inventory_tab="head", inventory=[{"id": "nightSkyHelm",
                   "use": "equipAction", "index": 9}], controls=["inv.use.9"])
    assert choose_gear(s) == "inv.use.9"


def _worm_loadout():
    sword = {"slot": "weapon", "id": "moonGreatsword", "traits": {"heal": 12},
             "statBonus": {"atk": 59, "def": 8, "critChance": 0, "critDamage": 0}}
    blade = {"slot": "weapon", "id": "uchigatana", "traits": {"crit": 50, "criticalPower": 20},
             "statBonus": {"atk": 31, "def": 2, "critChance": 50, "critDamage": 20}}
    s = _snapshot(25, hp=1008, max_hp=1008, atk=228, supplies={"tonics": 28, "largeTonics": 4},
                  stats={"atk": 424, "def": 217, "critChance": 37, "critDamage": 98},
                  equipped=[{"key": "weapon", "value": sword["id"], "item": sword}],
                  gear=[{"item": sword}, {"item": blade}])
    s["ui"]["controls"] = ["gear.weapon"]
    s["map"] = {"tiles": [{"kind": "enemy", "type": "worm", "hp": 64000, "guardian": True,
                           "def": 83, "atk": 278, "crit_resistance": 20, "crit_resistance_below": 40,
                           "crit_resistance_late": 45}]}
    return s


def test_long_resisted_fight_values_crit_rate_and_power_without_switching_back():
    s = _worm_loadout()
    assert choose_gear(s) == "gear.weapon"
    player = s["player"]
    blade = player["gear"][1]["item"]
    player["equipped"][0].update(value=blade["id"], item=blade)
    player["stats"].update({"atk": 396, "def": 211, "critChance": 87, "critDamage": 118})
    assert choose_gear(s) is None
    s.update(floor=10, supply_depth=25)
    assert choose_gear(s) is None
    del s["supply_depth"]
    assert choose_gear(s) == "gear.weapon"


@pytest.mark.parametrize("case", ["low_hp", "low_stock", "immune", "late_phase", "partial", "other"])
def test_late_weapon_comparison_keeps_recovery_under_risk_or_missing_information(case):
    s = _worm_loadout()
    player, enemy = s["player"], s["map"]["tiles"][0]
    if case == "low_hp":
        player["hp"] = 302
    elif case == "low_stock":
        player["supplies"] = {"tonics": 5}
    elif case == "immune":
        enemy.update(crit_resistance=100, crit_resistance_late=100)
    elif case == "late_phase":
        enemy.update(crit_resistance_below=85, crit_resistance_late=100)
    elif case == "partial":
        del player["stats"]["critDamage"]
    else:
        enemy["type"] = "blackGoat"
    assert choose_gear(s) is None


def test_partial_inventory_does_not_reopen_the_current_slot():
    s = _snapshot(24, equipped=[{"key": "weapon", "value": "moonGreatsword"}],
                  gear=[{"item": {"slot": "weapon", "id": "moonGreatsword", "atk": 32}}])
    s["ui"]["controls"] = ["gear.weapon"]
    assert choose_gear(s) is None


def test_currently_hidden_upgrade_scrolls_back_up_without_unequipping():
    s = _snapshot(24, gear=[{"item": {"slot": "weapon", "id": "moonGreatsword", "atk": 32}}])
    s["ui"] = {
        "menu": "inventory", "inventory_tab": "weapon", "inventory_offset": 100, "inventory_max": 200,
        "controls": ["inv.scroll", "inv.use.7", "inv.close"],
        "inventory": [{"index": 2, "id": "moonGreatsword", "use": "equipAction"},
                      {"index": 7, "id": "brokenSword", "use": "equipAction"}],
    }
    assert choose_gear(s) == "@bagUp"
