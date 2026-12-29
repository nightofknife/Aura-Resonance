"""Offline before/after proofs for the current native prison snapshots."""

from copy import deepcopy

import pytest

from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from plans.resonance_pc.src.services.prison.catalog import load_catalog
from plans.resonance_pc.src.services.prison.ledger import LedgerError, PrisonLedger
from plans.resonance_pc.src.services.prison.model import action
from plans.resonance_pc.src.services.prison.planner import plan
from plans.resonance_pc.src.services.prison.recovery import recover_receipt


NOW = 1798551805
ACCOUNT = "pc-test-audit"
VERSION = "1.7.975"


def stock(product=None, raw=None, train=None, **other):
    return {"product": product or {}, "raw": raw or {}, "train": train or {}, **other}


def state(**fields):
    return {
        "account_key": ACCOUNT, "version": VERSION, "now": NOW, "level": 60, "level_cap": 60, "xp": 0,
        "coins": 1000000, "tickets": 5900, "warrants": 21, "clarity": 80, "fatigue": 80,
        "fatigue_max": 896, "balance": 1680000, "daily_cost": 0, "prepaid": {}, "stock": stock(), **fields,
    }


def pending(before, move):
    return {"state": "possibly_sent", "action": move, "before": before}


@pytest.fixture
def account(tmp_path):
    return PrisonLedger(PersistentDataService(tmp_path), ACCOUNT)


def card(oid, index, slot, stamp, owned):
    spec = load_catalog()["orders"][str(oid)]
    return {"id": oid, "index": index, "server_index": str(slot), "refresh_ts": stamp,
            "uid": f"{slot}/{stamp}", "goods_id": spec["goods_id"], "required": spec["required"],
            "owned": owned, "state": "deliverable" if owned >= spec["required"] else "insufficient"}


def normal():
    target = card(86900026, 2, 2, 1745154967, 70)
    unchanged = card(86900062, 1, 1, 1745154968, 0)
    item = str(target["goods_id"])
    before = state(orders=[unchanged, target],
                   stock=stock(product={item: 20}, raw={item: 35}, train={item: 15}))
    move = action("deliver", order_id=target["id"], index=2, uid=target["uid"], quantity=60,
                  goods_id=int(item), inputs={item: 60}, reward={"coins": 72900, "xp": 10, "tickets": 500})
    replacement = card(86900026, 1, 2, NOW + 2, 10)
    after = state(now=NOW + 2, orders=[replacement, {**unchanged, "index": 2}],
                  stock=stock(train={item: 10}), coins=1072900, tickets=6400)
    return before, move, after


@pytest.mark.parametrize("replacement", ["same", "different", "removed"])
def test_confirm_exact_normal_instance_across_sidebar_reordering_and_same_id_refresh(account, replacement):
    before, move, after = normal()
    if replacement == "different":
        after["orders"][0] = card(86900100, 1, 2, NOW + 1, 0)
    if replacement == "removed":
        after["orders"] = [{**after["orders"][1], "index": 1}]
    with account.locked():
        account.begin_run(before)
        key = account.prepare(move, before)
    with account.locked():
        summary = account.begin_run(after)
        assert not summary["pending_action"] and summary["income"] == 72900
        assert summary["realized_net"] is None  # the incoming inventory predates this journal
        entry = account.data["entries"][key]
        assert entry["receipt"]["input_warehouses"] == {"product": 20, "raw": 35, "train": 5}
        assert entry["evidence"]["before"]["sidebar"][1]["uid"] == move["uid"]
        assert account.confirm(key, after, entry["receipt"]) == entry
        assert account.data["totals"]["income"] == 72900


