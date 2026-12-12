from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


LOG_LINE_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) - "
    r"(?P<level>[A-Z]+)\s* - "
    r"\[cid:(?P<cid>[^\]]*)\] - "
    r"(?P<logger>.*?) - "
    r"(?P<callsite>.*?) - "
    r"(?P<message>.*)$"
)
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S,%f"
SESSION_CONTEXT_RE = re.compile(
    r"^\[session:(?P<session_id>[^\s\]]+) pid:(?P<pid>\d+) "
    r"role:(?P<role>[^\s\]]+) root:(?P<root_cid>[^\s\]]+) "
    r"seq:(?P<sequence>\d+)(?: thread:(?P<thread_id>\d+) "
    r"instance:(?P<process_instance_id>[^\s\]]+))?\]\s?"
)
LIKELY_ISSUE_TERMS = (
    "error",
    "exception",
    "traceback",
    "failed",
    "failure",
    "timeout",
    "timed out",
    "cannot",
    "unable",
)


@dataclass(frozen=True)
class ParsedLogEntry:
    timestamp: datetime
    level: str
    cid: str
    logger_name: str
    callsite: str
    message: str
    line_number: int
    raw_lines: tuple[str, ...]
    session_id: str | None = None
    pid: int | None = None
    role: str | None = None
    root_cid: str | None = None
    sequence: int | None = None
    thread_id: int | None = None
    process_instance_id: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "timestamp": self.timestamp.isoformat(timespec="milliseconds"),
            "level": self.level,
            "cid": self.cid,
            "logger_name": self.logger_name,
            "callsite": self.callsite,
            "message": self.message,
            "line_number": self.line_number,
            "raw_lines": list(self.raw_lines),
            "session_id": self.session_id,
            "pid": self.pid,
            "role": self.role,
            "root_cid": self.root_cid,
            "sequence": self.sequence,
            "thread_id": self.thread_id,
            "process_instance_id": self.process_instance_id,
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Analyze Aura plain-text session logs and surface likely issues."
    )
    parser.add_argument(
        "--file",
        type=Path,
        help="Explicit log file path. If omitted, the latest session log under logs/ is used.",
    )
    parser.add_argument(
        "--logs-dir",
        type=Path,
        default=REPO_ROOT / "logs",
        help="Directory used when resolving the latest log. Defaults to <repo>/logs.",
    )
    parser.add_argument(
        "--level",
        action="append",
        default=[],
        help="Filter by log level. Repeat the flag to include multiple levels.",
    )
    parser.add_argument("--cid", help="Filter by correlation id.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--bridge-chain", action="store_true",
                      help="Replay BridgeRPC reads, sends and receipts. --cid also includes children of a root task.")
    mode.add_argument("--startup", action="store_true",
                      help="Summarize desktop startup timings from --file or the latest --limit session logs.")
    parser.add_argument("--keyword", help="Case-insensitive keyword filter on log message text.")
    parser.add_argument(
        "--limit",
        type=int,
        help="Maximum entries shown (default 20, or all calls for --bridge-chain --json).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON instead of human-readable text.",
    )
    return parser


