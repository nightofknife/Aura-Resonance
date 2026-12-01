"""Track action claims and confirmed receipts for a single freight run."""

from __future__ import annotations

from dataclasses import dataclass
import json
from uuid import uuid4


class FreightJournalError(RuntimeError):
    def __init__(self, code, key):
        self.code = code
        self.detail = dict(zip(("run_id", "segment", "visit", "action", "batch"), key))
        super().__init__(f"{code}: {self.detail}")


@dataclass
class _ActionClaim:
    intent: str
    receipt: str | None = None
    running: bool = True


class FreightActionJournal:
    def __init__(self):
        self.run_id = uuid4().hex
        self._actions: dict[tuple[int, int], dict[tuple[str, int], _ActionClaim]] = {}

    def latest_action(self, segment, visit, *, prefix):
        """Return the highest batch as (action, batch, confirmed), with newest claim breaking ties."""
        actions = self._actions.get((segment, visit), {})
        latest = max(
            (key for key in reversed(actions) if key[0].startswith(prefix)),
            key=lambda key: key[1],
            default=None,
        )
        if latest is None:
            return None
        action, batch = latest
        return action, batch, actions[latest].receipt is not None

    def release_unsubmitted(self, segment, visit, action, *, batch=0):
        """Release the claim after the caller confirms refusal before submission."""
        actions = self._actions.get((segment, visit), {})
        action_key = (action, batch)
        claim = actions.get(action_key)
        if claim is not None and not claim.running and claim.receipt is None:
            del actions[action_key]

    async def run(self, segment, visit, action, operation, *, batch=0, intent=None):
        encoded = json.dumps(intent, ensure_ascii=False, sort_keys=True, allow_nan=False)
        actions = self._actions.setdefault((segment, visit), {})
        action_key = (action, batch)
        claim = actions.get(action_key)
        if claim is not None:
            key = (self.run_id, segment, visit, action, batch)
            if claim.intent != encoded:
                raise FreightJournalError("freight_action_intent_conflict", key)
            if claim.receipt is None:
                raise FreightJournalError("freight_action_result_unknown", key)
            return json.loads(claim.receipt)

        # Record the claim before any UI input so an uncertain action cannot be repeated.
        claim = actions[action_key] = _ActionClaim(encoded)
        try:
            result = await operation()
            if not isinstance(result, dict) or result.get("success") is not False:
                claim.receipt = json.dumps(result, ensure_ascii=False, allow_nan=False)
            return result
        finally:
            claim.running = False
