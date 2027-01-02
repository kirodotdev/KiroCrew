"""Whose shell child a cmdline match is: the session's own, another's, or unknown.

Sessions on one shared runtime can run the same command text at once. The scan
reads ``KIRO_SESSION_ID`` from each matched process's environment so a session never
tracks, and never reads DEAD on, another session's same-text child.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_acp_liveness import FakeProc, _Clock, _needs_tick_rate

from kiro_crew.acp import fabric_liveness_owner, fabric_liveness_proc
from kiro_crew.acp.liveness import (
    CHILD_EXIT_GRACE_SECS,
    VERDICT_DEAD,
    VERDICT_UNKNOWN,
    VERDICT_WORKING,
    LivenessOracle,
    ToolCallState,
)
from kiro_crew.acp.liveness_proc import ProcessRow

#: Shared readings exist only with the runtime fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

COMMAND = "python3 hold.py"
SHELL = f"bash -c {COMMAND}"


@pytest.fixture(autouse=True)
def _no_reading_left_on_the_thread():
    """A shell scan leaves its reading's owners on its thread (``fabric_liveness_proc._waited``)
    until the next scan, and a darwin check runs none, so an earlier test's reading of
    the same pids would answer its owner reads."""
    fabric_liveness_proc._waited.owners = None
    yield
    fabric_liveness_proc._waited.owners = None


def _env(fake: FakeProc, pid: int, sid: str | None) -> None:
    entries = [b"PATH=/usr/bin", b"HOME=/home/u"]
    if sid is not None:
        entries.append(b"KIRO_SESSION_ID=" + sid.encode())
    (fake.root / str(pid) / "environ").write_bytes(b"\0".join(entries) + b"\0")


def _oracle(fake: FakeProc, clock: _Clock, sid: str | None) -> LivenessOracle:
    oracle = LivenessOracle(str(fake.root), now=clock)
    oracle._cleanup_session_id = (lambda: sid) if sid is not None else None
    return oracle


def _tool(clock: _Clock, command: str = COMMAND) -> ToolCallState:
    return ToolCallState(
        title="bash",
        command=command,
        dispatch_ts=clock.t,
        dispatch_boot_ts=clock.t,
        is_shell=True,
    )


def _siblings(fake: FakeProc, order: list[int], a_sid: str, b_sid: str) -> None:
    """Runtime 100 with session A's shell 200 and session B's shell 300, same text."""
    fake.add_pid(100, children=order, cmdline="kiro-cli acp")
    fake.add_pid(200, cmdline=SHELL)
    fake.add_pid(300, cmdline=SHELL)
    _env(fake, 200, a_sid)
    _env(fake, 300, b_sid)


def _past_grace(oracle, tool, clock):
    clock.advance(1.0)
    oracle.check_tool(100, tool)
    clock.advance(CHILD_EXIT_GRACE_SECS + 1.0)
    return oracle.check_tool(100, tool)


@pytest.mark.parametrize("order", [[200, 300], [300, 200]], ids=["a-first", "b-first"])
@pytest.mark.parametrize("pair", [("sess-a", "sess-b"), ("sess-parent", "sess-sub")])
def test_the_other_sessions_child_exiting_leaves_this_one_working(tmp_path, order, pair):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _siblings(fake, order, *pair)
    a, b = _oracle(fake, clock, pair[0]), _oracle(fake, clock, pair[1])
    a_tool, b_tool = _tool(clock), _tool(clock)
    assert a.check_tool(100, a_tool)[0] == VERDICT_WORKING
    assert b.check_tool(100, b_tool)[0] == VERDICT_WORKING
    assert (a._tracked_child, b._tracked_child) == (200, 300)

    fake.remove_pid(300)  # B's command ends
    fake.add_pid(100, children=[200], cmdline="kiro-cli acp")
    verdict, evidence = _past_grace(a, a_tool, clock)

    assert verdict == VERDICT_WORKING, evidence


@pytest.mark.parametrize("order", [[200, 300], [300, 200]], ids=["a-first", "b-first"])
def test_this_sessions_own_child_exiting_reads_dead_and_leaves_the_other(tmp_path, order):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _siblings(fake, order, "sess-a", "sess-b")
    a, b = _oracle(fake, clock, "sess-a"), _oracle(fake, clock, "sess-b")
    a_tool, b_tool = _tool(clock), _tool(clock)
    a.check_tool(100, a_tool)
    b.check_tool(100, b_tool)

    fake.remove_pid(200)  # A's command ends
    fake.add_pid(100, children=[300], cmdline="kiro-cli acp")

    assert _past_grace(a, a_tool, clock)[0] == VERDICT_DEAD
    assert b.check_tool(100, b_tool)[0] == VERDICT_WORKING
    assert b._tracked_child == 300


def test_only_another_sessions_lookalike_is_never_tracked_and_still_vetoes(tmp_path):
    """A's command already ended; B's same-text child is not A's, so A tracks
    nothing, and B's live child keeps vetoing A's absence claim as before."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[300], cmdline="kiro-cli acp")
    fake.add_pid(300, cmdline=SHELL, starttime=0)  # older than A's dispatch
    _env(fake, 300, "sess-b")
    fake.add_pid(301, cmdline=SHELL)  # a fresh one, B's too
    fake.add_pid(100, children=[300, 301], cmdline="kiro-cli acp")
    _env(fake, 301, "sess-b")
    a = _oracle(fake, clock, "sess-a")
    tool = _tool(clock)

    verdict, _ = a.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert a._tracked_child is None


