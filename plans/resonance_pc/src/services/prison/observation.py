"""Account-bound snapshots for automatic prison management."""
from __future__ import annotations

import asyncio
from hashlib import sha256
from pathlib import Path

from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.utils.exceptions import StopTaskException

from .catalog import cumulative_xp, load_catalog


class Pause(RuntimeError):
    """A safe, displayable reason why the caller cannot continue."""


def check_cancel():
    if is_current_task_cancel_requested():
        raise StopTaskException("整顿中心经营已停止", success=False)


def client_version(pid):
    import psutil

    try:
        path = Path(psutil.Process(pid).exe())
        rows = path.with_name(path.stem + "_Data").joinpath("Version.cfg").read_text("utf-8-sig").splitlines()
        return rows[-1].strip() if rows else ""
    except (OSError, UnicodeError, psutil.Error):
        return ""


def _account(row):
    uid = str(row.get("account_id") or "")
    if not uid.isascii() or not uid.isdecimal() or not uid.strip("0"):
        raise Pause("当前角色未就绪，不能建立独立存档。")
    identity = f"{row.get('realm') or ''}/{uid}".encode()
    return "pc-" + sha256(identity).hexdigest()[:32]


def _map(value):
    # Unity's JSON serialization represents an empty Lua table as [].
    if value == []:
        return {}
    if not isinstance(value, dict):
        raise Pause("库存或设施信息缺失，保留原有存档。")
    return value


def normalize(snapshot, production, supply, people, version):
    table = load_catalog()
    if version != table["version"]:
        raise Pause("游戏版本与整顿中心经济数据不一致，已暂停交易和建设。")
    state = dict(snapshot)
    for section in (supply, production, people):
        state.update({k: v for k, v in section.items() if k not in state})
    for key in ("level", "xp", "coins", "balance", "now", "population", "waiting_count", "fatigue",
                "fatigue_max", "train_used", "train_limit", "power_used", "power_limit", "beds",
                "raw_used", "raw_limit", "product_used", "product_limit"):
        if type(state.get(key)) is not int or state[key] < 0:
            raise Pause(f"整顿中心读数不完整，缺少 {key}。")
    if (str(state["level"]) not in table["levels"] or not isinstance(state.get("quests"), list)
            or not isinstance(state.get("claimed_levels"), list) or not isinstance(state.get("workshops"), list)
            or not isinstance(state.get("people"), list) or len(state["people"]) != state["population"]
            or not isinstance(state.get("candidates"), list) or len(state["candidates"]) != state["waiting_count"]):
        raise Pause("等级、任务或在押名册尚未同步。")
    state.update(account_key=_account(snapshot), version=version, level_cap=len(table["levels"]))
    for field in ("account_id", "realm", "section"):
        state.pop(field, None)
    state["cumulative_xp"] = cumulative_xp(state["level"], state["xp"], table)
    warehouses = ["train", "product", "raw"]
    for station in state.get("destinations") or []:
        sid = station.get("station_id")
        if isinstance(sid, int) and station.get("warehouse") == f"station_{sid}":
            warehouses.append(station["warehouse"])
    state["stock"] = {k: _map(state.get("stock", {}).get(k)) for k in warehouses}
    state["prepaid"] = _map(state.get("prepaid"))
    state["rooms"] = _map(state.get("rooms"))
    for rid, raw in _map(state.pop("raw_rooms", None)).items():
        if rid in state["rooms"]:
            state["rooms"][rid] = {**state["rooms"][rid], **raw}
    for workshop in state["workshops"]:
        # The physical workshop's collect-all command performs its own
        # capacity check and never confirms the separate discard prompt.
        workshop["capacity_check"] = True
    state["research_level"] = state["rooms"].get("87500010", {}).get("level")
    state["claimable_levels"] = [lv for lv in range(1, state["level"] + 1)
                                 if lv not in state["claimed_levels"] and table["levels"][str(lv)].get("reward_id")]
    formulas = set(state.get("formulas") or ())
    for key, target in (("recipes", "unlocked_recipes"), ("train", "train_recipes")):
        state[target] = sorted(int(rid) for rid, recipe in table[key].items()
                               if (recipe.get("blueprint") or {}).get("item_id") in formulas
                               or (recipe.get("blueprint") or {}).get("basic") is True)
    for candidate in state["candidates"]:
        days = candidate.get("days")
        if (type(days) is int and days > 1 and (candidate.get("leave_at") or 0) <= state["now"]
                and days in {row["num"] for row in table["rules"]["sentence_days"]}):
            # The sentence has not started. Allow for an immediate day cutover.
            candidate["leave_at"] = state["now"] + (days - 1) * 86400
    fees = [table["people"].get(str(person.get("id")), {}).get("daily_cost") for person in state["people"]]
    state["daily_cost"] = sum(fees) if None not in fees else None
    state["input_warehouses"] = {"deliver": ["product", "raw", "train"], "schedule": ["raw", "product"],
                                 "manufacture": ["train"], "procurement_start": ["raw"]}
    state["selective_admission"] = state.get("at_base") is True
    # The client lists *unused* beds separately. Temporary residents also
    # consume capacity, even when absent from the active roster.
    if "free_beds" in state:
        free, temporary = state["free_beds"], state.get("temporary_count")
        if type(free) is not int or type(temporary) is not int or min(free, temporary) < 0:
            raise Pause("生活区空床位尚未核实。")
        state["admission_limit"] = max(0, min(state["beds"] - temporary, state["population"] + free))
    if state.get("at_base") and state.get("station_status") == -1 and state.get("arrived") == 2:
        state["input_warehouses"]["schedule"].append("train")
        # HomeMakeFurModel counts both prison stores at this stop. The
        # solver will require an unambiguous bill for each input stack.
        state["input_warehouses"]["manufacture"].extend(("raw", "product"))
        state["train_shares_prison"] = True
    state["train_output"] = "train"
    state["procurement_output"] = "raw"
    from .resources import normalize_resources

    normalize_resources(state, table)
    return state


