"""Identify an interrupted job without treating an unknown event as consent to punish."""
from __future__ import annotations

from .catalog import load_catalog
from .model import action, lookup, number, positive
from .observation import Pause

EVENT = "UI/Prison/Main/PrisonerEvent/PrisonerEvent"
OPERATIONS = {"medical", "resolve_event"}


def _positions(s):
    for workshop in s.get("workshops") or ():
        for row in workshop.get("slots") or ():
            if all(positive(k) for k in (workshop.get("index"), row.get("row"), row.get("column"))):
                yield (workshop["index"], 3 * (row["column"] - 1) + row["row"]), row


def _patients(s, people, positions):
    clinic = lookup(s.get("rooms"), 87500015, {})
    tier = lookup(load_catalog()["rooms"]["87500015"]["levels"], clinic.get("level"), {})
    beds = number(tier.get("beds"))
    used = number(s.get("medical_used"), None)
    if (used is None or used >= beds or s.get("medical_waiting") != 0
            or number(clinic.get("finish_at")) > s["now"]):
        return None
    sick = {uid for uid, p in people.items() if p.get("needs_clinic") and p.get("state") == "sick"
            and not p.get("in_clinic") and number(p.get("leave_at")) > s["now"]}
    if not sick:
        return None
    working = {str(row.get("uid")): (room, row) for (room, _), row in positions.items() if row.get("uid")}
    raw = {str(uid) for r in (s.get("rooms") or {}).values()
           for uid in (r.get("worker_ids") or ())}
    dorm = s.get("sick_residents") or ()
    if (dorm and set(dorm) <= sick and not set(dorm).intersection(raw | set(working))
            and len(dorm) == len(set(dorm)) <= beds - used and s.get("dormitories")):
        return action("medical", source="dorm", room=s["dormitories"][0]["index"], uids=sorted(dorm))
    # Both UI buttons affect ALL matching residents in the respective group.
    # Never allow a hospital visit to prematurely settle a running batch.
    target = sorted(sick.intersection(working))
    if (target and len(target) <= beds - used and not raw.intersection(target)
            and all(working[uid][1].get("state") == "idle" and not working[uid][1].get("recipe_id")
                    and not working[uid][1].get("collectable") for uid in target)):
        return action("medical", source="workshop", room=working[target[0]][0], uids=target)
    return None


def _event(s, positions, people):
    for (room, pos), slot in sorted(positions.items()):
        if not slot.get("event"):
            continue
        config = lookup(load_catalog()["events"], slot.get("event_id"), {})
        if not config or config.get("eventType") != "Stop":
            continue
        # A solo event can leave the clock running (e.g. 37) but still
        # prevent collection. Require the explicit single-person UI marker.
        if slot.get("single_event") is True:
            uid = str(slot.get("uid") or "")
            person = people.get(uid, {})
            if (slot.get("partner") is None and config.get("isPunish") is False and config.get("healthNum") == 0
                    and positive(config.get("prisonerId")) and person.get("personality") == config["prisonerId"]
                    and person.get("state") == "working" and not person.get("needs_clinic")
                    and number(person.get("leave_at")) > s["now"] and slot.get("state") == "event"
                    and slot.get("recipe_id") and not slot.get("ill") and not slot.get("collectable")):
                return action("resolve_event", workshop=room, row=slot["row"], column=slot["column"],
                              uid=uid, single_event=True, event_id=slot["event_id"])
            continue
        if not positive(slot.get("partner")):
            continue
        other = positions.get((room, slot["partner"]), {})
        if (not config.get("stopProduce")
                or any(config.get(k + "IsPunish") is not False or config.get(k + "HealthNum") != 0
                       for k in ("first", "second"))):
            continue
        first, second = str(slot.get("uid") or ""), str(other.get("uid") or "")
        if (not first or not second or first == second or slot["partner"] == pos
                or other.get("partner") != pos or other.get("event_id") != slot["event_id"]
                or not other.get("event")):
            continue
        if any(people.get(uid, {}).get("state") != "working" or r.get("ill") or r.get("collectable")
               or not r.get("recipe_id") or number(people[uid].get("leave_at")) <= s["now"]
               for uid, r in ((first, slot), (second, other))):
            continue
        pair = sorted(number(people[uid].get("personality")) for uid in (first, second))
        if pair != sorted((config["firstPrisonerId"], config["secondPrisonerId"])):
            continue
        return action("resolve_event", workshop=room, row=slot["row"], column=slot["column"],
                      uid=first, partner_uid=second, partner=slot["partner"], event_id=slot["event_id"])


