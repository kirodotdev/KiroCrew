"""A stalled shell's tree is cleaned up on a runtime other sessions share.

The root must name the session: kiro-cli sets ``KIRO_SESSION_ID`` on each command its
shell tool runs, so on a shared runtime the root's exec-time environment says which
session started it. Every other check of the single-session path still applies.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_acp_liveness import FakeProc

from kiro_crew import _process_group_supervisor, platform_compat
from kiro_crew.acp import liveness, liveness_cleanup
from kiro_crew.acp.liveness import LivenessOracle, ProcessRow, ToolCallState
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.session_memory_guard import linux_session_id
from kiro_crew.session_own_commands import id_is_inherited
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

#: ``prctl``: whether orphans below this process come to it, not to PID 1.
_PR_SET_CHILD_SUBREAPER, _PR_GET_CHILD_SUBREAPER = 36, 37

RUNTIME = 100
SHELL = 200
CHILD = 201
SIBLING_SHELL = 300
MCP_SERVER = 150
COMMAND = "python slow_query.py"
STARTS = {
    RUNTIME: "start-runtime",
    MCP_SERVER: "start-mcp",
    SHELL: "start-200",
    CHILD: "start-201",
    SIBLING_SHELL: "start-300",
}


def _environ(*entries: str) -> bytes:
    return b"".join(entry.encode() + b"\0" for entry in entries)


def _shell_tool(command: str = COMMAND) -> ToolCallState:
    return ToolCallState(
        title="bash",
        command=command,
        dispatch_ts=1_000.0,
        dispatch_boot_ts=1_000.0,
        dispatch_steady_ts=1_000.0,
        is_shell=True,
    )


def _shared_tree(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    shell_env: bytes | None,
    engine_env: bytes | None = b"PATH=/bin\0",
) -> FakeProc:
    """A runtime holding this session's shell (and its child), a co-tenant's shell
    running another command, and an MCP server."""
    monkeypatch.setattr(
        liveness,
        "process_start_boot_secs",  # flake-ok: a tick-to-seconds converter, not a duration
        lambda ticks: ticks / 100.0,
    )
    monkeypatch.setattr(platform_compat, "get_process_start_id", STARTS.get)
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(RUNTIME, children=[MCP_SERVER, SHELL, SIBLING_SHELL], cmdline="kiro-cli acp")
    if engine_env is not None:
        (fake.root / str(RUNTIME) / "environ").write_bytes(engine_env)
    fake.add_pid(MCP_SERVER, cmdline="mcp-server --stdio")
    fake.add_pid(SHELL, children=[CHILD], cmdline=f"/bin/sh -c {COMMAND}")
    fake.add_pid(CHILD, cmdline=COMMAND)
    fake.add_pid(SIBLING_SHELL, cmdline="/bin/sh -c node build.js")
    (fake.root / str(SIBLING_SHELL) / "environ").write_bytes(
        _environ("PATH=/bin", "KIRO_SESSION_ID=session-b")
    )
    if shell_env is not None:
        (fake.root / str(SHELL) / "environ").write_bytes(shell_env)
    return fake


def _oracle(
    fake: FakeProc,
    *,
    tenancy: Callable[[], int | None] = lambda: 2,
    session: Callable[[], str | None] | None = lambda: "session-a",
) -> LivenessOracle:
    return LivenessOracle(
        str(fake.root),
        now=lambda: 1_000.0,
        cleanup_tenancy=tenancy,
        cleanup_session_id=session,
        sandbox_wrapped_by_crew=lambda: False,
    )


# ── the environment reader ──


@pytest.mark.parametrize(
    ("contents", "expected"),
    [
        (_environ("PATH=/bin", "KIRO_SESSION_ID=session-a"), "session-a"),
        (_environ("PATH=/bin"), ""),
        (_environ(*["KIRO_SESSION_ID=session-a"] * 2), "session-a\0session-a"),
        (_environ("KIRO_SESSION_ID="), ""),
        (b"KIRO_SESSION_ID=session\xc3\xa9-a\0", "session\\xc3\\xa9-a"),
        (_environ("NOT_KIRO_SESSION_ID=session-a"), ""),
        (b"", None),
        (None, None),
    ],
    ids=["one", "absent", "twice", "no-value", "non-ascii", "other-name", "exiting", "unreadable"],
)
def test_the_reader_names_a_chat_only_by_one_clear_entry(
    tmp_path: Path, contents: bytes | None, expected: str | None
) -> None:
    (tmp_path / "200").mkdir()
    (tmp_path / "200" / "cmdline").touch()
    if contents is not None:
        (tmp_path / "200" / "environ").write_bytes(contents)

    assert linux_session_id(200, str(tmp_path)) == expected


# ── the shared-runtime authority ──


@pytest.mark.parametrize(
    "engine_env",
    [_environ("PATH=/bin"), _environ("PATH=/bin", "KIRO_SESSION_ID=session-c"), b""],
    ids=["usual", "gateway-started-in-another-chats-shell", "started-with-no-environment"],
)
def test_shared_runtime_cleans_up_the_shell_that_names_this_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, engine_env: bytes
) -> None:
    fake = _shared_tree(
        monkeypatch,
        tmp_path,
        _environ("PATH=/bin", "KIRO_SESSION_ID=session-a"),
        engine_env=engine_env,
    )
    oracle = _oracle(fake)
    tool = _shell_tool()

    verdict, evidence = oracle.check_tool(RUNTIME, tool)

    assert verdict == liveness.VERDICT_WORKING, evidence
    assert tool.shell_cleanup_shared is True
    assert tool.shell_cleanup_disqualified is False
    assert oracle._tracked_child_start_id == "start-200"
    targets = oracle.stalled_shell_tree(RUNTIME)
    assert targets == [(CHILD, "start-201"), (SHELL, "start-200")]
    assert {RUNTIME, MCP_SERVER, SIBLING_SHELL}.isdisjoint(pid for pid, _ in targets)


@pytest.mark.parametrize(
    ("shell_env", "engine_env", "gateway_session"),
    [
        (_environ("PATH=/bin", "KIRO_SESSION_ID=session-b"), _environ("PATH=/bin"), ""),
        (_environ("PATH=/bin"), _environ("PATH=/bin"), ""),
        (_environ(*["KIRO_SESSION_ID=session-a"] * 2), _environ("PATH=/bin"), ""),
        (None, _environ("PATH=/bin"), ""),
        (_environ("KIRO_SESSION_ID=session-a"), _environ("KIRO_SESSION_ID=session-a"), ""),
        (_environ("KIRO_SESSION_ID=session-a"), _environ(*["KIRO_SESSION_ID=session-a"] * 2), ""),
        (_environ("KIRO_SESSION_ID=session-a"), _environ("PATH=/bin"), "session-a"),
        (_environ("KIRO_SESSION_ID=session-a"), None, ""),
    ],
    ids=[
        "co-tenant",
        "absent",
        "twice",
        "unreadable",
        "inherited-from-the-engine",
        "inherited-from-an-engine-with-two-entries",
        "inherited-by-the-gateway",
        "engine-unreadable",
    ],
)
def test_shared_runtime_root_that_does_not_name_this_session_is_liveness_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    shell_env: bytes | None,
    engine_env: bytes | None,
    gateway_session: str,
) -> None:
    monkeypatch.setenv("KIRO_SESSION_ID", gateway_session)
    fake = _shared_tree(monkeypatch, tmp_path, shell_env, engine_env)
    oracle = _oracle(fake)
    tool = _shell_tool()

    verdict, evidence = oracle.check_tool(RUNTIME, tool)

    assert verdict == liveness.VERDICT_WORKING, evidence
    assert oracle._tracked_child == SHELL
    assert oracle._tracked_child_start_id is None
    assert tool.shell_cleanup_disqualified is True
    assert oracle.stalled_shell_tree(RUNTIME) == []


def _raise() -> str:
    raise RuntimeError("session id unavailable")


@pytest.mark.parametrize(
    "session",
    [None, _raise, lambda: "", lambda: 7],
    ids=["undeclared", "raising", "empty", "not-a-string"],
)
def test_shared_runtime_without_an_attested_session_id_has_no_targets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, session: Callable[[], object] | None
) -> None:
    fake = _shared_tree(monkeypatch, tmp_path, _environ("KIRO_SESSION_ID=session-a"))
    oracle = _oracle(fake, session=session)  # type: ignore[arg-type]

    assert oracle.check_tool(RUNTIME, _shell_tool())[0] == liveness.VERDICT_WORKING
    assert oracle._tracked_child_start_id is None
    assert oracle.stalled_shell_tree(RUNTIME) == []


def test_an_unreadable_tenancy_still_latches_even_when_the_root_names_the_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = _shared_tree(monkeypatch, tmp_path, _environ("KIRO_SESSION_ID=session-a"))
    tenancies: Iterator[int | None] = iter((2, 2, None))
    oracle = _oracle(fake, tenancy=lambda: next(tenancies, 2))
    tool = _shell_tool()

    assert oracle.check_tool(RUNTIME, tool)[0] == liveness.VERDICT_WORKING
    assert oracle._tracked_child_start_id == "start-200"
    assert oracle.stalled_shell_tree(RUNTIME) == []
    assert tool.shell_cleanup_disqualified is True
    assert oracle.stalled_shell_tree(RUNTIME) == []


def test_a_single_session_match_needs_the_session_once_a_co_tenant_joins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Matched while alone, the root needs no environment; a co-tenant arriving
    before the cleanup makes it need one, for good."""
    fake = _shared_tree(monkeypatch, tmp_path, _environ("PATH=/bin"))
    tenants = [1]
    oracle = _oracle(fake, tenancy=lambda: tenants[0])
    tool = _shell_tool()

    assert oracle.check_tool(RUNTIME, tool)[0] == liveness.VERDICT_WORKING
    assert oracle._tracked_child_start_id == "start-200"
    assert tool.shell_cleanup_shared is False

    tenants[0] = 2
    assert oracle.stalled_shell_tree(RUNTIME) == []

    (fake.root / str(SHELL) / "environ").write_bytes(_environ("KIRO_SESSION_ID=session-a"))
    tenants[0] = 1
    assert oracle.stalled_shell_tree(RUNTIME) == [(CHILD, "start-201"), (SHELL, "start-200")]

    (fake.root / str(SHELL) / "environ").write_bytes(_environ("PATH=/bin"))
    assert tool.shell_cleanup_shared is True
    assert oracle.stalled_shell_tree(RUNTIME) == []