@pytest.mark.parametrize("failure", [
    "same_uid", "old_timestamp", "inconsistent_uid", "wrong_slot", "wrong_intent", "same_index",
    "unrelated_card_changed", "wrong_spec", "stale_owned", "wrong_coins", "wrong_tickets",
    "wrong_order", "missing_source", "missing_count", "no_debit", "missing_wallet",
])
def test_same_id_requires_independent_identity_stock_allocation_and_rewards(failure):
    before, move, after = normal()
    target, other = after["orders"]
    goods = str(move["goods_id"])
    if failure == "same_uid":
        target.update(uid=move["uid"], refresh_ts=1745154967)
    elif failure == "old_timestamp":
        target.update(uid="2/1745154966", refresh_ts=1745154966)
    elif failure == "inconsistent_uid":
        target["uid"] = move["uid"]
    elif failure == "wrong_slot":
        target.update(uid=f"3/{NOW + 2}", server_index="3")
    elif failure == "wrong_intent":
        move["uid"] = "2/12345"
    elif failure == "same_index":
        other["index"] = target["index"]
    elif failure == "unrelated_card_changed":
        other.update(uid=f"1/{NOW}", refresh_ts=NOW)
    elif failure == "wrong_spec":
        target["required"] += 1
    elif failure == "stale_owned":
        target["owned"] = 70
    elif failure == "wrong_coins":
        after["coins"] -= 1
    elif failure == "wrong_tickets":
        after["tickets"] -= 1
    elif failure == "wrong_order":
        after["stock"] = stock(raw={goods: 10})
    elif failure == "missing_source":
        del after["stock"]["product"]
    elif failure == "missing_count":
        before["stock"]["raw"][goods] = None
    elif failure == "no_debit":
        after["stock"] = before["stock"]
    elif failure == "missing_wallet":
        del after["coins"]
    assert recover_receipt(pending(before, move), after) is None


def weekly():
    order = {"id": 86900006, "index": 2, "goods_id": 82900232, "state": "accepted",
             "progress": 1140, "total": 1200, "batch": 60}
    before = state(weekly_tail_combined=True, weekly_completed=2, weekly=[order], weekly_deadline=NOW + 10000,
                   stock=stock(product={"82900232": 60}), product_limit=200, product_used=60,
                   capabilities=["weekly_deliver", "weekly_claim", "weekly_bonus"],
                   unit_costs={"82900232": 800})
    move, = plan(before, budget={})["actions"]
    after = {**before, "now": NOW + 3, "stock": stock(), "weekly_completed": 3, "weekly_bonus_claimable": True,
             "coins": before["coins"] + 77844 + 59880, "tickets": before["tickets"] + 750 + 3750,
             "weekly": [{**order, "state": "complete", "progress": 1200}]}
    return before, move, after


def test_weekly_last_batch_includes_tail_once_but_not_the_three_order_bonus(account):
    before, move, after = weekly()
    assert move["reward"] == {"coins": 137724, "tickets": 4500, "xp": 90}
    with account.locked():
        account.begin_run(before)
        key = account.prepare(move, before)
        receipt = recover_receipt(account.pending_action, after)
        assert receipt["weekly_tail"] == {"coins": 59880, "tickets": 3750, "xp": 75}
        assert receipt["weekly_progress"] == {"before": 1140, "after": 1200, "total": 1200}
        account.confirm(key, after, receipt)
        bonus, = plan(after, budget={}, history=account.data)["actions"]
        assert bonus["operation"] == "weekly_bonus"
        bonus_key = account.prepare(bonus, after)
        final = {**after, "weekly_bonus_claimable": False, "warrants": after["warrants"] + 20, "now": NOW + 7}
        account.confirm(bonus_key, final, recover_receipt(account.pending_action, final))
        assert account.summary()["income"] == 137724
        assert account.summary()["tickets_delta"] == 4500 and account.summary()["warrants_delta"] == 20


@pytest.mark.parametrize("error", ["partial", "same", "counter", "quantity", "progress", "missing_tail",
                                   "overcredit", "missing_tail_tickets", "wrong_instance", "no_debit"])
