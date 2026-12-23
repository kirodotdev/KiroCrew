"""A sub-agent run a restart cut off continues at the next start, by the chats' rules.

The record and the reconciler run for real on a tmp_path home. The continuation
itself is a recorder (``continue_conversation_async``), the conversation files are
reported present (``session_files_resumable``) and ``_is_pid_alive`` says dead, so
no runtime starts and nothing is signalled or sent.
"""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import subagent_persistence as sp
from kiro_crew import subagent_restart_resume as rr
from kiro_crew.dashboard import restart_resume
from kiro_crew.subagent import SubagentManager

PARENT = "dashboard:chat-7"
BUILD = "1.0.0"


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
    """The dashboard has restored the parent's tab, as it has when the notices go out."""
    from kiro_crew import session_surface

    session_surface.set_dashboard_surfaced([PARENT])
    try:
        yield
    finally:
        session_surface.set_dashboard_surfaced([])


def _cut_run(agent_id: str, *, parent: str = PARENT, whole: bool = False) -> None:
    sp.create_agent_folder(agent_id, task="fix the flaky test", parent_session=parent)
    assert sp.update_state(agent_id, session_id=f"sid-{agent_id}", turns=3)
    if whole:
        assert sp.write_finished_result(agent_id, "the whole answer", sp.update_state)


def _boot(monkeypatch):
    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock(), on_done=AsyncMock())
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
    return manager, sent, continued


def test_the_record_holds_started_unfinished_runs_with_a_parent():
    def info(**kw):  # type: ignore[no-untyped-def]
        base = dict(
            done=False,
            user_stopped=False,
            _exec_started=1.0,
            parent_session_key=PARENT,
            memory_mode="persistent",
        )
        return SimpleNamespace(**{**base, **kw})

    subagents = SimpleNamespace(
        _agents={
            "run": info(),
            "done": info(done=True),
            "stopped": info(user_stopped=True),
            "queued": info(_exec_started=None),
            "orphan": info(parent_session_key=""),
            "temp": info(memory_mode="temporary"),
        }
    )
    assert rr.running_ids(subagents) == ["run"]


def test_the_record_leaves_runs_whose_work_would_run_twice():
    def info(parent, **kw):  # type: ignore[no-untyped-def]
        base = dict(
            done=False,
            user_stopped=False,
            _exec_started=1.0,
            parent_session_key=parent,
            memory_mode="persistent",
            conversation_key="",
        )
        return SimpleNamespace(**{**base, **kw})

    subagents = SimpleNamespace(
        _agents={
            # Its parent chat is resumed too, and repeats the spawn that never returned.
            "under_resumed_chat": info("dashboard:waiting-chat"),
            # It waits on a child the restart does not keep.
            "has_child": info(PARENT),
            "child": info("subagent:has_child"),
            # A continued run's child names the conversation owner.
            "continued": info(PARENT, conversation_key="subagent:owner"),
            "child_of_owner": info("subagent:owner"),
            "plain": info(PARENT),
        }
    )
    # The nested children are recorded; the next start refuses them (no open tab).
    assert rr.running_ids(subagents, frozenset({"dashboard:waiting-chat"})) == [
        "child",
        "child_of_owner",
        "plain",
    ]


@pytest.mark.parametrize(
    ("kind_stop", "build", "age", "user_stop", "expected"),
    [
        (False, BUILD, 0, "", {"a"}),
        (True, "0.9.0", 0, "", {"a"}),
        (True, "0.9.0", 0, "record", {"a"}),
        # A stop nobody chose (a service manager's, a host reboot) on the same build.
        (True, BUILD, 0, "", {"a"}),
        # A stop the user chose, by the record or by this boot's verdict.
        (True, BUILD, 0, "record", set()),
        (True, BUILD, 0, "mark", set()),
        (False, BUILD, restart_resume._INTENT_MAX_AGE_SECS + 60, "", set()),
        (True, BUILD, restart_resume._INTENT_MAX_AGE_SECS + 60, "", set()),
    ],
)
def test_take_record_follows_the_chats_rules(kind_stop, build, age, user_stop, expected):
    from kiro_crew import kept_grants

    rr.write_record(["a"], stop=kind_stop, build=build, user_stop=user_stop == "record")
    if user_stop == "mark":
        assert kept_grants.mark_user_stop("cli")
    then = time.time() - age
    os.utime(rr.record_path(), (then, then))
    assert rr.take_record(BUILD) == frozenset(expected)
    assert rr.take_record(BUILD) == frozenset(), "a start takes the record once"


