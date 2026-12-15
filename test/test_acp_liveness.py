"""Unit tests for the per-session liveness oracle (``acp/liveness.py``).

The oracle is the detector behind the verdict-driven watchdogs in
``session_handle_dispatch._dispatch_events``: WORKING is never acted on, DEAD acts
immediately, UNKNOWN falls back to (non-lethal) timeouts. These tests exercise
the /proc evidence paths against a fake proc tree — no real processes.
"""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew.acp import liveness
from kiro_crew.acp._dispatch import _dumps_degraded, _redact
from kiro_crew.acp.liveness import (
    CHILD_EXIT_GRACE_SECS,
    EVIDENCE_ESTABLISHED_FLAT,
    EVIDENCE_SHARED_TREE,
    EVIDENCE_SHELL_CHILD_ABSENT,
    VERDICT_DEAD,
    VERDICT_STUCK_INPUT,
    VERDICT_UNKNOWN,
    VERDICT_WORKING,
    LivenessOracle,
    ToolCallState,
    consult_offloaded,
    iter_descendants,
    match_fragment,
    read_pid_stat,
)


class _Clock:
    """Injectable monotonic clock."""

    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, secs: float) -> None:
        self.t += secs


class FakeProc:
    """Builds a fake /proc tree under tmp_path."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        (root / "uptime").write_text("5000.00 9000.00\n")
        # pid -> parent pid, from every ``children`` list written, so each stat
        # line carries the parent field the kernel would (stat field 4).
        self._parent: dict[int, int] = {}

    def _write_stat(self, pid: int, fields: list[str]) -> None:
        fields[1] = str(self._parent.get(pid, 0))  # ppid (field 4)
        (self.root / str(pid) / "stat").write_text(f"{pid} (fake proc) {' '.join(fields)}\n")

    def _reparent(self, pid: int, children: list[int]) -> None:
        dropped = [c for c, p in self._parent.items() if p == pid and c not in children]
        for child in dropped:
            del self._parent[child]
        for child in children:
            self._parent[child] = pid
        for child in [*children, *dropped]:
            stat = self.root / str(child) / "stat"
            if stat.exists():
                raw = stat.read_text()
                self._write_stat(child, raw[raw.rfind(")") + 1 :].split())

    def add_pid(
        self,
        pid: int,
        *,
        state: str = "S",
        cmdline: str = "",
        children: list[int] | None = None,
        cpu: int = 0,
        io_bytes: int = 0,
        wchan: str = "",
        starttime: float = 10_000_000.0,
    ) -> None:
        # Default starttime is huge (in ticks) so its boot-clock start lands far
        # after any dispatch stamp these tests use → "started after dispatch" →
        # the pre-existing-lookalike guard accepts the match on any host HZ.
        d = self.root / str(pid)
        (d / "task" / str(pid)).mkdir(parents=True, exist_ok=True)
        kids = " ".join(str(c) for c in (children or []))
        (d / "task" / str(pid) / "children").write_text(kids)
        # stat: pid (comm) state ... utime(14) stime(15) ... starttime(22)
        fields = ["0"] * 50
        fields[0] = state  # field 3
        fields[11] = str(cpu)  # utime (field 14)
        fields[12] = "0"  # stime (field 15)
        fields[19] = str(int(starttime))  # starttime (field 22)
        self._write_stat(pid, fields)
        self._reparent(pid, children or [])
        (d / "cmdline").write_bytes(cmdline.replace(" ", "\0").encode() + b"\0")
        (d / "io").write_text(f"rchar: {io_bytes}\nwchar: 0\n")
        (d / "wchan").write_text(wchan)
        (d / "fd").mkdir(exist_ok=True)

    def set_io(self, pid: int, io_bytes: int) -> None:
        (self.root / str(pid) / "io").write_text(f"rchar: {io_bytes}\nwchar: 0\n")

    def remove_pid(self, pid: int) -> None:
        import shutil

        shutil.rmtree(self.root / str(pid), ignore_errors=True)

    def set_blocked_read(self, pid: int, fd: int, target: str) -> None:
        d = self.root / str(pid)
        (d / "syscall").write_text(f"0 0x{fd:x} 0x0 0x0 0x0 0x0 0x0\n")
        # fd symlink target
        link = d / "fd" / str(fd)
        link.parent.mkdir(exist_ok=True)
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(target)

    def add_socket_fd(self, pid: int, fd: int, inode: str) -> None:
        link = self.root / str(pid) / "fd" / str(fd)
        link.parent.mkdir(exist_ok=True)
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(f"socket:[{inode}]")

    def set_net_tcp(self, pid: int, established_inodes: list[str]) -> None:
        d = self.root / str(pid) / "net"
        d.mkdir(exist_ok=True)
        header = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        lines = [header]
        for i, ino in enumerate(established_inodes):
            lines.append(
                f"   {i}: 0100007F:1F90 0100007F:0050 01 00000000:00000000 00:00000000 00000000  1000        0 {ino} 1\n"
            )
        (d / "tcp").write_text("".join(lines))
        (d / "tcp6").write_text(header)


def _oracle(
    fake: FakeProc,
    clock: _Clock,
    sample_min: float = 3.0,
    tenancy=None,
) -> LivenessOracle:
    return LivenessOracle(str(fake.root), now=clock, sample_min_secs=sample_min, tenancy=tenancy)


# ── Shell tool evidence ──────────────────────────────────────────────────────


def _shell_tool(command: str, clock: _Clock) -> ToolCallState:
    """A shell ToolCallState dispatched now.

    ``dispatch_boot_ts`` is the boot-clock stamp production takes at
    EVENT_TOOL_CALL; the fake tree has no suspend, so it coincides with the fake
    monotonic clock. ``FakeProc.add_pid``'s huge default starttime therefore reads
    as started-after-dispatch on any host HZ, and ``starttime=0`` reads as older.
    """
    return ToolCallState(
        title="bash",
        command=command,
        dispatch_ts=clock.t,
        dispatch_boot_ts=clock.t,
        is_shell=True,
    )


def test_matched_live_shell_child_is_working(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[200], cmdline="kiro-cli acp")
    fake.add_pid(200, cmdline="bash -c long-build release > build.log 2>&1")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release > build.log 2>&1", clock)

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_WORKING
    assert "200" in evidence


def test_matched_child_exit_flips_dead_after_grace(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[200])
    fake.add_pid(200, cmdline="bash -c long-build release > build.log 2>&1")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release > build.log 2>&1", clock)

    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING  # tracked now

    fake.remove_pid(200)
    clock.advance(1.0)
    verdict, _ = oracle.check_tool(100, tool)
    assert verdict == VERDICT_UNKNOWN  # inside the exit grace

    clock.advance(CHILD_EXIT_GRACE_SECS + 1.0)
    verdict, evidence = oracle.check_tool(100, tool)
    assert verdict == VERDICT_DEAD
    assert "exited" in evidence


def _shared_runtime(fake: FakeProc, sessions: int) -> None:
    """Runtime 100 with *sessions* other sessions' shells beside session 200's."""
    others = list(range(1000, 1000 + sessions))
    fake.add_pid(100, children=[200, *others])
    fake.add_pid(200, children=[201])
    fake.add_pid(201, cmdline="bash -c long-build release > build.log 2>&1")
    for pid in others:
        fake.add_pid(pid, cmdline="bash -c sleep 600")


@pytest.mark.usefixtures("runtime_fabric_on")  # the upward ancestry read is the fabric's
def test_a_tracked_child_check_reads_no_other_sessions_processes(tmp_path, monkeypatch):
    """Once matched, a check reads the child's own ancestry, never the runtime's whole
    tree: on a runtime 300 workers share, each check would otherwise read every other
    worker's processes, and every check of every worker does."""
    from kiro_crew.acp import liveness_proc

    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _shared_runtime(fake, sessions=50)
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release > build.log 2>&1", clock)
    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING  # matched by the walk

    reads: list[str] = []
    real_read = liveness_proc._read_text
    monkeypatch.setattr(
        liveness_proc, "_read_text", lambda path: reads.append(path) or real_read(path)
    )
    clock.advance(1.0)
    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING
    others = {f"/proc/{pid}/" for pid in range(1000, 1050)}
    assert reads and not [p for p in reads if any(o in p for o in others)]


