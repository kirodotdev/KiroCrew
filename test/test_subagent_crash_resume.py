"""After an unplanned exit the boot continues the sub-agent runs it cut, and holds Resume.

The reconciler runs for real on a tmp_path home, as in ``test_subagent_restart_resume``:
the continuation is a recorder, the conversation files are reported present and every
recorded pid is dead. Which boot crashed is injected (``crash_dump_store.crashed_boot_id``);
``test_crash_exit_proof`` covers it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import subagent_crash_resume as scr
from kiro_crew import subagent_persistence as sp
from kiro_crew import subagent_restart_resume as rr
from kiro_crew.dashboard import crash_dump_store
from kiro_crew.subagent import SubagentManager
from kiro_crew.testing.wait import async_wait_until

PARENT = "dashboard:chat-7"
BUILD = "1.0.0"
BOOT = "loopstall-20261229T000000.txt"


@pytest.fixture(autouse=True)
def _pinned_paths(tmp_path, _floor_monkeypatch):
    for var, sub in (("KIROCREW_HOME", "home"), ("KIROCREW_WORKSPACE", "workspace")):
        path = tmp_path / sub
        path.mkdir()
        _floor_monkeypatch.setenv(var, str(path))


@pytest.fixture(autouse=True)
def _managers(close_subagent_managers):
    """Managers built here are closed at teardown (``conftest``)."""


@pytest.fixture(autouse=True)
def _conversations_on_disk(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.session_map.session_files_resumable", lambda sid, p="": True
    )
    _floor_monkeypatch.setattr("kiro_crew.dashboard.restart_resume.running_build", lambda: BUILD)


@pytest.fixture(autouse=True)
def _parent_tab_restored():
    from kiro_crew import session_surface

    session_surface.set_dashboard_surfaced([PARENT])
    try:
        yield
    finally:
        session_surface.set_dashboard_surfaced([])


def _crashed(monkeypatch, crashed: bool = True) -> None:
    monkeypatch.setattr(crash_dump_store, "crashed_boot_id", lambda: BOOT if crashed else "")


def _cut_run(agent_id: str, *, parent: str = PARENT, started: bool = True, **state) -> None:
    sp.create_agent_folder(agent_id, task="fix the flaky test", parent_session=parent)
    fields = {"turns": 3, "boot": BOOT, **state}
    if started:
        fields["session_id"] = f"sid-{agent_id}"
    assert sp.update_state(agent_id, **fields)


def _boot(monkeypatch, **kwargs):
    manager = SubagentManager(
        sessions=MagicMock(), ctx_builder=MagicMock(), on_done=AsyncMock(), **kwargs
    )
    sent: list[tuple[str, str, bool]] = []

    async def _inject(  # type: ignore[no-untyped-def]
        parent_session, msg, meta=None, delivery=None, *, visible=True
    ):
        sent.append((parent_session, msg, visible))
        return True

    continued = AsyncMock(
        side_effect=lambda conv, task, **kw: SimpleNamespace(id=f"new-{conv}", done=False, error="")
    )
    monkeypatch.setattr(manager, "_try_inject_orphan_notification", _inject)
    monkeypatch.setattr(manager, "_send_orphan_slack_dm", AsyncMock())
    monkeypatch.setattr(manager, "_is_pid_alive", lambda _pid: False)
    monkeypatch.setattr(manager, "continue_conversation_async", continued)
    monkeypatch.setattr(manager, "recorded_cwd", lambda conv: "/work")
    manager.on_crash_wake = MagicMock()
    return manager, sent, continued


def _resumed(continued: AsyncMock) -> list[str]:
    return sorted(call.args[0] for call in continued.call_args_list)


# ── the crash set ────────────────────────────────────────────────────────────


def test_the_crash_set_is_what_the_planned_path_would_have_recorded():
    def run(agent_id: str, **kw):  # type: ignore[no-untyped-def]
        base = {
            "id": agent_id,
            "session_id": f"sid-{agent_id}",
            "parent_session": PARENT,
            "memory_mode": "persistent",
            "boot": BOOT,
        }
        return {**base, **kw}

    orphans = [
        run("run"),
        run("nested", execution_context={"memory_mode": "persistent"}, memory_mode=""),
        run("unstarted", session_id=""),
        run("no-sid", session_id=None),
        run("no-parent", parent_session=""),
        run("temporary", memory_mode="temporary"),
        run("no-mode", memory_mode=""),
        run("parent-of-child"),
        run("child", parent_session="subagent:parent-of-child"),
        run("by-conversation", conversation_key="subagent:owner"),
        run("follow-up-child", parent_session="subagent:owner"),
        run("earlier-boot", boot="loopstall-20261228T000000.txt"),
        run("older-build", boot=None),
        "not a dict",
    ]
    assert scr.crash_set(orphans, BOOT) == {"run", "nested", "child", "follow-up-child"}  # type: ignore[arg-type]


# ── the boot sweep ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_after_a_crash_the_cut_runs_continue_and_the_lost_ones_wake_their_chat(
    monkeypatch,
):
    steps: list[str] = []
    monkeypatch.setattr(crash_dump_store, "restore_step_ended", steps.append)
    _crashed(monkeypatch)
    _cut_run("run1")
    _cut_run("run2")
    _cut_run("lost", started=False)
    _cut_run("cron-run", parent="cron:nightly")
    manager, sent, continued = _boot(monkeypatch)

    await manager._reconcile_orphans()

    assert _resumed(continued) == ["run1", "run2"]
    assert steps == ["sub-agents"]  # the sweep ended: this start's restore can end
    notices = [(parent, visible) for parent, _msg, visible in sent]
    assert notices.count((PARENT, False)) == 2  # the resumed notices, for the agent only
    assert (PARENT, True) in notices  # the lost run's card
    # A cron parent has no tab: its notice goes to the owner, and it is not woken.
    manager.on_crash_wake.assert_called_once_with(frozenset({PARENT}))
    assert manager._crash_resume_hold == {}


@pytest.mark.asyncio
async def test_without_a_crash_nothing_new_happens(monkeypatch):
    _crashed(monkeypatch, False)
    _cut_run("run1")
    _cut_run("lost", started=False)
    manager, sent, continued = _boot(monkeypatch)

    await manager._reconcile_orphans()

    continued.assert_not_awaited()
    assert sorted(visible for _p, _m, visible in sent) == [True, True]
    manager.on_crash_wake.assert_not_called()
    assert manager._crash_resume_hold == {}


@pytest.mark.asyncio
async def test_a_planned_restarts_record_resumes_as_before(monkeypatch):
    _crashed(monkeypatch, False)
    _cut_run("run1")
    _cut_run("run2")
    rr.write_record(["run1"], stop=False, build=BUILD)
    manager, _sent, continued = _boot(monkeypatch)

    await manager._reconcile_orphans()

    assert _resumed(continued) == ["run1"]
    manager.on_crash_wake.assert_not_called()


@pytest.mark.asyncio
async def test_a_run_that_parents_another_orphan_is_not_continued(monkeypatch):
    _crashed(monkeypatch)
    _cut_run("p1")
    _cut_run("c1", parent="subagent:p1")
    manager, _sent, continued = _boot(monkeypatch)

    await manager._reconcile_orphans()

    assert _resumed(continued) == []  # the child's chat is no open tab: refused there


@pytest.mark.asyncio
async def test_resume_orphans_own_refusals_still_apply(monkeypatch):
    """A whole result is a notice, and the cap is the planned path's."""
    _crashed(monkeypatch)
    _cut_run("done")
    assert sp.write_finished_result("done", "the whole answer", sp.update_state)
    _cut_run("capped")
    rr.note_resumes(["capped"])
    rr.note_resumes(["capped"])
    manager, _sent, continued = _boot(monkeypatch)

    await manager._reconcile_orphans()

    continued.assert_not_awaited()
    manager.on_crash_wake.assert_called_once_with(frozenset({PARENT}))


