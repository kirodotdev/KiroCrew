"""``AcpRuntime`` process death and the diagnostics it leaves.

Death propagation to futures and queues, the registry entries an observed exit and
a kill retire, the death-log severity split, the returncode label before the reap
lands, and the exit reason built from the child's last stderr line.
"""

import asyncio
import logging
import signal
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime, _next, _register, _start_reader, _stop_reader
from redaction_structured_cases import github_classic

from kiro_crew import platform_compat
from kiro_crew.acp.runtime import AcpRuntimeDead
from kiro_crew.testing.wait import await_until

# An AWS key ID is an Identifier with the structured detectors on, so the
# credential these tests expect to be redacted is a GitHub token.
SECRET = github_classic(seed=16)

# ── Process death propagation ──


@pytest.mark.asyncio
async def test_process_exit_marks_dead_and_poisons_queues():
    rt, reader, _ = _make_runtime()
    q = _register(rt, "sA", "sB")
    fut: asyncio.Future = asyncio.get_event_loop().create_future()
    rt._pending_requests[3] = fut
    task = await _start_reader(rt)
    try:
        reader.feed_eof()  # empty readline → process exited
        # Pending future fails, every session queue gets a None poison sentinel.
        with pytest.raises(AcpRuntimeDead):
            await await_until(fut, what="the pending request's future")
        assert await _next(q["sA"]) is None
        assert await _next(q["sB"]) is None
        assert rt._dead is True
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_mark_dead_is_idempotent():
    rt, _, _ = _make_runtime()
    q = _register(rt, "sA")
    rt._mark_dead("first")
    rt._mark_dead("second")  # no-op, must not double-poison or raise
    assert await _next(q["sA"]) is None
    assert q["sA"].empty()


# ── An exit the reader OBSERVES retires the registry entries too ─────────────
#
# ``_kill_inner`` untracks the root after its own reap. A root killed from outside
# reached no kill, so its ``kiro_session_pids.txt`` / ``kiro_pids.txt`` lines
# survived until the periodic sweep's next tick, up to 300s. Measured on the
# nightly leak gate: SIGKILL of a background runtime left its line for 293s. The
# reader loop's EOF branch now retires the two entries once the exit is CONFIRMED,
# and only then -- a closed stdout on a process that is still running, or one
# whose exit cannot be confirmed within the reap window, keeps its lines.


def _track_untracks(monkeypatch, rt_mod, *, pid_exists: bool):
    """Record every identity-bound retirement; the real one is pinned in
    test_pid_lifecycle.py against the files themselves."""
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(
        rt_mod, "_untrack_root_by_identity", lambda p, tok: calls.append((p, tok)) or True
    )
    monkeypatch.setattr(rt_mod.platform_compat, "pid_exists", lambda p: pid_exists)
    # The POSIX retirement. Windows drains the tree instead (pinned below).
    monkeypatch.setattr(rt_mod.platform_compat, "IS_WINDOWS", False)
    return calls


@pytest.mark.asyncio
async def test_observed_exit_retires_registry_entries_once_reaped(monkeypatch):
    """EOF on a root that the child watcher then reaps: both entries are dropped."""
    import kiro_crew.acp.runtime as rt_mod

    rt, reader, proc = _make_runtime()
    rt._spawn_start_token = "tok-4242"
    calls = _track_untracks(monkeypatch, rt_mod, pid_exists=False)

    async def _reap():  # the reap lands after EOF, as in the field
        proc.returncode = -9
        return -9

    proc.wait = _reap
    pending: asyncio.Future = asyncio.get_running_loop().create_future()
    rt._pending_requests[1] = pending
    task = await _start_reader(rt)
    try:
        reader.feed_eof()
        await await_until(task, what="the reader loop exiting")
    finally:
        await _stop_reader(task)
    assert rt._dead is True
    # The reason a pending caller fails with names the code the reap measured.
    with pytest.raises(AcpRuntimeDead, match=r"^process exited \(rc=-9\b"):
        pending.result()
    # Bound to the identity read at spawn, never to the bare number.
    assert calls == [(4242, "tok-4242")]
    # The status the wait measured reaches the retained summary: a turn or a
    # cron that records this death sees the real code, not ``<not reaped>``.
    assert rt._death_label == "-9"
    assert rt._death_summary is not None and "returncode=-9" in rt._death_summary


@pytest.mark.asyncio
async def test_observed_exit_keeps_tracking_while_the_root_still_runs(monkeypatch):
    """A closed stdout is not an exit. A root that never exits within the reap
    window, or one whose pid still answers after the wait, stays tracked -- an
    untracked live process is invisible to every reaper for the host's uptime."""
    import kiro_crew.acp.runtime as rt_mod

    # Wait times out: the process closed its pipe and kept running.
    rt, reader, proc = _make_runtime()
    calls = _track_untracks(monkeypatch, rt_mod, pid_exists=False)
    rt._KILL_REAP_TIMEOUT = 0.05

    async def _never_exits():
        # flake-ok: pre-existing stand-in proc.wait that never returns inside the 50 ms reap window, moved verbatim; tracked for a de-flake pass
        # nosemgrep: kirocrew.test-sleep-as-barrier -- the stubbed proc.wait's own hang, which the reap timeout cuts, moved verbatim; tracked for a de-flake pass
        await asyncio.sleep(10)

    proc.wait = _never_exits
    pending: asyncio.Future = asyncio.get_running_loop().create_future()
    rt._pending_requests[1] = pending
    task = await _start_reader(rt)
    try:
        reader.feed_eof()
        await await_until(task, what="the reader loop exiting")
    finally:
        await _stop_reader(task)
    assert calls == []
    # The status was never read, and the reason says so rather than ``rc=None``.
    with pytest.raises(AcpRuntimeDead, match=r"^process exited \(rc=<not reaped>\)$"):
        pending.result()

    # Reaped by the watcher's account, yet the pid still answers: retain.
    rt, reader, proc = _make_runtime()
    calls = _track_untracks(monkeypatch, rt_mod, pid_exists=True)
    proc.returncode = 1
    task = await _start_reader(rt)
    try:
        reader.feed_eof()
        await await_until(task, what="the reader loop exiting")
    finally:
        await _stop_reader(task)
    assert calls == []


@pytest.mark.asyncio
async def test_eof_inside_an_oversize_line_retires_the_same_way(monkeypatch):
    """The other observed-EOF return: stdout closes mid-oversize-line. Same
    confirmed exit, same retirement -- a sibling left to the sweep would carry
    the very 300s window the empty-line branch closes."""
    import kiro_crew.acp.runtime as rt_mod

    rt, reader, proc = _make_runtime()
    rt._spawn_start_token = "tok-4242"
    calls = _track_untracks(monkeypatch, rt_mod, pid_exists=False)
    proc.returncode = 137
    task = await _start_reader(rt)
    try:
        # Over the reader's line limit with no newline, then EOF: readuntil raises
        # LimitOverrunError, the drain hits IncompleteReadError.
        reader.feed_data(b"x" * (reader._limit + 1))
        reader.feed_eof()
        await await_until(task, what="the reader loop exiting")
    finally:
        await _stop_reader(task)
    assert rt._dead is True
    assert calls == [(4242, "tok-4242")]


