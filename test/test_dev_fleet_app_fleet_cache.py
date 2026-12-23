"""Kiro Crew's cutover restart identity and its live-program repair reason.

Covers the restart start-id handshake ``gateway_cutover`` captures before the
detached restart, and the reason it gives when the live program is missing.
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import gateway_cutover_facade as cutover_mod
import pytest
from dev_fleet_cutover_helpers import _cutover_targets_the_stubbed_worktree  # noqa: F401 - fixture
from dev_fleet_cutover_helpers import _reset_make_live_committed_latch  # noqa: F401 - fixture
from dev_fleet_cutover_helpers import _mk_make_live_wt, _stub_make_live

from kiro_crew.gateway_cutover import host_tools

_POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX-only make-live semantics",
)


# The restart identity handshake


@pytest.mark.asyncio
async def test_gateway_start_id_reads_monotonic():
    """Kiro Crew's ``_gateway_start_id`` reads the unit's ExecMainStartTimestampMonotonic
    through the cutover's spawn seam, ``host_tools.run_tool``."""

    async def fake_run_cmd(cmd, **kw):
        assert "show" in cmd and "--value" in cmd
        assert any("ExecMainStartTimestampMonotonic" in c for c in cmd)
        return (0, "123456789\n", "")

    with (
        patch.object(host_tools, "run_tool", side_effect=fake_run_cmd),
        patch.object(cutover_mod, "_own_gateway_unit", lambda present: present[0]),
        patch.object(cutover_mod, "sys", MagicMock(platform="linux")),
        patch.object(
            cutover_mod, "shutil", MagicMock(which=MagicMock(return_value="/usr/bin/systemctl"))
        ),
    ):
        assert await cutover_mod._gateway_start_id() == "123456789"


@pytest.mark.asyncio
async def test_gateway_start_id_none_for_a_unit_this_gateway_is_not_in():
    """systemd keeps a stopped unit's last-run stamp and gives each relaunch of a
    crash-looping one a new stamp; neither is this gateway's when this process
    runs outside that unit (a system unit runs it), so the identity is unavailable."""

    async def fake_run_cmd(cmd, **kw):
        return (0, "111000111\n", "")

    with (
        patch.object(host_tools, "run_tool", side_effect=fake_run_cmd),
        patch.object(cutover_mod, "_own_gateway_unit", lambda present: None),
        patch.object(cutover_mod, "sys", MagicMock(platform="linux")),
        patch.object(
            cutover_mod, "shutil", MagicMock(which=MagicMock(return_value="/usr/bin/systemctl"))
        ),
        patch.object(
            cutover_mod, "_live_user_unit_status", AsyncMock(return_value="user_unit_inactive")
        ),
    ):
        assert await cutover_mod._gateway_start_id() is None


@pytest.mark.asyncio
async def test_gateway_start_id_none_on_non_linux():
    """Non-Linux / no systemctl degrades to None (no hang in 'restarting')."""
    with (
        patch.object(cutover_mod, "sys", MagicMock(platform="darwin")),
        patch.object(cutover_mod, "shutil", MagicMock(which=MagicMock(return_value=None))),
    ):
        assert await cutover_mod._gateway_start_id() is None


@pytest.mark.asyncio
async def test_gateway_start_id_none_on_zero_empty_or_error():
    """A '0'/empty stamp or a failed probe all normalise to None."""
    with (
        patch.object(cutover_mod, "sys", MagicMock(platform="linux")),
        patch.object(
            cutover_mod, "shutil", MagicMock(which=MagicMock(return_value="/usr/bin/systemctl"))
        ),
    ):
        with patch.object(
            host_tools, "run_tool", new_callable=AsyncMock, return_value=(0, "0\n", "")
        ):
            assert await cutover_mod._gateway_start_id() is None
        with patch.object(
            host_tools, "run_tool", new_callable=AsyncMock, return_value=(0, "\n", "")
        ):
            assert await cutover_mod._gateway_start_id() is None
        with patch.object(
            host_tools, "run_tool", new_callable=AsyncMock, return_value=(1, "", "err")
        ):
            assert await cutover_mod._gateway_start_id() is None


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_make_live_returns_start_id(monkeypatch, tmp_path):
    """A real cutover captures + returns the pre-restart start identity so the
    dashboard reuses the same restart handshake. Its spawns go through the cutover's
    spawn seam, ``host_tools.run_tool``."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir)
    calls: list = []

    async def fake_run_cmd(cmd, **kw):
        calls.append(cmd)
        if "show" in cmd and any("ExecMainStartTimestampMonotonic" in c for c in cmd):
            return (0, "777111\n", "")
        return (0, "", "")

    monkeypatch.setattr(host_tools, "run_tool", fake_run_cmd)
    monkeypatch.setattr(cutover_mod, "_own_gateway_unit", lambda present: present[0])
    res = await cutover_mod.make_live(str(wt), dry_run=False)
    assert res["ok"] is True and res.get("cutover") is True
    assert res["start_id"] == "777111"
    # The identity probe must precede the detached restart.
    show_idx = next(
        i for i, c in enumerate(calls) if "show" in c and any("ExecMainStart" in x for x in c)
    )
    run_idx = next(
        i for i, c in enumerate(calls) if c[:2] == ["systemd-run", "--user"] and "restart" in c
    )
    assert show_idx < run_idx


# The live-program repair reason


def test_live_program_missing_reason_names_the_non_destructive_repairs():
    """`service install` rewrites the whole plist, discarding operator env.

    Naming it as THE repair would contradict the reason this reconcile exists, so
    the guidance points at the two routes that leave the agent definition alone.
    """
    reason = cutover_mod._make_live_status_error("live_program_missing")

    assert "Make live" in reason
    assert "source checkout" in reason
    # The destructive route may be mentioned as a contrast, never as the remedy.
    assert "discard" in reason
