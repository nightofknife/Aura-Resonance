"""Explain decisions from the submitted row and its exact pre-action snapshot."""

from __future__ import annotations

from packages.resonance_shared.witches_strategy import BOSS_TARGETS

from ._witches_route import describe_cell


def boss_decision(strategy, s, metrics, retries):
    remaining = s.get("boss_times", metrics.get("boss_times"))
    after = s["kind"] in {"battle_victory", "battle_defeat", "battle_retry_confirm"}
    used = max(retries + int(after), 3 - remaining if remaining is not None else 0)
    limit = strategy["boss_attempts"]
    target = strategy["boss_target"] if strategy["boss_mode"] == "target" else BOSS_TARGETS[-1]
    best = max(metrics.get("damage", 0), s.get("damage", 0))
    if best >= target:
        return False, f"最高伤害 {best:,}，已达到 {target:,} 奖励档。"
    if used >= limit:
        return False, f"已挑战 {used} 次，达到本局上限 {limit} 次。"
    if strategy["boss_mode"] == "target":
        return True, f"距目标还差 {target - best:,} 伤害，可进行第 {used + 1} / {limit} 次挑战。"
    return True, f"尽量冲高分，进行第 {used + 1} / {limit} 次挑战。"


def _rank(row, default):
    rank = row.get("priority_rank")
    return f"优先级 #{rank}" if rank else default


