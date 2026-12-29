"""Real user-data persistence under pytest's private root, no game or input."""

from copy import deepcopy
import json
import subprocess
import sys

import pytest

from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from plans.resonance_pc.src.actions._reforming_delivery_journal import DeliveryJournal, FILE, RESOLVE_TASK
from plans.resonance_pc.src.services.prison.ledger import LedgerError, PrisonLedger
from plans.resonance_pc.src.services.prison.recovery import periods, recover_receipt


ACCOUNT = "pc-000001"
CLAIM = {"operation": "claim_task", "quest_id": 81001601, "cost": {"coins": 0, "fatigue": 0},
         "reward": {"xp": 10, "tickets": 200}}
BEFORE = {
    "account_key": ACCOUNT, "version": "1.7.975", "now": 1798551805,
    "level": 11, "level_cap": 60, "xp": 137, "coins": 1000000, "tickets": 7200, "warrants": 109,
    "fatigue": 0, "fatigue_max": 896, "clarity": 294, "balance": 1768000, "daily_cost": 0,
    "stock": {"train": {}, "product": {}, "raw": {}}, "prepaid": {"87500019": 166},
    "quests": [{"id": 81001601, "state": "claimable"}],
}
AFTER = {**BEFORE, "now": BEFORE["now"] + 3, "level": 12, "xp": 7, "tickets": 7400,
         "quests": [{"id": 81001601, "state": "claimed"}]}
RECEIPT = {"operation": "claim_task", "status": "completed", "success": True}


@pytest.fixture
def store(tmp_path):
    return PersistentDataService(tmp_path)


@pytest.mark.parametrize("key", ["", " ", "../test", "unknown", None, "pc/a", "pc:1", "guest"])
def test_no_anonymous_or_escaping_accounts(store, key):
    with pytest.raises(LedgerError, match="prison_account_unknown"):
        PrisonLedger(store, key)
    assert not store.root.exists()


def test_isolated_accounts_and_no_unlocked_write(store):
    first = PrisonLedger(store, ACCOUNT)
    second = PrisonLedger(store, "pc-000002")
    with pytest.raises(LedgerError):
        first.begin_run(BEFORE)
    with first.locked():
        first.begin_run(BEFORE)
        action_id = first.prepare(CLAIM, BEFORE)
        with pytest.raises(LedgerError, match="prison_account_mismatch"):
            first.confirm(action_id, {**AFTER, "account_key": second.account_key}, RECEIPT)
        assert first.pending_action["action_id"] == action_id
        with pytest.raises(LedgerError, match="prison_ledger_busy"):
            with PrisonLedger(store, ACCOUNT).locked():
                pytest.fail("another writer acquired this account")
    with second.locked():
        second.begin_run({**BEFORE, "account_key": second.account_key})
        assert not second.pending_action and second.data["entries"] == {}
    assert store.read(first.file)["pending_action"]["action_id"] == action_id


def test_cross_run_claim_recovery_is_atomic_and_idempotent(store):
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        key = ledger.prepare(CLAIM, BEFORE)
        disk = store.read(ledger.file)
        assert disk["pending_action"]["state"] == "possibly_sent"
        assert disk["pending_action"]["reservation"]["cost"] == CLAIM["cost"]
        assert disk["pending_action"]["before"] == BEFORE
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        summary = ledger.begin_run(AFTER)
        assert summary["xp_delta"] == 10 and summary["tickets_delta"] == 200
        assert ledger.pending_action is None
        revision = ledger.data["revision"]
        assert ledger.confirm(key, AFTER, RECEIPT)["receipt"]["recovered"] is True
        assert ledger.data["revision"] == revision
        ledger.finish_run(AFTER, {"status": "completed", "next_check_at": AFTER["now"] + 900})
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        summary = ledger.begin_run(AFTER)
        assert summary["xp_delta"] == 0 and summary["cumulative"]["xp_delta"] == 10
        assert summary["next_check_at"] == AFTER["now"] + 900
        assert list(ledger.data["entries"]) == [key]


@pytest.mark.parametrize("change", [
    {"tickets": 7399}, {"xp": 6}, {"version": "1.8.0"}, {"quests": []},
    {"now": BEFORE["now"]}, {"now": BEFORE["now"] + 86400}, {"coins": 999999},
    {"quests": BEFORE["quests"]}, {"stock": {"raw": {"11": 1}}},
])
def test_partial_or_conflicting_recovery_never_resends(store, change):
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        key = ledger.prepare(CLAIM, BEFORE)
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        summary = ledger.begin_run({**AFTER, **change})
        assert summary["pending_action"]["action_id"] == key
        assert summary["realized_net"] is None
        with pytest.raises(LedgerError, match="prison_pending_review"):
            ledger.prepare(CLAIM, BEFORE)
        assert not ledger.data["entries"]


def test_process_death_releases_both_locks_and_preserves_intent(store, tmp_path):
    script = """
import json,os,sys
from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from plans.resonance_pc.src.services.prison.ledger import PrisonLedger
before = json.loads(sys.argv[2])
with PrisonLedger(PersistentDataService(sys.argv[1]), before["account_key"]).locked() as ledger:
    ledger.begin_run(before)
    ledger.prepare(json.loads(sys.argv[3]), before)
    os._exit(43)
"""
    result = subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path),
                             json.dumps(BEFORE), json.dumps(CLAIM)], timeout=25)
    assert result.returncode == 43
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        assert ledger.begin_run(BEFORE)["pending_action"]["state"] == "possibly_sent"


