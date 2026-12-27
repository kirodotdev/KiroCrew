"""The restore of the installed build: unpin the live target and restart.

Pins the contract of ``restore_installed._restore_installed``: after a real Make Live it
removes the systemd drop-in, resets the pointer to the absent-equivalent document and
restarts through the service backend; it refuses with a code when nothing is pinned,
on launchd with no installer record, in the backend process and inside a pod; and a
failed restart unwinds both surfaces exactly like a failed cutover (the launchd twins
live in ``test_gateway_cutover_restore_installed_launchd.py``). The last test pins WHY this is the way
back to a release channel: with the pointer cleared the gateway runs without
``KIROCREW_PROJECT_DIR`` set to the worktree, so the install layout is the
installer's, not ``git``.
"""

from __future__ import annotations

import json
import sys
from unittest.mock import AsyncMock

import gateway_cutover_facade as live_mod
import pytest
from dev_fleet_cutover_helpers import _reset_make_live_committed_latch  # noqa: F401 - fixture
from dev_fleet_cutover_helpers import _mk_make_live_wt, _stub_make_live

from kiro_crew.gateway_cutover import host_tools, restore_installed
from kiro_crew.platform import update_capability, update_layout
from kiro_crew.service import live_target
from kiro_crew.service.macos import render_live_program

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only make-live semantics")


def _recording_run_cmd(monkeypatch, *, restart_rc: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    async def fake_run_cmd(cmd, **kw):
        calls.append(list(cmd))
        if cmd[:1] == ["systemd-run"]:
            return (restart_rc, "", "" if restart_rc == 0 else "boom")
        if cmd[:3] == ["systemctl", "--user", "show"]:
            # The base unit's program: an installed executable, so a restore may go on.
            exe = _INSTALLED_BIN
            return (0, f"ExecStart={{ path={exe} ; argv[]={exe} gateway ; }}\n", "")
        return (0, "", "")

    monkeypatch.setattr(host_tools, "run_tool", fake_run_cmd)
    return calls


#: The installed build's program the stubbed base unit runs; set per test below.
_INSTALLED_BIN = ""


@pytest.fixture(autouse=True)
def _an_installed_build(_floor_monkeypatch, tmp_path):
    """An executable outside every checkout, as an installed ``kirocrew`` is."""
    exe = tmp_path / "installed" / "bin" / "kirocrew"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    _floor_monkeypatch.setattr(sys.modules[__name__], "_INSTALLED_BIN", str(exe))


@pytest.fixture(autouse=True)
def _this_process_runs_a_checkout(_floor_monkeypatch, tmp_path):
    """The gateway under test runs a worktree, as after an applied cutover; the tests
    of a staged cutover that never ran say otherwise themselves."""
    _floor_monkeypatch.setattr(live_mod.service, "_running_checkout", lambda: tmp_path / "wt")


async def _make_live_first(monkeypatch, tmp_path):
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir)
    _recording_run_cmd(monkeypatch)
    res = await live_mod.make_live(str(wt))
    assert res["ok"] is True and res.get("cutover") is True
    live_mod._MAKE_LIVE_COMMITTED = False  # the fresh gateway the restart spawns
    return wt, ptr_dir / "live_target.json", live_mod._dropin_path()


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_restore_removes_dropin_clears_pointer_and_restarts(monkeypatch, tmp_path):
    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    assert dropin.exists() and json.loads(ptr.read_text())["checkout"]
    calls = _recording_run_cmd(monkeypatch)

    res = await restore_installed._restore_installed()

    assert res["ok"] is True and res["restored"] is True
    assert not dropin.exists()
    assert ptr.read_text() == live_target.NO_TARGET_DOCUMENT
    assert live_target.is_pinned() is False
    assert ["systemctl", "--user", "daemon-reload"] in calls
    restarts = [c for c in calls if c[:1] == ["systemd-run"]]
    assert len(restarts) == 1 and restarts[0][-2] == "restart"
    reload_at = calls.index(["systemctl", "--user", "daemon-reload"])
    assert reload_at < calls.index(restarts[0]), "reload must precede the restart"
    assert live_mod._MAKE_LIVE_COMMITTED is True


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_second_request_after_commit_is_restart_pending(monkeypatch, tmp_path):
    await _make_live_first(monkeypatch, tmp_path)
    _recording_run_cmd(monkeypatch)
    assert (await restore_installed._restore_installed())["ok"] is True
    res = await restore_installed._restore_installed()
    assert res["ok"] is False and res["code"] == "restart_pending"


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_held_gateway_restart_refuses_the_restore_before_any_write(monkeypatch, tmp_path):
    """A restart claimed elsewhere (``POST /api/restart``, an update apply) could land
    between the restore's writes, so the restore refuses it as the cutover does."""
    from kiro_crew import restart_pending

    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    before = ptr.read_text(), dropin.read_text()
    calls = _recording_run_cmd(monkeypatch)
    holder = object()
    restart_pending.hold(holder)
    try:
        res = await restore_installed._restore_installed()
    finally:
        restart_pending.release(holder)
    assert res["ok"] is False and res["code"] == "restart_pending"
    assert (ptr.read_text(), dropin.read_text()) == before
    assert not [c for c in calls if c[:1] == ["systemd-run"]]


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_restart_held_while_waiting_for_the_lock_refuses_under_it(monkeypatch, tmp_path):
    """The second read under ``_MAKE_LIVE_LOCK``: a restart held after the early check
    still refuses, before the snapshot the writes would roll back to."""
    from kiro_crew import restart_pending

    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    before = ptr.read_text(), dropin.read_text()
    _recording_run_cmd(monkeypatch)
    real_held = restart_pending.held
    reads = []

    def held_from_the_second_read() -> bool:
        reads.append(True)
        return len(reads) > 1 or real_held()

    monkeypatch.setattr(restart_pending, "held", held_from_the_second_read)
    res = await restore_installed._restore_installed()
    assert res["ok"] is False and res["code"] == "restart_pending"
    assert len(reads) == 2
    assert (ptr.read_text(), dropin.read_text()) == before