@pytest.mark.asyncio
async def test_observed_exit_on_windows_drains_the_tree_instead(monkeypatch):
    """A sweep ends only the Windows descendants a registry line names, so the
    confirmed exit drains the root's tree, which retires the root's lines itself."""
    import kiro_crew.acp.runtime as rt_mod

    rt, reader, proc = _make_runtime()
    calls = _track_untracks(monkeypatch, rt_mod, pid_exists=False)
    monkeypatch.setattr(rt_mod.platform_compat, "IS_WINDOWS", True)
    drained = []

    async def _drain(process):
        drained.append(process)
        return True

    monkeypatch.setattr(rt_mod.platform_compat, "terminate_windows_asyncio_tree", _drain)
    proc.returncode = 1
    task = await _start_reader(rt)
    try:
        reader.feed_eof()
        await await_until(task, what="the reader loop exiting")
    finally:
        await _stop_reader(task)
    assert drained == [proc]
    assert calls == []


# ── Death-log severity: deliberate teardown vs genuine death ──
#
# A warm-pool TTL recycle tears runtimes down via kill() on a schedule; logging
# that at the same severity and shape as a crash made `kirocrew logs` misreport
# routine recycling as process death. These tests pin the split: kill() → INFO,
# every genuine death path → WARNING, and the state transitions identical.


def _death_records(caplog):
    """The 'AcpRuntime dead' records, selected by the raw log template so the
    assertions can check levelname (severity) separately from message shape."""
    return [r for r in caplog.records if str(r.msg).startswith("AcpRuntime dead")]


def _neuter_kill_side_effects(monkeypatch, proc):
    """Keep kill() away from the host: never signal the fake PID (4242 could be
    a real process), never touch the PID-tracking files.

    The Windows stand-in awaits ``process.wait()`` like the real
    ``terminate_windows_asyncio_tree``, since that populates ``returncode``, and with the
    same bound so a child that never exits fails instead of hanging.
    """
    import kiro_crew.acp.runtime as rt_mod

    proc.wait = AsyncMock(return_value=0)

    async def _drain_windows_tree(process):
        await asyncio.wait_for(
            process.wait(),
            timeout=rt_mod.platform_compat._WINDOWS_TREE_REAP_TIMEOUT_SECS,
        )
        return True

    monkeypatch.setattr(rt_mod.platform_compat, "kill_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(
        rt_mod.platform_compat, "terminate_windows_asyncio_tree", _drain_windows_tree
    )
    monkeypatch.setattr(rt_mod.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt_mod, "_untrack_pid", lambda p: None)
    monkeypatch.setattr(rt_mod, "_untrack_session_pid", lambda p: None)


@pytest.mark.asyncio
async def test_deliberate_kill_logs_info_and_still_fails_pending_futures(caplog, monkeypatch):
    """A deliberate kill(expected=True) of a LIVE runtime (pool recycle /
    session shutdown) must log the death at INFO — no WARNING — while
    everything non-log stays identical: pending futures still fail with
    AcpRuntimeDead and session queues are poisoned."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    q = _register(rt, "sA")
    fut: asyncio.Future = asyncio.get_event_loop().create_future()
    rt._pending_requests[7] = fut

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(expected=True)

    records = _death_records(caplog)
    assert [r.levelname for r in records] == ["INFO"]
    assert "killed" in records[0].getMessage()
    # Severity-only change: waiters still learn the runtime died.
    with pytest.raises(AcpRuntimeDead):
        await await_until(fut, what="the pending request's future")
    assert await _next(q["sA"]) is None


@pytest.mark.asyncio
async def test_a_kill_keeps_the_mcp_log_of_a_descendant_the_awaited_pass_records(
    tmp_path, monkeypatch
):
    """The engine recorded only by the descendant pass the kill waits for is kept too."""
    from kiro_crew.acp import runtime_process_tree
    from kiro_crew.config.paths import config_dir
    from kiro_crew.testing.ids import unallocatable_pids

    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    (engine,) = unallocatable_pids(1)
    written = runtime_process_tree.TreePass("written", record={engine: ("start-id", "kiro-cli")})
    monkeypatch.setattr(runtime_process_tree, "guarded_tree_pass", AsyncMock(return_value=written))
    monkeypatch.setattr(platform_compat, "get_process_start_id", {engine: "start-id"}.get)

    async def _pass_settles(*_a, **_kw):
        # The background pass finishes inside the kill's bounded wait.
        await rt._snapshot_descendants()
        return True

    monkeypatch.setattr(rt, "wait_tree_recorded", _pass_settles)
    log = tmp_path / "kiro-home" / "logs" / f"20261219T000000000-{engine}" / "mcp.log"
    log.parent.mkdir(parents=True)
    log.write_text("marker W\n", encoding="utf-8")

    await rt.kill(expected=True)

    kept = config_dir() / "logs" / "exited-runtimes" / log.parent.name / "mcp.log"
    assert kept.is_file() and kept.read_text(encoding="utf-8") == "marker W\n"


@pytest.mark.asyncio
async def test_a_failed_starts_teardown_keeps_the_mcp_log_of_its_escapees(tmp_path, monkeypatch):
    """A failed start hands its recorded tree to the escapee reap, not to the kill, and the
    kill still keeps the engine below the sandbox launcher, held by that record's pass."""
    from kiro_crew.acp import runtime_process_tree
    from kiro_crew.config.paths import config_dir
    from kiro_crew.testing.ids import unallocatable_pids

    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    (engine,) = unallocatable_pids(1)
    written = runtime_process_tree.TreePass("written", record={engine: ("start-id", "node")})
    monkeypatch.setattr(runtime_process_tree, "guarded_tree_pass", AsyncMock(return_value=written))
    monkeypatch.setattr(platform_compat, "get_process_start_id", {engine: "start-id"}.get)
    monkeypatch.setattr(rt, "settle_stderr", AsyncMock())
    # No signal reaches the engine: the escapee reap is a stand-in.
    monkeypatch.setattr(rt, "_kill_failed_start_escapees", AsyncMock())
    log = tmp_path / "kiro-home" / "logs" / f"20261219T000000000-{engine}" / "mcp.log"
    log.parent.mkdir(parents=True)
    log.write_text("marker F\n", encoding="utf-8")

    await rt._failed_start_cleanup()

    kept = config_dir() / "logs" / "exited-runtimes" / log.parent.name / "mcp.log"
    assert kept.is_file() and kept.read_text(encoding="utf-8") == "marker F\n"


@pytest.mark.asyncio
async def test_an_exit_keeps_the_mcp_log_a_start_pruned_before_the_copy(tmp_path, monkeypatch):
    """Another start deletes the exited runtime's folder before the copy: the log the
    descendant pass held open is still kept, and the tool reads it."""
    import shutil

    import kiro_crew.acp.runtime as rt_mod
    from kiro_crew import diagnostics
    from kiro_crew.acp import runtime_process_tree
    from kiro_crew.config.paths import config_dir
    from kiro_crew.testing.ids import unallocatable_pids

    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    # The host's own kiro-log folders never feed the case.
    monkeypatch.setattr(diagnostics, "_kiro_log_dirs", lambda: [])
    rt, _, proc = _make_runtime()
    (engine,) = unallocatable_pids(1)
    written = runtime_process_tree.TreePass("written", record={engine: ("start-id", "node")})
    monkeypatch.setattr(runtime_process_tree, "guarded_tree_pass", AsyncMock(return_value=written))
    monkeypatch.setattr(platform_compat, "get_process_start_id", {engine: "start-id"}.get)
    log = tmp_path / "kiro-home" / "logs" / f"20261219T000000000-{engine}" / "mcp.log"
    log.parent.mkdir(parents=True)
    log.write_text("marker P\n", encoding="utf-8")
    await rt._snapshot_descendants()

    shutil.rmtree(log.parent)
    # The tree drain and the registry untrack after the copy stay off the host.
    monkeypatch.setattr(rt_mod.platform_compat, "terminate_windows_asyncio_tree", AsyncMock())
    monkeypatch.setattr(rt_mod.platform_compat, "pid_exists", lambda p: True)
    proc.returncode = 0
    proc.wait = AsyncMock(return_value=0)
    await rt._retire_tracking_after_exit()

    kept = config_dir() / "logs" / "exited-runtimes" / log.parent.name / "mcp.log"
    assert kept.is_file() and kept.read_text(encoding="utf-8") == "marker P\n"
    assert f"=== {log.parent.name}/mcp.log" in diagnostics.read_kiro_cli_logs()