@pytest.mark.parametrize("failure", ["reserved", "possibly_sent", "confirmed"])
def test_failed_write_never_advances_in_memory_or_silently_clears_intent(store, monkeypatch, failure):
    original = store._write_document

    def flaky(target, relative, document):
        state = (document["pending_action"] or {}).get("state", "confirmed")
        if failure == state:
            raise OSError("storage unavailable")
        return original(target, relative, document)

    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        with monkeypatch.context() as patch:
            patch.setattr(store, "_write_document", flaky)
            with pytest.raises(OSError, match="storage unavailable"):
                key = ledger.prepare(CLAIM, BEFORE)
                ledger.confirm(key, AFTER, RECEIPT)
        assert ledger.data == store.read(ledger.file)
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        if failure == "reserved":
            assert ledger.pending_action is None
        elif failure == "possibly_sent":
            assert ledger.begin_run(AFTER)["pending_action"]["state"] == "reserved"
        else:
            assert ledger.begin_run(AFTER)["xp_delta"] == 10


def test_legacy_order_keeps_old_owner_and_only_old_resolution_route(store):
    item = {"product": "牛仔布", "required": 60, "owned": 180, "rewards": {"铁盟币": 24381}}
    with DeliveryJournal(store).locked() as old:
        old.reserve(item, ["牛仔布"] * 8, 1000000, 1)
    original = store.read(FILE)
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        summary = ledger.begin_run(BEFORE)
        assert summary["pending_action"]["resolution_task"] == RESOLVE_TASK
        assert summary["pending_action"]["record_id"] == original["visit"]["pending"]["record_id"]
        with pytest.raises(LedgerError, match="normal_delivery_pending"):
            ledger.prepare(CLAIM, BEFORE)
        ledger.finish_run(BEFORE, {})
        assert not store.exists(ledger.file)
    assert store.read(FILE) == original


@pytest.mark.parametrize("damage", ["syntax", "schema", "account", "pending", "revision", "cost"])
def test_invalid_ledger_is_not_reinitialized(store, damage):
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
    path = store.root / ledger.file
    data = store.read(ledger.file)
    if damage == "syntax":
        path.write_text("{", encoding="utf-8")
    else:
        if damage == "schema":
            data["schema_version"] += 1
        elif damage == "account":
            data["account_key"] = "pc-other"
        elif damage == "pending":
            data["pending_action"] = {"state": "possibly_sent"}
        elif damage == "revision":
            data["revision"] = True
        else:
            data["lots"] = [{"quantity": 3, "known_cost": -2}]
        # A boolean compares equal to revision 1 in Python. Write the corrupt
        # fixture directly so a normal no-change optimization cannot skip it.
        path.write_text(json.dumps(data), encoding="utf-8")
    bad = path.read_bytes()
    with pytest.raises(LedgerError):
        with ledger.locked():
            pytest.fail("invalid state accepted")
    assert path.read_bytes() == bad


def test_unexpected_concurrent_revision_aborts_before_authorizing_input(store):
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        store.increment(ledger.file, ["revision"])
        with pytest.raises(LedgerError, match="revision_conflict"):
            ledger.prepare(CLAIM, BEFORE)
        assert not ledger.pending_action and store.read(ledger.file)["pending_action"] is None


def test_explicit_pre_submission_rejection_cannot_be_confirmed_later(store):
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        key = ledger.prepare(CLAIM, BEFORE)
        ledger.reject(key, "confirmed_not_sent")
        with pytest.raises(LedgerError, match="action_id_mismatch"):
            ledger.confirm(key, AFTER, RECEIPT)
        assert ledger.prepare(CLAIM, BEFORE) != key


def test_unchanged_duplicate_order_card_is_insufficient_to_recover():
    action = {"operation": "deliver", "order_id": 7, "index": 2,
              "inputs": {"55": 60}, "reward": {"coins": 100}}
    other = {"id": 8, "index": 1, "goods_id": 55, "required": 120}
    target = {"id": 7, "index": 2, "goods_id": 55, "required": 60}
    old = {**BEFORE, "orders": [other, target], "stock": {"product": {"55": 60}}}
    new = {**old, "now": old["now"] + 1, "coins": 1000100, "stock": {"product": {}}}
    pending = {"state": "possibly_sent", "action": action, "before": old}
    assert recover_receipt(pending, new) is None
    assert recover_receipt(pending, {**new, "orders": [target]}) is None
    assert recover_receipt(pending, {**new, "orders": [other]})["inputs"] == {"55": 60}


def test_cn_0500_boundary_rolls_day_and_monday_week():
    # 1970-01-05 Monday 05:00 in UTC+8
    reset = 4 * 86400 - 3 * 3600
    assert periods({"now": reset - 1}) == (3, 0)
    assert periods({"now": reset}) == (4, 1)


def submit(ledger, before, operation, after, *, paid=0, earned=0, fatigue=0, inputs=None, outputs=None,
           status="completed", **params):
    move = {
        "operation": operation, "cost": {"coins": paid, "fatigue": fatigue}, "reward": {"coins": earned},
        "inputs": inputs or {}, "outputs": outputs or {}, **params,
    }
    receipt = {
        "operation": operation, "success": True, "status": status, "inputs": inputs or {},
        "outputs": outputs or {}, "coins_spent": paid, "coins_earned": earned, "fatigue_spent": fatigue,
    }
    after = {**before, "coins": before["coins"] - paid + earned,
             "fatigue": before["fatigue"] + fatigue, "now": before["now"] + 1, **after}
    key = ledger.prepare(move, before)
    entry = ledger.confirm(key, after, receipt)
    assert entry == ledger.confirm(key, after, receipt)
    assert not ledger.pending_action
    assert entry["check_net"] is None or entry["check_net"] == entry["realized_net"]
    return after, entry


def warehouse(**items):
    return {"stock": {"raw": {}, "product": {}, "train": {}, **items}}


def workshop(collectable):
    return {"workshops": [{"index": 1, "slots": [{"row": 1, "column": 2, "collectable": collectable}]}]}


