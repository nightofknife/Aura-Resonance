"""Receding-horizon prison planner. Always re-observe after actions[0]."""
from __future__ import annotations

from collections import Counter
from copy import copy
from dataclasses import replace

from .catalog import advance_level, cumulative_xp
from .dispatch import collect, collections, personnel
from .model import Context, Label, action, lookup, number, positive, reward
from .optimizer import best_investment, capacity_trials, invest, investments, objective
from .orders import order_frontier
from .portfolio import portfolio, stationary_bills
from .outlook import mixed_routes, outlook
from .supply import Supply, travel


def _claimable(ctx, state):
    claimed = set(ctx.s.get("claimed_levels") or ())
    for row in ctx.s.get("quests") or ():
        qid = row.get("id")
        q = lookup(ctx.catalog["quests"], qid)
        if row.get("state") != "claimable" or not q or not positive(qid) or ctx.quest_counts[qid] != 1:
            continue
        proposed = state.step(action("claim_task", quest_id=qid, reward=reward(q)), token=("quest", qid))
        if proposed:
            state = proposed
    for level in ctx.s.get("claimable_levels") or ():
        if not positive(level) or level > ctx.level or level in claimed:
            continue
        row = lookup(ctx.catalog["levels"], level)
        if row:
            state = state.step(action("claim_level", level=level, reward=row["reward"]),
                               token=("level", level)) or state
    rules = ctx.catalog["rules"]
    if (ctx.s.get("weekly_bonus_claimable") is True and ctx.level >= rules["weekly_level"]
            and number(ctx.s.get("weekly_completed")) >= rules["weekly_limit"]):
        state = state.step(action("weekly_bonus", reward=reward({"items": rules["weekly_reward"]}))) or state
    return state