def _session_logs(explicit_file: Path | None, logs_dir: Path) -> list[Path]:
    if explicit_file is not None:
        file_path = explicit_file.expanduser().resolve()
        if not file_path.is_file():
            raise FileNotFoundError(f"Log file not found: {file_path}")
        return [file_path]

    log_dir = logs_dir.expanduser().resolve()
    if not log_dir.is_dir():
        raise FileNotFoundError(f"Log directory not found: {log_dir}")

    candidates = sorted(
        log_dir.glob("aura_session_*.log"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"No session logs found under: {log_dir}")
    return candidates


def resolve_log_file(explicit_file: Path | None, logs_dir: Path) -> Path:
    return _session_logs(explicit_file, logs_dir)[0]


def parse_log_file(file_path: Path) -> tuple[list[ParsedLogEntry], int]:
    entries: list[ParsedLogEntry] = []
    unparsable_lines = 0

    current_match: re.Match[str] | None = None
    current_lines: list[str] = []
    current_line_number = 0

    def flush_current() -> None:
        nonlocal current_match, current_lines, current_line_number
        if current_match is None:
            return
        timestamp = datetime.strptime(current_match.group("timestamp"), TIMESTAMP_FORMAT)
        message = current_match.group("message")
        context = SESSION_CONTEXT_RE.match(message)
        metadata = context.groupdict() if context else {}
        if context:
            message = message[context.end():]
        message_lines = [message]
        if current_lines:
            message_lines.extend(current_lines[1:])
        entries.append(
            ParsedLogEntry(
                timestamp=timestamp,
                level=current_match.group("level").strip(),
                cid=current_match.group("cid").strip() or "-",
                logger_name=current_match.group("logger").strip(),
                callsite=current_match.group("callsite").strip(),
                message="\n".join(part.rstrip("\r\n") for part in message_lines).strip(),
                line_number=current_line_number,
                raw_lines=tuple(current_lines),
                session_id=metadata.get("session_id"),
                pid=int(metadata["pid"]) if context else None,
                role=metadata.get("role"),
                root_cid=metadata.get("root_cid"),
                sequence=int(metadata["sequence"]) if context else None,
                thread_id=int(metadata["thread_id"]) if metadata.get("thread_id") else None,
                process_instance_id=metadata.get("process_instance_id"),
            )
        )
        current_match = None
        current_lines = []
        current_line_number = 0

    with open(file_path, "r", encoding="utf-8", errors="replace") as handle:
        for index, raw_line in enumerate(handle, start=1):
            line = raw_line.rstrip("\r\n")
            match = LOG_LINE_RE.match(line)
            if match:
                flush_current()
                current_match = match
                current_lines = [line]
                current_line_number = index
                continue

            if current_match is None:
                if line.strip():
                    unparsable_lines += 1
                continue

            current_lines.append(line)

    flush_current()
    return entries, unparsable_lines


def normalize_levels(level_values: Iterable[str]) -> set[str]:
    normalized: set[str] = set()
    for value in level_values:
        for item in str(value).split(","):
            item = item.strip().upper()
            if item:
                normalized.add(item)
    return normalized


def filter_entries(
    entries: Sequence[ParsedLogEntry],
    *,
    levels: set[str] | None = None,
    cid: str | None = None,
    keyword: str | None = None,
) -> list[ParsedLogEntry]:
    keyword_lower = keyword.lower() if keyword else None
    target_cid = cid.strip() if cid else None

    filtered: list[ParsedLogEntry] = []
    for entry in entries:
        if levels and entry.level.upper() not in levels:
            continue
        if target_cid and entry.cid != target_cid:
            continue
        if keyword_lower and keyword_lower not in entry.message.lower():
            continue
        filtered.append(entry)
    return filtered


def is_likely_issue(entry: ParsedLogEntry) -> bool:
    if entry.level.upper() in {"WARNING", "ERROR", "CRITICAL"}:
        return True
    message_lower = entry.message.lower()
    return any(term in message_lower for term in LIKELY_ISSUE_TERMS)


def summarize_entries(
    file_path: Path,
    entries: Sequence[ParsedLogEntry],
    matched_entries: Sequence[ParsedLogEntry],
    *,
    unparsable_lines: int,
    limit: int,
) -> dict[str, object]:
    counts_by_level = Counter(entry.level for entry in entries)
    top_messages = Counter(entry.message.splitlines()[0] for entry in matched_entries if entry.message).most_common(10)
    likely_issues = [entry for entry in matched_entries if is_likely_issue(entry)]
    unique_cids = sorted({entry.cid for entry in entries if entry.cid and entry.cid != "-"})

    return {
        "file": str(file_path),
        "total_entries": len(entries),
        "matched_entries": len(matched_entries),
        "unparsable_lines": unparsable_lines,
        "counts_by_level": dict(sorted(counts_by_level.items())),
        "first_timestamp": entries[0].timestamp.isoformat(timespec="milliseconds") if entries else None,
        "last_timestamp": entries[-1].timestamp.isoformat(timespec="milliseconds") if entries else None,
        "unique_cids": unique_cids,
        "top_messages": [{"count": count, "message": message} for message, count in top_messages],
        "likely_issue_count": len(likely_issues),
        "likely_issues": [entry.to_dict() for entry in likely_issues[:limit]],
        "matches": [entry.to_dict() for entry in matched_entries[:limit]],
    }


def format_summary_text(summary: dict[str, object], *, levels: set[str], cid: str | None, keyword: str | None) -> str:
    counts_by_level = summary["counts_by_level"]
    counts_text = ", ".join(
        f"{level}={count}" for level, count in counts_by_level.items()
    ) if counts_by_level else "none"
    filters: list[str] = []
    if levels:
        filters.append(f"levels={','.join(sorted(levels))}")
    if cid:
        filters.append(f"cid={cid}")
    if keyword:
        filters.append(f"keyword={keyword}")

    lines = [
        f"Log file: {summary['file']}",
        f"Time range: {summary['first_timestamp']} -> {summary['last_timestamp']}",
        f"Entries: {summary['total_entries']} parsed, {summary['unparsable_lines']} unparsable lines",
        f"Counts by level: {counts_text}",
        f"Matched entries: {summary['matched_entries']}"
        + (f" ({'; '.join(filters)})" if filters else ""),
        f"Unique cids: {len(summary['unique_cids'])}",
        f"Likely issues: {summary['likely_issue_count']}",
    ]

    top_messages = summary["top_messages"]
    if top_messages:
        lines.append("")
        lines.append("Top repeated messages:")
        for item in top_messages:
            lines.append(f"- {item['count']}x {item['message']}")

    likely_issues = summary["likely_issues"]
    if likely_issues:
        lines.append("")
        lines.append("Likely issue samples:")
        for item in likely_issues:
            message = str(item["message"]).splitlines()[0]
            lines.append(
                f"- L{item['line_number']} {item['timestamp']} {item['level']} cid={item['cid']} {message}"
            )

    matches = summary["matches"]
    if matches:
        lines.append("")
        lines.append("Matched entries:")
        for item in matches:
            message = str(item["message"]).splitlines()[0]
            lines.append(
                f"- L{item['line_number']} {item['timestamp']} {item['level']} cid={item['cid']} {message}"
            )

    return "\n".join(lines)


def _bridge_patch(value, path, replacement):
    """Copy only branches on the changed path. A missing replacement deletes a dict key."""
    if not path:
        if not replacement:
            raise ValueError("cannot delete the result root")
        return replacement[0]
    key = path[0]
    if isinstance(value, dict) and isinstance(key, str):
        updated = value.copy()
    elif isinstance(value, list) and type(key) is int and 0 <= key < len(value):
        updated = value.copy()
    else:
        raise ValueError("invalid change path")
    if len(path) == 1 and not replacement:
        if not isinstance(value, dict):
            raise ValueError("unexpected array deletion")
        del updated[key]
    elif len(path) == 1:
        updated[key] = replacement[0]
    else:
        updated[key] = _bridge_patch(value[key], path[1:], replacement)
    return updated


def _restore_bridge_results(calls):
    """A concurrent read may refer to a *higher* wire sequence which completed first."""
    children = defaultdict(list)
    ready = deque()
    for key, call in calls.items():
        reference = call.get("same_as", call.get("base_seq"))
        if reference is None:
            ready.append(key)
            continue
        parent_key = (key[0], reference)
        parent = calls.get(parent_key)
        if (not parent or parent["kind"] != "read" or parent["op"] != call["op"]
                or parent["cid"] != call["cid"] or parent["root_cid"] != call["root_cid"]):
            call["issues"].append("missing or mismatched read baseline")
            ready.append(key)
        else:
            children[parent_key].append(key)

    while ready:
        key = ready.popleft()
        parent = calls[key]
        for child_key in children.pop(key, ()):
            child = calls[child_key]
            if "same_as" in child or child.get("same_request"):
                for field in ("args", "viewport", "timeout_ms", "process_created", "host_instance"):
                    if field in parent:
                        child[field] = parent[field]
            if "result" not in parent:
                child["issues"].append("baseline result unavailable")
            else:
                result = parent["result"]
                try:
                    for change in child.get("changes", ()):
                        if not isinstance(change, list) or len(change) not in (1, 2) or not isinstance(change[0], list):
                            raise ValueError("invalid change")
                        result = _bridge_patch(result, change[0], change[1:])
                    child["result"] = result
                except (KeyError, TypeError, ValueError, RecursionError):
                    child["issues"].append("invalid changes for baseline")
            ready.append(child_key)
    for dependents in children.values():
        for key in dependents:
            calls[key]["issues"].append("cyclic read baseline")


def _bridge_receipts(record):
    if type(record.get("started_ms")) is not int:
        raise ValueError("missing or invalid start time")
    if record["phase"] != "repeat":
        if record["phase"] not in {"send", "reply", "read"} or type(record.get("seq")) is not int:
            raise ValueError("invalid phase or sequence")
        if "frames" in record and not isinstance(record["frames"], dict):
            raise ValueError("invalid frame counters")
        yield record
        return

    first, last, samples = record["first_seq"], record["last_seq"], record["samples"]
    if (type(first) is not int or type(last) is not int or type(record["same_as"]) is not int
            or not isinstance(samples, list) or not samples
            or last - first + 1 != len(samples) or record["count"] != len(samples)):
        raise ValueError("inconsistent repeat range or missing samples")
    for offset, sample in enumerate(samples):
        delta, duration, activity, frames = sample
        if type(delta) is not int or not isinstance(frames, dict):
            raise ValueError(f"invalid repeat sample for sequence {first + offset}")
        yield {"phase": "repeat", "op": record["op"], "seq": first + offset, "same_as": record["same_as"],
               "started_ms": record["started_ms"] + delta, "duration_ms": duration,
               "activity": activity, "frames": frames, "status": "completed"}


def replay_bridge_calls(entries):
    calls = {}
    warnings = []
    for entry in entries:
        if not entry.message.startswith("[BridgeRPC] "):
            continue
        try:
            record = json.loads(entry.message[len("[BridgeRPC] "):])
            connection, op = record["connection"], record["op"]
            if not isinstance(connection, str) or not connection or not isinstance(op, str):
                raise ValueError("missing connection or operation")
            for evidence in _bridge_receipts(record):
                key = (connection, evidence["seq"])
                phase = evidence["phase"]
                call = calls.setdefault(key, {
                    "connection": connection, "seq": key[1], "op": op, "pid": record.get("pid"),
                    "cid": entry.cid, "root_cid": entry.root_cid,
                    "kind": "read" if phase in {"read", "repeat"} else "write",
                    "status": "unconfirmed", "issues": [],
                })
                line_field = "send_line" if phase == "send" else "receipt_line"
                if line_field in call or op != call["op"]:
                    call["issues"].append(f"conflicting {phase} at line {entry.line_number}")
                    continue
                call[line_field] = entry.line_number
                call[line_field.replace("line", "level")] = entry.level
                if phase != "send":
                    call["receipt_phase"] = phase
                for field in ("started_ms", "duration_ms", "activity", "args", "viewport", "timeout_ms", "process_created", "host_instance",
                              "frames", "status", "result", "code", "message", "wire_status", "base_seq",
                              "changes", "same_as", "same_request", "oversized_request_bytes"):
                    if field in evidence:
                        call[field] = evidence[field]
                if phase != "send":
                    if "base_seq" in evidence and (type(evidence["base_seq"]) is not int
                                                   or not isinstance(evidence.get("changes"), list)):
                        call.pop("base_seq")
                        call["issues"].append("invalid read baseline or changes")
                    if evidence.get("status") == "completed" and not any(
                            name in evidence for name in ("same_as", "base_seq", "result")):
                        call["issues"].append("receipt result unavailable")
        except (ValueError, TypeError, KeyError) as exc:
            warnings.append({"line": entry.line_number, "reason": str(exc)})

    for call in calls.values():
        if call["kind"] == "write" and "send_line" not in call:
            call["issues"].append("missing send")
        if "receipt_line" not in call:
            call["issues"].append("missing receipt")
    _restore_bridge_results(calls)
    previous = {}
    for (connection, seq), call in sorted(calls.items()):
        expected = previous.get(connection, 0) + 1
        if seq > expected:
            call["issues"].append(f"missing evidence for sequence {expected}..{seq - 1}")
        previous[connection] = seq
    return sorted(calls.values(), key=lambda call: (
        call.get("started_ms", 0), call["connection"], call["seq"],
    )), warnings


def _bridge_details(call):
    result = call.get("result") or {}
    args = call.get("args") or {}
    parts = []
    if args and isinstance(args, dict):
        command = args.get("command")
        if command:
            parts.append(str(command))
        elif call["kind"] == "write":
            parts.append(json.dumps(args, ensure_ascii=False, separators=(",", ":"))[:70])
    if isinstance(result, dict):
        for key, body in result.items():
            if isinstance(body, dict):
                parts.extend(f"{field}={body[field]}" for field in ("scene", "kind", "status", "wait_reason")
                             if body.get(field))
            elif key in {"state", "host_state", "error"} and body:
                parts.append(f"{key}={body}")
    if call.get("code"):
        parts.append(str(call["code"]))
    return " ".join(parts)[:120]


def _show_bridge_chain(file_path, entries, args, levels):
    calls, warnings = replay_bridge_calls(entries)
    matches = [call for call in calls if
               (not args.cid or args.cid in (call["cid"], call["root_cid"]))
               and (not levels or levels.intersection((call.get("send_level"), call.get("receipt_level"))))
               and (not args.keyword or args.keyword.lower() in json.dumps(call, ensure_ascii=False).lower())]
    shown = matches[:args.limit]
    if args.json:
        print(json.dumps({"file": str(file_path), "matched_calls": len(matches), "calls": shown,
                          "warnings": warnings}, ensure_ascii=False, indent=2))
        return
    print(f"{file_path}\nBridge calls: showing {len(shown)} of {len(matches)}")
    print("Start (local)  Connection / seq  CID  Kind  Operation  Status  Duration (ms)  Evidence lines  Frames  Details")
    for call in shown:
        try:
            at = datetime.fromtimestamp(call["started_ms"] / 1000).strftime("%H:%M:%S.%f")[:-3]
        except (OverflowError, OSError, ValueError):
            at = str(call["started_ms"])
        status = call.get("wire_status") or call["status"]
        issue = " | " + ", ".join(call["issues"]) if call["issues"] else ""
        frames = ",".join(f"{key}={value}" for key, value in (call.get("frames") or {}).items())
        source = str(call.get("receipt_line", "?"))
        if call["kind"] == "write":
            source = f"{call.get('send_line', '?')}->{source}"
        print(f"{at}  {call['connection']}#{call['seq']}  {call['cid']}  {call['kind']}  {call['op']}  "
              f"{status}  {call.get('duration_ms', '?')}  {source}  {frames or '-'}  {_bridge_details(call)}{issue}")
    for warning in warnings:
        print(f"L{warning['line']} unreadable bridge evidence: {warning['reason']}")


def run_cli(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.limit is None and not (args.bridge_chain and args.json):
        args.limit = 20
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be greater than 0")

    levels = normalize_levels(args.level)

    try:
        if args.startup:
            from tools.desktop_startup_report import format_startup_report, summarize_startups

            paths = _session_logs(args.file, args.logs_dir)[:args.limit]
            report = summarize_startups(paths)
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_startup_report(report))
            return 0
        file_path = resolve_log_file(args.file, args.logs_dir)
        entries, unparsable_lines = parse_log_file(file_path)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.bridge_chain:
        _show_bridge_chain(file_path, entries, args, levels)
        return 0

    matched_entries = filter_entries(
        entries,
        levels=levels or None,
        cid=args.cid,
        keyword=args.keyword,
    )
    summary = summarize_entries(
        file_path,
        entries,
        matched_entries,
        unparsable_lines=unparsable_lines,
        limit=args.limit,
    )

    if args.json:
        print(
            json.dumps(
                {
                    "filters": {
                        "levels": sorted(levels),
                        "cid": args.cid,
                        "keyword": args.keyword,
                        "limit": args.limit,
                    },
                    "summary": summary,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(format_summary_text(summary, levels=levels, cid=args.cid, keyword=args.keyword))
    return 0


def main() -> None:
    raise SystemExit(run_cli())


if __name__ == "__main__":
    main()