def test_two_production_cycles_with_fresh_sessions_and_integer_remainders(store):
    start = deepcopy(BEFORE)
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(start)
        start, buy = submit(ledger, start, "buy", warehouse(train={"111": 3}), paid=101,
                            goods_id=111, quantity=3, outputs={"111": 3})
        assert buy["realized_net"] == 0 and ledger.unit_costs() == {"111": 34}
        start, move = submit(ledger, start, "deposit", warehouse(raw={"111": 3}),
                             goods_id=111, quantity=3, inputs={"111": 3}, outputs={"111": 3})
        assert move["realized_net"] == 0 and ledger.data["lots"][0]["lot_id"] == buy["produced"][0]
        start, work = submit(ledger, start, "schedule", {**warehouse(raw={"111": 1}), **workshop(0)},
                             inputs={"111": 2}, workshop=1, row=1, column=2, expected_outputs={"222": 3})
        assert work["consumed"][0]["cost"] == 67
        assert ledger.data["batches"]["workshop:1:1:2"]["cost"] == 67
        ledger.finish_run(start, {"commitments": [{"finish_at": start["now"] + 3600}]})
    for cycle, amount in enumerate((4, 3)):
        start = {**start, "now": start["now"] + 3600, **workshop(amount)}
        with PrisonLedger(store, ACCOUNT).locked() as ledger:
            ledger.begin_run(start)
            start, collect = submit(ledger, start, "collect_products",
                                    {**warehouse(raw={"111": 1} if cycle == 0 else {},
                                                 product={"222": amount}), **workshop(0)},
                                    workshop=1, outputs={"222": amount})
            assert collect["batches_closed"] == ["workshop:1:1:2"]
            assert ledger.data["lots"][-1]["cost"] == (67, 34)[cycle]
            # First batch produced one additional item at no additional cost.
            start, sale = submit(ledger, start, "deliver", warehouse(raw={"111": 1} if cycle == 0 else {}),
                                 order_id=9, index=1, inputs={"222": amount}, earned=200)
            assert sale["realized_net"] == (133, 166)[cycle]
            if cycle == 0:
                start, _ = submit(ledger, start, "schedule", warehouse(), inputs={"111": 1},
                                  workshop=1, row=1, column=2, expected_outputs={"222": 3})
            end = ledger.finish_run(start, {"commitments": []})
    assert end["outstanding_cost"] == 0
    assert end["cumulative"]["realized_net"] == end["cumulative"]["funds_delta"] == 299
    assert end["cumulative"]["cost_of_goods"] == 101
    assert not end["unverified_costs"]


def test_prepaid_consumption_and_automatic_guarantee_refill_only_count_the_daily_fee_once(store):
    room = "87500019"
    start = {**BEFORE, "daily_cost": 300, "rooms": {room: {"collectable": 0}}}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(start)
        start, topup = submit(ledger, start, "maintain_raw", {"prepaid": {room: 1166}}, paid=1000,
                              room_id=int(room), amount=1000, expected_outputs={"123": 3})
        assert topup["realized_net"] == topup["funds_delta"] == 0 and topup["wallet_delta"] == -1000
        ledger.finish_run(start, {})
    following = {**start, "now": start["now"] + 86400, "coins": start["coins"] - 232300,
                 "balance": 2000000, "prepaid": {room: 765}, "rooms": {room: {"collectable": 4}}}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        income = ledger.begin_run(following)
        assert income["realized_net"] == -300 and income["outstanding_cost"] == 401
        assert income["funds_delta"] == -701 and income["daily_fees"] == 300
        raw, _ = submit(ledger, following, "collect_raw",
                        {**warehouse(raw={"123": 4}), "rooms": {room: {"collectable": 0}}},
                        outputs={"123": 4}, room_id=int(room))
        assert ledger.data["lots"][0]["quantity"] == 4 and ledger.data["lots"][0]["cost"] == 401
        end, _ = submit(ledger, raw, "sell", warehouse(), inputs={"123": 4}, earned=1200)
        summary = ledger.finish_run(end, {"phase": "leveling"})
        assert summary["cumulative"]["funds_delta"] == summary["cumulative"]["realized_net"] == 499
        assert ledger.data["phases"]["leveling"]["daily_fees"] == 300
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        assert ledger.begin_run(end)["daily_fees"] == 0


def test_guarantee_deposit_and_refund_are_neither_expense_nor_income(store):
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        paid, receipt = submit(ledger, BEFORE, "top_up", {"balance": 1800000}, paid=32000, quantity=32000)
        assert receipt["realized_net"] == receipt["funds_delta"] == 0
        ledger.finish_run(paid, {})
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        refunded = {**BEFORE, "now": paid["now"] + 1}
        assert ledger.begin_run(refunded)["realized_net"] == 0
        assert ledger.summary()["wallet_delta"] == 32000


def test_procurement_and_in_transit_cost_survive_a_long_pause(store):
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        inventory, _ = submit(ledger, BEFORE, "buy", warehouse(raw={"111": 2}), paid=105, outputs={"111": 2})
        waiting, _ = submit(ledger, inventory, "procurement_start", warehouse(), inputs={"111": 2},
                            uid="order77", expected_outputs={"222": 10})
        assert ledger.summary()["outstanding_cost"] == 105
        ledger.finish_run(waiting, {"next_check_at": waiting["now"] + 7200})
    waiting["now"] += 20 * 86400
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(waiting)
        cloth, _ = submit(ledger, waiting, "procurement_claim", warehouse(product={"222": 10}),
                          outputs={"222": 10}, uid="order77")
        transit, _ = submit(ledger, cloth, "dispatch", warehouse(), inputs={"222": 10},
                            paid=19, uid="route6", expected_outputs={"222": 10})
        assert ledger.data["batches"]["transit:route6"]["cost"] == 124
        ledger.finish_run(transit, {})
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(transit)
        arrived, _ = submit(ledger, transit, "receive", warehouse(train={"222": 10}),
                            uid="route6", outputs={"222": 10})
        assert not ledger.data["batches"] and ledger.data["lots"][0]["cost"] == 124
        final, _ = submit(ledger, arrived, "sell", warehouse(), inputs={"222": 10}, earned=800)
        assert ledger.finish_run(final, {})["cumulative"]["realized_net"] == 676


