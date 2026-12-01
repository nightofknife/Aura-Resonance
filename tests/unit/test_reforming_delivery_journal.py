"""Interrupted normal-order writes are tested without a window or game input."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from plans.resonance_pc.src.actions import _reforming_order_vision as ui
from plans.resonance_pc.src.actions._reforming_delivery_journal import DeliveryJournal
from plans.resonance_pc.src.actions._reforming_order_runtime import OrderRuntime
from plans.resonance_pc.src.actions import _reforming_center_clicks as clicks
from plans.resonance_pc.src.actions.reforming_order_pc_actions import resonance_pc_resolve_reforming_delivery


ITEM = {"product":"牛仔布","state":"deliverable","required":60,"owned":180,
        "rewards":{"铁盟币":24381,"整顿中心经验":5,"整顿中心工票":250}}
BEFORE = ["牛仔布","牛仔布","棉花枕头","纯棉T恤",None,None,None,None]
AFTER = ["棉花枕头","牛仔布","棉花枕头","纯棉T恤",None,None,None,None]
COINS = 1000000


def new_round(store, limit=2):
    with DeliveryJournal(store).locked() as ledger:
        ledger.reserve(ITEM,BEFORE,COINS,limit)
        return ledger.pending["record_id"]


def test_hard_exit_releases_lock_and_preserves_uncertain_attempt(tmp_path):
    # os._exit intentionally bypasses finally blocks, simulating a dead runner
    # after recording intent but before it could persist a click result.
    program = """
import json,os,sys
from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from plans.resonance_pc.src.actions._reforming_delivery_journal import DeliveryJournal
with DeliveryJournal(PersistentDataService(sys.argv[1])).locked() as ledger:
    ledger.reserve(json.loads(sys.argv[2]),json.loads(sys.argv[3]),1000000,1)
    os._exit(39)
