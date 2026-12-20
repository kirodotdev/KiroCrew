"""Native Windows runtime cleanup, without an agent login or a live gateway.

Python workers stand in for runtime/agent/MCP processes. Kernel tree termination,
creation FILETIME, PID-file IO and provider teardown remain real. These are
process-lifecycle integration tests, not real Kiro CLI or model-turn acceptance.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat as pc
from kiro_crew import session_pid
from kiro_crew.acp import runtime
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.testing.wait import async_wait_until, await_until, wait_until

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="native Windows process trees")


async def _bounded(coro, *, what: str):
    """Await a coroutine the code under test should finish, under the lost-run bound.

    Replacement for ``asyncio.wait_for(coro, <short N>)`` (rule D1): the
    coroutine runs as its own task and ``await_until`` awaits that task for
    half the test's timeout, so a hang fails by name instead of betting on the
    runner's speed. Past the bound the task is cancelled and settled before the
    error propagates, so a teardown that closes the generator or stops the
    reader does not meet a step still running.
    """
    task = asyncio.ensure_future(coro)
    try:
        return await await_until(task, what=what)
    except AssertionError:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise


@pytest.fixture(autouse=True)
def _isolate_pending_windows_tree_cleanup(monkeypatch):
    pending = {}
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", set())
    monkeypatch.setattr(pc, "_PENDING_WINDOWS_TREE_CLEANUPS", pending)
    yield
    # These handles are the only thing that can still reach a retained tree, so
    # closing them is an abandonment unless the tree is gone first. Drain each
    # one and CONFIRM exit before closing, then fail loudly on a survivor: a
    # test-owned process must never outlive the test that created it. Handles
    # are closed and the registry cleared either way, so one stuck tree cannot
    # leak pins into the next test.
    survivors: list[int] = []
    try:
        for state in set(pending.values()) | pc._WINDOWS_TREE_ADMISSIONS:
            handles = tuple(state.handles.values())
            for handle in handles:
                observed = pc._windows_process_handle_identity(handle)
                if observed is not None and observed[2] is None:
                    pc.terminate_process_handle(handle)

            def _still_alive():
                return [
                    observed[0]
                    for observed in (pc._windows_process_handle_identity(h) for h in handles)
                    if observed is not None and observed[2] is None
                ]

            try:
                wait_until(
                    lambda: not _still_alive(),
                    timeout=10,
                )  # flake-ok: 10 s grace for process exit after terminate; cleanup budget before survivor check, not assertion boundary
            except AssertionError:
                pass
            survivors.extend(_still_alive())
            for handle in handles:
                pc.close_process_handle(handle)
            state.handles.clear()
            state.retired = True
    finally:
        pending.clear()
    assert not survivors, f"retained owned processes outlived teardown: {survivors}"


# Every worker has an independent, bounded escape hatch. Cleanup does not rely on
# the production tree-kill function whose regression these tests must catch.
_WORKER = textwrap.dedent("""\
    import json
    import os
    import pathlib
    import subprocess
    import sys
    import time

    directory = pathlib.Path(sys.argv[1])
    depth = int(sys.argv[2])
    child = None
    if depth:
        child = subprocess.Popen(
            [sys.executable, '-I', '-S', '-B', __file__, str(directory), str(depth - 1)],
            cwd=directory,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
        )
    retained = bytearray(1024 * 1024)
    retained[0] = 1
    (directory / f'{depth}.json').write_text(
        json.dumps({'pid': os.getpid(), 'parent': os.getppid()}), encoding='utf-8'
    )
    deadline = time.monotonic() + 60
    while not (directory / 'finish').exists() and time.monotonic() < deadline:
        if depth == 2 and (directory / 'root-exit').exists():
            sys.exit(0)
        time.sleep(0.02)
    if not (directory / 'finish').exists():
        # The escape hatch, not a cleanup: a test that needs the tree reclaimed
        # rejects a member that ended this way (``_assert_reclaimed``).
        (directory / f'{depth}.deadline').write_text('', encoding='utf-8')
    if child is not None:
        child.wait(timeout=10)
    """)


def _identity(pid, token, handle):
    observed = pc._windows_process_handle_identity(handle)
    assert observed is not None, f"cannot read owned process identity: {pid}"
    assert observed[:2] == (pid, int(token)), "owned process identity changed"
    return observed


async def _assert_exited(identities):
    await async_wait_until(
        lambda: not [
            pid for pid, token, handle in identities if _identity(pid, token, handle)[2] is None
        ],
        describe=lambda: f"owned processes still alive: {[pid for pid, token, handle in identities if _identity(pid, token, handle)[2] is None]}",
    )


@asynccontextmanager
async def _owned_tree(directory, *, depth=2, admitted=False):
    directory.mkdir()
    script = directory / "worker.py"
    script.write_text(_WORKER, encoding="utf-8")
    python = getattr(sys, "_base_executable", sys.executable)
    from kiro_crew.sandbox import create_subprocess_limited

    spawn = functools.partial(
        create_subprocess_limited if admitted else asyncio.create_subprocess_exec,
        python,
        "-I",
        "-S",
        "-B",
        str(script),
        str(directory),
        str(depth),
        cwd=directory,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=pc.CREATE_NEW_PROCESS_GROUP | pc._SUBPROCESS_NO_WINDOW,
    )
    process = await pc.create_windows_cleanup_owned_process(spawn) if admitted else await spawn()
    identities = []
    try:
        # Capture the directly spawned object before observing any descendant.
        token = pc.get_process_start_id(process.pid)
        assert token is not None
        handle = pc.open_process_termination_handle(process.pid, token)
        assert handle is not None
        identities.append((process.pid, token, handle))
        parent = process.pid
        for level in range(depth - 1, -1, -1):

            async def _level_file(level=level):
                try:
                    return json.loads((directory / f"{level}.json").read_text(encoding="utf-8"))
                except (FileNotFoundError, json.JSONDecodeError):
                    assert process.returncode is None, "fixture root exited before ready"
                    return None

            row = await async_wait_until(
                _level_file,
                describe=lambda level=level: f"owned process tree did not start (waiting for {level}.json)",
            )
            assert row["parent"] == parent
            child = row["pid"]
            child_token = pc.get_process_start_id(child)
            assert child_token is not None
            child_handle = pc.open_process_termination_handle(child, child_token)
            assert child_handle is not None
            identities.append((child, child_token, child_handle))
            assert int(child_token) > int(identities[-2][1])
            assert pc.get_ppid(child) == parent
            assert all(_identity(*item)[2] is None for item in identities)
            parent = child
        assert all(_identity(*item)[2] is None for item in identities)
        yield SimpleNamespace(process=process, identities=identities, directory=directory)
    finally:
        (directory / "finish").touch()
        try:
            try:
                # A partial startup still owns children we may not have observed.
                # The worker joins its own child on this cooperative exit path. A
                # 10 s grace period gates the force-kill fallback below: the worker
                # exits in milliseconds once finish is written, so this is a
                # generous cleanup deadline, not an assertion boundary.
                _exit_task = asyncio.ensure_future(process.wait())
                try:
                    await await_until(
                        _exit_task,
                        timeout=10,
                        what="worker cooperative exit",
                    )  # flake-ok: cleanup grace period before force-kill; worker exits in ms after finish
                except AssertionError:
                    if not _exit_task.done():
                        _exit_task.cancel()
                        await asyncio.gather(_exit_task, return_exceptions=True)
                    raise
            except AssertionError:
                for pid, token, handle in reversed(identities):
                    if _identity(pid, token, handle)[2] is None:
                        pc.terminate_process_handle(handle)
                if process.returncode is None:
                    process.kill()
                await _bounded(process.wait(), what="the worker process to exit after kill")
            await _assert_exited(identities)
        finally:
            for _, _, handle in identities:
                pc.close_process_handle(handle)


def _attach_runtime(tree, home):
    rt = runtime.AcpRuntime(work_dir=home, expect_mcp_reports=False)
    rt._process = tree.process
    rt._pid, rt._start_time, _ = tree.identities[0]
    rt._initialized = True
    return rt


def _persistent_handle():
    # ``AcpSessionProvider.shutdown`` reads ``handle.memory_mode`` before it
    # kills an owned runtime; a persistent handle takes the direct
    # ``runtime.kill`` path these tests exercise, so a missing attribute cannot
    # be swallowed by shutdown's best-effort guard and read as a reclaim failure.
    return SimpleNamespace(memory_mode="persistent")


def _register(pid):
    session_pid._track_pid(pid)
    session_pid._track_session_pid(pid)
    session_pid.register_protected_pid(pid)


def _ledger_lines(home, name):
    path = home / name
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _assert_reclaimed(directory):
    """No member of the tree ended through its own 60 s escape hatch."""
    hatched = sorted(path.name for path in directory.glob("*.deadline"))
    assert not hatched, f"members exited on their own deadline, not by cleanup: {hatched}"


async def _finish_left_pending(root_pid):
    """Finish, as the gateway's cleanup tick does, a tree its owner's pass left pending.

    An owner's teardown runs ONE bounded drain pass. On a loaded shard that pass
    can end before every member is confirmed: out of its budget
    (``WindowsTreeDrainPending``), or on a member caught mid-exit whose identity
    cannot be read yet. The product then keeps the exact pins for the cleanup
    sweep rather than dropping them, and the members it has not signalled yet
    keep running until that sweep. So the owner call must leave the tree either
    retired or pending under its root's pin, never neither, and the sweep the
    cleanup loop runs (``session_pid.cleanup_orphaned_session_roots``) finishes
    it. Without this the test waits out the workers' own 60 s escape hatch and
    then fails on the root's PID record.
    """
    pending = list(pc._PENDING_WINDOWS_TREE_CLEANUPS.values())
    if not pending:
        return
    pinned = [root_pid in state.handles for state in pending]
    lost = "the owner's drain neither retired the tree nor kept its root pinned for the sweep"
    assert pinned == [True], lost

    def _swept():
        session_pid.cleanup_orphaned_session_roots()
        return not pc._PENDING_WINDOWS_TREE_CLEANUPS

    await async_wait_until(
        _swept,
        off_loop=True,
        describe=lambda: (
            "trees still pending cleanup: "
            f"{sorted(state.root_pid for state in pc._PENDING_WINDOWS_TREE_CLEANUPS.values())}"
        ),
    )


@pytest.mark.asyncio
async def test_repeated_windows_provider_shutdown_reclaims_entire_tree(tmp_path, monkeypatch):
    """Three owner lifetimes drain all generations, not just the root PID."""
    monkeypatch.setattr(session_pid, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(session_pid, "_PROTECTED_PIDS", set())
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(runtime, "subprocess_executor", lambda: executor)
        async with _owned_tree(tmp_path / "unrelated", depth=0) as unrelated:
            for cycle in range(3):
                async with _owned_tree(tmp_path / f"cycle-{cycle}") as tree:
                    rt = _attach_runtime(tree, tmp_path)
                    provider = AcpSessionProvider(_persistent_handle(), rt, owns_runtime=True)
                    await asyncio.to_thread(_register, rt.pid)
                    assert _ledger_lines(tmp_path, "kiro_pids.txt") == [str(rt.pid)]
                    assert _ledger_lines(tmp_path, "kiro_session_pids.txt") == [
                        f"{os.getpid()}:{rt.pid}:{rt._start_time}"
                    ]
                    assert all(pc.proc_rss_bytes_for_pid(pid) > 0 for pid, _, _ in tree.identities)

                    await _bounded(provider.shutdown(), what="provider shutdown")
                    await _assert_exited(tree.identities)
                    assert rt._dead and rt._process is None
                    assert rt.pid not in session_pid._PROTECTED_PIDS
                    assert _ledger_lines(tmp_path, "kiro_pids.txt") == []
                    assert _ledger_lines(tmp_path, "kiro_session_pids.txt") == []
                    assert _identity(*unrelated.identities[0])[2] is None
                    await _bounded(provider.shutdown(), what="second provider shutdown (no-op)")
                    assert _identity(*unrelated.identities[0])[2] is None


@pytest.mark.asyncio
async def test_windows_sync_provider_fallback_reclaims_grandchildren(tmp_path):
    async with _owned_tree(tmp_path / "unrelated", depth=0) as unrelated:
        async with _owned_tree(tmp_path / "runtime") as tree:
            pid, start, _ = tree.identities[0]
            provider = SimpleNamespace(_client=SimpleNamespace(_pid=pid, _start_time=start))
            await _bounded(
                asyncio.to_thread(session_pid._sync_kill_provider, provider),
                what="sync provider kill",
            )
            await _assert_exited(tree.identities)
            assert _identity(*unrelated.identities[0])[2] is None


@pytest.mark.asyncio
async def test_windows_failed_tree_kill_keeps_live_pid_records(tmp_path, monkeypatch):
    """A returning kill helper does not prove that the native process exited."""
    monkeypatch.setattr(session_pid, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(session_pid, "_PROTECTED_PIDS", set())
    clock = [0.0]
    monkeypatch.setattr(
        pc,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda _: clock.__setitem__(0, clock[0] + 10.0),
        ),
    )
    calls = []
    monkeypatch.setattr(pc, "terminate_process_handle", lambda handle: calls.append(handle))
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(runtime, "subprocess_executor", lambda: executor)
        async with _owned_tree(tmp_path / "runtime") as tree:
            rt = _attach_runtime(tree, tmp_path)
            await asyncio.to_thread(_register, rt.pid)
            before = [
                _ledger_lines(tmp_path, name) for name in ("kiro_pids.txt", "kiro_session_pids.txt")
            ]

            with pytest.raises(OSError, match="did not drain"):
                await _bounded(rt.kill(expected=True), what="rt.kill")

            assert calls
            assert rt._process is tree.process
            assert all(_identity(*item)[2] is None for item in tree.identities)
            assert [
                _ledger_lines(tmp_path, name) for name in ("kiro_pids.txt", "kiro_session_pids.txt")
            ] == before


@pytest.mark.asyncio
@pytest.mark.parametrize("identity_state", ["mismatch", "unreadable"])
async def test_windows_sync_cleanup_preserves_unverified_tree(
    tmp_path, monkeypatch, identity_state
):
    async with _owned_tree(tmp_path / "runtime") as tree:
        pid, start, _ = tree.identities[0]
        recorded = str(int(start) + 1) if identity_state == "mismatch" else start
        provider = SimpleNamespace(_client=SimpleNamespace(_pid=pid, _start_time=recorded))
        if identity_state == "unreadable":
            monkeypatch.setattr(pc, "get_process_start_id", lambda _: None)

        await _bounded(
            asyncio.to_thread(session_pid._sync_kill_provider, provider), what="sync provider kill"
        )

        assert all(_identity(*item)[2] is None for item in tree.identities)


@pytest.mark.asyncio
async def test_windows_owner_shutdown_reclaims_children_after_root_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(session_pid, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(session_pid, "_PROTECTED_PIDS", set())
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(runtime, "subprocess_executor", lambda: executor)
        async with _owned_tree(tmp_path / "runtime") as tree:
            rt = _attach_runtime(tree, tmp_path)
            provider = AcpSessionProvider(_persistent_handle(), rt, owns_runtime=True)
            await asyncio.to_thread(_register, rt.pid)
            (tree.directory / "root-exit").touch()
            assert await _bounded(tree.process.wait(), what="root process exit") == 0
            assert _identity(*tree.identities[0])[2] is not None
            assert all(_identity(*item)[2] is None for item in tree.identities[1:])

            await _bounded(provider.shutdown(), what="provider shutdown after root exit")
            await _finish_left_pending(rt.pid)

            await _assert_exited(tree.identities)
            _assert_reclaimed(tree.directory)
            assert _ledger_lines(tmp_path, "kiro_pids.txt") == []
            assert _ledger_lines(tmp_path, "kiro_session_pids.txt") == []


@pytest.mark.asyncio
async def test_windows_direct_client_shutdown_reclaims_children_after_root_exit(
    tmp_path, monkeypatch
):
    from kiro_crew.acp.client import AcpClient

    monkeypatch.setattr(session_pid, "config_dir", lambda: tmp_path)
    async with _owned_tree(tmp_path / "client") as tree:
        client = AcpClient(work_dir=tmp_path)
        client._process = tree.process
        client._pid, client._start_time, _ = tree.identities[0]
        await asyncio.to_thread(_register, client._pid)
        (tree.directory / "root-exit").touch()
        assert await _bounded(tree.process.wait(), what="root process exit") == 0
        assert all(_identity(*item)[2] is None for item in tree.identities[1:])

        await _bounded(client.shutdown(), what="client shutdown after root exit")

        await _assert_exited(tree.identities)
        assert client._process is None
        assert _ledger_lines(tmp_path, "kiro_pids.txt") == []
        assert _ledger_lines(tmp_path, "kiro_session_pids.txt") == []


@pytest.mark.asyncio
async def test_windows_failed_owner_drain_recovers_after_owner_drop(tmp_path, monkeypatch):
    """The maintenance tick finishes a refused exact tree after its owners vanish."""

    monkeypatch.setattr(session_pid, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(session_pid, "_PROTECTED_PIDS", set())
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(runtime, "subprocess_executor", lambda: executor)
        async with _owned_tree(tmp_path / "unrelated", depth=0) as unrelated:
            async with _owned_tree(tmp_path / "runtime") as tree:
                rt = _attach_runtime(tree, tmp_path)
                provider = AcpSessionProvider(_persistent_handle(), rt, owns_runtime=True)
                await asyncio.to_thread(_register, rt.pid)

                discover = pc.descendant_termination_handles
                close_handle = pc.close_process_handle
                closed_identities = {}
                calls = [0]
                refused = [True]

                def close_with_identity_receipt(handle):
                    identity = pc._windows_process_handle_identity(handle)
                    if identity is not None:
                        closed_identities[identity[0]] = identity
                    close_handle(handle)

                def transient_discovery_failure(pid, retained, root_handle):
                    calls[0] += 1
                    if refused[0] and calls[0] == 2:
                        raise OSError("temporary native discovery refusal")
                    return discover(pid, retained, root_handle)

                monkeypatch.setattr(pc, "close_process_handle", close_with_identity_receipt)
                monkeypatch.setattr(
                    pc, "descendant_termination_handles", transient_discovery_failure
                )
                await _bounded(provider.shutdown(), what="provider shutdown")

                assert len(pc._PENDING_WINDOWS_TREE_CLEANUPS) == 1
                pending = next(iter(pc._PENDING_WINDOWS_TREE_CLEANUPS.values()))
                pending_pids = set(pending.handles)
                assert {pid for pid, _, _ in tree.identities} <= pending_pids
                # The refused pass signalled the root before discovery failed on
                # its child. TerminateProcess only starts the exit, so the root is
                # read as exited once its object is signalled, not on the next line.
                await _assert_exited(tree.identities[:1])
                assert all(_identity(*item)[2] is None for item in tree.identities[1:])
                assert all(
                    getattr(pending, slot) is not provider and getattr(pending, slot) is not rt
                    for slot in pending.__slots__
                ), "pending state retained the provider/runtime graph"

                del provider
                del rt
                refused[0] = False
                assert await asyncio.to_thread(session_pid.cleanup_orphaned_session_roots) == 1
                assert pending_pids <= set(closed_identities)
                assert all(closed_identities[pid][2] is not None for pid in pending_pids)
                await _assert_exited(tree.identities)
                assert pc._PENDING_WINDOWS_TREE_CLEANUPS == {}
                assert _ledger_lines(tmp_path, "kiro_pids.txt") == []
                assert _ledger_lines(tmp_path, "kiro_session_pids.txt") == []
                assert tree.identities[0][0] not in session_pid._PROTECTED_PIDS
                assert _identity(*unrelated.identities[0])[2] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("direct_client", [False, True])
async def test_native_admission_and_owner_shutdown_refund_after_verified_drain(
    tmp_path, monkeypatch, direct_client
):
    from kiro_crew.acp.client import AcpClient

    monkeypatch.setattr(session_pid, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(session_pid, "_PROTECTED_PIDS", set())
    async with _owned_tree(tmp_path / "unrelated", depth=0) as unrelated:
        async with _owned_tree(tmp_path / "admitted", admitted=True) as tree:
            assert len(pc._WINDOWS_TREE_ADMISSIONS) == 1
            assert pc._PENDING_WINDOWS_TREE_CLEANUPS == {}
            if direct_client:
                owner = AcpClient(work_dir=tmp_path)
                owner._process = tree.process
                owner._pid, owner._start_time, _ = tree.identities[0]
            else:
                owner = _attach_runtime(tree, tmp_path)
            await asyncio.to_thread(_register, tree.process.pid)
            if direct_client:
                await _bounded(owner.shutdown(), what="owner shutdown")
            else:
                await _bounded(owner.kill(expected=True), what="owner kill")
            # Product cleanup must finish BEFORE the independent fixture finalizer.
            await _assert_exited(tree.identities)
            assert not pc._WINDOWS_TREE_ADMISSIONS
            assert not pc._PENDING_WINDOWS_TREE_CLEANUPS
            assert _ledger_lines(tmp_path, "kiro_pids.txt") == []
            assert _ledger_lines(tmp_path, "kiro_session_pids.txt") == []
            assert _identity(*unrelated.identities[0])[2] is None


@pytest.fixture
def creation_kernel(monkeypatch, event_loop):
    """Keep CPython Popen/transport code; replace only native process/pipe APIs."""
    import subprocess
    from asyncio import windows_utils

    alive = [False]
    closed = []
    kills = []
    created = []
    mode = ["registration"]
    popen_refs = []

    class Handle(int):
        closed = False

        def Close(self):
            if not self.closed:
                self.closed = True
                closed.append(int(self))

        __del__ = Close

    class Popen(windows_utils.Popen):
        def __init__(self, *args, **kwargs):
            popen_refs.append(__import__("weakref").ref(self))
            super().__init__(*args, **kwargs)

        def _get_handles(self, *args):
            return (-1,) * 6

        def _close_pipe_fds(self, *args):
            self._closed_child_pipe_fds = True
            if mode[0] == "pipe_fds":
                raise OSError("fixture pipe-fd close failed")

        def _internal_poll(self, *args, **kwargs):
            return None if alive[0] else 1

        def kill(self):
            kills.append(True)
            raise PermissionError("fixture termination denied")

    def create(*args):
        if mode[0] == "pre_create":
            raise OSError("fixture creation failed")
        alive[0] = True
        created.append(True)
        return 987654, 987655, 123456, 123457

    def registration(handle):
        assert handle == 987654
        if mode[0] == "registration":
            raise OSError("fixture proactor registration failed")
        return asyncio.get_running_loop().create_future()

    monkeypatch.setattr(windows_utils, "Popen", Popen)
    monkeypatch.setattr(subprocess, "Handle", Handle)
    monkeypatch.setattr(subprocess._winapi, "CreateProcess", create)
    monkeypatch.setattr(subprocess._winapi, "CloseHandle", lambda h: closed.append(h))
    monkeypatch.setattr(event_loop._proactor, "wait_for_handle", registration)
    monkeypatch.setattr(
        pc, "close_process_handle", lambda h: pytest.fail("borrowed pin explicitly closed")
    )
    monkeypatch.setattr(
        pc, "_windows_process_handle_identity", lambda h: (123456, 10, None if alive[0] else 20)
    )
    monkeypatch.setattr(pc, "descendant_termination_handles", lambda *args: {})
    monkeypatch.setattr(pc, "terminate_process_handle", lambda h: alive.__setitem__(0, False))
    return SimpleNamespace(**locals())


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["registration", "pipe_fds", "pipe_setup"])
async def test_creation_failure_before_process_return_keeps_cleanup_ownership(
    monkeypatch, creation_kernel, failure
):
    """Actual factory/CPython transport; a denied kill cannot certify absence."""
    from asyncio import base_subprocess

    from kiro_crew import sandbox

    k = creation_kernel
    k.mode[0] = failure
    if failure == "pipe_setup":

        async def fail_pipes(self, waiter):
            waiter.set_exception(OSError("fixture async pipe setup failed"))

        monkeypatch.setattr(base_subprocess.BaseSubprocessTransport, "_connect_pipes", fail_pipes)

    async def factory(**kwargs):
        return await sandbox.create_subprocess_limited(
            "never-executed",
            stdin=None,
            stdout=None,
            stderr=None,
            creationflags=pc.CREATE_SUSPENDED,
            **kwargs,
        )

    with pytest.raises(OSError, match="fixture"):
        await pc.create_windows_cleanup_owned_process(factory)
    assert k.alive == [True]
    assert k.kills == ([] if failure == "pipe_fds" else [True])
    assert len(pc._WINDOWS_TREE_ADMISSIONS) == 1, "a surviving child lost its reservation"
    state = next(iter(pc._WINDOWS_TREE_ADMISSIONS))
    assert state.handles == {123456: 987654}, "the original cleanup pin was lost"
    assert 987654 not in k.closed
    await asyncio.sleep(0)  # settle shield callbacks holding the failed task
    __import__("gc").collect()
    assert all(ref() is None for ref in k.popen_refs), "cleanup retained the Popen/transport graph"
    assert 987654 not in k.closed
    assert pc.retry_pending_windows_process_trees() == (123456,)
    assert k.alive == [False]
    assert not pc._WINDOWS_TREE_ADMISSIONS
    __import__("gc").collect()
    assert k.closed.count(987654) == 1


@pytest.mark.asyncio
async def test_precreation_failure_refunds_captured_factory(creation_kernel):
    from kiro_crew import sandbox

    creation_kernel.mode[0] = "pre_create"

    async def factory(**kwargs):
        return await sandbox.create_subprocess_limited(
            "never-executed", stdin=None, stdout=None, stderr=None, **kwargs
        )

    with pytest.raises(OSError, match="creation failed"):
        await pc.create_windows_cleanup_owned_process(factory)
    assert creation_kernel.alive == [False]
    assert creation_kernel.created == []
    assert not pc._WINDOWS_TREE_ADMISSIONS
    assert not pc._PENDING_WINDOWS_TREE_CLEANUPS


@pytest.mark.asyncio
async def test_repeated_cancel_during_pipe_setup_keeps_creation_pin(monkeypatch, creation_kernel):
    from asyncio import base_subprocess

    from kiro_crew import sandbox

    entered, release = asyncio.Event(), asyncio.Event()
    creation_kernel.mode[0] = "pipe_setup"

    async def fail_pipes(self, waiter):
        entered.set()
        await release.wait()
        waiter.set_exception(OSError("fixture pipe setup failed"))

    monkeypatch.setattr(base_subprocess.BaseSubprocessTransport, "_connect_pipes", fail_pipes)

    async def factory(**kwargs):
        return await sandbox.create_subprocess_limited(
            "never-executed", stdin=None, stdout=None, stderr=None, **kwargs
        )

    task = asyncio.create_task(pc.create_windows_cleanup_owned_process(factory))
    try:
        await await_until(entered)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert len(pc._WINDOWS_TREE_ADMISSIONS) == 1
        assert 987654 not in creation_kernel.closed
        release.set()
        with pytest.raises(PermissionError, match="termination denied"):
            await await_until(task)
        assert len(pc._PENDING_WINDOWS_TREE_CLEANUPS) == 1
        assert creation_kernel.alive == [True]
    finally:
        release.set()
        await _bounded(asyncio.gather(task, return_exceptions=True), what="task cleanup")
    await asyncio.sleep(0)
    assert pc.retry_pending_windows_process_trees() == (123456,)
    assert not pc._WINDOWS_TREE_ADMISSIONS


@pytest.mark.asyncio
async def test_owned_factory_does_not_intercept_untracked_native_spawns(tmp_path):
    import subprocess
    from asyncio import windows_utils

    loop = asyncio.get_running_loop()
    originals = (
        asyncio.create_subprocess_exec,
        windows_utils.Popen,
        subprocess.Popen,
        loop._make_subprocess_transport.__func__,
    )
    async with _owned_tree(tmp_path / "untracked", depth=0) as other:
        async with _owned_tree(tmp_path / "tracked", admitted=True) as tracked:
            assert not hasattr(other.process, "_windows_cleanup_state")
            assert len(pc._WINDOWS_TREE_ADMISSIONS) == 1
            assert originals == (
                asyncio.create_subprocess_exec,
                windows_utils.Popen,
                subprocess.Popen,
                loop._make_subprocess_transport.__func__,
            )
            await _bounded(
                pc.terminate_windows_asyncio_tree(tracked.process), what="tree termination"
            )
            await _assert_exited(tracked.identities)
            assert _identity(*other.identities[0])[2] is None
            assert not pc._WINDOWS_TREE_ADMISSIONS


@pytest.mark.asyncio
@pytest.mark.parametrize("console_host_outlives_child", [False, True])
async def test_a_child_exiting_259_reads_as_exited_and_its_drain_finishes(
    tmp_path, console_host_outlives_child
):
    """259 is both the value STILL_ACTIVE reserves and an ordinary exit code.

    An exit status alone cannot tell the two apart, so a child that picks 259
    reads back as running for as long as its handle is held: the drain signals it
    once, never reaches a terminal scan, raises at its deadline, and leaves the
    reservation charged until the gateway restarts.

    The drain's members are the child AND whatever discovery reaches from it. A
    ``CREATE_NO_WINDOW`` child owns a ``conhost.exe`` that Toolhelp lists as its
    child, and on a loaded host that console host is still alive when the drain
    scans, so it is a genuine member the drain must also finish. The ``True``
    case holds it alive deterministically: a helper attached to the child's
    console keeps the console host running after the child exits.

    ``AttachConsole`` refuses a target that has not finished starting with
    ``ERROR_INVALID_HANDLE`` (6), which the helper reports as ``0 6``, and
    ``create_subprocess_exec`` returns as soon as the process object exists. So
    the child announces itself from its own code, which runs only after its
    console connection is made, and the helper starts on that announcement.
    """

    python = getattr(sys, "_base_executable", sys.executable)
    go, attached, release = tmp_path / "go", tmp_path / "attached", tmp_path / "release"
    ready = tmp_path / "ready"

    async def wait_for_file(path, writer=None):
        """Return the file's text once a read of it succeeds.

        A file the helper has just renamed into place can still be held open by
        that rename or by a scanner, and Windows refuses the open with a sharing
        violation (``PermissionError``), so the read itself is the readiness
        signal and that refusal means "not yet".
        """

        def _read():
            if path.exists():
                return path.read_text(encoding="utf-8")
            if writer is not None and writer.returncode is not None:
                raise AssertionError(
                    f"fixture exited with {writer.returncode} before writing {path.name}"
                )
            return None

        return await async_wait_until(
            _read,
            describe=lambda: f"fixture never wrote {path.name}",
            ignoring=(PermissionError,),
            off_loop=True,
        )

    # The child writes `ready` once it runs. The file's existence is the whole
    # signal and nothing reads its content, so a plain write needs no
    # stage-and-replace.
    process = await asyncio.create_subprocess_exec(
        python,
        "-I",
        "-S",
        "-B",
        "-c",
        "import pathlib, sys, time\n"
        "go = pathlib.Path(sys.argv[1])\n"
        "pathlib.Path(sys.argv[2]).write_text('1', encoding='utf-8')\n"
        "deadline = time.monotonic() + 30\n"
        "while not go.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.01)\n"
        "raise SystemExit(259)",
        str(go),
        str(ready),
        cwd=tmp_path,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=pc.CREATE_NEW_PROCESS_GROUP | pc._SUBPROCESS_NO_WINDOW,
    )
    token = pc.get_process_start_id(process.pid)
    assert token is not None
    handle = pc.open_process_termination_handle(process.pid, token)
    assert handle is not None
    helper = None
    state = None
    try:
        if console_host_outlives_child:
            await wait_for_file(ready, process)
            helper = await asyncio.create_subprocess_exec(
                python,
                "-I",
                "-S",
                "-B",
                "-c",
                "import ctypes, os, pathlib, sys, time\n"
                "kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)\n"
                "attached = kernel32.AttachConsole(int(sys.argv[1]))\n"
                "error = 0 if attached else ctypes.get_last_error()\n"
                "staged = pathlib.Path(sys.argv[2] + '.tmp')\n"
                "staged.write_text(f'{attached} {error}', encoding='utf-8')\n"
                "os.replace(staged, sys.argv[2])\n"
                "release = pathlib.Path(sys.argv[3])\n"
                "deadline = time.monotonic() + 30\n"
                "while not release.exists() and time.monotonic() < deadline:\n"
                "    time.sleep(0.01)\n",
                str(process.pid),
                str(attached),
                str(release),
                cwd=tmp_path,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=pc.CREATE_NEW_PROCESS_GROUP | 0x00000008,  # DETACHED_PROCESS
            )
            outcome = await wait_for_file(attached, helper)
            assert outcome == "1 0", f"helper did not attach (result, error: {outcome})"
        go.touch()
        assert (
            await _bounded(process.wait(), what="process exit with 259") == 259
        ), "fixture chose another status"

        # The kernel publishes the exit FILETIME just after the status, so read
        # within a bound rather than demanding the first observation carry it.
        def _exit_filetime_published():
            obs = pc._windows_process_handle_identity(handle)
            assert obs is not None and obs[0] == process.pid
            return obs if obs[2] is not None else None

        observed = await async_wait_until(
            _exit_filetime_published,
            describe=lambda: "an exit status of 259 reads back as running",
        )

        # The harm at the seam that suffers it: this member must reach a terminal
        # scan, so the drain returns instead of raising with capacity held.
        state = pc._PendingWindowsTreeCleanup(handle, observed)
        drained = await asyncio.get_running_loop().run_in_executor(
            None, pc._drain_windows_process_tree, state
        )
        assert drained is True
        assert process.pid in state.terminally_scanned
        assert state.terminally_scanned == set(state.handles)
        console_hosts = set(state.handles) - {process.pid}
        if console_host_outlives_child:
            assert console_hosts, "the held console host was not a drain member"
    finally:
        release.touch()
        go.touch()
        if helper is not None:
            await _bounded(helper.wait(), what="console-host helper to exit")
        for member in () if state is None else state.handles.values():
            if member != handle:
                pc.close_process_handle(member)
        pc.close_process_handle(handle)


class _Kernel32Fn:
    """One kernel32 export whose call can run a forced interleaving around it."""

    def __init__(self, real, hook=None):
        self.real, self.hook = real, hook
        self.argtypes, self.restype = None, None

    def __call__(self, *args):
        self.real.argtypes, self.real.restype = self.argtypes, self.restype
        return self.real(*args) if self.hook is None else self.hook(self.real, *args)


class _Kernel32WithHooks:
    def __init__(self, hooks):
        self._real = __import__("ctypes").WinDLL("kernel32", use_last_error=True)
        self._hooks = hooks
        self._fns = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._fns:
            self._fns[name] = _Kernel32Fn(getattr(self._real, name), self._hooks.get(name))
        return self._fns[name]


def _hook_terminate_process_handle(monkeypatch, hooks):
    """Route ONLY ``terminate_process_handle``'s kernel32 through *hooks*.

    Identity reads and Toolhelp snapshots keep the real bindings, so a drain
    under test meets the interleaving exactly at the call that suffers it.
    """
    import ctypes

    facade = SimpleNamespace(**vars(ctypes))
    facade.WinDLL = lambda name, **kw: (
        _Kernel32WithHooks(hooks) if name == "kernel32" else ctypes.WinDLL(name, **kw)
    )
    original = pc.terminate_process_handle

    def terminate(handle):
        monkeypatch.setattr(pc, "ctypes", facade)
        try:
            return original(handle)
        finally:
            monkeypatch.setattr(pc, "ctypes", ctypes)

    monkeypatch.setattr(pc, "terminate_process_handle", terminate)
    return original


def _spawn_sleeper(tmp_path):
    import subprocess

    python = getattr(sys, "_base_executable", sys.executable)
    child = subprocess.Popen(
        [python, "-I", "-S", "-B", "-c", "import time; time.sleep(60)"],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=pc.CREATE_NEW_PROCESS_GROUP | pc._SUBPROCESS_NO_WINDOW,
    )
    token = pc.get_process_start_id(child.pid)
    assert token is not None
    handle = pc.open_process_termination_handle(child.pid, token)
    assert handle is not None
    return child, handle


def test_a_member_exiting_inside_the_terminate_window_reads_as_exited(tmp_path, monkeypatch):
    """A drain member that exits between the liveness read and TerminateProcess.

    The kernel refuses a terminate aimed at an exited process with
    ERROR_ACCESS_DENIED. A console host leaving after its client is killed exits
    on its own inside that window, so the drain must read the refusal as the
    exit it is, finish, and not raise with the reservation charged.
    """

    child, handle = _spawn_sleeper(tmp_path)
    state = None
    fired = []

    def exits_after_the_read(real, process_handle, exit_code):
        result = real(process_handle, exit_code)
        if not fired and process_handle.value == handle and exit_code._obj.value == 259:
            fired.append(True)
            # Ends the process for real and waits for its signal, so the stale
            # "still active" answer reaches the caller exactly as on the shard.
            kernel32 = __import__("ctypes").WinDLL("kernel32", use_last_error=True)
            assert kernel32.TerminateProcess(process_handle, 7)
            assert kernel32.WaitForSingleObject(process_handle, 10_000) == 0
        return result

    try:
        _hook_terminate_process_handle(monkeypatch, {"GetExitCodeProcess": exits_after_the_read})
        identity = pc._windows_process_handle_identity(handle)
        assert identity is not None and identity[2] is None
        state = pc._PendingWindowsTreeCleanup(handle, identity)

        assert pc._drain_windows_process_tree(state) is True
        assert fired, "the forced interleaving never ran"
        assert child.wait(timeout=10) == 7
        assert state.terminally_scanned == set(state.handles)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)
        for member in () if state is None else state.handles.values():
            if member != handle:
                pc.close_process_handle(member)
        pc.close_process_handle(handle)


def test_a_terminate_refused_on_a_live_process_still_raises(tmp_path, monkeypatch):
    """A refusal neither the re-read exit code nor the bounded wait settles is an error.

    The sleeper is live: its exit code reads STILL_ACTIVE and its object never signals.
    """

    import ctypes

    child, handle = _spawn_sleeper(tmp_path)

    def refused(real, process_handle, code):
        ctypes.set_last_error(5)
        return 0

    try:
        original = _hook_terminate_process_handle(monkeypatch, {"TerminateProcess": refused})
        with pytest.raises(OSError, match="TerminateProcess failed") as raised:
            pc.terminate_process_handle(handle)
        assert raised.value.errno == 5
        assert child.poll() is None
        monkeypatch.setattr(pc, "terminate_process_handle", original)
        assert pc.terminate_process_handle(handle) is True
        assert child.wait(timeout=10) == 1
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)
        pc.close_process_handle(handle)


#: Lost-run ceiling for a terminated sleeper's exit, not a race to tune. The kernel
#: tears a single-threaded sleeper down in milliseconds once it is terminated, so this
#: sits orders of magnitude above that even on a starved shard, and far under the
#: suite's 120 s ``--timeout``: a wedged exit fails at its own line, quoting this
#: bound, instead of killing the xdist worker.
_SLEEPER_EXIT_LOST_RUN_SECS = 10.0


def test_a_member_refused_before_its_object_signals_reads_as_exited(tmp_path, monkeypatch):
    """The refusal lands while the exiting member's object is still unsignalled.

    An exit publishes the exit code, runs the process down and only then signals
    the object, and the kernel refuses a terminate from the rundown on. So the
    drain must read the refusal as an exit from the exit code alone: every wait
    inside the terminate here answers WAIT_TIMEOUT, as it would before the signal.
    """

    child, handle = _spawn_sleeper(tmp_path)
    state = None
    fired = []
    waits = []

    def exits_after_the_read(real, process_handle, exit_code):
        result = real(process_handle, exit_code)
        if not fired and process_handle.value == handle and exit_code._obj.value == 259:
            fired.append(True)
            # Ends the process for real, so the terminate that follows is refused
            # by the kernel itself and the re-read returns the real exit code.
            kernel32 = __import__("ctypes").WinDLL("kernel32", use_last_error=True)
            assert kernel32.TerminateProcess(process_handle, 7)
            ceiling_ms = int(_SLEEPER_EXIT_LOST_RUN_SECS * 1000)
            assert (
                kernel32.WaitForSingleObject(process_handle, ceiling_ms) == 0
            ), f"the terminated sleeper did not signal within {_SLEEPER_EXIT_LOST_RUN_SECS}s"
        return result

    def not_signalled_yet(real, process_handle, millis):
        if process_handle.value != handle:
            return real(process_handle, millis)
        waits.append(millis)
        return 0x102  # WAIT_TIMEOUT

    try:
        _hook_terminate_process_handle(
            monkeypatch,
            {"GetExitCodeProcess": exits_after_the_read, "WaitForSingleObject": not_signalled_yet},
        )
        identity = pc._windows_process_handle_identity(handle)
        assert identity is not None and identity[2] is None
        state = pc._PendingWindowsTreeCleanup(handle, identity)

        assert pc._drain_windows_process_tree(state) is True
        assert fired, "the forced interleaving never ran"
        assert waits == [], "a published exit code must settle the refusal without a wait"
        assert child.wait(timeout=_SLEEPER_EXIT_LOST_RUN_SECS) == 7
        assert state.terminally_scanned == set(state.handles)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=_SLEEPER_EXIT_LOST_RUN_SECS)
        for member in () if state is None else state.handles.values():
            if member != handle:
                pc.close_process_handle(member)
        pc.close_process_handle(handle)


# A root that starts a sleeper through ``cmd.exe``, the shape kiro-cli gives an MCP
# server it wraps. Both scripts have their own 300 s escape hatch, longer than
# the exit wait, so a sleeper the teardown misses is still alive when checked.
_CHAIN_ROOT = textwrap.dedent("""\
    import json
    import pathlib
    import subprocess
    import sys
    import time

    directory = pathlib.Path(sys.argv[1])
    inner = subprocess.list2cmdline(
        [sys.executable, '-I', '-S', '-B', str(directory / 'sleeper.py'), str(directory)]
    )
    # /s with an outer quote pair keeps quoted paths that contain spaces intact.
    wrapper = subprocess.Popen(
        'cmd.exe /d /s /c "' + inner + '"',
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    (directory / 'wrapper.json').write_text(json.dumps({'pid': wrapper.pid}), encoding='utf-8')
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        if (directory / 'finish').exists() or (directory / 'root-exit').exists():
            break
        time.sleep(0.02)
    """)
_CHAIN_SLEEPER = textwrap.dedent("""\
    import json
    import os
    import pathlib
    import sys
    import time

    directory = pathlib.Path(sys.argv[1])
    (directory / 'sleeper.json').write_text(
        json.dumps({'pid': os.getpid(), 'parent': os.getppid()}), encoding='utf-8'
    )
    deadline = time.monotonic() + 300
    while not (directory / 'finish').exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    """)


def _lineage_pids(root):
    """The lineage-validated tree of *root*, read while its handles are held."""
    with pc.windows_lineage_tree_pids(root) as tree:
        return tree


@asynccontextmanager
async def _chain_tree(tmp_path, monkeypatch):
    """An admitted, job-bounded root -> ``cmd.exe`` -> sleeper tree, every member pinned."""
    from kiro_crew import sandbox as sb
    from kiro_crew.acp.client_spawn_env import finish_suspended_spawn
    from kiro_crew.sandbox import create_subprocess_limited

    monkeypatch.setattr(session_pid, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(session_pid, "_PROTECTED_PIDS", set())
    monkeypatch.setattr(sb, "_cgroup_limits_from_config", lambda _rl=None: (64, 2048, 50, 0))
    directory = tmp_path / "chain"
    directory.mkdir()
    (directory / "root.py").write_text(_CHAIN_ROOT, encoding="utf-8")
    (directory / "sleeper.py").write_text(_CHAIN_SLEEPER, encoding="utf-8")
    python = getattr(sys, "_base_executable", sys.executable)
    spawn = functools.partial(
        create_subprocess_limited,
        python,
        "-I",
        "-S",
        "-B",
        str(directory / "root.py"),
        str(directory),
        cwd=directory,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=pc.CREATE_NEW_PROCESS_GROUP | pc._SUBPROCESS_NO_WINDOW | pc.CREATE_SUSPENDED,
    )
    process = await pc.create_windows_cleanup_owned_process(spawn)
    opened = []

    def _pin(pid):
        token = pc.get_process_start_id(pid)
        assert token is not None
        handle = pc.open_process_termination_handle(pid, token)
        assert handle is not None
        opened.append(handle)
        return pid, token, handle

    def _row(name):
        try:
            return json.loads((directory / name).read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    try:
        root = _pin(process.pid)
        await asyncio.to_thread(finish_suspended_spawn, process, process.pid, label="root")
        wrapper = _pin((await async_wait_until(lambda: _row("wrapper.json")))["pid"])
        sleeper_row = await async_wait_until(lambda: _row("sleeper.json"))
        assert sleeper_row["parent"] == wrapper[0]
        sleeper = _pin(sleeper_row["pid"])
        rt = _attach_runtime(SimpleNamespace(process=process, identities=[root]), tmp_path)
        await asyncio.to_thread(_register, process.pid)
        yield SimpleNamespace(
            rt=rt, process=process, directory=directory, root=root, wrapper=wrapper, sleeper=sleeper
        )
    finally:
        (directory / "finish").touch()
        for handle in opened:
            observed = pc._windows_process_handle_identity(handle)
            if observed is not None and observed[2] is None:
                pc.terminate_process_handle(handle)
        for handle in opened:
            pc.close_process_handle(handle)


@pytest.mark.asyncio
async def test_runtime_kill_ends_a_member_whose_parent_already_exited(tmp_path, monkeypatch):
    """The parent-PID walk cannot reach a grandchild whose wrapper died first; the job can."""
    async with _chain_tree(tmp_path, monkeypatch) as tree:
        pc.terminate_process_handle(tree.wrapper[2])
        await _assert_exited([tree.wrapper])
        assert _identity(*tree.sleeper)[2] is None

        await _bounded(tree.rt.kill(expected=True), what="runtime kill")

        await _assert_exited([tree.root, tree.sleeper])
        assert not pc._WINDOWS_TREE_ADMISSIONS


@pytest.mark.asyncio
async def test_observed_root_exit_ends_the_tree_it_left_behind(tmp_path, monkeypatch):
    """A root that exits on its own leaves its members running until the exit path drains them."""
    async with _chain_tree(tmp_path, monkeypatch) as tree:
        (tree.directory / "root-exit").touch()
        await _bounded(tree.process.wait(), what="root exit")
        assert _identity(*tree.sleeper)[2] is None

        await _bounded(tree.rt._retire_tracking_after_exit(), what="confirmed-exit retirement")

        await _assert_exited([tree.wrapper, tree.sleeper])
        assert not pc._WINDOWS_TREE_ADMISSIONS


@pytest.mark.asyncio
async def test_the_runtime_job_lists_a_member_whose_parent_already_exited(tmp_path, monkeypatch):
    """The job the admitted tree keeps still holds a grandchild the lineage walk lost."""
    async with _chain_tree(tmp_path, monkeypatch) as tree:
        root, sleeper = tree.root[0], tree.sleeper[0]
        pc.terminate_process_handle(tree.wrapper[2])
        await _assert_exited([tree.wrapper])

        members = await asyncio.to_thread(pc.windows_tree_job_member_pids, root)
        lineage = await asyncio.to_thread(_lineage_pids, root)

        assert members is not None and {root, sleeper} <= set(members)
        assert tree.wrapper[0] not in members
        assert lineage is not None and root in lineage and sleeper not in lineage
        # Only a pinned root of an admitted tree names a job.
        assert pc.windows_tree_job_member_pids(sleeper) is None
        assert pc.windows_tree_job_member_pids(os.getpid()) is None
        await _bounded(tree.rt.kill(expected=True), what="runtime kill")
        assert pc.windows_tree_job_member_pids(root) is None


@pytest.mark.asyncio
async def test_a_member_whose_parent_exited_is_a_leftover_and_the_tick_counts_it(
    tmp_path, monkeypatch
):
    """The leftovers are the job's members outside the lineage tree, never a child
    the tree still reaches, and the tick's ceiling reading counts them."""
    from kiro_crew import session_cleanup_spare
    from kiro_crew.session_parts.sweeps import _cleanup_deps

    async with _chain_tree(tmp_path, monkeypatch) as tree:
        root, sleeper = tree.root[0], tree.sleeper[0]
        # The wrapper (a direct child) and the sleeper (its child) are both in the tree.
        reached = await asyncio.to_thread(session_pid.find_session_leftovers, root)
        assert reached is not None and reached.items == []

        pc.terminate_process_handle(tree.wrapper[2])
        await _assert_exited([tree.wrapper])
        found = await asyncio.to_thread(session_pid.find_session_leftovers, root)

        assert found is not None
        # The wrapper's console host, orphaned with it, is listed beside the sleeper.
        by_pid = {item.pid: item for item in found.items}
        assert (by_pid[sleeper].start_id, by_pid[sleeper].name) == (tree.sleeper[1], "python.exe")
        assert by_pid[sleeper].rss_mb > 0
        lineage = await asyncio.to_thread(_lineage_pids, root)
        assert lineage is not None and not set(by_pid) & lineage
        cleanup = SimpleNamespace(_deps=_cleanup_deps(SimpleNamespace()))
        measure = await session_cleanup_spare.build_rss_measure(cleanup, asyncio.get_running_loop())
        tick_mb = await asyncio.to_thread(measure, root)
        tree_mb = await asyncio.to_thread(session_pid.get_session_rss_mb, root)
        assert tick_mb > tree_mb
        await _bounded(tree.rt.kill(expected=True), what="runtime kill")
        await _assert_exited([tree.root, tree.sleeper])


def _child_row(member, root):
    return f"{member[0]}:{root[0]}:{member[1]}"


def _orphan_the_session_row(home, root):
    """Point the root's session row at a gateway that exited; the returned Popen pins its pid."""
    import subprocess

    python = getattr(sys, "_base_executable", sys.executable)
    gone = subprocess.Popen([python, "-I", "-S", "-c", ""], creationflags=pc._SUBPROCESS_NO_WINDOW)
    gone.wait(timeout=60)
    path = home / "kiro_session_pids.txt"
    rows = [ln for ln in _ledger_lines(home, "kiro_session_pids.txt") if f":{root[0]}:" in ln]
    assert rows, "the fixture registered no session row for its root"
    path.write_text("".join(f"{gone.pid}:{root[0]}:{root[1]}\n" for _ in rows), encoding="utf-8")
    return gone, f"{gone.pid}:{root[0]}:{root[1]}"


async def _record_then_exit_root(tree):
    await _bounded(tree.rt._snapshot_descendants(), what="the runtime's descendant pass")
    (tree.directory / "root-exit").touch()
    await _bounded(tree.process.wait(), what="root exit")


@pytest.mark.asyncio
async def test_the_recorder_writes_exact_rows_for_a_live_windows_tree(tmp_path, monkeypatch):
    async with _chain_tree(tmp_path, monkeypatch) as tree:
        await _bounded(tree.rt._snapshot_descendants(), what="the runtime's descendant pass")

        rows = _ledger_lines(tmp_path, "kiro_pids.txt")
        assert _child_row(tree.wrapper, tree.root) in rows
        assert _child_row(tree.sleeper, tree.root) in rows
        assert tree.rt._child_pids[tree.sleeper[0]][0] == tree.sleeper[1]


@pytest.mark.asyncio
async def test_the_next_gateway_ends_a_recorded_tree_whose_root_exited(
    tmp_path, monkeypatch, caplog
):
    async with _chain_tree(tmp_path, monkeypatch) as tree:
        await _record_then_exit_root(tree)
        assert _identity(*tree.sleeper)[2] is None
        gone, session_row = _orphan_the_session_row(tmp_path, tree.root)
        caplog.set_level("DEBUG", logger="kiro_crew.session_pid")

        await asyncio.to_thread(session_pid.cleanup_orphaned_sessions)

        await _assert_exited([tree.wrapper, tree.sleeper])
        rows = _ledger_lines(tmp_path, "kiro_pids.txt")
        assert _child_row(tree.wrapper, tree.root) not in rows
        assert _child_row(tree.sleeper, tree.root) not in rows
        assert session_row not in _ledger_lines(tmp_path, "kiro_session_pids.txt")
        assert not [r for r in caplog.records if "row kept" in r.getMessage()]
        assert [r for r in caplog.records if "row pruned" in r.getMessage()]
        assert gone.returncode == 0


@pytest.mark.asyncio
async def test_a_reused_pid_and_an_unrecorded_process_are_never_signalled(tmp_path, monkeypatch):
    async with _chain_tree(tmp_path, monkeypatch) as tree:
        await _bounded(tree.rt._snapshot_descendants(), what="the runtime's descendant pass")
        # The wrapper loses its row, so nothing records it; the sleeper's live parent is
        # then a process the pass may not end, which keeps the sleeper's row too.
        assert session_pid._replace_child_pids({}, parent_pid=tree.root[0], drop=[tree.wrapper[0]])
        stranger, stranger_handle = _spawn_sleeper(tmp_path)
        try:
            reused = str(int(pc.get_process_start_id(stranger.pid)) - 1)
            assert session_pid._replace_child_pids(
                {stranger.pid: (reused, None)}, parent_pid=tree.root[0]
            )
            (tree.directory / "root-exit").touch()
            await _bounded(tree.process.wait(), what="root exit")

            await asyncio.to_thread(session_pid._cleanup_orphaned_mcp_servers)

            rows = _ledger_lines(tmp_path, "kiro_pids.txt")
            assert f"{stranger.pid}:{tree.root[0]}:{reused}" not in rows
            assert _child_row(tree.sleeper, tree.root) in rows
            assert stranger.poll() is None
            assert _identity(*tree.wrapper)[2] is None
            assert _identity(*tree.sleeper)[2] is None
        finally:
            pc.terminate_process_handle(stranger_handle)
            stranger.wait(timeout=60)
            pc.close_process_handle(stranger_handle)


@pytest.mark.asyncio
async def test_a_live_link_member_the_pass_cannot_end_vetoes_its_dependent(tmp_path, monkeypatch):
    async with _chain_tree(tmp_path, monkeypatch) as tree:
        await _bounded(tree.rt._snapshot_descendants(), what="the runtime's descendant pass")
        wrong = str(int(tree.wrapper[1]) + 1)
        assert session_pid._replace_child_pids(
            {tree.wrapper[0]: (wrong, None)}, parent_pid=tree.root[0]
        )
        (tree.directory / "root-exit").touch()
        await _bounded(tree.process.wait(), what="root exit")

        # The root's console host is a recorded member too, and is ended when it has
        # not left with the root yet, so the count is not asserted.
        await asyncio.to_thread(session_pid._cleanup_orphaned_mcp_servers)

        rows = _ledger_lines(tmp_path, "kiro_pids.txt")
        assert f"{tree.wrapper[0]}:{tree.root[0]}:{wrong}" not in rows
        assert _child_row(tree.sleeper, tree.root) in rows
        assert _identity(*tree.wrapper)[2] is None
        assert _identity(*tree.sleeper)[2] is None


@pytest.mark.asyncio
async def test_the_sweep_racing_this_gateways_own_drain_leaves_nothing_pending(
    tmp_path, monkeypatch
):
    async with _chain_tree(tmp_path, monkeypatch) as tree:
        stranger, stranger_handle = _spawn_sleeper(tmp_path)
        try:
            await _record_then_exit_root(tree)

            await _bounded(
                asyncio.gather(
                    tree.rt._retire_tracking_after_exit(),
                    asyncio.to_thread(session_pid._cleanup_orphaned_mcp_servers),
                ),
                what="the drain and the sweep",
            )

            await _assert_exited([tree.wrapper, tree.sleeper])
            assert not pc._WINDOWS_TREE_ADMISSIONS
            assert not pc._PENDING_WINDOWS_TREE_CLEANUPS
            assert stranger.poll() is None
        finally:
            pc.terminate_process_handle(stranger_handle)
            stranger.wait(timeout=60)
            pc.close_process_handle(stranger_handle)