def _result(ctx, state, reason=None):
    """Forecast values never enter the confirmed ledger."""
    catalog = ctx.catalog
    first = state.actions[0] if state.actions else None
    pending = ctx.commitments
    next_check = min((item["finish_at"] for item in pending), default=None)
    points = ctx.s.get("xp", 0)
    metrics = {
        "budget": ctx.budget, "spend": {k: state.spent[k] for k in ctx.budget},
        "estimated_net": state.net, "estimated_xp": state.xp, "estimated_tickets": state.tickets,
        "estimated_coins": state.gross, "operating": state.operating, "materials": state.materials,
        "investment": state.investment, "forecast_benefit": state.estimated_gain,
        "pending_quest_xp": sum(xp for _, xp in ctx.pending_xp),
        "unverified_costs": sorted(k.split(".")[1] for k in ctx.reasons if k.startswith("unknown.")),
        "level_cap": ctx.cap, "explored": ctx.explored, "truncated": ctx.truncated,
        "finish_at": state.time if state.time > ctx.now else None,
    }
    if str(ctx.level) in catalog["levels"] and number(points, None) is not None:
        try:
            total = cumulative_xp(ctx.level, points, catalog)
            after, xp = advance_level(ctx.level, points, state.xp, catalog)
            metrics.update(cumulative_xp=total, projected_level=after, projected_xp=xp)
            if str(ctx.cap) in catalog["levels"]:
                metrics["xp_to_cap"] = max(0, catalog["levels"][str(ctx.cap)]["threshold"] - total)
            for milestone in (12, 20, 26, 30, 40, 50, 60):
                if ctx.level < milestone <= min(ctx.cap, len(catalog["levels"])):
                    metrics[f"xp_to_{milestone}"] = catalog["levels"][str(milestone)]["threshold"] - total
        except ValueError:
            pass
    if not reason:
        if first:
            op = first["operation"]
            if op == "claim_task":
                title = catalog["quests"][str(first["quest_id"])]["name"]
                reason = f"先领取「{title}」，核对经验与后继事项后重算"
            elif op == "upgrade":
                title = catalog["rooms"][str(first["room_id"])]["name"]
                reason = f"{title}可升至 {first['target_level']} 级，提交前核对费用与供电"
            else:
                reason = first.get("reason") or {
                    "claim_level": "领取已核实的等级奖励", "expand": "按事项缺口最少扩仓",
                    "work_area": "扩建工作区，核对新增三个工位和用电", "living_area": "扩建生活区，核对新增床位和用电",
                    "new_workshop": "核验新车间合同及包含的工作区", "new_dormitory": "核验新宿舍合同及包含的生活区",
                    "upgrade_machine": "升级空闲缝纫机以完成当前事项", "collect_products": "成品仓可安全容纳整批",
                    "upgrade_train": "可履约订单的增量收益覆盖已核实的车载升级费用",
                    "collect_raw": "原料仓可安全容纳整批", "deliver": "按当前库存和订单规格交付",
                    "weekly_accept": "已核实周单剩余供给、批数与期限", "weekly_deliver": "按周单进度分批交付",
                    "weekly_claim": "周单已完成，核对尾奖", "procurement_claim": "采购已完成且可以安全入库",
                    "weekly_bonus": "三张周单已完成，核对每周额外奖励",
                    "procurement_start": "采购补充已知履约缺口", "unlock_recipe": "兑换下一批需要的图纸",
                    "schedule": "按空闲工位与材料安排生产", "maintain_raw": "按实际在岗人数和仓容安排原料",
                    "manufacture": "按保底产出安排车载制造", "capture": "按人员缺口安排一次可核实的抓捕",
                    "admit": "按确认的岗位缺口办理入住", "staff": "为待生产的空岗安排可用人员",
                    "top_up": "补足已确认的近期日费缺口", "travel": "按已核实的货源和疲劳计划行车",
                    "withdraw": "提取履约所需货物", "deposit": "将已确认的材料转入目标仓",
                    "buy": "按现价与实际库存采购所需货物", "sell": "税后净额优于保留或交单",
                    "fleet": "核对转运中心等级和新增车队费用", "transfer": "按已解锁线路和可用车队转运",
                    "station_load": "核对站点到货并装上列车", "dispatch": "按已解锁线路和可用车队转运", "receive": "在途货物已到达且可安全入库",
                }.get(op, "按当前可核实状态执行下一步")
        elif pending:
            reason = "当前没有其他可执行收益，等待已确认的在途事项"
        else:
            reason = next(iter(ctx.reasons.values()), "当前没有比等待更有价值的可核实动作")
    alternatives = sorted(ctx.alternatives.values(), key=objective, reverse=True)
    alternatives = [{"first": r.actions[0], "estimated_net": r.net, "estimated_xp": r.xp,
                     "fatigue": r.spent["fatigue"], "finish_at": r.time}
                    for r in alternatives if r.actions and r.actions[0] != first][:6]
    if first and first.get("finish_at"):
        metrics["first_finish_at"] = first["finish_at"]
    actions = list(state.actions)
    if first and first.get("not_before", 0) > ctx.now:
        due = first["not_before"]
        next_check = min(next_check or due, due)
        actions = []
        reason = "等待已核实的补货时刻，届时重新核对存货、价格和订单"
    return {"phase": "leveling" if ctx.leveling else "profit", "actions": actions,
            "reason": reason, "reasons": list(ctx.reasons.values()), "metrics": metrics,
            "commitments": pending, "next_check_at": next_check, "alternatives": alternatives,
            "supply_routes": getattr(ctx, "supply_routes", []),
            "supply_options": getattr(ctx, "options", []), "workforce": getattr(ctx, "workforce", {})}


def _consider(ctx, candidate):
    if candidate.actions:
        first = candidate.actions[0]
        key = (first["operation"], first.get("city"), first.get("goods_id"))
        other = ctx.alternatives.get(key)
        if other is None or objective(candidate) > objective(other):
            ctx.alternatives[key] = candidate


def _quest_jobs(ctx, state, supply):
    """A small batch may itself complete an active quest without a delivery."""
    if not ctx.leveling or "claim_task" not in ctx.capabilities:
        return
    ops = set()
    for qid, row in ctx.active.items():
        q = lookup(ctx.catalog["quests"], qid)
        if q and number(row.get("progress"), None) == q["target"] - 1:
            if q["operation"] == "schedule" and any(supply.incoming.values()):
                continue
            ops.add(q["operation"])
    if "procurement_start" in ops and "procurement_start" in ctx.capabilities:
        for card in supply.cards:
            gid = lookup(ctx.catalog["procurement"], card["id"])["goods_id"]
            yield from supply.purchase(state, card, (gid,))
    for gid, (rid, recipe) in supply.recipes.items():
        if recipe["kind"] == "raw" and "maintain_raw" in ops:
            yield from supply.work(state, gid, recipe["quantity"], (gid,))
        if (recipe["kind"] == "product" and "schedule" in ops and rid in supply.unlocked
                and "schedule" in ctx.capabilities):
            yield from supply.work(state, gid, recipe["quantity"] * min(recipe["cycles"]), (gid,))