# ── the Resume hold ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_chat_is_held_from_before_the_tabs_load_until_its_runs_are_settled(
    monkeypatch,
):
    _crashed(monkeypatch)
    _cut_run("run1")
    manager, _sent, continued = _boot(monkeypatch, hold_orphan_notices=True)
    held_at_resume: list[bool] = []
    real = rr.resume_and_settle

    async def _settle(mgr, agent_id, state, tombstone):  # type: ignore[no-untyped-def]
        held_at_resume.append(scr.holds(mgr, PARENT))
        return await real(mgr, agent_id, state, tombstone)

    monkeypatch.setattr(rr, "resume_and_settle", _settle)
    sweep = asyncio.ensure_future(manager._reconcile_orphans())
    await async_wait_until(lambda: scr.holds(manager, PARENT))
    assert not sweep.done()  # waiting for the tabs, the chat already held
    manager.release_orphan_notices()
    await sweep

    assert held_at_resume == [True]
    assert _resumed(continued) == ["run1"]
    assert not scr.holds(manager, PARENT)


@pytest.mark.asyncio
async def test_each_chat_is_let_go_once_its_own_runs_are_settled(monkeypatch):
    """Not at the sweep's end: a chat whose runs are settled takes Resume again at once."""
    from kiro_crew import session_surface

    other = "dashboard:chat-8"
    session_surface.set_dashboard_surfaced([PARENT, other])
    _crashed(monkeypatch)
    _cut_run("a1")
    _cut_run("b1", parent=other)
    manager, _sent, continued = _boot(monkeypatch)
    held: dict[str, tuple[bool, bool]] = {}
    real = rr.resume_and_settle

    async def _settle(mgr, agent_id, state, tombstone):  # type: ignore[no-untyped-def]
        held[agent_id] = (scr.holds(mgr, PARENT), scr.holds(mgr, other))
        return await real(mgr, agent_id, state, tombstone)

    monkeypatch.setattr(rr, "resume_and_settle", _settle)
    await manager._reconcile_orphans()

    assert _resumed(continued) == ["a1", "b1"]
    assert held == {"a1": (True, True), "b1": (False, True)}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["resume raises", "sweep raises", "cancelled"])
