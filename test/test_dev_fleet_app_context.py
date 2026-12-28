"""The pod CLI's listing health, the staged-cancel answer and the CLI module entry.

Covers ``pod ls --json`` reading the identity-gated health probe, Kiro Crew's
``cutover._staged_cancel_available`` truth table, and the ``python -m kiro_crew``
entry point the pods run.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import gateway_cutover_facade as cutover_mod
import pytest


def test_the_pod_listing_health_is_the_identity_gated_probe(monkeypatch, capsys):
    """The pinned CLI's ``pod ls --json`` health is ``rt.health`` given the pod's NAME."""
    import argparse

    from kiro_crew.pod import cli as pod_cli_host

    seen: list[tuple] = []

    def _health(cfg, name, port, timeout=3):
        seen.append((name, port))
        return pod_cli_host.rt.HEALTH_FOREIGN

    monkeypatch.setattr(pod_cli_host.rt, "active_names", lambda cfg: {"repo-wt-x"})
    monkeypatch.setattr(pod_cli_host.rt, "derive_port", lambda cfg, name: 7811)
    monkeypatch.setattr(pod_cli_host.rt, "health", _health)
    monkeypatch.setattr(
        pod_cli_host, "_limits_of", lambda cfg, name: SimpleNamespace(as_json=lambda: {})
    )
    monkeypatch.setattr(pod_cli_host.read_json, "identity", lambda cfg, name: {})
    monkeypatch.setattr(pod_cli_host.read_json, "provisioned", lambda cfg, name: None)
    monkeypatch.setattr(pod_cli_host.read_json, "sign_in", lambda cfg, name: {})
    pod_cli_host._ls(SimpleNamespace(), argparse.Namespace(json=True, orphans=False))

    assert seen == [("repo-wt-x", 7811)]
    [row] = json.loads(capsys.readouterr().out)
    assert (row["name"], row["port"]) == ("repo-wt-x", 7811)
    assert row["health"] == pod_cli_host.rt.HEALTH_FOREIGN


# Kiro Crew's own answer (``cutover._staged_cancel_available``) mirrors the cutover's
# cancel branch's own precondition (not can_restart), NOT _gateway_service_active
# (which also goes true for the foreground last resort, where the pointer-only cancel
# still works). Otherwise the dashboard offers a cancel that /make-live refuses with
# staged_cutover_pending.
@pytest.mark.asyncio
async def test_staged_cancel_available_truth_table(monkeypatch):
    # The gateway's own probe: no pointer provider, so this process asks its manager.
    monkeypatch.setattr(cutover_mod, "_POINTER_PROVIDER", None)
    # No service backend at all: nothing to drive, cancel accepted.
    with patch.object(cutover_mod, "_gateway_backend", return_value=None):
        assert await cutover_mod._staged_cancel_available() is True
    # Drivable manager (unit status ok): the cutover refuses the pointer-only
    # cancel, so the payload must say unavailable.
    with (
        patch.object(cutover_mod, "_gateway_backend", return_value=object()),
        patch.object(
            cutover_mod, "_live_user_unit_status", new_callable=AsyncMock, return_value="ok"
        ),
    ):
        assert await cutover_mod._staged_cancel_available() is False
    # Manager present but not drivable (e.g. system unit): cancel accepted,
    # including the foreground-eligible codes, where _gateway_service_active
    # would report True but can_restart stays False.
    with (
        patch.object(cutover_mod, "_gateway_backend", return_value=object()),
        patch.object(
            cutover_mod,
            "_live_user_unit_status",
            new_callable=AsyncMock,
            return_value="no_user_unit",
        ),
    ):
        assert await cutover_mod._staged_cancel_available() is True


def test_kiro_crew_module_entry_actually_runs():
    """The entry point _find_cli uses must actually run main() and emit output.

    Guards the root cause of #220: ``python -m kiro_crew.cli`` imported the
    module, ran no main(), and exited 0 with EMPTY output — so every pod op was
    a silent no-op reported as success. A runnable entry prints usage on --help.
    """
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-m", "kiro_crew", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip(), "entry point produced no output (silent no-op regression)"
