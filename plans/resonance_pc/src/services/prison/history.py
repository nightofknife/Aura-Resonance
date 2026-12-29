"""Short-lived, character-local evidence for the rolling planner.

A visit estimate can guide a shift length. It must never establish a weekly
deadline, guarantee an arrival or increase an observed resource balance.
"""
from __future__ import annotations

from statistics import median

from .catalog import load_catalog
from .model import positive, number

TTL = 180
MAX_INTERVAL = 7 * 86400


class PlanningHistory:
    def __init__(self, record, version, now):
        record = record if isinstance(record, dict) and record.get("version") == version else {}
        self.version = version
        self.visits = sorted({t for t in record.get("visits", []) if positive(t) and t <= now})[-12:]
        # Closing and immediately resuming a visit should not train the
        # production planner to expect a return every few seconds.
        if not self.visits or now - self.visits[-1] >= 1200:
            self.visits = [*self.visits[-11:], now]
        self.last = {}
        for bid in record.get("quotes") or ():
            if not self.valid(bid, now):
                continue
            self.last.setdefault((bid["city"], bid["side"]), []).append(bid)

    @staticmethod
    def valid(row, now):
        if not isinstance(row, dict):
            return False
        side = row.get("side")
        return (side in ("buy", "sell") and isinstance(row.get("city"), str) and bool(row["city"])
                and positive(row.get("goods_id")) and str(row["goods_id"]) in load_catalog()["goods"]
                and positive(row.get("listing_id")) and positive(row.get("unit_price")) and positive(row.get("quantity"))
                and number(row.get(side + "_tax_bps"), 10001) <= 10000 and positive(row.get("observed_at"))
                and positive(row.get("expires_at")) and row["observed_at"] <= now < row["expires_at"]
                and row["expires_at"] <= row["observed_at"] + TTL)

    def interval(self):
        gaps = [end - start for start, end in zip(self.visits, self.visits[1:])
                if 1200 <= end - start <= MAX_INTERVAL]
        return int(median(gaps[-7:])) if len(gaps) >= 2 else None

    def planning_times(self, now):
        interval = self.interval()
        if not interval:
            return {}
        return {"estimated_visit_at": now + interval, "estimated_interval": interval}

    def export(self, boards, now):
        rows = []
        for bids in boards.values():
            for bid in bids:
                if self.valid(bid, now):
                    rows.append(bid)
        rows.sort(key=lambda row: (-row["observed_at"], row["city"], row["side"], row["goods_id"]))
        return {"version": self.version, "visits": self.visits, "quotes": rows[:256]}