def test_manufacture_with_bonus_yield_investment_fatigue_and_operating_expense(store):
    start = {**BEFORE, "level": 60, "xp": 0}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(start)
        active, _ = submit(ledger, start, "upgrade", {}, paid=55000, room_id=87500012, target_level=10,
                           status="building", expected_reward={"xp": 30})
        supplied, _ = submit(ledger, active, "buy", warehouse(train={"111": 3}), paid=199, outputs={"111": 3})
        finished, _ = submit(ledger, supplied, "manufacture", warehouse(train={"222": 5}),
                             inputs={"111": 3}, outputs={"222": 5}, fatigue=3)
        trip, _ = submit(ledger, finished, "travel", {"city": "A"}, paid=11, fatigue=9)
        sold, _ = submit(ledger, trip, "sell", warehouse(train={"222": 1}), inputs={"222": 4}, earned=57000)
        end, _ = submit(ledger, sold, "loss", warehouse(), inputs={"222": 1})
        totals = ledger.finish_run(end, {})
        assert totals["investments"] == 55000 and totals["expenses"] == 11
        assert totals["cost_of_goods"] == 159 and totals["losses"] == 40
        assert totals["fatigue_used"] == 12 and totals["xp_delta"] == 0
        assert totals["realized_net"] == totals["funds_delta"] == 1790
        assert ledger.data["phases"]["profit"]["realized_net"] == 1790


def test_old_stock_missing_cost_cannot_be_reported_as_zero(store):
    before = {**BEFORE, **warehouse(product={"555": 1})}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        initial = ledger.begin_run(before)
        assert initial["outstanding_cost"] is None and ledger.unit_costs() == {}
        sold, sale = submit(ledger, before, "deliver", warehouse(), inputs={"555": 1}, earned=1000)
        assert sale["realized_net"] is None and sale["cost_of_goods"] is None
        summary = ledger.finish_run(sold, {})
        assert summary["realized_net"] is None and summary["cumulative"]["realized_net"] is None
        assert summary["funds_delta"] == summary["income"] == 1000
        assert "consumed_stock_cost_unknown" in summary["unverified_costs"]


def test_manual_inventory_changes_and_external_cash_do_not_create_profit(store):
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        bought, _ = submit(ledger, BEFORE, "buy", warehouse(train={"111": 2}), paid=100, outputs={"111": 2})
        ledger.finish_run(bought, {"plan": {"obsolete": True}})
    changed = {**bought, **warehouse(product={"111": 1}), "coins": 2000000, "now": bought["now"] + 86400}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        result = ledger.begin_run(changed)
        assert ledger.data["plan"] == {}
        assert result["realized_net"] == 0 and result["external_cost"] == -50
        assert result["outstanding_cost"] == 50 and result["external_funds"] == 1000100
        assert ledger.unit_costs() == {"111": 50}
        partial = {**changed, "stock": {"train": {}}, "balance": None}
        ledger.finish_run(partial, {})
        assert ledger.unit_costs() == {"111": 50}


def test_unknown_total_funds_stay_unknown_and_negative_observations_never_authorize_input(store):
    missing = {**BEFORE, "prepaid": None}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(missing)
        with pytest.raises(LedgerError, match="snapshot_invalid"):
            ledger.prepare(CLAIM, {**missing, "coins": -1})
        with pytest.raises(LedgerError, match="budget_insufficient"):
            ledger.prepare({**CLAIM, "cost": {"coins": 0, "fatigue": 897}}, missing)
        _, result = submit(ledger, missing, "upgrade", {}, paid=55000)
        assert result["funds_delta"] is None and result["realized_net"] == -55000


def test_mixed_collect_all_preserves_each_recipe_and_its_extra_output_cost(store):
    def slots(ready):
        return {"workshops": [{"index": 1, "slots": [
            {"row": 1, "column": 1, "collectable": 3 if ready else 0, "extra": int(ready)},
            {"row": 1, "column": 2, "collectable": int(ready), "effect": int(ready)},
        ]}]}

    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        pair, _ = submit(ledger, BEFORE, "buy", warehouse(raw={"111": 2}), paid=400, outputs={"111": 2})
        first, _ = submit(ledger, pair, "schedule", warehouse(raw={"111": 1}), inputs={"111": 1},
                          workshop=1, row=1, column=1, expected_outputs={"999": 3})
        second, _ = submit(ledger, first, "schedule", {**warehouse(), **slots(False)}, inputs={"111": 1},
                           workshop=1, row=1, column=2, expected_outputs={"555": 1})
        second.update(slots(True))
        outputs = {"555": 2, "999": 4}
        _, collected = submit(ledger, second, "collect_products", {**warehouse(product=outputs), **slots(False)},
                              outputs=outputs, workshop=1)
        assert len(collected["batches_closed"]) == 2 and not ledger.data["batches"]
        assert ledger.unit_costs() == {"555": 100, "999": 50}


@pytest.mark.parametrize("arrival", ["receipt", "expired", "wrong_route", "wrong_warehouse", "short_delivery"])
def test_fleet_transfer_requires_exact_destination_and_observed_journey(store, arrival):
    route = {"route_id": 6, "fleet_uid": "fleet9", "goods_id": 111, "quantity": 2, "destination": "raw"}
    start = {**BEFORE, "transfers": []}
    journey = {**route, "finish_at": BEFORE["now"] + 600, "state": "moving"}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(start)
        stocked, _ = submit(ledger, start, "buy", warehouse(train={"111": 2}), paid=91, outputs={"111": 2})
        transit, _ = submit(ledger, stocked, "transfer", {**warehouse(), "transfers": [journey]},
                            paid=10, source="train", **route, inputs={"111": 2},
                            expected_outputs={"111": 2}, finish_at=journey["finish_at"])
        assert ledger.data["batches"]["transit:fleet9"]["cost"] == 101
        ledger.finish_run(transit, {})
    received = {**journey, "state": "arrived"}
    result = {**transit, **warehouse(raw={"111": 2}), "now": journey["finish_at"], "transfers": [received]}
    if arrival == "wrong_route":
        received["route_id"] = 7
    elif arrival == "wrong_warehouse":
        result.update(warehouse(product={"111": 2}))
    elif arrival == "short_delivery":
        result.update(warehouse(raw={"111": 1}))
    elif arrival == "expired":
        result["transfers"] = []
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        current = ledger.begin_run(result)
        if arrival in ("receipt", "expired"):
            assert not ledger.data["batches"] and ledger.data["lots"][0]["cost"] == 101
            assert current["outstanding_cost"] == 101 and current["realized_net"] == 0
        else:
            assert "transit:fleet9" in ledger.data["batches"]
            assert current["outstanding_cost"] is None and not ledger.unit_costs()