def _support(ctx, state, supply):
    """Return only a justified intermediate action, never guessed capture proceeds."""
    if not ctx.leveling or not {"schedule", "collect_products"} <= ctx.capabilities:
        return
    goals = ctx.workforce["production_goals"]
    for option in ctx.options:
        if option["kind"] != "workshop":
            continue
        gid = option["goods_id"]
        ready = state
        n = option["space_gap"]
        if n:
            move = action("withdraw", source="product", destination="train", goods_id=gid, quantity=n,
                          inputs={str(gid): n}, outputs={str(gid): n})
            ready = state.step(move)
            if not ready or not ready.transfer("product", "train", gid, n):
                continue
        # The first paid batch must either fulfil a real order or advance a
        # measured milestone. In particular 1/5 is a gap, not zero demand.
        if goals and "claim_task" in ctx.capabilities:
            for candidate in supply.work(ready, gid, option["output"], (gid,)):
                if candidate.actions[-1]["duration_seconds"] == option["duration_seconds"]:
                    yield candidate
        if (not ctx.workforce["needed"] or "staff" not in ctx.capabilities
                or not (goals or ctx.demand.get(gid))):
            continue
        # Prove that the first shift can be supplied before capturing anyone.
        # An admission or sweep is its own stopping point. Unverified future
        # recruits never appear in the stock, worker or revenue projection.
        inputs = {str(r["goods_id"]): r["required"] for r in option["materials"]}
        destinations = (ready,) if ctx.s.get("at_base") is True else travel(ready, "云岫桥基地")
        for reached in destinations:
            for candidate in personnel(ctx, reached, ctx.workforce["needed"]):
                for supplied in supply.material_states(candidate, "schedule", inputs, (gid,)):
                    probe = supplied.step(action("schedule", inputs=inputs))
                    if probe and probe.consume(probe.actions[-1]):
                        yield candidate
                        break


def _contracts(ctx, state, supply):
    def finish(candidate):
        destination = ctx.s.get("return_city")
        if destination and destination != candidate.city and candidate.actions:
            yield from travel(candidate, destination)
        else:
            yield candidate

    frontier = order_frontier(ctx, state, supply)
    # Price all ordinary subsets first. A large shared-material frontier must
    # not repeat the entire recursive supply search for every surplus bid.
    if "sell" not in ctx.capabilities or not any(q.get("side") == "sell" for q in supply.quotes):
        for prefix in frontier:
            yield from finish(prefix)
        return
    choices = []
    for prefix in frontier:
        priced = supply.local_sales(prefix)
        yield from finish(priced)
        choices.append((objective(priced), prefix))
    choices.sort(key=lambda pair: pair[0], reverse=True)
    if len(choices) > 16:
        ctx.truncated = True
        # Keep alternatives with more remaining fatigue. Sorting solely by
        # already realized income suppresses combinations of orders and sales.
        selected = [choices[0]]
        least = choices[0][1].spent["fatigue"]
        for row in choices[1:]:
            if row[1].spent["fatigue"] < least and len(selected) < 12:
                selected.append(row)
                least = row[1].spent["fatigue"]
        included = {id(row[1]) for row in selected}
        for row in choices:
            if len(selected) >= 15:
                break
            if id(row[1]) not in included:
                selected.append(row)
                included.add(id(row[1]))
        if id(state) not in included:
            selected.append((objective(state), state))
        choices = selected
    limit = 18000 // len(choices)
    for i, (_, prefix) in enumerate(choices):
        candidate = portfolio(supply, prefix, limit)
        if candidate:
            yield from finish(candidate)
        if len(choices) > 4 and i >= 3 and prefix is not state:
            ctx.truncated = True
            continue
        if i == 0 or prefix is state:
            for bill in stationary_bills(supply, prefix):
                yield from finish(bill)
        for result in supply._trim(supply.sales(prefix)):
            yield from finish(supply.local_sales(result))


def _viable_investments(ctx, state, baseline):
    for moves, changes in capacity_trials(ctx, state):
        projected = copy(ctx)
        projected.s = {**ctx.s, **changes}
        projected.demand = Counter()
        projected.shortfalls = {}
        projected.reasons = {}
        projected.explored = 0
        projected.research = changes.get("research_level", ctx.research)
        trial = invest(replace(state, context=projected), moves)
        if trial is None:
            continue
        trial.investment += sum(m.get("material_cost", 0) for m in moves)
        chosen = max(_contracts(projected, trial, Supply(projected)), key=objective, default=trial)
        ctx.explored += projected.explored
        ctx.truncated |= projected.truncated
        if len(chosen.actions) > len(trial.actions) and objective(chosen) > objective(baseline):
            chosen.actions = (*state.actions, {**chosen.actions[len(state.actions)],
                              "incremental_net": chosen.net - baseline.net},
                              *chosen.actions[len(state.actions) + 1:])
            yield replace(chosen, context=ctx)


