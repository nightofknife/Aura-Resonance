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


def test_opening_reward_only_enriches_the_active_loop_entry_and_survives_same_stage_updates():
    from packages.resonance_desktop_host.bridge import DEEP_DIVE_OPENING_PROGRESS_EVENT
    from packages.resonance_desktop.logic import DEEP_DIVE_LOOP_PROGRESS_EVENT, PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF

    host = RunnerBridge()
    host._current_cid = "loop"
    host._current_item = {"task_ref": PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF}
    seen = []
    host.on("deepDiveLoopProgress", lambda event: seen.append(event["payload"]))

    def outer(seq, cycle="cycle-1", stage="entry"):
        return {"name": DEEP_DIVE_LOOP_PROGRESS_EVENT, "payload": dict(schema="resonance_pc.deep_dive_loop.v1",
            cid="loop", cycle_cid=cycle, stage=stage, status="running", sequence=seq)}

    def child(seq, cid="entry-1", owner="cycle-1"):
        return {"name": DEEP_DIVE_OPENING_PROGRESS_EVENT, "payload": dict(schema="resonance_pc.deep_dive_opening.v1",
            cid=cid, parent_cid=owner, sequence=seq, reward=dict(owner_id=owner, options=[{"id": 89500080}]))}

    host._consume_events([outer(1), child(1), child(1), child(2, cid="wrong"), child(2, owner="old-cycle"),
                          outer(2), outer(3, stage="single"), child(3), outer(4, cycle="cycle-2"), child(4)])
    assert [(r["sequence"], r.get("opening_sequence")) for r in seen] == [(1,None),(1,1),(2,1),(3,None),(4,None)]
    assert seen[1]["opening_reward"]["options"] == [{"id": 89500080}]
    host.close()