class Parade:
    """Bounded display data. Never send the full map or retain mutable UI snapshots."""

    def __init__(self, strategy, catalog):
        self.catalog = catalog
        self.settings = dict(preset_name=catalog["presets"].get(strategy["preset"], {}).get("name", "自定义"),
                             **{k: strategy[k] for k in ("boss_attempts", "boss_mode", "boss_target")})
        self.current = {}
        self.history = []
        self.fork = {}
        self.state = {}

    def observe(self, s):
        levels = s.get("book_levels") or {}
        preview = s.get("preview_layout")
        board = preview if preview is not None else s.get("book_layout")
        self.state = dict(
            books=[dict(id=i, level=levels.get(str(i)), equipped=i in s["wearing_ids"]) for i in s["book_ids"]],
            board=board, preview=preview is not None and preview != s.get("book_layout"),
            seals=s["seals"], flame_effect=s.get("flame_effect"),
        )

    def view(self, route, layout):
        visited = [describe_cell(layout[r["grid_id"]], self.catalog) for r in route if r["grid_id"] in layout]
        return dict(**self.settings, **self.state, visited=visited, fork=self.fork, history=self.history,
                    arrived=bool(self.fork and visited and visited[-1]["grid_id"] == self.fork["target"]))

    def _name(self, group, key):
        return self.catalog[group].get(key, {}).get("name", str(key))

    def _move(self, s, target, plan, layout):
        def cell(i):
            return describe_cell(layout[i], self.catalog)

        dest = cell(target)
        options = [{**cell(o["grid_id"]), **o} for o in plan.options] if plan else [
            dict(**dest, selected=True, reachable=True)]
        chosen = next(o for o in options if o["selected"])
        onward = [cell(i) for i in plan.path[1:4]] if plan else []
        self.fork = dict(source=cell(s["grid_id"]) if s.get("grid_id") in layout else {},
                         options=options, projected=onward, target=target)
        title = f"前往第 {dest['floor']} 层 · {dest['name']}"
        if not plan:
            return title, "迷津之门是必经关卡，门战需要 20 精力。"
        tied = [o for o in options if not o["selected"] and o["score"] == chosen["score"]]
        if tied and all(o["energy"] > plan.energy for o in tied):
            lead = "路线评分相同，选择预计耗费精力更少的分支"
        elif tied:
            lead = "评分和精力相近，优先沿当前方向前进"
        elif chosen.get("intercept"):
            lead = "追踪显示这一步可与车队相遇"
        elif chosen.get("rank"):
            lead = f"命中路线优先级 #{chosen['rank']}"
        elif len(options) == 1:
            lead = "当前只有一个可选方向"
        elif sum(o["reachable"] for o in options) == 1:
            lead = "可走到终点的路线中，只有这条符合精力预算"
        else:
            lead = f"比较沿途事件与精力消耗，{chosen['order']} 号位的路线评分最高"
        parts = [lead]
        if s.get("lantern"):
            parts.append("提灯免本步行动点")
        if plan.convoy_grid and plan.convoy_grid != target:
            parts.append(f"预计在第 {layout[plan.convoy_grid][4]} 层遇到车队")
        parts.append(f"预计到终点共需 {plan.energy} 精力")
        if plan.energy > s.get("energy", 0):
            parts.append("当前精力不足，已优先选择最低消耗路线")
        return title, "，".join(parts) + "。"

    def _choices(self, s, action, row):
        group, key = {
            "select_book": ("books", "book_candidates"), "refresh_books_free": ("books", "book_candidates"),
            "upgrade_book": ("books", "upgrade_candidates"), "choose_buff": ("tea", "rows")
        }[action]
        choices = []
        rows = s.get(key) or [r for r in s["rows"] if r["action"] == action]
        for item in rows:
            if key == "rows" and item["action"] != action:
                continue
            i = item["id"]
            tags = []
            if item.get("position"):
                tags.append(f"第 {item['position']} 项")
            if item.get("level") is not None:
                tags.append(f"Lv.{item['level']}")
            tags.append(_rank(item, "智能排序"))
            if item.get("owned"):
                tags.append("已拥有")
            if item.get("blocked"):
                tags.append("仅入库")
            elif item.get("fits") is False:
                tags.append("空间不足")
            choices.append(dict(id=i, name=self._name(group, i), detail=" · ".join(tags),
                                selected=i == row["id"] and action != "refresh_books_free"))
        return choices

    def record(self, s, row, plan, layout, metrics, boss_reason):
        a, i = row["action"], row["id"]
        floor = metrics.get("floor", 0)
        data = {}
        kind = "event"
        if a in ("move", "enter_gate"):
            kind = "route"
            title, reason = self._move(s, i, plan, layout)
            floor = self.fork["options"][0]["floor"]
        elif a in ("select_book", "refresh_books_free", "upgrade_book", "choose_buff"):
            kind = "tea" if a == "choose_buff" else "book"
            data["choices"] = self._choices(s, a, row)
            if a == "choose_buff":
                title = "茶歇 · " + self._name("tea", i)
                reason = _rank(row, "智能排序") + " · " + self.catalog["tea"].get(i, {}).get("description", "")
            elif a == "upgrade_book":
                title = "装帧" + self._name("books", i)
                level = row.get("level")
                step = f"Lv.{level} → Lv.{level+1}，" if level is not None else ""
                reason = _rank(row, "按书籍效果与等级排序") + f"，{step}本次消耗 {row['cost']} 书页。"
            elif a == "refresh_books_free":
                title, reason = "免费换书", "当前候选优先级较低，已确认本次免费，同一格最多刷新一次。"
            else:
                title = "选择" + self._name("books", i)
                reason = _rank(row, "综合书籍效果、等级和可用空间") + "。"
                if row.get("blocked"):
                    reason += "仅收入藏书，不自动装配或装帧。"
                elif row.get("fits") is False:
                    reason += "当前书板没有足够空间，先收入藏书。"
                elif row.get("owned"):
                    reason += "已有这本书。"
                else:
                    reason += self.catalog["books"].get(i, {}).get("description", "")
        elif a == "place_book":
            kind, title = "book", "装配" + self._name("books", i)
            reason = "保留原有装配，利用书板空位。"
            if row.get("x") and row.get("y"):
                reason += f"计划从第 {row['x']} 列、第 {row['y']} 行放入，旋转 {row['rotation'] * 90}°。"
        elif a in ("select_seal", "confirm_seal"):
            if a == "confirm_seal" and self.current.get("action") == "select_seal":
                return False
            kind = "flame"
            after = list(s["seals"])
            if i:
                after[i-1] = s["incoming_seal"]
            title = f"替换第 {i} 枚火焰" if i else "保留当前组合"
            reason = _rank(row, "按组合效果排序") + "，" + ("新组合优于当前组合。" if i else "换入后没有提升。")
            data.update(before=s["seals"], after=after, incoming=s.get("incoming_seal"),
                        before_effect=s.get("flame_effect"), after_effect=s.get("next_flame_effect"))
        elif a == "dialog_option" and row.get("cost") in (50, 80):
            kind = "flame"
            if row["cost"] == 50:
                title, reason = "哲人釜 · 补满火焰", "使用 50 书页补满空位。"
            else:
                title = "哲人釜 · 复制火焰"
                reason = _rank(row, "按组合效果排序") + "，使用 80 书页复制火焰。"
        elif a == "leave_shop" or (a == "dialog_option" and i == 2 and s.get("dialog_id") != 88800442):
            if s.get("dialog_id") == 88800451:
                title, reason = "跳过破提灯", "避免随机传送改变路线。"
            else:
                title, reason = "离开商店", "保留资源，不购买商品。"
        elif a in ("use_item", "arm_lantern"):
            title, reason = {
                11401258: ("使用提灯", "下一步免行动点，重新读取可选的目的地。"),
                11401257: ("使用选书道具", "先补充藏书，再根据装配情况规划路线。"),
                11401255: ("追踪车队", "未来 5 步有机会与车队相遇。"),
                11401270: ("追踪车队", "未来 3 步有机会与车队相遇。"),
                11401263: ("补充行动点", "剩余行动点不足以走到第 20 层。"),
                11401265: ("补充行动点", "剩余行动点不足以走到第 20 层。"),
            }.get(i, ("使用背包道具", "利用已有道具探查沿途火焰或改善组合。"))
        elif s.get("is_boss") and a in ("fight", "battle_retry", "battle_next"):
            kind = "boss"
            title = {"fight": "挑战首领", "battle_retry": "再次挑战首领", "battle_next": "结束首领挑战"}[a]
            reason = boss_reason
        elif a == "fastpass":
            title, reason = "使用不可读典籍", "精力不足，使用已有道具跳过本场战斗。"
        elif a == "finish_run":
            kind, title = "boss", "巡游结算"
            reason = self.current.get("reason") if self.current.get("action") == "battle_next" else "本局已到达结算页。"
        else:
            return False
        if self.current:
            self.history = [{k: self.current[k] for k in ("floor", "title", "reason", "kind")}, *self.history[:4]]
        self.current = dict(kind=kind, action=a, id=i, floor=floor, title=title, reason=reason, **data)
        return True
