"""A Stop while a sub-agent's session is still loading leaves the conversation continuable.

The ending fence refuses that start and hard-kills its provider, so the stop is not a
failed kill and the next ``spawn_continue`` must not answer ``conversation_busy``.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_continuable_helpers import continuation_runtime as _continuation_runtime

from kiro_crew.process_identity import ProcessHandle
from kiro_crew.subagent import SubagentInfo
from kiro_crew.testing.wait import await_until

continuation_runtime = _continuation_runtime
_FENCED_START = "kiro_crew.subagent_manager.fenced_start"
pytestmark = pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory")


@pytest.mark.asyncio
@pytest.mark.parametrize("survives_the_cancel", [False, True])
async def test_a_run_stopped_while_its_session_loads_can_be_continued(
    continuation_runtime, monkeypatch, survives_the_cancel
):
    world = continuation_runtime
    await asyncio.to_thread(world.enroll_collision)
    sessions, manager = world.new_manager()
    try:
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            root = manager.spawn("task", agent="worker", keep=True, cwd=world.project)
            assert root is not None and not root.error
            await await_until(manager._tasks[root.id], what="the first run finishing")
            assert not root.error

            loading = asyncio.Event()

            async def never_loaded():
                loading.set()
                await asyncio.wait_for(asyncio.Event().wait(), timeout=30)

            provider_class = type(world.made[-1])
            alive = [True]
            asked = asyncio.Event()

            async def survived(_handle):
                asked.set()
                return alive[0]

            if survives_the_cancel:
                handle = ProcessHandle(4242, "start", None, {})
                monkeypatch.setattr(f"{_FENCED_START}.process_handle_of", lambda _session: handle)
                monkeypatch.setattr(f"{_FENCED_START}.process_survived_async", survived)
                monkeypatch.setattr(f"{_FENCED_START}._only_zombies_left", lambda _handles: False)
            with patch.object(provider_class, "start", lambda _self: never_loaded()):
                stopped = manager.continue_conversation(root.id, "more", cwd=world.project)
                assert stopped is not None and not stopped.error
                await await_until(loading, what="the continuation's session loading")
                assert await manager.cancel(stopped.id)

                if survives_the_cancel:
                    # The start has unwound and its process is still up: a second one
                    # must not load the session.
                    await await_until(asked, what="the refused start's process being asked about")
                    held = manager.continue_conversation(root.id, "too early", cwd=world.project)
                    assert held is not None and held.error.startswith("conversation_busy")
                    alive[0] = False
                assert stopped.error == ""
                await await_until(stopped._late_kill, what="the refused start's process exiting")

            assert stopped.user_stopped
            assert not stopped.process_stop_unconfirmed

            again = await manager.continue_conversation_async(root.id, "again", cwd=world.project)
            assert again is not None and not again.error, again.error
            await await_until(manager._tasks[again.id], what="the next continuation finishing")
            assert not again.error
    finally:
        await await_until(
            asyncio.create_task(sessions.close_all(drain_timeout=0)), what="the sessions closing"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("still_up", ["start", "child", "late_record", "kas_close"])
async def test_a_refused_start_stays_held_while_anything_of_it_may_run(monkeypatch, still_up):
    # The start has not unwound, its process tree still stands, that process was recorded
    # only after the stop, or a KAS start could not confirm its runtime ended.
    from kiro_crew.subagent_manager import fenced_start

    up = [True]
    asked = asyncio.Event()

    async def survived(_handle):
        asked.set()
        return still_up in ("child", "late_record") and up[0]

    reads = []

    def handle_of(_session):
        reads.append(None)
        recorded = still_up != "late_record" or len(reads) > 1
        return ProcessHandle(4242 if recorded else None, "start", None, {})

    monkeypatch.setattr(fenced_start, "process_survived_async", survived)
    monkeypatch.setattr(fenced_start, "_only_zombies_left", lambda _handles: False)
    monkeypatch.setattr(fenced_start, "process_handle_of", handle_of)
    provider = SimpleNamespace(_kas_shutdown_unconfirmed=still_up == "kas_close")
    token = object()
    starting = {token: provider}
    refused = fenced_start.RefusedStarts(starting, dict(starting))
    if still_up != "start":
        starting.clear()
    info = SubagentInfo(id="held", task="task")
    fenced_start.hold_until_exited(info, refused, set())
    assert info.process_stop_unconfirmed
    if still_up == "kas_close":
        await await_until(info._late_kill, what="the refused start being judged")
        assert info.process_stop_unconfirmed
        return
    if still_up in ("child", "late_record"):
        await await_until(asked, what="the process tree being asked about")
        assert info.process_stop_unconfirmed
    up[0] = False
    starting.clear()
    await await_until(info._late_kill, what="the refused start being judged")
    assert not info.process_stop_unconfirmed


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["client", "starting_runtime", "starting_runtime_root"])
@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("times_out", [False, True])
async def test_a_pidless_start_waits_for_its_recorded_survivors(
    monkeypatch, owner, late, times_out
):
    from kiro_crew.subagent_manager import fenced_start
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    holder = SimpleNamespace(_pid=None, _unreaped_pids=())
    provider = SimpleNamespace(_client=holder)
    if owner != "client":
        provider._client = SimpleNamespace(_pid=None)
        # A respawn that left nothing does not hide what the first runtime left.
        provider._starting_runtimes = (holder, SimpleNamespace(_pid=None))
    token = object()
    starting = {token: provider}
    refused = fenced_start.RefusedStarts(starting, dict(starting))
    alive = True
    observed = asyncio.Event()

    async def survived(handle):
        assert handle.pid == UNALLOCATABLE_PID
        observed.set()
        return alive

    def survivor_runs(survivors):
        if not survivors:
            return False
        assert list(survivors) == [UNALLOCATABLE_PID]
        # Read first: once the loop hears of the check, the test may end the survivor.
        running = alive
        loop.call_soon_threadsafe(observed.set)
        return running

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(fenced_start, "process_survived_async", survived)
    monkeypatch.setattr(fenced_start, "_only_zombies_left", lambda _handles: False)
    monkeypatch.setattr(fenced_start, "_any_survivor_runs", survivor_runs)
    if times_out:
        monkeypatch.setattr("kiro_crew.subagent._TEARDOWN_KILL_TIMEOUT", 0)

    def record():
        if owner == "starting_runtime_root":
            holder._pid = UNALLOCATABLE_PID
        else:
            holder._unreaped_pids = (UNALLOCATABLE_PID,)

    if not late:
        record()
    info = SubagentInfo(id="survivor", task="task")
    fenced_start.hold_until_exited(info, refused, set())
    try:
        if late:
            record()
        starting.clear()
        # Finish on either observation or a premature verdict, so the red case
        # fails an assertion instead of waiting for a test timeout.
        observed_task = asyncio.create_task(observed.wait())
        try:
            await await_until(
                asyncio.create_task(
                    asyncio.wait(
                        (observed_task, info._late_kill), return_when=asyncio.FIRST_COMPLETED
                    )
                ),
                what="the survivor check or the hold's verdict",
            )
            assert observed.is_set(), "the surviving process was never checked"
            assert info.process_stop_unconfirmed
        finally:
            observed_task.cancel()
            await asyncio.gather(observed_task, return_exceptions=True)
    finally:
        alive = False
        starting.clear()
        await await_until(info._late_kill, what="the recorded survivor exiting")
    assert info.process_stop_unconfirmed is times_out


@pytest.mark.asyncio
async def test_survivor_identities_are_read_once_off_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.subagent_manager import fenced_start
    from kiro_crew.testing.ids import unallocatable_pids

    at_stop, during_start, at_last_look = unallocatable_pids(3)
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    reads: dict[int, list[int]] = {pid: [] for pid in (at_stop, during_start, at_last_look)}
    identified = {pid: asyncio.Event() for pid in reads}
    ending, ended = asyncio.Event(), asyncio.Event()
    holder = SimpleNamespace(_pid=None, _unreaped_pids=(at_stop,))
    provider = SimpleNamespace(_client=holder)
    token = object()
    starting = {token: provider}
    expected = {at_stop: None, during_start: "during", at_last_look: "last"}

    def start_id(pid: int) -> str | None:
        reads[pid].append(threading.get_ident())
        loop.call_soon_threadsafe(identified[pid].set)
        return expected[pid]

    async def engines_ended(*, of: object) -> None:
        ending.set()
        await await_until(ended, what="the last survivor being listed")

    def survivor_runs(survivors: dict[int, str | None]) -> bool:
        assert survivors == expected
        return False

    monkeypatch.setattr(fenced_start.platform_compat, "get_process_start_id", start_id)
    monkeypatch.setattr(fenced_start, "given_up_engines_ended", engines_ended)
    # Identity capture is distinct from the subsequent liveness probes.
    monkeypatch.setattr(fenced_start, "_any_survivor_runs", survivor_runs)
    info = SubagentInfo(id="off-loop-survivors", task="task")
    fenced_start.hold_until_exited(
        info, fenced_start.RefusedStarts(starting, dict(starting)), set()
    )
    try:
        await await_until(identified[at_stop], what="the stop-time survivor's identity")
        assert info.process_stop_unconfirmed
        holder._unreaped_pids = (at_stop, during_start)
        await await_until(identified[during_start], what="the late survivor's identity")
        assert info.process_stop_unconfirmed
        starting.clear()
        await await_until(ending, what="the start unwinding before the last look")
        assert info.process_stop_unconfirmed
        holder._unreaped_pids = (at_stop, during_start, at_last_look)
    finally:
        starting.clear()
        ended.set()
        await await_until(info._late_kill, what="the survivor hold ending")
    assert not info.process_stop_unconfirmed
    assert all(len(threads) == 1 for threads in reads.values()), reads
    assert all(loop_thread not in threads for threads in reads.values()), reads


@pytest.mark.asyncio
async def test_the_hold_waits_for_an_engine_still_being_given_up(monkeypatch):
    # The hung engine's end runs beside the next try and lists what it left only when done.
    from kiro_crew.acp.kas_hung_start import end_given_up
    from kiro_crew.subagent_manager import fenced_start
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    hung = SimpleNamespace(_pid=None, _unreaped_pids=())
    provider = SimpleNamespace(_client=None, _starting_runtimes=(hung,))
    checked = []
    monkeypatch.setattr(
        fenced_start, "_any_survivor_runs", lambda survivors: checked.extend(survivors)
    )
    wait_for_engines = fenced_start.given_up_engines_ended
    decided, listed = asyncio.Event(), asyncio.Event()

    async def waits(of=None):
        decided.set()
        await wait_for_engines(of=of)

    async def end():
        await listed.wait()
        hung._unreaped_pids = (UNALLOCATABLE_PID,)

    monkeypatch.setattr(fenced_start, "given_up_engines_ended", waits)
    ending = end_given_up(hung, end, of=provider)
    info = SubagentInfo(id="given-up", task="task")
    fenced_start.hold_until_exited(
        info, fenced_start.RefusedStarts({}, {object(): provider}), set()
    )
    # A hold that does not wait for that end is over before the survivor is listed.
    info._late_kill.add_done_callback(lambda _done: decided.set())
    await await_until(decided, what="the hold waiting for the hung engine, or its verdict")
    assert not info._late_kill.done()
    listed.set()
    await await_until(ending, what="the hung engine's end")
    await await_until(info._late_kill, what="the hold's verdict")
    assert checked == [UNALLOCATABLE_PID]
    assert not info.process_stop_unconfirmed


@pytest.mark.parametrize(
    ("exists", "zombie", "seen", "now", "runs"),
    [
        (True, False, "first", "first", True),
        (True, None, "first", "first", True),
        (True, False, None, "first", True),
        (True, False, "first", None, True),
        (True, True, "first", "first", False),
        (True, False, "first", "reused", False),
        (False, None, "first", None, False),
    ],
)
def test_a_survivor_counts_only_while_that_very_process_runs(
    monkeypatch, exists, zombie, seen, now, runs
):
    from kiro_crew.subagent_manager import fenced_start
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    compat = fenced_start.platform_compat
    monkeypatch.setattr(compat, "pid_exists", lambda _pid: exists)
    monkeypatch.setattr(compat, "pid_is_zombie", lambda _pid: zombie)
    monkeypatch.setattr(compat, "get_process_start_id", lambda _pid: now)
    assert fenced_start._any_survivor_runs({UNALLOCATABLE_PID: seen}) is runs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scans", "running", "held"),
    [
        ([{}, {}], (), False),  # only zombies, which no init may ever reap
        ([{}, {7: 1}], (), True),  # a child forked while the first scan read the table
        ([None], (), True),  # unreadable, or not Linux
        ([{}, {}], ("root",), True),
        ([{}, {}], ("child",), True),
        ([{}, {}], ("hidden",), True),  # a table that does not show other users' processes
    ],
)
async def test_only_a_group_of_zombies_ends_the_hold_at_the_deadline(
    monkeypatch, scans, running, held
):
    from kiro_crew.subagent_manager import fenced_start
    from kiro_crew.testing.ids import unallocatable_pids

    root, child = unallocatable_pids(2)
    alive = {{"root": root, "child": child}.get(name) for name in running}

    async def survived(_handle):
        return True

    compat = fenced_start.platform_compat
    scan = iter(scans)
    monkeypatch.setattr("kiro_crew.subagent._TEARDOWN_KILL_TIMEOUT", 0)
    monkeypatch.setattr(fenced_start, "process_survived_async", survived)
    monkeypatch.setattr(compat, "linux_pgroup_members", lambda _pgid: next(scan))
    init_entry = None if "hidden" in running else compat.ProcStat()
    monkeypatch.setattr(compat, "read_proc_stat", lambda _pid: init_entry)
    monkeypatch.setattr(compat, "pid_exists", lambda _pid: True)
    monkeypatch.setattr(compat, "pid_is_zombie", lambda pid: pid not in alive)
    # An unreadable start id is no proof that the number was reused.
    monkeypatch.setattr(compat, "get_process_start_id", lambda _pid: None)
    handle = ProcessHandle(root, "start", root, {child: ("start", b"node")})
    outcome = await fenced_start._seen_out(fenced_start.RefusedStarts({}, {}), [handle], {})
    assert outcome == ((fenced_start._STILL_ALIVE, True) if held else (None, False))


@pytest.mark.asyncio
@pytest.mark.parametrize("reap", ["survivor", "error", "gone"])
@pytest.mark.parametrize("root_survived", [False, True])
async def test_failed_start_escapees_keep_the_roots_survivor_record(
    monkeypatch, reap, root_survived
):
    from kiro_crew.acp import runtime_spawn_launch
    from kiro_crew.testing.ids import unallocatable_pids

    root, child = unallocatable_pids(2)
    prior = (root,) if root_survived else ()
    runtime = SimpleNamespace(
        _unreaped_pids=prior,
        _process_tree_confirmed_dead=not root_survived,
        _FAILED_START_REAP_WAIT=0,
    )

    def prune(_pending):
        if reap == "error":
            raise OSError("reap failed")
        return [child] if reap == "survivor" else []

    monkeypatch.setattr("kiro_crew.acp.runtime._prune_dead_descendants", prune)
    await runtime_spawn_launch._kill_failed_start_escapees(
        runtime, {child: ("start-child", "node")}
    )
    assert runtime._unreaped_pids == prior + (() if reap == "gone" else (child,))
    assert runtime._process_tree_confirmed_dead is (reap == "gone" and not root_survived)


@pytest.mark.asyncio
@pytest.mark.parametrize("placement_kind", ["dedicated", "shared", "respawn"])
async def test_only_a_dedicated_start_names_its_starting_runtime(
    tmp_path, monkeypatch, placement_kind
):
    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.providers.acp import AcpProvider
    from kiro_crew.providers.chat_share import ChatSharePlacement

    provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
    provider._client._work_dir = str(tmp_path)
    provider._client._agent = "kirocrew"
    provider._client._resume_session_id = ""
    runtime = MagicMock()
    runtime.spawn = AsyncMock(side_effect=asyncio.CancelledError)
    runtimes = [runtime]
    if placement_kind == "respawn":
        dead = MagicMock()
        dead.spawn = AsyncMock()
        dead.is_alive.return_value = False
        dead.kill = AsyncMock()
        runtimes.insert(0, dead)
    if placement_kind == "shared":
        runtimes.insert(0, MagicMock())
        placement = MagicMock(spec=ChatSharePlacement)

        async def place(factory, _scratch):
            return await factory()

        placement.place = AsyncMock(side_effect=place)
        provider._prejoined_chat_share = placement
    monkeypatch.setattr(
        "kiro_crew.providers.chat_share.resolve_chat_share", AsyncMock(return_value=None)
    )
    runtimes_started = list(runtimes)
    with patch("kiro_crew.providers.acp.AcpRuntime", side_effect=runtimes):
        with pytest.raises(asyncio.CancelledError):
            await provider._start_kiro_runtime_impl({}, {})
    runtime.spawn.assert_awaited_once()
    # A respawn is remembered beside the runtime it replaced; a shared one never is.
    assert getattr(provider, "_starting_runtimes", ()) == (
        () if placement_kind == "shared" else tuple(runtimes_started)
    )
