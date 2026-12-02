"""Deep-dive task wiring preserves existing entry points and business status."""

from packages.resonance_desktop_host.bridge import RunnerBridge, DEEP_DIVE_PLANNED_RUN_PROGRESS_EVENT
from packages.resonance_desktop.logic import (
    PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF,
    PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF,
)


def test_planned_run_bridge_ignores_stale_foreign_and_duplicate_events():
    bridge = RunnerBridge()
    bridge._current_cid = "current"
    bridge._current_item = {"task_ref": PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF}
    events = []
    bridge.on("deepDivePlannedRunProgress", events.append)

    def event(cid, sequence, schema="resonance_pc.deep_dive_planned_run.v1"):
        return {"name": DEEP_DIVE_PLANNED_RUN_PROGRESS_EVENT,
                "payload": {"cid": cid, "sequence": sequence, "schema": schema, "phase": "scan_turn"}}

    bridge._consume_events([event("foreign", 9), event("current", 1), event("current", 1),
                            event("current", 0), event("current", 2, "wrong"), event("current", 2)])
    assert [row["payload"]["sequence"] for row in events] == [1, 2]
    bridge._current_item = {"task_ref": PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF}
    bridge._consume_events([event("current", 3)])
    assert len(events) == 2
    bridge.close()