"""
    run = subprocess.run([sys.executable,"-c",program,str(tmp_path),json.dumps(ITEM),json.dumps(BEFORE)],
                         cwd=Path(__file__).resolve().parents[2],timeout=25)
    assert run.returncode == 39
    store = PersistentDataService(tmp_path)
    for _ in range(3):
        with DeliveryJournal(store).locked() as fresh:
            assert fresh.pending["before"] == ITEM
            assert fresh.remaining(99) == 0
            assert not fresh.reconcile([ITEM],BEFORE,COINS)
            with pytest.raises(clicks.CheckedClickError,match="normal_delivery_already_reserved"):
                fresh.reserve(ITEM,BEFORE,COINS,99)


@pytest.mark.parametrize("bad",["wallet","stock","slots","partial_scan","unknown_wallet"])
def test_incomplete_or_coincidental_recovery_evidence_never_unlocks(tmp_path,bad):
    store = PersistentDataService(tmp_path)
    key = new_round(store)
    after = {**ITEM,"owned":120}
    wallet = COINS+24381
    slots = list(AFTER)
    if bad == "wallet":
        wallet += 1
    elif bad == "stock":
        after["owned"] += 1
    elif bad == "slots":
        slots[3] = "法兰绒"
    elif bad == "partial_scan":
        slots.pop()
    else:
        wallet = None
    with DeliveryJournal(store).locked() as ledger:
        assert not ledger.reconcile([after],slots,wallet)
        assert ledger.pending["record_id"] == key


def test_reconciled_submission_retains_prior_quota_until_clean_end(tmp_path):
    store = PersistentDataService(tmp_path)
    key = new_round(store)
    with DeliveryJournal(store).locked() as ledger:
        assert ledger.reconcile([{**ITEM,"owned":120}],AFTER,COINS+24381)
        assert ledger.pending is None and ledger.remaining(99) == 1
        assert ledger.summary()["last_resolution"]["record_id"] == key
    # Simulate another crash after confirmation, before finishing the visit.
    with DeliveryJournal(store).locked() as fresh:
        assert fresh.visit["completed"] == [["牛仔布",60]] and fresh.remaining(99) == 1
        fresh.reserve({**ITEM,"product":"棉花枕头"},AFTER,COINS+24381,99)
        assert fresh.remaining(99) == 0
        fresh.confirm("inventory_changed")
        fresh.close_visit()
    with DeliveryJournal(store).locked() as next_visit:
        assert next_visit.remaining(3) == 3 and not next_visit.visit


@pytest.mark.parametrize("outcome",["delivered","not_delivered"])
def test_player_resolution_requires_exact_still_pending_id_and_does_not_send(tmp_path,outcome):
    store = PersistentDataService(tmp_path)
    key = new_round(store)
    wrong = resonance_pc_resolve_reforming_delivery("0"*32,outcome,store)
    assert not wrong["success"]
    result = resonance_pc_resolve_reforming_delivery(key,outcome,store)
    assert result["success"] and result["status"] == "resolved"
    assert resonance_pc_resolve_reforming_delivery(key,outcome,store)["status"] == "already_resolved"
    new_key = new_round(store)
    assert new_key != key
    assert not resonance_pc_resolve_reforming_delivery(key,outcome,store)["success"]
    with DeliveryJournal(store).locked() as fresh:
        assert fresh.pending["record_id"] == new_key


def test_restarted_runner_only_reads_and_displays_pending_until_reconciliation(tmp_path,monkeypatch):
    store = PersistentDataService(tmp_path)
    key = new_round(store,limit=1)
    for allowed,limit in ((["牛仔布"],1),([],0),(["牛仔布"],99)):
        fresh = DeliveryJournal(store)
        runtime = OrderRuntime(None,None,fresh)
        scans = []
        def readonly(targets,reserves,maximum):
            scans.append((targets,maximum))
            runtime.output["orders"].append(deepcopy(ITEM))
        monkeypatch.setattr(runtime,"enter",lambda mode:None)
        monkeypatch.setattr(runtime,"frame",lambda:"unchanged")
        monkeypatch.setattr(runtime,"_scan_normal",readonly)
        monkeypatch.setattr(ui,"page",lambda frame:"normal")
        monkeypatch.setattr(ui,"sidebar",lambda *a:[{"name":n} for n in BEFORE])
        monkeypatch.setattr(ui,"unrecognized_normal_cards",lambda *a:False)
        monkeypatch.setattr(ui,"order_wallet",lambda *a:COINS)
        with fresh.locked():
            runtime.normal(allowed,{},limit)
            assert scans == [([],0)]
            assert runtime.output["orders"] == [ITEM] and runtime.output["attempted"] == []
            assert fresh.summary()["pending"]["record_id"] == key
            assert fresh.summary()["budget_used"] == 1


def test_write_failure_stops_before_click(tmp_path,monkeypatch):
    store = PersistentDataService(tmp_path)
    ledger = DeliveryJournal(store)
    rt = OrderRuntime(None,None,ledger)
    monkeypatch.setattr(rt,"enter",lambda *args:None)
    monkeypatch.setattr(rt,"frame",lambda:None)
    monkeypatch.setattr(rt,"choose",lambda *args:ITEM)
    monkeypatch.setattr(ui,"sidebar",lambda *args:[{"name":"牛仔布","point":(1150,100)}])
    monkeypatch.setattr(ui,"normal",lambda *args:ITEM)
    monkeypatch.setattr(ui,"click_target",lambda *args:(950,625))
    monkeypatch.setattr(ui,"unrecognized_normal_cards",lambda *args:False)
    monkeypatch.setattr(ui,"order_wallet",lambda *args:COINS)
    monkeypatch.setattr(store,"set",lambda *args:(_ for _ in ()).throw(OSError("disk full")))
    monkeypatch.setattr(rt,"click",lambda *args:pytest.fail("A failed intent write must prevent game input"))
    with ledger.locked(),pytest.raises(OSError,match="disk full"):
        rt.normal(["牛仔布"],{},1)


def test_crash_at_real_runtime_click_boundary_never_issues_a_second_click(tmp_path,monkeypatch):
    store = PersistentDataService(tmp_path)
    sent = []
    monkeypatch.setattr(ui,"page",lambda frame:"normal")
    monkeypatch.setattr(ui,"sidebar",lambda *args:[{"name":"牛仔布","point":(1150,100)}])
    monkeypatch.setattr(ui,"normal",lambda *args:ITEM)
    monkeypatch.setattr(ui,"click_target",lambda *args:(950,625))
    monkeypatch.setattr(ui,"unrecognized_normal_cards",lambda *args:False)
    monkeypatch.setattr(ui,"order_wallet",lambda *args:COINS)
    for launch in range(3):
        ledger = DeliveryJournal(PersistentDataService(tmp_path))
        rt = OrderRuntime(None,None,ledger)
        monkeypatch.setattr(rt,"enter",lambda *args:None)
        monkeypatch.setattr(rt,"frame",lambda:None)
        monkeypatch.setattr(rt,"choose",lambda *args:ITEM)
        monkeypatch.setattr(rt,"list_end",lambda *args:True)
        def click(point,label):
            assert label == "deliver_normal"
            disk = store.read("prison-normal-order-delivery.json")
            assert disk["visit"]["pending"]["before"] == ITEM and disk["visit"]["spent"] == 1
            sent.append(disk["visit"]["pending"]["record_id"])
            raise SystemExit("lost runner after sending")
        monkeypatch.setattr(rt,"click",click)
        with ledger.locked():
            if launch == 0:
                with pytest.raises(SystemExit):
                    rt.normal(["牛仔布"],{},1)
            else:
                rt.normal(["牛仔布"],{},1)
                assert rt.output["orders"] == [ITEM]
                assert ledger.pending["record_id"] == sent[0]
    assert len(sent) == 1


def test_operator_cannot_clear_another_live_process_intent(tmp_path):
    store = PersistentDataService(tmp_path)
    key = new_round(store)
    with DeliveryJournal(store).locked() as writer:
        result = resonance_pc_resolve_reforming_delivery(key,"delivered",store)
        assert not result["success"] and result["status"] == "normal_delivery_journal_busy"
        assert writer.pending["record_id"] == key