@pytest.mark.parametrize("change", ["exits", "reparented", "stays"])
def test_a_tracked_child_reads_alive_exactly_when_the_whole_tree_walk_would(tmp_path, change):
    """The ancestry read answers what membership in the runtime's tree answered."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _shared_runtime(fake, sessions=3)
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release > build.log 2>&1", clock)
    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING
    if change == "exits":
        fake.remove_pid(201)
    elif change == "reparented":
        fake.add_pid(200, children=[])  # its parent died; 201 now hangs off init
    # What the whole-tree walk answered: a live stat, and a place in the tree.
    stat = read_pid_stat(str(fake.root), 201)
    in_tree = stat is not None and 201 in iter_descendants(str(fake.root), 100)
    clock.advance(CHILD_EXIT_GRACE_SECS + 1.0)
    oracle.check_tool(100, tool)  # starts the exit grace when gone
    clock.advance(CHILD_EXIT_GRACE_SECS + 1.0)
    verdict, _ = oracle.check_tool(100, tool)
    assert in_tree is (change == "stays")
    assert (verdict == VERDICT_WORKING) is in_tree
    assert (verdict == VERDICT_DEAD) is not in_tree


def test_zombie_child_is_not_working(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[200])
    fake.add_pid(200, state="Z", cmdline="bash -c long-build release")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release", clock)

    verdict, _ = oracle.check_tool(100, tool)
    assert verdict == VERDICT_UNKNOWN  # zombie never matches as alive


def test_no_matching_child_is_unknown(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[200])
    fake.add_pid(200, cmdline="some-unrelated-daemon --serve")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release > build.log 2>&1", clock)

    verdict, evidence = oracle.check_tool(100, tool)
    assert verdict == VERDICT_UNKNOWN
    assert "no matching" in evidence


# ── Command matching against the cached JSON rendering ──
#
# The dispatch layer caches a dict tool input as its indented JSON rendering,
# redacted, and that string is what ``ToolCallState.command`` carries. The child
# runs the command TEXT (``bash -c <command>``), so a match key taken from the
# rendering must be taken from the decoded ``command`` value: in the rendering a
# newline is the two characters ``\n``, and a fragment cut at the backslash
# begins with a stray ``n`` that no real cmdline contains.

_MULTI_LINE_LONGEST_LAST = (
    "echo start\n"
    "for i in $(seq 1 20); do sleep 15; done; echo this-line-is-longer-than-the-first-one-on-purpose"
)
_MULTI_LINE_LONGEST_FIRST = (
    "echo this-first-line-is-deliberately-the-longest-one-here\n"
    "for i in $(seq 1 20); do sleep 15; done"
)
_SINGLE_LINE = "for i in $(seq 1 20); do sleep 15; done; echo this-line-is-longer-than-the-first-one-on-purpose"


def _cached_shell_input(command: str) -> str:
    """*command* exactly as the dispatch layer caches it for the oracle."""
    return _redact(_dumps_degraded({"command": command, "summary": "probe"}, indent=2))


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param(
            _MULTI_LINE_LONGEST_LAST,
            "for i in $(seq 1 20); do sleep 15; done; echo this-line-is-longer-than-the-first-one-on-purpose",
            id="multi-line-longest-line-not-first",
        ),
        pytest.param(
            _MULTI_LINE_LONGEST_FIRST,
            "echo this-first-line-is-deliberately-the-longest-one-here",
            id="multi-line-longest-line-first",
        ),
        pytest.param(_SINGLE_LINE, _SINGLE_LINE, id="single-line"),
    ],
)
def test_match_fragment_is_a_line_of_the_decoded_command(command, expected):
    """The fragment is a verbatim line of the command, whichever line is longest.

    Every fragment must be a substring of the child's real cmdline, which
    carries the command text with its newlines intact.
    """
    fragment = match_fragment(_cached_shell_input(command))

    assert fragment == expected
    assert fragment in "bash -c " + command


def test_redaction_marker_inside_the_rendering_still_splits_the_fragment():
    """A redacted span never reaches the fragment: the child's cmdline holds the
    real bytes, so the key is taken from the text on either side of the marker."""
    cached = (
        '{\n  "command": "curl -H \\"Authorization: [REDACTED: credential]\\" '
        'https://example.invalid/results; sleep 300",\n  "summary": "probe"\n}'
    )
    child = 'bash -c curl -H "Authorization: Bearer real-token-value" https://example.invalid/results; sleep 300'

    fragment = match_fragment(cached)

    assert fragment == "https://example.invalid/results; sleep 300"
    assert fragment in child


def test_argv_list_command_keeps_the_rendering_wide_split():
    """A ``command`` that is not a string (an argv array) has no text to decode,
    so the rendering itself is fragmented, as for any plain-text input."""
    cached = _dumps_degraded(
        {"command": ["bash", "-lc", "long-build release > build.log 2>&1"]}, indent=2
    )

    assert match_fragment(cached) == "long-build release > build.log 2>&1"


def test_multi_line_command_cached_as_json_matches_its_live_shell_child(tmp_path):
    """End to end: a running multi-line command whose longest line is not its
    first is WORKING, not ``no matching shell child``."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[200], cmdline="kiro-cli acp")
    fake.add_pid(200, cmdline="bash -c " + _MULTI_LINE_LONGEST_LAST)
    oracle = _oracle(fake, clock)
    tool = _shell_tool(_cached_shell_input(_MULTI_LINE_LONGEST_LAST), clock)

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_WORKING, evidence
    assert "200" in evidence


def test_a_lookalike_sharing_only_the_program_name_is_not_bound(tmp_path):
    """Decoding serves the fragment key alone. The program-name key stays cut
    from the rendering, where it reads nothing, so a JSON-rendered input never
    binds a sibling's child of the same interpreter: under a shared runtime that
    child's exit would read as this command's death and cancel a healthy turn."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[200], cmdline="kiro-cli acp")
    fake.add_pid(200, cmdline="python3 -m pytest test/test_other_thing.py -n0")
    oracle = _oracle(fake, clock)
    tool = _shell_tool(
        _cached_shell_input("python3 tools/update_index.py --rebuild --quiet"), clock
    )

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert evidence == "no matching shell child", evidence


# ── The never-matched fork: absent child vs unrecognized live child ──

# Dating a process against its dispatch needs the platform tick rate, which does
# not exist off Linux (Windows has no os.sysconf, and no /proc for the oracle to
# read either). There the attribution fails open, so these start-time cases have
# nothing to assert; the fail-open itself is pinned by
# ``test_no_tick_rate_fails_open_instead_of_claiming_absence``, which runs
# everywhere.
_needs_tick_rate = pytest.mark.skipif(
    not hasattr(os, "sysconf"),
    reason=(
        "start-time attribution needs SC_CLK_TCK: without os.sysconf"
        " platform_compat_runtime.process_start_boot_secs answers None and the oracle"
        " fails open; fail-open covered separately"
    ),
)


def _hz() -> int:
    return os.sysconf("SC_CLK_TCK")


def _old_pid(fake: FakeProc, pid: int, **kw) -> None:
    """A descendant that started LONG before any tool dispatch.

    ``FakeProc.add_pid`` defaults to a huge starttime so a process reads as
    "started after dispatch" on any host HZ; these tests need the opposite, so
    the starttime is 0 ticks, i.e. boot second 0.
    """
    fake.add_pid(pid, starttime=0.0, **kw)


def test_no_tick_rate_fails_open_instead_of_claiming_absence(tmp_path, monkeypatch):
    """Off Linux the attribution is unavailable, and that must read as unknown.

    ``os.sysconf`` is missing on Windows (AttributeError, not OSError). Every
    descendant then reads as possibly this tool's, so the absence tag cannot fire.
    """
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[201], cmdline="kiro-cli acp")
    _old_pid(fake, 201, cmdline="python -m kiro_crew.mcp_gateway.stub --server github")
    monkeypatch.setattr(liveness, "process_start_boot_secs", lambda _ticks: None)
    oracle = _oracle(fake, clock)
    tool = _shell_tool("ls /some/dir | grep needle | wc -l", clock)

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert evidence == "no matching shell child", evidence


def test_tick_rate_lookup_survives_a_platform_without_sysconf(monkeypatch):
    """The helper answers None rather than raising where os.sysconf is absent."""
    monkeypatch.delattr(os, "sysconf", raising=False)

    assert liveness.process_start_boot_secs(12345.0) is None


@_needs_tick_rate
def test_absent_shell_child_is_tagged_when_every_descendant_predates_dispatch(tmp_path):
    """The sub-second command whose result frame was lost.

    The child is gone before the first look, so matched-then-gone cannot fire; only
    older MCP stubs remain, which shows nothing was started for this tool.
    """
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[201, 202], cmdline="kiro-cli acp")
    _old_pid(fake, 201, cmdline="python -m kiro_crew.mcp_gateway.stub --server github")
    _old_pid(fake, 202, cmdline="python -m kiro_crew.mcp_gateway.stub --server slack")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("ls /some/dir | grep needle | wc -l", clock)
    clock.advance(61.0)  # first look lands after the tool-idle threshold

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN  # inferred absence is never a kill
    assert evidence.startswith(EVIDENCE_SHELL_CHILD_ABSENT), evidence


def test_unmatched_but_young_descendant_keeps_the_full_window(tmp_path):
    """The match heuristic missing live work must NOT read as absence.

    A shell command that exec'd away (or whose cached input was redacted past
    any usable fragment) leaves a descendant started after the dispatch. That is
    the case build-scale forbearance exists for, so it keeps the plain evidence.
    """
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[201, 300], cmdline="kiro-cli acp")
    _old_pid(fake, 201, cmdline="python -m kiro_crew.mcp_gateway.stub --server github")
    fake.add_pid(300, cmdline="/opt/vendor/bin/opaque-worker --serve")  # young
    oracle = _oracle(fake, clock)
    tool = _shell_tool("[REDACTED-CREDENTIAL] x", clock)

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert not evidence.startswith(EVIDENCE_SHELL_CHILD_ABSENT), evidence


def test_readable_but_empty_tree_is_an_absent_child(tmp_path):
    """A runtime with no MCP servers has no descendants at all, and its child
    list still reads (as empty) — which IS evidence: nothing is running, so the
    tag must fire rather than falling back to the full window."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, cmdline="kiro-cli acp")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("ls /some/dir | grep needle | wc -l", clock)

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(EVIDENCE_SHELL_CHILD_ABSENT), evidence


