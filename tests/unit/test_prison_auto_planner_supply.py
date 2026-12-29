"""Runtime planner contracts under controlled, offline observations."""
from copy import deepcopy
from fractions import Fraction
from itertools import permutations
import random

from plans.resonance_pc.src.services.prison.catalog import load_catalog
from plans.resonance_pc.src.services.prison.dispatch import maximum_assignment, prepayment
from plans.resonance_pc.src.services.prison.optimizer import best_subset, train_subsets
from plans.resonance_pc.src.services.prison.planner import plan
from plans.resonance_pc.src.services.prison.supply import matrix_fatigue, train_combinations

D = load_catalog()
BASE = {"coins": 2000000, "tickets": 11000, "warrants": 20, "clarity": 100, "fatigue": 896}


def snapshot(*capabilities, **changes):
    return {**BASE, "level": 60, "xp": 0, "now": 100000, "fatigue": 0, "fatigue_max": 896, "daily_cost": 0,
            "power_used": 50, "power_limit": 500, "capabilities": list(capabilities), "raw_limit": 3000,
            "product_limit": 3000, "train_limit": 1000, "raw_used": 0, "product_used": 0, "train_used": 0,
            "stock": {"raw": {}, "product": {}, "train": {}}, "city": "云岫桥基地", "at_base": True, **changes}


def order(oid, index=1, owned=0):
    row = D["orders"][str(oid)]
    return {"id": oid, "index": index, "goods_id": row["goods_id"], "required": row["required"],
            "owned": owned, "state": "insufficient" if owned < row["required"] else "ready"}


def fill(s, warehouse, goods, cost=1):
    s["stock"][warehouse] = {str(gid): n for gid, n in goods.items()}
    s[f"{warehouse}_used"] = sum(goods.values())
    if cost is not None:
        s.setdefault("unit_costs", {}).update({str(gid): cost for gid in goods})


def ops(result):
    return [move["operation"] for move in result["actions"]]


def test_real_solver_over_8_native_slots_matches_exact_reference_with_shared_shortages():
    ids = [86900057, 86900050, 86900049, 86900043, 86900048, 86900027, 86900022, 86900021]
    s = snapshot("deliver", "manufacture", daily_cost=6000, train_level=3, train_output="train",
                 input_warehouses={"manufacture": ["train"]}, orders=[order(i, j + 1) for j, i in enumerate(ids)])
    s["train_recipes"] = [int(k) for k, f in D["train"].items()
                          if f["goods_id"] in {r["goods_id"] for r in s["orders"]} and f["tier"] == 3]
    initial = {g: 500 for k in s["train_recipes"] for g in D["train"][str(k)]["inputs"]}
    s["unit_costs"] = {k: str(Fraction(r["price"] * 105, 100)) for k, r in D["goods"].items()}
    s["train_limit"] = 10000
    for fatigue, tools, spent, net in [(80, 24, 77, 412958), (84, 24, 84, 489271), (84, 0, 57, 229214)]:
        fill(s, "train", {**initial, "82900273": 36, "82900242": tools}, None)
        before = deepcopy(s)
        result = plan(s, budget={"fatigue": fatigue})
        assert s == before
        assert result["metrics"]["estimated_net"] == net
        assert result["metrics"]["spend"]["fatigue"] == spent
        assert not result["metrics"]["truncated"]
        assert sum(a.get("inputs", {}).get("82900273", 0) for a in result["actions"]) <= 36


def test_ordinary_instances_ambiguous_prices_and_unknown_fifo_lots():
    s = snapshot("deliver", orders=[order(86900100, 1, 180), order(86900062, 2, 180)])
    fill(s, "product", {82900251: 180}, None)
    assert not plan(s, budget={})["actions"]
    history = {"lots": [{"warehouse": "product", "goods_id": 82900251, "quantity": 180, "cost": 18001}]}
    result = plan(s, budget={}, history=history)
    assert ops(result) == ["deliver"] and result["actions"][0]["index"] == 1
    assert result["metrics"]["materials"] == 18001
    s["orders"] = [order(86900062, 1, 180)]
    assert plan(s, budget={}, history=history)["metrics"]["materials"] == 12000
    s["orders"].append(order(86900062, 2, 180))
    assert not plan(s, budget={}, history=history)["actions"]
    s["orders"] = [dict(order(86900062, 1, 180), coins=999999)]
    assert not plan(s, budget={}, history=history)["actions"]


