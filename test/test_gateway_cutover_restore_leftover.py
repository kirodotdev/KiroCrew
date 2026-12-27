"""Restore installed build and a service definition a cutover left behind.

The live-target read's ``restorable`` is true whenever Restore has something to clear,
the pointer or a definition that still boots a checkout, so an app does not hide a
Restore that would act. On launchd, a misread agent probe with the launcher missing
writes a saved record back instead of deleting it with nothing put in its place.
"""

from __future__ import annotations

import os

import gateway_cutover_facade as live_mod
import pytest
from dev_fleet_cutover_helpers import _reset_make_live_committed_latch  # noqa: F401 - fixture
from dev_fleet_cutover_helpers import _mk_make_live_wt, _stub_make_live

from kiro_crew.gateway_cutover import host_tools, installer_launcher, restore_installed
from kiro_crew.service import live_target
from kiro_crew.service.macos import render_live_program

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX-only make-live semantics")


def _run_tool(monkeypatch, installed: str = "", *, print_rc: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    async def fake_run_cmd(cmd, **kw):
        calls.append(list(cmd))
        if cmd[:3] == ["systemctl", "--user", "show"]:
            return (0, f"ExecStart={{ path={installed} ; argv[]={installed} gateway ; }}\n", "")
        if cmd[:2] == ["launchctl", "print"]:
            return (print_rc, "  pid = 99\n" if print_rc == 0 else "", "")
        return (0, "", "")

    monkeypatch.setattr(host_tools, "run_tool", fake_run_cmd)
    return calls


def _executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


@pytest.fixture(autouse=True)
def _this_process_runs_a_checkout(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setattr(live_mod.service, "_running_checkout", lambda: tmp_path / "wt")


@pytest.mark.asyncio
async def test_a_leftover_dropin_is_restorable_though_nothing_is_pinned(monkeypatch, tmp_path):
    installed = _executable(tmp_path / "installed" / "bin" / "kirocrew")
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    _stub_make_live(monkeypatch, wt, pointer_dir=tmp_path / "ptr")
    _run_tool(monkeypatch, str(installed))
    fresh = await live_mod.pointer_state(fresh=True)
    assert (fresh.pinned, fresh.restorable) == (False, False)

    assert (await live_mod.make_live(str(wt)))["ok"] is True
    live_mod._MAKE_LIVE_COMMITTED = False
    pinned = await live_mod.pointer_state(fresh=True)
    assert (pinned.pinned, pinned.restorable) == (True, True)

    assert live_target.restore(None)  # the pointer cleared by hand; the drop-in stays
    left = await live_mod.pointer_state(fresh=True)
    assert (left.pinned, left.restorable) == (False, True)
    plan = await restore_installed._restore_installed(dry_run=True)
    assert plan["ok"] is True and plan["plan"]["clears_dropin"] is True

    assert (await restore_installed._restore_installed())["ok"] is True
    after = await live_mod.pointer_state(fresh=True)
    assert (after.pinned, after.restorable) == (False, False)


@pytest.fixture
def mac(monkeypatch, tmp_path):
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, platform="darwin", pointer_dir=ptr_dir)
    launcher = tmp_path / "launchd" / "live-gateway"
    monkeypatch.setattr(live_mod.gateway_service, "launchd_live_program", lambda: launcher)
    installed = _executable(tmp_path / "installed" / "bin" / "kirocrew")
    launcher.parent.mkdir(parents=True)
    launcher.write_text(render_live_program(str(installed)))
    return wt, ptr_dir, launcher, render_live_program(str(installed))


@pytest.mark.asyncio
async def test_a_leftover_worktree_launcher_is_restorable(monkeypatch, mac):
    wt, _ptr_dir, launcher, installer = mac
    _run_tool(monkeypatch)
    assert (await live_mod.pointer_state(fresh=True)).restorable is False  # installer's

    assert (await live_mod.make_live(str(wt)))["ok"] is True
    live_mod._MAKE_LIVE_COMMITTED = False
    assert live_target.restore(None)
    state = await live_mod.pointer_state(fresh=True)
    assert state.pinned is False and state.restorable is True
    assert launcher.read_text() != installer


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["no_agent", "agent_not_indirected"])
async def test_a_misread_agent_probe_writes_the_record_back(monkeypatch, mac, status):
    """`launchctl print` failed, or the plist could not be read: the plist may still
    exec the launcher, so the saved record is written back, not deleted."""
    wt, ptr_dir, launcher, installer = mac
    _run_tool(monkeypatch)
    assert (await live_mod.make_live(str(wt)))["ok"] is True
    live_mod._MAKE_LIVE_COMMITTED = False
    assert installer_launcher.record_path().exists()
    launcher.unlink()
    _stub_make_live(monkeypatch, wt, platform="darwin", pointer_dir=ptr_dir, unit_status=status)
    _run_tool(monkeypatch, print_rc=1 if status == "no_agent" else 0)

    res = await restore_installed._restore_installed()

    assert res["ok"] is True and res["plan"]["rewrites_launcher"] is True
    assert launcher.read_text() == installer
    assert (ptr_dir / "live_target.json").read_text() == live_target.NO_TARGET_DOCUMENT