async def test_the_hold_is_cleared_however_the_sweep_ends(monkeypatch, how):
    _crashed(monkeypatch)
    _cut_run("run1")
    manager, _sent, _continued = _boot(monkeypatch, hold_orphan_notices=True)
    if how == "resume raises":
        monkeypatch.setattr(rr, "resume_and_settle", AsyncMock(side_effect=RuntimeError("x")))
    if how == "sweep raises":
        monkeypatch.setattr(rr, "take_for_boot", AsyncMock(side_effect=RuntimeError("x")))
    sweep = asyncio.ensure_future(manager._reconcile_orphans())
    await async_wait_until(lambda: scr.holds(manager, PARENT))
    if how == "cancelled":
        sweep.cancel()
    else:
        manager.release_orphan_notices()
    await asyncio.gather(sweep, return_exceptions=True)

    assert manager._crash_resume_hold == {}


@pytest.mark.asyncio
async def test_a_sweep_with_no_crash_sets_no_hold(monkeypatch):
    _crashed(monkeypatch, False)
    _cut_run("run1")
    manager, _sent, _continued = _boot(monkeypatch, hold_orphan_notices=True)
    sweep = asyncio.ensure_future(manager._reconcile_orphans())
    await async_wait_until(lambda: manager._orphans_judged.is_set())
    assert manager._crash_resume_hold == {}
    manager.release_orphan_notices()
    await sweep


