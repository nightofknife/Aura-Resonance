"""Winter Tower public actions. Inspection never enables background updates."""

from uuid import uuid4

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.observability.logging.core_logger import current_cid
from packages.aura_core.observability.runtime_trace import log_event

from ....aura_base.src.platform.contracts import TargetRuntimeError


_SCENES = {
    "home": "活动首页", "menu": "塔内菜单", "map": "地图", "battle": "战斗",
    "story": "剧情", "reward": "奖励", "death": "死亡", "ending": "结局",
}
_PREVIEWS = {
    "not_in_battle": "当前未战斗", "unavailable": "未读到战斗预览",
    "displayed": "已读取当前战斗预览", "disabled": "未请求战斗预览",
}
_REASONS = {
    "tower_not_open": "请打开冬之塔已有对局",
    "session_module_missing": "塔内模块尚未加载",
    "upvalues_unavailable": "当前客户端无法读取界面回调",
    "no_live_session": "没有找到活跃的冬之塔界面",
    "no_active_world": "当前界面没有已载入的地图",
    "network_busy": "对局正在同步",
    "animating": "移动或战斗演出尚未结束",
    "floor_loading": "楼层尚未加载",
    "invalid_position": "楼层或位置数据异常",
    "incomplete_map": "部分格子无法识别",
    "battle_loading": "战斗目标正在切换",
    "snapshot_too_large": "快照超出桥接器单次返回上限",
}


def _summary(snapshot: dict) -> str:
    parts = ["冬之塔只读查看", _SCENES.get(snapshot.get("scene"), "未识别当前页面")]
    if snapshot.get("floor") is not None:
        parts.append(f"深度 {snapshot['floor'] + 1}")
    if snapshot.get("pos") is not None:
        y, x = divmod(snapshot["pos"], 8)
        parts.append(f"第 {y + 1} 行第 {x + 1} 列")
    player = snapshot.get("player")
    if isinstance(player, dict) and player.get("hp") is not None:
        maximum = player.get("max_hp")
        parts.append(f"生命 {player['hp']}" + (f"/{maximum}" if maximum is not None else ""))
    board = snapshot.get("map")
    if isinstance(board, dict) and isinstance(board.get("tiles"), list):
        parts.append(f"已识别 {len(board['tiles']) - board.get('unknown', 0)} 格")
    preview = snapshot.get("preview")
    if isinstance(preview, dict) and preview.get("status") in _PREVIEWS:
        if preview.get("estimated_enemies"):
            parts.append(f"已获取 {preview['estimated_enemies']} 个敌人的战前预测")
        elif preview["status"] == "displayed" and preview.get("count"):
            parts.append(f"已获取 {preview['count']} 种单回合预测")
        elif snapshot.get("status") == "ready":
            parts.append(_PREVIEWS[preview["status"]])
    if snapshot.get("record_status") == "empty" and snapshot.get("wait_reason") == "no_active_world":
        parts.append("没有已开始的对局")
        cost = snapshot.get("start_clarity_cost")
        if cost is not None:
            parts.append(f"新局需要 {cost} 点澄明度")
    elif snapshot.get("status") != "ready":
        parts.append("等待页面就绪" if snapshot.get("status") == "waiting" else "当前对局不可读")
        if snapshot.get("wait_reason"):
            reason = snapshot["wait_reason"]
            parts.append(_REASONS.get(reason, reason))
    return " · ".join(parts)


@action_info(name="resonance_pc.inspect_bstower", public=True, read_only=True,
             description="Read the Winter Tower session, map, enemy estimates and current turn preview.")
@requires_services(bridge="resonance_pc_input_bridge")
async def inspect_bstower(bridge=None) -> dict:
    try:
        snapshot = await bridge.run_async(bridge.read_bstower_snapshot, uuid4().hex,
                                          include_map=True, include_preview=True)
    except TargetRuntimeError as exc:
        if exc.code == "input_cancelled":
            raise
        result = {"status": "blocked", "reason": exc.code, "message": f"冬之塔读取失败。{exc}"}
    else:
        result = {"status": "completed", "message": _summary(snapshot), "snapshot": snapshot}
        if snapshot.get("status") != "ready":
            result.update(status="blocked", reason=snapshot.get("wait_reason") or "bstower_unavailable")
    log_event("bstower.inspect", status=result["status"], message=result["message"])
    return result


@action_info(name="resonance_pc.run_bstower", public=True, read_only=False,
             description="Resume Winter Tower and settle the requested number of runs. Zero continues until stopped.")
@requires_services(bridge="resonance_pc_input_bridge", event_bus="core/event_bus")
async def run_bstower(run_count: int = 1, difficulty: int = 1, strategy: str = "balanced",
                      clarity_reserve: int = 0, soul_target: int = 0,
                      bridge=None, event_bus=None, context=None) -> dict:
    from ._bstower_run import TowerRun

    cid = context.data.get("cid") if context is not None else current_cid()
    return await TowerRun(bridge, event_bus, str(cid or "")).run(
        run_count, difficulty=difficulty, strategy=strategy, clarity_reserve=clarity_reserve,
        soul_target=soul_target,
    )
