"""Kiro Crew's cutover: the live checkout it resolves, its drop-in path and drivability.

Cases for ``kiro_crew.gateway_cutover`` (patched through ``gateway_cutover_facade``)
that need a scripted spawn double: the live checkout it resolves, its systemd drop-in
path and its service drivability. Every spawn goes through the cutover's one seam,
``host_tools.run_tool``, replaced here by a scripted queue.

No real subprocess, no service manager and no writes outside ``tmp_path``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import gateway_cutover_facade as cutover_mod
import pytest
from dev_fleet_cutover_helpers import _checkout

from kiro_crew.gateway_cutover import host_tools
from kiro_crew.gateway_cutover import target as cutover_target
from kiro_crew.service import gateway_backends as gateway_service


def _run_cmd_queue(monkeypatch, results: list[tuple[int, str, str]]) -> list[list[str]]:
    """Replace ``host_tools.run_tool`` with a scripted queue; return the argv log."""
    seen: list[list[str]] = []

    async def _fake(cmd, **kwargs):
        seen.append(list(cmd))
        return results[len(seen) - 1] if len(seen) <= len(results) else (1, "", "")

    monkeypatch.setattr(host_tools, "run_tool", _fake)
    return seen


# Kiro Crew's cutover: the live checkout it resolves (gateway_cutover.service)
def test_launchd_live_worktree_none_when_exec_is_not_a_venv_binary(monkeypatch, tmp_path):
    """A launcher pointed at a system kirocrew names no worktree."""
    script = tmp_path / "live-gateway"
    script.write_text(
        "#!/bin/sh\nexec '/usr/bin/kirocrew' gateway\n", encoding="utf-8", newline="\n"
    )
    monkeypatch.setattr(
        gateway_service.LaunchdBackend, "live_program", staticmethod(lambda: script)
    )
    assert cutover_mod._launchd_live_worktree() is None


def test_launchd_live_worktree_none_without_exec_line(monkeypatch, tmp_path):
    script = tmp_path / "live-gateway"
    script.write_text("#!/bin/sh\nsleep 1\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(
        gateway_service.LaunchdBackend, "live_program", staticmethod(lambda: script)
    )
    assert cutover_mod._launchd_live_worktree() is None


def test_launchd_live_worktree_resolves_venv_grandparent(monkeypatch, tmp_path):
    checkout = tmp_path / "wt-feat"
    exe = checkout / ".venv" / "bin" / "kirocrew"
    script = tmp_path / "live-gateway"
    script.write_text(f"#!/bin/sh\nexec '{exe}' gateway\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(
        gateway_service.LaunchdBackend, "live_program", staticmethod(lambda: script)
    )
    assert cutover_mod._launchd_live_worktree() == str(checkout.resolve())


@pytest.mark.asyncio
async def test_live_worktree_path_uses_launchd_on_darwin(monkeypatch):
    monkeypatch.setattr(cutover_mod.live_target, "read_target", lambda: None)
    monkeypatch.setattr(cutover_mod.sys, "platform", "darwin")
    monkeypatch.setattr(cutover_mod.shutil, "which", lambda name: "/bin/launchctl")
    monkeypatch.setattr(cutover_mod, "_launchd_live_worktree", lambda: "/checkouts/wt")

    assert await cutover_mod._live_worktree_path(fresh=True) == "/checkouts/wt"


@pytest.mark.asyncio
async def test_live_worktree_path_none_without_systemd(monkeypatch):
    monkeypatch.setattr(cutover_mod.live_target, "read_target", lambda: None)
    monkeypatch.setattr(cutover_mod.sys, "platform", "win32")
    monkeypatch.setattr(cutover_mod.shutil, "which", lambda name: None)
    monkeypatch.setattr(host_tools, "run_tool", AsyncMock(side_effect=RuntimeError))
    # A packaged install: no checkout to fall back on either.
    monkeypatch.setattr(cutover_mod, "_running_checkout", lambda: None)

    assert await cutover_mod._live_worktree_path(fresh=True) is None


@pytest.mark.asyncio
async def test_live_worktree_path_falls_back_to_execstart(monkeypatch, tmp_path):
    """An older unit with no WorkingDirectory is read off ExecStart's path=."""
    checkout = _checkout(tmp_path / "co")
    exe = checkout / ".venv" / "bin" / "kirocrew"
    monkeypatch.setattr(cutover_mod.live_target, "read_target", lambda: None)
    monkeypatch.setattr(cutover_mod.sys, "platform", "linux")
    monkeypatch.setattr(cutover_mod.shutil, "which", lambda name: "/bin/systemctl")
    _run_cmd_queue(
        monkeypatch,
        [
            (0, "\n", ""),
            (0, f"ExecStart={{ path={exe} ; argv[]=... }}", ""),
        ],
    )

    assert await cutover_mod._live_worktree_path(fresh=True) == str(checkout.resolve())