def test_catalog_bonus_items_do_not_create_inventory_or_allow_repeated_claims(store):
    from plans.resonance_pc.src.services.prison.catalog import load_catalog
    from plans.resonance_pc.src.services.prison.model import reward

    catalog_claim = {**CLAIM, "reward": reward(load_catalog()["quests"]["81001601"])}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        action_id = ledger.prepare(catalog_claim, BEFORE)
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        assert ledger.begin_run(AFTER)["xp_delta"] == 10
        receipt = ledger.data["entries"][action_id]["receipt"]
        assert receipt["unverified_items"] == ["86300005"] and receipt["outputs"] == {}
        assert not ledger.pending_action and ledger.data["lots"] == []


def test_capped_xp_needs_an_independent_reward_change():
    old = {**BEFORE, "level": 60, "xp": 0}
    new = {**AFTER, "level": 60, "xp": 0}
    pending = {"state": "possibly_sent", "action": CLAIM, "before": old}
    assert recover_receipt(pending, new)["tickets_earned"] == 200
    assert recover_receipt(pending, {**new, "tickets": 7200}) is None


def test_repeated_historical_receipt_after_archive_interruption_is_not_booked_twice(store, monkeypatch):
    from plans.resonance_pc.src.services.prison import ledger as journal

    monkeypatch.setattr(journal, "_ARCHIVE_SIZE", 1)
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        first, entry = submit(ledger, BEFORE, "upgrade", {}, paid=55000)
        last, _ = submit(ledger, first, "upgrade", {}, paid=300000)
        original = store._write_document

        def fail_index(target, relative, document):
            if relative == ledger.file:
                raise OSError("lost power after archiving")
            original(target, relative, document)

        with monkeypatch.context() as patch:
            patch.setattr(store, "_write_document", fail_index)
            with pytest.raises(OSError, match="lost power"):
                ledger.finish_run(last, {})
        disk = store.read(ledger.file)
        assert len(disk["entries"]) == 2 and not disk["archives"]
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(last)
        ledger.finish_run(last, {})
        assert len(ledger.data["archives"]) == 1 and len(ledger.data["entries"]) == 1
        assert ledger.confirm(entry["action_id"], first, entry["receipt"]) == entry
        assert ledger.summary()["cumulative"]["realized_net"] == -355000
        assert len(list((store.root / "prison" / ACCOUNT / "history").glob("*.json"))) == 1


@pytest.mark.parametrize("resource", ["warrants", "clarity", "tickets", "fatigue", "coins"])
def test_contradicted_receipt_must_remain_pending(store, resource):
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(BEFORE)
        move = {"operation": "capture", "cost": {"coins": 1, resource: 1}}
        key = ledger.prepare(move, BEFORE)
        receipt = {"operation": "capture", "success": True, "status": "completed", resource + "_spent": 1}
        with pytest.raises(LedgerError):
            ledger.confirm(key, BEFORE, receipt)
        assert ledger.pending_action["action_id"] == key
        assert ledger.data["entries"] == {}


def test_unidentified_warehouse_and_missing_money_are_exposed_as_unknown(store):
    partial = {**BEFORE, "stock": None, "balance": None}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        summary = ledger.begin_run(partial)
        assert summary["funds_delta"] is None and summary["outstanding_cost"] is None
        assert "outstanding_cost_unknown" in summary["unverified_costs"]
        with pytest.raises(LedgerError, match="stock_insufficient"):
            ledger.prepare({"operation": "sell", "inputs": {"111": 1}, "cost": {"coins": 0}}, partial)


def test_unseen_raw_charge_cannot_turn_prepaid_stock_into_free_goods(store):
    room = "87500019"
    initial = {**BEFORE, "rooms": {room: {"collectable": 0}}}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
        started, _ = submit(ledger, initial, "maintain_raw", {"prepaid": {room: 1166}},
                            room_id=int(room), paid=1000, amount=1000, expected_outputs={"111": 3})
        received, entry = submit(ledger, started, "collect_raw", warehouse(raw={"111": 3}),
                                 room_id=int(room), outputs={"111": 3})
        assert "raw_production_cost_unknown" in entry["unverified_costs"]
        assert ledger.unit_costs() == {} and ledger.data["lots"][0]["cost"] is None
        _, sold = submit(ledger, received, "sell", warehouse(), earned=2000, inputs={"111": 3})
        assert sold["cost_of_goods"] is None and sold["realized_net"] is None


def test_known_part_of_mixed_cost_batch_remains_auditable_without_reporting_profit(store):
    initial = {**BEFORE, **warehouse(raw={"111": 1})}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
        raw, _ = submit(ledger, initial, "buy", warehouse(raw={"111": 2}), paid=89, outputs={"111": 1})
        cloth, _ = submit(ledger, raw, "manufacture", warehouse(train={"222": 1}), inputs={"111": 2},
                          outputs={"222": 1}, fatigue=3)
        assert not ledger.unit_costs() and ledger.summary()["known_outstanding_cost"] == 89
        _, sold = submit(ledger, cloth, "sell", warehouse(), earned=250, inputs={"222": 1})
        assert sold["cost_of_goods"] is None and sold["known_cost_of_goods"] == 89
        assert sold["realized_net"] is None and sold["known_net"] == 161


