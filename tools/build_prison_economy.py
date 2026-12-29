"""Compile the PC prison economy from local, read-only client configuration.

Run from the repository root with --check after patching the client. Nothing
from the live game, user profile, or research cache is needed or included.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
META = ROOT / "plans/resonance_pc/data/meta"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.build_prison_product_costs import estimate_costs, normalize_fields
from plans.resonance_pc.src.services.prison.catalog import validate_catalog

COIN, XP, TICKET, FATIGUE, NO_ID = 11400001, 11400114, 11400119, 11400039, 4294967295


def _index(rows):
    by_id = {row["id"]: row for row in rows}
    if len(by_id) != len(rows):
        raise ValueError("Duplicate native record id")
    return by_id


def _amounts(rows):
    return {str(key): row["num"] for key, row in _index(rows).items()}


def _reward(rows):
    amounts = _amounts(rows)
    result = {k: amounts.pop(str(i), 0) for k, i in (("coins", COIN), ("tickets", TICKET), ("xp", XP))}
    if amounts:
        result["items"] = amounts
    return result


def _cost(rows):
    paid = _amounts(rows)
    result = {"coins": paid.pop(str(COIN), 0), "tickets": paid.pop(str(TICKET), 0)}
    if paid:
        result["materials"] = paid
    return result


def _target(text, room_ids):
    """Use the displayed goal: capacity quests store purchased slots in num."""
    numbers = list(map(int, re.findall(r"\d+", text)))
    label = re.search("【(.+?)】", text)
    name = label.group(1) if label else ""
    target = {"target": numbers[-1]}
    if text.startswith(("将", "拥有", "建造")) and name in room_ids:
        target.update(operation="upgrade", room_id=room_ids[name])
    elif name == "缝纫工具原料车间":
        target.update(operation="maintain_raw", room_id=room_ids[name])
    elif "的容量达到" in text:
        target.update(operation="expand", kind={"原料仓库": "raw", "成品仓库": "product"}[name])
    elif name == "缝纫机":
        target.update(operation="upgrade_machine", machines=numbers[0])
    else:
        for pattern, operation in (
            ("个订单", "deliver"), ("原料采购", "procurement_start"), ("逮捕", "capture"),
            ("办理入住", "admit"), ("生产车间】生产", "schedule"), ("原料车间】生产", "maintain_raw"),
            ("转运车队", "fleet"), ("生活区域", "living_area"), ("工作区域", "work_area"),
            ("整顿宿舍", "dormitory"), ("生产车间", "workshop"),
        ):
            if pattern in text:
                target.update(operation=operation)
                break
        else:
            raise ValueError(f"Unknown quest condition {text}")
    return target


def _rooms(types, config):
    rooms, unlocks, raw_rooms, machine_gates, aliases = {}, {}, {}, {}, {}
    for rid, room in types.items():
        if len(room["roomList"]) <= 1:
            continue
        name = room["roomName"]
        aliases[name] = aliases[name.replace("原料车间", "车间")] = rid
        levels = {}
        for slot in room["roomList"]:
            row = config[slot["config"]]
            level = row["roomLevel"]
            gate = "research" if row["mod"] == "原料车间" else "level"
            for formula in row.get("unlockFormulaList", []):
                unlocks.setdefault(formula["id"], level)
            for machine in row.get("unlockMachineList", []):
                machine_gates.setdefault(machine["id"], level)
            for formula in row.get("formulaList", []):
                raw_rooms[formula["id"]] = rid
            entry = {
                "config_id": row["id"], "gate": gate, "required_level": slot["level"],
                **_cost(row["lvUpCost"]), "duration_seconds": row.get("upgradeTime", 0),
                "power": row.get("occupyPower", 0), "power_limit": row.get("prisonPower", 0),
            }
            for src, field in (
                ("prisonerNum", "workers"), ("prisonerBackupNum", "backups"), ("bedNum", "beds"),
                ("extraOutput", "extra_rate"), ("fleetLimited", "fleets"), ("routeLimited", "routes"),
                ("transitTime", "seconds_per_100km"), ("roomSafety", "safety"), ("roomHygiene", "hygiene"),
                ("roomStability", "stability"), ("roomObedience", "obedience"),
            ):
                if src in row:
                    entry[field] = row[src]
            if row.get("transitGoodsCostList"):
                entry["goods_per_100km"] = _cost(row["transitGoodsCostList"])["coins"]
                entry["crew_per_100km"] = _cost(row["transitPrisonerCostList"])["coins"]
            levels[str(level)] = entry
        rooms[str(rid)] = {"name": name, "levels": levels}
    return rooms, unlocks, raw_rooms, machine_gates, aliases


def _machines(furniture, machine_gates):
    machines = {}
    for kind, first in (("prison", 81300373), ("train", 81300331)):
        current, cost, levels = first, [], {}
        while current in furniture:
            row = furniture[current]
            key = str(row["Level"])
            if key in levels:
                raise ValueError(f"HomeFurniture {current}: duplicate level or upgrade cycle")
            levels[key] = {"id": current, "research_level": machine_gates.get(current),
                           **_cost(cost), "extra_rate": row.get("PrisonExtraOutputProbability", 0)}
            current, cost = row["upgrade"], row["upgradeCostList"]
        machines[kind] = levels
    return machines


def compile_catalog(records, names):
    p = records("Prison")[86800014]
    building = records("Building")[p["orderBuildingId"]]
    pools = records("List")
    odds = {r["id"]: r["weight"] for r in pools[building["orderPrison"]]["prisonerOrderList"]}
    rooms, research, raw_rooms, machine_gates, aliases = _rooms(records("PrisonRoomType"), records("PrisonRoom"))
    machines = _machines(records("HomeFurniture"), machine_gates)
    levels, total = {}, 0
    for row in p["lvList"]:
        xp = int(row["exp"])
        if xp != row["exp"]:
            raise ValueError(f"Prison level {row['level']}: fractional XP")
        levels[str(row["level"])] = {
            "threshold": total, "xp": xp, "orders": row["refreshNum"], "workshops": row["workshopNum"],
            "areas": row["SpaceNum"], "beds": row["prisonerNum"], "raw": row["materialWare"],
            "product": row["commodityWare"], "machine_id": row["machineId"],
            "procurement_pool": row["PrisonProcurementList"], "reward_id": row["reward"],
            "reward": _reward(pools[row["reward"]]["rewardList"]),
        }
        total += xp
    quest_data = records("Quest")
    quests = {}
    for ref in p["taskAllList"]:
        q = quest_data[ref["id"]]
        quests[str(q["id"])] = {
            "name": q["describeNew"], "required_level": q["startPrisonLevel"], "num": q["num"],
            "next": [r["id"] for r in q["nextQuest"]], **_reward(q["rewardsList"]),
            **_target(q["describeNew"], aliases),
        }
    orders, weekly, procurement = {}, {}, {}
    for rid, row in records("PrisonProcurement").items():
        if row["mod"] == "交货订单":
            req, = row["requireItemList"]
            orders[str(rid)] = {
                "goods_id": req["id"], "required": req["num"], "level": row["levelLimited"],
                "recipe_id": row.get("requireProduction"), "weight": odds.get(rid), **_reward(row["rewardsList"]),
            }
        elif row["mod"] == "每周订单":
            req, = row["weekRequireItemList"]
            weekly[str(rid)] = {
                "goods_id": req["id"], "batch": req["perNum"], "total": req["totalNum"],
                "recommended_level": row["recommendedLevel"], "recipe_id": row["weekRequireProduction"],
                **_reward(row["weekPerRewardsList"]), "tail": _reward(row["weekTotalRewardsList"]),
            }
        elif row["mod"] == "默认":
            procurement[str(rid)] = {
                "goods_id": row["target"], "quantity": row["targetNum"], "inputs": _amounts(row["costList"]),
                "duration_seconds": row["costTime"], "xp_field": _reward(row["expGet"])["xp"],
            }
        else:
            raise ValueError(f"Unknown PrisonProcurement {rid} category {row['mod']}")
    items = records("Item")
    commodities = records("Commodity")
    books = {}
    for ref in records("Store")[40300063]["shopList"]:
        row = commodities[ref["id"]]
        item, = row["commodityItemList"]
        books[item["id"]] = {
            "commodity_id": row["id"], "research_level": row["prisonGradeCondition"],
            **_cost([{"id": x["moneyID"], "num": x["moneyNum"]} for x in row["moneyList"]]),
        }

    def blueprint(recipe):
        book = recipe["unlock"]
        if book == NO_ID:
            return {"basic": True}
        return {"item_id": book, **books.get(book, {}),
                "sources": [s["DisplayName"] for s in items.get(book, {}).get("Getway", [])]}

    production = records("Production")
    formulas = records("Formula")
    native_goods = records("HomeGoods")
    prison = [r for r in production.values() if r["mod"] == "监狱配方" and not r["isInformalData"]]
    direct, _ = estimate_costs(prison, native_goods, names)
    runtime_ids = {row["native_goods_id"]: key for key, row in direct.items()}
    recipes, train = {}, {}
    for row in prison:
        rid = row["id"]
        costs = _amounts(row["costList"])
        minutes = row["perTime"]
        periods = [x["count"] for x in row["programmeList"]]
        recipes[str(rid)] = {
            "goods_id": row["product"], "name": row["name"], "type_id": row["formulaType"],
            "kind": "raw" if rid in research else "product", "room_id": raw_rooms.get(rid),
            "research_level": research.get(rid), "power": row["electricityOccupation"],
            "quantity": row["perNum"], "period_seconds": minutes * 60, "cycles": periods,
            "coins": costs.pop(str(COIN), 0), "inputs": costs, "blueprint": blueprint(row),
        }
    for rid, recipe in production.items():
        if not recipe["idCN"].startswith("车载缝纫机/"):
            continue
        for tier, ref in enumerate(recipe["condition"], 1):
            f = formulas[ref["id"]]
            draw, = f["draw"]
            fatigue, = f["composeCondition"]
            if fatigue["id"] != FATIGUE or f["drawingItem"] != rid:
                raise ValueError(f"Formula {f['id']}: invalid production or fatigue link")
            train[str(f["id"])] = {
                "recipe_id": rid, "goods_id": draw["id"], "tier": tier, "drawing_level": f["drawingLevel"],
                "unlock": f["unlock"], "conflict": not tier == f["drawingLevel"] == f["unlock"],
                "minimum": draw["numMin"], "maximum": draw["numMax"], "added": f.get("added", []),
                "inputs": _amounts(f["drawForm"]), "fatigue": fatigue["num"], "batch_limit": f["numLimit"],
                "core": _amounts(f.get("unlockenergyCondition", [])), "blueprint": blueprint(recipe),
            }
    used = {row["goods_id"] for row in [*recipes.values(), *train.values(), *procurement.values()]}
    for row in [*recipes.values(), *train.values(), *procurement.values()]:
        used.update(map(int, row["inputs"]))
    by_name = {}
    for runtime_id, name in names.items():
        by_name.setdefault(name, []).append(runtime_id)
    goods = {}
    for gid in sorted(used):
        row = native_goods[gid]
        ids = by_name.get(row["name"], [])
        runtime_id = runtime_ids.get(gid, ids[0] if len(ids) == 1 else None)
        goods[str(gid)] = {
            "name": row["name"], "runtime_id": runtime_id, "space": row["space"], "price": row["price"],
            "raw": row.get("isDisplayInMaterialWare", False), "product": row.get("isDisplayInFinishedlWare", False),
        }
    quotations = records("HomeGoodsQuotation")
    market = {}
    for station_id, station in records("HomeStation").items():
        for ref in station.get("sellList", []):
            row = quotations[ref["id"]]
            if row["goodsId"] in used:
                market[str(row["id"])] = {
                    "goods_id": row["goodsId"], "city": station["name"], "station_id": station_id,
                    "price": row["price"], "quantity": row["num"],
                }
    people = {str(i): {"name": r["prisonerName"], "extra_rate": r["extraOutputProbability"],
                       "daily_cost": _cost(r["prisonerCost"])["coins"], "monitor": r["monitor"],
                       "rarity": r["prisonerRarity"]} for i, r in records("Prisoner").items() if r.get("prisonerCost")}
    buffs = records("HomeBuff")
    skills = {}
    for tid, tag in records("Tag").items():
        if not (tag.get("prisonerSpeciality") or tag.get("monitorJobName")):
            continue
        effect = buffs[tag["buffId"]]
        skills[str(tid)] = {
            "name": tag.get("prisonerSpeciality") or tag["monitorJobName"], "buff_id": effect["id"],
            "type_id": tag.get("formulaType"), "effect": effect["buffType"],
            "parameters": {str(v["programme"]): v["probabilityParam"] for v in effect["paramList"]},
        }
    events = {}
    for row in records("PrisonerEvent").values():
        for key in ("personalityFetterList", "haloFetterList"):
            for event in row[key]:
                # Multiple combinations share one buff. fetterNum is the
                # unique key across both lists, unlike fetterId.
                events[str(event["fetterNum"])] = {
                    name: value for name, value in event.items()
                    if name.endswith(("Id", "Type", "Num", "Punish")) or name == "stopProduce"
                }
    return {
        "schema_version": 1, "units": {"time": "seconds", "coins": "iron_alliance", "fatigue": "used"},
        "rules": {
            "prison_id": p["id"], "station_id": building["stationId"], "order_building": building["id"],
            "order_pool": building["orderPrison"], "weekly_level": p["weekOrderLevel"],
            "weekly_slots": p["weekOrderNum"], "weekly_limit": p["weekOrdercompleteNum"],
            "weekly_reward": _amounts(p["weekOrderRewardsList"]), "initial_cost": p["initialPrice"],
            "room_beds": p["roomPrisonerNum"], "per_slot": _cost(p["buyWarePrice"])["coins"],
            "deposit_limit": _cost(p["prisonCostPrice"])["coins"], "prepaid_limit": _cost(p["prestoreCost"])["coins"],
            "auto_top_up_bps": round(p["supplyBondNum"] * 10000),
            "low_deposit_bps": round(p["shortageBondNum"] * 10000),
            "workshop_cost": _cost(p["buyWorkshopPrice"])["coins"], "area_cost": _cost(p["buySpacePrice"])["coins"],
            "work_power": p["workshopSpaceOccupyPower"], "living_power": p["cellSpaceOccupyPower"],
            "area_xp": _amounts(p["buySpaceReward"])["11400114"],
            "room_xp": _amounts(p["buyWorkshopReward"])["11400114"],
            "workshop_areas": p["initialSpaceNum"], "dormitory_areas": p["initialRoomNum"],
            "dormitory_positions": [r["id"] for r in p["prisonRoomPosition"]],
            "fleet_prices": [r["num"] if r["id"] == 11400001 else None for r in p["fleetCost"]],
            "sentence_days": p["prisonerTime"], "capture_rates": p["arrestItemPrList"],
        },
        "levels": levels, "quest_roots": [r["id"] for r in p["taskInitialList"]], "quests": quests,
        "rooms": rooms, "machines": machines, "orders": orders, "weekly": weekly, "procurement": procurement,
        "goods": goods, "recipes": recipes, "train": train, "market": market, "people": people,
        "skills": skills, "events": events,
    }


def build(game_data, devtools_src):
    sys.path.insert(0, str(devtools_src.resolve()))
    from aura_resonance_devtools.full_config_export import decode_binary_config

    hashes = {}

    def records(name):
        path = game_data / "Patch/BinaryConfig" / (name + "Factory.bin")
        data = decode_binary_config(path)
        if not data["verification"]["complete_field_decode"]:
            raise ValueError(f"{path.name}: incomplete field decode")
        hashes[path.name] = sha256(path.read_bytes()).hexdigest()
        rows = [{f["name"]: normalize_fields(f["value"]) for f in r["fields"]} for r in data["records"]]
        return _index(rows)

    names_path = META / "products.json"
    names = json.loads(names_path.read_text(encoding="utf-8"))
    result = compile_catalog(records, names)
    hashes[names_path.name] = sha256(names_path.read_bytes()).hexdigest()
    version = (game_data / "Version.cfg").read_text(encoding="utf-8-sig").splitlines()[-1].strip()
    result.update(version=version, source_sha256=hashes)
    validate_catalog(result)
    return result


def verify_bridge_projection(catalog):
    """Fail a release check if the fixed bridge filters omit a new product."""
    source = ROOT / "plans/resonance_pc/bridge/host/prison_scripts.cpp"
    text = source.read_text(encoding="utf-8")
    block = re.search(r"local\s+prisonGoods\s*=\s*\{([^}]*)\}", text)
    if block is None:
        raise ValueError("Missing native prison goods projection")
    codes = re.findall(r"\[(\d+)\]\s*=\s*true", block[1])
    missing = set(catalog["goods"]) - set(codes)
    extra = set(codes) - set(catalog["goods"])
    if missing or extra or len(codes) != len(set(codes)):
        raise ValueError(f"Native prison goods mismatch: missing {sorted(missing)}, stale {sorted(extra)}")
    # The native confirmation calculates material and output capacity in pieces.
    resized = [gid for gid, row in catalog["goods"].items() if row.get("space") != 1]
    if resized:
        raise ValueError(f"Native prison slot accounting needs review for {resized}")


def serialize(catalog):
    """Keep one native record per line for reviewable source-table diffs."""
    def render(obj):
        return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    blocks = []
    for key, data in catalog.items():
        if isinstance(data, dict):
            rows = (f"    {render(i)}: {render(row)}" for i, row in sorted(data.items()))
            body = "{\n" + ",\n".join(rows) + "\n  }"
        else:
            body = render(data)
        blocks.append(f"  {render(key)}: {body}")
    return "{\n" + ",\n".join(blocks) + "\n}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game-data", type=Path, default=Path("D:/game/Resonance/雷索纳斯_Data"))
    parser.add_argument("--devtools-src", type=Path, default=ROOT.parent / "Aura_script_lsns_devtools/src")
    parser.add_argument("--output", type=Path, default=META / "prison_economy_pc.json")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    data = build(args.game_data, args.devtools_src)
    content = serialize(data)
    if args.check:
        verify_bridge_projection(data)
        old = json.loads(args.output.read_text(encoding="utf-8"))
        if old != data:
            changed = sorted(k for k in old.keys() | data.keys() if old.get(k) != data.get(k))
            raise SystemExit(f"Prison economy changed: {', '.join(changed)}")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(content, encoding="utf-8", newline="\n")
    print(data["version"], {k: len(v) for k, v in data.items() if isinstance(v, dict)})


if __name__ == "__main__":
    main()
