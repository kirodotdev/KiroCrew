"""Fast metadata-only first paint for Records; never a replacement for its ledger.

The authoritative dashboard additionally reads the bounded Trace and Run
ledgers. That potentially expensive work happens after the Turn list is visible.
No new storage, model calls, private prompt data, or scheduled work.
"""
from __future__ import annotations

from .telemetry import TurnTelemetryStore
from .resource_attribution import public_attribution


def quick_turn_snapshot() -> dict:
    telemetry = TurnTelemetryStore()
    rows = telemetry.recent(telemetry.max_records)
    return {
        "partial": True,
        "diagnostics": {
            "summary": telemetry.summary(telemetry.max_records, rows=rows),
            "turns": [public_attribution(row) for row in rows[-50:]],
            "runs": [],
            "retention_limit": telemetry.max_records,
        },
    }
