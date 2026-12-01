"""Settings shared by the scheduled prison visit and both desktop editors."""
import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from .paths import resolve_pc_meta_path, resolve_pc_plan_file


DEFAULT_PRISON_MANAGEMENT = {
    "collect_products": True, "read_orders": True, "inventory": True,
    "allowed_products": [], "reserve_quantities": {}, "max_deliveries": 0,
}


PRISON_STAGE_TASKS = {
    "capture": "tasks:capture_prisoners_visual_pc.yaml:capture_prisoners_visual_pc",
    "inspect_people": "tasks:admit_prisoners_pc.yaml:inspect_prison_admission_pc",
    "admit": "tasks:admit_prisoners_pc.yaml:admit_prisoners_pc",
    "facility": "tasks:manage_prison_facility_pc.yaml:manage_prison_facility_pc",
    "procurement": "tasks:maintain_reforming_procurement_pc.yaml:maintain_reforming_procurement_pc",
    "maintain_raw": "tasks:maintain_raw_material_workshops_pc.yaml:maintain_raw_material_workshops_pc",
    "collect_raw": "tasks:collect_prison_raw_pc.yaml:collect_prison_raw_pc",
    "staff": "tasks:fill_product_workshop_staff_pc.yaml:fill_product_workshop_staff_pc",
    "collect_products": "tasks:collect_product_workshops_pc.yaml:collect_product_workshops_pc",
    "schedule": "tasks:schedule_prison_product_pc.yaml:schedule_prison_product_pc",
    "verify_production": "tasks:inspect_prison_production_receipts_pc.yaml:inspect_prison_production_receipts_pc",
    "read_orders": "tasks:read_reforming_normal_orders_pc.yaml:read_reforming_normal_orders_pc",
    "deliver_orders": "tasks:deliver_reforming_normal_orders_pc.yaml:deliver_reforming_normal_orders_pc",
    "weekly_orders": "tasks:maintain_reforming_weekly_orders_pc.yaml:maintain_reforming_weekly_orders_pc",
    "inventory": "tasks:prison_visit_pc.yaml:prison_visit_inventory_pc",
    "withdraw": "tasks:withdraw_product_warehouse_to_train_pc.yaml:withdraw_product_warehouse_to_train_pc",
}
DEFAULT_PRISON_STAGES = [{"operation": "inventory"}]


@lru_cache(maxsize=32)
def _input_schema(path, key, modified_ns):
    import yaml
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if key not in data:
        raise ValueError(f"当前计划没有整顿中心子任务 {key}")
    return data[key]["meta"].get("inputs", [])


def normalize_prison_stages(stages, *, allow_empty=False):
    from packages.aura_core.scheduler.validation import InputValidator

    if not isinstance(stages, list) or (not stages and not allow_empty):
        raise ValueError("自定义经营环节必须是非空列表。")
    validator = InputValidator(None)
    normalized = []
    for index, row in enumerate(stages, 1):
        if not isinstance(row, dict) or row.keys() - {"operation", "inputs"}:
            raise ValueError(f"第 {index} 项只接受 operation 和 inputs。")
        op = row.get("operation")
        if not isinstance(op, str) or op not in PRISON_STAGE_TASKS:
            raise ValueError(f"第 {index} 项的经营环节无效：{op}")
        if op == "capture" and index != 1:
            raise ValueError("限额抓捕必须放在第一项。")
        inputs = row.get("inputs", {})
        if not isinstance(inputs, dict):
            raise ValueError(f"第 {index} 项的 inputs 必须为对象。")
        _, filename, key = PRISON_STAGE_TASKS[op].split(":")
        path = resolve_pc_plan_file(Path("tasks") / filename, description="经营环节")
        schema = _input_schema(path, key, path.stat().st_mtime_ns)
        valid, values = validator.validate_inputs_against_meta(schema, inputs)
        if not valid:
            raise ValueError(f"第 {index} 项 {op} 参数无效：{values}")
        result = {"operation": op}
        if "inputs" in row:
            result["inputs"] = {k: deepcopy(values.get(k)) for k in inputs}
        normalized.append(result)
    return normalized


def prison_workflow_inputs(supplied, saved):
    if (not isinstance(supplied, dict) or supplied.keys() - {"start_page", "management", "stages"}
            or supplied.get("start_page", "main") != "main"):
        raise ValueError("经营工作流必须从列车主界面开始，只接受 management 或 stages。")
    if "stages" in supplied and "management" in supplied:
        raise ValueError("日常目标和自定义环节不能同时启用。")
    if "stages" in supplied:
        return {"start_page": "main", "stages": normalize_prison_stages(supplied["stages"])}
    if "management" in supplied:
        return {"start_page": "main", "management": normalize_prison_management(supplied["management"])}
    if saved["prison_mode"] == "custom":
        return {"start_page": "main", "stages": normalize_prison_stages(saved["prison_stages"])}
    if saved["prison_mode"] != "management":
        raise ValueError("整顿中心经营模式无效。")
    return {"start_page": "main", "management": normalize_prison_management(saved["prison_management"])}


@lru_cache(maxsize=4)
def _product_names(path, identities):
    names = json.loads(path.read_text(encoding="utf-8"))["normal_requirements"]
    catalog = json.loads(identities.read_text(encoding="utf-8"))["products"]
    lookup = {name: name for name in names}
    for key, row in catalog.items():
        name = row["name"]
        if name in names:
            lookup[key] = lookup[str(row["native_goods_id"])] = name
    return tuple(names), lookup


def _order_products():
    return _product_names(*(resolve_pc_meta_path(name, description="整顿中心订单目录")
                            for name in ("reforming_order_visual_pc.json", "prison_product_costs_pc.json")))


def prison_order_products():
    return _order_products()[0]


def normalize_prison_management(value):
    if not isinstance(value, dict) or value.keys() - DEFAULT_PRISON_MANAGEMENT.keys():
        raise ValueError("整顿中心经营参数包含未知字段或格式错误。")
    data = {**DEFAULT_PRISON_MANAGEMENT, **value}
    goals = ("collect_products", "read_orders", "inventory")
    if any(type(data[key]) is not bool for key in goals):
        raise ValueError("收成品、查订单和查库存的开关必须为布尔值。")
    limit = data["max_deliveries"]
    if type(limit) is not int or not 0 <= limit <= 100:
        raise ValueError("普通订单交付上限必须是 0～100 的整数。")
    allowed, reserves = data["allowed_products"], data["reserve_quantities"]
    if not isinstance(allowed, list) or not isinstance(reserves, dict):
        raise ValueError("交付商品须为列表，保留数量须为商品与数量的映射。")
    order, names = _order_products() if allowed or reserves else ((), {})

    def product(key):
        if not isinstance(key, str) or key.strip() not in names:
            raise ValueError(f"普通订单没有这种商品：{key}")
        return names[key.strip()]

    selected = {product(key) for key in allowed}
    data["allowed_products"] = [name for name in order if name in selected]
    kept = {}
    for key, count in reserves.items():
        name = product(key)
        if type(count) is not int or count < 0 or (name in kept and kept[name] != count):
            raise ValueError(f"{name}的保留量须为唯一的非负整数。")
        kept[name] = count
    data["reserve_quantities"] = {name: count for name, count in kept.items() if count}
    if limit and not data["allowed_products"]:
        raise ValueError("交付普通订单前，请选择至少一种允许交付的商品。")
    if not (limit or any(data[k] for k in goals)):
        raise ValueError("整顿中心至少需要启用一项目标。")
    return data
