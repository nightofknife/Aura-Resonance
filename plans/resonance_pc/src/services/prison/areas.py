"""Area expansion and additional room contracts, separate from warehouse capacity."""
from __future__ import annotations

from .model import action, number, positive
from .observation import Pause

DORM = "UI/Prison/Main/PrisonAccomodation/PrisonAccomodation"
WORK_PROMPT = "UI/Prison/Manage/PrisonSpaceUnlockPrompt"
LIVING_PROMPT = "UI/Prison/Main/PrisonAccomodation/PrisonRoomUnlockPrompt"
WORK_CONTRACT = "UI/Prison/Contract/PrisonWorkshopContract"
LIVING_CONTRACT = "UI/Prison/Contract/PrisonAccommodationContract"
PROMPTS = {WORK_PROMPT, LIVING_PROMPT, WORK_CONTRACT, LIVING_CONTRACT}
QUEST_OPS = {"work_area": "work_area", "living_area": "living_area",
             "workshop": "new_workshop", "dormitory": "new_dormitory"}
CONTRACTS = {"new_workshop", "new_dormitory"}
OPERATIONS = set(QUEST_OPS.values())
SUCCESS = {"work_area": "UIOpenWorkshopSuccess", "living_area": "UIOpenRoomSuccess",
           "new_workshop": "UIPrisonWorkshopOpenSuccess", "new_dormitory": "UIPrisonDormOpenSuccess"}


def layout(s, work):
    """Map actual unlocked cells. A partially loaded grid never creates a vacancy."""
    rooms = {}
    for row in s.get("workshops" if work else "dormitories") or ():
        index = row.get("index")
        if not positive(index) or index > 6 or index in rooms:
            return {}
        if work:
            slots = row.get("slots") or ()
            count, extra = divmod(len(slots), 3)
            positions = {(p.get("column"), p.get("row")) for p in slots}
            if extra or positions != {(c, r) for c in range(1, count + 1) for r in range(1, 4)}:
                return {}
            cells = set(range(1, count + 1))
        else:
            cells = set(row.get("areas") or ())
            if any(not positive(n) or n > 6 for n in cells) or len(cells) != row.get("unlocked"):
                return {}
        if not 1 <= len(cells) <= 6:
            return {}
        rooms[index] = cells
    return rooms if set(rooms) == set(range(1, len(rooms) + 1)) else {}


def expansion(ctx, quest, tracker):
    """One verified increment at a time. A room includes its first two areas."""
    op = QUEST_OPS[quest["operation"]]
    if op not in ctx.capabilities or not ctx.leveling:
        return None
    work = op in ("work_area", "new_workshop")
    rooms = layout(ctx.s, work)
    rules = ctx.catalog["rules"]
    level = ctx.catalog["levels"][str(ctx.level)]
    power = rules["work_power" if work else "living_power"]
    if not rooms:
        return None
    if op in CONTRACTS:
        index = len(rooms) + 1
        if index != quest["target"] or index > level["workshops"]:
            return None
        initial = rules["workshop_areas" if work else "dormitory_areas"]
        return action(op, room=index, target_level=index, added_areas=initial, power=power * initial,
                      reward={"xp": rules["room_xp"]}, cost={"coins": rules["workshop_cost"]})
    progress = number(tracker.get("progress"), None)
    if progress is None or progress >= quest["num"] or sum(map(len, rooms.values())) >= level["areas"]:
        return None
    # Prefer an unoccupied workshop to avoid touching an active production line.
    occupied = {w["index"] for w in ctx.s.get("workshops") or ()
                if any(r.get("state") in ("running", "ready", "event") for r in w.get("slots") or ())}
    for index in sorted(rooms, key=lambda i: (work and i in occupied, i)):
        if len(rooms[index]) == 6 or index > level["workshops"]:
            continue
        area = min(set(range(1, 7)) - rooms[index])
        if work and (index - 1) * 6 + area > level["areas"]:
            continue
        return action(op, room=index, area=area, target_level=quest["target"], added_areas=1,
                      progress=progress, completes_quest=progress + 1 >= quest["num"], power=power,
                      reward={"xp": rules["area_xp"]}, cost={"coins": rules["area_cost"]})
    return None


def changed(move, before, after):
    work = move["operation"] in ("work_area", "new_workshop")
    old, new = layout(before, work), layout(after, work)
    if not old or not new or after["power_used"] - before["power_used"] != move["power"]:
        return False
    room = move["room"]
    if move["operation"] in CONTRACTS:
        if room != len(old) + 1 or room in old:
            return False
        old[room] = set(range(1, move["added_areas"] + 1))
    else:
        if room not in old or move["area"] in old[room]:
            return False
        old[room].add(move["area"])
    if not work and after["beds"] - before["beds"] != 6 * move["added_areas"]:
        return False
    return old == new


async def preview(ui, move):
    from .controls import EDIT, OVERVIEW, check_price

    op, room = move["operation"], move["room"]
    params = {"room": room}
    row = await ui.panel()
    if op == "work_area":
        if row["panel"] != EDIT or row.get("edit_workshop") != room:
            await ui.navigate(await ui.workshop(room), "open_work_edit", workshop=room)
        row = await ui.wait(EDIT, test=lambda p: p.get("edit_workshop") == room)
        if row.get("edit_dirty") is not False or row.get("next_work_area") != move["area"]:
            raise Pause("车间尚有人工调整或可扩建的工作区已改变。")
        params["area"] = move["area"]
    elif op == "living_area":
        if row["panel"] != DORM or row.get("dormitory") != room:
            await ui.navigate(await ui.overview(), "dormitory", room=room)
        row = await ui.wait(DORM, test=lambda p: p.get("dormitory") == room)
        params["area"] = move["area"]
    else:
        row = await ui.overview()
    await ui.navigate(row, "preview_" + op, **params)
    row = await ui.wait(EDIT, DORM, OVERVIEW, *PROMPTS, test=lambda p: p.get("area_prompt") == op)
    if (row.get("area_room") != room or (op not in CONTRACTS and row.get("area_target") != move["area"])
            or row.get("area_power") != move["power"] or len(row.get("area_reward", [])) != 1
            or row["area_reward"][0].get("id") != 11400114 or row["area_reward"][0].get("num") != move["reward"]["xp"]):
        raise Pause("扩建目标、用电或经验与游戏预览不一致。")
    return {**params, **check_price(row.get("area_prices"), move["cost"]),
            "xp": move["reward"]["xp"], "power": move["power"]}


async def finish(ui, move):
    """Work areas show XP before the unlock sheet, other rooms after it."""
    import asyncio
    import time

    expected = SUCCESS[move["operation"]]
    end = time.monotonic() + 9
    closed = False
    while time.monotonic() < end:
        row = await ui.panel()
        if row.get("reward_visible"):
            await ui.settle()
        elif row.get("area_success") == expected and not closed:
            await ui.navigate(row, "dismiss_area_success", success_page=expected)
            closed = True
        elif closed and not row.get("area_success") and not row.get("area_prompt"):
            await asyncio.sleep(0.5)
            await ui.settle()
            return
        else:
            await asyncio.sleep(0.18)
    raise Pause("床位或工位已核实，扩建完成页尚未关闭。")