def test_first_max_level_purchase_in_same_session_is_charged_to_profit_phase(store):
    initial = {**BEFORE, "level_cap": 12}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
        key = ledger.prepare(CLAIM, initial)
        leveled = {**AFTER, "level_cap": 12}
        ledger.confirm(key, leveled, RECEIPT)
        last, _ = submit(ledger, leveled, "upgrade", {}, paid=100)
        summary = ledger.finish_run(last, {"plan": {"metrics": {"estimated_net": 5000}}})
        assert ledger.data["phases"]["leveling"]["xp_delta"] == 10
        assert ledger.data["phases"]["profit"]["investments"] == 100
        assert summary["estimated_net"] == 5000 and summary["realized_net"] == -100


def test_multiple_days_only_charge_observed_maintenance_and_preserve_unknown_when_balance_missing(store):
    initial = {**BEFORE, "daily_cost": 300}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
    after = {**initial, "now": initial["now"] + 7 * 86400, "balance": initial["balance"] - 2100}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        assert ledger.begin_run(after)["realized_net"] == -2100
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        summary = ledger.begin_run({**after, "now": after["now"] + 86400, "balance": None})
        assert summary["realized_net"] is None and summary["daily_fees"] is None
        assert "daily_fees_unverified" in summary["unverified_costs"]


def test_real_catalog_successor_and_exact_reward_confirm_a_filtered_quest():
    pending = {"state": "possibly_sent", "action": CLAIM, "before": BEFORE}
    new = {**AFTER, "quests": [{"id": 81001602, "state": "active"}]}
    assert recover_receipt(pending, new)["recovered"] is True
    assert recover_receipt(pending, {**new, "tickets": BEFORE["tickets"]}) is None
    assert recover_receipt(pending, {**new, "quests": [{"id": 81001604, "state": "active"}]}) is None


@pytest.mark.parametrize("recorded_cost, verified", [(401, True), (402, False), (None, False)])
def test_historical_raw_charge_must_match_prepaid_statement_exactly(store, recorded_cost, verified):
    room = "87500019"
    raw = {"collectable": 3, "initial_gold": 567, "cost": recorded_cost}
    start = {**BEFORE, "rooms": {room: raw}}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        assert ledger.begin_run(start)["outstanding_cost"] == (401 if verified else None)
        _, _ = submit(ledger, start, "collect_raw", {**warehouse(raw={"111": 3}),
                       "rooms": {room: {"collectable": 0}}}, room_id=int(room), outputs={"111": 3})
        assert ledger.data["lots"][0]["cost"] == (401 if verified else None)


def test_recovered_schedule_needs_two_fresh_timer_readings_and_exact_slot(store):
    action = {"operation": "schedule", "workshop": 1, "row": 1, "column": 2, "uid": "12", "recipe_id": 5,
              "inputs": {"111": 2}, "expected_outputs": {"222": 3}, "cost": {"coins": 0}}
    idle = {"row": 1, "column": 2, "state": "idle", "uid": "12"}
    running = {**idle, "state": "running", "recipe_id": 5, "finish_at": BEFORE["now"] + 500}
    begin = {**BEFORE, "workshops": [{"index": 1, "slots": [idle]}]}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(begin)
        supplied, _ = submit(ledger, begin, "buy", warehouse(raw={"111": 2}), outputs={"111": 2}, paid=109)
        key = ledger.prepare(action, supplied)
    scanning = {**supplied, **warehouse(), "workshops": [{"index": 1, "slots": [running]}],
                "now": supplied["now"] + 2}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        assert ledger.begin_run(scanning)["pending_action"]["action_id"] == key
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        assert ledger.begin_run(scanning)["pending_action"]["action_id"] == key
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        assert ledger.begin_run({**scanning, "now": scanning["now"] + 1})["pending_action"] is None
        assert ledger.data["batches"]["workshop:1:1:2"]["cost"] == 109
        assert ledger.data["entries"][key]["receipt"]["recovered"] is True


def test_planner_and_simulator_use_independent_receipts_for_build_and_claim(store):
    from plans.resonance_pc.src.services.prison.planner import plan
    from plans.resonance_pc.src.services.prison.simulation import Scenario

    initial = {
        **BEFORE, "xp": 67, "power_used": 7950, "power_limit": 17400,
        "capabilities": ["claim_task", "claim_level", "upgrade"], "claimed_levels": [],
        "rooms": {str(i): {"level": level, "finish_at": 0} for i, level in (
            (87500012, 9), (87500018, 1), (87500004, 1), (87500010, 11))},
        "quests": [{"id": i, "state": "claimable" if i == 81001601 else "active"}
                   for i in (81001601, 81001668, 81001727, 81001777)],
    }
    sim = Scenario(initial, seed=0, fault_rate=0, bonus=False)
    budget = {"coins": 655000}
    for _ in range(5):
        with PrisonLedger(store, ACCOUNT).locked() as ledger:
            ledger.begin_run(sim.s)
            for _ in range(12):
                result = plan(sim.s, budget=budget, history=ledger.data)
                if not result["actions"]:
                    break
                action = result["actions"][0]
                key = ledger.prepare(action, sim.s)
                before = deepcopy(sim.s)
                sim.apply(action)
                sim.advance(sim.s["now"] + 1)
                receipt = recover_receipt(ledger.pending_action, sim.s)
                assert receipt and receipt["success"]
                if action.get("duration_seconds"):
                    assert receipt["status"] == "building" and receipt["finish_at"] > sim.s["now"]
                entry = ledger.confirm(key, sim.s, receipt)
                budget["coins"] -= entry["paid"]
                if action["operation"] == "upgrade":
                    assert before["xp"] == sim.s["xp"] and entry["tickets_delta"] == 0
            history = ledger.finish_run(sim.s, {"plan": result, "commitments": result["commitments"],
                                               "next_check_at": result["next_check_at"]})
        if not result["next_check_at"]:
            break
        sim.advance(result["next_check_at"])
    assert (sim.s["level"], sim.s["xp"]) == (12, 7)
    totals = history["cumulative"]
    assert totals["xp_delta"] == 80 and totals["tickets_delta"] == 1600 + 500
    assert totals["warrants_delta"] == 10
    assert totals["realized_net"] == totals["funds_delta"] == sim.net == -655000
    assert not history["pending_action"] and budget["coins"] == 0