def test_unreadable_child_list_keeps_the_full_window(tmp_path):
    """An unobservable tree is not an absent child.

    Without a readable ``/proc/<pid>/task/<tid>/children`` (no procfs, a kernel
    without CONFIG_PROC_CHILDREN, a sandbox that hides the subtree) the walk
    returns the runtime alone — the same shape as a genuinely empty tree, so
    absence must not be claimed from it.
    """
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, cmdline="kiro-cli acp")
    (fake.root / "100" / "task" / "100" / "children").unlink()
    oracle = _oracle(fake, clock)
    tool = _shell_tool("ls /some/dir | grep needle | wc -l", clock)

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert not evidence.startswith(EVIDENCE_SHELL_CHILD_ABSENT), evidence


def test_every_production_dispatch_answers_both_attribution_fields():
    """Drift ratchet: both attribution inputs fail OPEN when omitted.

    An omitted ``dispatch_boot_ts`` or ``dispatch_parked_secs`` fails nowhere else,
    so every production ``ToolCallState`` passes both (0.0 means "cannot park").
    """
    import ast

    import kiro_crew.acp.liveness as liveness_mod

    required = {"dispatch_boot_ts", "dispatch_parked_secs"}
    package_root = Path(liveness_mod.__file__).resolve().parents[1]
    sites: list[tuple[str, int, set[str]]] = []
    for path in package_root.rglob("*.py"):
        if "/tests/" in path.as_posix():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "ToolCallState(" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "ToolCallState":
                passed = {kw.arg for kw in node.keywords if kw.arg}
                sites.append((path.name, node.lineno, required - passed))

    assert sites, "no production ToolCallState construction found - the ratchet has gone blind"
    missing = [(name, line, sorted(gap)) for name, line, gap in sites if gap]
    assert not missing, f"dispatch sites not answering an attribution field: {missing}"


def test_every_production_dispatch_wires_the_trusted_wait_identity():
    """The wait contract is selected by ``mcp_server_name`` + ``tool_name``, which
    default to empty (fail-closed). A dispatch site that forgets to pass them
    silently loses the contract and badges a healthy wait, so every production
    ``ToolCallState`` construction must answer both."""
    import ast

    import kiro_crew.acp.liveness as liveness_mod

    required = {"mcp_server_name", "tool_name"}
    package_root = Path(liveness_mod.__file__).resolve().parents[1]
    sites: list[tuple[str, int, set[str]]] = []
    for path in package_root.rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "ToolCallState(" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "ToolCallState":
                passed = {kw.arg for kw in node.keywords if kw.arg}
                sites.append((path.name, node.lineno, required - passed))

    assert len(sites) >= 2, "expected the main-agent and sub-agent dispatch sites"
    missing = [(name, line, sorted(gap)) for name, line, gap in sites if gap]
    assert not missing, f"dispatch sites not wiring the wait identity: {missing}"


@pytest.mark.parametrize(
    ("trusted", "expected"),
    [(True, "oracle"), (False, "")],
)
def test_main_dispatch_names_the_server_only_from_a_trusted_identity(
    monkeypatch, trusted, expected
):
    """The main handle stamps ``mcp_server_name`` onto the in-flight call ONLY when
    the event's identity is provenance-verified. The construction-site ratchet
    above checks that the keyword is passed; this pins its VALUE, so an unverified
    frame cannot select the wait contract by naming a server."""
    import asyncio
    import time
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.acp import session_handle as sh
    from kiro_crew.acp.types import (
        EVENT_TOOL_CALL,
        METHOD_SESSION_UPDATE,
        AcpEvent,
        JsonRpcMessage,
    )

    event = AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id="c1",
        title="wait",
        tool_name="wait",
        mcp_server_name="oracle",
        mcp_identity_trusted=trusted,
    )
    monkeypatch.setattr(sh, "parse_session_update", lambda *_a, **_k: [event])
    rt = MagicMock()
    rt._last_activity = time.monotonic()
    rt.pid = None
    rt.acp_backend = "kiro"
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    rt.send_request = AsyncMock(return_value=1)
    handle = sh.AcpSessionHandle("sA", asyncio.Queue(), rt)

    handle._handle_update(
        JsonRpcMessage(
            method=METHOD_SESSION_UPDATE,
            params={
                "sessionId": "sA",
                "update": {"sessionUpdate": "tool_call", "toolCallId": "c1"},
            },
        )
    )

    assert handle._inflight_tool is not None
    assert handle._inflight_tool.mcp_server_name == expected


def test_missing_boot_stamp_keeps_the_full_window(tmp_path):
    """No boot-clock stamp, no absence claim.

    ``boottime_now()`` answers None where the clock is unavailable, so every
    descendant reads as possibly-this-tool's and the window is untouched.
    """
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[201], cmdline="kiro-cli acp")
    _old_pid(fake, 201, cmdline="python -m kiro_crew.mcp_gateway.stub --server github")
    oracle = _oracle(fake, clock)
    tool = ToolCallState(
        title="bash",
        command="ls /some/dir | grep needle | wc -l",
        dispatch_ts=clock.t,
        dispatch_boot_ts=None,
        is_shell=True,
    )

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert not evidence.startswith(EVIDENCE_SHELL_CHILD_ABSENT), evidence


@_needs_tick_rate
def test_a_suspend_after_dispatch_does_not_disown_a_live_child(tmp_path):
    """A host suspend must not age a live child out of its dispatch.

    ``/proc`` uses the boot clock, which counts suspend; ``time.monotonic()`` does
    not, so both sides read the boot clock. Here the host suspends 300s after the
    child spawns (uptime 5001 -> 5301, monotonic unmoved).
    """
    hz = _hz()
    clock = _Clock()  # monotonic: unmoved by the suspend
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[201, 300], cmdline="kiro-cli acp")
    _old_pid(fake, 201, cmdline="python -m kiro_crew.mcp_gateway.stub --server github")
    fake.add_pid(300, cmdline="bash -c long-build release", starttime=5001.0 * hz)
    (fake.root / "uptime").write_text("5301.00 9000.00\n")  # boot clock after resume
    oracle = _oracle(fake, clock)
    tool = ToolCallState(
        title="bash",
        command="long-build release",
        dispatch_ts=clock.t,
        dispatch_boot_ts=5000.0,
        is_shell=True,
    )

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_WORKING, evidence
    assert "300" in evidence


