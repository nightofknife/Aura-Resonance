"""Legacy and unified session logs share the existing outer text format."""
from pathlib import Path
import json
import subprocess
import sys

import pytest
import yaml

from tools.log_analyzer import parse_log_file, summarize_entries, resolve_log_file, run_cli
from scripts.release.validate_release import validate_logging_defaults


ROOT = Path(__file__).resolve().parents[2]


def line(message, level="INFO", cid="task-1"):
    return f"2026-10-28 20:43:59,123 - {level:<8} - [cid:{cid}] - AuraFramework - action.run:42 - {message}\n"


def test_old_and_unified_records_keep_tracebacks_and_context(tmp_path):
    path = tmp_path / "session.log"
    path.write_text(line("legacy record") + line(
        "[session:session-1 pid:13756 role:worker root:root-1 seq:23] failure", "ERROR"
    ) + "Traceback (most recent call last):\n  fixture.py:42\nValueError: failed\n", encoding="utf-8")
    entries, errors = parse_log_file(path)
    assert errors == 0 and len(entries) == 2
    assert entries[0].message == "legacy record" and entries[0].session_id is None
    entry = entries[1]
    assert (entry.session_id, entry.pid, entry.role, entry.root_cid, entry.sequence) == (
        "session-1", 13756, "worker", "root-1", 23)
    assert entry.message == "failure\nTraceback (most recent call last):\n  fixture.py:42\nValueError: failed"
    assert "[session:session-1" in entry.raw_lines[0]
    assert entry.to_dict()["sequence"] == 23


def test_context_does_not_fragment_repeated_message_summary(tmp_path):
    path = tmp_path / "aura_session_test.log"
    path.write_text("".join(line(f"[session:s pid:{i} role:worker root:r seq:{i}] same message")
                            for i in (1, 2)), encoding="utf-8")
    entries, errors = parse_log_file(path)
    summary = summarize_entries(path, entries, entries, unparsable_lines=errors, limit=10)
    assert summary["top_messages"] == [{"count": 2, "message": "same message"}]
    assert resolve_log_file(None, tmp_path) == path


def test_thread_and_process_instance_are_optional_and_preserved(tmp_path):
    path = tmp_path / "session.log"
    path.write_text(line("[session:s pid:13756 role:worker root:r seq:9 thread:3688 instance:13756-abcdef] ready")
                    + line("[session:s pid:13756 role:worker root:r seq:10] legacy context"), encoding="utf-8")
    entries, errors = parse_log_file(path)
    assert errors == 0 and len(entries) == 2
    assert entries[0].message == "ready"
    assert entries[0].thread_id == 3688
    assert entries[0].process_instance_id == "13756-abcdef"
    assert entries[0].to_dict()["thread_id"] == 3688
    assert entries[0].to_dict()["process_instance_id"] == "13756-abcdef"
    assert entries[1].thread_id is None and entries[1].process_instance_id is None


def test_incomplete_or_lookalike_context_remains_message(tmp_path):
    path = tmp_path / "session.log"
    message = "[session:partial pid:not-a-pid] original error"
    path.write_text(line(message), encoding="utf-8")
    entries, _ = parse_log_file(path)
    assert entries[0].message == message and entries[0].pid is None


def bridge_line(phase, seq=None, *, conn="conn-a", cid="child", root="root", op="snapshot", **fields):
    record = {"connection": conn, "pid": 123, "op": op, "phase": phase, "started_ms": 1000, **fields}
    if seq is not None:
        record["seq"] = seq
    return line(f"[session:s pid:101 role:worker root:{root} seq:1] [BridgeRPC] " + json.dumps(record), cid=cid)