def test_weekly_completion_keeps_ambiguous_combined_reward_pending(error):
    before, move, after = weekly()
    if error == "partial":
        after["weekly"][0]["progress"] = 1199
    elif error == "same":
        after["weekly"][0]["state"] = "accepted"
    elif error == "counter":
        after["weekly_completed"] = 2
    elif error == "quantity":
        move["quantity"] = 59
    elif error == "progress":
        move["progress"] = 1080
    elif error == "missing_tail":
        after["coins"] -= 59880
    elif error == "overcredit":
        after["coins"] += 59880
    elif error == "missing_tail_tickets":
        after["tickets"] -= 3750
    elif error == "wrong_instance":
        after["weekly"][0]["id"] += 1
    elif error == "no_debit":
        after["stock"] = deepcopy(before["stock"])
    assert recover_receipt(pending(before, move), after) is None


def admit(ledger, s, uid, cost):
    old = {**s, "candidates": [{"uid": uid}], "waiting_count": 1}
    move = action("admit", uids=[uid], count=1, daily_fee=cost)
    key = ledger.prepare(move, old)
    new = {**old, "people": [*old["people"], {"uid": uid}], "population": old["population"] + 1,
           "candidates": [], "waiting_count": 0, "daily_cost": old["daily_cost"] + cost, "now": old["now"] + 1}
    receipt = recover_receipt(ledger.pending_action, new)
    assert receipt
    ledger.confirm(key, new, receipt)
    return new, key


def test_separate_admission_debits_then_automatic_refill_preserve_funds_and_charge_once(account):
    s = state(population=0, people=[], waiting_count=0, candidates=[], auto_top_up=True)
    with account.locked():
        account.begin_run(s)
        s, first = admit(account, s, "a", 300)
        s, second = admit(account, s, "b", 500)
        report = account.finish_run(s, {})
        assert report["unsettled_admission_fees"] == 800 and report["realized_net"] == 0
    s.update(balance=s["balance"] - 300, now=s["now"] + 2)
    with account.locked():
        summary = account.begin_run(s)
        assert summary["unsettled_admission_fees"] == 500 and summary["realized_net"] == -300
        assert list(account.data["entries"].values())[-1]["admissions_charged"] == [first]
    s.update(coins=s["coins"] - 320800, balance=2000000, now=s["now"] + 5)
    with account.locked():
        summary = account.begin_run(s)
        assert summary["unsettled_admission_fees"] == 0
        assert summary["realized_net"] == summary["funds_delta"] == -500 and not summary["blocked_reason"]
        assert list(account.data["entries"].values())[-1]["admissions_charged"] == [second]
        assert summary["cumulative"]["daily_fees"] == 800
    with account.locked():
        assert account.begin_run(s)["daily_fees"] == 0


@pytest.mark.parametrize("delayed", [True, False])
def test_daily_and_admission_fees_posted_together_or_after_reset(account, delayed):
    s = state(population=1, people=[{"uid": "old"}], daily_cost=400, waiting_count=0, candidates=[])
    with account.locked():
        account.begin_run(s)
        s, _ = admit(account, s, "additional", 300)
    following = {**s, "now": s["now"] + 86400, "balance": s["balance"] - (0 if delayed else 1000)}
    with account.locked():
        report = account.begin_run(following)
        if delayed:
            assert report["unsettled_daily_fees"] == 700 and report["unsettled_admission_fees"] == 300
            assert report["funds_delta"] == report["realized_net"] == 0
            following.update(now=following["now"] + 1, balance=s["balance"] - 1000)
            report = account.finish_run(following, {})
        assert report["unsettled_daily_fees"] == report["unsettled_admission_fees"] == 0
        assert report["realized_net"] == report["funds_delta"] == -1000
        assert report["daily_fees"] == 1000 and not report["blocked_reason"]


def verified_order(ledger, old, move, current):
    key = ledger.prepare(move, old)
    receipt = recover_receipt(ledger.pending_action, current)
    assert receipt is not None
    return ledger.confirm(key, current, receipt)