def _profitable_hire(ctx, state, baseline):
    """At the cap, a confirmed candidate may be admitted only when a complete
    order (including its fee and required materials) beats the current plan."""
    if (ctx.leveling or not ctx.demand or not positive(ctx.s.get("waiting_count"))
            or not {"admit", "staff", "schedule", "collect_products"} <= ctx.capabilities):
        return None
    hired = next(personnel(ctx, state, 1), None)
    if not hired or hired.actions[-1]["operation"] != "admit":
        return None
    move = hired.actions[-1]
    candidate = next((p for p in ctx.s["candidates"] if str(p.get("uid")) in move["uids"]), None)
    if not candidate or number(candidate.get("leave_at")) <= ctx.now:
        return None
    # An admission commits several future days even if one shift is enough.
    # The first day's debit is already included by personnel().
    days = number(candidate.get("days")) or max(1, (candidate["leave_at"] - ctx.now + 86399) // 86400)
    hired.operating += (days - 1) * move["daily_fee"]
    projected = copy(ctx)
    projected.s = {**ctx.s, "people": [*(ctx.s.get("people") or ()), dict(candidate, state="idle")],
                   "daily_cost": number(ctx.s.get("daily_cost")) + move["daily_fee"]}
    projected.demand = Counter()
    projected.reasons = {}
    projected.shortfalls = {}
    projected.explored = 0
    scenario = replace(hired, context=projected)
    chosen = max(_contracts(projected, scenario, Supply(projected)), key=objective, default=scenario)
    ctx.explored += projected.explored
    ctx.truncated |= projected.truncated
    if chosen.net > baseline.net and any(m["operation"] == "schedule" and m["uid"] in move["uids"]
                                         for m in chosen.actions):
        return replace(chosen, context=ctx)
    return None


def _capture_margin(ctx, state):
    """Prove an order with existing materials covers even an expensive hire.

    This is a headcount test only. There is no credited drop, speculative
    employee identity, order revenue or pending payroll in the returned plan.
    """
    if (ctx.leveling or ctx.s.get("waiting_count") != 0 or ctx.s.get("at_base") is not True
            or not {"capture", "admit", "staff", "schedule", "collect_products", "deliver"} <= ctx.capabilities
            or not ctx.demand or not ctx.workforce.get("needed") or not ctx.budget["warrants"]
            or not ctx.budget["clarity"] or ctx.s.get("daily_cost") is None):
        return 0
    # Avoid recruiting for a shift whose order is already covered by work
    # underway, or when a known off-duty / assigned worker can take the job.
    if any(p.get("state") in ("idle", "sick", "detained") for p in ctx.s.get("people") or ()):
        return 0
    if any(slot.get("uid") for room in ctx.s.get("workshops") or () for slot in room.get("slots") or ()):
        return 0
    pid, _ = max(ctx.catalog["people"].items(), key=lambda r: r[1]["daily_cost"])
    terms = [r["num"] for r in ctx.catalog["rules"]["sentence_days"]]
    placeholder = {"id": int(pid), "uid": "prospective", "state": "waiting", "days": max(terms),
                   "leave_at": ctx.now + (min(terms) - 1) * 86400}
    trial = copy(ctx)
    trial.capabilities = frozenset(("admit", "staff", "schedule", "collect_products", "deliver"))
    trial.s = {**ctx.s, "waiting_count": 1, "candidates": [placeholder], "capture_routes": [], "quotes": []}
    trial.reasons = {}
    trial.shortfalls = {}
    trial.explored = 0
    test = _profitable_hire(trial, replace(state, context=trial), state)
    ctx.truncated |= trial.truncated
    ctx.explored += trial.explored
    if test and any(m["operation"] == "deliver" for m in test.actions):
        return max(0, test.net - state.net)
    return 0


def _best_plan(ctx, state):
    # A deposit is an internal transfer. Limit manual replenishment to the
    # actual daily shortfall, never toggling an existing auto-refill setting.
    daily, balance = number(ctx.s.get("daily_cost")), number(ctx.s.get("balance"), None)
    if (not state.actions and "top_up" in ctx.capabilities and balance is not None and balance < daily
            and ctx.s.get("auto_top_up") is False and daily <= ctx.catalog["rules"]["deposit_limit"]
            and ctx.s.get("top_up_exact") is True):
        gap = daily - balance
        proposed = state.step(action("top_up", quantity=gap, cost={"coins": gap}), category=None)
        if proposed:
            return proposed
    groups = investments(ctx)
    supply = Supply(ctx)
    best = state
    for result in _contracts(ctx, state, supply):
        complete = best_investment(result, groups) if groups else result
        _consider(ctx, complete)
        if objective(complete) > objective(best):
            best = complete
    ctx.options, ctx.workforce = outlook(ctx, state, supply)
    if ctx.demand and ctx.leveling:
        ctx.supply_routes = mixed_routes(ctx, state, supply)
    for candidate in _viable_investments(ctx, state, best):
        _consider(ctx, candidate)
        if objective(candidate) > objective(best):
            best = candidate
    hired = _profitable_hire(ctx, state, best)
    if hired:
        _consider(ctx, hired)
        best = hired
    if not best.actions:
        margin = _capture_margin(ctx, state)
        if margin:
            ctx.workforce["profitable_vacancy"] = 1
            # Attempt at most one free sweep in profit mode, then rescan.
            effort = next((p for p in personnel(ctx, state, 1)
                           if p.actions[-1]["operation"] == "capture" and p.actions[-1]["warrants"] == 1
                           and p.actions[-1]["cost"]["coins"] == 0), None)
            if effort:
                best = effort
    for candidate in _quest_jobs(ctx, state, supply):
        _consider(ctx, candidate)
        if objective(candidate) > objective(best):
            best = candidate
    staged_order = False
    if not best.actions:
        # An entirely sourced order may still require several visits. Emit
        # only its presently feasible prefix, without forecasting a sale.
        for route in getattr(ctx, "supply_routes", ()):
            staged = supply.staged_order(state, route)
            if staged:
                best = staged
                staged_order = True
                _consider(ctx, staged)
                break
    # A cheap generic practice batch can consume the last materials of a
    # fully sourced order. Its prefix looks cheaper because the sale lies
    # beyond this visit. Give that order first use of reserved materials.
    support = [] if staged_order else list(_support(ctx, state, supply))
    for candidate in support:
        _consider(ctx, candidate)
        if objective(candidate) > objective(best):
            best = candidate
    if not best.actions and support:
        # A capture is an attempt, not a guaranteed hire. Refresh immediately.
        best = min(support, key=lambda s: (s.actions[-1]["operation"] != "schedule",
                                          s.spent["warrants"], s.spent["clarity"], -s.net, s.time))
    for pending in collections(ctx):
        if best.time == ctx.now:
            best = collect(best, pending) or best
        else:
            # Keep a safe collection visible even when the chosen economic
            # forecast ends tomorrow. Never silently treat a full pile as zero.
            alternative = collect(state, pending)
            if alternative:
                _consider(ctx, alternative)
    return best


def plan(snapshot, *, budget, history=None):
    """Return a deterministic forecast. Only its first action is currently eligible."""
    ctx = Context(snapshot, budget, history)
    state = Label.start(ctx)
    if snapshot.get("contracted") is False or snapshot.get("tutorial") is True:
        return _result(ctx, state, "尚未确认承包或引导未结束，请先核对合同及费用")
    if snapshot.get("version") and snapshot["version"] != ctx.catalog["version"]:
        return _result(ctx, state, "客户端版本与经济目录不一致，需重新校验配置")
    if snapshot.get("pending_action") or ctx.history.get("pending_action"):
        return _result(ctx, state, "存在未决操作，先核对回执")
    if ctx.history.get("account_key") and ctx.history["account_key"] != snapshot.get("account_key"):
        return _result(ctx, state, "本地成本批次与当前角色不一致")
    if not ctx.level or ctx.level > ctx.cap:
        return _result(ctx, state, "整顿中心等级未核实")
    if snapshot.get("xp") is None and ctx.leveling:
        return _result(ctx, state, "本级经验未核实")
    row = lookup(ctx.catalog["levels"], ctx.level)
    points = number(snapshot.get("xp"), None)
    if not row or (ctx.leveling and (points is None or points >= row["xp"])):
        return _result(ctx, state, "当前等级经验与经济目录不匹配")
    ctx.gap = row["xp"] - (points or 0) if ctx.leveling else 0
    state = _claimable(ctx, state)
    reason = None if ctx.capabilities else "只读检查已完成，未授权任何经营动作"
    return _result(ctx, _best_plan(ctx, state), reason)
