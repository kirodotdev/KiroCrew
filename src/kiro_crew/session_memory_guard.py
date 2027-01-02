"""Host memory guard: at critical memory, stop Crew's heaviest non-gateway tool tree.

The fast layer of ``docs/request-for-change/rfc-host-memory-guard.md`` (§4).
``ResourcePressureNotifier`` calls :func:`request` on the loop when its guard trigger
holds (critical posture; tight with PSI ``full avg10`` >= 10; or, while the memory
cgroup is out of view, the visible cgroup stalled 10% of the time since the last
sample); :func:`request` schedules one single-flight :func:`pressure_reclaim` pass,
which:

* collects every live session runtime from the session manager's map, with no skip
  of persistent or channel sessions (this pass never recycles a session), and every
  runtime that only a sub-agent's claim holds;
* walks each runtime's descendants and detached leftovers OFF the loop (those in
  its session and, on Linux, those in its own cgroup scope), never entering a
  protected pid (every runtime, warm-pool spare, companion runtime, in-flight
  launch, the gateway itself) or an MCP root, and walking through a managed agent
  harness without ever counting it in a tree;
* picks ONE tree: the largest test-runner tree (tier 1), else the largest tree
  rooted at a shell the agent process itself started (tier 2), else the largest tree
  rooted at another tool process it started (tier 3: a marked command, or an ``rg``
  the engine runs), never one under :data:`TREE_FLOOR_MB`, preferring a
  session not stopped in the last :data:`COOLDOWN_SECS`; the trees of a runtime
  whose scope is over its own ``memory.high`` are chosen from first;
* on Linux with pidfd support stops it leaf first through ``terminate_pids_pinned``
  (SIGTERM, SIGKILL after :data:`GRACE_SECS`), which re-identifies each pid before
  signalling it; elsewhere it stops nothing, because the pinned terminator signals
  nothing there;
* writes one log line, and hands the owning chat's notice and, for a stop, the
  ledger summary to ``SessionManager.on_memory_guard_stop``; after a stop of a tree
  one session's own runtime ran, it has that session's model told that no person
  stopped it (``SessionManager.memory_guard_tell_model``).

The next pass runs on the next notifier sample and only while the trigger holds,
so one tree is stopped per pass and memory is re-read in between.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from kiro_crew import _process_group_supervisor, platform_compat
from kiro_crew.session_pid_harness import (
    _MANAGED_AGENT_RUNTIME_BASENAMES,
    _argv_tokens,
    _basename_of,
    _cmdline_names_a_harness,
    _pid_cmdline,
    _work_orphan_basename,
)
from kiro_crew.session_pid_orphan_scan import (
    _is_marked_mcp_launcher,
    _is_orphan_mcp,
    _work_sweep_cmdline_is_test_runner,
)

logger = logging.getLogger(__name__)

#: A tree under this is never picked: stopping it frees too little to be worth the work.
#: shortcut: one fixed floor; make it a fraction of RAM if small hosts show it never fires.
TREE_FLOOR_MB = 512
#: SIGTERM to SIGKILL. Test runners exit on SIGTERM within a second; a longer grace
#: keeps memory held while the host is critical.
GRACE_SECS = 5.0
#: A session just stopped is skipped while another session has a candidate.
COOLDOWN_SECS = 60.0
#: Roots a tier-2 tree may have: the agent's shell tool, a shell whose parent is the
#: agent process itself (``hosts_tools`` in :func:`scan`), so a shell an MCP launcher
#: such as ``npx`` runs below itself is never a root.
SHELL_BASENAMES = frozenset(
    {b"sh", b"bash", b"zsh", b"dash", b"fish", b"cmd.exe", b"powershell", b"pwsh"}
)
#: Tree identities already reported, kept so a tree that cannot be stopped (or one
#: the host forbids stopping) is told once, not on every 5 s sample.
_HANDLED_MAX = 256

TIER_TEST = "test"
TIER_TOOL = "tool"
#: A process the agent process started that is neither a test runner nor a shell:
#: a tool command its shell exec'd into (``zsh -c 'python x.py'`` runs as python
#: with the shell tool's marker), or a search binary the engine runs itself.
TIER_ENGINE_CHILD = "engine-child"
#: Basenames an engine runs as its own search tool, with no shell and no marker:
#: KAS's ``grep_search``/``file_search`` and Claude Code's Grep run ripgrep.
#: shortcut: ripgrep only; add another engine-run binary here when one is seen to grow.
ENGINE_TOOL_BASENAMES = frozenset({b"rg"})
#: The trigger ``memory_fall_watch`` raises when free memory falls fast.
TRIGGER_FALL = "fall"

#: On a ``fall`` trigger the trees are scanned twice this far apart, and the one
#: that grew the most is stopped: free memory is falling, but nothing is low yet, so
#: the largest tree is not the cause unless it is the one growing.
GROWTH_REMEASURE_SECS = 1.0
#: The least a tree must grow between the two measures to be stopped on ``fall``.
GROWTH_TREE_MIN_MB = 256
#: When the confirm after the re-measure finds the fall slowed, the pass reads free
#: memory again this many times, :data:`FALL_CONFIRM_SECS` apart, before it gives
#: up: a runaway that pauses for up to 3 s is stopped inside this pass instead of
#: waiting a whole new signal and pass.
FALL_CONFIRM_RETRIES = 3
FALL_CONFIRM_SECS = 1.0
#: How long a pass's view of a tree member names it for a later kernel OOM kill.
SEEN_TTL_SECS = 300.0
#: Members kept at most; the oldest view is dropped past it.
SEEN_MAX = 4096


@dataclass(frozen=True)
class ProcessView:
    """The blocking reads one pass is built from; a test seam for every host."""

    children: Callable[[int], list[int]]
    cmdline: Callable[[int], bytes]
    #: What *pid* adds to its tree's size: on Linux its share of shared pages (PSS).
    rss_mb: Callable[[int], float]
    start_id: Callable[[int], str | None]
    #: ``(pid, start_id)`` of each detached leftover, read with the session listing.
    leftovers: Callable[[int], list[tuple[int, str]]]
    #: The parent of *pid* read now, or None. With ``verifies_parents``, a pid whose
    #: current parent differs from the walk's edge is a recycled pid, never a target.
    parent_of: Callable[[int], int | None] = lambda _pid: None
    verifies_parents: bool = False
    #: Whether *pid* carries a harness's shell-tool launch marker. A tier-2 root must:
    #: an MCP server whose configured command is ``bash -c ...`` has the same shape
    #: and parent as the shell tool, but not its environment.
    is_shell_tool: Callable[[int], bool] = lambda _pid: False
    #: The ACP session id a shell-tool root carries (``KIRO_SESSION_ID``), empty or None.
    #: On a runtime several sessions share it names which of them started the tree.
    session_id: Callable[[int], str | None] = lambda _pid: None
    #: Whether runtime *pid*'s own cgroup scope uses more than its ``memory.high``.
    over_high: Callable[[int], bool] = lambda _pid: False


@dataclass(frozen=True)
class Member:
    """One process of a candidate tree, kept to name a victim the kernel kills later."""

    pid: int
    start: str
    #: The basenames of argv0 and argv1, each cut to 15 bytes as the kernel's ``comm``
    #: is: a script run through its shebang has its own name as ``comm``.
    names: tuple[str, ...]
    #: Not rounded: many small shares are summed again when a tree cannot be re-read.
    rss_mb: float


@dataclass(frozen=True)
class Candidate:
    """One tree the guard may stop."""

    session_key: str
    runtime_pid: int
    tier: str
    root_pid: int
    root_start: str
    label: str
    rss_mb: int
    procs: int
    #: ``(pid, start_id)`` leaf first, as ``terminate_pids_pinned`` takes them.
    targets: tuple[tuple[int, str], ...]
    members: tuple[Member, ...] = ()
    #: The root's ``KIRO_SESSION_ID``, empty or None.
    acp_session: str | None = None
    #: The runtime's scope was over its own ``memory.high`` when the tree was read.
    over_high: bool = False


@dataclass(frozen=True)
class Seen:
    """A process a pass saw in a session's tree, kept for :data:`SEEN_TTL_SECS`."""

    member: Member
    #: Who a kill of it is told to, settled when the pass saw it (:func:`owners`):
    #: a chat that leaves the runtime later must not hand its kill to a co-tenant.
    told: tuple[str, ...]
    seen_at: float
    #: The work item the one chat in ``told`` was bound to when the pass saw it, or
    #: None: a kill read later is reported on that item only, never on one the chat
    #: was bound to since.
    item: str | None = None