def dispatch(ledger):
    warehouse = "station_83000017"
    item = {"82900253": 6}
    base = state(transfers=[], stock=stock(**{warehouse: {}}))
    ledger.begin_run(base)
    bought = {**base, "now": NOW + 1, "coins": 999000, "stock": stock(train=item, **{warehouse: {}})}
    verified_order(ledger, base, action("buy", goods_id=82900253, quantity=6, outputs=item,
                                      cost={"coins": 1000}), bought)
    stored = {**bought, "now": NOW + 2, "stock": stock(product=item, **{warehouse: {}})}
    verified_order(ledger, bought, action("deposit", goods_id=82900253, quantity=6, source="train",
                                          destination="product", inputs=item, outputs=item), stored)
    route = {"route_id": 83000017, "fleet_uid": "1", "quantity": 6, "goods_id": 82900253,
             "destination": warehouse}
    trip = {**route, "uid": f"1/{NOW + 3}", "start_ts": NOW + 3,
            "finish_at": NOW + 303, "return_at": NOW + 603, "state": "moving"}
    travelling = {**stored, "stock": stock(**{warehouse: {}}), "transfers": [trip],
                  "coins": 998940, "now": NOW + 3, "claimed_levels": [1, 2]}
    verified_order(ledger, stored, action("transfer", **route, source="product", cost={"coins": 60},
                                          inputs=item, expected_outputs=item), travelling)
    return travelling, trip


@pytest.mark.parametrize("concurrent", [True, False])
def test_arrival_cache_can_drop_goods_after_unloading_including_during_an_unrelated_claim(account, concurrent):
    with account.locked():
        travelling, trip = dispatch(account)
        assert account.data["batches"]["transit:1"]["journey_uid"] == trip["uid"]
        account.finish_run(travelling, {})
    returned = {**trip, "state": "arrived"}
    del returned["goods_id"], returned["quantity"]
    arrived = {**travelling, "now": trip["finish_at"] + 1, "transfers": [returned],
               "stock": stock(station_83000017={"82900253": 6})}
    with account.locked():
        if concurrent:
            account.begin_run(travelling)
            reward = load_catalog()["levels"]["3"]["reward"]
            claim = action("claim_level", level=3, reward=reward)
            arrived.update(claimed_levels=[1, 2, 3], warrants=travelling["warrants"] + 10,
                           tickets=travelling["tickets"] + 500)
            row = verified_order(account, travelling, claim, arrived)
            assert row["outputs"] == {} and "transit:1" in row["arrivals"]
        else:
            account.begin_run(arrived)
        assert not account.data["batches"]
        assert [(r["warehouse"], r["cost"]) for r in account.data["lots"]] == [("station_83000017", 1060)]
        assert account.summary()["cumulative"]["realized_net"] == 0
        assert account.summary()["cumulative"]["funds_delta"] == -1060
    with account.locked():
        observed = {**arrived, "now": trip["return_at"] + 1, "transfers": []}
        account.begin_run(observed)
        assert len(account.data["lots"]) == 1 and account.summary()["outstanding_cost"] == 1060


def trip_case():
    before = state(city="云岫桥基地", fuel_limit=100, fuel_unit=50, refuel_cost=200,
                   travel_distance=11400, travel_fatigue=21, stock=stock(train={"82900253": 2, "82900251": 2}),
                   train_basis={"82900253": 450})
    move = action("travel", origin="云岫桥基地", city="修格里城", cost={"coins": 5200, "fatigue": 21})
    after = {**before, "city": "修格里城", "arrived": 2, "station_status": -1, "now": NOW + 380,
             "coins": before["coins"] - 2100, "fatigue": before["fatigue"] + 19, "clarity": 81,
             "stock": stock(train={"82900253": 3, "82900165": 3, "82900251": 3, "82900228": 1}),
             "train_basis": {"82900253": 300, "82900165": 0, "82900251": 0}}
    return before, move, after