def test_explicit_warehouse_order_only_and_must_fit_bonus_before_collection():
    s = snapshot("deliver", "collect_products", product_limit=100, orders=[order(86900022, owned=105)],
                 workshops=[{"index": 1, "slots": [{"recipe_id": 84900042, "collectable": 57,
                                                     "extra": 1, "effect": 2, "state": "ready"}]}])
    fill(s, "product", {82900248: 100})
    fill(s, "train", {82900248: 5})
    assert not plan(s, budget={})["actions"]
    s["input_warehouses"] = {"deliver": ["product", "train"]}
    result = plan(s, budget={})
    assert ops(result) == ["deliver", "collect_products"]
    assert result["actions"][1]["outputs"] == {"82900248": 60}
    s["input_warehouses"] = {"deliver": ["train", "product"]}
    assert ops(plan(s, budget={})) == ["deliver"]


def test_old_raw_batch_never_discarded_or_implicitly_split():
    s = snapshot("collect_raw", "expand", level=11, raw_limit=50, raw_rooms={
        "87500019": {"recipe_id": 84900096, "collectable": 18702, "extra": 864},
        "87500020": {"recipe_id": 84900041, "collectable": 52520}})
    assert not plan(s, budget=BASE)["actions"]
    s["raw_rooms"]["87500019"].update(collectable=49, extra=1)
    assert plan(s, budget=BASE)["actions"][0]["outputs"] == {"82900244": 50}
    del s["raw_used"]
    assert not plan(s, budget=BASE)["actions"]


def test_prepayment_per_worker_and_smallest_deposit():
    recipe = D["recipes"]["84900096"]
    assert 2500000 // recipe["coins"] == 6234
    result = prepayment(recipe, workers=2, available_seconds=14400, room_space=24, demand=12, balance=50,
                        limit=2500000)
    assert result == {"cycles": 2, "amount": 1554, "duration_seconds": 14400, "output": 12, "expense": 1604}
    assert prepayment(recipe, workers=0, available_seconds=7200, room_space=24, demand=1,
                      balance=0, limit=2500000) is None
    assert prepayment(recipe, workers=1, available_seconds=7200, room_space=24, demand=1,
                      balance=2500000, limit=2500000) is None


def test_hungarian_roster_assignment_against_exhaustive_search():
    generator = random.Random(295)
    for size in range(1, 7):
        for _ in range(10):
            weights = [[generator.choice((None, 0, 1, 4, 6, 10)) for _ in range(size)] for _ in range(size)]
            selected = maximum_assignment(weights)
            optimum = max(sum(weights[i][j] or 0 for i, j in enumerate(combo))
                          for combo in permutations(range(size)))
            assert sum(weights[i][j] for i, j in selected) == optimum
            assert len({j for _, j in selected}) == len(selected)
    assert maximum_assignment([[], []]) == []


def production(**changes):
    s = snapshot("deliver", "staff", "schedule", "collect_products", **{
        "unlocked_recipes": [84900042], "orders": [order(86900022, owned=54)],
        "people": [{"uid": "p1", "id": 86700042, "state": "idle", "leave_at": 150000}],
        "workshops": [{"index": 1, "slots": [{"state": "empty", "row": 1, "column": 1, "level": 1}]}],
        **changes})
    fill(s, "raw", {82900245: 2, 82900244: 2})
    fill(s, "product", {82900248: 54})
    return s


def test_workshop_gates_schedule_power_and_incompatible_existing_work():
    s = production()
    result = plan(s, budget=BASE)
    assert ops(result) == ["staff", "schedule", "deliver"]
    job = result["actions"][1]
    assert (job["duration_hours"], job["uid"], job["power"]) == (2, "p1", 50)
    assert job["inputs"] == {"82900244": 2, "82900245": 2}
    assert job["expected_outputs"] == {"82900248": 6}
    assert result["actions"][2]["not_before"] == 107200
    for changes in [dict(state="sick"), dict(state="confined"), dict(leave_at=104000)]:
        bad = deepcopy(s)
        bad["people"][0].update(changes)
        assert not plan(bad, budget=BASE)["actions"]
    assert not plan(dict(s, power_limit=99), budget=BASE)["actions"]
    s["workshops"][0]["slots"][0].update(state="running", finish_at=112000)
    assert not plan(s, budget=BASE)["actions"]
    assert plan(s, budget=BASE)["next_check_at"] == 112000