@pytest.mark.asyncio
async def test_nothing_pinned_is_refused_and_nothing_runs(monkeypatch, tmp_path):
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    _stub_make_live(monkeypatch, wt, pointer_dir=tmp_path / "ptr")
    calls = _recording_run_cmd(monkeypatch)
    res = await restore_installed._restore_installed()
    assert res == {
        "ok": False,
        "code": "no_live_target",
        "error": "no live target is set; the gateway already runs the installed build",
    }
    assert not [c for c in calls if c[:1] == ["systemd-run"]]
    assert not (tmp_path / "ptr" / "live_target.json").exists()


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_cleared_pointer_with_a_leftover_dropin_still_restores(monkeypatch, tmp_path):
    """The manual half-unpin (pointer cleared by hand, drop-in left) is still state
    that boots the worktree; Restore must clear it rather than say nothing is set."""
    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    assert live_target.restore(None)
    _recording_run_cmd(monkeypatch)
    res = await restore_installed._restore_installed()
    assert res["ok"] is True and not dropin.exists()


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_dry_run_mutates_nothing(monkeypatch, tmp_path):
    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    before = ptr.read_text(), dropin.read_text()
    calls = _recording_run_cmd(monkeypatch)
    res = await restore_installed._restore_installed(dry_run=True)
    assert res["ok"] is True and res["dry_run"] is True
    assert res["plan"]["clears_dropin"] is True and res["plan"]["restart"] == "service"
    assert (ptr.read_text(), dropin.read_text()) == before
    assert calls == []
    assert live_mod._MAKE_LIVE_COMMITTED is False


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_failed_restart_unwinds_pointer_and_dropin(monkeypatch, tmp_path):
    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    before = ptr.read_text(), dropin.read_text()
    calls = _recording_run_cmd(monkeypatch, restart_rc=1)

    res = await restore_installed._restore_installed()

    assert res["ok"] is False and res["code"] == "restart_failed"
    assert res["rolled_back"] is True
    assert (ptr.read_text(), dropin.read_text()) == before
    # The restored override is reloaded so the loaded unit matches the disk again.
    assert calls[-1] == ["systemctl", "--user", "daemon-reload"]
    assert live_mod._MAKE_LIVE_COMMITTED is False


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_refused_compensating_reload_is_not_reported_as_rolled_back(monkeypatch, tmp_path):
    """The files are back but the manager kept the base unit loaded, so the answer must
    not claim the previous state was restored."""
    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    before = ptr.read_text(), dropin.read_text()
    _recording_run_cmd(monkeypatch, restart_rc=1)
    reloads = iter([True, False])
    monkeypatch.setattr(
        live_mod.gateway_service.SystemdBackend,
        "reload",
        AsyncMock(side_effect=lambda: next(reloads)),
    )

    res = await restore_installed._restore_installed()

    assert res["ok"] is False and res["code"] == "restart_failed"
    assert res["rolled_back"] is False
    assert (ptr.read_text(), dropin.read_text()) == before


