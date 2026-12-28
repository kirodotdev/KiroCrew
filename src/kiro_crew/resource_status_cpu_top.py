"""Which process trees are using the CPU: the cause a CPU-tight warning names.

A host-wide, read-only scan. It measures each process's CPU time twice, groups the
processes into trees and returns the busiest trees, each with the chat that owns it
(when the gateway can say), its nice value and whether it sits inside a Kiro Crew
agent tree. It never signals, renices or kills anything.

A **tree** is a process and its descendants, cut at the first boundary going up:
an agent runtime Kiro Crew recorded (so everything an agent started, its shell
commands included, counts as that agent's), a child of the gateway, a child of
pid 1, or a child of a process manager or login session (``_BOUNDARY_NAMES``:
systemd, launchd, a container shim, ``tmux``, ``sshd``, ``login``). So a training
job run in a terminal is one tree, and a job a daemon started for an agent
(``docker run``) shows up OUTSIDE the agent's tree, which is exactly the case the
agent's own priority does not cover.

Rates need two readings. The scan keeps the previous reading as a baseline and
measures against it; with no baseline (the first scan, or one older than
:data:`BASELINE_MAX_AGE_SECS`) it reads, waits *wait_secs* and reads again, or
with ``wait_secs=0`` keeps the reading as the next baseline and names nothing yet.

BLOCKING: one ``/proc/<pid>/stat`` read per process on Linux, two ``libproc``
calls per process on macOS, nothing on Windows (no tree without a process table).
It runs only while CPU is tight, off the event loop: from the bell sampler's
worker thread in the gateway and from the ``resource_status`` tool. Probes on the
loop read :func:`cached_top` and never scan.

Every name that reaches a prompt or a note is cut to a short safe alphabet
(:func:`_safe`): a process can name itself anything, and the ``[RESOURCES]``
line is model context.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import NamedTuple

logger = logging.getLogger(__name__)

#: Trees named on a warning.
TOP_LIMIT = 3
#: A tree using less than this many cores is not named as a cause.
MIN_CORES = 0.5
#: How long a scan's result is served to probes that do not scan.
CACHE_SECS = 120.0
#: A baseline older than this is no rate window; read again instead.
BASELINE_MAX_AGE_SECS = 120.0

OWNER_CHAT = "chat"
OWNER_AGENT = "agent"
OWNER_GATEWAY = "gateway"
OWNER_OUTSIDE = "outside"

#: Process names a tree is cut below: a manager or session that runs unrelated work.
_BOUNDARY_NAMES = frozenset(
    {
        "systemd",
        "launchd",
        "init",
        "containerd-shim",
        "containerd-shim-runc-v2",
        "tmux",
        "tmux: server",
        "screen",
        "sshd",
        "login",
    }
)

_UNSAFE = re.compile(r"[^A-Za-z0-9._:+/@-]")
_NAME_MAX = 32


def _safe(text: str) -> str:
    """*text* cut to a safe alphabet and length, for a prompt or a note."""
    cleaned = _UNSAFE.sub("_", text)[:_NAME_MAX]
    return cleaned or "?"


@dataclass(frozen=True)
class CpuTree:
    """One busy process tree, as the CPU warning names it."""

    root_pid: int
    name: str
    cores: float
    procs: int
    nice: int | None = None
    in_agent_tree: bool | None = None
    owner_kind: str = OWNER_OUTSIDE
    owner: str = ""  # the session key, for OWNER_CHAT
    heaviest_pid: int | None = None
    heaviest_name: str = ""

    def where(self, *, name_chat: bool = True) -> str:
        """Whose tree this is. *name_chat* False keeps a chat's key off a surface
        every chat reads (the ``[RESOURCES]`` line), naming only an agent tree."""
        if self.owner_kind == OWNER_CHAT and name_chat:
            return f"agent tree of chat {self.owner}"
        if self.owner_kind == OWNER_CHAT:
            return "a Kiro Crew agent tree"
        if self.owner_kind == OWNER_AGENT or self.in_agent_tree:
            return "a Kiro Crew agent tree"
        if self.owner_kind == OWNER_GATEWAY:
            return "the Kiro Crew gateway"
        return "outside Kiro Crew's agent trees"

    def describe(self, *, name_chat: bool = True) -> str:
        """``python3 (pid 4242, ~14.8 cores over 9 processes, nice 0, outside ...)``."""
        plural = "process" if self.procs == 1 else "processes"
        parts = [f"pid {self.root_pid}", f"~{self.cores:.1f} cores over {self.procs} {plural}"]
        if self.heaviest_pid is not None and self.heaviest_pid != self.root_pid:
            parts.append(f"most in {self.heaviest_name} pid {self.heaviest_pid}")
        if self.nice is not None:
            parts.append(f"nice {self.nice}")
        parts.append(self.where(name_chat=name_chat))
        return f"{self.name} ({', '.join(parts)})"


class _Proc(NamedTuple):
    ppid: int
    ident: str
    cpu_ns: int


_lock = threading.Lock()
_baseline: tuple[float, dict[int, _Proc]] | None = None
_top: tuple[CpuTree, ...] = ()
_top_at: float | None = None


def _all_pids() -> list[int] | None:
    from kiro_crew import platform_compat

    if platform_compat.IS_LINUX:
        try:
            return [int(name) for name in os.listdir("/proc") if name.isdigit()]
        except OSError:
            return None
    if platform_compat.IS_MACOS:
        members = platform_compat._darwin_kinfo_members(platform_compat._DARWIN_KERN_PROC_ALL, 0)
        if members is None:
            return None
        return [m.pid for m in members if not m.zombie]
    return None


def _read_one(pid: int) -> _Proc | None:
    from kiro_crew import platform_compat

    if platform_compat.IS_LINUX:
        # One read for all three fields, so a recycled pid never mixes two processes.
        stat = platform_compat.read_proc_stat(pid)
        if stat is None or stat.ppid is None or stat.start_ticks is None:
            return None
        if stat.cpu_ticks is None:
            return None
        return _Proc(stat.ppid, str(stat.start_ticks), stat.cpu_ticks * _NS_PER_TICK)
    identity = platform_compat.get_process_start_identity(pid)
    if identity is None:
        return None  # gone, or another user's process macOS will not describe
    cpu = platform_compat.proc_cpu_nanos_for_pid(pid)
    if cpu is None:
        return None
    return _Proc(identity.ppid, identity.start_id, cpu)


def _clock_ns_per_tick() -> int:
    try:
        return 1_000_000_000 // (os.sysconf("SC_CLK_TCK") or 100)
    except (AttributeError, OSError, ValueError):
        return 10_000_000


_NS_PER_TICK = _clock_ns_per_tick()


def _snapshot() -> dict[int, _Proc] | None:
    pids = _all_pids()
    if pids is None:
        return None
    procs: dict[int, _Proc] = {}
    for pid in pids:
        row = _read_one(pid)
        if row is not None:
            procs[pid] = row
    return procs


def _process_name(pid: int) -> str:
    from kiro_crew import platform_compat

    if platform_compat.IS_LINUX:
        try:
            with open(f"/proc/{pid}/comm", "rb") as fh:
                return fh.read().decode("utf-8", "replace").strip()
        except OSError:
            return ""
    path = platform_compat.darwin_process_path(pid) if platform_compat.IS_MACOS else None
    return os.path.basename(path) if path else ""


def _in_agents_slice(pid: int) -> bool | None:
    """Whether *pid*'s cgroup is under the agents slice; None off Linux or unreadable."""
    from kiro_crew import platform_compat

    if not platform_compat.IS_LINUX:
        return None
    try:
        from kiro_crew.sandbox_tiers import _CGROUP_AGENTS_SLICE

        with open(f"/proc/{pid}/cgroup", encoding="utf-8", errors="replace") as fh:
            return _CGROUP_AGENTS_SLICE in fh.read()
    except Exception:
        return None