def test_travel_charges_fuel_once_without_zeroing_unverified_road_pickups(account):
    before, move, after = trip_case()
    with account.locked():
        account.begin_run(before)
        entry = verified_order(account, before, move, after)
        assert entry["expenses"] == 2100 and entry["realized_net"] == -2100
        assert entry["receipt"]["arrival_debit"] == 1900
        assert entry["fatigue_used"] == 20 and entry["fatigue_recovered"] == 1
        assert entry["receipt"]["fatigue_reserved"] == 21 and entry["clarity_delta"] == 1
        actual = {lot["goods_id"]: lot["cost"] for lot in account.data["lots"] if lot["source"] == entry["action_id"]}
        assert actual == {82900253: 0, 82900165: 0, 82900251: None, 82900228: None}
        assert account.unit_costs() == {"82900165": 0}
        assert entry["receipt"]["road_pickups"]["82900165"] == 3


@pytest.mark.parametrize("bad", ["fatigue", "clarity", "overrun", "wrong_destination", "moving", "cargo_loss",
                                 "warehouse_change", "missing_basis", "bad_clock"])
def test_travel_rejects_unexplained_discrepancies(bad):
    before, move, after = trip_case()
    if bad == "fatigue":
        after["fatigue"] = before["fatigue"] + 17
    elif bad == "clarity":
        after["clarity"] = before["clarity"] + 3
    elif bad == "overrun":
        after["coins"] = before["coins"] - 5201
    elif bad == "wrong_destination":
        after["city"] = "荒原站"
    elif bad == "moving":
        after["traveling"] = True
    elif bad == "cargo_loss":
        after["stock"]["train"]["82900253"] = 1
    elif bad == "warehouse_change":
        after["stock"]["product"]["82900253"] = 1
    elif bad == "missing_basis":
        del after["coins"]
    elif bad == "bad_clock":
        after["now"] = before["now"] - 1
    assert recover_receipt(pending(before, move), after) is None


@pytest.mark.parametrize("delta, valid", [(1, True), (2, False), (-1, False)])
def test_capture_recovery_preserves_gross_battle_cost_and_actual_candidate_count(account, delta, valid):
    before = state(people=[], population=0, candidates=[], waiting_count=0, sweeps_used=2, sweeps_limit=10)
    move = action("capture", route_id=9, warrants=3, sweeps=1, cost={"warrants": 3, "clarity": 40})
    after = {**before, "now": NOW + 70, "coins": before["coins"] + 1050, "clarity": before["clarity"] - 40 + delta,
             "candidates": [{"uid": "91"}], "waiting_count": 1, "sweeps_used": 3,
             "warrants": before["warrants"] - 3}
    receipt = recover_receipt(pending(before, move), after)
    if not valid:
        assert receipt is None
        return
    assert receipt["captured"] == 1 and receipt["clarity_earned"] == 1 and receipt["clarity_spent"] == 40
    with account.locked():
        account.begin_run(before)
        entry = verified_order(account, before, move, after)
        assert entry["warrants_delta"] == -3 and entry["clarity_delta"] == -39 and entry["income"] == 1050


def test_workshop_same_recipe_unknown_slot_bonus_pools_cost_across_actual_output(account):
    move = action("collect_products", workshop=1, outputs={"82900248": 6}, bonus_allowance={"82900248": 6})
    slots = [{"row": 1, "column": c, "uid": str(c), "state": "ready", "collectable": 3,
              "recipe_id": 84900042, "exact": False} for c in (1, 2)]
    before = state(workshops=[{"index": 1, "slots": slots}])
    with account.locked():
        account.begin_run(before)
    # Reopen an existing v1 ledger containing two independent paid jobs.
    saved = account.store.read(account.file)
    for c, price in ((1, 101), (2, 119)):
        saved["batches"][f"workshop:1:1:{c}"] = {
            "source": f"start{c}", "kind": "work", "cost": price, "known_cost": price,
            "expected_outputs": {"82900248": 3}, "inputs": [], "finish_at": NOW,
        }
    account.store.set(account.file, None, saved)
    after = {**before, "now": NOW + 2, "stock": stock(product={"82900248": 11}),
             "workshops": [{"index": 1, "slots": [{**slot, "state": "idle", "collectable": 0} for slot in slots]}]}
    assert recover_receipt(pending(before, move), {**after, "stock": stock(train={"82900248": 11})}) is None
    assert recover_receipt(pending(before, move), {**after, "stock": stock(product={"82900248": 13})}) is None
    with account.locked():
        account.begin_run(before)
        row = verified_order(account, before, move, after)
        assert row["realized_net"] == row["check_net"] == 0 and not account.data["batches"]
        assert account.unit_costs() == {"82900248": 20}
        assert [(lot["quantity"], lot["cost"]) for lot in account.data["lots"]] == [(11, 220)]


