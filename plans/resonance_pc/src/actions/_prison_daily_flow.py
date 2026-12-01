"""One goal-driven visit. Each new input is gated on the preceding visual receipt."""
from collections.abc import Mapping


OVERVIEW = "reforming_center_overview"


def _capacity(result):
    cap = result.get("product_capacity")
    if not isinstance(cap, dict):
        return None
    used, limit = cap.get("used"), cap.get("limit")
    if type(used) is int and type(limit) is int and 0 <= used <= limit and limit > 0:
        return used, limit
    return None


def _eligible(rows, config):
    if not isinstance(rows, list):
        raise ValueError("普通订单没有返回可核对的清单")
    allowed = set(config["allowed_products"])
    selected = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("普通订单行格式错误")
        name = row.get("product")
        if name not in allowed or row.get("state") != "deliverable":
            continue
        owned, required = row.get("owned"), row.get("required")
        if type(owned) is not int or type(required) is not int or required <= 0:
            raise ValueError("允许交付的普通订单数量不明确")
        if owned - required >= config["reserve_quantities"].get(name, 0) and name not in selected:
            selected.append(name)
    return selected


class _VisitStopped(Exception):
    """No further business operation is allowed in this visit."""


class DailyVisit:
    def __init__(self, execution, refs, start_page, config):
        self.execution = execution
        self.refs = refs
        self.start = start_page
        self.config = config
        self.page = "unknown"
        self.entered = False
        self.via_city = False
        self.stage = "enter"
        self.result = {"start_page": start_page, "success": False, "status": "failed",
                       "reason": "", "stopped_at": None, "results": [], "decisions": [],
                       "page_after": "unknown", "returned_to_start": False, "continue_workflow": False}

    async def child(self, name, inputs=None, *, allow_full=False):
        self.stage = name
        self.page = "unknown"
        row = await self.execution.run_task(self.refs[name], inputs or {})
        if not isinstance(row, dict):
            raise _VisitStopped("子任务缺少业务结果")
        self.result["results"].append({"operation": name, "result": row})
        if row.get("returned_to_overview") is not True or row.get("page_after") not in {OVERVIEW, "overview"}:
            raise _VisitStopped(row.get("reason") or "stage_return_unconfirmed")
        self.page = OVERVIEW
        if row.get("success") is True:
            return row
        if allow_full and row.get("status") == "blocked" and row.get("reason") == "warehouse_capacity_blocked":
            # The collection task only returns this state after cancelling the loss prompt.
            return row
        raise _VisitStopped(row.get("reason") or "stage_result_unconfirmed")

    def decision(self, operation, reason):
        self.result["decisions"].append({"operation": operation, "reason": reason})

    async def work(self):
        cfg = self.config
        blocked = None
        inventory = None
        if cfg["collect_products"]:
            collection = await self.child("collect_products", allow_full=True)
            if not collection["success"]:
                blocked = collection
        if cfg["read_orders"] or cfg["max_deliveries"]:
            order_list = await self.child("read_orders")
            recovery = order_list.get("delivery_recovery") or {}
            if recovery.get("pending"):
                self.decision("deliver_orders", "normal_delivery_needs_review")
                if cfg["max_deliveries"]:
                    self.stage = "deliver_orders"
                    raise _VisitStopped("normal_delivery_needs_review")
            if cfg["max_deliveries"]:
                eligible = _eligible(order_list.get("orders"), cfg)
                if eligible:
                    if blocked:
                        inventory = await self.child("inventory")
                    before = _capacity(inventory) if inventory else None
                    delivery = await self.child("deliver_orders", {
                        "allowed_products": eligible, "reserve_quantities": cfg["reserve_quantities"],
                        "max_deliveries": cfg["max_deliveries"],
                    })
                    if not isinstance(delivery.get("delivered"), list):
                        raise _VisitStopped("交付结果缺少库存回执")
                    if delivery["delivered"]:
                        inventory = None
                        if blocked:
                            inventory = await self.child("inventory")
                            after = _capacity(inventory)
                            if before and after and before[1] == after[1] and after[0] < before[0]:
                                resumed = await self.child("resume_collection", {"prior": blocked}, allow_full=True)
                                inventory = None
                                if resumed["success"]:
                                    blocked = None
                            else:
                                self.decision("resume_collection", "product_warehouse_space_not_freed")
                else:
                    self.decision("deliver_orders", "no_eligible_orders")
        if cfg["inventory"] and inventory is None:
            await self.child("inventory")
        return "warehouse_capacity_blocked" if blocked else ""

    async def run(self):
        reason = ""
        error = None
        try:
            entry = await self.execution.run_task(self.refs["enter"], {"start_page": self.start, "require_base": False})
            self.result["entry"] = entry
            if (not isinstance(entry, Mapping) or entry.get("success") is not True or entry.get("page_after") != OVERVIEW
                    or type(entry.get("via_city")) is not bool):
                raise _VisitStopped(entry.get("reason") if isinstance(entry, Mapping) and entry.get("reason")
                                    else "entry_unconfirmed")
            self.entered, self.via_city, self.page = True, entry["via_city"], OVERVIEW
            reason = await self.work()
        except Exception as exc:
            error = exc
            self.result["stopped_at"] = self.stage
        if self.entered and self.page == OVERVIEW:
            self.page = "unknown"
            try:
                finish = await self.execution.run_task(self.refs["exit"], {"start_page": self.start, "via_city": self.via_city})
                self.result["exit"] = finish
                if not isinstance(finish, dict) or finish.get("success") is not True or finish.get("page_after") != self.start:
                    raise _VisitStopped("exit_unconfirmed")
                self.page = self.start
            except Exception as exc:
                self.result["return_error"] = str(exc)
                if error is None:
                    error = exc
                    self.result["stopped_at"] = "exit"
        returned = self.page == self.start
        if error is None and returned:
            self.result.update(success=not reason, status="partial" if reason else "completed", reason=reason,
                               continue_workflow=self.start == "main")
        else:
            self.result.update(reason=str(error) if error else "final_page_unconfirmed",
                               error_type=type(error).__name__ if error else None)
        self.result.update(page_after=self.page, returned_to_start=returned)
        return self.result