def _nice(pid: int) -> int | None:
    try:
        return os.getpriority(os.PRIO_PROCESS, pid)
    except (AttributeError, OSError):
        return None


def _tracked_runtimes(procs: Mapping[int, _Proc]) -> tuple[set[int], set[int]]:
    """``(runtime root pids, gateway pids)`` the registry records AND *procs* confirms.

    A registry row outlives its runtime until a sweep prunes it, and the kernel
    reuses pids, so a row counts only when the process now at that pid has the
    start identity the row recorded (the same token format on Linux and macOS). A
    row with no token cannot be checked and is left out. A gateway counts only as
    the live parent of a confirmed runtime, so a reused gateway pid is never named.
    """
    try:
        from kiro_crew.session_pid_orphan_scan import tracked_session_roots

        roots = tracked_session_roots() or {}
    except Exception:
        logger.debug("tracked runtime roots unreadable", exc_info=True)
        roots = {}
    runtimes: set[int] = set()
    gateways: set[int] = set()
    for pid, (gateway, token) in roots.items():
        row = procs.get(pid)
        if row is None or token is None or row.ident != token:
            continue
        runtimes.add(pid)
        if row.ppid == gateway:
            gateways.add(gateway)
    return runtimes, gateways


def _rates(before: dict[int, _Proc], after: dict[int, _Proc], secs: float) -> dict[int, float]:
    """Cores each process used between two readings; a new process from its start."""
    cores: dict[int, float] = {}
    for pid, now in after.items():
        then = before.get(pid)
        used = now.cpu_ns if then is None or then.ident != now.ident else now.cpu_ns - then.cpu_ns
        if used > 0:
            cores[pid] = used / (secs * 1e9)
    return cores


