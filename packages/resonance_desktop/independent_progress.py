"""Business summaries for independent tasks, using only confirmed worker data."""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite
from typing import Any

from .logic import expected_profit_per_fatigue, freight_planned_water_text, market_fallback_notice, market_price_status_text
from .trade_catalog import PC_TRADE_CITY_NAMES


def _map(value: Any) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _items(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _labels(values: Any, names: Mapping) -> str:
    return "、".join(names.get(key, key) for key in values if isinstance(key, str))


def _present(rows):
    return [(key, str(value)) for key, value in rows if value is not None and str(value).strip()]


def _view(headline: str, rows=(), note: str = "", *, focus=(), groups=(), meter=None) -> dict:
    view = {"headline": headline, "rows": _present(rows), "note": note}
    if focus:
        view["focus"] = focus
    sections = []
    for title, fields in groups:
        visible = _present(fields)
        if visible:
            sections.append({"title": title, "rows": visible})
    if sections:
        view["groups"] = sections
    if meter is not None:
        label, current, total, unit = meter
        if (type(current) in (float, int) and type(total) in (float, int)
                and 0 <= current <= total and total > 0 and isfinite(total)):
            view["meter"] = (label, current, total, unit)
    return view


def _error(payload: Mapping) -> str:
    return str(payload.get("message") or payload.get("error") or payload.get("reason") or "")


def _player(p: Mapping, inputs: Mapping, state: str) -> dict:
    labels = {"location": "当前位置", "profile": "用户信息", "inventory": "仓库",
              "characters": "角色", "prison_products": "监狱成品"}
    meta = _map(p.get("metadata"))
    stages = [key for key in _items(meta.get("executed_stages", inputs.get("stages"))) if isinstance(key, str)]
    scope = _labels(stages, labels)
    focus = ("本次读取范围", scope or "等待选择")
    rows = []
    times = _map(meta.get("section_updated_at"))
    updated = [key for key in stages if key in times]
    if "location" in updated:
        rows.append(("当前位置", _map(p.get("location")).get("current_city")))
    if "profile" in updated:
        for key, name in (("cargo", "货舱"), ("fatigue", "疲劳"), ("clarity", "澄明度")):
            value = _map(_map(p.get("status")).get(key))
            if value.get("current") is not None and value.get("max") is not None:
                rows.append((name, f"{value['current']} / {value['max']}"))
    products = _map(p.get("prison_products"))
    if products and products.get("visible_complete") is False:
        rows.append(("监狱成品", "可见成品识别不完整"))
    if state == "success" and meta.get("persisted") is True:
        if isinstance(meta.get("section_updated_at"), Mapping):
            focus = ("确认写入", f"{len(updated)} 项", _labels(updated, labels))
            pending = [key for key in stages if key not in updated]
            rows.append(("未确认完整更新", _labels(pending, labels)))
        else:
            focus = ("本次写入", "已保存快照", scope)
        return _view("本次快照已保存", focus=focus, groups=[("本次读取结果", rows)])
    title = {"idle": "等待刷新用户数据", "running": "正在读取所选数据",
             "failed": "数据刷新失败", "cancelled": "本次刷新已停止"}.get(state, "未确认快照已保存")
    return _view(title, note=_error(p), focus=focus, groups=[("已返回数据", rows)])


def _trade(p: Mapping, inputs: Mapping, state: str) -> dict:
    data = _map(p.get("data"))
    summary = _map(data.get("summary"))
    plan = summary if summary and state == "running" else p
    city = _map(p.get("initial_city"))
    city_key = city.get("city_name") or p.get("current_city") or city.get("city_id") or inputs.get("start_city_id")
    city_name = PC_TRADE_CITY_NAMES.get(city_key, city_key)
    mode = p.get("trade_mode") or inputs.get("trade_mode")
    basis = [("试算起点", city_name), ("线路模式", {"fixed": "固定线路", "free": "不定线路"}.get(mode))]
    jiaozi = (plan.get("profit_objective") or inputs.get("profit_objective")) == "jiaozi"
    if jiaozi:
        allow_empty = plan.get("allow_empty_return", inputs.get("allow_empty_return", True))
        basis.extend([
            ("收益偏好", "交子优先"),
            ("返程方式", "允许空货舱返程" if allow_empty else "不允许空货舱返程"),
            ("预计采购上限（铁盟币）", inputs.get("iron_purchase_limit")),
            ("开局交子额度", inputs.get("opening_jiaozi_allowance")),
            ("预算说明", "按行情估算，实际支出可能超出预计额度。"),
        ])
    rows = []
    focus_label = "预计净增交子" if jiaozi else "预计净收益"
    focus = (focus_label, "等待试算" if state == "idle" else "等待方案")
    meter = None
    stage = p.get("stage")
    title = "等待货运试算" if state == "idle" else "正在获取商品价格"
    if stage == "market" and p.get("state") == "completed":
        title = market_price_status_text(data.get("source"))
    elif stage == "planning":
        title = "正在计算货运方案"
        if p.get("state") == "progress":
            percent = data.get("percent")
            if type(percent) in (float, int) and 0 <= percent <= 100:
                meter = ("求解进度", round(percent, 1), 100, "%")
            else:
                meter = ("求解进度", data.get("current"), data.get("total"), "")
    route = _items(plan.get("route") or data.get("route"))
    if plan.get("planning_status") == "ok" and route:
        profit = plan.get("expected_jiaozi_net" if jiaozi else "expected_profit")
        focus = (focus_label, str(profit) if profit is not None else "未回报")
        if jiaozi:
            reached = plan.get("jiaozi_target_reached")
            rows.extend([
                ("预计净增铁盟币", plan.get("expected_iron_net")),
                ("预计采购支出（铁盟币）", plan.get("expected_iron_spent")),
                ("预计返程支出（交子）", plan.get("expected_jiaozi_spent")),
                ("目标交子", plan.get("target_jiaozi", inputs.get("target_jiaozi"))),
                ("预计交子达标", ("是" if reached else "否") if isinstance(reached, bool) else None),
                ("预计交子缺口", plan.get("jiaozi_target_gap")),
                ("预计客运收入（另计）", plan.get("expected_passenger_revenue")),
            ])
        rows.extend([("交易段数", len(route)), ("预计疲劳", plan.get("expected_fatigue_used"))])
        meter = None
        ratio = expected_profit_per_fatigue({**plan, "profit_objective": "jiaozi"} if jiaozi else plan)
        if ratio is not None:
            rows.append(("每点疲劳净增交子" if jiaozi else "每点疲劳净收益", f"{ratio:,.1f}"))
        path = _items(plan.get("city_path"))
        if not path:
            legs = [leg for leg in route if isinstance(leg, Mapping)]
            if legs:
                path = [legs[0].get("from_city"), *(leg.get("to_city") for leg in legs)]
        if path and all(isinstance(name, str) for name in path):
            rows.append(("方案路线", " → ".join(path)))
        title = "货运方案已就绪"
    elif state == "success" or plan.get("planning_status") == "no_plan":
        title = "本次未生成可执行路线"
    if state == "failed":
        title = "本次未生成可执行路线" if p.get("planning_status") == "no_plan" else "货运试算失败"
    elif state == "cancelled":
        title = "货运试算已停止"
    if state in {"cancelled", "failed"} or title == "本次未生成可执行路线":
        focus = ("本次方案", "未确认可执行路线")
        meter = None
    if water := freight_planned_water_text(plan):
        rows.append(("气泡水", water))
    market = dict(plan)
    if stage == "market" and data.get("source"):
        market.update(market_source=data["source"], market_fetched_at=data.get("fetched_at"),
                      market_stale_reason=data.get("stale_reason"))
    if stage != "market" and market.get("market_source"):
        basis.append(("商品价格", market_price_status_text(market["market_source"])))
    note = _error(p) if state in {"failed", "cancelled"} else market_fallback_notice(market)
    return _view(title, note=note, focus=focus, meter=meter,
                 groups=[("路线与成本", rows), ("试算依据", basis)])


def _team(p: Mapping, inputs: Mapping, state: str) -> dict:
    if state == "cancelled":
        return _view("配队匹配已取消", note=_error(p), focus=("本次推荐", "未完成"))
    if p.get("status") == "blocked":
        sections = _items(p.get("missing_sections")) + _items(p.get("invalid_sections"))
        needed = _labels(sections, {"characters": "角色", "inventory.categories.equipment": "仓库装备"})
        return _view("配队数据不足或无效", focus=("需要更新", needed or "本地角色与仓库装备快照"), note=_error(p))
    if state == "failed":
        return _view("配队匹配失败", note=_error(p), focus=("推荐结果", "未确认"))
    teams = p.get("recommendations")
    if state != "success" or p.get("status") != "success" or not isinstance(teams, list):
        return _view({"idle": "等待匹配配队", "running": "正在匹配角色与武器"}.get(state, "未确认匹配结果"),
                     focus=("匹配依据", "本地角色与仓库装备快照"))
    counts = _map(p.get("counts"))
    rows = [("角色完全满足", counts.get("character_complete")), ("角色基本满足", counts.get("character_basic")),
            ("满配武器齐全", counts.get("weapon_full")), ("武器满足低配", counts.get("weapon_low")),
            ("武器不足", counts.get("weapon_unmet"))]
    focus = ("匹配结果", "暂无符合条件的队伍")
    members = []
    if teams:
        first = _map(teams[0])
        name = first.get("title") or first.get("team_id")
        focus = ("首组推荐", name or "队名未回报")
        names = [_map(member).get("character_id") for member in _items(first.get("members"))]
        members = [("成员", "、".join(n for n in names if isinstance(n, str) and n))]
    return _view(f"找到 {len(teams)} 套推荐配队", note=str(p.get("weapon_inventory_note") or ""),
                 focus=focus, groups=[("首组成员", members), ("全部匹配结果", rows)])


def _record(p: Mapping, inputs: Mapping, state: str) -> dict:
    target = p.get("target_progress", inputs.get("target_progress"))
    rows = []
    stages = _items(p.get("stages"))
    last = _map(stages[-1]) if stages else {}
    number = last.get("number", p.get("number"))
    progress = last.get("progress_after", p.get("progress"))
    target_text = f"{target}%" if type(target) is int and 0 < target <= 100 else ""
    if type(number) is int:
        focus = ("当前关卡" if state == "running" else "最近关卡", f"关卡 {number:02d}")
        rows.append(("单关目标", target_text))
    else:
        focus = ("单关目标", target_text or "等待关卡数据")
    meter = ("当前关卡进度", progress, 100, "%") if type(number) is int else None
    if stages:
        reached = sum(_map(stage).get("outcome") in {"target_reached", "already_at_target"} for stage in stages)
        rows.append(("已处理关卡", f"{len(stages)} 关 · {reached} 关达标"))
    if type(p.get("attempts")) is int:
        rows.append(("已挑战", f"{p['attempts']} 场"))
    reasons = {"scanned_all": "本轮扫描完成", "defeat": "战败，本轮停止", "insufficient_tapes": "录像带不足",
               "no_progress": "关卡进度未提升", "game_timeout": "战斗超时"}
    title = reasons.get(p.get("stop_reason")) or {
        "idle": "等待虚演刻录", "running": "正在处理关卡" if number is not None else "正在扫描关卡列表",
        "cancelled": "虚演刻录已取消", "failed": "虚演刻录失败"}.get(state, "本轮已结束")
    return _view(title, note=_error(p), focus=focus, meter=meter, groups=[("本轮挑战", rows)])


def _witches(p: Mapping, inputs: Mapping, state: str) -> dict:
    inspect = (p.get("mode") or inputs.get("mode", "inspect")) == "inspect"
    title = {"idle": "等待查看书林迷津", "cancelled": "书林迷津已停止", "failed": "书林迷津未完成",
             "success": "已读取当前状态" if inspect else "巡游已结算"}.get(state, "正在读取书林迷津")
    if state in {"running", "success"}:
        title = p.get("message") or title
    fields = (("剩余许可", "tickets"), ("行动点", "stamina"), ("战斗精力", "energy"),
              ("连战所需精力（含当前关）", "chain_energy_left"), ("书页", "coin"))
    rows = [(label, p[key]) for label, key in fields if type(p.get(key)) in (int, float) and p[key] >= 0]
    if type(p.get("equipped")) is int and type(p.get("books")) is int:
        rows.append(("已装配 / 藏书", f"{p['equipped']} / {p['books']}"))
    if type(p.get("flames")) is int:
        rows.append(("火焰", f"{p['flames']} / 4"))
    if type(p.get("boss_times")) is int and (p["boss_times"] < 3 or p.get("floor") == 20):
        rows.append(("首领剩余挑战", f"{p['boss_times']} 次"))
    if type(p.get("damage")) in (int, float) and p["damage"] > 0:
        rows.append(("首领最高伤害", f"{p['damage']:,}"))
    if p.get("reward_text"):
        rows.append(("巡游结算奖励", p["reward_text"]))
    parade = _map(p.get("parade"))
    decision = _map(p.get("decision"))
    if parade.get("preset_name"):
        rows.append(("巡游策略", parade["preset_name"]))
    if decision.get("title"):
        rows.append(("本步选择", decision["title"]))
        rows.append(("选择依据", decision.get("reason", "")))
    if parade.get("history"):
        recent = [d["title"] for d in parade["history"][:3] if isinstance(d, Mapping) and d.get("title")]
        if recent:
            rows.append(("此前选择", " → ".join(reversed(recent))))
    meter = ("迷宫层数", p.get("floor"), 20, "层")
    target = p.get("run_count", inputs.get("run_count"))
    if not inspect and type(target) is int and target > 1:
        meter = ("已完成巡游", p.get("completed_runs", 0), target, "局")
        if type(p.get("floor")) is int:
            rows.insert(0, ("迷宫层数", f"{p['floor']} / 20"))
    return _view(title, rows, note=_error(p) if state == "failed" else "", meter=meter)


def _bstower(p: Mapping, inputs: Mapping, state: str) -> dict:
    title = {"idle": "等待开始爬塔", "cancelled": "冬之塔已停止", "failed": "冬之塔未完成", "blocked": "冬之塔无法继续",
             "success": "冬之塔已结束"}.get(state, "正在读取冬之塔对局")
    if state == "success" and p.get("reason") == "insufficient_clarity":
        title = "澄明度不足，已停止开新局"
    elif state in {"running", "success"}:
        title = p.get("message") or title
    target = inputs.get("run_count", p.get("run_count", 1))
    done = p.get("completed_runs")
    scenes = {"home": "活动首页", "menu": "塔内菜单", "map": "地图", "battle": "战斗",
              "story": "剧情", "reward": "奖励", "death": "死亡", "ending": "结局"}
    scene = scenes.get(p.get("scene"))
    if state == "running" and not scene and done == 0:
        done = None
    rows = []
    if target == 0:
        rows.append(("持续运行", f"已完成 {done} 轮") if done is not None else ("运行方式", "持续运行"))
    if state == "running" and p.get("stop_after_round") is True:
        rows.append(("停止方式", "完成本轮后停止"))
    rows.append(("当前页面", scene))
    if type(p.get("depth")) is int and p["depth"] > 0:
        rows.append(("当前深度", p["depth"]))
    if type(p.get("hp")) in (int, float) and p["hp"] >= 0:
        maximum = p.get("max_hp")
        rows.append(("生命值", f"{p['hp']} / {maximum}" if maximum else p["hp"]))
    for label, key in (("本局步数", "steps"), ("本局击杀", "kills"), ("外来者之魂", "outsider_souls"),
                       ("观测者之魂（待转出）", "observer_balance"),
                       ("观测者之魂（累计转出）", "total_observer_gain"), ("剩余澄明度", "clarity"),
                       ("开局所需澄明度", "start_clarity_cost")):
        if type(p.get(key)) is int and p[key] >= 0:
            rows.append((label, p[key]))
    return _view(title, rows, note=_error(p) if state in {"blocked", "failed"} else "", meter=("已完成", done, target, "轮"))


def _affix(p: Mapping, inputs: Mapping, state: str) -> dict:
    snapshot = _map(p.get("snapshot"))
    read = (p.get("mode") or inputs.get("mode")) == "read"
    candidate = _map(p.get("current_candidate") or snapshot.get("candidate"))
    count = p.get("refresh_count", p.get("film_spent"))
    limit = p.get("refresh_limit", p.get("film_limit", inputs.get("max_film_cost")))
    rows = []
    meter = None
    if not read:
        comparison = {"any": "任意数值", "max": "最高档位", "gte": "至少", "eq": "等于"}.get(inputs.get("comparison"))
        if comparison:
            threshold = inputs.get("threshold") if inputs.get("comparison") in {"gte", "eq"} else None
            rows.append(("数值条件", f"{comparison} {threshold}" if threshold is not None else comparison))
        if type(limit) is int and type(count) is int and 0 <= count <= limit and limit > 0:
            meter = ("已执行刷新", count, limit, "轮")
        else:
            rows.append(("刷新上限", limit))
            rows.append(("已执行轮数", count))
    phases = {"preflight": "检查窗口和配置", "observe": "读取当前候选", "read": "读取词缀界面",
              "inspect": "检查当前候选", "evaluate": "判断候选词缀", "refresh": "正在刷新词缀",
              "refresh_confirm": "确认刷新", "wait_refresh": "等待读取刷新结果", "match": "判断候选词缀"}
    title = {"idle": "等待读取词缀" if read else "等待刷新词缀", "running": phases.get(p.get("stage"), "正在读取候选"),
             "cancelled": "词缀任务已取消", "failed": "词缀任务失败"}.get(state, "词缀任务已结束")
    note = _error(p)
    if state != "cancelled":
        if p.get("reason") in {"budget_exhausted", "budget_reached", "film_limit_reached", "refresh_limit_reached"}:
            title, note = "已达轮数上限，未命中目标", ""
        elif state == "success" and read and snapshot.get("valid") is True:
            title, note = "已读取当前候选", ""
        elif state == "success" and p.get("matched") is True and p.get("status") == "completed":
            title, note = "已命中目标词缀", "候选已保留在游戏中，请手动确认替换。"
    if p.get("result_uncertain"):
        note = "操作结果尚未确认，请查看保留的游戏画面。"
    if state == "idle":
        focus = ("本次操作", "只读当前界面" if read else "仅检查已有候选" if limit == 0 else "按目标刷新")
    else:
        focus = ("最近识别的候选" if p.get("result_uncertain") else "当前候选",
                 candidate.get("text") or "尚未确认")
    return _view(title, note=note, focus=focus, meter=meter, groups=[("刷新条件", rows)])


def _rewards(p: Mapping, inputs: Mapping, state: str) -> dict:
    component = p.get("component") or inputs.get("component")
    name = {"battle_pass": "通行证", "daily_mission": "每日任务"}.get(component)
    rows = []
    focus = ("本次收集", f"{name}奖励" if name else "等待选择项目")
    if component == "battle_pass":
        rows.append(("已处理通行证", p.get("passes_processed")))
    returned = p.get("returned_to_main")
    if isinstance(returned, bool):
        rows.append(("游戏画面", "已确认在主界面" if returned else "未确认返回主界面"))
    title = {"idle": "等待收集奖励", "running": f"正在收集{name or '日常'}奖励",
             "failed": "奖励收集失败", "cancelled": "奖励收集已取消"}.get(state, "未确认领取结果")
    component_ok = component == inputs.get("component", component) and component == p.get("component")
    if state == "success" and name and component_ok and p.get("success") is True and returned is True:
        title = {"collected": f"{name}奖励已领取", "nothing_to_claim": "没有可领取的奖励",
                 "skipped_no_reminder": "没有领取提醒，已跳过"}.get(p.get("status"), title)
        clicks = p.get("claim_clicks")
        if type(clicks) is int and clicks >= 0:
            focus = ("领取操作", f"{clicks} 次", f"{name} · 按领取点击计数")
    elif state in {"failed", "cancelled", "success"}:
        focus = ("领取结果", "尚未确认", name or "")
    return _view(title, note=_error(p) if state in {"failed", "cancelled"} else "",
                 focus=focus, groups=[("结束状态", rows)])


def _recruit(p: Mapping, inputs: Mapping, state: str) -> dict:
    if state == "success":
        return _view("招募记录同步完成", focus=("本次读取", f"{p['count']} 抽"))
    if state == "running":
        return _view("正在分组读取招募记录", note="请保持游戏停留在主界面，无需切换到招募页面。")
    return _view("同步已取消" if state == "cancelled" else "同步未完成", note=_error(p))


_VIEWS = {"recruit_history": _recruit, "player_data_refresh": _player, "trade_preview": _trade, "team_recommendation": _team, "witches": _witches,
          "bstower": _bstower, "calculation_recording": _record, "affix_refresh": _affix, "daily_rewards": _rewards}


def independent_view(task_id: str, payload: Mapping, *, inputs: Mapping, state: str) -> dict:
    """Project a progress event body or the unwrapped business result.

    Results are player_data, the trade plan, team_recommendation, calculation_recording,
    witches, bstower, affix_refresh, or the rewards result itself. Use inputs.mode='inspect' for
    Witches, inputs.mode='read' for an affix observation, and inputs.component for rewards.
    """
    render = _VIEWS.get(task_id)
    if render is None:
        return _view("等待任务状态")
    return render(payload, inputs, state)