class SnapshotReader:
    """Re-read the summary around the detail pages to avoid torn observations."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.identity = self.account_key = self.generation = self.version = None

    async def bind(self):
        check_cancel()
        b = self.bridge
        if not b or not b.enabled:
            raise Pause("整顿中心自动经营需要启用桥接。")
        caps = await b.run_async(b.ensure_ready)
        if not all(caps.get(k) for k in ("prison_snapshot", "prison_action")):
            raise Pause("当前桥接宿主缺少整顿中心接口，请更新桥接器。")
        self.identity = await b.run_async(b.interaction_target_identity)
        self.version = client_version(self.identity["pid"])
        if self.version != load_catalog()["version"]:
            raise Pause("无法匹配当前客户端的整顿中心经济目录，已暂停。")
        return await self.section("panel")

    async def guard(self):
        check_cancel()
        if self.identity != await self.bridge.run_async(self.bridge.interaction_target_identity):
            raise Pause("游戏进程、窗口或桥接会话已变化。")

    async def section(self, name):
        for _ in range(32):
            await self.guard()
            try:
                row = await self.bridge.run_async(self.bridge.read_prison_snapshot, name)
            except Exception as exc:
                if getattr(exc, "code", None) != "prison_snapshot_unavailable":
                    raise
                row = {}
            if row.get("status") == "ready" and row.get("panel"):
                break
            # Native scenes briefly have no current panel when an encounter starts or ends.
            await asyncio.sleep(0.25)
        if row.get("reason") == "center_unavailable" or row.get("contracted") is False:
            raise Pause("尚未确认整顿中心承包状态。请在云岫桥基地核对静流的前置任务和首次合同，完成引导后重试。")
        if row.get("tutorial") is True or row.get("panel") == "UI/Prison/Contract/PrisonContract":
            raise Pause("首次合同或游戏引导尚未完成，本次未代签或跳过引导。")
        if (row.get("status") != "ready" or row.get("section") != name or not row.get("panel")
                or type(row.get("generation")) is not int):
            raise Pause("当前角色的整顿中心未开放或尚未加载。")
        current = _account(row)
        generation = row["generation"], row.get("session_generation")
        if self.account_key is None:
            self.account_key, self.generation = current, generation
        elif current != self.account_key or generation != self.generation:
            raise Pause("检测到角色或存档切换，已停止操作。")
        return row

    async def read(self):
        for _ in range(3):
            first = await self.section("summary")
            production = await self.section("production")
            supply = await self.section("supply")
            people = await self.section("people")
            last = await self.section("summary")
            if all(all(row.get(k) == last.get(k) for k in (
                "coins", "tickets", "warrants", "level", "xp", "fatigue", "clarity", "balance",
                "population", "waiting_count", "city_id", "train_used", "panel",
            )) for row in (first, production, supply, people)) and all(
                    first.get(k) == last.get(k) for k in ("product_used", "raw_used", "power_used", "rooms")):
                return normalize(last, production, supply, people, self.version)
            await asyncio.sleep(0.2)
        raise Pause("整顿中心正在结算，连续读数尚未稳定。")