@_needs_tick_rate
def test_zombie_only_tree_is_absent_not_live(tmp_path):
    """A zombie is the exited child, not a running one.

    The reaped-but-not-yet-collected shell child must not buy the full window
    back: zombies are skipped, so the tree reads as having no live descendant
    started since dispatch.
    """
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[201, 300], cmdline="kiro-cli acp")
    _old_pid(fake, 201, cmdline="python -m kiro_crew.mcp_gateway.stub --server github")
    fake.add_pid(300, state="Z", cmdline="bash -c ls /some/dir | grep needle | wc -l")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("ls /some/dir | grep needle | wc -l", clock)

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(EVIDENCE_SHELL_CHILD_ABSENT), evidence


def test_live_matched_child_still_wins_over_the_absence_test(tmp_path):
    """The absence pass must not disturb the WORKING path: a matched live child
    is still WORKING even though its older siblings fill the tree."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[201, 300], cmdline="kiro-cli acp")
    _old_pid(fake, 201, cmdline="python -m kiro_crew.mcp_gateway.stub --server github")
    fake.add_pid(300, cmdline="bash -c long-build release > build.log 2>&1")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release > build.log 2>&1", clock)

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_WORKING
    assert "300" in evidence


@_needs_tick_rate
def test_a_stamp_taken_late_still_owns_its_child(tmp_path):
    """A frame queued behind an approval must not disown its child.

    The stamp is taken when the frame is processed, so the child can predate it; the
    window opens by the measured park. Here: 150s parked, child at boot 4900, stamp
    at 5000, inside the 10s + 150s window.
    """
    hz = _hz()
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[201, 300], cmdline="kiro-cli acp")
    _old_pid(fake, 201, cmdline="python -m kiro_crew.mcp_gateway.stub --server github")
    fake.add_pid(300, cmdline="/opt/vendor/bin/opaque-worker", starttime=4900.0 * hz)
    oracle = _oracle(fake, clock)
    tool = ToolCallState(
        title="bash",
        command="[REDACTED-CREDENTIAL] x",  # nothing matchable survives
        dispatch_ts=clock.t,
        dispatch_boot_ts=5000.0,
        dispatch_parked_secs=150.0,
        is_shell=True,
    )

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert not evidence.startswith(EVIDENCE_SHELL_CHILD_ABSENT), evidence


@_needs_tick_rate
def test_matching_but_older_child_vetoes_the_absence_claim(tmp_path):
    """A live process that looks like the command is not evidence of absence.

    A child older than its stamp (the loop can park on an approval) is refused as a
    match, since it may be a lookalike, but keeps the full window.
    """
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[201, 300], cmdline="kiro-cli acp")
    _old_pid(fake, 201, cmdline="python -m kiro_crew.mcp_gateway.stub --server github")
    _old_pid(fake, 300, cmdline="bash -c long-build release > build.log 2>&1")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release > build.log 2>&1", clock)

    verdict, evidence = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN
    assert not evidence.startswith(EVIDENCE_SHELL_CHILD_ABSENT), evidence


@_needs_tick_rate
def test_pre_existing_lookalike_is_still_rejected_as_a_match(tmp_path):
    """Start-time attribution moved into a helper — the lookalike guard it came
    from must keep rejecting a matching process that predates the dispatch."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    _old_pid(fake, 100, children=[200], cmdline="kiro-cli acp")
    _old_pid(fake, 200, cmdline="bash -c long-build release > build.log 2>&1")
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release > build.log 2>&1", clock)

    verdict, _ = oracle.check_tool(100, tool)

    assert verdict == VERDICT_UNKNOWN  # matching cmdline, but it predates us


def test_stuck_input_detected_on_flat_tty_blocked_child(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[200])
    fake.add_pid(200, cmdline="bash -c ssh remote-host uptime", wchan="n_tty_read", io_bytes=500)
    fake.set_blocked_read(200, 3, "/dev/tty")
    oracle = _oracle(fake, clock, sample_min=1.0)
    tool = _shell_tool("ssh remote-host uptime", clock)

    # First check: matches + baseline sample (cannot claim flat yet).
    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING
    # Second check past sample interval, counters unchanged → flat + tty-blocked.
    clock.advance(2.0)
    verdict, evidence = oracle.check_tool(100, tool)
    assert verdict == VERDICT_STUCK_INPUT
    assert "stuck_input" in evidence and "/dev/tty" in evidence


def _pipeline(tmp_path, *, writer_flags: str | None, producer_on_tty: bool = False):
    """``sleep 70 | cat``: 300 writes pipe:[777], 301 is blocked reading it on fd 0."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[200])
    fake.add_pid(200, cmdline="bash -c sleep 70 | cat", children=[300, 301], io_bytes=500)
    fake.add_pid(300, cmdline="sleep 70", io_bytes=0)
    fake.add_pid(301, cmdline="cat", wchan="pipe_read", io_bytes=0)
    fake.set_blocked_read(301, 0, "pipe:[777]")
    if writer_flags is not None:
        (fake.root / "300" / "fd" / "1").symlink_to("pipe:[777]")
        (fake.root / "300" / "fdinfo").mkdir()
        (fake.root / "300" / "fdinfo" / "1").write_text(f"pos:\t0\nflags:\t{writer_flags}\n")
    if producer_on_tty:  # e.g. ``ssh host cmd | cat`` prompting for a password
        (fake.root / "300" / "wchan").write_text("n_tty_read")
        fake.set_blocked_read(300, 3, "/dev/tty")
    oracle = _oracle(fake, clock, sample_min=1.0)
    tool = _shell_tool("sleep 70 | cat", clock)
    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING
    clock.advance(2.0)
    return oracle.check_tool(100, tool)


@pytest.mark.parametrize("flags", ["01", "02", "0100001"])  # O_WRONLY, O_RDWR, +O_LARGEFILE
def test_pipe_reader_with_live_writer_is_a_producer_wait_not_stuck(tmp_path, flags):
    verdict, evidence = _pipeline(tmp_path, writer_flags=flags)
    assert verdict == VERDICT_WORKING, evidence


def test_producer_blocked_on_tty_behind_a_pipe_reader_is_still_stuck(tmp_path):
    verdict, evidence = _pipeline(tmp_path, writer_flags="01", producer_on_tty=True)
    assert verdict == VERDICT_STUCK_INPUT
    assert "pid 300" in evidence and "/dev/tty" in evidence


def test_pipe_reader_without_a_writer_is_still_stuck_input(tmp_path):
    verdict, evidence = _pipeline(tmp_path, writer_flags=None)
    assert verdict == VERDICT_STUCK_INPUT
    assert "pipe:[777]" in evidence


def test_pipe_held_only_for_reading_is_not_a_writer(tmp_path):
    verdict, _ = _pipeline(tmp_path, writer_flags="0100000")  # O_RDONLY | O_LARGEFILE
    assert verdict == VERDICT_STUCK_INPUT


def test_socket_blocked_child_is_not_stuck(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[200])
    # wchan wait_woken but blocked fd is a SOCKET → network wait, not stuck.
    fake.add_pid(200, cmdline="bash -c curl https://big-download", wchan="wait_woken", io_bytes=500)
    fake.set_blocked_read(200, 4, "socket:[5555]")
    oracle = _oracle(fake, clock, sample_min=1.0)
    tool = _shell_tool("curl https://big-download", clock)

    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING
    clock.advance(2.0)
    verdict, _ = oracle.check_tool(100, tool)
    assert verdict == VERDICT_WORKING  # live child, no stuck evidence


# ── Wait tool declared duration ──────────────────────────────────────────────


def test_wait_tool_working_until_declared_duration(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100)
    oracle = _oracle(fake, clock)
    tool = ToolCallState(
        title="wait",
        command='{"seconds": 300, "reason": "poll"}',
        dispatch_ts=clock.t,
        is_shell=False,
        tool_name="wait",
        mcp_server_name="kirocrew-core",
    )

    clock.advance(299.0)
    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING
    clock.advance(300.0)  # past 300 + 120 slack
    assert oracle.check_tool(100, tool)[0] == VERDICT_UNKNOWN


@pytest.mark.parametrize(
    "tool_name",
    ["wait", "kirocrew-core___wait", "mcp__kirocrew-core__wait"],
)
def test_a_server_qualified_wait_name_selects_the_contract(tmp_path, tool_name):
    """kiro-cli may server-qualify the trusted tool name, so every qualified
    spelling of the core ``wait`` must still select the contract."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100)
    oracle = _oracle(fake, clock)
    tool = ToolCallState(
        title="Waiting for CI",
        command='{"seconds": 300}',
        dispatch_ts=clock.t,
        is_shell=False,
        tool_name=tool_name,
        mcp_server_name="kirocrew-core",
    )
    clock.advance(60.0)
    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING


@pytest.mark.parametrize(
    ("title", "tool_name", "server"),
    [
        pytest.param("wait_for_ci", "wait_for_ci", "third-party", id="other-tool-wait-title"),
        pytest.param("wait", "wait_for_ci", "third-party", id="other-tool-exact-wait-title"),
        pytest.param("wait", "wait", "third-party", id="wait-on-another-server"),
        pytest.param("wait", "wait", "", id="unverified-identity"),
        pytest.param("wait", "monitor_start", "kirocrew-core", id="other-core-tool"),
        pytest.param("wait", "do_wait", "kirocrew-core", id="single-underscore-suffix"),
    ],
)
def test_the_oracle_wait_contract_is_selected_by_identity_not_title(
    tmp_path, title, tool_name, server
):
    """The title is model-authored prose, so a call that is not the trusted
    kirocrew-core ``wait`` must not read WORKING from a wait-shaped title and a
    ``seconds`` argument."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100)
    oracle = _oracle(fake, clock)
    tool = ToolCallState(
        title=title,
        command='{"seconds": 1800}',
        dispatch_ts=clock.t,
        is_shell=False,
        tool_name=tool_name,
        mcp_server_name=server,
    )
    clock.advance(60.0)
    _verdict, evidence = oracle.check_tool(100, tool)
    assert "wait tool declared" not in evidence


# ── MCP tool + model-wait movement sampling ──────────────────────────────────


def test_mcp_tool_moving_counters_working(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[300], io_bytes=1000)
    fake.add_pid(300, cmdline="node mcp-server.js", io_bytes=2000)
    oracle = _oracle(fake, clock, sample_min=1.0)
    tool = ToolCallState(title="ReadInternalWebsites", command="{}", dispatch_ts=clock.t)

    assert oracle.check_tool(100, tool)[0] == VERDICT_UNKNOWN  # baseline sample
    fake.set_io(300, 9000)
    clock.advance(2.0)
    verdict, _ = oracle.check_tool(100, tool)
    assert verdict == VERDICT_WORKING


@requires_symlinks
def test_mcp_tool_flat_with_runtime_backend_socket_is_tagged_established_flat(tmp_path):
    """A genuinely flat tool subtree whose RUNTIME process holds an established
    backend socket is the LLM-turn-inside-a-tool shape (e.g. use_subagent
    wrapping a model turn) → UNKNOWN with the established_flat tag so the
    caller narrows the window to the model-silent budget.

    Requires positive tool-identity attribution: tool_name must be a known
    model-wrapping tool (use_subagent) for the tag to apply."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    fake.add_socket_fd(100, 7, "31337")
    fake.set_net_tcp(100, ["31337"])
    oracle = _oracle(fake, clock, sample_min=1.0)
    # tool_name="use_subagent" → positive model-wrapping attribution
    tool = ToolCallState(
        title="use_subagent", command="{}", dispatch_ts=clock.t, tool_name="use_subagent"
    )

    verdict, evidence = oracle.check_tool(100, tool)
    assert verdict == VERDICT_UNKNOWN  # baseline sample — never tagged
    assert not evidence.startswith(EVIDENCE_ESTABLISHED_FLAT)
    clock.advance(2.0)
    verdict, evidence = oracle.check_tool(100, tool)
    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(EVIDENCE_ESTABLISHED_FLAT)


@requires_symlinks
def test_mcp_tool_flat_ordinary_tool_with_runtime_socket_not_tagged(tmp_path):
    """A quiet ordinary MCP tool is not tagged established_flat by a runtime socket.

    The runtime may always hold a model keepalive socket; only a tool_name in
    _MODEL_WRAPPING_TOOLS gets the 15-min budget, others keep mcp_subtree_flat (1h).
    """
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    # Runtime holds a persistent backend socket (model-service keepalive)
    fake.add_socket_fd(100, 7, "31337")
    fake.set_net_tcp(100, ["31337"])
    oracle = _oracle(fake, clock, sample_min=1.0)
    # tool_name="" → no model-wrapping attribution; plain MCP call
    tool = ToolCallState(
        title="ReadInternalWebsites", command="{}", dispatch_ts=clock.t, tool_name=""
    )

    oracle.check_tool(100, tool)  # baseline
    clock.advance(2.0)
    verdict, evidence = oracle.check_tool(100, tool)
    assert verdict == VERDICT_UNKNOWN
    # Must NOT be tagged established_flat for a non-model-wrapping tool
    assert not evidence.startswith(
        EVIDENCE_ESTABLISHED_FLAT
    ), "established_flat must not fire for a tool without model-wrapping attribution"
    assert "mcp subtree flat" in evidence


@requires_symlinks
def test_mcp_tool_flat_without_runtime_socket_keeps_plain_evidence(tmp_path):
    """A quiet MCP tool with no established socket on the runtime process keeps
    the untagged flat evidence — the full build-scale tool windows apply. Also
    covers the socket-on-a-DESCENDANT case: an MCP server blocked on its own
    remote call must not read as an LLM wait."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[300], io_bytes=1000)
    fake.add_pid(300, cmdline="node mcp-server.js", io_bytes=2000)
    fake.set_net_tcp(100, [])  # runtime itself: no established sockets
    # The DESCENDANT holds an established socket (its own remote call) — this
    # must NOT trigger the tag; only the runtime's own backend connection is
    # LLM-wait evidence.
    fake.add_socket_fd(300, 7, "555")
    fake.set_net_tcp(300, ["555"])
    oracle = _oracle(fake, clock, sample_min=1.0)
    tool = ToolCallState(title="ReadInternalWebsites", command="{}", dispatch_ts=clock.t)

    oracle.check_tool(100, tool)  # baseline
    clock.advance(2.0)
    verdict, evidence = oracle.check_tool(100, tool)
    assert verdict == VERDICT_UNKNOWN
    assert not evidence.startswith(EVIDENCE_ESTABLISHED_FLAT)
    assert "mcp subtree flat" in evidence


@requires_symlinks
def test_mcp_tool_baseline_sample_never_tagged(tmp_path):
    """The first (baseline) tick reports "sampling" — no real flatness delta
    exists yet, so the established_flat tag must not fire even with a live
    backend socket on the runtime."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    fake.add_socket_fd(100, 7, "31337")
    fake.set_net_tcp(100, ["31337"])
    oracle = _oracle(fake, clock, sample_min=1.0)
    tool = ToolCallState(title="use_subagent", command="{}", dispatch_ts=clock.t)

    verdict, evidence = oracle.check_tool(100, tool)
    assert verdict == VERDICT_UNKNOWN
    assert "sampling" in evidence
    assert not evidence.startswith(EVIDENCE_ESTABLISHED_FLAT)