def test_hire_only_measured_deficit_or_one_confirmed_sweep_no_guessed_prisoners():
    s = production(level=11, people=[], population=0, beds=24, waiting_count=2, balance=200000,
                   candidates=[{"uid": str(i), "state": "waiting", "id": 86700042} for i in (1, 2)],
                   capture_routes=[{"route_id": "R", "sweepable": True, "humanoid": True,
                                    "warrants": 1, "coins": 0, "clarity": 15}])
    s["capabilities"] += ["admit", "capture"]
    assert not plan(s, budget=BASE)["actions"]
    s["selective_admission"] = True
    assert plan(s, budget=BASE)["actions"][0]["uids"] == ["1"]
    s.update(candidates=[], waiting_count=0)
    result = plan(s, budget=BASE)
    assert ops(result) == ["capture"] and result["actions"][0]["sweeps"] == 1
    assert not plan(s, budget=dict(BASE, clarity=14))["actions"]
    assert not plan(s, budget=dict(BASE, warrants=0))["actions"]
    assert not plan(dict(s, at_base=False), budget=BASE)["actions"]


def test_raw_and_procurement_timers_reserve_capacity_and_do_not_credit_unconfirmed_xp():
    s = snapshot("procurement_start", "procurement_claim", "claim_task", level=11,
                 quests=[{"id": 81001641, "state": "active", "progress": 0}],
                 procurement=[{"id": 86900001, "uid": "p", "state": "available"}],
                 procurement_output="raw", input_warehouses={"procurement_start": ["raw"]}, raw_limit=150)
    fill(s, "raw", {82900204: 60})
    result = plan(s, budget=BASE)
    assert ops(result) == ["procurement_start"] and result["metrics"]["first_finish_at"] == 107200
    assert result["actions"][0]["finish_at"] == 107200
    assert result["metrics"]["estimated_xp"] == D["quests"]["81001641"]["xp"]
    assert not plan(dict(s, raw_limit=149), budget=BASE)["actions"]
    s = snapshot("maintain_raw", "collect_raw", "claim_task", level=11, research_level=11,
                 quests=[{"id": 81001591, "state": "active", "progress": 0}], prepaid={"87500019": 166},
                 rooms={"87500019": {"workers": 1, "workers_until": 120000, "level": 2, "recipe_id": 84900096}})
    result = plan(s, budget=BASE)
    assert ops(result) == ["maintain_raw"]
    assert result["actions"][0]["amount"] == 235
    assert result["metrics"]["materials"] == 401


def test_weekly_deadline_quota_and_reward_recognition_are_separate():
    week = {"id": 86900006, "index": 1, "total": 1200, "batch": 60, "progress": 0, "state": "unaccepted"}
    s = snapshot("weekly_accept", "weekly_deliver", "weekly_claim", weekly=[week],
                 weekly_completed=2, weekly_deadline=200000)
    fill(s, "product", {82900232: 1200})
    result = plan(s, budget=BASE)
    assert ops(result) == ["weekly_accept"] + ["weekly_deliver"] * 20 + ["weekly_claim"]
    assert (result["metrics"]["estimated_coins"], result["metrics"]["estimated_xp"]) == (1616760, 375)
    assert "reward" not in result["actions"][0]
    for change in [dict(level=19), dict(weekly_completed=3), dict(weekly_deadline=100600)]:
        assert not plan({**s, **change}, budget=BASE)["actions"]
    fill(s, "product", {82900232: 60})
    assert not plan(s, budget=BASE)["actions"]
    week.update(state="accepted", progress=1080)
    result = plan(s, budget=BASE)
    assert ops(result) == ["weekly_deliver"]
    assert result["metrics"]["estimated_coins"] == 77844
    week.update(state="claimable", progress=1200)
    assert ops(plan(s, budget=BASE)) == ["weekly_claim"]


