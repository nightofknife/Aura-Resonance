"""Translate the read-only Depot snapshot to the existing player inventory schema."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone

from packages.aura_core.utils.exceptions import StopTaskException
from .inventory_pc_actions import _CATEGORY_SPECS, _catalog_by_item_id


def _positive(value, maximum=2_147_483_647):
    if type(value) is not int or not 0 < value <= maximum:
        raise ValueError("无效的物品编号或数量")
    return value


def _rows(section):
    if not isinstance(section, dict) or "error" in section:
        raise ValueError("分类数据不可用")
    size, rows = section.get("size"), section.get("rows")
    if size == 0 and rows == {}:  # Some Lua encoders represent an empty array as {}.
        rows = []
    if type(size) is not int or not isinstance(rows, list) or size != len(rows):
        raise ValueError("分类记录数不符")
    return rows


def _items(section, entries):
    # Shared artwork can represent completely different items. Keep the existing
    # ID for each catalog entry's primary record and distinguish every variant.
    primary = {}
    for key, entry in entries.items():
        ids = entry.get("source_record_ids")
        if not isinstance(ids, list) or not ids or _positive(ids[0]) in primary:
            raise ValueError("道具目录主编号缺失或重复")
        primary[ids[0]] = key
    items, seen, stacks = [], set(), 0
    for row in _rows(section):
        if not isinstance(row, dict):
            raise ValueError("道具记录格式错误")
        record_id = _positive(row.get("id"))
        item_id = primary.get(record_id, f"item_{record_id}")
        name = row.get("name")
        count = _positive(row.get("count"), 2**53 - 1)
        stack_count = _positive(row.get("stacks"))
        if (item_id in seen or not isinstance(name, str) or not name.strip() or stack_count > count):
            raise ValueError("道具记录重复、名称为空或堆数异常")
        seen.add(item_id)
        stacks += stack_count
        items.append({"item_id": item_id, "source_record_id": record_id, "name": name, "count": count})
    if type(section.get("stacks")) is not int or section["stacks"] != stacks:
        raise ValueError("道具堆数合计与仓库不符")
    return {"scan_scope": "depot", "items": items, "matched_stack_count": stacks,
            "matched_item_count": len(items), "expiry_recognition_enabled": False}


def _counts(category, section, entries):
    rows = _rows(section)

    by_record = {}
    for item_id, entry in entries.items():
        ids = entry.get("source_record_ids") if category == "materials" else [entry.get("source_record_id")]
        if not isinstance(ids, list) or not ids:
            raise ValueError("目录缺少物品编号")
        for record_id in ids:
            if _positive(record_id) in by_record:
                raise ValueError("目录物品编号重复")
            by_record[record_id] = item_id

    counts, seen, unknown = Counter(), set(), []
    total = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("物品记录格式错误")
        record_id = _positive(row.get("id"))
        count = _positive(row.get("count"))
        if record_id in seen:
            raise ValueError("快照物品编号重复")
        seen.add(record_id)
        total += count
        if record_id in by_record:
            counts[by_record[record_id]] += count
        else:
            unknown.append(record_id)
    if category == "equipment":
        instances = section.get("instances")
        if type(instances) is not int or instances != total:
            raise ValueError("装备分类件数之和与总件数不符")
    if rows and not counts:
        raise ValueError("读取结果与本地目录完全不匹配")
    return counts, unknown


def warehouse_category(snapshot, category):
    """Use catalog IDs and the same aggregation policy without loading any images."""
    spec = _CATEGORY_SPECS[category]
    try:
        catalog = json.loads(spec["catalog_path"].read_text(encoding="utf-8"))
        if (not isinstance(catalog, dict) or catalog.get("category") != category
                or catalog.get("schema_version") != 2):
            raise ValueError("目录分类或版本不匹配")
        entries = _catalog_by_item_id(catalog)
        if not entries:
            raise ValueError("物品目录为空")
        result = {
            "category": category, "scan_scope": "catalog_only", "catalog_schema_version": catalog["schema_version"],
            "pages_scanned": 0, "scan_complete": True, "completion_reason": "bridge_snapshot",
            "source": "warehouse_bridge", "scanned_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        }
        if category == "items":
            result.update(_items(snapshot.get(category), entries))
            return result
        counts, unknown = _counts(category, snapshot.get(category), entries)
    except (OSError, ValueError) as exc:
        label = {"items": "道具", "materials": "材料", "equipment": "装备"}[category]
        raise StopTaskException(f"仓库{label}直读失败，{exc}。", success=False) from exc
    items = [
        {spec["id_key"]: item_id, "name": entry.get("name") or item_id, "count": counts[item_id]}
        for item_id, entry in entries.items() if item_id in counts
    ]
    result[spec["supported_key"]] = len(entries)
    result[category] = items
    if unknown:
        result["unmapped_record_ids"] = sorted(unknown)
    if category == "materials":
        result.update(matched_stack_count=snapshot[category]["size"] - len(unknown), expiry_recognition_enabled=False)
    else:
        for item in items:
            item["owned"] = True  # Keep the presence contract used by fixed-team matching.
        result.update(recognition_mode="presence", matched_equipment_count=len(items),
                      equipment_instance_count=snapshot[category]["instances"])
    return result
