"""Eternal Scuffle GUI persistence, progress isolation and result contracts."""


from packages.resonance_desktop_host.bridge import RunnerBridge
from packages.resonance_desktop.logic import (
    ETERNAL_SCUFFLE_PROGRESS_EVENT, ETERNAL_SCUFFLE_PROGRESS_SCHEMA,
    PC_ETERNAL_SCUFFLE_TASK_REF, TRADE_PROGRESS_EVENT, TRADE_PROGRESS_SCHEMA,
)


def test_bridge_rejects_stale_wrong_schema_duplicate_and_non_integer_sequence():
    bridge = RunnerBridge(runner_factory=lambda: None)
    bridge._current_cid = "active"
    bridge._current_item = {"task_ref": PC_ETERNAL_SCUFFLE_TASK_REF}
    received, trade = [], []
    bridge.on("eternalScuffleProgress", received.append)
    bridge.on("tradeProgress", trade.append)
    def event(**overrides):
        payload = {"schema": ETERNAL_SCUFFLE_PROGRESS_SCHEMA, "cid": "active", "sequence": 1}
        payload.update(overrides)
        return {"name": ETERNAL_SCUFFLE_PROGRESS_EVENT, "payload": payload}
    bridge._consume_events([event(cid="old"), event(schema="v0"), event(sequence=True), event(), event(), event(sequence=0), event(sequence=2)])
    assert [row["payload"]["sequence"] for row in received] == [1, 2]
    bridge._consume_events([{"name": TRADE_PROGRESS_EVENT, "payload": {"schema": TRADE_PROGRESS_SCHEMA, "cid": "active"}}])
    assert len(trade) == 1
    bridge._reset_current()
    bridge._consume_events([event(sequence=3)])
    assert len(received) == 2