def response(s):
    people = {str(r["uid"]): r for r in s.get("people") or () if r.get("uid")}
    positions = dict(_positions(s))
    if "medical" in s["capabilities"]:
        move = _patients(s, people, positions)
        if move:
            return move, "医务室有空床，送医名单不涉及在产工位"
    if "resolve_event" in s["capabilities"]:
        move = _event(s, positions, people)
        if move:
            if move.get("single_event"):
                return move, "处理已核实的单人事件，避免完工后无法收货"
            return move, "核对双方身份，处理无惩罚、无健康扣减的停工事件"
    messages = []
    for (room, pos), r in positions.items():
        if r.get("event") or r.get("ill"):
            messages.append(f"{room} 号车间第 {pos} 工位{'有事件待核实' if r.get('event') else '需要核实病休和在产结算'}")
    if not messages and any(p.get("needs_clinic") for p in people.values()):
        messages.append("有病休人员，暂未核实安全送医条件")
    return None, "，".join(messages[:3])


def confirmed(move, before, after):
    """The exact people or paused pair must have changed, with no extra debit."""
    if any(before.get(key) != after.get(key) for key in ("balance", "prepaid", "population", "stock", "xp", "level")):
        return False
    old, new = ({str(p["uid"]): p for p in s["people"]} for s in (before, after))
    if old.keys() != new.keys():
        return False
    if move["operation"] == "medical":
        target = set(move["uids"])
        now = {uid for uid in new if new[uid].get("in_clinic") and not old[uid].get("in_clinic")}
        return (target == now and len(target) == len(move["uids"]) > 0 and after.get("medical_waiting") == 0
                and after["medical_used"] - before["medical_used"] == len(target)
                and all(old[uid].get("needs_clinic") and not new[uid].get("needs_clinic") for uid in target))
    cells, final = dict(_positions(before)), dict(_positions(after))
    pos = 3 * (move["column"] - 1) + move["row"]
    targets = [(pos, move["uid"])]
    if move.get("single_event") is True:
        if (move.get("partner") is not None or move.get("partner_uid") is not None
                or cells.get((move["workshop"], pos), {}).get("single_event") is not True):
            return False
    else:
        targets.append((move["partner"], move["partner_uid"]))
    for index, uid in targets:
        if uid not in old or number(new[uid].get("health")) < number(old[uid].get("health")):
            return False
        key = (move["workshop"], index)
        a, b = cells.get(key, {}), final.get(key, {})
        if (not a.get("event") or a.get("event_id") != move["event_id"] or b.get("event")
                or b.get("state") not in ("ready", "running") or new[uid].get("state") != "working"
                or a.get("uid") != uid or b.get("uid") != uid or a.get("recipe_id") != b.get("recipe_id")
                or a.get("count") != b.get("count") or a.get("start_ts") != b.get("start_ts")):
            return False
    return True


async def preview(ui, move):
    from .areas import DORM
    if move["operation"] == "medical":
        if move["source"] == "dorm":
            await ui.navigate(await ui.overview(), "dormitory", room=move["room"])
            await ui.wait(DORM, test=lambda p: p.get("dormitory") == move["room"])
        else:
            await ui.workshop(move["room"])
        return {k: move[k] for k in ("room", "source", "uids")}
    params = {k: move[k] for k in ("workshop", "row", "column", "uid", "event_id")}
    if move.get("single_event") is True:
        params["single_event"] = True
    else:
        params.update(partner_uid=move["partner_uid"], partner=move["partner"])
    await ui.navigate(await ui.workshop(move["workshop"]), "view_incident", **params)
    row = await ui.wait(EVENT)
    if (row.get("event_id") != move["event_id"] or row.get("event_workshop") != move["workshop"]
            or row.get("event_position") != 3 * (move["column"] - 1) + move["row"]):
        raise Pause("停工事件与原计划不符，未进行处置。")
    return params