def group_trees(
    procs: Mapping[int, _Proc],
    cores: Mapping[int, float],
    *,
    runtimes: set[int],
    gateways: set[int],
    names: Mapping[int, str] | None = None,
) -> dict[int, list[int]]:
    """``{tree root: [member pids]}`` for every busy process. Pure given *names*."""
    name_cache: dict[int, str] = dict(names or {})
    supplied_names = names is not None
    roots: dict[int, int] = {}

    def name_of(pid: int) -> str:
        if pid not in name_cache:
            name_cache[pid] = "" if supplied_names else _process_name(pid)
        return name_cache[pid]

    def root_of(pid: int) -> int:
        chain: list[int] = []
        cur = pid
        while True:
            if cur in roots:
                found = roots[cur]
                break
            chain.append(cur)
            parent = procs[cur].ppid if cur in procs else None
            if (
                cur in runtimes
                or cur in gateways
                or parent is None
                or parent <= 1
                or parent in gateways
                or parent not in procs
                or parent in chain
                or name_of(parent) in _BOUNDARY_NAMES
            ):
                found = cur
                break
            cur = parent
        for member in chain:
            roots[member] = found
        return found

    trees: dict[int, list[int]] = {}
    for pid in cores:
        trees.setdefault(root_of(pid), []).append(pid)
    return trees


def _describe_trees(
    trees: dict[int, list[int]],
    cores: Mapping[int, float],
    *,
    runtimes: set[int],
    gateways: set[int],
    owners: Mapping[int, str],
    limit: int,
) -> tuple[CpuTree, ...]:
    ranked = sorted(
        ((sum(cores[p] for p in members), root, members) for root, members in trees.items()),
        reverse=True,
    )
    out: list[CpuTree] = []
    for total, root, members in ranked[:limit]:
        if total < MIN_CORES:
            break
        heaviest = max(members, key=lambda p: cores[p])
        in_slice = _in_agents_slice(root)
        in_agent = True if root in runtimes else in_slice
        if root in owners:
            kind, owner = OWNER_CHAT, _safe(owners[root])
        elif root in runtimes or in_slice:
            kind, owner = OWNER_AGENT, ""
        elif root in gateways:
            kind, owner = OWNER_GATEWAY, ""
        else:
            kind, owner = OWNER_OUTSIDE, ""
        if in_agent is None and kind == OWNER_OUTSIDE:
            in_agent = False
        out.append(
            CpuTree(
                root_pid=root,
                name="Kiro Crew gateway" if root in gateways else _safe(_process_name(root)),
                cores=round(total, 2),
                procs=len(members),
                nice=_nice(root),
                in_agent_tree=in_agent,
                owner_kind=kind,
                owner=owner,
                heaviest_pid=heaviest,
                heaviest_name=_safe(_process_name(heaviest)),
            )
        )
    return tuple(out)


def scan_top(
    owners: Mapping[int, str] | None = None,
    *,
    wait_secs: float = 0.0,
    limit: int = TOP_LIMIT,
    gateway_pid: int | None = None,
) -> tuple[CpuTree, ...] | None:
    """The busiest trees now, caching them for :func:`cached_top`. BLOCKING; never raises.

    *owners* maps an agent runtime's pid to its session key; only the gateway has
    it, so a tool server's trees name an agent without its chat. *gateway_pid*
    is the gateway's own pid when the gateway calls; it remains a tree boundary
    even when no recorded runtime is alive. None when the host has no process
    table this reads, or no rate window was available.
    """
    global _baseline, _top, _top_at
    try:
        now = time.monotonic()
        after = _snapshot()
        if after is None:
            return None
        with _lock:
            base = _baseline
        if base is None or now - base[0] > BASELINE_MAX_AGE_SECS or now - base[0] <= 0:
            if wait_secs <= 0:
                with _lock:
                    _baseline = (now, after)
                return None
            base = (now, after)
            time.sleep(wait_secs)
            now = time.monotonic()
            after = _snapshot()
            if after is None:
                return None
        cores = _rates(base[1], after, now - base[0])
        runtimes, gateways = _tracked_runtimes(after)
        if gateway_pid is not None:
            gateways.add(gateway_pid)
        trees = group_trees(after, cores, runtimes=runtimes, gateways=gateways)
        top = _describe_trees(
            trees,
            cores,
            runtimes=runtimes,
            gateways=gateways,
            # A chat is named only for a runtime the registry confirmed above.
            owners={pid: key for pid, key in (owners or {}).items() if pid in runtimes},
            limit=limit,
        )
        with _lock:
            _baseline = (now, after)
            _top, _top_at = top, now
        return top
    except Exception:
        logger.debug("CPU top-tree scan failed", exc_info=True)
        return None


def cached_top(max_age_secs: float = CACHE_SECS) -> tuple[CpuTree, ...] | None:
    """The last scan's trees while fresh (``()`` when it found none), else None. Never scans."""
    with _lock:
        if _top_at is None or time.monotonic() - _top_at > max_age_secs:
            return None
        return _top


def reset() -> None:
    """Forget the baseline and the cached result (tests)."""
    global _baseline, _top, _top_at
    with _lock:
        _baseline, _top, _top_at = None, (), None