@pytest.mark.asyncio
@_POSIX_ONLY
@pytest.mark.parametrize("undone", [True, False])
@pytest.mark.parametrize("shown", ["", "ExecStart={{ path={gone} ; argv[]={gone} gateway ; }}\n"])
async def test_a_refused_program_says_the_old_state_is_back_only_when_it_is(
    monkeypatch, tmp_path, undone, shown
):
    await _make_live_first(monkeypatch, tmp_path)

    async def fake_run_cmd(cmd, **kw):
        show = cmd[:3] == ["systemctl", "--user", "show"]
        return (0, shown.format(gone=tmp_path / "removed" / "kirocrew") if show else "", "")

    monkeypatch.setattr(host_tools, "run_tool", fake_run_cmd)
    reloads = iter([True, undone])
    monkeypatch.setattr(
        live_mod.gateway_service.SystemdBackend,
        "reload",
        AsyncMock(side_effect=lambda: next(reloads)),
    )

    res = await restore_installed._restore_installed()

    assert res["code"] == ("restore_installed_missing" if shown else "restore_installed_unverified")
    assert res["rolled_back"] is undone
    assert ("was left as it was" in res["error"]) is undone
    assert ("could not all be put back" in res["error"]) is not undone


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_base_unit_whose_program_is_gone_is_unwound_before_the_restart(
    monkeypatch, tmp_path
):
    """With the drop-in gone the unit runs its base ExecStart; when that program is no
    longer there the restart would stop the gateway for good, so the restore unwinds."""
    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    before = ptr.read_text(), dropin.read_text()
    calls: list[list[str]] = []
    gone = tmp_path / "removed" / "bin" / "kirocrew"

    async def fake_run_cmd(cmd, **kw):
        calls.append(list(cmd))
        if cmd[:3] == ["systemctl", "--user", "show"]:
            return (0, f"ExecStart={{ path={gone} ; argv[]={gone} gateway ; }}\n", "")
        return (0, "", "")

    monkeypatch.setattr(host_tools, "run_tool", fake_run_cmd)

    res = await restore_installed._restore_installed()

    assert res["ok"] is False and res["code"] == "restore_installed_missing"
    assert str(gone) in res["error"] and res["rolled_back"] is True
    assert (ptr.read_text(), dropin.read_text()) == before
    assert not [c for c in calls if c[:1] == ["systemd-run"]]
    assert live_mod._MAKE_LIVE_COMMITTED is False


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_base_unit_that_runs_a_checkout_is_unwound_before_the_restart(
    monkeypatch, tmp_path
):
    """A unit a checkout's own ``service install`` wrote runs that checkout, so the
    restart would not reach an installed build."""
    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    before = ptr.read_text(), dropin.read_text()
    other = tmp_path / "checkout-a"
    (other / "src" / "kiro_crew").mkdir(parents=True)
    (other / ".git").mkdir()
    kc = other / ".venv" / "bin" / "kirocrew"
    kc.parent.mkdir(parents=True)
    kc.write_text("#!/bin/sh\n")
    kc.chmod(0o755)
    calls: list[list[str]] = []

    async def fake_run_cmd(cmd, **kw):
        calls.append(list(cmd))
        if cmd[:3] == ["systemctl", "--user", "show"]:
            return (0, f"ExecStart={{ path={kc} ; argv[]={kc} gateway ; }}\n", "")
        return (0, "", "")

    monkeypatch.setattr(host_tools, "run_tool", fake_run_cmd)

    res = await restore_installed._restore_installed()

    assert res["ok"] is False and res["code"] == "restore_installed_is_a_checkout"
    # A from-source install's unit runs its clone: name the way back that works there,
    # not only the service install that would write the same unit again.
    assert "Make live on the clone" in res["error"]
    assert "Undo, when the checkout Undo names is the clone" in res["error"]
    assert res["rolled_back"] is True
    assert (ptr.read_text(), dropin.read_text()) == before
    assert not [c for c in calls if c[:1] == ["systemd-run"]]


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_drivable_host_still_on_the_installed_build_is_not_restarted(monkeypatch, tmp_path):
    """A cutover only staged (its probe failed then) left the installed build running;
    the restore clears the pointer and interrupts nothing, though the manager could."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir)
    live_target.write_target(wt)
    monkeypatch.setattr(live_mod.service, "_running_checkout", lambda: None)
    calls = _recording_run_cmd(monkeypatch)

    plan = await restore_installed._restore_installed(dry_run=True)
    res = await restore_installed._restore_installed()

    assert plan["plan"]["restart"] == "none"
    assert res["ok"] is True and res["cleared_only"] is True
    assert not [c for c in calls if c[:1] == ["systemd-run"]]
    assert live_mod._MAKE_LIVE_COMMITTED is False


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_an_unverifiable_base_unit_is_unwound_before_the_restart(monkeypatch, tmp_path):
    """A probe that answers no program refuses: the restart would stop a working
    gateway with nothing known to start in its place."""
    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    before = ptr.read_text(), dropin.read_text()
    calls: list[list[str]] = []

    async def fake_run_cmd(cmd, **kw):
        calls.append(list(cmd))
        return (1, "", "timed out") if cmd[:3] == ["systemctl", "--user", "show"] else (0, "", "")

    monkeypatch.setattr(host_tools, "run_tool", fake_run_cmd)

    res = await restore_installed._restore_installed()

    assert res["ok"] is False and res["code"] == "restore_installed_unverified"
    assert res["rolled_back"] is True
    assert (ptr.read_text(), dropin.read_text()) == before
    assert not [c for c in calls if c[:1] == ["systemd-run"]]


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_staged_cutover_that_never_ran_is_cleared_with_nothing_to_restart(
    monkeypatch, tmp_path
):
    """This process still runs the installed build, so the restore clears the pointer
    and neither waits on a restart nor refuses later ones."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="no_user_unit")
    live_target.write_target(wt)
    monkeypatch.setattr(live_mod.service, "_running_checkout", lambda: None)
    _recording_run_cmd(monkeypatch)
    plan = await restore_installed._restore_installed(dry_run=True)
    assert plan["plan"]["restart"] == "none"

    res = await restore_installed._restore_installed()

    assert res["ok"] is True and res["cleared_only"] is True
    assert "staged_only" not in res and "manual_restart" not in res
    assert (ptr_dir / "live_target.json").read_text() == live_target.NO_TARGET_DOCUMENT
    assert live_mod._RESTORE_RESTART_PENDING is False


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_failed_cutover_keeps_a_pending_restore(monkeypatch, tmp_path):
    """A cutover that unwinds leaves the old, cleared pointer, so the restore still
    waits on its restart."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="no_user_unit")
    live_target.write_target(wt)
    _recording_run_cmd(monkeypatch)
    assert (await restore_installed._restore_installed())["staged_only"] is True
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir)
    _recording_run_cmd(monkeypatch, restart_rc=1)
    res = await live_mod.make_live(str(wt))
    assert res["ok"] is False and res["code"] == "restart_failed"
    assert live_mod._RESTORE_RESTART_PENDING is True


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_retried_manual_restore_repeats_the_pending_restart(monkeypatch, tmp_path):
    """The first answer was lost or a second tab asks again: the pointer is already
    clear, but this process still runs the worktree, so the retry gets the same
    instructions instead of hearing the installed build already runs."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="no_user_unit")
    live_target.write_target(wt)
    calls = _recording_run_cmd(monkeypatch)
    first = await restore_installed._restore_installed()
    assert first["staged_only"] is True

    for dry_run in (True, False):
        again = await restore_installed._restore_installed(dry_run=dry_run)
        assert again["ok"] is True and again["staged_only"] is True
        assert again["manual_restart"] == first["manual_restart"]
        assert again["notice"] == first["notice"]
    assert live_mod._RESTORE_RESTART_PENDING is True
    assert not [c for c in calls if c[:1] == ["systemd-run"]]


