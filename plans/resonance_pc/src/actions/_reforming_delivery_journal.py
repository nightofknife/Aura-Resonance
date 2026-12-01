"""Crash-safe intent and visit budget for normal prison order deliveries."""
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from packages.aura_core.observability.logging.log_session import _FileLock

from ._reforming_center_clicks import CheckedClickError


FILE = "prison-normal-order-delivery.json"
RESOLVE_TASK = "tasks:resolve_reforming_order_delivery_pc.yaml:resolve_reforming_order_delivery_pc"
EMPTY = {"version": 1, "visit": None, "last_resolution": None}


class DeliveryJournal:
    def __init__(self, store):
        self.store = store
        self._locked = False
        self.data = None

    @contextmanager
    def locked(self):
        self.store.root.mkdir(parents=True, exist_ok=True)
        lock = _FileLock(self.store.root / ".prison-normal-order-delivery.lock")
        if not lock.acquire_bounded():
            raise CheckedClickError("normal_delivery_journal_busy")
        try:
            self._locked = True
            self.data = self.store.read(FILE, default=EMPTY)
            if not self._valid():
                raise CheckedClickError("normal_delivery_journal_invalid")
            yield self
        finally:
            self._locked = False
            lock.close()

    def _valid(self):
        data = self.data
        if not isinstance(data,dict) or data.get("version") != 1 or "visit" not in data:
            return False
        visit = data["visit"]
        if visit is None:
            return True
        if (not isinstance(visit,dict) or type(visit.get("spent")) is not int
                or type(visit.get("limit")) is not int or not 0 < visit["spent"] <= visit["limit"] <= 100
                or not isinstance(visit.get("completed"),list) or "pending" not in visit):
            return False
        pending = visit["pending"]
        if pending is None:
            return True
        if not isinstance(pending,dict) or not isinstance(pending.get("record_id"),str):
            return False
        row = pending.get("before")
        return (isinstance(row,dict) and isinstance(row.get("product"),str)
                and type(row.get("required")) is int and type(row.get("owned")) is int
                and isinstance(row.get("rewards"),dict) and "铁盟币" in row["rewards"]
                and isinstance(pending.get("sidebar"),list) and "coins_before" in pending
                and pending.get("budget_used") == visit["spent"] and pending.get("budget_limit") == visit["limit"])

    def _save(self, change):
        if not self._locked:
            raise CheckedClickError("normal_delivery_journal_not_locked")
        self.store.set(FILE, None, change)
        self.data = change

    @property
    def visit(self):
        return self.data["visit"] if self.data else None

    @property
    def pending(self):
        return self.visit["pending"] if self.visit else None

    def remaining(self, requested):
        return max(0,min(self.visit["limit"],requested)-self.visit["spent"]) if self.visit else requested

    def reserve(self, row, sidebar, wallet, limit):
        if self.pending or not self.remaining(limit):
            raise CheckedClickError("normal_delivery_already_reserved")
        data = deepcopy(self.data)
        if data["visit"] is None:
            data["visit"] = {"visit_id":uuid4().hex, "limit":limit, "spent":0,
                             "pending":None, "completed":[]}
        visit = data["visit"]
        visit["spent"] += 1
        visit["pending"] = {"record_id":uuid4().hex, "created_at":datetime.now(timezone.utc).isoformat(),
                            "before":deepcopy(row), "sidebar":list(sidebar), "coins_before":wallet,
                            "visit_id":visit["visit_id"], "budget_used":visit["spent"],
                            "budget_limit":visit["limit"]}
        # PersistentDataService flushes and fsyncs a temporary file before atomic replacement.
        self._save(data)

    def confirm(self, evidence):
        data = deepcopy(self.data)
        visit = data["visit"]
        pending = visit["pending"]
        row = pending["before"]
        visit["completed"].append([row["product"],row["required"]])
        data["last_resolution"] = {"record_id":pending["record_id"], "outcome":"delivered",
                                   "evidence":evidence,"budget_used":visit["spent"],"budget_limit":visit["limit"]}
        visit["pending"] = None
        self._save(data)

    def reconcile(self, rows, sidebar, wallet):
        """An unchanged or missing row alone can never clear an interrupted write."""
        pending = self.pending
        if not pending:
            return False
        before = pending["before"]
        name = before["product"]
        before_coins = pending["coins_before"]
        reward = before["rewards"]["铁盟币"]
        if (type(before_coins) is not int or type(wallet) is not int or type(reward) is not int
                or wallet != before_coins+reward):
            return False
        stock = {row.get("owned") for row in rows if row.get("product") == name}
        prior, current = Counter(pending["sidebar"]), Counter(sidebar)
        # Check all eight slots, matching the seven unaffected entries. Independently
        # read the same product's stock from a remaining order and the exact wallet delta.
        if (len(sidebar) != 8 or len(pending["sidebar"]) != 8
                or stock != {before["owned"]-before["required"]}
                or prior-current != Counter([name]) or sum((current-prior).values()) != 1):
            return False
        self.confirm("recovered_order_stock_and_coins")
        return True

    def close_visit(self):
        if self.visit and not self.pending:
            data = deepcopy(self.data)
            data["visit"] = None
            self._save(data)

    def resolve(self, record_id, outcome):
        if (not isinstance(record_id,str) or len(record_id) != 32 or
                any(c not in "0123456789abcdef" for c in record_id) or
                outcome not in {"delivered","not_delivered"}):
            raise ValueError("请输入待确认记录 ID 和已复核的交付结果")
        last = self.data.get("last_resolution") or {}
        if not self.pending and last.get("record_id") == record_id and last.get("outcome") == outcome:
            return "already_resolved"
        if not self.pending or self.pending["record_id"] != record_id:
            raise CheckedClickError("normal_delivery_recovery_id_mismatch")
        data = deepcopy(self.data)
        data["visit"] = None
        data["last_resolution"] = {"record_id":record_id, "outcome":outcome,"evidence":"player_reviewed",
                                   "budget_used":self.visit["spent"],"budget_limit":self.visit["limit"]}
        self._save(data)
        return "resolved"

    def summary(self):
        visit = self.visit or {}
        summary = {"pending":deepcopy(self.pending), "budget_used":visit.get("spent",0),
                   "budget_limit":visit.get("limit"),"last_resolution":deepcopy(self.data.get("last_resolution"))}
        if self.pending:
            summary["resolution_task"] = RESOLVE_TASK
            summary["message"] = ("普通订单交付待确认。本轮已占用一次额度。请核对订单、库存与奖励，"
                                  "再用本记录 ID 运行「核对中断的普通订单交付」选择已交付或未交付；该任务只更新本地记录。")
        return summary