@pytest.mark.parametrize("reason", ["duplicate_request", "cancelled", "timeout", "disconnected", "disabled", "stopped"])
def test_stop_or_lost_bridge_is_never_evidence_of_a_non_submission(account, reason):
    before, move, _ = normal()
    with account.locked():
        account.begin_run(before)
        key = account.prepare(move, before)
        with pytest.raises(LedgerError, match="submission_uncertain"):
            account.reject(key, reason)
        account.finish_run(before, {"status": "cancelled"})
        with pytest.raises(LedgerError):
            account.prepare(move, before)
    with account.locked():
        assert account.begin_run(before)["pending_action"]["action_id"] == key


@pytest.mark.parametrize("change", ["version", "catalog", "old_busy", "wrong_level", "wrong_price", "wrong_target"])
def test_upgrade_recovery_rejects_conflicting_busy_target_or_version(change):
    room = "87500018"
    before = state(rooms={room: {"level": 1, "finish_at": 0}})
    move = action("upgrade", room_id=int(room), target_level=2, cost={"coins": 300000})
    after = {**before, "now": NOW + 1, "coins": 700000, "rooms": {room: {"level": 2, "finish_at": NOW + 900}}}
    assert recover_receipt(pending(before, move), after)["status"] == "building"
    if change == "version":
        after["version"] = "different"
    elif change == "catalog":
        after["catalog_version"] = "different"
    elif change == "old_busy":
        before["rooms"][room]["finish_at"] = NOW + 100
    elif change == "wrong_level":
        after["rooms"][room]["level"] = 3
    elif change == "wrong_price":
        after["coins"] += 20
    elif change == "wrong_target":
        after["rooms"][room]["target_level"] = 3
    assert recover_receipt(pending(before, move), after) is None


def test_stale_order_before_intent_never_reserves_new_cards_or_mismatched_inventory(account):
    before, move, _ = normal()
    with account.locked():
        account.begin_run(before)
        revision = account.data["revision"]
        for mistake in ({"uid": "2/12345"}, {"index": 1}, {"quantity": 120}, {"order_id": 86900062}):
            with pytest.raises(LedgerError, match="order_instance_changed"):
                account.prepare({**move, **mistake}, before)
        bad = deepcopy(before)
        bad["orders"][1]["owned"] = 69
        with pytest.raises(LedgerError, match="order_instance_changed"):
            account.prepare(move, bad)
        assert account.data["revision"] == revision and account.pending_action is None


def test_optional_planning_history_survives_upgrade_without_counting_quotes_as_income(account):
    history = {"visits": [NOW], "quotes": [{"city": "A", "estimated_net": 123456}]}
    s = state()
    with account.locked():
        assert "planning_history" not in account.data
        account.begin_run(s)
        report = account.finish_run(s, {"planning_history": history})
        assert report["income"] == report["realized_net"] == report["funds_delta"] == 0
        history["quotes"].clear()
        assert account.data["planning_history"]["quotes"][0]["estimated_net"] == 123456
    with account.locked():
        account.begin_run({**s, "now": NOW + 86400})
        assert account.data["planning_history"]["quotes"][0]["city"] == "A"
        assert account.data["totals"]["income"] == 0
    with PrisonLedger(account.store, "pc-test-distinct").locked() as other:
        assert "planning_history" not in other.data