def test_the_per_test_floor_clears_a_pending_restore(monkeypatch):
    """The suite-wide cutover reset clears the flag a staged restore sets, so a test
    that leaves it set cannot refuse the next test's restarts."""
    import conftest_resets_gateway_cutover as resets

    monkeypatch.setattr(live_mod, "_RESTORE_RESTART_PENDING", True)
    floor = pytest.MonkeyPatch()
    try:
        resets._fresh_cutover_service_reads(floor)
        assert live_mod._RESTORE_RESTART_PENDING is False
    finally:
        floor.undo()


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_later_cutover_lifts_a_pending_restore(monkeypatch, tmp_path):
    """A restore that waits on a manual restart is over once a cutover pins again."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="no_user_unit")
    live_target.write_target(wt)
    _recording_run_cmd(monkeypatch)
    assert (await restore_installed._restore_installed())["staged_only"] is True
    assert live_mod._RESTORE_RESTART_PENDING is True
    res = await live_mod.make_live(str(wt))
    assert res["ok"] is True
    assert live_mod._RESTORE_RESTART_PENDING is False


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_failed_pointer_clear_unwinds_before_any_restart(monkeypatch, tmp_path):
    _wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    before = ptr.read_text(), dropin.read_text()
    calls = _recording_run_cmd(monkeypatch)
    real_restore = live_target.restore
    monkeypatch.setattr(
        live_target, "restore", lambda prior: False if prior is None else real_restore(prior)
    )
    res = await restore_installed._restore_installed()
    assert res["ok"] is False and res["code"] == "write_failed"
    assert (ptr.read_text(), dropin.read_text()) == before
    assert not [c for c in calls if c[:1] == ["systemd-run"]]


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_launchd_without_a_record_is_refused_and_touches_nothing(monkeypatch, tmp_path):
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, platform="darwin")
    live_target.write_target(wt)
    # The launcher a launchd Make Live rewrote for the worktree, with no record of the
    # installer's: nothing can write the installed build's launcher back.
    launcher = tmp_path / "launchd" / "live-gateway"
    launcher.parent.mkdir()
    launcher.write_text(
        render_live_program(
            str(wt / ".venv" / "bin" / "kirocrew"),
            working_dir=str(wt),
            path_prefix=[str(wt / ".venv" / "bin")],
        )
    )
    monkeypatch.setattr(live_mod.gateway_service, "launchd_live_program", lambda: launcher)
    before = (ptr_dir / "live_target.json").read_text()
    calls = _recording_run_cmd(monkeypatch)
    res = await restore_installed._restore_installed()
    assert res["ok"] is False and res["code"] == "restore_no_installer_record"
    assert (ptr_dir / "live_target.json").read_text() == before
    assert calls == []


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_a_refused_reload_after_removing_a_dropin_is_not_success(monkeypatch, tmp_path):
    """The drop-in is removed but the manager still holds the worktree definition, so the
    owner's own restart would boot the worktree again: unwind even when nothing restarts here."""
    wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr.parent, unit_status="no_user_unit")
    before_ptr, before_dropin = ptr.read_text(), dropin.read_text()
    _recording_run_cmd(monkeypatch)
    monkeypatch.setattr(
        live_mod.gateway_service.SystemdBackend, "reload", AsyncMock(return_value=False)
    )
    res = await restore_installed._restore_installed()
    assert res["ok"] is False and res["code"] == "write_failed"
    assert ptr.read_text() == before_ptr and dropin.read_text() == before_dropin


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_a_failing_reload_does_not_block_a_host_that_will_not_restart(monkeypatch, tmp_path):
    """No reachable user manager (`no_user_unit`): nothing restarts, so a refused
    daemon-reload changes nothing and the pointer is still cleared."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="no_user_unit")
    live_target.write_target(wt)
    _recording_run_cmd(monkeypatch)
    monkeypatch.setattr(
        live_mod.gateway_service.SystemdBackend, "reload", AsyncMock(return_value=False)
    )
    res = await restore_installed._restore_installed()
    assert res["ok"] is True and res["staged_only"] is True
    assert (ptr_dir / "live_target.json").read_text() == live_target.NO_TARGET_DOCUMENT


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_undrivable_host_clears_the_pointer_and_names_the_command(monkeypatch, tmp_path):
    """A `service install` system unit: nothing here can bounce the gateway, so the
    pointer is cleared and the operator finishes with one command, as for a staged
    cutover."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="user_unit_inactive")
    live_target.write_target(wt)
    calls = _recording_run_cmd(monkeypatch)
    res = await restore_installed._restore_installed()
    assert res["ok"] is True and res["staged_only"] is True
    assert res["manual_restart"] == "kirocrew restart"
    assert "kirocrew restart" in res["notice"]
    assert "not one inside a worktree folder" in res["notice"]
    assert "exists but is not running" not in res["notice"]
    assert (ptr_dir / "live_target.json").read_text() == live_target.NO_TARGET_DOCUMENT
    assert not [c for c in calls if c[:1] == ["systemd-run"]]
    assert live_mod._MAKE_LIVE_COMMITTED is False
    # This process still runs the worktree, so the page keeps the command on screen
    # until a restart (a fresh process) clears the latch.
    state = await live_mod.pointer_state(fresh=True)
    assert state.pinned is False and state.restore_restart_pending is True
    # A later Make Live pins the pointer again, and its own controls take over.
    live_target.write_target(wt)
    assert (await live_mod.pointer_state(fresh=True)).restore_restart_pending is False


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_foreground_host_is_never_respawned_into_the_worktree(monkeypatch, tmp_path):
    """A foreground gateway respawns the console script it was started from, which is
    the worktree's, so Restore clears the pointer and leaves the restart to the owner."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="no_user_unit")
    live_target.write_target(wt)
    fg = AsyncMock()
    fg.status.return_value = live_mod.gateway_service.STATUS_OK
    monkeypatch.setattr(live_mod, "_foreground_backend", lambda: fg)
    _recording_run_cmd(monkeypatch)
    res = await restore_installed._restore_installed()
    assert res["ok"] is True and res["staged_only"] is True
    fg.restart_detached.assert_not_called()
    assert (ptr_dir / "live_target.json").read_text() == live_target.NO_TARGET_DOCUMENT
    assert live_mod._MAKE_LIVE_COMMITTED is False


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_failed_reload_unwinds_before_any_restart(monkeypatch, tmp_path):
    """daemon-reload failing leaves the manager on the cached worktree definition, so a
    restart would boot the worktree while reporting success."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir)
    live_target.write_target(wt)
    before = (ptr_dir / "live_target.json").read_text()
    calls = _recording_run_cmd(monkeypatch)
    monkeypatch.setattr(
        live_mod.gateway_service.SystemdBackend, "reload", AsyncMock(return_value=False)
    )
    res = await restore_installed._restore_installed()
    assert res["ok"] is False and res["code"] == "write_failed"
    assert (ptr_dir / "live_target.json").read_text() == before
    assert not [c for c in calls if c[:1] == ["systemd-run"]]
    assert live_mod._MAKE_LIVE_COMMITTED is False


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_backend_process_and_pod_are_refused(monkeypatch, tmp_path):
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    _stub_make_live(monkeypatch, wt, pointer_dir=tmp_path / "ptr", in_pod=True)
    live_target.write_target(wt)
    assert (await restore_installed._restore_installed())["code"] == "pod"

    async def _provider(fresh):
        raise AssertionError("never read")

    monkeypatch.setattr(live_mod, "_POINTER_PROVIDER", _provider)
    assert (await restore_installed._restore_installed())["code"] == "wrong_process"


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_restore_hands_the_install_layout_back_to_the_installer(monkeypatch, tmp_path):
    """Why Restore unblocks the channel switch on a wheel install.

    While a worktree is live the gateway is exec'd with KIROCREW_PROJECT_DIR set to
    it, so the layout reads ``git`` and ``POST /api/update/channel`` answers
    ``channel_not_applicable_git``. After Restore the pointer is the
    absent-equivalent document: ``maybe_reexec`` returns without exec'ing, the
    gateway keeps the unit's own environment, and the layout is the wheel's.
    """
    _wt, ptr, _dropin = await _make_live_first(monkeypatch, tmp_path)
    worktree = live_target.read_target()
    assert worktree is not None
    monkeypatch.setattr(update_capability, "distribution", lambda: "wheel")
    monkeypatch.setattr(update_layout, "distribution", lambda: "wheel")
    monkeypatch.setattr(
        update_capability, "is_git_worktree", lambda root: bool(root) and root == str(worktree)
    )
    monkeypatch.setattr(update_capability, "running_from_checkout", lambda root: True)
    monkeypatch.delenv(live_target.EXEC_MARKER, raising=False)
    execs: list[dict] = []

    def fake_execve(path, argv, env):
        execs.append(env)

    monkeypatch.setattr(live_target.os, "execve", fake_execve)
    monkeypatch.setattr(live_target.os, "chdir", lambda p: None)

    live_target.maybe_reexec(["gateway"])
    assert execs and execs[0]["KIROCREW_PROJECT_DIR"] == str(worktree)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", execs[0]["KIROCREW_PROJECT_DIR"])
    assert update_layout.detect_install_layout().is_git is True

    _recording_run_cmd(monkeypatch)
    assert (await restore_installed._restore_installed())["ok"] is True
    # The restarted gateway: a fresh process from the base unit, no inherited override.
    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    execs.clear()
    live_target.maybe_reexec(["gateway"])
    assert execs == [], "a cleared pointer must boot the installed build"
    layout = update_layout.detect_install_layout()
    assert layout.is_git is False and layout.kind == "wheel"