@pytest.mark.parametrize("changed_read", [1, 2, 3], ids=["capture", "first-read", "second-read"])
def test_a_root_whose_session_changes_between_reads_has_no_targets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, changed_read: int
) -> None:
    """The capture reads the root's environment once and the cleanup twice, around
    its two subtree reads; any one of those naming another session refuses."""
    fake = _shared_tree(monkeypatch, tmp_path, _environ("KIRO_SESSION_ID=session-a"))
    reads: list[int] = []

    def session_id(pid: int, _proc: str) -> str | None:
        if pid == RUNTIME:
            return ""
        reads.append(pid)
        return "session-b" if len(reads) == changed_read else "session-a"

    monkeypatch.setattr(liveness_cleanup, "linux_session_id", session_id)
    oracle = _oracle(fake)

    oracle.check_tool(RUNTIME, _shell_tool())
    assert oracle.stalled_shell_tree(RUNTIME) == []
    assert set(reads) == {SHELL}


def test_a_shared_root_recycled_during_the_environment_read_has_no_targets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The start identity is read again after the environment, so the variable read
    belongs to the incarnation that is signalled."""
    fake = _shared_tree(monkeypatch, tmp_path, _environ("KIRO_SESSION_ID=session-a"))
    oracle = _oracle(fake)
    assert oracle.check_tool(RUNTIME, _shell_tool())[0] == liveness.VERDICT_WORKING
    starts = dict(STARTS)
    monkeypatch.setattr(platform_compat, "get_process_start_id", starts.get)
    real = liveness_cleanup.linux_session_id

    def recycle_after_read(pid: int, proc: str) -> str | None:
        value = real(pid, proc)
        if pid == SHELL:
            starts[SHELL] = "replacement"
        return value

    monkeypatch.setattr(liveness_cleanup, "linux_session_id", recycle_after_read)

    assert oracle.stalled_shell_tree(RUNTIME) == []


def test_a_shared_runtime_on_a_darwin_view_has_no_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """libproc gives this reader no environment, so a shared call never gets a root."""

    class Tree:
        def descendants(self, root_pid: int) -> list[int] | None:
            return [SHELL] if root_pid == RUNTIME else []

        def direct_children(self, parent_pid: int) -> list[int] | None:
            return [SHELL] if parent_pid == RUNTIME else []

        def row(self, pid: int) -> ProcessRow | None:
            if pid != SHELL:
                return None
            return ProcessRow(pid=SHELL, started=1_000.0, cmdline=f"/bin/sh -c {COMMAND}")

        def cpu_nanos(self, pid: int) -> int | None:
            return 0

        def established_tcp(self, pid: int) -> int | None:
            return None

    monkeypatch.setattr(platform_compat, "get_process_start_id", STARTS.get)
    oracle = LivenessOracle(
        "/missing-proc",
        now=lambda: 1_000.0,
        darwin_backend=Tree(),
        wall_now=lambda: 1_000.0,
        steady_now_fn=lambda: 1_000.0,
        cleanup_tenancy=lambda: 2,
        cleanup_session_id=lambda: "session-a",
        sandbox_wrapped_by_crew=lambda: False,
    )

    assert oracle.check_tool(RUNTIME, _shell_tool())[0] == liveness.VERDICT_WORKING
    assert oracle._tracked_child == SHELL
    assert oracle._tracked_child_start_id is None
    assert oracle.stalled_shell_tree(RUNTIME) == []


def test_handle_passes_its_own_session_id_to_the_oracle() -> None:
    runtime = MagicMock()
    runtime.session_tenancy.return_value = 2
    handle = AcpSessionHandle("session-a", asyncio.Queue(), runtime)

    assert handle._oracle._cleanup_session() == "session-a"
    assert handle._oracle.fresh()._cleanup_session() == "session-a"


# ── a real shared runtime ──


def _live_pid(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


@contextlib.contextmanager
def adopts_orphans() -> Iterator[None]:
    """What a killed shell leaves comes to this process, for :func:`reap_group`: in a
    container the first process may reap nothing."""
    libc, before = ctypes.CDLL(None), ctypes.c_int()
    assert libc.prctl(_PR_GET_CHILD_SUBREAPER, ctypes.byref(before), 0, 0, 0) == 0
    assert libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0
    try:
        yield
    finally:
        libc.prctl(_PR_SET_CHILD_SUBREAPER, before.value, 0, 0, 0)


def reap_group(pgid: int) -> None:
    """Reap what is left of group *pgid* below this process."""

    def reaped() -> bool:
        try:
            while os.waitpid(-pgid, os.WNOHANG)[0]:
                pass
            os.killpg(pgid, signal.SIGKILL)  # one still runs, so the group is still ours
        except ChildProcessError:
            return True
        return False

    wait_until(reaped, describe=lambda: f"what process {pgid} left in its group")


@pytest.mark.skipif(
    sys.platform != "linux" or os.sysconf("SC_CLK_TCK") <= 0,
    reason="requires Linux and a /proc tick rate",
)
@adopts_orphans()
def test_real_shared_runtime_ends_only_this_sessions_shell(tmp_path: Path) -> None:
    """This test process stands in for the harness: two sessions' shells and an MCP
    server are its children. Session A's stall ends A's shell and its child only."""
    if not _process_group_supervisor.can_reap():
        pytest.skip("requires a kernel that pins processes with pidfd_open")
    if not liveness.children_interface_readable("/proc", os.getpid()):
        pytest.skip("requires a kernel that lists a process's children")
    if id_is_inherited("session-a", linux_session_id(os.getpid())):
        pytest.skip("this test run cannot be read, or carries session A's id itself")
    # Not a tool of the host, whose ``sleep`` may be a script. No other child runs Python: a
    # co-tenant running the same program would make the match ambiguous.
    own_command = f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(120)' & wait"
    hz = os.sysconf("SC_CLK_TCK")
    # /proc floors a start to whole ticks, so floor the stamp too: it stays <= the child's.
    dispatch_tick = time.clock_gettime_ns(time.CLOCK_BOOTTIME) * hz // 1_000_000_000
    dispatched = time.monotonic(), liveness.steady_now()

    def matched() -> LivenessOracle | None:
        # A new call each time: one look that a thread ending in this process spoils is
        # latched for good.
        tool = ToolCallState(
            title="bash",
            command=own_command,
            dispatch_ts=dispatched[0],
            dispatch_boot_ts=dispatch_tick / hz,
            dispatch_steady_ts=dispatched[1],
            is_shell=True,
        )
        oracle = LivenessOracle(
            cleanup_tenancy=lambda: 2,
            cleanup_session_id=lambda: "session-a",
            sandbox_wrapped_by_crew=lambda: False,
        )
        working = oracle.check_tool(os.getpid(), tool)[0] == liveness.VERDICT_WORKING
        return oracle if working and not tool.shell_cleanup_disqualified else None

    # Each child joins ``procs`` as soon as it starts, inside the cleanup scope, so a
    # launch that fails after an earlier one succeeded still kills and reaps it.
    procs: list[subprocess.Popen] = []
    try:
        for command, session in (
            (own_command, "session-a"),
            ("read a", "session-b"),
            ("read b", None),
        ):
            env = {key: value for key, value in os.environ.items() if key != "KIRO_SESSION_ID"}
            procs.append(
                subprocess.Popen(
                    ["/bin/sh", "-c", command],
                    cwd=tmp_path,
                    env=env | ({"KIRO_SESSION_ID": session} if session else {}),
                    stdin=subprocess.PIPE,  # never written: ``read`` waits on it
                    start_new_session=True,
                )
            )
        own, sibling, server = procs
        oracle = wait_until(
            matched,
            interval=0.02,
            describe=lambda: "the oracle matching session A's real shell",
        )
        last_read: list[tuple[int, str]] = []

        def whole_tree() -> list[tuple[int, str]]:
            # The shell forks its child after it starts; wait for one snapshot of both.
            last_read[:] = oracle.stalled_shell_tree(os.getpid())
            complete = len(last_read) == 2 and last_read[-1][0] == own.pid
            return list(last_read) if complete else []

        targets = wait_until(
            whole_tree,
            interval=0.02,
            describe=lambda: f"shell {own.pid} and its child as one tree, last read {last_read}",
        )
        assert {os.getpid(), sibling.pid, server.pid}.isdisjoint(pid for pid, _ in targets)

        assert (
            platform_compat.terminate_pids_pinned(
                targets, protected_pids=(os.getpid(),), grace_secs=0.0
            )
            >= 1
        )
        own.wait(timeout=FALLBACK_TIMEOUT_SECS)
        assert sibling.poll() is None and _live_pid(sibling.pid)
        assert server.poll() is None and _live_pid(server.pid)
    finally:
        for proc in procs:
            platform_compat.kill_popen_tree(proc)
            proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
        for proc in procs:
            reap_group(proc.pid)
