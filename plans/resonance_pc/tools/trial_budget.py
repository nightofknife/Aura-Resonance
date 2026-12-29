"""Explicit, development-only audit cap for a controlled prison trial.

The normal task does not instantiate this class. A trial journal must be in
the source checkout's .pytest_tmp directory, never in character user-data.
Every mutation re-reads the journal under an inter-process lock. A reservation
continues to consume budget until an actual debit or a proven non-send.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

from packages.aura_core.observability.logging.log_session import _FileLock


_RESOURCES = ("coins", "fatigue", "warrants", "clarity", "tickets")
_ROOT = Path(__file__).resolve().parents[3] / ".pytest_tmp"


class TrialBudgetError(RuntimeError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _check(ok, reason="trial_budget_invalid"):
    if not ok:
        raise TrialBudgetError(reason)


def _amounts(row, *, complete=False):
    _check(isinstance(row, dict) and row.keys() <= set(_RESOURCES))
    _check(not complete or len(row) == len(_RESOURCES))
    _check(all(type(n) is int and n >= 0 for n in row.values()))
    return dict(row)


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs))
    return result


def _available(data):
    remaining = data["limits"].copy()
    for row in data["actions"].values():
        if row["state"] != "released":
            for name in _RESOURCES:
                remaining[name] -= row["spent"].get(name, row["reserved"][name])
    return remaining


def _now():
    return datetime.now(timezone.utc).isoformat()


class TrialBudget:
    def __init__(self, path, limits):
        candidate = Path(path)
        _check(candidate.is_absolute() and ".." not in candidate.parts
               and candidate.suffix.lower() == ".json" and _ROOT.resolve() == _ROOT
               and candidate.resolve().is_relative_to(_ROOT), "trial_budget_path_invalid")
        self.path = candidate.resolve()
        self._limits = _amounts(limits, complete=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._locked(initialize=True):
            pass

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
        except (OSError, ValueError) as error:
            raise TrialBudgetError("trial_budget_unreadable") from error
        _check(isinstance(data, dict) and type(data.get("schema_version")) is int
               and data["schema_version"] == 1 and type(data.get("revision")) is int
               and data["revision"] > 0 and isinstance(data.get("actions"), dict))
        _check(_amounts(data.get("limits"), complete=True) == self._limits, "trial_budget_limits_changed")
        for key, row in data["actions"].items():
            _check(key and isinstance(row, dict) and row.get("state") in
                   {"reserved", "partial", "settled", "released"})
            reserved = _amounts(row.get("reserved"), complete=True)
            spent = _amounts(row.get("spent"))
            if row["state"] in {"reserved", "released"}:
                _check(not spent)
            if row["state"] == "settled":
                _check(all(not n or name in spent for name, n in reserved.items()))
        _check(_amounts(data.get("remaining"), complete=True) == self._remaining(data))
        return data

    @staticmethod
    def _remaining(data):
        return {key: max(0, amount) for key, amount in _available(data).items()}

    def _save(self, data):
        data["revision"] += 1
        data["updated_at"] = _now()
        data["remaining"] = self._remaining(data)
        temp = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
        try:
            with temp.open("x", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.path)
        except OSError as error:
            temp.unlink(missing_ok=True)
            raise TrialBudgetError("trial_budget_write_failed") from error
        return data["remaining"]

    @contextmanager
    def _locked(self, *, initialize=False):
        _check(self.path.resolve() == self.path and self.path.is_relative_to(_ROOT), "trial_budget_path_invalid")
        lock = _FileLock(self.path.with_name(f".{self.path.name}.lock"))
        _check(lock.acquire_bounded(), "trial_budget_busy")
        try:
            if initialize and not self.path.exists():
                self._save({"schema_version": 1, "revision": 0, "limits": self._limits, "actions": {}})
            yield self._read()
        finally:
            lock.close()

    def remaining(self):
        with self._locked() as data:
            return data["remaining"]

    def reserve(self, action_id, action):
        _check(isinstance(action_id, str) and action_id.strip() and isinstance(action, dict))
        cost = _amounts(action.get("cost"))
        _check(bool(cost), "trial_budget_cost_missing")
        reserved = {name: cost.get(name, 0) for name in _RESOURCES}
        with self._locked() as data:
            _check(action_id not in data["actions"], "trial_action_already_reserved")
            for name, value in _available(data).items():
                _check(reserved[name] <= value, "trial_budget_exceeded_" + name)
            data["actions"][action_id] = {
                "state": "reserved", "operation": str(action.get("operation") or ""),
                "reserved": reserved, "spent": {}, "reserved_at": _now(),
            }
            return self._save(data)

    def settle(self, action_id, receipt):
        """Record gross debits only. An unobserved debit retains the full reserve."""
        _check(isinstance(receipt, dict) and receipt.get("success", True) is True, "trial_receipt_invalid")
        spent = _amounts({name: receipt[name + "_spent"] for name in _RESOURCES
                          if receipt.get(name + "_spent") is not None})
        with self._locked() as data:
            row = data["actions"].get(action_id)
            _check(row and row["state"] != "released", "trial_action_not_reserved")
            _check(not receipt.get("operation") or receipt["operation"] == row["operation"],
                   "trial_receipt_mismatch")
            _check(all(row["spent"].get(name, n) == n for name, n in spent.items()), "trial_receipt_conflict")
            if row["state"] in {"settled", "partial"} and spent.items() <= row["spent"].items():
                return data["remaining"]
            row["spent"].update(spent)
            unknown = [k for k, n in row["reserved"].items() if n and k not in row["spent"]]
            row.update(state="partial" if unknown else "settled", unverified=unknown, settled_at=_now())
            # Persist an unexpected overrun before signalling it. Future reserves
            # fail even if the process exits before the error reaches the caller.
            remaining = self._save(data)
            _check(min(_available(data).values()) >= 0, "trial_budget_overrun")
            return remaining

    def release(self, action_id):
        """Caller has independently established that no submission occurred."""
        with self._locked() as data:
            row = data["actions"].get(action_id)
            _check(row and row["state"] in {"reserved", "released"}, "trial_action_not_releasable")
            if row["state"] == "released":
                return data["remaining"]
            row.update(state="released", released_at=_now())
            return self._save(data)