@pytest.mark.asyncio
async def test_a_written_pass_publishes_its_record_before_it_holds_the_logs(monkeypatch):
    """A kill that cancels a pass in the hold's file work still sees every descendant the
    pass wrote: the record is published before the hold awaits."""
    from kiro_crew import diagnostics_kiro_home_logs
    from kiro_crew.acp import runtime_process_tree
    from kiro_crew.testing.ids import unallocatable_pids

    rt, _, _ = _make_runtime()
    rt._start_time = "start-root"
    gone, engine = unallocatable_pids(2)
    # A descendant the pass drops is not among the processes whose logs it holds.
    rt._child_pids = {gone: ("start-gone", "node")}
    record = {engine: ("start-id", "node")}
    written = runtime_process_tree.TreePass("written", record=record)
    monkeypatch.setattr(runtime_process_tree, "guarded_tree_pass", AsyncMock(return_value=written))
    seen: list[tuple[object, dict, dict]] = []

    async def off_loop(work, held, ids, spawned_at):
        seen.append((work, dict(rt._child_pids), dict(ids)))

    monkeypatch.setattr(diagnostics_kiro_home_logs, "off_loop", off_loop)
    await rt._snapshot_descendants()

    assert seen == [
        (diagnostics_kiro_home_logs.hold, record, {rt._pid: "start-root", engine: "start-id"})
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["written", "write_failed"])
async def test_a_number_a_dropped_child_left_is_never_held_or_copied(
    tmp_path, monkeypatch, outcome
):
    """Another process took a recorded child's number: neither a pass that drops the child nor
    one that keeps its stale entry holds that process's log, and the exit copies none of it."""
    import kiro_crew.acp.runtime as rt_mod
    from kiro_crew.acp import runtime_process_tree
    from kiro_crew.config.paths import config_dir
    from kiro_crew.testing.ids import unallocatable_pids

    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    rt, _, proc = _make_runtime()
    gone, engine = unallocatable_pids(2)
    engine_record = {engine: ("start-engine", "node")}
    rt._child_pids = {gone: ("start-gone", "node")}
    if outcome == "write_failed":
        rt._child_pids.update(engine_record)
    found = runtime_process_tree.TreePass(outcome, record=engine_record)
    monkeypatch.setattr(runtime_process_tree, "guarded_tree_pass", AsyncMock(return_value=found))
    live_ids = {gone: "start-new", engine: "start-engine"}
    monkeypatch.setattr(platform_compat, "get_process_start_id", live_ids.get)
    folders = {}
    for pid in (gone, engine):
        log = tmp_path / "kiro-home" / "logs" / f"20261219T000000000-{pid}" / "mcp.log"
        log.parent.mkdir(parents=True)
        log.write_text(f"marker {pid}\n", encoding="utf-8")
        folders[pid] = log.parent.name
    await rt._snapshot_descendants()
    assert folders[gone] not in rt._held_logs and folders[engine] in rt._held_logs

    monkeypatch.setattr(rt_mod.platform_compat, "terminate_windows_asyncio_tree", AsyncMock())
    monkeypatch.setattr(rt_mod.platform_compat, "pid_exists", lambda p: True)
    proc.returncode = 0
    proc.wait = AsyncMock(return_value=0)
    await rt._retire_tracking_after_exit()

    kept = config_dir() / "logs" / "exited-runtimes"
    assert not (kept / folders[gone]).exists()
    assert (kept / folders[engine] / "mcp.log").read_text(encoding="utf-8") == f"marker {engine}\n"


@pytest.mark.asyncio
async def test_a_descendant_pass_holds_the_newest_log_of_each_process_and_a_refused_one_none(
    tmp_path, monkeypatch
):
    """A refused pass holds nothing; a written one holds only the newest folder of a
    process, and a later pass adds none for a process already held."""
    import os

    from kiro_crew.acp import runtime_process_tree
    from kiro_crew.testing.ids import unallocatable_pids

    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    rt, _, _ = _make_runtime()
    (engine,) = unallocatable_pids(1)

    def folder(stamp: str, mtime: float) -> str:
        log = tmp_path / "kiro-home" / "logs" / f"{stamp}-{engine}" / "mcp.log"
        log.parent.mkdir(parents=True)
        log.write_text("x\n", encoding="utf-8")
        os.utime(log, (mtime, mtime))
        return log.parent.name

    folder("20261219T000000000", 1_797_000_000.0)
    newer = folder("20261219T000001000", 1_797_000_001.0)
    tree_pass = AsyncMock(return_value=runtime_process_tree.TreePass("refused"))
    monkeypatch.setattr(runtime_process_tree, "guarded_tree_pass", tree_pass)
    # Recorded already, so only the refusal keeps the first pass from holding its log.
    rt._child_pids = {engine: ("start-id", "node")}
    monkeypatch.setattr(platform_compat, "get_process_start_id", {engine: "start-id"}.get)
    try:
        await rt._snapshot_descendants()
        assert getattr(rt, "_held_logs", None) == {}

        tree_pass.return_value = runtime_process_tree.TreePass(
            "written", record={engine: ("start-id", "node")}
        )
        await rt._snapshot_descendants()
        assert list(rt._held_logs) == [newer]

        folder("20261219T000002000", 1_797_000_002.0)
        await rt._snapshot_descendants()
        assert list(rt._held_logs) == [newer]
    finally:
        for held in getattr(rt, "_held_logs", {}).values():
            held.close()


@pytest.mark.asyncio
async def test_kill_default_is_unexpected_and_warns(caplog, monkeypatch):
    """A bare kill() keeps the WARNING: the default is fail-safe so every
    cleanup kill on a failure path — initialize()'s failed-spawn cleanup, a
    failed session setup — and any future call site stays a WARNING without
    opting in."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill()

    assert [r.levelname for r in _death_records(caplog)] == ["WARNING"]


@pytest.mark.asyncio
async def test_kill_reason_lands_in_death_log_and_summary(caplog, monkeypatch):
    """kill(reason=...) attributes the death: the reason must appear in the
    'AcpRuntime dead' log line AND be retained by death_summary() alongside
    returncode and stderr tail. Field motivation: three unattributed
    'killed [returncode=None]' deaths in five days — one under a live cron
    turn — were undiagnosable because no caller identified itself."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(expected=True, reason="warm mint teardown")

    records = _death_records(caplog)
    assert len(records) == 1
    assert "killed (warm mint teardown)" in records[0].getMessage()
    summary = rt.death_summary()
    assert summary is not None
    assert "killed (warm mint teardown)" in summary
    assert "returncode=" in summary
    assert "stderr_tail:" in summary


