"""Reproducible offline prison comparisons using only the shipped native catalog.

At repo root run python tools/compare_prison_strategies.py --seeds 20 --growth-weeks 41
All inputs, action receipts and summaries stay in .pytest_tmp/prison-plan-dev.
No game connection or account profile is used.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.resonance_pc.src.services.prison.catalog import DEFAULT_PATH, load_catalog
from plans.resonance_pc.src.services.prison.simulation import DAY, POLICIES, simulate

OUTPUT = ROOT / ".pytest_tmp/prison-plan-dev/strategy-comparison"
MONDAY = 1798405200  # 2026-12-28 05:00:00 Asia/Shanghai
WEEK = 7 * DAY
WEEKLY_IDS = (86900006, 86900007, 86900008)
CLOTH, THREAD, DENIM = 82900228, 82900244, 82900245
SHIRT, JEANS = 82900165, 82900248
POLICY_NAMES = {"daily": "日常收货与普通交单", "fixed": "固定一种商品", "greedy": "最高单项预计净额",
                "planner": "联合规划"}


def normal_order(oid, index):
    config = load_catalog()["orders"][str(oid)]
    return {"id": oid, "index": index, "goods_id": config["goods_id"], "required": config["required"]}


def week_order(oid, index):
    config = load_catalog()["weekly"][str(oid)]
    return {"id": oid, "index": index, "goods_id": config["goods_id"], "state": "unaccepted",
            "progress": 0, "batch": config["batch"], "total": config["total"]}


def priced_inventory(inventory):
    """Five percent is an explicit scenario markup, not a universal game tax."""
    goods = load_catalog()["goods"]
    return {str(g): str(Fraction(goods[str(g)]["price"] * 105, 100)) for g in inventory}


def weekly_case(level, *, ordinary=True, weeks=3):
    """Three full weekly cards. Normal offers, when present, compete for the
    exact same units. Replace externally supplied opening stocks each week.
    """
    if level not in (20, 60) or not weeks > 0:
        raise ValueError("周单对照等级应为 20 或 60")
    cards = [week_order(oid, i) for i, oid in enumerate(WEEKLY_IDS, 1)]
    a, b, c = (r["goods_id"] for r in cards)
    stock = {"product": {str(a): 1000}, "raw": {str(b): 1000},
             "train": {str(a): 200, str(b): 200, str(c): 1200}}
    offers = [normal_order(oid, i) for i, oid in enumerate((86900027, 86900028, 86900030), 1)] if ordinary else []
    board = {"weekly": cards, "stock": stock, "product_used": 1000, "raw_used": 1000,
             "train_used": 1600, "orders": offers}
    t = MONDAY + 3600
    snapshot = {
        **board, "level": level, "xp": 0, "now": t, "coins": 3000000, "balance": 1000000, "daily_cost": 1200,
        "tickets": 0, "warrants": 0, "city": "云岫桥基地", "at_base": True, "fatigue": 0, "fatigue_max": 100,
        "unit_costs": priced_inventory((a, b, c)), "train_limit": 1800, "product_limit": 1000, "raw_limit": 1000,
        "weekly_deadline": MONDAY + WEEK, "weekly_tail_combined": True, "weekly_completed": 0,
        "weekly_bonus_claimable": False, "weekly_batch_seconds": 30,
        "input_warehouses": {"deliver": ["product", "raw", "train"],
                             "weekly_deliver": ["product", "raw", "train"]},
        "capabilities": ["weekly_accept", "weekly_deliver", "weekly_bonus", "deliver"],
    }
    calendar = [t + week * WEEK + offset for week in range(weeks) for offset in (0, 6 * 3600, 2 * DAY, 6 * DAY)]
    updates = {str(t + week * WEEK): {**board, "weekly_deadline": MONDAY + (week + 1) * WEEK}
               for week in range(1, weeks)}
    return {"snapshot": snapshot, "visits": calendar, "observations": updates, "budget": {"fatigue": 0},
            "seed": 0, "fixed_goods_id": a}


def market_case(seed):
    """Pair price and stock shocks by calendar day, independently of actions.

    A forecast board is followed by a separate priced physical stack. Prices
    are synthetic perturbations of the real catalog's price, not live quotes.
    """
    d, t = load_catalog(), MONDAY + 3600
    before = {CLOTH: 38, THREAD: 62, DENIM: 35}
    initial = {
        "level": 60, "xp": 0, "now": t, "coins": 3000000, "balance": 1000000, "daily_cost": 1200,
        "city": "云岫桥基地", "at_base": True, "fatigue": 0, "fatigue_max": 100, "train_limit": 500,
        "train_used": sum(before.values()), "stock": {"train": {str(k): v for k, v in before.items()}},
        "train_level": 1, "train_recipes": [85400146, 85400143], "train_output": "train",
        "input_warehouses": {"manufacture": ["train"], "deliver": ["train"]}, "unit_costs": priced_inventory(before),
        "capabilities": ["manufacture", "sell", "deliver"],
    }
    visits = [t + day * DAY for day in range(18)]
    updates = {}
    for i, now in enumerate(visits):
        rng = Random(f"station:{seed}:{i}")
        quotes = []
        for gid in (SHIRT, JEANS):
            normal = d["goods"][str(gid)]["price"]
            bid = (normal * rng.randint(90, 160) + 50) // 100
            actual = (bid * rng.randint(95, 105) + 50) // 100
            quotes.append({"goods_id": gid, "city": initial["city"], "side": "sell",
                           "sell_tax_bps": 700, "unit_price": bid, "quantity": rng.randint(18, 64),
                           "expires_at": now + 600, "projection": True, "tax_basis": 0,
                           "on_stock": {"unit_price": actual, "tax_basis": 0}})
        updates[str(now)] = {"quotes": quotes, "fatigue": 100 - rng.choice((8, 10, 12, 16)),
                             "orders": [normal_order(86900021, 1), normal_order(86900022, 2)]}
    return {"snapshot": initial, "visits": visits, "observations": updates, "budget": {"fatigue": 16},
            "seed": seed, "bonus": True, "fixed_goods_id": SHIRT}


def summarize(case, policy, results):
    nets = sorted(r["net"] for r in results)
    elapsed = [r["seconds_to_level"][60] for r in results if 60 in r["seconds_to_level"]]
    return {
        "case": case, "policy": policy, "strategy": POLICY_NAMES[policy], "pairs": len(results),
        "median_net": median(nets), "p10_net": nets[(len(nets) - 1) // 10], "worst_net": nets[0],
        "median_xp": median(r["xp_gain"] for r in results), "min_cash": min(r["cash_min"] for r in results),
        "median_fatigue": median(r["flows"].get("fatigue", 0) for r in results),
        "median_sell_tax": median(r["flows"].get("sell_tax", 0) for r in results),
        "median_ending_cash": median(r["cash_end"] for r in results),
        "median_ending_stock_cost": median(r["ending_stock_cost"] for r in results),
        "ending_level": median(r["level"] for r in results),
        "median_seconds_to_60": median(elapsed) if elapsed else None,
        "median_weekly_completed": median(r["flows"].get("fulfilled", 0) for r in results),
        "max_abs_difference": max(abs(r["reconciliation_difference"]) for r in results),
    }


def compare(*, seeds, growth_weeks=0):
    cases = {"weekly20": [weekly_case(20)], "weekly20_control": [weekly_case(20, ordinary=False)],
             "weekly60": [weekly_case(60)],
             "sales60": [market_case(seed) for seed in seeds]}
    if growth_weeks:
        cases["growth20"] = [weekly_case(20, weeks=growth_weeks)]
    results, summary = {}, []
    package = DEFAULT_PATH.parents[2] / "src/services/prison"
    sources = [Path(__file__)] + [package / f"{name}.py" for name in (
        "catalog", "simulation", "planner", "model", "optimizer", "areas", "orders",
        "portfolio", "valuation", "supply", "outlook", "transit", "dispatch")]
    provenance = {p.name: sha256(p.read_bytes()).hexdigest() for p in sources}
    for case, fixtures in cases.items():
        results[case] = {}
        for policy in POLICIES:
            runs = [simulate(policy=policy, audit_single=(case == "sales60" and policy == "planner"), **s)
                    for s in fixtures]
            for scenario, run in zip(fixtures, runs):
                if run["unverified"] or run["stops"] or run["reconciliation_difference"] != 0:
                    raise ValueError(f"{case}/{policy}/{scenario['seed']} 未能完整复核")
                run["seed"] = scenario["seed"]
                run["operations"] = dict(Counter(m["operation"] for m in run["actions"]))
            results[case][policy] = runs
            summary.append(summarize(case, policy, runs))
    market = results["sales60"]
    deltas = [a["net"] - b["net"] for a, b in zip(market["planner"], market["greedy"])]
    return {
        "schema": 1, "evidence": "offline_simulation", "version": load_catalog()["version"],
        "catalog_sha256": sha256(DEFAULT_PATH.read_bytes()).hexdigest(), "source_sha256": provenance,
        "assumptions": [
            "周单场景按国服周一 05:00 刷新，06:00 以相同外部库存替换上周余货。实物进出另列，不计作经营收入。",
            "weekly20_control 只去掉同品普通单，用于核对两个渠道争用同一批货物时的影响。",
            "周单具体规格和各档奖励取自目录。每批 30 秒，最后一批与尾奖一起结算。第三单完成后才领道具。",
            "四个既有岗位的固定日费共 1,200。开局成本按目录基价加 5% 作为场景估值，非实际历史批次。",
            "18 次市场回访各有模拟价格和 8、10、12 或 16 疲劳。7% 卖税按正价差结算。",
            "现货报价由场景独立回读，较制造前的预测上下波动 5%。额外掉落按同配方第 N 批配对。",
            "日常只收货和交普通单。固定商品为冲锋衣或纯棉 T 恤。单项贪心不同时比较多种产品。",
            "低分位取排序后下标 floor((n-1)/10)。周单场景无随机量，仅一组确定性对照。"
        ],
        "sales60_paired_net_vs_greedy": {"differences": deltas, "median": median(deltas),
            "wins": sum(n > 0 for n in deltas), "losses": sum(n < 0 for n in deltas), "ties": deltas.count(0)},
        "cases": cases, "runs": results, "summary": summary,
    }


def report(data):
    """Short interpretation next to the full machine-readable replay."""
    count = sum(len(runs) for case in data["runs"].values() for runs in case.values())
    rows = data["summary"]
    market = data["sales60_paired_net_vs_greedy"]
    checks = [c for run in data["runs"]["sales60"]["planner"] for c in run["decision_checks"]]
    better = sum(c["joint"] > c["single"] for c in checks)
    worse = sum(c["joint"] < c["single"] for c in checks)
    cut = sum(c["truncated"] for c in checks)
    lines = ["# 整顿中心离线经营对照", "",
             f"客户端经济目录 {data['version']}，共 {count} 次模拟。全部样本使用合成库存和报价。"
             "每次动作都从当前状态重算，离线期间只推进时钟、费用和已启动的事项。",
             "", "## 18 次市场回访", "",
             "起始原料为 38 份纯棉布料、62 份绣线和 35 份牛仔布。"
             "两种成品共享绣线，比较交普通单和按重新确认的税后价格出售。",
             "",
             "| 策略 | 净额中位数 | 净额低分位 | 最低净额 | 疲劳中位数 | 期末存货成本中位数 |",
             "|---|---:|---:|---:|---:|---:|"]
    for row in rows:
        if row["case"] == "sales60":
            lines.append(f"| {row['strategy']} | {row['median_net']:,} | {row['p10_net']:,} | "
                         f"{row['worst_net']:,} | {row['median_fatigue']:,} | {row['median_ending_stock_cost']:,} |")
    lines += ["", f"联合规划与最高单项预计净额逐种子比较，胜 {market['wins']} 组，"
              f"平 {market['ties']} 组，负 {market['losses']} 组，配对差中位数为 {market['median']:,} 铁盟币。",
              "", f"在联合规划走过的 {len(checks):,} 个决策点，以完全相同的库存、报价和剩余疲劳重新试算单项方案，"
              f"包括无动作的停手点。联合规划的当前预计净额有 {better:,} 次更高，"
              f"{len(checks) - better - worse:,} 次持平，{worse:,} 次更低，触及搜索上限 {cut:,} 次。"
              "该检查只比较当下可见的方案。不同选择会改变下一轮的剩余原料和订单，后续实际售价与产量也会变化。",
              "", "## 周单与升级", "",
              "每周同时备齐冲锋衣、灯芯绒、羊毛布料各 1,200 件。每种商品另有一张 60 件普通单。"
              "每周替换剩余库存，因此达级用时只适用于固定供货假设，不能据此预测实际账号进度。", "",
              "| 场景 | 策略 | 周单完成 | 经验增量 | 期末等级 | 到 60 级用时 | 净额 |",
              "|---|---|---:|---:|---:|---|---:|"]
    for row in rows:
        name = row["case"]
        if name in ("weekly20_control", "sales60"):
            continue
        start = data["cases"][name][0]["snapshot"]["level"]
        weeks = len(data["cases"][name][0]["visits"]) // 4
        seconds = row["median_seconds_to_60"]
        when = "未达到" if seconds is None else "起始满级"
        if seconds:
            days, remainder = divmod(int(seconds), DAY)
            minutes, rem = divmod(remainder, 60)
            when = f"{days} 天 {minutes} 分 {rem} 秒"
        lines.append(f"| {start} 级起步，{weeks} 周 | {row['strategy']} | {row['median_weekly_completed']} | "
                     f"{row['median_xp']:,} | {row['ending_level']} | {when} | {row['median_net']:,} |")
    lines += ["", "## 复核口径", "", *["- " + s for s in data["assumptions"]],
              "- 净额计入已售或已交货物的批次成本、投资和运营费用。账本复核同时比较钱包、保证金、预存、在制品和存货。",
              f"- 所有运行的最大绝对对账差额为 {max(r['max_abs_difference'] for r in rows)} 铁盟币。",
              "", "[分组汇总](summary.csv) · [逐笔回放和初始数据](replay.json)", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=20)
    parser.add_argument("--growth-weeks", type=int, default=0, help="add a level-20 campaign (41 weeks to test cap)")
    args = parser.parse_args()
    if args.seeds <= 0:
        parser.error("--seeds must be positive")
    if args.growth_weeks < 0:
        parser.error("--growth-weeks must be non-negative")
    data = compare(seeds=range(args.seeds), growth_weeks=args.growth_weeks)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "README.md").write_text(report(data), encoding="utf-8")
    (OUTPUT / "replay.json").write_text(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                                   separators=(",", ":")) + "\n", encoding="utf-8")
    with (OUTPUT / "summary.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(data["summary"][0]))
        writer.writeheader()
        writer.writerows(data["summary"])
    print(json.dumps(data["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