def test_model_wait_bytes_flowing_working(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    oracle = _oracle(fake, clock, sample_min=1.0)

    assert oracle.check_model_wait(100)[0] == VERDICT_UNKNOWN  # baseline
    fake.set_io(100, 5000)
    clock.advance(2.0)
    verdict, evidence = oracle.check_model_wait(100)
    assert verdict == VERDICT_WORKING
    assert "backend activity" in evidence


def test_model_wait_flat_no_socket_is_dead(tmp_path):
    """Flat counters + no established backend socket = the done-but-lost-frame
    wedge signature → DEAD (probed immediately, non-lethally)."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    fake.set_net_tcp(100, [])  # no established sockets
    oracle = _oracle(fake, clock, sample_min=1.0)

    oracle.check_model_wait(100)  # baseline
    clock.advance(2.0)
    verdict, evidence = oracle.check_model_wait(100)
    assert verdict == VERDICT_DEAD
    assert "no established backend socket" in evidence


def _first_tcp_read_skips_the_rows(monkeypatch) -> list[str]:
    """From now on, the first read of a ``net/tcp`` table answers its header alone:
    the pass that skipped a live row. Returns the paths read."""
    from kiro_crew.acp import liveness_proc

    real_read_text = liveness_proc._read_text
    reads: list[str] = []

    def read_text(path: str) -> str | None:
        text = real_read_text(path)
        if path.endswith(f"{os.sep}net{os.sep}tcp") or path.endswith("/net/tcp"):
            reads.append(path)
            if len(reads) == 1 and text is not None:
                return text.splitlines(keepends=True)[0]
        return text

    monkeypatch.setattr(liveness_proc, "_read_text", read_text)
    return reads


def test_model_wait_socket_a_first_pass_skipped_is_not_dead(tmp_path, monkeypatch):
    """One pass over /proc/<pid>/net/tcp can skip a live row; DEAD is acted on at
    once, so a held socket the first pass did not find is read again."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    monkeypatch.setattr(liveness, "socket_inodes", lambda proc, pid: {"31337"})
    fake.set_net_tcp(100, ["31337"])
    oracle = _oracle(fake, clock, sample_min=1.0)

    oracle.check_model_wait(100)  # baseline
    reads = _first_tcp_read_skips_the_rows(monkeypatch)
    clock.advance(2.0)
    verdict, evidence = oracle.check_model_wait(100)
    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(EVIDENCE_ESTABLISHED_FLAT)
    assert len(reads) == 2


def test_model_wait_held_socket_never_established_is_dead_after_the_last_pass(
    tmp_path, monkeypatch
):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    monkeypatch.setattr(liveness, "socket_inodes", lambda proc, pid: {"31337"})
    fake.set_net_tcp(100, [])
    oracle = _oracle(fake, clock, sample_min=1.0)

    oracle.check_model_wait(100)  # baseline
    reads = _first_tcp_read_skips_the_rows(monkeypatch)
    clock.advance(2.0)
    verdict, evidence = oracle.check_model_wait(100)
    assert verdict == VERDICT_DEAD
    assert "no established backend socket" in evidence
    assert len(reads) == liveness._NET_TCP_PASSES


def test_model_wait_flat_no_socket_on_a_shared_tree_is_unknown(tmp_path):
    """Two sessions on one runtime: the wedge signature is tree-wide evidence,
    so it cannot name WHICH tenant lost its frame → UNKNOWN, tagged
    shared_tree, never DEAD."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    fake.set_net_tcp(100, [])  # no established sockets
    oracle = _oracle(fake, clock, sample_min=1.0, tenancy=lambda: 2)

    oracle.check_model_wait(100)  # baseline
    clock.advance(2.0)
    verdict, evidence = oracle.check_model_wait(100)
    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(EVIDENCE_SHARED_TREE)
    assert "2 sessions" in evidence


def test_model_wait_flat_no_socket_with_one_declared_tenant_is_dead(tmp_path):
    """A runtime that DECLARES a single tenant keeps the immediate verdict: its
    whole tree is that one session's, so the wedge signature is attributable."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    fake.set_net_tcp(100, [])
    oracle = _oracle(fake, clock, sample_min=1.0, tenancy=lambda: 1)

    oracle.check_model_wait(100)  # baseline
    clock.advance(2.0)
    assert oracle.check_model_wait(100)[0] == VERDICT_DEAD


def test_model_wait_tenancy_probe_failure_does_not_reach_dead(tmp_path):
    """An unreadable tenancy probe is absent evidence, not a declaration of
    exclusivity: it degrades the verdict instead of authorising the fast path.
    A raising probe must also not escape as an oracle error."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    fake.set_net_tcp(100, [])

    def boom() -> int:
        raise RuntimeError("runtime went away mid-probe")

    oracle = _oracle(fake, clock, sample_min=1.0, tenancy=boom)

    oracle.check_model_wait(100)  # baseline
    clock.advance(2.0)
    verdict, evidence = oracle.check_model_wait(100)
    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(EVIDENCE_SHARED_TREE)


def test_fresh_carries_the_tenancy_probe(tmp_path):
    """``fresh()`` is taken at every liveness-state boundary, so a probe it
    dropped would silently restore the unattributable DEAD mid-turn."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    fake.set_net_tcp(100, [])
    oracle = _oracle(fake, clock, sample_min=1.0, tenancy=lambda: 3).fresh()

    oracle.check_model_wait(100)  # baseline
    clock.advance(2.0)
    assert oracle.check_model_wait(100)[0] == VERDICT_UNKNOWN


@requires_symlinks
def test_model_wait_flat_with_established_socket_is_unknown_tagged(tmp_path):
    """Flat counters but an established backend connection → probably a
    non-streamed server-side think → UNKNOWN with the established_flat tag
    (the caller extends the probe window)."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    fake.add_socket_fd(100, 7, "31337")
    fake.set_net_tcp(100, ["31337"])
    oracle = _oracle(fake, clock, sample_min=1.0)

    oracle.check_model_wait(100)  # baseline
    clock.advance(2.0)
    verdict, evidence = oracle.check_model_wait(100)
    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(EVIDENCE_ESTABLISHED_FLAT)


# ── Portable model-wait fallback (no procfs) ───────────────────
#
# macOS and Windows have no ``/proc``, so the tree walk reads NO counter at all
# and the verdict was "unknown: no readable counters" — which the AcpClient's
# stale cutoff treats as reap. Absent evidence must not read as death on the
# platform most third-party backends run on.


def _no_procfs_oracle(clock: _Clock, tmp_path) -> LivenessOracle:
    """An oracle whose ``/proc`` root does not exist — i.e. any non-Linux host."""
    return LivenessOracle(str(tmp_path / "nonexistent"), now=clock, sample_min_secs=1.0)


def test_model_wait_portable_cpu_delta_is_working(tmp_path, monkeypatch):
    """A CPU delta on a live pid forgives silence where the /proc walk is blind."""
    from kiro_crew import platform_compat

    clock = _Clock()
    cpu = {"ns": 5_000_000_000}
    monkeypatch.setattr(platform_compat, "proc_cpu_nanos_for_pid", lambda _pid: cpu["ns"])
    monkeypatch.setattr(platform_compat, "pid_exists", lambda _pid: True)
    oracle = _no_procfs_oracle(clock, tmp_path)

    assert oracle.check_model_wait(100) == (VERDICT_UNKNOWN, "sampling")  # baseline
    cpu["ns"] += 250_000_000
    clock.advance(2.0)
    verdict, evidence = oracle.check_model_wait(100)
    assert verdict == VERDICT_WORKING
    assert "backend activity" in evidence


def test_model_wait_portable_flat_cpu_stays_unknown(tmp_path, monkeypatch):
    """An idle process is not evidence of work — today's cutoff is preserved."""
    from kiro_crew import platform_compat

    clock = _Clock()
    monkeypatch.setattr(platform_compat, "proc_cpu_nanos_for_pid", lambda _pid: 5_000_000_000)
    monkeypatch.setattr(platform_compat, "pid_exists", lambda _pid: True)
    oracle = _no_procfs_oracle(clock, tmp_path)

    oracle.check_model_wait(100)  # baseline
    clock.advance(2.0)
    assert oracle.check_model_wait(100)[0] == VERDICT_UNKNOWN


def test_model_wait_portable_movement_needs_a_live_pid(tmp_path, monkeypatch):
    """A moving counter for a pid that is gone must not attest to work.

    Both halves are required: the alive check alone would forgive a
    finished-but-lost-frame backend forever (a wedged process is alive too),
    trading a 90s truncation for a full-prompt-timeout hang.
    """
    from kiro_crew import platform_compat

    clock = _Clock()
    cpu = {"ns": 1_000_000_000}
    monkeypatch.setattr(platform_compat, "proc_cpu_nanos_for_pid", lambda _pid: cpu["ns"])
    monkeypatch.setattr(platform_compat, "pid_exists", lambda _pid: False)
    oracle = _no_procfs_oracle(clock, tmp_path)

    oracle.check_model_wait(100)  # baseline
    cpu["ns"] += 900_000_000
    clock.advance(2.0)
    assert oracle.check_model_wait(100)[0] == VERDICT_UNKNOWN


def test_model_wait_without_any_portable_counter_is_unknown(tmp_path, monkeypatch):
    """No counter readable anywhere → the pre-fix verdict, unchanged."""
    from kiro_crew import platform_compat

    clock = _Clock()
    monkeypatch.setattr(platform_compat, "proc_cpu_nanos_for_pid", lambda _pid: None)
    oracle = _no_procfs_oracle(clock, tmp_path)

    assert oracle.check_model_wait(100) == (VERDICT_UNKNOWN, "no readable counters")


def test_model_wait_prefers_procfs_when_it_is_readable(tmp_path, monkeypatch):
    """On Linux the portable probe is never consulted — the tree walk answers."""
    from kiro_crew import platform_compat

    def _never(_pid):
        raise AssertionError("portable probe consulted while /proc was readable")

    monkeypatch.setattr(platform_compat, "proc_cpu_nanos_for_pid", _never)
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, io_bytes=1000)
    oracle = _oracle(fake, clock, sample_min=1.0)

    oracle.check_model_wait(100)  # baseline
    fake.set_io(100, 9000)
    clock.advance(2.0)
    assert oracle.check_model_wait(100)[0] == VERDICT_WORKING