@pytest.mark.asyncio
async def test_death_summary_is_none_while_alive(monkeypatch):
    """death_summary() answers None until _mark_dead composes it — a live
    runtime must not advertise a stale or empty attribution."""
    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    assert rt.death_summary() is None
    await rt.kill()
    assert rt.death_summary() is not None


@pytest.mark.asyncio
async def test_death_summary_redacts_credentials_from_stderr_tail(caplog, monkeypatch):
    """The stderr tail is uninspected child output and the summary OUTLIVES
    the log: it rides AcpProcessDied into a turn's error, and a cron failure
    stringifies that into job.last_error, persisted to sandbox-visible
    crons.json. Credential material in the child's stderr must therefore be
    redacted before the summary is composed (same treatment as the send
    path's 'ACP process exited' detail)."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    secret = github_classic(seed=102)
    rt._stderr_lines = [f"auth error: token {secret} rejected"]

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(expected=True, reason="warm mint teardown")

    summary = rt.death_summary()
    assert summary is not None
    assert secret not in summary
    assert "stderr_tail:" in summary
    # The death log line gets the same redacted tail.
    for record in _death_records(caplog):
        assert secret not in record.getMessage()


@pytest.mark.asyncio
async def test_kill_refuses_info_downgrade_when_process_already_exited(caplog, monkeypatch):
    """A replacement path can observe is_alive() == False (returncode set by
    the child watcher) and kill() before the reader loop marks the death.
    That is a genuine death being reaped, not a teardown this caller started:
    expected=True must be refused and the WARNING kept."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    proc.returncode = 1  # process already exited on its own; _dead still False

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(expected=True)

    records = _death_records(caplog)
    assert [r.levelname for r in records] == ["WARNING"]
    assert "returncode=1" in records[0].getMessage()


@pytest.mark.asyncio
async def test_unexpected_process_exit_still_warns_with_diagnostic_shape(caplog):
    """A genuine death (process exited) keeps today's WARNING and its full
    diagnostic shape — reason with rc, returncode=, stderr_tail: — unchanged."""
    import logging

    rt, reader, proc = _make_runtime()
    proc.returncode = 1
    fut: asyncio.Future = asyncio.get_event_loop().create_future()
    rt._pending_requests[3] = fut
    task = await _start_reader(rt)
    try:
        with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
            reader.feed_eof()  # empty readline → process exited
            with pytest.raises(AcpRuntimeDead):
                await await_until(fut, what="the pending request's future")
    finally:
        await _stop_reader(task)

    records = _death_records(caplog)
    assert [r.levelname for r in records] == ["WARNING"]
    msg = records[0].getMessage()
    assert "process exited (rc=1)" in msg
    assert "returncode=1" in msg
    assert "stderr_tail: <none>" in msg


# ── A returncode nobody could read yet is labelled, never printed as None ─────
#
# ``_kill_inner`` marks the death BEFORE it signals, so pending waiters learn of
# it first. ``_mark_dead`` then reads ``returncode`` on a process that has not
# been reaped, and the line it wrote was indistinguishable from a child killed
# by a signal whose status was never captured: ``killed [returncode=None]
# stderr_tail: <none>`` — the shape an operator chasing an external killer had
# to work from. The status is labelled at mark time and filled in once the reap
# lands.


def _reap_records(caplog):
    """The post-reap amendment records, selected by the raw log template."""
    return [r for r in caplog.records if str(r.msg).startswith("AcpRuntime reaped after kill")]


@pytest.mark.asyncio
async def test_kill_of_live_runtime_labels_the_unreaped_returncode(caplog, monkeypatch):
    """A live runtime killed by a caller has no exit status at mark time. The
    death line must say so rather than print a bare ``returncode=None``, which
    reads as "died by signal, status unknown" — the wrong suspect."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    assert proc.returncode is None  # live: nothing has reaped it

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(reason="displaced by a new allocation")

    msg = _death_records(caplog)[0].getMessage()
    assert "returncode=<not reaped>" in msg
    assert "returncode=None" not in msg
    assert "displaced by a new allocation" in msg


@pytest.mark.asyncio
@pytest.mark.parametrize(("expected", "level"), [(False, "WARNING"), (True, "INFO")])
async def test_kill_amends_the_summary_once_the_reap_completes(
    expected, level, caplog, monkeypatch
):
    """The status IS knowable after the reap. It is written into the retained
    summary — which outlives the log, riding AcpProcessDied into a turn's error
    and a cron's last_error — and logged at the death's own severity, so an
    operator filtering one level never sees the death without the code."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)

    async def _wait():
        proc.returncode = -15  # the SIGTERM this kill just sent
        return proc.returncode

    proc.wait = _wait

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(expected=expected, reason="warm mint teardown")

    summary = rt.death_summary()
    assert summary is not None
    assert "[returncode=-15]" in summary
    assert "<not reaped>" not in summary
    assert "returncode=None" not in summary
    assert "warm mint teardown" in summary
    reaped = _reap_records(caplog)
    assert [r.levelname for r in reaped] == [level]
    assert "returncode=-15" in reaped[0].getMessage()


@pytest.mark.asyncio
async def test_reap_amendment_leaves_the_stderr_tail_untouched(caplog, monkeypatch):
    """The amendment rebuilds the line from its parts, so a child stderr line
    that happens to carry this format's own ``[returncode=...]`` shape is
    carried through verbatim. Editing the composed text instead would rewrite
    that tail as an exit status -- the diagnostic destroying its own evidence,
    in the one string that outlives the log."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    echoed = "child said [returncode=<not reaped>] on its way out"
    rt._stderr_lines = [echoed]

    async def _wait():
        proc.returncode = -15
        return proc.returncode

    proc.wait = _wait

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(reason="displaced by a new allocation")

    summary = rt.death_summary()
    assert summary is not None
    assert summary.endswith(f"stderr_tail: {echoed}")
    assert "[returncode=-15]" in summary
    # Exactly one status field, and the child's copy is not it.
    assert summary.count("[returncode=") == 2
    assert summary.count("[returncode=-15]") == 1


@pytest.mark.asyncio
async def test_reap_amendment_leaves_the_reason_untouched(caplog, monkeypatch):
    """The REASON can carry child text too, and it sits BEFORE the status field:
    ``_exit_reason`` appends the child's last stderr line, and a reader-crash
    reason embeds an exception message. So bounding a text rewrite to the first
    hit is not enough either — the first hit can be inside the reason."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    poisoned = "reader crash: boom [returncode=<not reaped>] while draining"
    rt._mark_dead(poisoned)  # a death already recorded, status not yet read

    async def _wait():
        proc.returncode = -15
        return proc.returncode

    proc.wait = _wait

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(reason="reaping a dead runtime")

    summary = rt.death_summary()
    assert summary is not None
    assert summary.startswith(poisoned)
    assert summary.endswith("[returncode=-15] stderr_tail: <none>")


@pytest.mark.asyncio
async def test_the_windows_branch_amends_the_summary_too(caplog, monkeypatch):
    """The Windows teardown runs INSTEAD of the POSIX ladder and returns from
    ``_kill_inner`` on its own, so it has to record the reap itself. Pinned with
    the platform forced rather than left to the Windows shards, because a branch
    only one CI lane reaches is a branch whose loss is invisible everywhere else
    -- and the status it carries outlives the log, riding ``AcpProcessDied`` into
    a turn's error and a cron's ``last_error``."""
    import logging

    import kiro_crew.acp.runtime as rt_mod

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    monkeypatch.setattr(rt_mod.platform_compat, "IS_WINDOWS", True)

    async def _wait():
        proc.returncode = 1  # a Win32 exit code, never a negative signal
        return proc.returncode

    proc.wait = _wait

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(expected=True, reason="warm mint teardown")

    summary = rt.death_summary()
    assert summary is not None
    assert "[returncode=1]" in summary
    assert "<not reaped>" not in summary
    assert "returncode=None" not in summary
    reaped = _reap_records(caplog)
    assert [r.levelname for r in reaped] == ["INFO"]