def test_joint_trip_market_landed_quantity_and_return_fatigue():
    s = snapshot("travel", "buy", "deliver", orders=[order(86900021)], return_city="云岫桥基地",
                 routes=[{"origin": "云岫桥基地", "city": "七号自由港", "base_verified": True,
                          "duration_seconds": 100, "coins": 50},
                         {"origin": "七号自由港", "city": "云岫桥基地", "base_verified": True,
                          "duration_seconds": 100, "coins": 50}],
                 quotes=[{"side": "buy", "goods_id": 82900165, "city": "七号自由港", "quantity": 60,
                          "unit_price": 300, "buy_tax_bps": 500, "expires_at": 101000, "negotiation_fatigue": 3}])
    assert matrix_fatigue("阿妮塔发射中心", "云岫桥基地") == 51
    assert matrix_fatigue("阿妮塔发射中心", "七号自由港") == 28
    assert matrix_fatigue("七号自由港", "云岫桥基地") == 41
    result = plan(s, budget=BASE)
    assert ops(result) == ["travel", "buy", "deliver", "travel"]
    assert result["metrics"]["estimated_net"] == D["orders"]["86900021"]["coins"] - 18900 - 100
    assert result["metrics"]["spend"]["fatigue"] == 85
    assert not plan(s, budget=dict(BASE, fatigue=84))["actions"]
    for changes in [dict(expires_at=100050), dict(quantity=35), dict(unit_price=10000), dict(buy_tax_bps=None)]:
        assert not plan(dict(s, quotes=[{**s["quotes"][0], **changes}]), budget=BASE)["actions"]
    assert not plan(dict(s, quotes=s["quotes"] * 2), budget=BASE)["actions"]


def test_choice_between_order_and_net_sale_uses_taxable_spread_once():
    s = snapshot("deliver", "sell", orders=[order(86900022, owned=60)],
                 quotes=[{"side": "sell", "goods_id": 82900248, "city": "云岫桥基地", "quantity": 60,
                          "unit_price": 5000, "sell_tax_bps": 1000, "tax_basis": 100, "expires_at": 101000}])
    fill(s, "train", {82900248: 60}, 105)
    result = plan(s, budget=BASE)
    assert ops(result) == ["sell"]
    assert result["metrics"]["estimated_net"] == 300000 - 29400 - 6300
    del s["quotes"][0]["tax_basis"]
    assert ops(plan(s, budget=BASE)) == ["deliver"]


def test_transfer_revenue_requires_a_confirmed_destination_not_an_in_transit_quantity():
    s = snapshot("dispatch", "receive", "deliver", input_warehouses={"deliver": ["product"]},
                 orders=[order(86900022)], transfer_routes=[
                     {"route_id": 1, "source": "city:83000001", "destination": "product",
                      "duration_seconds": 600, "unit_cost": 60, "capacity": 60, "uid": "t1",
                      "unlocked": True, "fleet_uid": "f1", "available": True}])
    fill(s, "city:83000001", {82900248: 60})
    result = plan(s, budget=BASE)
    assert ops(result) == ["dispatch", "deliver"]
    assert result["actions"][1]["not_before"] == 100600
    assert result["metrics"]["estimated_net"] == D["orders"]["86900022"]["coins"] - 60 * 61
    assert not plan(dict(s, product_limit=59), budget=BASE)["actions"]
    s["transfer_routes"][0]["available"] = False
    s["transfers"] = [{"uid": "t1", "finish_at": 100600}]
    result = plan(s, budget=BASE)
    assert not result["actions"] and result["next_check_at"] == 100600


def test_integer_train_mixes_include_only_guaranteed_batches_and_guard_conflict():
    formulas = [(i, D["train"][str(i)]) for i in (85400128, 85400129, 85400130)]
    mixes = list(train_combinations(formulas, 30, 100))
    assert any(len(mix) == 2 for mix in mixes)
    for mix in mixes:
        count = sum(r["minimum"] * n for _, r, n in mix)
        assert count >= 30 and all(count - r["minimum"] < 30 for _, r, _ in mix)
    target = next(int(k) for k, row in D["orders"].items() if row["goods_id"] == 82900255)
    s = snapshot("deliver", "manufacture", train_recipes=[85400199], input_warehouses={"manufacture": ["train"]},
                 train_level=3, train_output="train", orders=[order(target)])
    fill(s, "train", {82900242: 100, 82900261: 100})
    assert not plan(s, budget=BASE)["actions"]