def test_bridge_replay_restores_each_call_and_its_evidence(tmp_path, capsys):
    path = tmp_path / "rpc.log"
    first = {"choice": {"scene": "shop", "rows": [{"id": 3, "price": 50}], "obsolete": True}}
    path.write_text("".join((
        bridge_line("read", 1, result=first, frames={"frame": 88}, activity="a", duration_ms=1.5,
                    args={"command": "read"}, viewport={"generation": 1}, timeout_ms=3000, status="completed"),
        bridge_line("repeat", same_as=1, first_seq=2, last_seq=3, count=2, started_ms=1010,
                    samples=[[0, 3.2, "b", {"frame": 89}], [7, .5, "c", {"frame": 92}]]),
        # Sequence 5 completed first. Its result is the basis for the later receipt for request 4.
        bridge_line("read", 5, started_ms=1040, base_seq=1, changes=[[["choice", "obsolete"]],
                    [["choice", "rows", 0, "price"], 12]], status="completed"),
        bridge_line("read", 4, started_ms=1030, base_seq=5, changes=[[["choice", "rows", 0, "id"], 9]],
                    status="completed"),
        bridge_line("send", 6, op="click", started_ms=1050, args={"x": 12}, activity="d"),
        bridge_line("reply", 6, op="click", started_ms=1050, result={"position": [12, 5]},
                    frames={"completed_frame": 93}, status="completed", duration_ms=3.5, activity="d"),
        bridge_line("read", 1, conn="other", cid="other-child", root="other-root", result={"other": True}),
    )), encoding="utf8")
    assert run_cli(["--file", str(path), "--bridge-chain", "--cid", "root", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert not output["warnings"] and output["matched_calls"] == 6
    a, b, c, d, e, click = output["calls"]
    assert [call["seq"] for call in output["calls"]] == list(range(1, 7))
    assert a["result"] == b["result"] == c["result"] == first
    assert [b["activity"], b["started_ms"], b["duration_ms"], b["frames"]] == ["b", 1010, 3.2, {"frame": 89}]
    assert [c["activity"], c["started_ms"], c["duration_ms"], c["frames"]] == ["c", 1017, .5, {"frame": 92}]
    assert b["args"] == c["args"] == {"command": "read"} and c["viewport"] == {"generation": 1}
    assert b["same_as"] == 1 and c["timeout_ms"] == 3000 and c["receipt_line"] == 2
    assert d["result"] == {"choice": {"scene": "shop", "rows": [{"id": 9, "price": 12}]}}
    assert e["result"] == {"choice": {"scene": "shop", "rows": [{"id": 3, "price": 12}]}}
    assert click["send_line"] == 5 and click["receipt_line"] == 6
    assert click["kind"] == "write" and click["args"] == {"x": 12}
    assert click["result"] == {"position": [12, 5]} and click["frames"] == {"completed_frame": 93}
    assert all(not call["issues"] for call in output["calls"])
    assert run_cli(["--file", str(path), "--bridge-chain", "--cid", "child", "--limit", "1"]) == 0
    text = capsys.readouterr().out
    assert "showing 1 of 6" in text and "conn-a#1" in text and "scene=shop" in text


def test_incomplete_rpc_records_never_assume_success_or_a_different_connections_baseline(tmp_path, capsys):
    path = tmp_path / "incomplete.log"
    path.write_text("".join((
        bridge_line("send", 1, op="click", args={"x": 1}),
        bridge_line("reply", 2, op="drag", status="error", code="input_result_unknown", wire_status="unknown"),
        bridge_line("read", 1, conn="other", result={"state": "ready"}, status="completed"),
        bridge_line("read", 3, base_seq=1, changes=[[["state"], "ok"]], status="completed"),
        bridge_line("repeat", same_as=3, first_seq=4, last_seq=4, count=1, samples=[[0, 1, "p", {}]]),
        bridge_line("repeat", same_as=8, first_seq=9, last_seq=9, count=1, samples=[[0, 1, "q", {}]]),
        line("[BridgeRPC] {"),
    )), encoding="utf8")
    assert run_cli(["--bridge-chain", "--file", str(path), "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    calls = {call["seq"]: call for call in output["calls"] if call["connection"] == "conn-a"}
    assert calls[1]["status"] == "unconfirmed" and "missing receipt" in calls[1]["issues"]
    assert "args" not in calls[2] and calls[2]["wire_status"] == "unknown" and "missing send" in calls[2]["issues"]
    for seq in (3, 4, 9):
        assert "result" not in calls[seq] and calls[seq]["issues"]
    assert calls[4]["activity"] == "p" and calls[9]["frames"] == {}
    assert output["warnings"][0]["line"] == 7


def test_shipped_retention_defaults_match_supported_runtime_options():
    text = (ROOT / "packaging/templates/config.yaml").read_text(encoding="utf-8")
    validate_logging_defaults(text)
    config = yaml.safe_load(text)
    assert config["logging"] == {"log_dir": "logs"}
    config["observability"]["runs"]["retention_hours"] = 1
    with pytest.raises(ValueError, match="retention_hours"):
        validate_logging_defaults(yaml.safe_dump(config))


def test_lightweight_logging_imports_do_not_require_qt_or_runtime():
    code = '''
import importlib.abc
import sys
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'PySide6', 'shiboken6', 'cv2', 'numpy', 'onnxruntime'}:
            raise AssertionError('Heavy import: ' + fullname)
        return None
sys.meta_path.insert(0, Guard())
from packages.aura_core.observability.logging import coordinator, transport, stream_capture
assert callable(coordinator.start_session)
'''
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