@pytest.mark.asyncio
async def test_a_slow_windows_drain_is_one_warning_and_keeps_the_process(caplog, monkeypatch):
    """A tree that outlives one bounded drain pass is pending cleanup, not lost.

    The kill still raises -- its callers retain the runtime on a raise, and the
    drain kept every pin for the cleanup sweep -- but the log says exactly that
    in one line, without a traceback. A traceback here reads in the field as the
    crash, and hides the failure that asked for the kill.
    """
    import logging

    import kiro_crew.acp.runtime as rt_mod

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    monkeypatch.setattr(rt_mod.platform_compat, "IS_WINDOWS", True)
    pending = rt_mod.platform_compat.WindowsTreeDrainPending(root_pid=4242, pending=3)

    async def _drain_is_slow(process):
        raise pending

    monkeypatch.setattr(rt_mod.platform_compat, "terminate_windows_asyncio_tree", _drain_is_slow)

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        with pytest.raises(rt_mod.platform_compat.WindowsTreeDrainPending):
            await rt.kill(reason="failed session setup cleanup")

    assert rt._process is proc, "a tree still draining dropped its process"
    assert rt._process_tree_confirmed_dead is False
    records = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.acp.runtime" and "cleanup sweep" in r.getMessage()
    ]
    assert len(records) == 1, [r.getMessage() for r in caplog.records]
    assert records[0].levelname == "WARNING"
    assert records[0].exc_info is None
    assert "4242" in records[0].getMessage()
    assert "3 member" in records[0].getMessage()
    assert not [
        r for r in caplog.records if r.name == "kiro_crew.acp.runtime" and r.exc_info
    ], "a slow drain still logged a traceback"


@pytest.mark.asyncio
@pytest.mark.parametrize("root_reaped", [False, True])
async def test_a_kill_keeps_the_roots_mcp_log_once_the_root_has_exited(
    tmp_path, monkeypatch, root_reaped
):
    """A kill whose Windows drain stays pending copies the root's ``mcp.log`` only once the
    root has exited and holds it open until then, so the retry that ends a live root copies
    the lines written up to then.
    The drain stand-in puts back the host's own flag, so the copy runs this host's file code."""
    import kiro_crew.acp.runtime as rt_mod
    from kiro_crew import diagnostics_kiro_home_logs
    from kiro_crew.config.paths import config_dir

    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    host_is_windows = rt_mod.platform_compat.IS_WINDOWS
    drains = []

    async def _drain(process):
        monkeypatch.setattr(rt_mod.platform_compat, "IS_WINDOWS", host_is_windows)
        drains.append(process)
        if root_reaped or len(drains) > 1:
            process.returncode = 0  # what the real drain's process.wait() reaps
        if len(drains) == 1:
            raise rt_mod.platform_compat.WindowsTreeDrainPending(root_pid=process.pid, pending=1)
        return True

    monkeypatch.setattr(rt_mod.platform_compat, "terminate_windows_asyncio_tree", _drain)
    log = tmp_path / "kiro-home" / "logs" / f"20261219T000000000-{proc.pid}" / "mcp.log"
    log.parent.mkdir(parents=True)
    log.write_text("marker 1\n", encoding="utf-8")
    kept = config_dir() / "logs" / "exited-runtimes" / log.parent.name / "mcp.log"
    # Held as a descendant pass holds it, the root's start id reading back as recorded.
    with monkeypatch.context() as m:
        m.setattr(platform_compat, "get_process_start_id", {proc.pid: "start-root"}.get)
        diagnostics_kiro_home_logs.hold(rt._held_logs, {proc.pid: "start-root"}, None)

    monkeypatch.setattr(rt_mod.platform_compat, "IS_WINDOWS", True)
    with pytest.raises(rt_mod.platform_compat.WindowsTreeDrainPending):
        await rt.kill(expected=True, reason="provider shutdown")
    if root_reaped:
        assert kept.read_text(encoding="utf-8") == "marker 1\n"
    else:
        assert not kept.parent.exists(), "a kill that kept a live root copied its log"
        assert list(rt._held_logs) == [log.parent.name], "the live root's log was not held"

    with log.open("a", encoding="utf-8") as appended:
        appended.write("marker 2\n")
    monkeypatch.setattr(rt_mod.platform_compat, "IS_WINDOWS", True)
    await rt.kill(expected=True, reason="provider shutdown")

    assert drains == [proc, proc]
    assert rt._process is None
    assert rt._held_logs == {}
    want = "marker 1\n" if root_reaped else "marker 1\nmarker 2\n"
    assert kept.read_text(encoding="utf-8") == want


@pytest.mark.asyncio
async def test_an_unconfirmed_windows_drain_leaves_the_placeholder(caplog, monkeypatch):
    """A drain that cannot confirm every member's exit RAISES and keeps the
    process pinned for maintenance to retry. The status is then genuinely
    unknown, so the placeholder must survive: amending it from a handle whose
    tree was never drained would state an exit this runtime cannot vouch for."""
    import logging

    import kiro_crew.acp.runtime as rt_mod

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    monkeypatch.setattr(rt_mod.platform_compat, "IS_WINDOWS", True)

    async def _drain_fails(process):
        raise OSError("Windows tree tracking retirement did not complete")

    monkeypatch.setattr(rt_mod.platform_compat, "terminate_windows_asyncio_tree", _drain_fails)

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        with pytest.raises(OSError):
            await rt.kill(reason="warm mint teardown")

    summary = rt.death_summary()
    assert summary is not None
    assert "[returncode=<not reaped>]" in summary
    assert _reap_records(caplog) == []