@pytest.mark.parametrize(("kind_stop", "expected"), [(True, set()), (False, {"a"})])
def test_a_late_mark_an_earlier_boot_consumed_still_holds_a_stops_runs(kind_stop, expected):
    """The mark lands after the record, and the boot that consumes it dies before its
    reconciliation: the verdict wrote the user's stop into a stop's record first,
    keeping its age, so the boot after it resumes none of that stop's runs. A
    restart's record is left as it is and resumes."""
    from kiro_crew import kept_grants

    rr.write_record(["a"], stop=kind_stop, build=BUILD)
    written = os.stat(rr.record_path()).st_mtime - 600
    os.utime(rr.record_path(), (written, written))
    assert kept_grants.mark_user_stop("ctrl_c")

    # The next boot reads the verdict (its grants' restore), then dies.
    assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
    record, age = json.loads(rr.record_path().read_text()), os.stat(rr.record_path()).st_mtime

    kept_grants._reset_for_tests()
    assert rr.take_record(BUILD) == frozenset(expected)
    assert ("user_stop" in record) is kind_stop
    assert age == pytest.approx(written, abs=1)


@pytest.mark.asyncio
async def test_a_recorded_run_continues_and_its_parent_agent_is_told(monkeypatch):
    _cut_run("run1")
    rr.write_record(["run1"], stop=False, build=BUILD)
    manager, sent, continued = _boot(monkeypatch)
    await manager._reconcile_orphans()
    continued.assert_awaited_once()
    args, kwargs = continued.call_args
    assert args == ("run1", rr.RESUME_TASK)
    assert kwargs["parent_session_key"] == PARENT
    # The parent agent is told, with no row for the person to read.
    assert sent == [(PARENT, rr.resumed_notice("run1", "new-run1"), False)]
    tomb = sp.read_tombstone("run1")
    assert tomb is not None
    assert (tomb["recovery_action"], tomb["resumed_as"]) == ("resumed", "new-run1")
    # The folder is settled: a later start neither resumes nor announces it again.
    manager2, sent2, continued2 = _boot(monkeypatch)
    await manager2._reconcile_orphans()
    continued2.assert_not_awaited()
    assert sent2 == []


#: Each launch field of a run's record, and how to read it back from the
#: ``spawn_async`` keywords of the run that resumes it.
_CARRIED = {
    "agent": lambda kw: kw["_execution_context"]["template_id"],
    "max_turns": lambda kw: kw["max_turns"],
    "context_groups": lambda kw: ",".join(
        g
        for g, on in zip(
            ("memory", "lessons", "project"),
            (kw["include_memory"], kw["include_lessons"], kw["include_project"]),
        )
        if on
    ),
    "delegation": lambda kw: kw["delegation"],
    "backend": lambda kw: kw["backend"],
    "depth": lambda kw: kw["_depth"],
    "silent": lambda kw: kw["silent"],
    "execution_context": lambda kw: kw["_execution_context"],
    "memory_store": lambda kw: kw["memory_store"],
    "memory_mode": lambda kw: kw["_memory_mode"],
    "app": lambda kw: kw["app"],
    # Written after the folder, by the spawn's model and session writes.
    "pinned_model": lambda kw: kw["model"],
    "reasoning_effort": lambda kw: kw["reasoning_effort"],
    "cwd": lambda kw: kw["cwd"],
}
#: Record fields that are not launch settings: the run's identity, its task
#: (a resume has its own), its parent (the same chat) and its progress.
_NOT_LAUNCH = {"id", "task", "parent_session", "started", "pid", "turns", "last_tool", "updated_at"}


def test_every_launch_field_the_record_writes_is_carried():
    """A new launch field fails here until the resume carries it (``_CARRIED``)."""
    d = sp.create_agent_folder(
        "probe", backend="b", depth=1, silent=True, delegation={"a": "b"}, max_turns=1
    )
    written = set(json.loads((d / "state.json").read_text(encoding="utf-8")))
    assert written - _NOT_LAUNCH == set(_CARRIED) - {"pinned_model", "reasoning_effort", "cwd"}


