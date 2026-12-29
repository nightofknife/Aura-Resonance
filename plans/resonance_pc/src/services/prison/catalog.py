"""Validated, read-only client data. No game client or developer tools at runtime."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "data/meta/prison_economy_pc.json"
BASELINE = {"levels": 60, "quests": 260, "orders": 114, "weekly": 29, "procurement": 19,
            "recipes": 57, "train": 138, "rooms": 14, "people": 55, "events": 41, "skills": 6}


def _check(condition, description):
    if not condition:
        raise ValueError(f"整顿中心目录错误 · {description}")


def _positive(value):
    return type(value) is int and value > 0


def _acyclic(graph, roots, section):
    seen, visiting = set(), set()

    def visit(node):
        _check(node in graph, f"{section}.{node} 引用不存在")
        _check(node not in visiting, f"{section}.{node} 循环引用")
        if node in seen:
            return
        visiting.add(node)
        for child in graph[node]:
            visit(child)
        visiting.remove(node)
        seen.add(node)

    for node in roots:
        visit(node)
    _check(len(seen) == len(graph), f"{section} 孤立节点 {sorted(set(graph) - seen)[:5]}")


def validate_catalog(data):
    _check(data.get("schema_version") == 1 and data.get("version"), "schema_version/version")
    _check(data.get("units") == {"time": "seconds", "coins": "iron_alliance", "fatigue": "used"}, "units")
    for key, count in BASELINE.items():
        _check(isinstance(data.get(key), dict) and data[key], key)
        if data["version"] == "1.7.975":
            _check(len(data[key]) == count, f"{key} 行数 {len(data[key])} ≠ {count}")
    for name in ("Prison", "PrisonProcurement", "Production", "HomeGoods", "Quest", "Formula"):
        _check(len(data.get("source_sha256", {}).get(name + "Factory.bin", "")) == 64, f"source_sha256.{name}")
    rules = data.get("rules", {})
    for key in ("area_cost", "area_xp", "workshop_cost", "room_xp", "work_power", "living_power", "room_beds"):
        _check(_positive(rules.get(key)), f"rules.{key}")
    _check(len(set(rules.get("dormitory_positions") or [])) == 6, "rules.dormitory_positions")
    _check(rules.get("workshop_areas") == rules.get("dormitory_areas") == 2, "rules.initial_areas")
    _check(len(rules.get("fleet_prices", ())) == 5 and all(_positive(q) for q in rules["fleet_prices"]),
           "rules.fleet_prices")
    total = 0
    for level in range(1, len(data["levels"]) + 1):
        row = data["levels"].get(str(level), {})
        _check(row.get("threshold") == total and _positive(row.get("xp")), f"levels.{level}.threshold/xp")
        total += row["xp"]
    quests = data["quests"]
    _acyclic({i: list(map(str, q["next"])) for i, q in quests.items()}, map(str, data["quest_roots"]), "quests")
    for key, row in quests.items():
        _check(_positive(row.get("xp")) and row.get("operation"), f"quests.{key}.xp/operation")
        if row["operation"] == "upgrade":
            room = data["rooms"].get(str(row["room_id"]), {})
            _check(str(row["target"]) in room.get("levels", {}), f"quests.{key}.room_id/target")
    for key, room in data["rooms"].items():
        table = room["levels"]
        for n in range(1, len(table) + 1):
            row = table.get(str(n), {})
            _check(_positive(row.get("config_id")) and row.get("gate") in ("level", "research")
                   and str(row.get("required_level")) in data["levels"], f"rooms.{key}.{n}.gate")
            for field in ("power", "power_limit", "coins", "tickets", "duration_seconds"):
                _check(type(row.get(field)) is int and row[field] >= 0, f"rooms.{key}.{n}.{field}")
    for i, person in data["people"].items():
        _check(str(person["monitor"]) in data["skills"], f"people.{i}.monitor")
    runtime = set()
    for gid, good in data["goods"].items():
        identity = good.get("runtime_id")
        _check(identity is None or identity not in runtime, f"goods.{gid}.runtime_id")
        _check(good["space"] > 0 and _positive(good.get("price")), f"goods.{gid}.space/price")
        runtime.add(identity)
    outputs = {int(i): row["goods_id"] for i, row in data["recipes"].items()}
    for fid, formula in data["train"].items():
        output = outputs.setdefault(formula["recipe_id"], formula["goods_id"])
        _check(output == formula["goods_id"], f"train.{fid}.recipe_id")
    for section in ("orders", "weekly", "recipes", "procurement", "train", "market"):
        for key, row in data[section].items():
            path = f"{section}.{key}"
            _check(str(row.get("goods_id")) in data["goods"], f"{path}.goods_id")
            for gid, amount in row.get("inputs", {}).items():
                _check(gid in data["goods"] and _positive(amount), f"{path}.inputs.{gid}")
            if section in ("orders", "weekly", "procurement"):
                field = {"orders": "required", "weekly": "batch", "procurement": "quantity"}[section]
                _check(_positive(row.get(field)), f"{path}.{field}")
            if section in ("orders", "weekly"):
                _check(_positive(row.get("coins")) and _positive(row.get("xp")), f"{path}.coins/xp")
                # 岚心锦 week 86900162 references the train's Production ID.
                _check(row["recipe_id"] is None or outputs.get(row["recipe_id"]) == row["goods_id"],
                       f"{path}.recipe_id")
            if section == "weekly":
                _check(row["total"] % row["batch"] == 0 and row["total"] >= row["batch"], f"{path}.total")
            if section == "train":
                _check(0 < row["minimum"] <= row["maximum"] and row["inputs"] and _positive(row["fatigue"]),
                       f"{path}.minimum/maximum/inputs/fatigue")
                _check(row["conflict"] == (not row["tier"] == row["drawing_level"] == row["unlock"]),
                       f"{path}.tier")
                _check(_positive(row.get("batch_limit")) and all(
                    drop["id"] == row["goods_id"] and 0 <= drop["numMin"] <= drop["numMax"]
                    and 0 <= drop["chance"] <= 1 for drop in row["added"]), f"{path}.added/batch_limit")
            if section == "procurement":
                _check(_positive(row.get("duration_seconds")) and row["duration_seconds"] % 3600 == 0
                       and row["inputs"], f"{path}.duration_seconds/inputs")
    products = {}
    for key, row in data["recipes"].items():
        gid = str(row["goods_id"])
        _check(gid not in products, f"recipes.{key}.goods_id 重复")
        _check(_positive(row.get("quantity")) and _positive(row.get("period_seconds"))
               and row["period_seconds"] % 3600 == 0 and row.get("cycles")
               and all(map(_positive, row["cycles"])), f"recipes.{key}.quantity/period_seconds/cycles")
        if row["kind"] == "raw":
            _check(str(row["room_id"]) in data["rooms"] and _positive(row["research_level"])
                   and _positive(row["coins"]), f"recipes.{key}.room_id/research_level/coins")
        else:
            _check(row["kind"] == "product" and row["inputs"], f"recipes.{key}.kind/inputs")
        products[gid] = row["inputs"]
    graph = {gid: [item for item in inputs if item in products] for gid, inputs in products.items()}
    _acyclic(graph, graph, "recipes")
    if data["version"] == "1.7.975":
        _check(data["levels"]["60"]["threshold"] == 46540, "levels.60.threshold")
        _check(sum(row["xp"] for row in quests.values()) == 12400, "quests 总经验")
        _check(sum(row["kind"] == "raw" for row in data["recipes"].values()) == 15, "recipes.raw")
        _check(data["procurement"]["86900001"]["duration_seconds"] == 7200, "procurement.86900001 秒")
        _check(data["recipes"]["84900042"]["period_seconds"] == 3600, "recipes.84900042 分钟换秒")


@lru_cache(maxsize=1)
def load_catalog(path=DEFAULT_PATH):
    """The returned mapping is shared by readers. Never write snapshot data into it."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_catalog(data)
    return data


def cumulative_xp(level: int, xp: int, catalog=None) -> int:
    levels = (catalog or load_catalog())["levels"]
    if not _positive(level) or level > len(levels) or type(xp) is not int or xp < 0:
        raise ValueError("整顿中心等级或经验不在有效范围内")
    row = levels[str(level)]
    if level != len(levels) and xp >= row["xp"]:
        raise ValueError("本级经验应小于升级所需经验")
    return row["threshold"] + (xp if level < len(levels) else 0)


def advance_level(level: int, xp: int, gain: int, catalog=None) -> tuple[int, int]:
    data = catalog or load_catalog()
    levels = data["levels"]
    if type(gain) is not int or gain < 0:
        raise ValueError("经验增量无效")
    total = cumulative_xp(level, xp, data) + gain
    while level < len(levels) and total >= levels[str(level + 1)]["threshold"]:
        level += 1
    return level, total - levels[str(level)]["threshold"] if level < len(levels) else 0