@pytest.mark.asyncio
async def test_resume_refuses_while_the_chat_is_held(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_handlers as ch

    monkeypatch.setattr(ch, "_start_next_queued_turn", AsyncMock(return_value=True))
    monkeypatch.setattr(ch, "sel", lambda: MagicMock())
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-7")
    slot.append("user", "spawn the fix", "msg msg-u")
    subs = MagicMock()
    subs.running_agents_for = MagicMock(return_value=[])
    subs._queued_depth = MagicMock(return_value=0)
    subs._crash_resume_hold = {PARENT: {"run1"}}
    state.subagents = subs

    with pytest.raises(ch.SlotContinueRefusal) as refused:
        await ch.continue_slot_turn(state, slot, directive_user_origin=True)
    assert refused.value.code == "slot_subagents_running"
    assert not slot._queue

    scr.release(subs, ["run1"])
    assert await ch.continue_slot_turn(state, slot, directive_user_origin=True) == "resumed"


@pytest.mark.asyncio
async def test_a_hold_released_while_the_probe_awaits_still_refuses(tmp_path, monkeypatch):
    """The run registers after the probe read the running runs and before it returns."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_handlers as ch

    monkeypatch.setattr(ch, "_start_next_queued_turn", AsyncMock(return_value=True))
    monkeypatch.setattr(ch, "sel", lambda: MagicMock())
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-7")
    slot.append("user", "spawn the fix", "msg msg-u")
    subs = MagicMock()
    subs.running_agents_for = MagicMock(return_value=[])
    subs._crash_resume_hold = {PARENT: {"run1"}}

    def _depth(*_a, **_k):  # type: ignore[no-untyped-def]
        scr.release(subs, ["run1"])
        return 0

    subs._queued_depth = MagicMock(side_effect=_depth)
    state.subagents = subs

    with pytest.raises(ch.SlotContinueRefusal) as refused:
        await ch.continue_slot_turn(state, slot, directive_user_origin=True)
    assert subs._queued_depth.called
    assert not scr.holds(subs, PARENT)
    assert refused.value.code == "slot_subagents_running"
    # The hold's refusal, not the probe's own: that one names what it found.
    body = json.loads(refused.value.response.body)
    assert body["runs"] == [] and body["deliveries_inflight"] == 0
    assert not slot._queue


@pytest.mark.asyncio
async def test_a_run_of_an_earlier_boot_only_gets_its_notice(monkeypatch):
    """The crashed start ran ``run1``; ``old`` it took from the start before, ``pre`` has no boot."""
    _crashed(monkeypatch)
    _cut_run("run1")
    _cut_run("old", boot="loopstall-20261228T000000.txt")
    _cut_run("pre", boot=None)
    manager, sent, continued = _boot(monkeypatch)

    await manager._reconcile_orphans()

    assert _resumed(continued) == ["run1"]
    assert sorted(visible for _p, _m, visible in sent) == [False, True, True]  # cards for old, pre


@pytest.mark.asyncio
async def test_the_chat_is_held_before_leaked_processes_are_ended(monkeypatch):
    """Ending them waits on kills, while the tabs come back and Resume can be pressed."""
    _crashed(monkeypatch)
    _cut_run("run1")
    manager, _sent, _continued = _boot(monkeypatch)
    held: list[bool] = []

    async def _end_leaked() -> None:
        held.append(scr.holds(manager, PARENT))

    monkeypatch.setattr(manager, "_end_leaked_processes", _end_leaked)
    await manager._reconcile_orphans()

    assert held == [True]
    assert manager._crash_resume_hold == {}


@pytest.mark.asyncio
async def test_a_run_records_the_start_that_ran_it(monkeypatch, tmp_path):
    """What :func:`scr.crash_set` reads: written with the run's session."""
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager import turn_session

    monkeypatch.setattr(
        crash_dump_store, "_active_dump_file", SimpleNamespace(path=tmp_path / BOOT)
    )
    manager, _sent, _continued = _boot(monkeypatch)
    monkeypatch.setattr(manager, "_fire_event", AsyncMock())
    sp.create_agent_folder("run1", task="fix the flaky test", parent_session=PARENT)
    info = SubagentInfo(id="run1", task="fix the flaky test")
    info._session_id = "sid-run1"

    await turn_session.persist_spawn_records(manager._run_events, info, "subagent:run1", "", None)

    assert sp.read_state("run1")["boot"] == BOOT