@pytest.mark.asyncio
async def test_a_cut_continuation_resumes_with_its_own_launch_settings(monkeypatch, tmp_path):
    owner_cwd, cut_cwd = tmp_path / "owner-cwd", tmp_path / "cut-cwd"
    owner_cwd.mkdir()
    cut_cwd.mkdir()
    sp.create_agent_folder(
        "owner",
        task="the first task",
        agent="owner-agent",
        parent_session=PARENT,
        max_turns=3,
        context_groups="memory,lessons,project",
        depth=1,
    )
    assert sp.update_state(
        "owner",
        session_id="sid-owner",
        pinned_model="m-a",
        reasoning_effort="high",
        cwd=str(owner_cwd),
    )
    sp.create_agent_folder(
        "followup",
        task="the follow-up",
        agent="cut-agent",
        parent_session=PARENT,
        max_turns=7,
        context_groups="lessons",
        delegation={"via": "crew"},
        backend="other-backend",
        depth=2,
        silent=True,
    )
    assert sp.update_state(
        "followup",
        session_id="sid-followup",
        turns=3,
        conversation_key="subagent:owner",
        pinned_model="m-b",
        reasoning_effort="low",
        cwd=str(cut_cwd),
    )
    record = sp.read_state("followup")
    assert record is not None
    rr.write_record(["followup"], stop=False, build=BUILD)
    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock(), on_done=AsyncMock())
    monkeypatch.setattr(manager, "_try_inject_orphan_notification", AsyncMock(return_value=True))
    monkeypatch.setattr(manager, "_send_orphan_slack_dm", AsyncMock())
    monkeypatch.setattr(manager, "_is_pid_alive", lambda _pid: False)
    spawned = AsyncMock(return_value=SimpleNamespace(id="new-run", done=False, error=""))
    monkeypatch.setattr(manager, "spawn_async", spawned)
    await manager._reconcile_orphans()
    spawned.assert_awaited_once()
    kw = spawned.call_args.kwargs
    assert kw["conversation_key"] == "subagent:owner"
    assert kw["task"] == rr.RESUME_TASK
    for field, read in _CARRIED.items():
        assert read(kw) == record[field], field


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["not_recorded", "finished", "nested", "chat_gone", "conversation_gone", "ended_notice_owed"],
)
async def test_a_run_that_must_not_resume_gets_the_notice(monkeypatch, case):
    parent = {"nested": "subagent:abc", "chat_gone": "dashboard:deleted-chat"}.get(case, PARENT)
    _cut_run("run2", parent=parent, whole=case == "finished")
    if case == "ended_notice_owed":
        # What the shutdown drain leaves for a run whose report it gave up on.
        (sp._agent_dir("run2") / "tombstone.cleared.json").write_text('{"outcome": "failed"}')
    if case != "not_recorded":
        rr.write_record(["run2"], stop=False, build=BUILD)
    if case == "conversation_gone":
        monkeypatch.setattr(
            "kiro_crew.session_map.session_files_resumable", lambda sid, p="": False
        )
    manager, sent, continued = _boot(monkeypatch)
    await manager._reconcile_orphans()
    continued.assert_not_awaited()
    tomb = sp.read_tombstone("run2")
    assert tomb is not None and tomb["recovery_action"] != "resumed"
    assert all(visible for _p, _msg, visible in sent), "a refused run gets today's notice"


@pytest.mark.asyncio
async def test_a_restart_loop_stops_resuming_after_the_cap(monkeypatch):
    for attempt in range(rr.MAX_AUTOMATIC_RESUMES + 1):
        agent_id = f"loop{attempt}"
        _cut_run(agent_id)
        # Each continued run shares the first run's conversation.
        assert sp.update_state(agent_id, conversation_key="subagent:loop0")
        rr.write_record([agent_id], stop=False, build=BUILD)
        manager, _sent, continued = _boot(monkeypatch)
        await manager._reconcile_orphans()
        if attempt < rr.MAX_AUTOMATIC_RESUMES:
            continued.assert_awaited_once()
            assert continued.call_args.args[0] == "loop0"
        else:
            continued.assert_not_awaited()
    counts = json.loads(rr.counts_path().read_text())
    assert counts["loop0"]["count"] == rr.MAX_AUTOMATIC_RESUMES