@pytest.mark.asyncio
async def test_a_misread_probe_keeps_a_record_it_cannot_use(monkeypatch, mac):
    """A record that fails its checks (here a wider mode) is neither written back nor
    deleted: the owner can still repair it."""
    wt, ptr_dir, launcher, _installer = mac
    _run_tool(monkeypatch)
    assert (await live_mod.make_live(str(wt)))["ok"] is True
    live_mod._MAKE_LIVE_COMMITTED = False
    record = installer_launcher.record_path()
    record.chmod(0o644)
    launcher.unlink()
    _stub_make_live(monkeypatch, wt, platform="darwin", pointer_dir=ptr_dir, unit_status="no_agent")
    _run_tool(monkeypatch, print_rc=1)

    res = await restore_installed._restore_installed()

    assert res["ok"] is True and res["plan"]["rewrites_launcher"] is False
    assert record.exists() and not launcher.exists()


@pytest.mark.asyncio
async def test_a_source_install_launcher_is_not_restorable_without_a_record(
    monkeypatch, mac, tmp_path
):
    """A checkout's own `service install` (a source install) has the installer's shape
    for a binary inside a checkout. With nothing pinned and no saved record, Restore
    can only refuse, so the read does not offer it."""
    _wt, _ptr_dir, launcher, _installer = mac
    clone = tmp_path / "source-clone"
    (clone / "src" / "kiro_crew").mkdir(parents=True)
    (clone / ".git").mkdir()
    launcher.write_text(render_live_program(str(_executable(clone / ".venv" / "bin" / "kirocrew"))))
    _run_tool(monkeypatch)
    state = await live_mod.pointer_state(fresh=True)
    assert state.pinned is False and state.restorable is False
    assert not installer_launcher.record_path().exists()


@pytest.mark.asyncio
async def test_a_pinned_pointer_alone_is_restorable(monkeypatch, mac):
    """Over the installer's own launcher, only the pointer makes Restore act."""
    wt, _ptr_dir, _launcher, _installer = mac
    _run_tool(monkeypatch)
    assert (await live_mod.pointer_state(fresh=True)).restorable is False
    live_target.write_target(wt)
    state = await live_mod.pointer_state(fresh=True)
    assert state.pinned is True and state.restorable is True


@pytest.mark.asyncio
async def test_a_record_that_cannot_be_checked_keeps_the_read_answering(monkeypatch, mac, tmp_path):
    """A source install's launcher and a record path the gateway cannot stat: the read
    still answers, and counts it as something Restore can name."""
    _wt, _ptr_dir, launcher, _installer = mac
    clone = tmp_path / "source-clone"
    (clone / "src" / "kiro_crew").mkdir(parents=True)
    (clone / ".git").mkdir()
    launcher.write_text(render_live_program(str(_executable(clone / ".venv" / "bin" / "kirocrew"))))
    _run_tool(monkeypatch)

    class Unreadable:
        def lstat(self):
            raise PermissionError("the staging directory cannot be traversed")

    monkeypatch.setattr(installer_launcher, "record_path", lambda: Unreadable())
    state = await live_mod.pointer_state(fresh=True)
    assert state.pinned is False and state.restorable is True
