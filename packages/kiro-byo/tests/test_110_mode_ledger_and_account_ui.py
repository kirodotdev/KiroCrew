"""Modes zero-count integrity and bounded account lookup regression."""
from __future__ import annotations

import threading
import time
from kiro_byo.protocol import type_selection_id
from kiro_byo.diagnostics.routing_dashboard import _durable_mode_evidence
from kiro_byo.models.account_status import account_statuses


def test_terminal_mode_run_without_projection_is_not_silently_zero():
    now = time.time()
    runs = [
        {"run_id": "run-A", "status": "completed", "selection": type_selection_id("tiga", "multi"), "completed_at": now - 5},
        {"run_id": "run-B", "status": "failed", "selection": type_selection_id("tiga", "multi"), "completed_at": now - 15},
        {"run_id": "still-running", "status": "running", "selection": type_selection_id("tiga", "multi"), "completed_at": 0},
        {"run_id": "other", "status": "completed", "selection": type_selection_id("dyna", "flash"), "completed_at": now - 5},
        {"run_id": "old", "status": "completed", "selection": type_selection_id("tiga", "multi"), "completed_at": now - 61 * 3600},
    ]
    result = _durable_mode_evidence([], runs, pack_id="tiga", policy_id="multi", now=now)
    assert result == {"terminal_runs": 2, "missing_telemetry_runs": 2}
    with_projected = _durable_mode_evidence([{"run_id": "run-A"}], runs, pack_id="tiga", policy_id="multi", now=now)
    assert with_projected == {"terminal_runs": 2, "missing_telemetry_runs": 1}


def test_broken_run_receipts_cannot_claim_mode_execution():
    now = time.time()
    rows = [
        {"run_id": "wrong", "status": "completed", "selection": "gpt-abc", "completed_at": now},
        {"run_id": "wrong2", "status": "completed", "selection": type_selection_id("tiga", "multi"), "completed_at": "not-a-number"},
        {"run_id": "wrong3", "status": "bogus", "selection": type_selection_id("tiga", "multi"), "completed_at": now},
    ]
    assert _durable_mode_evidence([], rows, pack_id="tiga", policy_id="multi", now=now)["terminal_runs"] == 0


def test_account_statuses_check_providers_concurrently_in_original_order(monkeypatch):
    # The barrier proves separate providers do not serialise independent 8s
    # HTTP waits. No network, actual credentials, or provider endpoints used.
    barrier = threading.Barrier(3, timeout=3)
    def fake_account(provider, _store, *, timeout_seconds):
        barrier.wait()
        return {"provider_id": provider["id"], "query_capability": "balance"}
    monkeypatch.setattr("kiro_byo.models.account_status.account_status_for_provider", fake_account)
    providers = [{"id": name} for name in ("a", "b", "c")]
    assert [x["provider_id"] for x in account_statuses(providers, object())] == ["a", "b", "c"]