@pytest.mark.asyncio
async def test_a_failed_continuation_falls_back_to_the_notice(monkeypatch):
    _cut_run("run3")
    rr.write_record(["run3"], stop=False, build=BUILD)
    manager, sent, continued = _boot(monkeypatch)
    continued.side_effect = lambda conv, task, **kw: SimpleNamespace(
        id="x", done=True, error="conversation_gone: no files"
    )
    await manager._reconcile_orphans()
    tomb = sp.read_tombstone("run3")
    assert tomb is not None and tomb["recovery_action"] != "resumed"
    assert sent and all(visible for _p, _msg, visible in sent)


@pytest.mark.asyncio
@pytest.mark.parametrize(("stop", "marked"), [(False, False), (True, False), (True, True)])
async def test_the_restart_record_writes_the_runs_it_cuts(monkeypatch, stop, marked):
    from kiro_crew import kept_grants
    from kiro_crew.dashboard.restart_resume import record_running_slots

    if marked:
        assert kept_grants.mark_user_stop("cli")
    running = SimpleNamespace(
        done=False,
        user_stopped=False,
        _exec_started=1.0,
        parent_session_key=PARENT,
        memory_mode="persistent",
    )
    blocked = SimpleNamespace(**{**vars(running), "parent_session_key": "dashboard:busy"})
    busy_chat = SimpleNamespace(
        key="busy", _turn_in_flight_generation=1, session_key="dashboard:busy"
    )
    state = SimpleNamespace(
        _slots={"busy": busy_chat},
        subagents=SimpleNamespace(_agents={"cut1": running, "blocked": blocked}),
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: slot.session_key
    )
    await record_running_slots(state, stop=stop)  # type: ignore[arg-type]
    record = json.loads(rr.record_path().read_text())
    expected = {"ids": ["cut1"], "kind": "stop" if stop else "restart", "build": BUILD}
    if marked:
        expected["user_stop"] = True
    assert record == expected


def test_a_stop_with_no_runs_keeps_the_restarts_record():
    rr.write_record(["a"], stop=False, build=BUILD)
    rr.write_record([], stop=True, build=BUILD)
    assert rr.take_record(BUILD) == frozenset({"a"})


@pytest.mark.asyncio
async def test_a_resume_reaches_no_person(monkeypatch):
    _cut_run("run4")
    rr.write_record(["run4"], stop=False, build=BUILD)
    manager, _sent, continued = _boot(monkeypatch)
    dm = AsyncMock()

    async def _no_tab(  # type: ignore[no-untyped-def]
        parent_session, msg, meta=None, delivery=None, *, visible=True
    ):
        return False

    monkeypatch.setattr(manager, "_try_inject_orphan_notification", _no_tab)
    monkeypatch.setattr(manager, "_send_orphan_slack_dm", dm)
    await manager._reconcile_orphans()
    continued.assert_awaited_once()
    dm.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_manager_passes_an_agent_only_notice_to_the_gateway():
    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock(), on_done=AsyncMock())
    calls: list[tuple[object, ...]] = []

    async def _notify(parent, msg, meta=None, delivery=None, *, visible=True):  # type: ignore[no-untyped-def]
        calls.append((parent, msg, visible))
        return True

    manager._on_orphan_notify = _notify
    assert await manager._try_inject_orphan_notification(PARENT, "x", visible=False)
    assert calls == [(PARENT, "x", False)]


@pytest.mark.parametrize("at", ["1" + "0" * 400, "1e999", "-1e999"])
def test_a_count_stamp_past_float_range_is_dropped_not_raised(at):
    rr.counts_path().write_text(
        '{"c": {"count": 2, "at": %s}, "d": {"count": 1, "at": %s}}' % (at, time.time())
    )
    assert rr.resumes_so_far("c") == 0
    assert rr.resumes_so_far("d") == 1
    assert rr.note_resumes(["c"]) and json.loads(rr.counts_path().read_text())["c"]["count"] == 1