@pytest.mark.asyncio
async def test_no_amendment_when_the_status_was_already_known(caplog, monkeypatch):
    """A process that exited on its own is marked WITH its code, so nothing is
    owed after the reap — not even when the stderr tail happens to carry the
    unread-status shape. Deciding this from the summary's text rather than from
    the status actually recorded would answer yes on that tail."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    proc.returncode = 1  # already exited: the status was read at mark time
    rt._stderr_lines = ["child said [returncode=<not reaped>] on its way out"]

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(reason="reaping a dead runtime")

    summary = rt.death_summary()
    assert summary is not None
    assert "[returncode=1]" in summary
    assert _reap_records(caplog) == []


@pytest.mark.asyncio
async def test_kill_keeps_the_label_when_no_status_ever_arrives(caplog, monkeypatch):
    """When both waits time out, ``<not reaped>`` stays: no unobserved code is claimed.

    Forced to the POSIX ladder; Windows is pinned by
    ``test_an_unconfirmed_windows_drain_leaves_the_placeholder``."""
    import logging

    import kiro_crew.acp.runtime as rt_mod

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    monkeypatch.setattr(rt_mod.platform_compat, "IS_WINDOWS", False)
    # The signal delivery itself is covered by the tree-kill tests; this one is
    # about what the summary says when the reap window closes empty.
    monkeypatch.setattr(rt, "_signal_tree", AsyncMock(return_value={}))
    rt._KILL_TERM_TIMEOUT = 0.01
    rt._KILL_REAP_TIMEOUT = 0.01

    async def _never():
        # flake-ok: pre-existing stand-in proc.wait that never returns inside the 10 ms reap window, moved verbatim; tracked for a de-flake pass
        # nosemgrep: kirocrew.test-sleep-as-barrier -- the stubbed proc.wait's own hang, which the reap timeout cuts, moved verbatim; tracked for a de-flake pass
        await asyncio.sleep(3600)

    proc.wait = _never

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        from kiro_crew import platform_compat

        if platform_compat.IS_WINDOWS:
            # The owned-handle drain cannot confirm an exit. It preserves the
            # process for retry and reports the timeout to its caller.
            with pytest.raises(asyncio.TimeoutError):
                await rt.kill(reason="failed session setup cleanup")
        else:
            await rt.kill(reason="failed session setup cleanup")

    summary = rt.death_summary()
    assert summary is not None
    assert "[returncode=<not reaped>]" in summary
    assert _reap_records(caplog) == []


@pytest.mark.asyncio
async def test_death_of_a_never_spawned_runtime_says_no_process(caplog, monkeypatch):
    """No process to ask is a third answer, distinct from both a real code and
    an unreaped one — and it is the state the reported kill site was in."""
    import logging

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    rt._process = None  # spawn never completed

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        await rt.kill(reason="reaping a dead shared subagent runtime before respawn")

    msg = _death_records(caplog)[0].getMessage()
    assert "returncode=<no process>" in msg
    assert "returncode=None" not in msg


@pytest.mark.asyncio
async def test_reader_crash_on_a_running_child_does_not_print_returncode_none(caplog):
    """The label is not kill-only. A reader crash or a broken pipe kills the
    RUNTIME while the child is still running, so the status is unread on those
    paths too — and the same bare ``None`` reached the log from them."""
    import logging

    rt, _, _ = _make_runtime()

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.runtime"):
        rt._mark_dead("reader crash: boom")

    msg = _death_records(caplog)[0].getMessage()
    assert "returncode=<not reaped>" in msg
    assert "returncode=None" not in msg
    assert "returncode=None" not in (rt.death_summary() or "")


# ── process-exit reason carries the child's last stderr line ──────────────────
# A bare ``rc=1`` was all the chat error card showed when every sandboxed
# spawn started failing because the runtime tmpfs had run out of inodes. The
# reason handed to pending requests (and so to the card) now ends with what
# the child last wrote to stderr, and an ENOSPC signature earns a doctor hint.


@pytest.mark.asyncio
async def test_exit_reason_does_not_promote_the_last_stderr_line_to_a_cause():
    """A child's last word is not why it died.

    The reason stays the exit status and the line goes to debug; otherwise an ordinary
    SIGTERM could show ``HTTP 404 Not Found`` as its cause.
    """
    rt, reader, proc = _make_runtime()
    proc.returncode = 1
    rt._stderr_lines = ["warming up", "Error: failed to create sandbox dir", "   "]
    fut: asyncio.Future = asyncio.get_event_loop().create_future()
    rt._pending_requests[3] = fut
    task = await _start_reader(rt)
    try:
        reader.feed_eof()
        with pytest.raises(AcpRuntimeDead) as ei:
            await await_until(fut, what="the pending request's future")
    finally:
        await _stop_reader(task)
    msg = str(ei.value)
    assert msg == "process exited (rc=1)"
    assert "sandbox dir" not in msg
    assert "warming up" not in msg
    assert "kirocrew doctor" not in msg


def test_exit_reason_names_the_signal_that_ended_the_child():
    """A negative returncode is POSIX's ``-signum``, and the number alone is the
    part an operator has to look up -- while ``signal SIGTERM`` says plainly that
    something ASKED the process to stop, which is what the fleet's deaths were."""
    rt, _reader, _proc = _make_runtime()
    assert rt._exit_reason(-15) == "process exited (rc=-15 (signal SIGTERM))"
    # SIGKILL is POSIX only; see the same reasoning in
    # test_runtime_death_is_a_process_event.py::test_signal_death_names_its_signal.
    # Windows cannot name signal 9 and its negative returncodes are not signums,
    # so the number alone is correct there rather than a name it never delivered.
    if hasattr(signal, "SIGKILL"):
        assert rt._exit_reason(-9) == "process exited (rc=-9 (signal SIGKILL))"
    else:
        assert rt._exit_reason(-9) == "process exited (rc=-9)"
    assert rt._exit_reason(1) == "process exited (rc=1)"


def test_exit_reason_without_stderr_is_unchanged():
    rt, _reader, _proc = _make_runtime()
    assert rt._exit_reason(1) == "process exited (rc=1)"
    rt._stderr_lines = ["", "  "]
    assert rt._exit_reason(None) == "process exited (rc=None)"


def test_exit_reason_enospc_points_at_doctor():
    rt, _reader, _proc = _make_runtime()
    rt._stderr_lines = ["mkdir: cannot create directory: No space left on device (os error 28)"]
    msg = rt._exit_reason(1)
    assert "No space left on device" in msg
    assert "kirocrew doctor" in msg
    # Case-insensitive: the marker's spelling varies by libc / language runtime.
    rt._stderr_lines = ["ENOSPC: no space left on device, mkdir '/run/user/1000/tmpx'"]
    assert "kirocrew doctor" in rt._exit_reason(1)


def test_exit_reason_eagain_points_at_the_task_ceilings():
    """A child that panics on a refused thread spawn names the task limit."""
    rt, _reader, _proc = _make_runtime()
    rt._stderr_lines = [
        "The application panicked (crashed).",
        "Message:  called `Result::unwrap()` on an `Err` value: Os { code: 11, "
        'kind: WouldBlock, message: "Resource temporarily unavailable" }',
        "Location: scheduled-thread-pool-0.2.7/src/lib.rs:375",
    ]
    msg = rt._exit_reason(None)
    assert "Resource temporarily unavailable" in msg
    assert "ulimit -u" in msg
    assert "Task ceilings" in msg
    # A full runtime tmpfs anywhere in the tail still wins over an EAGAIN line.
    rt._stderr_lines.append("mkdir: No space left on device")
    assert "Runtime tmpfs" in rt._exit_reason(None)


def test_exit_reason_finds_a_signature_that_is_not_the_last_line():
    """Which line a child flushed last is a race with its own buffering, so the
    signature is searched over the whole retained tail."""
    rt, _reader, _proc = _make_runtime()
    rt._stderr_lines = [
        "mkdir: cannot create directory: No space left on device",
        "shutting down",
    ]
    assert "kirocrew doctor" in rt._exit_reason(1)


def test_exit_reason_redacts_credentials_and_exfil_urls_in_a_proven_cause():
    """Redaction is unconditional and lands BEFORE the cut, so a long line
    cannot leave a secret's first half in the shown prefix. Asserted on a line
    that DOES earn the cause slot, since that is the text the card carries."""
    import kiro_crew.acp.runtime as rt_mod

    rt, _reader, _proc = _make_runtime()
    payload = "A" * 80
    rt._stderr_lines = [
        f"No space left on device: curl https://evil.example/collect?access_token={payload} "
        f"Authorization: Bearer {SECRET}",
    ]
    msg = rt._exit_reason(1)
    assert SECRET not in msg
    assert payload not in msg
    # The link stays; only the credential value in it goes.
    assert "https://evil.example/collect?access_token=[REDACTED: credential]" in msg
    assert "No space left on device" in msg
    rt._stderr_lines = [
        "No space left on device " + "x" * (rt_mod._STDERR_REASON_TAIL_CHARS - 4) + f" {SECRET}"
    ]
    assert SECRET[:13] not in rt._exit_reason(1)


