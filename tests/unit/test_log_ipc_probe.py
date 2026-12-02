import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


def test_log_ipc_probe_records_host_and_worker_flushes(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-m", "tools", "diagnostics", "log-ipc", "--output-dir", str(tmp_path)],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=80,
    )
    reports = list(tmp_path.glob("*.zip"))
    assert len(reports) == 1, result.stderr
    with ZipFile(reports[0]) as report:
        traces = {
            role: [json.loads(line) for name in report.namelist()
                   if name.startswith(role + "-") and name.endswith(".jsonl")
                   for line in report.read(name).splitlines()]
            for role in ("launcher", "runner_host", "worker")
        }
    assert result.returncode == 0, traces
    assert [sum(row["event"] == "marker.flush" and row["ok"] for row in rows)
            for rows in traces.values()] == [1, 1, 3]
    assert sum(row["event"] == "worker.result" and row["ack"]
               for row in traces["runner_host"]) == 3
