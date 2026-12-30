"""Portable settings shared with the existing desktop console."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from packages.aura_game.executable_locator import validate_executable_path
from packages.resonance_desktop import config_repository as config
from packages.resonance_desktop.hotkeys import validate_hotkeys
from packages.resonance_desktop.logic import CALCULATION_RECORDING_TARGETS, REWARD_COMPONENT_LABELS, selected_reward_components
from packages.resonance_shared.bstower import BSTOWER_DEFAULTS, normalize_bstower_options as bstower_options
from packages.resonance_shared.deep_dive_event_options import normalize_event_option_policy
from packages.resonance_shared.deep_dive_interval import normalize_interval_policy
from packages.resonance_shared.deep_dive_run_limits import (
    DEFAULT_BATTLE_TIMEOUT_SEC, DEFAULT_BOARD_READ_TIMEOUT_SEC, MAX_TIMEOUT_SEC,
)
from packages.resonance_shared.deep_dive_run_strategy import ENCOUNTER_THEN_INSPIRATION, normalize_run_strategy
from packages.resonance_shared.deep_dive_shop import normalize_shop_policy
from packages.resonance_shared.witches_strategy import normalize_witches_strategy, validate_witches_run_count


GAME_NAME = "雷索纳斯"
GAME_EXECUTABLE = f"{GAME_NAME}.exe"
WORKFLOW_LABELS = {
    "startup": "进入主界面", "trade": "货运", "battle": "自动战斗",
    "rewards": "奖励领取", "prison_management": "整顿中心自动经营", "close": "关闭游戏",
}
GAME_DEFAULTS = {
    "executable_path": "", "launch_if_not_running": True,
    "window_timeout_sec": 90, "max_settle_rounds": 300,
    "graceful_timeout_sec": 10, "force_after_timeout": True, "use_input_bridge": False,
}
GAME_INTEGER_RANGES = {
    "window_timeout_sec": (1, 600), "max_settle_rounds": (1, 3600),
    "graceful_timeout_sec": (0, 120), "arrival_timeout_seconds": (60, 14400),
}
DEEP_DIVE_RUN_LIMITS = {
    "battle_timeout_sec": (DEFAULT_BATTLE_TIMEOUT_SEC, 1, MAX_TIMEOUT_SEC, "战斗超时"),
    "board_read_timeout_sec": (DEFAULT_BOARD_READ_TIMEOUT_SEC, 1, MAX_TIMEOUT_SEC, "棋盘读取超时"),
    "safety_round_limit": (100, 1, 100, "单局回合上限"),
}
TOOL_KEYS = {
    "prison_management": ("workflow/prison_mode", "workflow/prison_management", "workflow/prison_stages"),
    "player_data": ("player_data/inputs_json", "player_data/inputs_schema_version"),
    "affix_refresh": ("affix_refresh/inputs_json",),
    "eternal_scuffle": ("eternal_scuffle/coins_per_run", "eternal_scuffle/run_count", config.SCUFFLE_PRIORITIES_KEY),
    "calculation_recording": ("calculation_recording/target_progress",),
    "island_decoration": ("island_decoration/options_json",),
    "witches": ("witches/strategy_json", "witches/run_count"),
    "bstower": tuple(f"bstower/{name}" for name in BSTOWER_DEFAULTS),
    "deep_dive": ("deep_dive/battle_retry_limit", "deep_dive/count_failed_runs", "deep_dive/strategy"),
}
TOOL_ALIASES = {"player_data_refresh": "player_data", "consciousness_deep_dive": "deep_dive"}
DEEP_DIVE_POLICIES = {
    "interval_policy": normalize_interval_policy,
    "shop_policy": normalize_shop_policy,
    "event_option_policy": normalize_event_option_policy,
}


def _island_decoration_options(value: Any) -> dict[str, Any]:
    value = object_value(value, "蜃息岛装修")
    preset = value.get("preset", "non_garbage")
    islands = value.get("islands", list(range(1, 7)))
    if preset not in ("garbage", "non_garbage"):
        raise ValueError("蜃息岛装修方案无效。")
    if not isinstance(islands, list) or any(type(number) is not int or not 1 <= number <= 6 for number in islands):
        raise ValueError("蜃息岛编号须为 1 至 6。")
    return {"preset": preset, "islands": sorted(set(islands))}


def object_value(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label}必须是对象。")
    return value


def bool_setting(value: Any) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"} if isinstance(value, str) else bool(value)


def integer(value: Any, low: int, high: int, label: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label}必须是 {low}～{high} 的整数。")
    return value


def csv_ids(value: Any) -> list[str]:
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
        raise ValueError("任务选择必须为逗号分隔的文本或 ID 列表。")
    return list(dict.fromkeys(item.strip() for item in items if item.strip()))


def workflow_order(value: Any) -> list[str]:
    order = [task_id for task_id in csv_ids(value) if task_id in WORKFLOW_LABELS]
    for task_id in WORKFLOW_LABELS:
        if task_id not in order:
            index = order.index("close") if task_id in {"rewards", "prison_management"} and "close" in order else len(order)
            order.insert(index, task_id)
    return order


class _ReadOnlyMigrations:
    """Let the repository calculate legacy defaults without persisting them on read."""

    def __init__(self, storage) -> None:
        self._storage = storage
        self._pending: dict[str, Any] = {}

    def value(self, key: str, default: Any = None) -> Any:
        return self._pending[key] if key in self._pending else self._storage.value(key, default)

    def contains(self, key: str) -> bool:
        return key in self._pending or self._storage.contains(key)

    def setValue(self, key: str, value: Any) -> None:
        self._pending[key] = value

    def sync(self) -> None:
        # The migration lives only for this read, including if the INI is absent.
        return

    def status(self):
        return self._storage.status()

    def fileName(self) -> str:
        return self._storage.fileName()

    def remove(self, key: str) -> None:
        self._pending.pop(key, None)


class Settings:
    def __init__(self, root: Path) -> None:
        self.storage = config.create_portable_settings(root)
        self.repository = config.ResonanceConfigRepository(settings=self.storage)

    def _read_only(self) -> config.ResonanceConfigRepository:
        return config.ResonanceConfigRepository(settings=_ReadOnlyMigrations(self.storage))

    def _read_int(self, key: str, default: int, low: int, high: int) -> int:
        try:
            value = int(self.storage.value(key, default))
        except (ValueError, TypeError, OverflowError):
            value = default
        return min(high, max(low, value))

    def _lifecycle(self) -> dict[str, Any]:
        values = {}
        for key, default in GAME_DEFAULTS.items():
            setting = f"game/{key}"
            if key in GAME_INTEGER_RANGES:
                values[key] = self._read_int(setting, default, *GAME_INTEGER_RANGES[key])
            else:
                value = self.storage.value(setting, default)
                values[key] = bool_setting(value) if isinstance(default, bool) else str(value or "")
        values["close_on_failure"] = bool_setting(self.storage.value("workflow/close_on_failure", False))
        return values

    def _game(self, trade: dict[str, Any] | None = None) -> dict[str, Any]:
        values = self._lifecycle()
        values["target_executable_path"] = self.target_executable_path()
        if trade is None:
            trade = self.repository.load_trade_inputs()
        values["arrival_timeout_seconds"] = trade["arrival_timeout_seconds"]
        return values

    def startup_config(self) -> dict[str, Any]:
        """One request-scoped snapshot. Never reuse normalized inputs across saves."""
        trade = self.repository.load_trade_inputs()
        game = self._game(trade)
        return {"workflow": self._workflow(game), "game": game, "trade": trade,
                "settings": self._settings_section(game)}

    def _settings_section(self, game: dict[str, Any]) -> dict[str, Any]:
        preferences = self.preferences()
        return {**game, "timeout_sec": preferences.timeout_sec,
                "history_limit": preferences.history_limit, "hotkeys": self.repository.load_hotkeys()}

    def target_executable_path(self) -> str:
        return str(self.storage.value(config.TARGET_EXECUTABLE_PATH_KEY, "") or "")

    def input_bridge_enabled(self) -> bool:
        return bool_setting(self.storage.value("game/use_input_bridge", False))

    def auto_prison_enabled(self) -> bool:
        # Legacy workflow/enabled could authorize a collection-only visit. Only
        # the new switch authorizes spending, including after a downgrade.
        value = self.storage.value("workflow/auto_prison_enabled", False)
        return value is True or value == "true"

    def require_auto_prison(self) -> None:
        # A queued visit may start much later. An external save may revoke
        # consent, but must never switch this host's target or grant consent.
        current = Settings(Path(self.storage.fileName()).parent)
        if not self.auto_prison_enabled() or not current.auto_prison_enabled():
            raise ValueError("请先在工作流中勾选「整顿中心自动经营」。旧版经营设置仅供手动工具使用。")
        if not self.input_bridge_enabled() or not current.input_bridge_enabled():
            raise ValueError("请先在「设置 → 游戏与启动」中开启「使用桥接输入器」。")
        if self.target_executable_path() != current.target_executable_path():
            raise ValueError("自动经营的游戏连接目标已变化，请重新核对设置。")

    def preferences(self) -> config.GuiPreferences:
        return self.repository.load_preferences()

    def _workflow(self, game: dict[str, Any] | None = None) -> dict[str, Any]:
        order = workflow_order(self.storage.value("workflow/task_order", ",".join(WORKFLOW_LABELS)))
        enabled = set(csv_ids(self.storage.value("workflow/enabled", "startup,trade,battle,close")))
        enabled.discard("prison_management")
        auto_prison = self.auto_prison_enabled()
        if auto_prison:
            enabled.add("prison_management")
        rewards = selected_reward_components(self.storage.value("workflow/disabled_reward_components"),
                                             self.storage.value("workflow/reward_components"))
        if game is None:
            game = self._lifecycle()
        return {
            "task_order": ",".join(order),
            "enabled": ",".join(task_id for task_id in order if task_id in enabled),
            "auto_prison_enabled": auto_prison,
            "reward_components": ",".join(key for key in REWARD_COMPONENT_LABELS if key in rewards),
            "close_on_failure": game["close_on_failure"],
            "inspector_mode": str(self.storage.value("workflow/inspector_mode", "auto")),
            "workspace_widths": str(self.storage.value("workflow/workspace_widths", "560,360")),
            "startup": {"executable_path": game["executable_path"] or None,
                        "launch_if_not_running": game["launch_if_not_running"],
                        "window_timeout_sec": game["window_timeout_sec"],
                        "max_settle_rounds": game["max_settle_rounds"], "round_interval_sec": 1.0},
            "close": {key: game[key] for key in ("graceful_timeout_sec", "force_after_timeout")},
        }

    def _deep_dive(self) -> dict[str, Any]:
        try:
            strategy = normalize_run_strategy(self.storage.value("deep_dive/strategy", ENCOUNTER_THEN_INSPIRATION))
        except ValueError:
            strategy = ENCOUNTER_THEN_INSPIRATION
        result = {
            "strategy": strategy,
            "battle_retry_limit": self._read_int("deep_dive/battle_retry_limit", 0, 0, 2_147_483_647),
            "count_failed_runs": bool_setting(self.storage.value("deep_dive/count_failed_runs", False)),
        }
        for key, (default, low, high, _) in DEEP_DIVE_RUN_LIMITS.items():
            result[key] = self._read_int(f"deep_dive/{key}", default, low, high)
        for key in DEEP_DIVE_POLICIES:
            raw = self.storage.value(f"deep_dive/{key}_json", "")
            if raw:
                try:
                    result[key] = DEEP_DIVE_POLICIES[key](json.loads(str(raw)))
                except (ValueError, TypeError):
                    continue
        return result

    def _tool(self, task_id: str) -> dict[str, Any]:
        task_id = TOOL_ALIASES.get(task_id, task_id)
        if task_id == "prison_management":
            # Keep the original INI keys and both drafts. Reading or upgrading
            # never modifies them, and a damaged draft only affects this tool.
            try:
                draft = self.repository.load_prison_workflow()
                if not isinstance(draft["prison_stages"], list):
                    raise ValueError("自定义经营环节必须是列表。")
                return draft
            except (ValueError, TypeError, OSError) as exc:
                return {"load_error": f"整顿中心手动配置无法读取，原配置已保留。{exc}"}
        if task_id == "calculation_recording":
            return {"target_progress": self.repository.load_calculation_recording_target()}
        if task_id == "island_decoration":
            try:
                return _island_decoration_options(json.loads(str(self.storage.value(TOOL_KEYS[task_id][0], "{}"))))
            except ValueError:
                return _island_decoration_options({})
        if task_id == "bstower":
            # Never clamp a corrupt value to continuous play or the highest difficulty.
            options = dict(BSTOWER_DEFAULTS)
            for key, default in BSTOWER_DEFAULTS.items():
                try:
                    raw = self.storage.value(f"bstower/{key}", default)
                    value = int(str(raw)) if type(default) is int else raw
                    options[key] = bstower_options({key: value})[key]
                except ValueError:
                    continue
            return options
        if task_id == "witches":
            strategy_key, count_key = TOOL_KEYS[task_id]
            raw = self.storage.value(strategy_key, "{}")
            try:
                count = validate_witches_run_count(int(str(self.storage.value(count_key, 1))))
            except ValueError:
                count = 1
            for candidate in (raw, "{}"):
                try:
                    return {**normalize_witches_strategy(json.loads(str(candidate))), "run_count": count}
                except ValueError:
                    continue
            # Keep other tools available if this activity's data files are missing.
            # Saving or starting a run will still require a valid catalog.
            return {}
        loaders = {"player_data": self._read_only().load_player_data_inputs,
                   "affix_refresh": self.repository.load_affix_refresh_inputs,
                   "eternal_scuffle": self.repository.load_eternal_scuffle_inputs,
                   "deep_dive": self._deep_dive}
        if task_id not in loaders:
            raise ValueError(f"未知工具配置：{task_id}")
        return loaders[task_id]()

    def get(self, section: str, task_id: str = "") -> dict[str, Any]:
        if section == "freight_catalog":
            from packages.resonance_shared.carriage_parameters import CARRIAGE_TYPES
            from packages.resonance_shared.passenger_parameters import PASSENGER_AVAILABLE

            return {"carriage_types": list(CARRIAGE_TYPES), "passenger_available": PASSENGER_AVAILABLE}
        if section == "tools":
            return self._tool(task_id) if task_id else {key: self._tool(key) for key in TOOL_KEYS}
        if section == "settings":
            return self._settings_section(self._game())
        loaders = {"trade": self.repository.load_trade_inputs,
                   "trade_preview": self._read_only().load_trade_preview_inputs,
                   "battle": self.repository.load_battle_inputs,
                   "market_proxy": self.repository.load_market_proxy,
                   "game": self._game, "workflow": self._workflow}
        if section not in loaders:
            raise ValueError(f"未知配置区：{section}")
        return loaders[section]()

    def save(self, section: str, patch: dict[str, Any], task_id: str = "") -> dict[str, Any]:
        if section == "freight_catalog":
            raise ValueError("可调度车型目录为只读。")
        if not patch:
            return self.get(section, task_id)
        if section == "workflow":
            self._save_workflow(patch)
        elif section in {"game", "settings"}:
            self._save_game_settings(patch, include_preferences=section == "settings")
        elif section == "tools":
            self._save_tools({task_id: patch} if task_id else patch)
        else:
            current = self.get(section)
            if section == "trade" and "cape_island_action" in patch and "cape_island_actions" not in patch:
                current.pop("cape_island_actions", None)
            if section in {"trade", "trade_preview"} and "book_budget" in patch:
                budget = patch["book_budget"]
                current.update(books_enabled=budget is None or budget != 0,
                               books_unlimited=budget is None)
                if budget is not None:
                    current["finite_book_budget"] = budget
            if section == "battle" and "weekly_plan" not in patch and set(patch) & {"jobs", "days", "structural_types"}:
                current = {}
            methods = {"trade": self.repository.save_trade_inputs,
                       "trade_preview": self.repository.save_trade_preview_inputs,
                       "battle": self.repository.save_battle_inputs,
                       "market_proxy": self.repository.save_market_proxy}
            with self.storage.transaction():
                methods[section]({**current, **patch})
        return self.get(section, task_id)

    def _save_workflow(self, patch: dict[str, Any]) -> None:
        updates: dict[str, Any] = {}
        if "auto_prison_enabled" in patch:
            if type(patch["auto_prison_enabled"]) is not bool:
                raise ValueError("整顿中心自动经营开关必须为布尔值。")
            updates["auto_prison_enabled"] = patch["auto_prison_enabled"]
        if patch.keys() & {"prison_management", "prison_mode", "prison_stages"}:
            # Accept old desktop configuration imports as manual drafts only.
            if "auto_prison_enabled" in patch:
                raise ValueError("手动经营配置和自动经营开关不能同时保存。")
            updates.update(self.repository.prison_workflow_updates(patch))
        if "task_order" in patch:
            updates["task_order"] = ",".join(workflow_order(patch["task_order"]))
        if "enabled" in patch:
            enabled = csv_ids(patch["enabled"])
            if "auto_prison_enabled" in patch and patch["auto_prison_enabled"] != ("prison_management" in enabled):
                raise ValueError("整顿中心自动经营开关与工作流选择不一致。")
            updates["auto_prison_enabled"] = patch.get("auto_prison_enabled", False)
            # Older versions must not read the new authorization as an
            # instruction to run the legacy manual draft.
            updates["enabled"] = ",".join(key for key in enabled if key in WORKFLOW_LABELS and key != "prison_management")
        if "reward_components" in patch:
            values = patch["reward_components"]
            selected = [key for key, checked in values.items() if checked] if isinstance(values, dict) else csv_ids(values)
            updates["disabled_reward_components"] = ",".join(key for key in REWARD_COMPONENT_LABELS if key not in selected)
        for key in ("close_on_failure", "inspector_mode", "workspace_widths"):
            if key in patch:
                updates[key] = patch[key]
        names = {f"workflow/{key}": value for key, value in updates.items()}
        with self.storage.transaction():
            for key, value in names.items():
                self.storage.setValue(key, value)

    def _save_game_settings(self, patch: dict[str, Any], *, include_preferences: bool) -> None:
        updates: dict[str, Any] = {}
        if "target_executable_path" in patch:
            updates[config.TARGET_EXECUTABLE_PATH_KEY] = config.normalize_target_executable_path(
                patch["target_executable_path"],
            )
        for key, default in GAME_DEFAULTS.items():
            if key not in patch:
                continue
            value = patch[key]
            if key == "executable_path":
                value = str(value or "").strip()
                if value:
                    path = validate_executable_path(value, executable_name=GAME_EXECUTABLE)
                    if path is None:
                        raise ValueError("请选择有效的雷索纳斯.exe。")
                    value = str(path)
            elif key in GAME_INTEGER_RANGES:
                value = integer(value, *GAME_INTEGER_RANGES[key], key)
            elif isinstance(default, bool) and type(value) is not bool:
                raise ValueError(f"{key}必须为布尔值。")
            updates[f"game/{key}"] = value
        if "close_on_failure" in patch:
            if type(patch["close_on_failure"]) is not bool:
                raise ValueError("失败后关闭游戏必须为布尔值。")
            updates["workflow/close_on_failure"] = patch["close_on_failure"]
        trade = None
        if "arrival_timeout_seconds" in patch:
            trade = self.repository.load_trade_inputs()
            trade["arrival_timeout_seconds"] = integer(
                patch["arrival_timeout_seconds"], *GAME_INTEGER_RANGES["arrival_timeout_seconds"], "到站超时")
        hotkeys = None
        if include_preferences and "hotkeys" in patch:
            pair = {**self.repository.load_hotkeys(), **object_value(patch["hotkeys"], "快捷键")}
            if any(not isinstance(pair[key], str) for key in ("start", "stop")):
                raise ValueError("快捷键必须为文本。")
            hotkeys = validate_hotkeys(pair["start"], pair["stop"])
        if include_preferences:
            if "timeout_sec" in patch:
                value = patch["timeout_sec"]
                if type(value) not in (float, int) or not 0 <= value < float("inf"):
                    raise ValueError("任务超时必须为有限的非负数字。")
                updates["runner/timeout_sec"] = float(value)
            if "history_limit" in patch:
                updates["history/limit"] = integer(patch["history_limit"], 1, 2_147_483_647, "历史条数")
        with self.storage.transaction():
            for key, value in updates.items():
                self.storage.setValue(key, value)
            if trade is not None:
                self.repository.save_trade_inputs(trade)
            if hotkeys is not None:
                self.repository.save_hotkeys(*hotkeys)

    def _save_tools(self, patch: dict[str, Any]) -> None:
        changes = {}
        for key, value in patch.items():
            canonical = TOOL_ALIASES.get(key, key)
            saved, patch_values = self._tool(canonical), object_value(value, key)
            if canonical == "prison_management":
                # The two drafts are independent. An edit must not replace a
                # dormant draft or validate it against a different game build.
                changes[canonical] = patch_values
            elif canonical == "witches":
                strategy = dict(patch_values)
                saved_count = saved.pop("run_count", 1)
                count = validate_witches_run_count(strategy.pop("run_count", saved_count))
                changes[canonical] = {**normalize_witches_strategy(strategy, saved=saved), "run_count": count}
            else:
                changes[canonical] = {**saved, **patch_values}
        with self.storage.transaction():
            for task_id, value in changes.items():
                self._save_tool(task_id, value)

    def _save_tool(self, task_id: str, value: dict[str, Any]) -> None:
        if task_id == "prison_management":
            if value.keys() - {"prison_management", "prison_mode", "prison_stages"}:
                raise ValueError("手动经营只接受日常目标或自定义环节。")
            for key, item in self.repository.prison_workflow_updates(value).items():
                self.storage.setValue(f"workflow/{key}", item)
        elif task_id == "calculation_recording":
            target = value["target_progress"]
            if type(target) is not int or target not in CALCULATION_RECORDING_TARGETS:
                raise ValueError("虚演刻录目标进度必须为 20、40、60、80 或 100。")
            self.repository.save_calculation_recording_target(target)
        elif task_id == "island_decoration":
            self.storage.setValue(TOOL_KEYS[task_id][0], json.dumps(_island_decoration_options(value)))
        elif task_id == "bstower":
            for name, option in bstower_options(value).items():
                self.storage.setValue(f"bstower/{name}", option)
        elif task_id == "witches":
            strategy_key, count_key = TOOL_KEYS[task_id]
            strategy = dict(value)
            self.storage.setValue(count_key, strategy.pop("run_count"))
            self.storage.setValue(strategy_key, json.dumps(strategy, ensure_ascii=False))
        elif task_id == "deep_dive":
            strategy = normalize_run_strategy(value["strategy"])
            retries = integer(value["battle_retry_limit"], 0, 2_147_483_647, "每场最多重打次数")
            count_failed = value["count_failed_runs"]
            if type(count_failed) is not bool:
                raise ValueError("失败局是否记录必须为布尔值。")
            limits = {
                key: integer(value[key], low, high, label)
                for key, (_, low, high, label) in DEEP_DIVE_RUN_LIMITS.items()
            }
            for key, limit in limits.items():
                self.storage.setValue(f"deep_dive/{key}", limit)
            self.storage.setValue("deep_dive/strategy", strategy)
            self.storage.setValue("deep_dive/battle_retry_limit", retries)
            self.storage.setValue("deep_dive/count_failed_runs", count_failed)
            for key, normalize in DEEP_DIVE_POLICIES.items():
                if key in value and value[key] is not None:
                    self.storage.setValue(f"deep_dive/{key}_json", json.dumps(normalize(value[key]), ensure_ascii=False))
        else:
            methods = {"player_data": self.repository.save_player_data_inputs,
                       "affix_refresh": self.repository.save_affix_refresh_inputs,
                       "eternal_scuffle": self.repository.save_eternal_scuffle_inputs}
            methods[task_id](value)