@dataclass
class MemoryGuardState:
    """Owned by the session manager; touched only on the loop."""

    task: asyncio.Task[Any] | None = None
    stopped_at: dict[str, float] = field(default_factory=dict)
    handled: set[tuple[int, str]] = field(default_factory=set)
    #: Trees whose failed stop the chat was already told about: told once, retried
    #: on every pass, and a later successful stop is still told.
    failed_told: set[tuple[int, str]] = field(default_factory=set)
    unsupported_warned: bool = False
    #: Every tree member the recent passes saw, by pid, so a kernel OOM kill of one
    #: can be told to the session that started it (``session_memory_guard_oom``).
    seen: dict[int, Seen] = field(default_factory=dict)
    #: Kernel OOM reports still being told, held so the loop keeps them alive.
    oom_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    #: Whether the last pass chose a tree or job to stop; None while one runs or
    #: after one failed. The idle pressure recycle acts only on False.
    last_found: bool | None = None
    #: Whether free memory still falls, read fresh after a ``fall`` pass's re-measure
    #: (``ResourcePressureNotifier.fall_continues``), passed whether this is the
    #: pass's last read: True goes on, False slowed (retry), None gives up. It
    #: reads procfs, so the pass calls it on the guard executor. None when not
    #: wired: act anyway.
    fall_continues: Callable[[bool], bool | None] | None = None


def _safe_label(raw: bytes) -> str:
    """A process name safe for a log line or a chat notice: ``[A-Za-z0-9._+-]``, 32 max."""
    text = raw.decode("ascii", errors="ignore")
    kept = "".join(ch for ch in text if ch.isalnum() or ch in "._+-")
    return kept[:32] or "?"


def _leftover_pids(root: int) -> list[tuple[int, str]]:
    from kiro_crew.session_pid_rss import find_session_leftovers

    found = find_session_leftovers(root)
    return [] if found is None else [(item.pid, item.start_id) for item in found.items]


def _rss_mb(pid: int) -> float:
    from kiro_crew.session_pid_rss import _process_mb

    return float(_process_mb(pid))


def _linux_pss_mb(pid: int) -> float:
    """*pid*'s proportional set size, or its resident size where that cannot be read.

    A tree's members are summed, and resident pages count a page the members share once
    in each of them, so a forked tree would read several times what stopping it frees.
    """
    kb = platform_compat._proc_pss_kb(pid)
    return kb / 1024 if kb >= 0 else _rss_mb(pid)


#: The variable kiro-cli sets on the commands its shell tool runs and on no MCP server
#: it starts. shortcut: kiro-cli only; another harness's shell trees stay out of tier 2
#: (its test runners stay in tier 1) until its own marker is listed here.
SHELL_TOOL_MARKERS = (b"KIRO_SESSION_ID=",)