@pytest.mark.parametrize("order", [[200, 300], [300, 200]], ids=["unknown-first", "own-first"])
def test_own_child_wins_over_an_unknown_one_and_keeps_cleanup_off(tmp_path, order):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=order, cmdline="kiro-cli acp")
    fake.add_pid(200, cmdline=SHELL)  # env -i, or a harness that sets no id
    fake.add_pid(300, cmdline=SHELL)
    _env(fake, 200, None)
    _env(fake, 300, "sess-a")
    a = _oracle(fake, clock, "sess-a")
    tool = _tool(clock)

    assert a.check_tool(100, tool)[0] == VERDICT_WORKING

    assert a._tracked_child == 300
    # The whole matched set still has no single root, so no cleanup authority.
    assert tool.shell_cleanup_disqualified is True


def _scenario(name: str, fake: FakeProc) -> list[str]:
    """Build one tree with no id on any process; return the steps to replay."""
    if name == "cd list":  # the tool runs CD_COMMAND; bash exec'd its last command
        fake.add_pid(100, children=[200, 300])
        fake.add_pid(200, cmdline=COMMAND)
        fake.add_pid(300, cmdline=COMMAND)
        return ["check", "exit 300", "grace", "grace"]
    if name == "one child":
        fake.add_pid(100, children=[200])
        fake.add_pid(200, cmdline=SHELL)
        return ["check", "exit 200", "grace", "grace"]
    if name == "two siblings":
        fake.add_pid(100, children=[300, 200])
        fake.add_pid(200, cmdline=SHELL)
        fake.add_pid(300, cmdline=SHELL)
        return ["check", "exit 300", "grace", "grace"]
    if name == "shell and exec child":
        fake.add_pid(100, children=[200])
        fake.add_pid(200, cmdline=SHELL, children=[201])
        fake.add_pid(201, cmdline=COMMAND)
        return ["check", "exit 200", "grace", "grace"]
    if name == "older lookalike":
        fake.add_pid(100, children=[200])
        fake.add_pid(200, cmdline=SHELL, starttime=0)
        return ["check", "grace"]
    assert name == "nothing running"
    fake.add_pid(100, children=[])
    return ["check", "grace"]


CD_COMMAND = json.dumps({"command": f"cd /w && {COMMAND}"})


def _replay(fake: FakeProc, oracle: LivenessOracle, clock: _Clock, steps: list[str], command):
    tool = _tool(clock, command)
    seen = []
    for step in steps:
        if step.startswith("exit "):
            fake.remove_pid(int(step.split()[1]))
            continue
        if step == "grace":
            clock.advance(CHILD_EXIT_GRACE_SECS + 1.0)
        verdict, evidence = oracle.check_tool(100, tool)
        absent = evidence.startswith("shell_child_absent")
        seen.append((f"{verdict}/absent" if absent else verdict, oracle._tracked_child))
    return seen, tool.shell_cleanup_disqualified


_W, _U, _D, _A = "working", "unknown", "dead", "unknown/absent"

#: What each tree read before the own-child match, with and without an oracle session id and
#: with no id on any process: (verdict, tracked child) per check, and whether
#: cleanup was disqualified. Recorded by running this table there.
OLD_UNKNOWN_ONLY = {
    "one child": ([(_W, 200), (_U, 200), (_D, 200)], True),
    "two siblings": ([(_W, 200), (_W, 200), (_W, 200)], True),
    "shell and exec child": ([(_W, 200), (_U, 200), (_D, 200)], True),
    "older lookalike": ([(_U, None), (_U, None)], True),
    "nothing running": ([(_A, None), (_A, None)], True),
    "cd list": ([(_U, None), (_U, None), (_U, None)], True),
}