def test_is_pinned_tracks_the_pointer_document(monkeypatch, tmp_path):
    ptr = tmp_path / "live_target.json"
    monkeypatch.setattr(live_target, "pointer_path", lambda: ptr)
    assert live_target.is_pinned() is False  # absent
    ptr.write_text(live_target.NO_TARGET_DOCUMENT)
    assert live_target.is_pinned() is False  # the mask stub
    ptr.write_text(json.dumps({"checkout": str(tmp_path / "pruned-worktree")}))
    assert live_target.is_pinned() is True  # unusable but still pinned
    ptr.write_text("{not json")
    assert live_target.is_pinned() is True  # malformed: state to clear, not absence


@pytest.mark.asyncio
@_POSIX_ONLY
@pytest.mark.parametrize("dry_run", [True, False])
async def test_a_second_gateway_beside_the_live_service_is_refused_before_any_write(
    monkeypatch, tmp_path, dry_run
):
    """The service runs another gateway (Dev Mode, one started by hand): the drop-in
    Restore would remove and the restart command it would name are that gateway's,
    so it refuses as Make live does."""
    wt, ptr, dropin = await _make_live_first(monkeypatch, tmp_path)
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr.parent, unit_status="not_live_gateway")
    monkeypatch.setattr(live_mod, "_dropin_path", lambda: dropin)
    before = ptr.read_text(), dropin.read_text()
    calls = _recording_run_cmd(monkeypatch)

    res = await restore_installed._restore_installed(dry_run=dry_run)

    assert res["ok"] is False and res["code"] == "not_live_gateway"
    assert "Nothing was changed" in res["error"]
    assert (ptr.read_text(), dropin.read_text()) == before
    assert calls == []
    assert live_mod._RESTORE_RESTART_PENDING is False


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_system_unit_running_another_gateway_is_refused(monkeypatch, tmp_path):
    """The manual restart also restarts a system-wide unit the user-scope status misses."""
    from kiro_crew.service import gateway_identity

    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="no_user_unit")
    live_target.write_target(wt)
    monkeypatch.setattr(gateway_identity, "restart_hits_another_gateway", lambda: True)
    monkeypatch.setattr(live_mod, "_foreground_backend", lambda: None)
    before = (ptr_dir / "live_target.json").read_text()
    _recording_run_cmd(monkeypatch)

    res = await restore_installed._restore_installed()

    assert res["ok"] is False and res["code"] == "not_live_gateway"
    assert "Nothing was changed" in res["error"]
    assert (ptr_dir / "live_target.json").read_text() == before