# ── Fail-safe behavior ───────────────────────────────────────────────────────


def test_missing_proc_degrades_to_unknown(tmp_path):
    clock = _Clock()
    oracle = LivenessOracle(str(tmp_path / "nonexistent"), now=clock)
    tool = ToolCallState(title="bash", command="ls", dispatch_ts=clock.t, is_shell=True)

    assert oracle.check_tool(100, tool)[0] == VERDICT_UNKNOWN
    assert oracle.check_model_wait(100)[0] == VERDICT_UNKNOWN


def test_no_pid_is_unknown(tmp_path):
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    oracle = _oracle(fake, clock)
    tool = ToolCallState(title="bash", command="ls -la /tmp", dispatch_ts=clock.t, is_shell=True)

    assert oracle.check_tool(None, tool)[0] == VERDICT_UNKNOWN
    assert oracle.check_model_wait(None)[0] == VERDICT_UNKNOWN


def test_helpers_never_raise_on_garbage(tmp_path):
    """A malformed /proc entry must degrade, never raise."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    d = fake.root / "666"
    (d / "task" / "666").mkdir(parents=True)
    (d / "stat").write_text("garbage without parens\n")
    (d / "io").write_text("nonsense\n")
    fake.add_pid(100, children=[666])
    oracle = _oracle(fake, clock)
    tool = ToolCallState(title="bash", command="whatever-cmd", dispatch_ts=clock.t, is_shell=True)

    verdict, _ = oracle.check_tool(100, tool)
    assert verdict in (VERDICT_UNKNOWN, VERDICT_WORKING)


# ── Shared offloaded-consult guard ──
#
# consult_offloaded is the single copy of the guard sequence AcpClient and
# AcpSessionHandle both delegate to. The call-site behaviors (retirement at
# boundaries, oracle generation swaps) stay pinned by test_acp_client_stale_turn.py
# and test_acp_stale_recovery.py; these tests pin the helper's own contract so a
# regression in it is attributed to the shared code, not to one caller.


class _Holder:
    """Minimal ConsultFutureHolder: just the tracked-future slot."""

    def __init__(self) -> None:
        self._consult_future: asyncio.Future[tuple[str, str]] | None = None


@pytest.mark.asyncio
async def test_consult_offloaded_refused_submission_reads_unknown(monkeypatch):
    """A refused executor job degrades to UNKNOWN — it never raises.

    The callers are silent-read polls and watchdog ticks: an executor shut
    down during teardown (or refusing thread creation under load) must read as
    an inconclusive probe, not abort the live turn with a RuntimeError.
    """
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    pool = ThreadPoolExecutor(max_workers=1)
    pool.shutdown(wait=True)
    holder = _Holder()

    verdict = await consult_offloaded(
        holder,
        lambda: (VERDICT_WORKING, "never runs"),
        (),
        executor_factory=lambda: pool,
    )

    assert verdict == (VERDICT_UNKNOWN, "oracle offload error")
    # The failed submission left no tracked future behind to wedge the next
    # poll on "prior consult still in flight".
    assert holder._consult_future is None


@pytest.mark.asyncio
async def test_consult_offloaded_skips_while_prior_walk_is_in_flight():
    """An unfinished prior walk answers UNKNOWN without submitting again."""
    holder = _Holder()
    prior = asyncio.get_running_loop().create_future()
    holder._consult_future = prior

    verdict = await consult_offloaded(
        holder,
        lambda: (VERDICT_WORKING, "must not be submitted"),
        (),
        executor_factory=lambda: pytest.fail("submitted despite in-flight prior"),
    )

    assert verdict == (VERDICT_UNKNOWN, "prior consult still in flight")
    # The in-flight prior stays tracked; the guard did not replace it.
    assert holder._consult_future is prior
    prior.cancel()


@pytest.mark.asyncio
async def test_consult_offloaded_tracks_and_returns_the_walk_result():
    """The happy path stores the submitted future and returns its verdict."""
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        holder = _Holder()

        verdict = await consult_offloaded(
            holder,
            lambda pid: (VERDICT_WORKING, f"pid {pid} moving"),
            (42,),
            executor_factory=lambda: pool,
        )

        assert verdict == (VERDICT_WORKING, "pid 42 moving")
        assert holder._consult_future is not None
        assert holder._consult_future.done()
    finally:
        pool.shutdown(wait=True)


@pytest.mark.asyncio
async def test_consult_offloaded_consumes_a_failed_priors_exception():
    """A done-with-exception prior is consumed, then a fresh walk submitted.

    A prior that completed after a ``wait_for`` timeout detached its awaiter
    would otherwise report through ``Future.__del__`` as an unhandled-asyncio
    crash for what is an ordinary probe failure.
    """
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        holder = _Holder()
        prior: asyncio.Future[tuple[str, str]] = asyncio.get_running_loop().create_future()
        prior.set_exception(RuntimeError("walk failed after awaiter left"))
        holder._consult_future = prior

        verdict = await consult_offloaded(
            holder,
            lambda: (VERDICT_WORKING, "fresh walk"),
            (),
            executor_factory=lambda: pool,
        )

        assert verdict == (VERDICT_WORKING, "fresh walk")
        # exception() retrieved without raising == consumed.
        assert prior.exception() is not None
    finally:
        pool.shutdown(wait=True)


# ── Platform degradation: no procfs and no tree backend (Windows) ────────────


def _no_backend_oracle(tmp_path, clock: _Clock, monkeypatch) -> LivenessOracle:
    """An oracle on a host with neither ``/proc`` nor libproc.

    ``select_darwin_backend`` reads ``sys.platform`` at call time, so pinning it
    to ``win32`` with an absent proc_root yields the Windows shape on any host.
    """
    monkeypatch.setattr(liveness.sys, "platform", "win32")
    # The Toolhelp backend is pinned off: this is the no-backend shape,
    # which a Windows host still reaches when that backend is not selected.
    monkeypatch.setattr(liveness, "select_windows_backend", lambda _proc_root: None)
    return LivenessOracle(str(tmp_path / "no-proc"), now=clock, sample_min_secs=1.0)


def test_shell_tool_without_a_tree_backend_is_unknown_tagged_platform_limited(
    tmp_path, monkeypatch
):
    """No tree at all: the shell verdict is UNKNOWN and SAYS why, so the caller's
    budget — not "alive, therefore forever" and not a guessed DEAD — bounds it."""
    clock = _Clock()
    oracle = _no_backend_oracle(tmp_path, clock, monkeypatch)
    tool = _shell_tool("long-build release", clock)

    verdict, evidence = oracle.check_tool(4242, tool)
    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(liveness.EVIDENCE_PLATFORM_LIMITED)
    assert "no process-tree backend" in evidence
    # Stable across ticks: nothing can ever be matched or dated here.
    clock.advance(600.0)
    verdict, evidence = oracle.check_tool(4242, tool)
    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(liveness.EVIDENCE_PLATFORM_LIMITED)


def test_mcp_tool_without_a_tree_backend_is_unknown_tagged_platform_limited(tmp_path, monkeypatch):
    clock = _Clock()
    oracle = _no_backend_oracle(tmp_path, clock, monkeypatch)
    tool = ToolCallState(
        title="kirocrew-core___spawn_run",
        command='{"task": "x"}',
        dispatch_ts=clock.t,
        dispatch_boot_ts=clock.t,
        is_shell=False,
        tool_name="spawn_run",
    )

    verdict, evidence = oracle.check_tool(4242, tool)
    assert verdict == VERDICT_UNKNOWN
    assert evidence.startswith(liveness.EVIDENCE_PLATFORM_LIMITED)
    assert "mcp subtree unobservable" in evidence


def test_wait_tool_contract_holds_without_a_tree_backend(tmp_path, monkeypatch):
    """The declared-duration contract needs no process evidence, so the wait
    tool is WORKING on every platform for its declared span."""
    clock = _Clock()
    oracle = _no_backend_oracle(tmp_path, clock, monkeypatch)
    tool = ToolCallState(
        title="kirocrew-core___wait",
        command='{"seconds": 300}',
        dispatch_ts=clock.t,
        is_shell=False,
        tool_name="wait",
        mcp_server_name="kirocrew-core",
    )
    assert oracle.check_tool(4242, tool)[0] == VERDICT_WORKING


def test_model_wait_without_a_tree_backend_never_reads_dead(tmp_path, monkeypatch):
    """The portable probe can only forgive silence: no counter is never proof of
    death, and the caller reaps on UNKNOWN anyway."""
    clock = _Clock()
    oracle = _no_backend_oracle(tmp_path, clock, monkeypatch)
    monkeypatch.setattr(liveness.platform_compat, "proc_cpu_nanos_for_pid", lambda pid: None)
    verdict, _ = oracle.check_model_wait(4242)
    assert verdict == VERDICT_UNKNOWN
    clock.advance(30.0)
    verdict, _ = oracle.check_model_wait(4242)
    assert verdict == VERDICT_UNKNOWN


def test_a_readable_proc_tree_is_never_platform_limited(tmp_path):
    """The tag is exclusively for hosts with no tree: on ``/proc`` an unmatched
    shell keeps its existing evidence strings."""
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=[])
    oracle = _oracle(fake, clock)
    tool = _shell_tool("long-build release", clock)
    verdict, evidence = oracle.check_tool(100, tool)
    assert verdict == VERDICT_UNKNOWN
    assert not evidence.startswith(liveness.EVIDENCE_PLATFORM_LIMITED)


# ── InFlightToolTracker: the shared hand-off rule ──
#
# The one implementation both AcpSessionHandle and the sub-agent reaper use to
# answer "which tool call is judged right now". These tests pin the rule itself;
# the two callers' own tests (test_stale_watchdog_rearm.py and
# test_subagent_stall_attribution.py) pin the integration.


def _ts(title: str = "t") -> ToolCallState:
    return ToolCallState(title=title, command="{}", dispatch_ts=1.0)


def test_tracker_dispatch_makes_the_call_the_judged_one():
    tr = liveness.InFlightToolTracker()
    state = _ts()
    changed = tr.dispatch("a", state, aux="interactive-a")
    assert changed is True
    assert tr.current is state
    assert tr.current_id == "a"
    assert tr.current_aux == "interactive-a"
    assert tr.any_active is True


def test_tracker_terminal_result_for_the_judged_call_clears_it():
    tr = liveness.InFlightToolTracker()
    tr.dispatch("a", _ts())
    assert tr.result("a", terminal=True) is True
    assert tr.current is None
    assert tr.current_id == ""
    assert tr.any_active is False


def test_tracker_non_terminal_result_is_a_no_op():
    tr = liveness.InFlightToolTracker()
    state = _ts()
    tr.dispatch("a", state)
    assert tr.result("a", terminal=False) is False
    assert tr.current is state


def test_tracker_sibling_terminal_does_not_change_the_judged_call():
    """A parallel call finishing out of order must leave the judged call — and
    so the oracle baseline — untouched."""
    tr = liveness.InFlightToolTracker()
    first = _ts("first")
    second = _ts("second")
    tr.dispatch("a", first)
    tr.dispatch("b", second)  # b is now judged (newest dispatch)
    assert tr.current is second
    # a (the older sibling) finishes first: judged call is still b.
    assert tr.result("a", terminal=True) is False
    assert tr.current is second
    assert tr.current_id == "b"


def test_tracker_judged_call_falls_back_to_newest_remaining():
    tr = liveness.InFlightToolTracker()
    first = _ts("first")
    second = _ts("second")
    tr.dispatch("a", first)
    tr.dispatch("b", second)
    # b (the judged, newest) finishes: judged falls back to a, the one still open.
    assert tr.result("b", terminal=True) is True
    assert tr.current is first
    assert tr.current_id == "a"


def test_tracker_clear_drops_everything():
    tr = liveness.InFlightToolTracker()
    tr.dispatch("a", _ts())
    tr.dispatch("b", _ts())
    assert tr.clear() is True
    assert tr.current is None
    assert tr.current_id == ""
    assert tr.any_active is False
    assert tr.clear() is False  # nothing to clear a second time


def test_tracker_single_slot_shape_overwrites_on_next_dispatch():
    """The sub-agent's shape: an id-less call is judged but held in a separate
    slot (not the running set), so it never appears in ``active_calls`` and the
    next id-less dispatch overwrites it (a native child's result never reaches
    that loop, so nothing would ever pop a stored entry)."""
    tr = liveness.InFlightToolTracker()
    one = _ts("one")
    two = _ts("two")
    tr.dispatch("", one)
    assert tr.current is one
    assert tr.active_calls == {}
    assert tr.any_active is False
    tr.dispatch("", two)
    assert tr.current is two
    assert tr.active_calls == {}


def test_tracker_idless_judged_call_hands_off_on_a_terminal_result():
    """A surviving stored call plus a finished stored call and an id-less judged
    call (a native child): the agent's own terminal result drops the id-less
    judgement and the slot passes to the stored call still running, rather than
    leaving the finished child judged."""
    tr = liveness.InFlightToolTracker()
    survivor = _ts("survivor")
    finished = _ts("finished")
    child = _ts("child")
    tr.dispatch("survivor-1", survivor)
    tr.dispatch("finished-1", finished)
    tr.dispatch("", child)  # native child: judged, not stored
    assert tr.current is child
    assert set(tr.active_calls) == {"survivor-1", "finished-1"}

    changed = tr.result("finished-1", terminal=True)
    assert changed is True
    assert tr.current is survivor
    assert set(tr.active_calls) == {"survivor-1"}


def test_tracker_idless_judged_call_clears_when_nothing_remains():
    """An id-less judged call with no stored sibling clears to None on the next
    terminal result (the slot cannot be handed to anything)."""
    tr = liveness.InFlightToolTracker()
    tr.dispatch("", _ts("child"))
    changed = tr.result("stored-gone", terminal=True)
    assert changed is True
    assert tr.current is None
    assert tr.active_calls == {}


def test_tracker_bound_evicts_the_oldest_and_keeps_the_new_call():
    """At ``max_calls`` a NEW id evicts the oldest stored call, the call just
    dispatched is kept and judged, a re-dispatch under a held id evicts nothing,
    and ``evicted`` stays set until ``clear``."""
    tr = liveness.InFlightToolTracker(max_calls=2)
    tr.dispatch("a", _ts("a"))
    tr.dispatch("b", _ts("b"))
    assert tr.evicted is False
    tr.dispatch("b", _ts("b2"))
    assert list(tr.active_calls) == ["a", "b"] and tr.evicted is False
    newest = _ts("c")
    tr.dispatch("c", newest)
    assert list(tr.active_calls) == ["b", "c"]
    assert tr.current is newest and tr.evicted is True
    tr.result("b", terminal=True)
    tr.result("c", terminal=True)
    assert tr.any_active is False and tr.evicted is True
    tr.clear()
    assert tr.evicted is False


def test_tracker_without_a_bound_never_evicts():
    tr = liveness.InFlightToolTracker()
    for i in range(300):
        tr.dispatch(f"t{i}", _ts())
    assert len(tr.active_calls) == 300 and tr.evicted is False