def test_version_switch_with_pending_delivery_never_posts_or_reauthorizes(account):
    before, move, after = normal()
    with account.locked():
        account.begin_run(before)
        with pytest.raises(LedgerError, match="snapshot_version_changed"):
            account.prepare(move, {**before, "version": "another"})
        key = account.prepare(move, before)
    with account.locked():
        result = account.begin_run({**after, "version": "another"})
        assert result["pending_action"]["action_id"] == key and result["income"] == 0
        assert account.data["last_action_id"] is None
        with pytest.raises(LedgerError, match="pending_review"):
            account.prepare(move, before)


def test_collect_all_checks_each_finished_slot_when_another_batch_just_matured(account):
    # A second timer may elapse after the server collected the original pile.
    # This must neither hide the receipt nor mark the new pile as collected.
    first = {"row": 1, "column": 1, "uid": "a", "state": "ready", "recipe_id": 84900040, "collectable": 8}
    other = {"row": 2, "column": 1, "uid": "b", "state": "running", "recipe_id": 84900042,
             "finish_at": NOW + 1}
    move = action("collect_products", workshop=1, outputs={"82900165": 8})
    before = state(workshops=[{"index": 1, "slots": [first, other]}])
    emptied = {"row": 1, "column": 1, "uid": "a", "state": "idle"}
    matured = {**other, "state": "ready", "collectable": 6}
    after = {**before, "now": NOW + 2, "stock": stock(product={"82900165": 8}),
             "workshops": [{"index": 1, "slots": [matured, emptied]}]}
    for invalid in ([matured], [matured, first], [emptied, emptied], [{**emptied, "state": "running"}, matured]):
        assert recover_receipt(pending(before, move), {**after, "workshops": [{"index": 1, "slots": invalid}]}) is None
    with account.locked():
        account.begin_run(before)
        entry = verified_order(account, before, move, after)
        assert entry["outputs"] == {"82900165": 8}
        assert account.data["observed"]["workshops"][0]["slots"][0] == matured


def test_collect_all_cannot_substitute_a_different_slot_or_lose_partial_piles():
    slots = [{"row": r, "column": 1, "uid": str(r), "state": "ready", "collectable": n}
             for r, n in [(1, 8), (2, 6)]]
    before = state(workshops=[{"index": 1, "slots": slots}])
    # Old aggregate-only comparison could accept a delta of 8 even though
    # neither of the submitted stacks has been completely received.
    after = {**before, "now": NOW + 1, "stock": stock(product={"82900165": 8}),
             "workshops": [{"index": 1, "slots": [dict(slot, collectable=3) for slot in slots]}]}
    move = action("collect_products", workshop=1, outputs={"82900165": 8})
    assert recover_receipt(pending(before, move), after) is None


def test_train_receipt_needs_exact_input_sources_even_if_the_total_is_correct():
    before = state(train_recipes=[85400146], train_output="train",
                   input_warehouses={"manufacture": ["train", "raw", "product"]},
                   stock=stock(train={"82900228": 1, "82900244": 3}, raw={"82900228": 2}))
    move = action("manufacture", formula_id=85400146, batches=3, cost={"fatigue": 6},
                  inputs={"82900228": 3, "82900244": 3}, outputs={"82900165": 24},
                  input_split={"82900228": {"train": 1, "raw": 2}, "82900244": {"train": 3}})
    after = {**before, "now": NOW + 3, "fatigue": 86, "stock": stock(train={"82900165": 24})}
    assert recover_receipt(pending(before, move), after)
    wrong = deepcopy(move)
    wrong["input_split"]["82900228"] = {"raw": 3}
    assert recover_receipt(pending(before, wrong), after) is None
    wrong["input_split"]["82900228"] = {"train": 1, "raw": 2, "product": -1}
    assert recover_receipt(pending(before, wrong), after) is None