def test_max_level_power_and_slot_investments_require_a_profitable_fulfilment():
    s = production(power_limit=17400, power_used=17400, rooms={"87500012": {"level": 9, "finish_at": 0}})
    s["capabilities"].append("upgrade")
    assert not plan(s, budget=BASE)["actions"]  # 40,581 cannot repay a 55,000 upgrade.
    s["orders"] = [order(86900060, owned=114)]
    fill(s, "product", {82900248: 114})
    result = plan(s, budget=BASE)
    assert ops(result) == ["upgrade", "staff", "schedule", "deliver"]
    assert result["actions"][0]["incremental_net"] == 81162 - 55000 - 114 - 4
    s = production(product_limit=65)
    s["capabilities"].append("expand")
    result = plan(s, budget=BASE)
    assert ops(result) == ["expand", "staff", "schedule", "deliver"]
    assert result["actions"][0]["quantity"] == 1
    assert result["metrics"]["investment"] == 10000
    assert not plan(dict(s, product_limit=54), budget=BASE)["actions"]


def test_train_equipment_gate_and_investment_full_material_cost():
    price = D["machines"]["train"]["2"]
    preview = {"target_level": 2, "coins": 500000, "materials": price["materials"],
               "train_recipes": [85400241], "verified": True}
    s = snapshot("upgrade_train", "manufacture", "deliver", train_upgrade=preview, train_level=1,
                 train_output="train", input_warehouses={"manufacture": ["train"]}, orders=[order(86900133)],
                 materials=dict(price["materials"]), material_costs={k: 100 for k in price["materials"]})
    fill(s, "train", {k: 100 for k in D["train"]["85400241"]["inputs"]})
    result = plan(s, budget=BASE)
    assert ops(result) == ["upgrade_train", "manufacture", "manufacture", "deliver"]
    assert [m["batches"] for m in result["actions"][1:3]] == [20, 3]
    assert result["metrics"]["investment"] == 500800
    assert not plan(dict(s, materials={}), budget=BASE)["actions"]
    assert not plan(dict(s, material_costs={}), budget=BASE)["actions"]
    assert not plan(dict(s, orders=[order(86900057)]), budget=BASE)["actions"]


def test_random_small_order_graphs_match_oracle_and_expanding_fatigue_never_hurts():
    rng = random.Random(869)
    pool = [86900057, 86900050, 86900049, 86900043, 86900048, 86900027, 86900022, 86900021]
    for _ in range(50):
        n = rng.randrange(2, 7)
        ids = rng.sample(pool, n)
        tier = rng.choice((1, 2, 3))
        orders = [order(oid, index + 1) for index, oid in enumerate(ids)]
        fids = [int(fid) for fid, row in D["train"].items()
                if row["tier"] == tier and any(r["goods_id"] == row["goods_id"] for r in orders)]
        available = {int(k): rng.randint(2, 70) for fid in fids for k in D["train"][str(fid)]["inputs"]}
        prices = {gid: rng.randrange(1, 1600) for gid in available}
        s = snapshot("deliver", "manufacture", orders=orders, train_level=tier, train_output="train",
                     train_recipes=fids, input_warehouses={"manufacture": ["train"]}, train_limit=5000,
                     unit_costs={str(k): v for k, v in prices.items()})
        fill(s, "train", available, None)
        rows = train_subsets(ids, tier=tier, unit_costs=prices)
        last_net = 0
        for value in (rng.randrange(20, 70), rng.randrange(70, 170)):
            expected = best_subset(rows, fatigue=value, available=available)
            actual = plan(s, budget={"fatigue": value})["metrics"]
            assert last_net <= actual["estimated_net"] == expected["net"]
            assert actual["spend"]["fatigue"] <= value
            last_net = actual["estimated_net"]