@pytest.mark.asyncio
async def test_live_worktree_path_prefers_working_directory(monkeypatch, tmp_path):
    checkout = _checkout(tmp_path / "co")
    monkeypatch.setattr(cutover_mod.live_target, "read_target", lambda: None)
    monkeypatch.setattr(cutover_mod.sys, "platform", "linux")
    monkeypatch.setattr(cutover_mod.shutil, "which", lambda name: "/bin/systemctl")
    seen = _run_cmd_queue(monkeypatch, [(0, f"{checkout}\n", "")])

    assert await cutover_mod._live_worktree_path(fresh=True) == str(checkout.resolve())
    # The ExecStart fallback is not consulted when WorkingDirectory answers.
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_live_worktree_path_serves_cache_until_ttl(monkeypatch):
    """Only ``fresh=True`` bypasses the display cache."""
    monkeypatch.setattr(cutover_mod, "_LIVE_WORKTREE", "/cached")
    monkeypatch.setattr(cutover_mod, "_LIVE_CHECK_AT", cutover_mod.time.monotonic())
    monkeypatch.setattr(cutover_mod.live_target, "read_target", lambda: None)
    monkeypatch.setattr(host_tools, "run_tool", AsyncMock(side_effect=RuntimeError))

    assert await cutover_mod._live_worktree_path() == "/cached"


# Kiro Crew's cutover: _dropin_path (gateway_cutover.service)
def test_dropin_path_honours_xdg_config_home(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    got = cutover_mod._dropin_path()
    assert got.name == "make-live.conf"
    assert got.parent.name == f"{cutover_mod._live_gateway_unit()}.d"
    assert got.is_relative_to(tmp_path / "xdg")


def test_dropin_path_falls_back_to_home_config(monkeypatch, tmp_path):
    home = tmp_path / "h"
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert cutover_mod._dropin_path() == (
        home
        / ".config"
        / "systemd"
        / "user"
        / f"{cutover_mod._live_gateway_unit()}.d"
        / "make-live.conf"
    )


# service-backend double
class _FakeBackend:
    """Service-backend double for the service probes."""

    def __init__(self, *, active: bool = True, ok: bool = True, err: str = "") -> None:
        self._active = active
        self._ok = ok
        self._err = err
        self.restarts = 0

    async def active(self) -> bool:
        return self._active

    async def status(self) -> str:
        return gateway_service.STATUS_OK

    async def restart_detached(self) -> tuple[bool, str]:
        self.restarts += 1
        return self._ok, self._err


@pytest.mark.asyncio
async def test_make_live_refuses_missing_worktree_path(monkeypatch, tmp_path):
    """A target the check accepted whose directory is gone is refused before any mutation."""
    gone = tmp_path / "removed"
    monkeypatch.setattr(
        cutover_target, "verify_cutover_target", AsyncMock(return_value=(gone, "", ""))
    )
    monkeypatch.setattr(cutover_mod, "_in_pod", lambda: pytest.fail("checked too late"))

    out = await cutover_mod.make_live(str(gone))

    assert out["ok"] is False
    assert out["code"] == "missing_path"


# Kiro Crew's cutover: service drivability (gateway_cutover.service)
@pytest.mark.asyncio
async def test_gateway_service_active_accepts_foreground_backend(monkeypatch):
    """With no drivable manager, an unconfined foreground backend still counts."""
    monkeypatch.setattr(cutover_mod, "_GATEWAY_SERVICE_ACTIVE", None)
    monkeypatch.setattr(cutover_mod, "_GATEWAY_SERVICE_CHECK_AT", 0.0)
    monkeypatch.setattr(cutover_mod, "_gateway_backend", lambda: None)
    monkeypatch.setattr(cutover_mod, "_live_user_unit_status", AsyncMock(return_value="no_systemd"))
    monkeypatch.setattr(cutover_mod, "_foreground_backend", lambda: _FakeBackend())

    assert await cutover_mod._gateway_service_active() is True
    assert cutover_mod._GATEWAY_SERVICE_ACTIVE is True


@pytest.mark.asyncio
async def test_gateway_service_active_false_when_foreground_confined(monkeypatch):
    monkeypatch.setattr(cutover_mod, "_GATEWAY_SERVICE_ACTIVE", None)
    monkeypatch.setattr(cutover_mod, "_GATEWAY_SERVICE_CHECK_AT", 0.0)
    monkeypatch.setattr(cutover_mod, "_gateway_backend", lambda: _FakeBackend(active=False))
    monkeypatch.setattr(
        cutover_mod, "_live_user_unit_status", AsyncMock(return_value="user_unit_inactive")
    )
    monkeypatch.setattr(cutover_mod, "_foreground_backend", lambda: pytest.fail("not eligible"))

    assert await cutover_mod._gateway_service_active() is False
