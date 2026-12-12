"""Bounded reads of player data on the verified main screen and Depot."""
from __future__ import annotations

import time
from datetime import datetime, timezone

from packages.aura_core.utils.exceptions import StopTaskException
from ....aura_base.src.platform.contracts import TargetRuntimeError
from .player_recovery_pc_actions import check_cancelled


def _read_ready(read, label, **flags):
    # The visual page marker can appear before its model has been bound.
    for attempt in range(4):
        check_cancelled()
        try:
            data = read(**flags)
        except TargetRuntimeError as exc:
            # A transport, session or viewport error must still stop further input.
            if not exc.code.startswith(("warehouse_inventory_", "player_characters_")):
                raise
            raise StopTaskException(f"{label}直读失败，{exc}", success=False) from exc
        check_cancelled()
        if data.get("status") == "ready":
            return data
        if attempt < 3:
            time.sleep(.15)
    raise StopTaskException(f"页面或{label}数据尚未就绪，保留上次结果。", success=False)


def read_warehouse_snapshot(bridge, categories):
    return _read_ready(bridge.read_warehouse_inventory, "仓库", items="items" in categories,
                       materials="materials" in categories, equipment="equipment" in categories)


def read_character_snapshot(bridge):
    data = _read_ready(bridge.read_player_characters, "角色")
    rows = data.get("rows")
    if (not isinstance(rows, list) or not rows or type(data.get("size")) is not int
            or data["size"] != len(rows)):
        raise StopTaskException("角色直读结果为空或记录数不符。", success=False)
    entries = {}
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise StopTaskException("角色直读记录格式错误。", success=False)
        record_id, name, stars = row.get("id"), row.get("name"), row.get("stars")
        if (type(record_id) is not int or not 0 < record_id <= 2_147_483_647 or record_id in seen
                or not isinstance(name, str) or not name.strip() or name.strip() != name or name in entries
                or type(stars) is not int or not 0 <= stars <= 5):
            raise StopTaskException("角色编号、名称或星级无效，保留上次结果。", success=False)
        seen.add(record_id)
        # The existing fixed-team catalog keys characters by their configured names.
        entries[name] = {"character_id": name, "name": name, "stars": stars, "source_record_id": record_id}
    return {
        "schema_version": 1, "scan_scope": "owned_characters", "source": "character_bridge",
        "matched_character_count": len(entries), "pages_scanned": 0, "scan_complete": True,
        "completion_reason": "bridge_snapshot",
        "scanned_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "entries": [entries[name] for name in sorted(entries)],
    }