def _linux_environ(pid: int, proc: str = "/proc") -> list[bytes] | None:
    try:
        with open(f"{proc}/{pid}/environ", "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    # An exiting process has no memory left: its environment and argv both read as empty.
    return raw.split(b"\x00") if raw or _pid_cmdline(pid, Path(proc)) else None


def _linux_is_shell_tool(pid: int) -> bool:
    env = _linux_environ(pid) or []
    return any(item.startswith(SHELL_TOOL_MARKERS) for item in env)


def linux_session_id(pid: int, proc: str = "/proc") -> str | None:
    """The ``KIRO_SESSION_ID`` *pid* was exec'd with; None when its environment cannot be read.

    Empty when it carries none. A second entry, or a value that is not ASCII, reads as a
    text that is no session's id: a signal follows from it, so a doubt names no chat.
    """
    env = _linux_environ(pid, proc)
    if env is None:
        return None
    marker = SHELL_TOOL_MARKERS[0]
    ids = [item[len(marker) :] for item in env if item.startswith(marker)]
    return b"\x00".join(ids).decode("ascii", errors="backslashreplace")


def _darwin_is_shell_tool(pid: int) -> bool:
    env = platform_compat.darwin_process_environ(pid) or []
    return any(item.startswith(SHELL_TOOL_MARKERS) for item in env)


def _darwin_cmdline(pid: int) -> bytes:
    argv = platform_compat.darwin_process_argv(pid)
    return b"\x00".join(arg.encode("utf-8", errors="replace") for arg in argv or ())


#: Where the cgroup v2 hierarchy is mounted.
_CGROUP_ROOT = "/sys/fs/cgroup"


def _proc_cgroup(pid: int) -> str:
    """The text of ``/proc/<pid>/cgroup``, empty when it cannot be read."""
    # Its own read: ``acp.scope_admission.read_proc_cgroup`` is in the ACP layer,
    # which the agent-SDK import boundary keeps application code out of.
    try:
        with open(f"/proc/{pid}/cgroup", "rb") as handle:
            return handle.read(8192).decode("utf-8", "replace")
    except OSError:
        return ""


def _cgroup_parts(pid: int) -> list[str] | None:
    """The components of *pid*'s cgroup v2 path, or None when it cannot be read."""
    for line in _proc_cgroup(pid).splitlines():
        if line.startswith("0::/"):
            # A cgroup path is POSIX on every host that has one.
            return list(PurePosixPath(line[len("0::") :]).parts[1:])
    return None


def _scope_dir(pid: int) -> str | None:
    """The cgroup directory of the scope Crew started agent process *pid* in, or None.

    Read from the pid's cgroup v2 line: the path component that is a scope unit
    ``sandbox_slice.scope_unit_name`` mints, for a runtime or a client. A process
    spawned with no scope (no cgroup delegation) has none, and neither has one whose
    scope this process is in too: that scope is not the runtime's own. A gateway
    started from an agent's shell sits in that agent's scope, and a runtime it spawns
    with no scope of its own inherits it.
    """
    # Deferred, as ``_leftover_pids`` defers its import: only a pass reads these,
    # and this module's own import (``session_memory_guard_hold``) stays as it was.
    from kiro_crew.sandbox_slice import _CLIENT_SCOPE_UNIT_PREFIX, _SCOPE_UNIT_PREFIX

    parts = _cgroup_parts(pid) or []
    for depth, part in enumerate(parts, 1):
        if part.startswith((_SCOPE_UNIT_PREFIX, _CLIENT_SCOPE_UNIT_PREFIX)) and part.endswith(
            ".scope"
        ):
            own = _cgroup_parts(os.getpid())
            if own is None or own[:depth] == parts[:depth]:
                return None
            return os.path.join(_CGROUP_ROOT, *parts[:depth])
    return None


def _scope_member_pids(scope: str) -> set[int]:
    """Every pid in the cgroup *scope* and in the cgroups below it; empty when unreadable."""
    # Deferred for the reason ``_scope_dir`` gives.
    from kiro_crew.session_scope_reap import _read_cgroup_procs

    pids: set[int] = set()
    for path, _dirs, _files in os.walk(scope):
        pids.update(_read_cgroup_procs(Path(path)))
    return pids


def _scope_leftovers(root: int, child_map: dict[int, list[int]]) -> list[tuple[int, str]]:
    """``(pid, start_id)`` of each process in *root*'s own scope that its tree does not reach.

    A job a shell command left running stays in the scope after the shell exits, but
    not always in *root*'s session: kiro-cli runs each command as a session of its
    own. Read as ``find_session_leftovers`` reads the session: the scope is listed
    against the tree in *child_map* (the pass's own reading), each start identity is
    read, then the scope and the tree are read again, keeping only processes in both
    listings and outside the second tree, and only while *root* is still the process
    it was.
    """
    # Deferred for the reason ``_scope_dir`` gives.
    from kiro_crew.session_pid_rss import _live_tree

    scope = _scope_dir(root)
    root_start = platform_compat.get_process_start_id(root)
    if scope is None or root_start is None:
        return []
    tree = _live_tree(root, child_map)
    if tree is None:
        return []
    outside = sorted(_scope_member_pids(scope) - tree - {root})
    if not outside:
        return []
    starts = {pid: platform_compat.get_process_start_id(pid) for pid in outside}
    again = _scope_member_pids(scope)
    tree_after = _live_tree(root)
    if tree_after is None or platform_compat.get_process_start_id(root) != root_start:
        return []
    return [
        (pid, start)
        for pid, start in starts.items()
        if start and pid in again and pid not in tree_after
    ]


def _linux_leftovers(root: int, child_map: dict[int, list[int]]) -> list[tuple[int, str]]:
    """*root*'s session leftovers, then the ones only its scope lists."""
    found = dict(_leftover_pids(root))
    for pid, start in _scope_leftovers(root, child_map):
        found.setdefault(pid, start)
    return list(found.items())


def _linux_over_high(pid: int) -> bool:
    """Whether the scope of agent process *pid* uses more memory than its ``memory.high``."""
    # Deferred for the reason ``_scope_dir`` gives.
    from kiro_crew.sandbox_slice import read_cgroup_int

    scope = _scope_dir(pid)
    if scope is None:
        return False
    high = read_cgroup_int(Path(scope) / "memory.high")
    current = read_cgroup_int(Path(scope) / "memory.current")
    return high is not None and current is not None and current > high


def host_view() -> ProcessView | None:
    """This host's reads, or None where no process tree with argv can be read (Windows)."""
    if platform_compat.IS_LINUX:
        child_map = platform_compat.proc_child_map() or {}
        return ProcessView(
            children=lambda pid: list(child_map.get(pid, ())),
            cmdline=_pid_cmdline,
            rss_mb=_linux_pss_mb,
            start_id=platform_compat.get_process_start_id,
            leftovers=lambda root: _linux_leftovers(root, child_map),
            parent_of=platform_compat.parent_pid,
            verifies_parents=True,
            is_shell_tool=_linux_is_shell_tool,
            session_id=linux_session_id,
            over_high=_linux_over_high,
        )
    if platform_compat.IS_MACOS:
        # Nothing is signalled here (``can_stop_trees``), so no parent re-read.
        return ProcessView(
            children=lambda pid: platform_compat.darwin_child_pids(pid) or [],
            cmdline=_darwin_cmdline,
            rss_mb=_rss_mb,
            start_id=platform_compat.get_process_start_id,
            leftovers=_leftover_pids,
            is_shell_tool=_darwin_is_shell_tool,
        )
    return None


def scan_host(
    runtimes: dict[int, str], protected: frozenset[int], spawned: dict[int, str | None]
) -> list[Candidate] | None:
    """:func:`host_view` and :func:`scan` in one job; None where no view exists.

    *spawned* is each runtime's start identity as its client recorded it at spawn.
    A runtime whose pid now names another process (or that recorded none) is not
    walked: the tree below it is not Crew's.

    BLOCKING: the Linux view reads every ``/proc/<pid>/stat`` on the host, so it is
    built here, on a worker thread, never on the loop.
    """
    view = host_view()
    if view is None:
        return None
    ours = {
        pid: key
        for pid, key in runtimes.items()
        if spawned.get(pid) and view.start_id(pid) == spawned[pid]
    }
    return scan(ours, protected, view)


def can_stop_trees() -> bool:
    """Whether this host can stop a tree: the pinned terminator signals only through a
    Linux pidfd, which a kernel before 5.3 or a seccomp filter refuses."""
    return platform_compat.IS_LINUX is True and _process_group_supervisor.can_reap()


#: The Node test runners tier 1 knows, by the name of their bin.
NODE_TEST_RUNNERS = (b"jest", b"vitest")

#: Node options whose value can be the next argument (``--require x``, not only
#: ``--require=x``), so that argument is not the entry script.
# shortcut: the options a test-runner launch uses; add one if a runner is missed.
_NODE_VALUE_OPTIONS = frozenset(
    {
        b"-r",
        b"--require",
        b"--import",
        b"--loader",
        b"--experimental-loader",
        b"-C",
        b"--conditions",
        b"--env-file",
        b"--input-type",
        b"--title",
    }
)


def _node_entry_script(args: list[bytes]) -> bytes:
    """The first argument of a ``node`` argv that is neither an option nor an option's value."""
    skip = False
    for token in args:
        if skip:
            skip = False
        elif token.startswith(b"-"):
            skip = token in _NODE_VALUE_OPTIONS
        else:
            return token
    return b""


def node_test_runner(cmdline: bytes) -> str | None:
    """``jest`` or ``vitest`` when *cmdline* runs that runner, else None.

    The bin is argv0, or the first argument of a ``node`` argv0 that is not an
    option: a ``node_modules/.bin`` shim runs through its ``#!/usr/bin/env node``
    shebang, so argv0 names the interpreter. The bin may keep its ``.js`` or ``.mjs``
    suffix (``jest/bin/jest.js``, ``vitest/vitest.mjs``).
    """
    tokens = _argv_tokens(cmdline)
    if not tokens:
        return None
    script = tokens[0]
    if _basename_of(script) == b"node":
        script = _node_entry_script(tokens[1:])
    name = _basename_of(script)
    for runner in NODE_TEST_RUNNERS:
        if name in (runner, runner + b".js", runner + b".mjs"):
            return runner.decode()
    return None


def is_test_runner(cmdline: bytes) -> bool:
    """The orphan sweep's three test-runner shapes, pytest's console script, jest and vitest.

    A ``pytest`` entry script exec'd through its shebang reads ``python /venv/bin/pytest
    ...`` in ``/proc/<pid>/cmdline``: argv0 names the interpreter and argv1 the script,
    so the sweep's argv0 test misses the most usual way pytest starts. Kept here, not in
    the sweep's classifier, because that one gates kills of detached orphans.
    """
    if _work_sweep_cmdline_is_test_runner(cmdline) or node_test_runner(cmdline):
        return True
    tokens = _argv_tokens(cmdline)
    return (
        len(tokens) >= 2
        and _basename_of(tokens[0]).startswith(b"python")
        and _basename_of(tokens[1]) in (b"pytest", b"py.test")
    )


def _is_mcp(cmdline: bytes) -> bool:
    # Exclusion only, so the launcher shape alone is enough: a false match keeps a
    # process alive, never ends one.
    return _is_orphan_mcp(cmdline) or _is_marked_mcp_launcher(cmdline)


def scan(runtimes: dict[int, str], protected: frozenset[int], view: ProcessView) -> list[Candidate]:
    """Every tier-1 and tier-2 tree under *runtimes* (pid -> owning session key).

    BLOCKING: run on a worker thread, never the loop.
    """
    out: list[Candidate] = []
    for runtime, key in runtimes.items():
        cmds: dict[int, bytes] = {}
        # The start identity read BEFORE each argv: every verdict drawn from that
        # argv (MCP wall, harness, test runner, shell) belongs to this identity.
        seen_as: dict[int, str | None] = {}

        def cmd(pid: int) -> bytes:
            if pid not in cmds:
                seen_as[pid] = view.start_id(pid)
                cmds[pid] = view.cmdline(pid)
            return cmds[pid]

        def walled(pid: int) -> bool:
            if pid in protected or pid == runtime or pid <= 1:
                return True
            line = cmd(pid)
            if not line:
                return True  # unreadable: fail closed, never a target
            return _is_mcp(line)

        def is_harness(pid: int) -> bool:
            line = cmd(pid)
            return _work_orphan_basename(
                line
            ) in _MANAGED_AGENT_RUNTIME_BASENAMES or _cmdline_names_a_harness(line)

        # The runtime's live tree, then its detached leftovers (same session id, or on
        # Linux in its own scope, outside its tree). A wall is neither kept nor entered. A harness is
        # walked through (the agent's tools hang below it) but is never in a target.
        kids: dict[int, list[int]] = {}
        left_start = dict(view.leftovers(runtime))
        # Seed only the topmost leftovers: one whose parent is a leftover too is
        # reached through that parent, so an MCP launcher's wall covers its children.
        seeds = [pid for pid in left_start if view.parent_of(pid) not in left_start]
        frontier = list(view.children(runtime)) + seeds
        while frontier:
            pid = frontier.pop()
            if pid in kids or walled(pid):
                continue
            kids[pid] = list(view.children(pid))
            frontier.extend(kids[pid])
        top = list(view.children(runtime))
        parent = {
            child: pid for pid, children in kids.items() for child in children if child in kids
        }
        parent.update({child: runtime for child in top if child in kids})

        def is_test(pid: int) -> bool:
            return is_test_runner(cmd(pid))

        def is_shell(pid: int) -> bool:
            return _work_orphan_basename(cmd(pid)) in SHELL_BASENAMES

        def hosts_tools(pid: int) -> bool:
            """Whether *pid* is the agent process its shell tool runs commands under.

            The runtime, a harness, or a harness's ONLY child (its engine: kiro-cli
            v3 runs tools under one node process). A launcher such as ``npx`` runs an
            MCP server's bin through ``sh -c``; it is a harness's child with
            siblings, or a grandchild, so a shell below it is never a tier-2 root.
            shortcut: structural, not an identity read; a harness that spawns a
            lone MCP launcher before any shell would pass, so read a launch marker
            if one appears.
            """
            if pid == runtime or (pid in kids and is_harness(pid)):
                return True
            up = parent.get(pid)
            if up == runtime:
                # The runtime's ONLY child is its engine when the launcher execs the
                # bundled KAS node directly (no kiro-cli process between them).
                return top == [pid]
            if up is None or up not in kids or not is_harness(up):
                return False
            return kids[up] == [pid]

        roots: list[tuple[str, int]] = [
            (TIER_TEST, pid)
            for pid in kids
            if is_test(pid) and not (pid in parent and is_test(parent[pid]))
        ]
        roots += [
            (TIER_TOOL, pid)
            for pid in kids
            if is_shell(pid)
            and view.is_shell_tool(pid)
            and (pid not in parent or hosts_tools(parent[pid]))
        ]
        # Tier 3 roots sit outside every tier-1 and tier-2 tree, so a process is in
        # one candidate at most and those trees are chosen as before.
        covered: set[int] = set()
        stack = [root for _tier, root in roots]
        while stack:
            pid = stack.pop()
            if pid not in covered:
                covered.add(pid)
                stack.extend(child for child in kids.get(pid, ()) if child in kids)

        def set_marker(pid: int, above: int) -> bool:
            # The marker counts only where the shell tool set it: one the process
            # above also carries was inherited (a gateway started from an agent's
            # shell passes it to every engine and MCP server below it).
            return view.is_shell_tool(pid) and not view.is_shell_tool(above)

        def is_engine_child(pid: int) -> bool:
            if pid in covered or is_harness(pid):
                return False
            if hosts_tools(pid) and not set_marker(pid, parent.get(pid, runtime)):
                return False
            if pid not in parent:
                # A detached leftover: its shell tool's marker says a tool started it.
                return set_marker(pid, runtime)
            if not hosts_tools(parent[pid]):
                return False
            # The marker keeps an MCP server the agent started out: it carries none.
            return _work_orphan_basename(cmd(pid)) in ENGINE_TOOL_BASENAMES or set_marker(
                pid, parent[pid]
            )

        roots += [(TIER_ENGINE_CHILD, pid) for pid in kids if is_engine_child(pid)]
        over_high = bool(roots) and view.over_high(runtime)
        for tier, root in roots:
            candidate = _measure(
                key, runtime, tier, root, kids, parent, left_start, seen_as, cmd, view
            )
            # A tree holding a harness is another agent's, never a tool to stop.
            if candidate is not None and not any(is_harness(p) for p, _ in candidate.targets):
                out.append(replace(candidate, over_high=over_high))
    return out


def _measure(
    key: str,
    runtime: int,
    tier: str,
    root: int,
    kids: dict[int, list[int]],
    parent: dict[int, int],
    left_start: dict[int, str],
    seen_as: dict[int, str | None],
    cmd: Callable[[int], bytes],
    view: ProcessView,
) -> Candidate | None:
    order: list[int] = []
    queue = [root]
    while queue:
        pid = queue.pop(0)
        if pid in order:
            continue
        order.append(pid)
        queue.extend(child for child in kids.get(pid, ()) if child in kids)
    starts = {pid: view.start_id(pid) for pid in order}
    # Bind each identity to the edge the walk saw: read AFTER the start id, a
    # parent that still matches means that id belongs to a process in this tree.
    # A pid reused in between has another parent and is dropped with everything
    # below it; a leftover root must still carry the identity its session listed.
    kept: set[int] = set()
    for pid in order:
        start = starts[pid]
        if not start:
            continue  # cannot be pinned, so never signalled
        if pid in seen_as and seen_as[pid] != start:
            continue  # recycled after its argv was judged: the verdict is another's
        if pid == root and root in left_start:
            ok = start == left_start[root]
        elif pid != root and parent.get(pid) not in kept:
            ok = False
        else:
            ok = not view.verifies_parents or view.parent_of(pid) == parent.get(pid)
        if ok:
            kept.add(pid)
    if root not in kept:
        return None
    order = [pid for pid in order if pid in kept]
    sizes = {pid: view.rss_mb(pid) for pid in order}
    root_start = starts[root]
    assert root_start is not None
    targets = tuple((pid, starts[pid] or "") for pid in reversed(order))
    if tier == TIER_TEST:
        label = node_test_runner(cmd(root)) or "pytest"
    else:
        heaviest = max(order, key=lambda pid: sizes[pid])
        label = _safe_label(_work_orphan_basename(cmd(heaviest)))
    members = tuple(
        Member(pid, starts[pid] or "", _comm_names(cmd(pid)), sizes[pid]) for pid in order
    )
    return Candidate(
        session_key=key,
        runtime_pid=runtime,
        tier=tier,
        root_pid=root,
        root_start=root_start,
        label=label,
        rss_mb=int(sum(sizes.values())),
        procs=len(order),
        targets=targets,
        members=members,
        acp_session=view.session_id(root),
    )


def _comm_names(cmdline: bytes) -> tuple[str, ...]:
    """argv0's and argv1's basenames as the kernel's 15-byte ``comm`` would show them."""
    return tuple(
        _basename_of(token)[:15].decode("ascii", errors="replace")
        for token in _argv_tokens(cmdline)[:2]
    )


def pick(candidates: list[Candidate], stopped_at: dict[str, float], now: float) -> Candidate | None:
    """The one tree to stop: tier 1, then 2, then 3, largest first, at or over the floor.

    The trees of runtimes whose scope is over its own ``memory.high`` are chosen from
    first, by the same rules among themselves: that scope holds more than Crew set it
    to, so it is where the memory went. A session stopped within :data:`COOLDOWN_SECS`
    is skipped while another session in the same set has an eligible tree in the same
    tier, and picked when it is the only one: the host must not die to honour a
    cool-down, and a tree in a scope under its own ceiling waits while one over it runs.
    """
    over = [c for c in candidates if c.over_high]
    return _pick_in(over, stopped_at, now) or _pick_in(candidates, stopped_at, now)


def _pick_in(
    candidates: list[Candidate], stopped_at: dict[str, float], now: float
) -> Candidate | None:
    for tier in (TIER_TEST, TIER_TOOL, TIER_ENGINE_CHILD):
        eligible = [c for c in candidates if c.tier == tier and c.rss_mb >= TREE_FLOOR_MB]
        if not eligible:
            continue
        fresh = [
            c
            for c in eligible
            if now - stopped_at.get(c.session_key, float("-inf")) >= COOLDOWN_SECS
        ]
        return max(fresh or eligible, key=lambda c: c.rss_mb)
    return None


def pick_growing(before: list[Candidate], after: list[Candidate]) -> tuple[Candidate, int] | None:
    """The tree in *after* that grew the most since *before*, and by how many MB, or None.

    Both are whole scans, so a tree's growth counts the children it started in
    between; trees are matched by root identity, and a root new in *after* grew
    from nothing. The candidate returned is the *after* one, with the members a
    stop must reach now. Tier and cool-down do not count here: free memory is
    falling, and a tree that is not growing is not why. One that grew under
    :data:`GROWTH_TREE_MIN_MB`, or is under :data:`TREE_FLOOR_MB` now, is never
    picked.
    """
    was = {(c.root_pid, c.root_start): c.rss_mb for c in before}
    best: tuple[Candidate, int] | None = None
    for candidate in after:
        grown = candidate.rss_mb - was.get((candidate.root_pid, candidate.root_start), 0)
        if grown < GROWTH_TREE_MIN_MB or candidate.rss_mb < TREE_FLOOR_MB:
            continue
        if best is None or grown > best[1]:
            best = (candidate, grown)
    return best


def owners(
    candidate_sharers: list[str], acp_session: str | None, acp_ids: dict[str, str]
) -> list[str]:
    """Who to tell about a tree: the one sharer whose ACP session id the tree's root
    carries, else every sharer of its runtime.

    The id is read from the root's environment, which the tree itself can set, so it
    only chooses among the sessions already sharing that runtime: a wrong value tells
    the wrong co-tenant, never a session outside the runtime.
    """
    if acp_session and len(candidate_sharers) > 1:
        matched = [key for key in candidate_sharers if acp_ids.get(key) == acp_session]
        if len(matched) == 1:
            return matched
    return candidate_sharers


def model_owner(
    candidate: Candidate,
    tenants: dict[int, list[str]],
    acp_ids: dict[str, str],
    claims: frozenset[str],
) -> str | None:
    """The session whose model started *candidate*, or None when Crew's records name none.

    The chat a notice goes to is not proof of that (:func:`owners` may pick it by the
    root's own environment), so this asks the gateway's records: the runtime holds one
    session, no sub-agent claims it (*claims*, ``RUNTIME_TENANCY.tenant_keys_on_pid``:
    a sub-agent sharing a runtime is recorded only there), and the root's
    ``KIRO_SESSION_ID`` is that session's ACP id. A sub-agent's job that outlived its
    claim still names the sub-agent's session there, so it names no owner.
    """
    held = tenants.get(candidate.runtime_pid, [])
    if len(held) != 1 or claims:
        return None
    acp_id = acp_ids.get(held[0])
    return held[0] if acp_id and candidate.acp_session == acp_id else None


def remember(
    state: MemoryGuardState,
    candidates: list[Candidate],
    now: float,
    tenants: dict[int, list[str]] | None = None,
    acp_ids: dict[str, str] | None = None,
    items: dict[str, str | None] | None = None,
    unheld: frozenset[int] = frozenset(),
) -> None:
    """Keep every member of *candidates* in ``state.seen``; drop views past their TTL.

    *tenants* and *acp_ids* are the pass's :func:`guard_inputs` reading, which
    settles who each member's kill is told to; *items* is each such chat's bound item
    then (:func:`bound_items`). A tree on an *unheld* engine (``Inputs.unheld``) has no item.
    """
    seen = {pid: item for pid, item in state.seen.items() if now - item.seen_at < SEEN_TTL_SECS}
    for candidate in candidates:
        told = tuple(
            owners(
                (tenants or {}).get(candidate.runtime_pid, [candidate.session_key]),
                candidate.acp_session,
                acp_ids or {},
            )
        )
        known = len(told) == 1 and candidate.runtime_pid not in unheld
        item = (items or {}).get(told[0]) if known else None
        for member in candidate.members:
            seen[member.pid] = Seen(member, told, now, item)
    if len(seen) > SEEN_MAX:
        logger.warning(
            "Memory guard: %d tree member view(s) dropped past the %d kept; a kernel OOM kill "
            "of one of them is logged but told to no chat",
            len(seen) - SEEN_MAX,
            SEEN_MAX,
        )
        newest = sorted(seen.items(), key=lambda kv: kv[1].seen_at)[-SEEN_MAX:]
        seen = dict(newest)
    state.seen = seen


def bound_items(
    manager: Any,
    candidates: list[Candidate],
    tenants: dict[int, list[str]],
    acp_ids: dict[str, str],
) -> dict[str, str | None]:
    """Each sole owner's bound work item now, by session key. BLOCKING (a file read each).

    Read through ``manager.memory_guard_binding`` (wired by the dashboard); empty when
    it is not wired.
    """
    read = getattr(manager, "memory_guard_binding", None)
    if read is None:
        return {}
    keys = set()
    for c in candidates:
        told = owners(tenants.get(c.runtime_pid, [c.session_key]), c.acp_session, acp_ids)
        if len(told) == 1:
            keys.add(told[0])
    return {key: read(key) for key in keys}


def stop(candidate: Candidate, protected: frozenset[int]) -> tuple[int, str]:
    """Stop *candidate* leaf first; ``(processes ended, "TERM" | "KILL")``. Linux only.

    BLOCKING: run on a worker thread. ``terminate_pids_pinned`` waits the
    whole grace only when a target outlived SIGTERM, so the label is inferred from the
    elapsed time: ``KILL`` means the grace ran out and SIGKILL was sent to any
    survivor. shortcut: a thread descheduled for the whole grace reads ``KILL`` for a
    tree SIGTERM ended; read the escalation from the terminator if the log needs it exact.
    """
    started = time.monotonic()
    ended = platform_compat.terminate_pids_pinned(
        list(candidate.targets), protected_pids=tuple(sorted(protected)), grace_secs=GRACE_SECS
    )
    signal = "KILL" if ended and time.monotonic() - started >= GRACE_SECS else "TERM"
    return ended, signal


def _gb(mb: int) -> str:
    return f"{mb / 1024:.1f} GB"


def _state_words(trigger: str) -> str:
    # The PSI arms fire on a stall: memory stalls, it is not below critical.
    if trigger == TRIGGER_FALL:
        return "falling fast"
    return "under heavy pressure" if trigger in ("psi", "psi-cgroup") else "critically low"


#: What a stop on the visible cgroup's stall measured: that stall, and neither the
#: cgroup's memory use nor any limit, since the gateway cannot read them there; the free
#: figure beside it is the host's.
_OUT_OF_VIEW = "stalled in Crew's cgroup, whose memory use Crew cannot read"


def _subject_and_reading(status: Any, trigger: str, rate: float | None) -> tuple[str, str]:
    """What the figure measures and how it reads; the host figure when out of view."""
    if trigger == "psi-cgroup":
        return "Memory", f"{_OUT_OF_VIEW}; ~{status.available_gb:.1f} GB free on the host"
    if trigger == TRIGGER_FALL and rate is not None:
        return "Host memory", f"~{status.available_gb:.1f} GB free, falling ~{rate:.1f} GB/s"
    return status.memory_subject, status.memory_reading()


def _was_low(status: Any, trigger: str, rate: float | None = None) -> str:
    """``Host memory was critically low (~1.4 GB free)``, naming the agent ceiling when it binds."""
    subject, reading = _subject_and_reading(status, trigger, rate)
    return f"{subject} was {_state_words(trigger)} ({reading})"


def _is_low(status: Any, trigger: str, rate: float | None = None) -> str:
    subject, reading = _subject_and_reading(status, trigger, rate)
    return f"{subject} is {_state_words(trigger)} ({reading})"


def _which(trigger: str) -> str:
    return "fastest-growing" if trigger == TRIGGER_FALL else "largest"


def chat_notice(
    candidate: Candidate,
    status: Any,
    *,
    stopped: bool,
    can_stop: bool,
    trigger: str = "critical",
    rate: float | None = None,
) -> str:
    """The one notice the owning chat gets about this tree."""
    what = f"`{candidate.label}` ({_gb(candidate.rss_mb)}, {candidate.procs} processes)"
    low = _was_low(status, trigger, rate)
    if not can_stop:
        return (
            f"{_is_low(status, trigger, rate)}. {what}, which this "
            f"chat started, is the {_which(trigger)} Crew tool process tree, but Crew cannot stop it "
            "safely on this host, so it keeps running. Stop it, or wait until memory frees."
        )
    if not stopped:
        return (
            f"{low}, so Crew tried to stop {what} that this chat started, but it could not "
            "be stopped. Stop it, or wait until memory frees."
        )
    return (
        f"{low}, so Crew stopped {what} that this chat started. The session keeps "
        "running. Retry with fewer parallel workers, or wait until memory frees."
    )


def shared_notice(
    candidate: Candidate,
    status: Any,
    tenants: int,
    *,
    stopped: bool,
    can_stop: bool,
    trigger: str = "critical",
    rate: float | None = None,
) -> str:
    """The notice each chat on a shared runtime gets: which of them started it is unknown."""
    what = f"`{candidate.label}` ({_gb(candidate.rss_mb)}, {candidate.procs} processes)"
    if stopped:
        outcome = f"{_was_low(status, trigger, rate)}, so Crew stopped {what}."
    elif can_stop:
        outcome = (
            f"{_was_low(status, trigger, rate)}, so Crew tried to "
            f"stop {what}, but it could not be stopped."
        )
    else:
        outcome = (
            f"{_is_low(status, trigger, rate)}. {what} is the {_which(trigger)} "
            "Crew tool process tree, but Crew cannot stop it safely on this host."
        )
    return (
        f"{outcome} It runs in the agent process this chat shares with {tenants - 1} other "
        "chat(s), and Crew cannot tell which of them started it, so each of them gets "
        "this notice."
    )


def ledger_summary(
    candidate: Candidate, status: Any, trigger: str = "critical", rate: float | None = None
) -> str:
    """The ``summary`` of the ``question`` report on the owning worker's item."""
    if trigger == "psi-cgroup":
        reading = f"memory {_OUT_OF_VIEW} (~{status.available_gb:.1f} GB free on the host)"
    elif trigger == TRIGGER_FALL and rate is not None:
        reading = f"host memory ~{status.available_gb:.1f} GB free, falling ~{rate:.1f} GB/s"
    else:
        reading = f"{status.memory_subject.lower()} {status.memory_reading()}"
    return (
        f"memory guard: stopped {candidate.label} ({_gb(candidate.rss_mb)}); "
        f"{reading}; the worker keeps running"
    )


def request(manager: Any, status: Any, psi: float | None, trigger: str) -> asyncio.Task[Any]:
    """Schedule one guard pass unless one is running; the pass that runs. On the loop."""
    state: MemoryGuardState = manager._memory_guard
    if state.task is not None and not state.task.done():
        return state.task
    state.task = asyncio.get_running_loop().create_task(
        pressure_reclaim(manager, status, psi, trigger)
    )
    return state.task


async def pressure_reclaim(manager: Any, status: Any, psi: float | None, trigger: str) -> None:
    """One guard pass. Never raises: a failure is logged and the next sample retries."""
    try:
        await _pass(manager, status, psi, trigger)
    except Exception:
        logger.exception("Memory guard: pass failed")


async def guard_inputs(manager: Any) -> Any:
    """The pass's inputs (``session_memory_guard_hold.Inputs``), read under the session
    manager's lock, on the loop.

    One builder, ``session_memory_guard_hold.inputs_of``, for this pass and for what
    the notifier publishes to the loop watchdog's off-loop step, so the protected
    pids the step honours are always the ones this pass honours.
    """
    from kiro_crew import session_memory_guard_hold

    async with manager._lock:
        return session_memory_guard_hold.inputs_of(manager)


def _psi_field(trigger: str) -> str:
    # ``psi-cgroup`` hands over the visible cgroup's stall share, ``fall`` the rate.
    if trigger == "psi-cgroup":
        return "psi_full_pct"
    return "fall_gb_per_s" if trigger == TRIGGER_FALL else "psi_full_avg10"


async def _pass(manager: Any, status: Any, psi: float | None, trigger: str) -> None:
    from kiro_crew.executors import guard_executor

    state: MemoryGuardState = manager._memory_guard
    loop = asyncio.get_running_loop()
    from kiro_crew import session_memory_guard_hold

    state.last_found = None  # unknown until this pass ends on a verdict
    inputs = await guard_inputs(manager)
    # The loop watchdog's step reads these when this loop is the thing that is silent.
    session_memory_guard_hold.publish(inputs)
    tenants, spawned, acp_ids = inputs.tenants, inputs.spawned, inputs.acp_ids
    # A tree is credited to its runtime's first session; on a runtime several sessions
    # share (the chat-runtime-sharing preview) the root's ACP session id names the
    # one that started it, when it carries one (:func:`owners`).
    runtimes, protected = inputs.runtimes, inputs.protected
    executor = guard_executor()
    candidates = await loop.run_in_executor(executor, scan_host, runtimes, protected, spawned)
    if candidates is None:
        relieve = getattr(manager, "memory_guard_job_relief", None)
        if relieve is not None and trigger == "critical":
            if await relieve(_was_low(status, trigger)):
                state.last_found = True
                return
        if not state.unsupported_warned:
            state.unsupported_warned = True
            logger.warning(
                "Memory guard: memory is critical or stalling (%.1f GB free) but this host cannot "
                "read tool process trees, so nothing was stopped",
                status.available_gb,
            )
        state.last_found = False
        return
    now = time.monotonic()
    items = await loop.run_in_executor(executor, bound_items, manager, candidates, tenants, acp_ids)
    remember(state, candidates, now, tenants, acp_ids, items, inputs.unheld)
    for key in [k for k, at in state.stopped_at.items() if now - at >= COOLDOWN_SECS]:
        del state.stopped_at[key]
    grew_mb: int | None = None
    if trigger == TRIGGER_FALL:

        async def remeasure() -> list[Candidate]:
            again = await loop.run_in_executor(executor, scan_host, runtimes, protected, spawned)
            # A chat that started its first tool between the scans is read now too.
            fresh = await loop.run_in_executor(
                executor, bound_items, manager, again or [], tenants, acp_ids
            )
            items.update({k: v for k, v in fresh.items() if k not in items})
            remember(state, again or [], time.monotonic(), tenants, acp_ids, items, inputs.unheld)
            return again or []

        await asyncio.sleep(GROWTH_REMEASURE_SECS)
        again = await remeasure()
        confirm = state.fall_continues
        if confirm is not None:
            held = 0
            goes = await loop.run_in_executor(executor, confirm, not FALL_CONFIRM_RETRIES)
            while goes is False and held < FALL_CONFIRM_RETRIES:
                await asyncio.sleep(FALL_CONFIRM_SECS)
                held += 1
                goes = await loop.run_in_executor(executor, confirm, held == FALL_CONFIRM_RETRIES)
            if not goes:
                # Fresh reads show the fall slowed during the re-measure and stayed
                # slow, or the confirm gave up (the guard is off, free memory rose,
                # or it is under the critical line, which the ``critical`` trigger
                # handles): the tree that grew in that second is not what made free
                # memory fall, so nothing is stopped. The pass's trigger is gone, so
                # its verdict stays unknown (None): the idle pressure recycle acts
                # only on a pass that still held and found nothing.
                state.last_found = None
                return
            if held:
                # The fall resumed after a pause: measure growth over the whole wait,
                # not over the second it paused in.
                again = await remeasure()
        growing = pick_growing(candidates, again)
        if growing is None:
            state.last_found = False
            return  # memory falls, but no Crew tree is the one growing
        chosen, grew_mb = growing
    else:
        picked = pick(candidates, state.stopped_at, now)
        if picked is None:
            state.last_found = False
            return
        chosen = picked
    state.last_found = True
    identity = (chosen.root_pid, chosen.root_start)
    can_stop = can_stop_trees()
    first = identity not in state.handled
    if not can_stop and not first:
        return
    ended, signal = 0, "-"
    if can_stop:
        ended, signal = await loop.run_in_executor(executor, stop, chosen, protected)
        state.stopped_at[chosen.session_key] = time.monotonic()
        if ended:
            # The guard ended these: no later kernel kill may be credited to them.
            for member in chosen.members:
                state.seen.pop(member.pid, None)
    if len(state.handled) >= _HANDLED_MAX:
        state.handled.clear()
        state.failed_told.clear()
    if ended or not can_stop:
        # A failed stop is not "handled": the next pass retries it, and a retry
        # that succeeds still tells the chat and files the report.
        state.handled.add(identity)
    sharers = owners(
        tenants.get(chosen.runtime_pid, [chosen.session_key]), chosen.acp_session, acp_ids
    )
    logger.warning(
        "Memory guard: %s tier=%s session=%s tenants=%d root_pid=%d start=%s cmd=%s tree_rss_mb=%d "
        "procs=%d available_gb=%.1f %s=%s trigger=%s grew_mb=%s signal=%s freed=%s",
        "stopped" if can_stop else "could not stop (unsupported host)",
        chosen.tier,
        sharers[0] if len(sharers) == 1 else chosen.session_key,
        len(tenants.get(chosen.runtime_pid, ())),
        chosen.root_pid,
        chosen.root_start,
        chosen.label,
        chosen.rss_mb,
        chosen.procs,
        status.available_gb,
        _psi_field(trigger),
        "-" if psi is None else f"{psi:.2f}",
        trigger,
        "-" if grew_mb is None else grew_mb,
        signal,
        "yes" if ended else "no",
    )
    if not first:
        return  # a tree already told: the log line is enough
    if can_stop and not ended:
        if identity in state.failed_told:
            return  # its failed stop was told; this retry failed too
        state.failed_told.add(identity)
    callback = getattr(manager, "on_memory_guard_stop", None)
    if callback is None:
        return
    stopped = bool(ended)
    rate = psi if trigger == TRIGGER_FALL else None
    if len(sharers) > 1:
        # No owner can be named, so no item gets a report: a report on the wrong
        # item would replace another worker's status. Every sharer is told.
        text = shared_notice(
            chosen,
            status,
            len(sharers),
            stopped=stopped,
            can_stop=can_stop,
            trigger=trigger,
            rate=rate,
        )
        for key in sharers:
            callback(key, text, None)
        return
    notice = chat_notice(
        chosen, status, stopped=stopped, can_stop=can_stop, trigger=trigger, rate=rate
    )
    reported = stopped and chosen.runtime_pid not in inputs.unheld
    summary = ledger_summary(chosen, status, trigger, rate) if reported else None
    callback(sharers[0], notice, summary)
    tell_model = getattr(manager, "memory_guard_tell_model", None)
    if reported and tell_model is not None:
        from kiro_crew.runtime_ownership import RUNTIME_TENANCY

        claims = RUNTIME_TENANCY.tenant_keys_on_pid(chosen.runtime_pid)
        owner = model_owner(chosen, tenants, acp_ids, claims)
        if owner is not None:
            tell_model(owner, acp_ids[owner], notice)