def test_planner_order_consumes_real_fifo_across_two_warehouses_and_records_actual_rewards(store):
    from plans.resonance_pc.src.services.prison.planner import plan

    initial = {**BEFORE, "level": 60, "xp": 0, "capabilities": ["deliver"], "quests": []}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
        first, _ = submit(ledger, initial, "buy", warehouse(product={"82900253": 40}), paid=4701,
                          outputs={"82900253": 40})
        stock, _ = submit(ledger, first, "buy", warehouse(product={"82900253": 40}, train={"82900253": 20}),
                          paid=2341, outputs={"82900253": 20})
        stock.update(orders=[{"id": 86900026, "index": 1, "goods_id": 82900253,
                              "required": 60, "state": "deliverable", "owned": 60}])
        result = plan(stock, budget={}, history=ledger.data)
        move, = result["actions"]
        assert move["inputs"] == {"82900253": 60}
        key = ledger.prepare(move, stock)
        after = {**stock, **warehouse(), "orders": [], "now": stock["now"] + 2,
                 "tickets": stock["tickets"] + 500, "coins": stock["coins"] + 72900}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        summary = ledger.begin_run(after)
        assert ledger.data["entries"][key]["receipt"]["recovered"] is True
        assert summary["realized_net"] == result["metrics"]["estimated_net"] == 72900 - 7042
        assert summary["tickets_delta"] == 500 and summary["xp_delta"] == 0
        assert not ledger.data["lots"] and summary["outstanding_cost"] == 0


def test_weekly_tail_receipt_records_additional_coins_tickets_and_warrants_once(store):
    from plans.resonance_pc.src.services.prison.planner import plan

    order = {"id": 86900006, "index": 1, "state": "claimable", "progress": 1200,
             "goods_id": 82900232, "batch": 60, "total": 1200}
    initial = {**BEFORE, "level": 60, "xp": 0, "capabilities": ["weekly_claim"], "weekly": [order]}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
        move, = plan(initial, budget={}, history=ledger.data)["actions"]
        key = ledger.prepare(move, initial)
        assert move["reward"]["coins"] == 59880 and move["reward"]["tickets"] == 3750
        after = {**initial, "now": initial["now"] + 3, "weekly": [{**order, "state": "claimed"}],
                 "coins": initial["coins"] + 60000, "warrants": initial["warrants"] + 20,
                 "tickets": initial["tickets"] + 3900}
        receipt = {"operation": "weekly_claim", "success": True, "status": "completed",
                   "coins_earned": 60000, **{k + "_spent": 0 for k in move["cost"]}}
        entry = ledger.confirm(key, after, receipt)
        assert entry["additional_rewards"] == {"coins": 120, "tickets": 150, "warrants": 20}
        assert entry["realized_net"] == 60000 and entry["tickets_delta"] == 3900
        assert ledger.confirm(key, after, receipt) == entry
        assert ledger.finish_run(after, {})["warrants_delta"] == 20


def test_unobserved_tokens_do_not_get_filled_from_forecast(store):
    initial = {**BEFORE, "tickets": None}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
        key = ledger.prepare(CLAIM, initial)
        entry = ledger.confirm(key, {**AFTER, "tickets": None}, {**RECEIPT, "tickets_spent": 0})
        assert entry["tickets_delta"] is None


def test_planner_dispatch_tracks_distinct_fleet_and_journey_ids_until_explicit_receive(store):
    from plans.resonance_pc.src.services.prison.planner import plan

    goods = {"82900253": 60}
    route = {"uid": "trip42", "route_id": 12, "fleet_uid": "fleet8", "source": "product",
             "destination": "train", "capacity": 60, "unit_cost": 3, "available": True,
             "duration_seconds": 300, "unlocked": True}
    initial = {**BEFORE, "level": 60, "xp": 0, "capabilities": ["deliver", "dispatch", "receive"],
               "input_warehouses": {"deliver": ["train"]}, "transfer_routes": [route], "transfers": [],
               "train_limit": 200, "train_used": 0,
               "orders": [{"id": 86900026, "index": 1, "goods_id": 82900253, "required": 60,
                           "state": "insufficient", "owned": 0}]}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
        supplied, _ = submit(ledger, initial, "buy", warehouse(product=goods), outputs=goods, paid=1000)
        move = plan(supplied, budget={"coins": 180}, history=ledger.data)["actions"][0]
        assert move["operation"] == "dispatch" and move["uid"] != move["fleet_uid"]
        key = ledger.prepare(move, supplied)
        travelling = {**supplied, **warehouse(), "coins": supplied["coins"] - 180,
                      "transfers": [{**move, "state": "running"}]}
        ledger.confirm(key, travelling, {**RECEIPT, "operation": "dispatch", "coins_spent": 180})
        assert ledger.data["batches"]["transit:trip42"]["cost"] == 1180
    waiting = {**travelling, "now": move["finish_at"], "transfers": [{**move, "state": "claimable"}]}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(waiting)
        receive, = plan(waiting, budget={}, history=ledger.data)["actions"]
        assert receive["operation"] == "receive" and receive["uid"] == "trip42"
        key = ledger.prepare(receive, waiting)
        received = {**waiting, **warehouse(train=goods), "transfers": [{**move, "state": "claimed"}]}
        ledger.confirm(key, received, {**RECEIPT, "operation": "receive", "outputs": goods})
        assert ledger.data["batches"] == {} and ledger.data["lots"][0]["cost"] == 1180


def test_passive_recovery_does_not_raise_budget_or_invalidate_free_reward_at_level_cap(store):
    old = {**BEFORE, "level": 59, "xp": 2099, "fatigue": 100, "clarity": 240}
    new = {**AFTER, "level": 60, "xp": 0, "fatigue": 99, "clarity": 241}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(old)
        key = ledger.prepare(CLAIM, old)
        receipt = recover_receipt(ledger.pending_action, new)
        assert receipt and not receipt.get("fatigue_spent")
        entry = ledger.confirm(key, new, receipt)
        assert entry["xp_delta"] == 1 and entry["fatigue_used"] == 0 and entry["fatigue_recovered"] == 1
        assert ledger.summary()["realized_net"] == 0