#: Telling an older lookalike from this tool's child is start-time dating, which a
#: host without a tick rate cannot do; there the oracle fails open instead.
_DATED = {"older lookalike"}


@pytest.mark.parametrize(
    "name",
    [pytest.param(n, marks=_needs_tick_rate) if n in _DATED else n for n in OLD_UNKNOWN_ONLY],
)
@pytest.mark.parametrize("environ", ["no variable", "unreadable"])
@pytest.mark.parametrize("sid", [None, "sess-a"])
def test_unknown_only_candidates_read_exactly_as_without_an_id(tmp_path, name, environ, sid):
    """No id on any candidate: the verdicts, the tracked child and cleanup are the
    ones this tree read before ids were read at all."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    steps = _scenario(name, fake)
    for pid in (200, 201, 300):
        if (fake.root / str(pid)).exists() and environ == "no variable":
            _env(fake, pid, None)
    command = CD_COMMAND if name == "cd list" else COMMAND
    assert _replay(fake, _oracle(fake, clock, sid), clock, steps, command) == OLD_UNKNOWN_ONLY[name]


def test_an_environ_read_that_fails_mid_scan_is_unknown(tmp_path, monkeypatch):
    """One candidate's read raises, one vanished: neither is anyone's. With B's
    child identified, A tracks the unknown one, as a scan without ids would."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[300, 200, 400], cmdline="kiro-cli acp")
    for pid in (200, 300, 400):
        fake.add_pid(pid, cmdline=SHELL)
    _env(fake, 300, "sess-b")
    _env(fake, 400, "sess-c")
    real = fabric_liveness_owner.linux_session_id

    def flaky(pid, proc="/proc"):
        if pid == 400:
            raise OSError("gone mid-read")
        return real(pid, proc)

    monkeypatch.setattr(fabric_liveness_owner, "linux_session_id", flaky)
    a = _oracle(fake, clock, "sess-a")
    tool = _tool(clock)

    assert a.check_tool(100, tool)[0] == VERDICT_WORKING

    # 200 has no environ file and 400's read raised: both unknown, so the first in
    # scan order is tracked, never 300, which is B's.
    assert a._tracked_child in (200, 400)
    assert tool.shell_cleanup_disqualified is True


class _Backend:
    def __init__(self) -> None:
        self.rows = {
            200: ProcessRow(pid=200, started=10_000_000.0, cmdline=SHELL),
            300: ProcessRow(pid=300, started=10_000_000.0, cmdline=SHELL),
        }
        self.env = {200: [b"KIRO_SESSION_ID=sess-b"], 300: [b"KIRO_SESSION_ID=sess-a"]}

    def descendants(self, root_pid):
        return list(self.rows)

    def direct_children(self, parent_pid):
        return list(self.rows)

    def row(self, pid):
        return self.rows.get(pid)

    def cpu_nanos(self, pid):
        return 0

    def established_tcp(self, pid):
        return None

    def environ(self, pid):
        return self.env.get(pid)


def test_the_darwin_backend_names_the_owner_through_its_environ(tmp_path):
    clock = _Clock()
    oracle = LivenessOracle(
        str(tmp_path / "nonexistent"),
        now=clock,
        darwin_backend=_Backend(),
        wall_now=clock,
        steady_now_fn=clock,
    )
    oracle._cleanup_session_id = lambda: "sess-a"

    assert oracle.check_tool(100, _tool(clock))[0] == VERDICT_WORKING

    assert oracle._tracked_child == 300


def test_fresh_keeps_the_session_id():
    oracle = LivenessOracle(cleanup_session_id=lambda: "sess-a")
    assert oracle.fresh()._cleanup_session() == "sess-a"


@pytest.mark.parametrize("darwin", [False, True], ids=["proc", "darwin"])
@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ([b"A=1", b"KIRO_SESSION_ID=sess-1"], "sess-1"),
        ([b"KIRO_SESSION_ID="], None),
        ([b"A=1"], None),
        ([b"XKIRO_SESSION_ID=sess-1"], None),
        ([b"KIRO_SESSION_ID=a", b"KIRO_SESSION_ID=b"], None),
        (None, None),
    ],
)
def test_the_id_read_from_an_environment(tmp_path: Path, darwin, env, expected):
    """Both readers say the same, and two entries name nobody."""
    backend = _Backend() if darwin else None
    if backend is not None:
        backend.env = {7: env}
    elif env is not None:
        (tmp_path / "7").mkdir()
        (tmp_path / "7" / "environ").write_bytes(b"\0".join(env) + b"\0")
    assert fabric_liveness_owner.read_shell_session_id(7, str(tmp_path), backend) == expected
