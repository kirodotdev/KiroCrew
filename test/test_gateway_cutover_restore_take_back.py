"""Taking back a staged Restore installed build before its restart.

A Restore that nothing here could restart clears the pointer and waits on the owner's
manual restart, while this process still runs the worktree. Make live of that running
worktree re-pins it, with no restart; without a pending restore the same request stays
the ``already_live`` no-op.
"""

from __future__ import annotations

import sys

import gateway_cutover_facade as live_mod
import pytest
from dev_fleet_cutover_helpers import _reset_make_live_committed_latch  # noqa: F401 - fixture
from dev_fleet_cutover_helpers import _mk_make_live_wt, _stub_make_live

from kiro_crew.gateway_cutover import host_tools, restore_installed
from kiro_crew.service import live_target

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only make-live semantics")


def _recording_run_cmd(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    async def fake_run_cmd(cmd, **kw):
        calls.append(list(cmd))
        return (0, "", "")

    monkeypatch.setattr(host_tools, "run_tool", fake_run_cmd)
    return calls


@pytest.fixture
def staged_restore(_floor_monkeypatch, monkeypatch, tmp_path):
    """A Restore that waits on its manual restart, this process still on the worktree."""
    wt = _mk_make_live_wt(tmp_path, venv=True, dist=True)
    _floor_monkeypatch.setattr(live_mod.service, "_running_checkout", lambda: wt)
    ptr_dir = tmp_path / "ptr"
    _stub_make_live(monkeypatch, wt, pointer_dir=ptr_dir, unit_status="no_user_unit")
    live_target.write_target(wt)
    _recording_run_cmd(monkeypatch)
    return wt, ptr_dir / "live_target.json"


async def _restore_then_see_the_worktree_live(monkeypatch, wt, ptr):
    res = await restore_installed._restore_installed()
    assert res["ok"] is True and res["staged_only"] is True
    assert ptr.read_text() == live_target.NO_TARGET_DOCUMENT
    # The fleet resolves the running worktree as live: the pointer names nothing.
    _stub_make_live(
        monkeypatch, wt, pointer_dir=ptr.parent, unit_status="no_user_unit", live=str(wt)
    )
    return _recording_run_cmd(monkeypatch)


@pytest.mark.asyncio
async def test_make_live_of_the_running_worktree_takes_a_staged_restore_back(
    monkeypatch, staged_restore
):
    wt, ptr = staged_restore
    calls = await _restore_then_see_the_worktree_live(monkeypatch, wt, ptr)

    preview = await live_mod.make_live(str(wt), dry_run=True)
    assert preview["ok"] is True and preview["plan"]["action"] == "cancel_restore_installed"
    assert ptr.read_text() == live_target.NO_TARGET_DOCUMENT

    res = await live_mod.make_live(str(wt))

    assert res["ok"] is True and res["cancelled"] is True
    assert res["plan"]["restart"] == "not needed"
    assert live_target.pinned_checkout() == wt
    assert live_mod._RESTORE_RESTART_PENDING is False
    assert live_mod._MAKE_LIVE_COMMITTED is False
    assert calls == []
    state = await live_mod.pointer_state(fresh=True)
    assert state.pinned is True and state.restore_restart_pending is False


@pytest.mark.asyncio
async def test_a_failed_re_pin_leaves_the_restore_pending(monkeypatch, staged_restore):
    wt, ptr = staged_restore
    await _restore_then_see_the_worktree_live(monkeypatch, wt, ptr)

    def refuse(_target, **_kw):
        raise OSError("read-only file system")

    monkeypatch.setattr(live_target, "write_target", refuse)
    res = await live_mod.make_live(str(wt))

    assert res["ok"] is False and res["code"] == "write_failed"
    assert res["rolled_back"] is True
    assert ptr.read_text() == live_target.NO_TARGET_DOCUMENT
    assert live_mod._RESTORE_RESTART_PENDING is True


@pytest.mark.asyncio
async def test_the_take_back_follows_the_checkout_this_process_runs(
    monkeypatch, staged_restore, tmp_path
):
    """With the pointer cleared the fleet's lookup can name a service definition's
    checkout; the take-back is keyed on the checkout this process executes."""
    wt, ptr = staged_restore
    await _restore_then_see_the_worktree_live(monkeypatch, wt, ptr)
    _stub_make_live(
        monkeypatch,
        wt,
        pointer_dir=ptr.parent,
        unit_status="no_user_unit",
        live=str(tmp_path / "the-unit's-checkout"),
    )
    _recording_run_cmd(monkeypatch)

    res = await live_mod.make_live(str(wt))

    assert res["ok"] is True and res["cancelled"] is True
    assert live_target.pinned_checkout() == wt


@pytest.mark.asyncio
async def test_a_cancel_bound_to_a_stage_does_not_take_back_a_newer_restore(
    monkeypatch, staged_restore, tmp_path
):
    """The cancel passes its entry check against a staged cutover; a Restore from
    another tab lands while it awaits the service probe. It must not take that back."""
    wt, ptr = staged_restore
    other = _mk_make_live_wt(tmp_path / "other", venv=True, dist=True)
    live_target.write_target(other)  # a cutover to `other` is staged; `wt` still runs
    _stub_make_live(
        monkeypatch, wt, pointer_dir=ptr.parent, unit_status="no_user_unit", live=str(wt)
    )
    calls = _recording_run_cmd(monkeypatch)

    async def a_restore_lands() -> str:
        assert live_target.restore(None)
        monkeypatch.setattr(live_mod, "_RESTORE_RESTART_PENDING", True)
        return "no_user_unit"

    monkeypatch.setattr(live_mod, "_live_user_unit_status", a_restore_lands)

    res = await live_mod.make_live(str(wt), expected_staged=str(other))

    assert res["ok"] is False and res["code"] == "stage_changed"
    assert "a restore of the installed build replaced it" in res["error"]
    assert ptr.read_text() == live_target.NO_TARGET_DOCUMENT
    assert live_mod._RESTORE_RESTART_PENDING is True
    assert calls == []


@pytest.mark.asyncio
async def test_an_owner_action_take_back_is_asked_and_run_as_one(monkeypatch, staged_restore):
    """An app's gateway.cutover for the running checkout: the owner is asked to cancel
    the restore, not to restart, and the yes runs on the resolved checkout."""
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers import gateway_cutover
    from kiro_crew.gateway_cutover import target
    from kiro_crew.owner_actions import kinds_gateway, request_kinds
    from kiro_crew.owner_actions.model import Actor

    wt, ptr = staged_restore
    calls = await _restore_then_see_the_worktree_live(monkeypatch, wt, ptr)

    async def repository_of(path: str) -> str:
        return ""

    monkeypatch.setattr(target, "repository_of", repository_of)
    monkeypatch.setattr(
        gateway_cutover, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: None)
    )
    spec = request_kinds.REQUEST_KINDS["gateway.cutover"]
    args = spec.clean({"path": str(wt)})
    facts = await spec.resolve(None, args, "dev-fleet")
    assert facts["target"] == str(wt) and facts["cancels_restore"] is True
    line = spec.line(facts, "Fleet")
    assert "cancel the pending Restore installed build" in line and "nothing restarts" in line

    status, body = await kinds_gateway.cutover(
        None, spec.perform_args(args, facts, "dev-fleet"), Actor(via="card")
    )

    assert status == 200 and body["cancelled"] is True
    assert live_target.pinned_checkout() == wt
    assert calls == []


@pytest.mark.asyncio
async def test_with_no_pending_restore_the_running_worktree_is_already_live(
    monkeypatch, staged_restore
):
    wt, ptr = staged_restore
    _stub_make_live(
        monkeypatch, wt, pointer_dir=ptr.parent, unit_status="no_user_unit", live=str(wt)
    )
    res = await live_mod.make_live(str(wt))
    assert res["ok"] is False and res["code"] == "already_live"