@pytest.mark.asyncio
@_POSIX_ONLY
async def test_a_hand_started_gateway_beside_a_system_unit_clears_its_own_pointer(
    monkeypatch, tmp_path
):
    """Make live's foreground path pins a hand-started gateway's own pointer even when a
    system unit runs another gateway, so Restore clears it there too, and its notice
    names this gateway's restart, not the one that would hit that service."""
    from kiro_crew.service import gateway_identity

    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="no_user_unit")
    live_target.write_target(wt)
    monkeypatch.setattr(gateway_identity, "restart_hits_another_gateway", lambda: True)
    fg = AsyncMock()
    fg.status.return_value = live_mod.gateway_service.STATUS_OK
    monkeypatch.setattr(live_mod, "_foreground_backend", lambda: fg)
    # The other gateway's Make live drop-in, at the path this host's unit resolves to.
    dropin = live_mod._dropin_path()
    dropin.parent.mkdir(parents=True, exist_ok=True)
    dropin.write_text("[Service]\nExecStart=\n")
    calls = _recording_run_cmd(monkeypatch)

    res = await restore_installed._restore_installed()

    assert res["ok"] is True and res["staged_only"] is True
    assert dropin.read_text() == "[Service]\nExecStart=\n", "pointer only"
    assert ["systemctl", "--user", "daemon-reload"] not in calls
    assert res["manual_restart"] is None
    assert "installed build's `kirocrew` (not the worktree's)" in res["notice"]
    assert "Do not run `kirocrew restart`" in res["notice"]
    assert (ptr_dir / "live_target.json").read_text() == live_target.NO_TARGET_DOCUMENT
    fg.restart_detached.assert_not_called()
    assert not [c for c in calls if c[:1] == ["systemd-run"]]