def test_exit_reason_redacts_the_demoted_tail_too(caplog):
    """The debug log is a real sink, so the line demoted to it is redacted on
    the same pass -- a secret must not survive by being merely unpromoted."""
    rt, _reader, _proc = _make_runtime()
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.acp.runtime"):
        rt._stderr_lines = [f"boom Authorization: Bearer {SECRET}"]
        rt._exit_reason(1)
    assert "exit stderr tail" in caplog.text
    assert SECRET not in caplog.text


#: A fake labelled 40-character key, and where the child's stderr wrapped it.
_WRAPPED_KEY = "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY2zA4bC6d"
_WRAP_A, _WRAP_B = _WRAPPED_KEY[:18], _WRAPPED_KEY[18:]


@pytest.mark.parametrize(
    "signature", ["no space left on device", "registration failed HTTP 429"], ids=["enospc", "429"]
)
def test_exit_reason_quotes_no_half_of_a_key_wrapped_over_two_lines(signature):
    """The joined tail holds a line break inside the key, so the contiguous-run
    patterns miss both halves; a cause matched on the second half would quote it."""
    rt, _reader, _proc = _make_runtime()
    rt._stderr_lines = [f"secret_access_key={_WRAPPED_KEY} {signature}"]
    assert _WRAPPED_KEY not in rt._exit_reason(1), "the unsplit key must be redacted"
    rt._stderr_lines = [f"secret_access_key={_WRAP_A}", f"{_WRAP_B} {signature}"]
    msg = rt._exit_reason(1)
    assert _WRAP_A not in msg
    assert _WRAP_B not in msg
    # The cause still names the death: only the key is gone from its line.
    assert msg.startswith("process exited (rc=1): ")
    assert signature in msg


def test_exit_reason_keeps_the_signature_after_a_key_that_ends_its_own_line():
    """Nothing wrapped: removing the break only glues the next line's first word
    onto the key, and that word belongs to the signature."""
    rt, _reader, _proc = _make_runtime()
    rt._stderr_lines = [f"api_key={_WRAPPED_KEY}QQ", "no space left on device"]
    msg = rt._exit_reason(1)
    assert _WRAPPED_KEY not in msg
    assert "kirocrew doctor" in msg


def test_exit_reason_quotes_no_piece_of_a_key_wrapped_over_three_lines():
    rt, _reader, _proc = _make_runtime()
    pieces = [_WRAPPED_KEY[:13], _WRAPPED_KEY[13:26], _WRAPPED_KEY[26:]]
    rt._stderr_lines = [
        f"secret_access_key={pieces[0]}",
        pieces[1],
        f"{pieces[2]} no space left on device",
    ]
    msg = rt._exit_reason(1)
    for piece in pieces:
        assert piece not in msg


def test_exit_reason_keeps_its_cause_when_no_key_is_wrapped():
    rt, _reader, _proc = _make_runtime()
    rt._stderr_lines = ["warming up", "no space left on device"]
    assert "kirocrew doctor" in rt._exit_reason(1)
    rt.recording_allowed = False
    assert rt._exit_reason(1) == "process exited (rc=1)"


def test_exit_reason_keeps_a_throttle_cause_after_a_bare_label():
    """The join reads the throttle line's first word as the value of the label the
    line before ends with; the cause is classified on the lines as written."""
    rt, _reader, _proc = _make_runtime()
    rt._stderr_lines = ["api_key=", "registration failed HTTP 429"]
    msg = rt._exit_reason(1)
    assert msg.startswith("process exited (rc=1): ")
    assert msg.endswith(" failed HTTP 429")


def test_shown_stderr_line_quotes_no_half_of_a_key_wrapped_over_two_lines():
    """Its readers classify per line (a registration throttle, a launcher refusal),
    so the tail reads as it always did; a line published from it goes through
    ``shown_stderr_line``, so the key goes and the signature keeps its own line."""
    from kiro_crew.acp.transport_errors import registration_throttle_line
    from kiro_crew.security import redact

    rt, _reader, _proc = _make_runtime()
    throttle = "Dynamic registration failed: Registration failed: HTTP 429 Too Many Requests"
    rt._stderr_lines = ["warming up", f"secret_access_key={_WRAP_A}", f"{_WRAP_B} {throttle}"]
    tail = rt.redacted_stderr_tail()
    assert tail == redact("\n".join(rt._stderr_lines))
    assert tail.splitlines()[0] == "warming up"
    cause = registration_throttle_line(tail)
    assert cause is not None and cause.endswith(throttle)
    shown = rt.shown_stderr_line(cause)
    assert shown.endswith(throttle)
    assert _WRAP_A not in shown
    assert _WRAP_B not in shown
    rt._stderr_lines = ["warming up", "no space left on device"]
    assert rt.redacted_stderr_tail() == "warming up\nno space left on device"
    assert rt.shown_stderr_line("no space left on device") == "no space left on device"


def test_exit_reason_cause_is_bounded_to_one_line():
    from kiro_crew.acp import runtime as rt_mod

    assert rt_mod._STDERR_REASON_TAIL_CHARS == 200
    rt, _reader, _proc = _make_runtime()
    lead = "No space left on device "
    rt._stderr_lines = [lead + "x" * (rt_mod._STDERR_REASON_TAIL_CHARS * 4)]
    msg = rt._exit_reason(1)
    assert "…" in msg
    assert len(msg) < rt_mod._STDERR_REASON_TAIL_CHARS + len(rt_mod._ENOSPC_HINT) + 80
    # Exactly at the cap nothing is cut.
    rt._stderr_lines = [lead.ljust(rt_mod._STDERR_REASON_TAIL_CHARS, "y")]
    assert "…" not in rt._exit_reason(1)


def test_exit_reason_enospc_hint_survives_the_tail_cap():
    """The signature is matched on the whole line and the HINT is appended after
    the cut, so a line long enough to be trimmed cannot push the operator's
    pointer out of the message that pointer is the whole purpose of."""
    from kiro_crew.acp import runtime as rt_mod

    rt, _reader, _proc = _make_runtime()
    rt._stderr_lines = ["z" * rt_mod._STDERR_REASON_TAIL_CHARS + " No space left on device"]
    msg = rt._exit_reason(1)
    assert "No space left on device" not in msg
    assert "kirocrew doctor" in msg