def test_balance_refill_and_reserved_inventory_do_not_double_count():
    s = snapshot("top_up", daily_cost=1000, balance=650, coins=350, top_up_exact=True, auto_top_up=False)
    result = plan(s, budget=BASE)
    assert result["actions"][0]["quantity"] == 350 and result["metrics"]["operating"] == 1000
    assert not plan(dict(s, auto_top_up=True), budget=BASE)["actions"]
    s = snapshot("deliver", orders=[order(86900022, owned=70)], reserved_stock={"product": {"82900248": 10}})
    fill(s, "product", {82900248: 70})
    assert ops(plan(s, budget=BASE)) == ["deliver"]
    s["reserved_stock"]["product"]["82900248"] = 11
    assert not plan(s, budget=BASE)["actions"]


def test_accepted_weekly_stock_protected_even_if_ordinary_revenue_is_higher():
    s = snapshot("deliver", "weekly_deliver", orders=[order(86900027, owned=60)],
                 weekly=[{"id": 86900006, "index": 1, "state": "accepted", "batch": 60,
                          "total": 1200, "progress": 60}], weekly_deadline=101000)
    fill(s, "product", {82900232: 60})
    result = plan(s, budget=BASE)
    assert ops(result) == ["weekly_deliver"]
    assert result["metrics"]["estimated_coins"] == 77844
    s["weekly_deadline"] = 90000
    assert ops(plan(s, budget=BASE)) == ["deliver"]


def test_unverified_extra_and_duplicate_claim_state_never_authorize_writes():
    s = snapshot("claim_task", "collect_products", quests=[{"id": 81001601, "state": "claimable"},
                                                          {"id": 81001601, "state": "claimed"}],
                 workshops=[{"index": 1, "slots": [
                     {"state": "ready", "collectable": 6, "recipe_id": 84900042, "exact": False}]}])
    assert not plan(s, budget=BASE)["actions"]
    s["workshops"][0]["slots"][0]["exact"] = True
    assert ops(plan(s, budget=BASE)) == ["collect_products"]


def test_profit_phase_hire_needs_end_to_end_positive_net_after_daily_cost():
    s = production(people=[], population=0, beds=24, waiting_count=1, balance=1000000,
                   candidates=[{"uid": "a", "state": "idle", "id": 86700042, "leave_at": 150000}])
    s["capabilities"].append("admit")
    result = plan(s, budget=BASE)
    assert ops(result) == ["admit", "staff", "schedule", "deliver"]
    assert result["metrics"]["estimated_net"] == 40581 - 54 - 4 - 300
    s["unit_costs"]["82900248"] = 750
    assert not plan(s, budget=BASE)["actions"]


def test_profit_mode_zero_population_requires_a_complete_margin_before_single_sweep():
    s = production(people=[], population=0, beds=24, balance=1000000, waiting_count=0, candidates=[])
    s["capabilities"] += ["admit", "capture"]
    route = dict(route_id="R", sweepable=True, humanoid=True, unlocked=True, warrants=1, clarity=40, coins=0)
    assert plan(s, budget=BASE)["workforce"]["profitable_vacancy"] == 1
    s["capture_routes"] = [route]
    result = plan(s, budget=BASE)
    assert ops(result) == ["capture"] and result["metrics"]["estimated_coins"] == 0
    assert "prospective" not in str(result)
    assert not plan(dict(s, capture_routes=[dict(route, coins=1000)]), budget=BASE)["actions"]
    assert not plan(dict(s, capture_routes=[dict(route, warrants=3)]), budget=BASE)["actions"]
    assert not plan(s, budget=dict(BASE, clarity=39))["actions"]
    assert not plan(s, budget=dict(BASE, warrants=0))["actions"]
    s["unit_costs"]["82900248"] = 610
    assert not plan(s, budget=BASE)["actions"]


def test_profit_hiring_prices_all_known_sentence_days():
    s = production(people=[], population=0, beds=24, balance=1000000, waiting_count=1,
                   candidates=[{"id": 86700042, "uid": "a", "state": "waiting", "leave_at": 700000, "days": 7}])
    s["capabilities"] += ["admit"]
    assert plan(s, budget=BASE)["metrics"]["estimated_net"] == 40581 - 54 - 4 - 2100
    s["unit_costs"]["82900248"] = 720
    assert not plan(s, budget=BASE)["actions"]
