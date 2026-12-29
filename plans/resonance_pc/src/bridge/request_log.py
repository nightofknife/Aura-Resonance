"""Session-local evidence for bridge calls. Only consecutive read receipts can coalesce."""
from __future__ import annotations

import json
import threading
import time
from uuid import uuid4

from packages.aura_core.observability.logging.core_logger import current_cid, logger
from packages.aura_core.observability.runtime_trace import current_activity_id, current_root_cid, redact_protocol_fields


def _read_only(op, args):
    return op in {"status", "deep_dive_board", "combat_snapshot", "island_inventory",
                  "warehouse_inventory", "player_characters", "recruit_history", "prison_snapshot",
                  "bstower_snapshot", "witches_snapshot"} or (
        op == "island_placement" and args.get("command") == "status"
    ) or (
        op == "island_shop" and args.get("command") in {"status", "instances", "page"}
    ) or (
        op == "deep_dive_choice" and args.get("command") == "read" and args.get("event_trace") != "stop"
    )


def _outcome(op, result):
    # Keep protocol and business status distinct: a completed RPC can return "blocked".
    omit = {"session", "cache_root", "frame", "completed_frame", "last_tick"}
    if op not in {"hello", "prepare_host", "status"}:
        omit.add("capabilities")  # Advertised by the handshake.
    if op == "recruit_history":
        omit.add("recruit")
    if op in {"prison_snapshot", "prison_action"}:
        omit.add("prison")
    # Some callers consume fields from the returned snapshot in place.
    fields = redact_protocol_fields({k: v for k, v in result.items() if k not in omit})
    if op in {"prison_snapshot", "prison_action"} and isinstance(result.get("prison"), dict):
        fields["prison"] = {k: result["prison"][k] for k in ("section", "status", "reason") if k in result["prison"]}
    for key in ("combat", "witches"):
        if isinstance(fields.get(key), dict):
            fields[key].pop("battle_frame", None)
    if op == "warehouse_inventory" and isinstance(fields.get("warehouse"), dict):
        for category in ("items", "materials", "equipment"):
            section = fields["warehouse"].get(category)
            if isinstance(section, dict):
                section.pop("rows", None)
    if op == "player_characters" and isinstance(fields.get("characters"), dict):
        fields["characters"].pop("rows", None)
    return fields


def _changes(old, new, path=()):
    """Each entry sets a path to its value. A path without a value removes that key."""
    if old is new:
        return
    if type(old) is type(new) and isinstance(old, dict):
        for key in old.keys() - new.keys():
            yield [(*path, key)]
        for key, value in new.items():
            if key not in old:
                yield [(*path, key), value]
            else:
                yield from _changes(old[key], value, (*path, key))
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for index, (before, after) in enumerate(zip(old, new)):
            yield from _changes(before, after, (*path, index))
    elif type(old) is not type(new) or old != new:
        yield [path, new]


class BridgeRequestLog:
    def __init__(self, pid, max_message_bytes):
        self.pid = pid
        self.max_message_bytes = max_message_bytes
        # The wire session is an ownership credential. Use an independent log identifier.
        self.connection = uuid4().hex[:16]
        self.lock = threading.Lock()
        self.previous = None
        self.last_seq = 0
        self.anchor_seq = 0
        self.repeats = []
        self.baselines = {}

    def _emit(self, context, record, *, failed=False):
        emit = logger.warning if failed else logger.info
        emit("[BridgeRPC] %s", json.dumps({"connection": self.connection, "pid": self.pid, **record},
             ensure_ascii=False, separators=(",", ":")), extra={"cid": context[0], "root_cid": context[1]})

    def _flush(self):
        if self.repeats:
            start = self.repeats[0][0]
            self._emit(self.previous[0], {
                "phase": "repeat", "same_as": self.anchor_seq, "op": self.previous[1],
                "first_seq": self.last_seq - len(self.repeats) + 1, "last_seq": self.last_seq,
                "count": len(self.repeats), "started_ms": start,
                "samples": [[at - start, duration, activity_id, frames]
                            for at, duration, activity_id, frames in self.repeats],
            })
        self.repeats.clear()

    def flush(self):
        with self.lock:
            self._flush()

    def begin(self, request):
        op, args = request["op"], request["args"]
        context = (current_cid(), current_root_cid())
        parameters = redact_protocol_fields({k: request[k] for k in
            ("args", "viewport", "timeout_ms", "host_instance", "process_created") if k in request})
        if op == "prison_action":
            # Character IDs, employee lists, cart contents and journal tokens belong only to user-data.
            parameters["args"] = {k: args[k] for k in ("command", "panel") if k in args}
        encoded = json.dumps(parameters, sort_keys=True, separators=(",", ":"))
        if len(encoded) > self.max_message_bytes:
            parameters = {"oversized_request_bytes": len(encoded)}
            encoded = str(len(encoded))
        key = (context, op, encoded)
        read = _read_only(op, args)
        start = time.time_ns() // 1_000_000
        operation_id = current_activity_id()
        with self.lock:
            if not read or (self.previous is not None and self.previous != key):
                self._flush()
                self.previous = None
            if not read:
                self._emit(context, {"phase": "send", "seq": request["sequence"], "op": op,
                                     "started_ms": start, "activity": operation_id, **parameters})
        return key, parameters, read, start, time.monotonic_ns(), operation_id

    def finish(self, request, call, reply, error=None):
        key, parameters, read, start, tick, operation_id = call
        context = key[0]
        op, seq = request["op"], request["sequence"]
        elapsed = round((time.monotonic_ns() - tick) / 1_000_000, 2)
        result = reply.get("result") if isinstance(reply, dict) and error is None else None
        result = result if isinstance(result, dict) else {}
        outcome = _outcome(op, result)
        # Frame counters are provenance, not a new workflow stage. Retain them per poll.
        frames = {k: result[k] for k in ("frame", "completed_frame", "last_tick") if k in result}
        combat = result.get("combat")
        if isinstance(combat, dict) and "battle_frame" in combat:
            frames["battle_frame"] = combat["battle_frame"]
        with self.lock:
            baseline = self.baselines.get(op) if read else None
            changes = None
            if error is None and baseline is not None and baseline[0] == context and baseline[1] < seq:
                changes = list(_changes(baseline[2], outcome))
            if read and error is None and self.previous == key and changes == [] and seq == self.last_seq + 1:
                self.last_seq = seq
                self.repeats.append((start, elapsed, operation_id, frames))
                if len(self.repeats) >= 32 or start - self.repeats[0][0] >= 5000:
                    self._flush()
                return
            self._flush()
            self.previous = key if read and error is None else None
            self.anchor_seq = self.last_seq = seq
            row = {"phase": "read" if read else "reply", "seq": seq, "op": op,
                   "started_ms": start, "duration_ms": elapsed, "activity": operation_id}
            if changes is not None and key == baseline[3]:
                row["same_request"] = True
            elif read:
                row.update(parameters)
            if error is None:
                row["status"] = "completed"
                if changes is None:
                    row["result"] = outcome
                else:
                    row.update(base_seq=baseline[1], changes=changes)
                if read:
                    self.baselines[op] = (context, seq, outcome, key)
                if frames:
                    row["frames"] = frames
            else:
                row.update(status="error", code=getattr(error, "code", type(error).__name__),
                           message=str(error)[:500])
                wire_status = getattr(error, "detail", {}).get("status")
                if wire_status in ("rejected", "unknown"):
                    row["wire_status"] = wire_status
            self._emit(context, row, failed=error is not None)