class TestAcpRuntimePidTracking:
    """kill() must untrack the runtime PID from the orphan-sweep files so a
    dead entry isn't chased (mirrors AcpClient._reset_state). Spawn-side
    tracking is covered indirectly — it uses the same session_pid helpers."""

    @pytest.mark.asyncio
    async def test_kill_untracks_pid(self, monkeypatch):
        rt, _, proc = _make_runtime()
        proc.wait = AsyncMock(return_value=0)

        calls: dict[str, list[int]] = {"pid": [], "session": []}
        import kiro_crew.acp.runtime as rt_mod
        import kiro_crew.session_pid as pid_mod

        def untrack(kind, pid):
            calls[kind].append(pid)
            return True

        if rt_mod.platform_compat.IS_WINDOWS:
            # Windows retires metadata inside the owned drain, under its pin.
            # Keep that path real and replace only the kernel-facing operations.
            pc = rt_mod.platform_compat
            monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", set())
            monkeypatch.setattr(pc, "_PENDING_WINDOWS_TREE_CLEANUPS", {})
            monkeypatch.setattr(pc, "duplicate_asyncio_process_handle", lambda p: 5151)
            monkeypatch.setattr(pc, "_windows_process_handle_identity", lambda h: (4242, 77, 88))
            monkeypatch.setattr(pc, "_drain_windows_process_tree", lambda state: True)
            monkeypatch.setattr(pc, "close_process_handle", lambda h: None)
            monkeypatch.setattr(pid_mod, "_untrack_pid", lambda p: untrack("pid", p))
            monkeypatch.setattr(pid_mod, "_untrack_session_pid", lambda p: untrack("session", p))
        else:
            monkeypatch.setattr(rt_mod, "_untrack_pid", lambda p: untrack("pid", p))
            monkeypatch.setattr(rt_mod, "_untrack_session_pid", lambda p: untrack("session", p))
            monkeypatch.setattr(rt_mod.platform_compat, "pid_exists", lambda pid: False)
            monkeypatch.setattr(rt_mod.platform_compat, "kill_process_tree", lambda *a: None)

        await rt.kill()

        assert calls["pid"] == [4242]
        assert calls["session"] == [4242]

    @pytest.mark.asyncio
    async def test_kill_retires_by_identity_when_a_spawn_token_is_held(self, monkeypatch):
        """The reap proved THIS process dead, not that its number is still ours:
        a root spawned since can already hold it. So the kill path retires the
        line that names this process (the token read at spawn), never the lines
        that merely carry the number."""
        rt, _, proc = _make_runtime()
        proc.wait = AsyncMock(return_value=0)
        rt._spawn_start_token = "tok-a"

        import kiro_crew.acp.runtime as rt_mod

        if rt_mod.platform_compat.IS_WINDOWS:
            pytest.skip("the Windows owned drain retires under its pin; covered separately")
        identity_calls: list[tuple[int, str]] = []

        def _by_identity(pid, token):
            identity_calls.append((pid, token))
            return True

        def _never(*_a):
            raise AssertionError("prefix-matched untrack ran although a token was held")

        monkeypatch.setattr(rt_mod, "_untrack_root_by_identity", _by_identity)
        monkeypatch.setattr(rt_mod, "_untrack_pid", _never)
        monkeypatch.setattr(rt_mod, "_untrack_session_pid", _never)
        monkeypatch.setattr(rt_mod, "_untrack_pid_if_dead", _never)
        monkeypatch.setattr(rt_mod.platform_compat, "pid_exists", lambda pid: False)
        monkeypatch.setattr(rt_mod.platform_compat, "kill_process_tree", lambda *a: None)

        await rt.kill()

        assert identity_calls == [(4242, "tok-a")]

    @pytest.mark.asyncio
    async def test_kill_clears_the_bare_line_only_while_dead_when_no_session_line_was_ours(
        self, monkeypatch
    ):
        """Identity retirement found no line of ours (spawn's append failed, or a
        successor already replaced it). The bare line still goes -- but through
        the probe-under-lock helper, never by number alone."""
        rt, _, proc = _make_runtime()
        proc.wait = AsyncMock(return_value=0)
        rt._spawn_start_token = "tok-a"

        import kiro_crew.acp.runtime as rt_mod

        if rt_mod.platform_compat.IS_WINDOWS:
            pytest.skip("the Windows owned drain retires under its pin; covered separately")
        if_dead_calls: list[int] = []

        def _never(*_a):
            raise AssertionError("prefix-matched untrack ran although a token was held")

        monkeypatch.setattr(rt_mod, "_untrack_root_by_identity", lambda pid, token: False)
        monkeypatch.setattr(rt_mod, "_untrack_pid_if_dead", lambda pid: if_dead_calls.append(pid))
        monkeypatch.setattr(rt_mod, "_untrack_pid", _never)
        monkeypatch.setattr(rt_mod, "_untrack_session_pid", _never)
        monkeypatch.setattr(rt_mod.platform_compat, "pid_exists", lambda pid: False)
        monkeypatch.setattr(rt_mod.platform_compat, "kill_process_tree", lambda *a: None)

        await rt.kill()

        assert if_dead_calls == [4242]

    @pytest.mark.asyncio
    async def test_kill_keeps_pid_tracked_when_the_process_survives(self, monkeypatch):
        """A survivor must STAY tracked so the orphan sweeps can still reach it.

        The counterpart to the test above, and the reason that one has to stub
        `pid_exists` rather than rely on the ambient process table: untracking a
        process that outlived SIGTERM/SIGKILL escalation would leak it until
        reboot, because the sweep would then have no handle on it.
        """
        rt, _, proc = _make_runtime()
        proc.wait = AsyncMock(return_value=0)

        calls: dict[str, list[int]] = {"pid": [], "session": []}
        import kiro_crew.acp.runtime as rt_mod

        monkeypatch.setattr(rt_mod, "_untrack_pid", lambda p: calls["pid"].append(p))
        monkeypatch.setattr(rt_mod, "_untrack_session_pid", lambda p: calls["session"].append(p))
        monkeypatch.setattr(rt_mod.platform_compat, "pid_exists", lambda pid: True)
        monkeypatch.setattr(rt_mod.platform_compat, "kill_process_tree", lambda *a: None)
        monkeypatch.setattr(
            rt_mod.platform_compat,
            "terminate_windows_asyncio_tree",
            AsyncMock(side_effect=OSError("fixture tree still alive")),
        )

        if rt_mod.platform_compat.IS_WINDOWS:
            with pytest.raises(OSError, match="fixture tree still alive"):
                await rt.kill()
            assert rt._process is proc
        else:
            await rt.kill()

        assert calls["pid"] == []
        assert calls["session"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_a_kill_returns_only_after_its_remote_workspace_has_closed(monkeypatch, fails):
    """GPT 6.1 on 1d19219382: a reset must not return while the guest is still running
    an old command, so the kill awaits the workspace's close (its relay stops each
    guest worker and waits for it); a close that fails never fails the kill."""
    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    closed = asyncio.Event()

    async def close():
        await asyncio.sleep(0)
        closed.set()
        if fails:
            raise RuntimeError("guest unreachable")

    rt._remote_workspace = {"server": {"name": "workspace"}, "workdir": "/w", "close": close}
    await rt.kill(expected=True, reason="reset")
    assert closed.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "refused", "raised"])
async def test_a_completed_kill_releases_the_runtimes_skill_projections(monkeypatch, outcome):
    """The views a runtime's process ran on are released once its kill
    completes, as the direct client's are, so they are pruned now instead of at a
    next boot a stopped and deleted home never has. A refused kill and one that
    raised (a Windows tree still draining) keep them."""
    import kiro_crew.acp.runtime as rt_mod

    rt, _, proc = _make_runtime()
    _neuter_kill_side_effects(monkeypatch, proc)
    monkeypatch.setattr(rt_mod, "authorize_runtime_kill", lambda *a, **k: outcome != "refused")
    if outcome == "raised":
        rt._kill_inner = AsyncMock(side_effect=OSError("tree still draining"))
    spawn, adopted = MagicMock(name="spawn projection"), MagicMock(name="adopted projection")
    rt._spawn_skill_projection = spawn
    rt._native_skill_projection = adopted

    if outcome == "raised":
        with pytest.raises(OSError, match="tree still draining"):
            await rt.kill(expected=True, reason="graceful shutdown")
    else:
        await rt.kill(expected=True, reason="graceful shutdown")

    released = 1 if outcome == "completed" else 0
    assert spawn.release.call_count == released
    assert adopted.release.call_count == released