def test_train_bonus_recovered_only_when_verified_formula_quantities_and_fatigue_match(store):
    initial = {**BEFORE, "train_recipes": [85400116], "train_output": "train"}
    action = {"operation": "manufacture", "formula_id": 85400116, "batches": 1,
              "cost": {"coins": 0, "fatigue": 2}, "inputs": {"82900249": 1}, "outputs": {"82900272": 5}}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
        stocked, _ = submit(ledger, initial, "buy", warehouse(train={"82900249": 1}), paid=90,
                            outputs={"82900249": 1})
        key = ledger.prepare(action, stocked)
        product = {**stocked, **warehouse(train={"82900272": 9}), "fatigue": 2, "now": stocked["now"] + 1}
        assert recover_receipt(ledger.pending_action, {**product, "fatigue": 1}) is None
        assert recover_receipt(ledger.pending_action, {**product, **warehouse(train={"82900272": 6})}) is None
        assert recover_receipt(ledger.pending_action, {**product, **warehouse(train={"82900272": 10})}) is None
        receipt = recover_receipt(ledger.pending_action, product)
        assert receipt["outputs"] == {"82900272": 9}
        ledger.confirm(key, product, receipt)
        assert ledger.unit_costs() == {"82900272": 10}


def test_natural_release_is_kept_apart_from_a_task_reward_and_does_not_create_a_script_command(store):
    start = {**BEFORE, "xp": 55, "population": 2, "power_used": 8050}
    claimed = {**start, "xp": 65, "now": start["now"] + 1, "tickets": 7400,
               "quests": [{"id": 81001602, "state": "active"}], "claimed_quests": [81001601]}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(start)
        key = ledger.prepare(CLAIM, start)
        receipt = recover_receipt(ledger.pending_action, claimed)
        evidence = ledger.confirm(key, claimed, receipt)["evidence"]
        assert evidence["before"]["quest"]["state"] == "claimable"
        assert evidence["after"]["claimed"] and evidence["after"]["tickets"] == 7400
        ledger.finish_run(claimed, {"status": "completed"})
    released = {**claimed, "xp": 67, "now": claimed["now"] + 600, "population": 0, "power_used": 7950}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        result = ledger.begin_run(released)
        assert result["xp_delta"] == 2 and result["cumulative"]["xp_delta"] == 12
        assert ledger.data["last_action_id"] == key
        observation = list(ledger.data["entries"].values())[-1]
        assert observation["operation"] == "observation"
        assert observation["natural_changes"] == {"population": -2, "power_used": -100}


def test_sewing_upgrade_consumes_separate_equipment_parts_without_double_charging_wallet(store):
    from plans.resonance_pc.src.services.prison.catalog import load_catalog
    from plans.resonance_pc.src.services.prison.model import action

    config = load_catalog()["machines"]["train"]["2"]
    materials = config["materials"]
    initial = {**BEFORE, "train_level": 1, "materials": materials, "material_costs": {k: 100 for k in materials}}
    move = action("upgrade_train", cost={"coins": config["coins"], "tickets": config["tickets"]},
                  materials=materials, material_cost=800, machine_id=config["id"], target_level=2)
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        ledger.begin_run(initial)
        with pytest.raises(LedgerError, match="equipment_materials_unverified"):
            ledger.prepare(move, {**initial, "material_costs": {}})
        key = ledger.prepare(move, initial)
        changed = {**initial, "now": initial["now"] + 1, "coins": initial["coins"] - config["coins"],
                   "train_level": 2}
        assert recover_receipt(ledger.pending_action, changed) is None
        changed["materials"] = {}
        receipt = recover_receipt(ledger.pending_action, changed)
        entry = ledger.confirm(key, changed, receipt)
        assert entry["investments"] == 500800 and entry["wallet_delta"] == -500000
        assert entry["external_cost"] == 800 and entry["realized_net"] == entry["check_net"] == -500800


def test_workshop_machine_and_staff_recover_only_the_selected_slot(store):
    from plans.resonance_pc.src.services.prison.model import action

    position = {"workshop": 1, "row": 1, "column": 2}
    idle = {"row": 1, "column": 2, "level": 1, "state": "empty", "uid": ""}
    with PrisonLedger(store, ACCOUNT).locked() as ledger:
        initial = {**BEFORE, "workshops": [{"index": 1, "slots": [idle]}]}
        ledger.begin_run(initial)
        machine = action("upgrade_machine", **position, cost={"coins": 10000, "tickets": 100}, target_level=2)
        key = ledger.prepare(machine, initial)
        upgraded = {**idle, "level": 2}
        current = {**initial, "now": initial["now"] + 1, "coins": initial["coins"] - 10000,
                   "tickets": initial["tickets"] - 100, "workshops": [{"index": 1, "slots": [upgraded]}]}
        receipt = recover_receipt(ledger.pending_action, current)
        assert receipt["coins_spent"] == 10000 and receipt["tickets_spent"] == 100
        ledger.confirm(key, current, receipt)
        staff = action("staff", **position, uid="09")
        key = ledger.prepare(staff, current)
        assigned = {**upgraded, "uid": "09", "state": "idle"}
        other = {**assigned, "column": 3}
        changed = {**current, "now": current["now"] + 1, "workshops": [{"index": 1, "slots": [other]}]}
        assert recover_receipt(ledger.pending_action, changed) is None
        changed["workshops"][0]["slots"] = [assigned, other]
        assert recover_receipt(ledger.pending_action, changed) is None
        changed["workshops"][0]["slots"] = [assigned]
        ledger.confirm(key, changed, recover_receipt(ledger.pending_action, changed))
        assert ledger.summary()["realized_net"] == -10000
