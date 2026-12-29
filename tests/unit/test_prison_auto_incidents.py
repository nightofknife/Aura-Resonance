"""Only unambiguous non-punitive incidents and idle patients may be submitted."""
from copy import deepcopy

import pytest

from plans.resonance_pc.src.services.prison import incidents
from plans.resonance_pc.src.services.prison.catalog import load_catalog
from plans.resonance_pc.src.services.prison.recovery import recover_receipt

NOW = 1798551805


def base():
    return {
        "now": NOW, "version": load_catalog()["version"], "account_key": "test-character",
        "coins": 100000, "level": 20, "xp": 33, "fatigue": 50, "balance": 1999000, "population": 2,
        "slots": [], "rooms": {"87500015": {"level": 2}}, "medical_used": 0, "medical_waiting": 0,
        "dormitories": [{"index": 1}], "sick_residents": ["bob"], "stock": {"train": {}, "product": {}},
        "people": [{"uid": "ann", "state": "idle", "leave_at": NOW + 86400},
                   {"uid": "bob", "state": "sick", "needs_clinic": True, "leave_at": NOW + 86400}],
        "capabilities": ["medical", "resolve_event"],
    }


def test_medical_checks_full_group_and_waiting_list():
    s = base()
    move, _ = incidents.response(s)
    assert move["source"] == "dorm" and move["uids"] == ["bob"]
    for changes in (dict(medical_used=10), dict(medical_waiting=1), dict(medical_used=None),
                    dict(sick_residents=["bob", "ann"]), dict(rooms={}), dict(sick_residents=[])):
        assert not incidents.response(dict(s, **changes))[0]
    s["sick_residents"] = []
    s["workshops"] = [{"index": 2, "slots": [{"column": 1, "row": 1, "uid": "bob", "state": "idle"}]}]
    assert incidents.response(s)[0]["source"] == "workshop"
    s["workshops"][0]["slots"][0].update(recipe_id=84900040, state="running", ill=True)
    move, message = incidents.response(s)
    assert move is None and "病休" in message


def test_medical_needs_specific_hospital_admission_and_unchanged_funds():
    s = base()
    move, _ = incidents.response(s)
    p = {"state": "possibly_sent", "action": move, "before": s}
    after = deepcopy(s)
    after.update(now=NOW + 1, medical_used=1, sick_residents=[])
    assert not recover_receipt(p, after)
    after["people"][1].update(in_clinic=True, needs_clinic=False)
    assert recover_receipt(p, after)
    for changes in (dict(medical_waiting=1), dict(population=1), dict(balance=1988000), dict(coins=100001)):
        assert not recover_receipt(p, dict(after, **changes))


def pair_event():
    s = base()
    s.update(sick_residents=[], workshops=[{"index": 1, "slots": []}])
    for n, person in enumerate(s["people"], start=1):
        person.update(state="working", needs_clinic=False, personality=12601140, in_clinic=False)
        s["workshops"][0]["slots"].append(
            {"row": n, "column": 1, "uid": person["uid"], "state": "event", "recipe_id": 84900040,
             "event": True, "event_id": 15, "partner": 3 - n})
    return s


@pytest.mark.parametrize("mutation", ["unknown", "penalty", "person", "other", "ill", "output"])
def test_no_blanket_event_resolution(mutation):
    s = pair_event()
    first, second = s["workshops"][0]["slots"]
    if mutation == "unknown":
        first["event_id"] = 999
    elif mutation == "penalty":
        first["event_id"] = second["event_id"] = 1
    elif mutation == "person":
        s["people"][0]["personality"] += 1
    elif mutation == "other":
        first["partner"] = 8
    elif mutation == "ill":
        second["ill"] = True
    else:
        second["collectable"] = 1
    move, reason = incidents.response(s)
    assert not move and "事件" in reason


def test_no_early_settlement_or_dropped_job_on_pair_resolution():
    s = pair_event()
    move, _ = incidents.response(s)
    assert move["operation"] == "resolve_event" and move["event_id"] == 15
    pending = {"state": "possibly_sent", "before": s, "action": move}
    after = deepcopy(s)
    after["now"] += 5
    for slot in after["workshops"][0]["slots"]:
        slot.update(event=False, state="running")
    assert recover_receipt(pending, after)
    after["workshops"][0]["slots"][0]["uid"] = ""
    assert not recover_receipt(pending, after)


@pytest.mark.parametrize("event_id", [37, 38])
def test_non_punitive_single_event_before_collection(event_id):
    s = pair_event()
    cfg = load_catalog()["events"][str(event_id)]
    s["people"][0].update(personality=cfg["prisonerId"], health=100)
    slot = s["workshops"][0]["slots"][0]
    slot.pop("partner")
    slot.update(event_id=event_id, single_event=True, count=2, start_ts=NOW - 600)
    s["workshops"][0]["slots"] = [slot]
    move, message = incidents.response(s)
    assert move["operation"] == "resolve_event" and move["single_event"] and "单人事件" in message
    assert "partner" not in move and not any(move["cost"].values())
    proof = {"state": "possibly_sent", "before": s, "action": move}
    after = deepcopy(s)
    after["now"] += 2
    out = after["workshops"][0]["slots"][0]
    out.update(state="running", event=False)
    assert recover_receipt(proof, after)
    out.update(state="ready", collectable=8)
    assert recover_receipt(proof, after)
    for k, value in (("uid", "bob"), ("event", True), ("count", 4), ("start_ts", NOW + 2), ("state", "idle")):
        mutated = deepcopy(after)
        mutated["workshops"][0]["slots"][0][k] = value
        assert recover_receipt(proof, mutated) is None
    after["people"][0]["health"] -= 1
    assert recover_receipt(proof, after) is None
    for k, value in (("event_id", 39), ("single_event", False), ("partner", 2), ("ill", True)):
        mutated = deepcopy(s)
        mutated["workshops"][0]["slots"][0][k] = value
        assert not incidents.response(mutated)[0]
    s["people"][0]["personality"] += 1
    assert not incidents.response(s)[0]
