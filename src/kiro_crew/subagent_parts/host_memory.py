"""Host memory readings and the sub-agent count ceiling they size.

``/proc/meminfo`` and the native macOS and Windows readers, the cgroup v1/v2 headroom of
the container and of the agents slice, whether the container's memory cgroup is out of
view, process-subtree sampling for the reaper, and the auto or explicit ceiling
``resolve_max_subagents`` derives from them.

This module also works on its own, before ``kiro_crew.subagent`` is loaded: it imports for
real every name its functions read, from the module that defines each. A stdio MCP server
names the ceiling in a tool description it writes before it has loaded the code that runs
its tools (``kiro_crew.subagent_standalone``), and that code is where the facade loads.
Once the facade is loaded these same functions run on its globals, like every owner's.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import weakref
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew import platform_compat
from kiro_crew.constants import DEFAULT_SPAWN_MIN_MEMORY_GB, DEFAULT_SUBAGENT_COST_GB
from kiro_crew.mcp_gateway import STUB_MODULE
from kiro_crew.sandbox_cgroup import _agents_slice_name, _probe_cgroup_scope
from kiro_crew.sandbox_slice import _agents_slice_cgroup_dir, _agents_slice_expected_cgroup_dir
from kiro_crew.subagent_cost import read_cap_costs
from kiro_crew.unscoped_agents import unscoped_agent_running

if TYPE_CHECKING:
    from kiro_crew.subagent import KiroCrewConfig

#: The facade's logger: a function here logs under one name whichever globals it runs on.
logger = logging.getLogger("kiro_crew.subagent")


#: Cause recorded when a finite cgroup memory limit is set but that level's
#: usage file cannot be read: the headroom is unknown, not measured as low.
MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE = "cgroup_usage_unreadable"


#: Cause the spawn gate's off-loop read records when its worker did not answer
#: in time or no thread could be started: the host was not read at all, so the
#: start waits for a re-check instead of failing open or reading on the loop.
MEMORY_CAUSE_READ_UNANSWERED = "host_read_unanswered"


#: Set by the cgroup probe inside :func:`check_memory_available` and read by the
#: spawn gate with :func:`pop_memory_check_cause`. Thread-local, so a probe on
#: another thread (the sizing sampler, a session transfer) never writes the
#: cause a gate on this thread reads. Diagnostic only: the admission verdict
#: never depends on it.
_memory_check_cause = threading.local()


#: Every live ``SubagentManager``, which registers itself when it is built. Host
#: memory sizing asks each what its settled runtimes still hold outside the
#: free-memory reading (:func:`_settled_runtime_hold_total_gb`). Weak, so a
#: manager that is dropped leaves the set without being unregistered. Empty in
#: a process with no manager, such as the stdio tool server.
_MEMORY_PRICE_HOLDERS: "weakref.WeakSet[Any]" = weakref.WeakSet()


def _settled_runtime_hold_total_gb(cost_gb: float) -> float:
    """What our settled runtimes and shared sessions hold outside the reading, over every manager.

    0.0 except on macOS, where the figure (free + active + inactive pages)
    counts a running runtime's resident pages as available, so the reading does
    not drop as our runtimes start (``SubagentManager.settled_runtime_hold_gb``).
    A manager whose rows cannot be read adds nothing: sizing must never fail on
    this term.
    """
    if not platform_compat.IS_MACOS:
        return 0.0
    total = 0.0
    for holder in list(_MEMORY_PRICE_HOLDERS):
        try:
            total += max(0.0, float(holder.settled_runtime_hold_gb(cost_gb)))
        except Exception:
            logger.debug("settled runtime hold unreadable", exc_info=True)
    return total


def pop_memory_check_cause() -> str:
    """Return this thread's last memory-check cause ("" for none) and clear it."""
    cause = getattr(_memory_check_cause, "value", "")
    _memory_check_cause.value = ""
    return cause


def check_memory_available(
    min_gb: float = DEFAULT_SPAWN_MIN_MEMORY_GB,
    *,
    path: str = "/proc/meminfo",
    measured_only: bool = False,
) -> tuple[bool, float]:
    """Check if enough memory is available to spawn a subagent.

    Reads /proc/meminfo MemAvailable with a plain ``open`` and compares the
    figure it returns (rounded to two decimals) against *min_gb*, so a caller
    that compares that figure against the same bar gets the verdict's answer.
    The read deliberately does NOT go through
    ``hooks.safe_read_file``: that gate polices agent-supplied paths, and
    this path is a fixed module constant that no caller overrides in
    production, so the gate adds no protection here — while a gate refusal
    under load would silently disable spawn back-pressure exactly when it
    matters (the gate's refusal modes correlate with CPU contention).
    ``platform_compat._linux_available_mib`` reads the same file the same
    way. The ``path`` keyword is keyword-only and exists for tests only;
    production callers always take the constant.
    Native macOS/Windows readers handle the production path on those hosts.
    On macOS the floor reads the kernel's own available figure
    (``_macos_available_memory_gb``, the one ``memory_pressure`` reports). That
    figure does not drop as our runtimes start, so the gate's reserve keeps
    each running dedicated runtime's and shared session's price in the bar
    (``min_gb``). The
    kernel pressure hold adds a check only for root starts while one of this
    gateway's dedicated runtimes runs; other starts and TaskRunner sizing see
    only this figure. On Windows it
    compares against ``platform_compat.host_available_mib`` through
    ``_host_available_gb``.
    Linux production reads also respect cgroup headroom. An explicit test path
    always exercises the file reader. With no readable host memory or finite
    cgroup limit, returns (True, -1.0). ``measured_only`` leaves out a cgroup
    level whose usage is unreadable instead of counting it as zero headroom
    (see :func:`_container_cgroup_available_gb`).
    """
    if path == "/proc/meminfo" and not platform_compat.IS_LINUX:
        if platform_compat.IS_MACOS:
            avail = _macos_available_memory_gb()
        elif platform_compat.IS_WINDOWS:
            avail = _host_available_gb()
        else:
            avail = -1.0
        return (True, -1.0) if avail < 0 else (round(avail, 2) >= min_gb, round(avail, 2))
    avail = -1.0
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        for line in text.splitlines():
            if line.startswith("MemAvailable:"):
                kb = int(line.split()[1])
                avail = kb / (1024 * 1024)
                break
    except (OSError, ValueError, IndexError):
        # A failed host read cannot discard a known container constraint.
        pass
    if path == "/proc/meminfo":
        pop_memory_check_cause()  # the cgroup probe below records a fresh one
        cgroup_gb = (
            _cgroup_available_gb(measured_only=True) if measured_only else _cgroup_available_gb()
        )
        if cgroup_gb >= 0:
            avail = cgroup_gb if avail < 0 else min(avail, cgroup_gb)
    return (True, -1.0) if avail < 0 else (round(avail, 2) >= min_gb, round(avail, 2))


# RSS, CPU and both counts come from one shared walker,
# :func:`platform_compat.proc_subtree_sample`, also used by ``mcp_gateway.pool``,
# so the 256 ceiling and the sentinels cannot drift between copies.


def _proc_subtree_sample(pid: Optional[int], *, pss: bool = False) -> platform_compat.SubtreeSample:
    """One walk of *pid*'s subtree, carrying all four readings the sweep needs.

    Thin adapter over :func:`platform_compat.proc_subtree_sample` that supplies
    the needle this module counts by: ``STUB_MODULE``, the module path the
    rewriter itself puts on the stub launch line. So ``sample.matched`` is the
    stub count here, and the shared walker stays free of gateway vocabulary
    while this module stays free of a second walk. ``pss`` adds the settled
    capture's summed PSS to the same walk (costly; only while a capture is due).

    Blocking: reads a handful of ``/proc`` entries per process in the subtree, so
    it belongs on an executor thread, never on the event loop (see
    ``_reaper_loop`` -> ``_sample_live_costs``).
    """
    return platform_compat.proc_subtree_sample(pid, counts=True, needles=(STUB_MODULE,), pss=pss)


def _subtree_cpu_jiffies(pid: int, *, pids: Optional[list[int]] = None) -> int:
    """Sum utime+stime across ``pid`` and its descendants (clock ticks).

    Two routes, and the caller picks one by argument. WITHOUT ``pids`` it asks
    the shared walker for the CPU reading alone, so the subtree is the one the
    task rows describe and no ``status`` read is paid for an RSS figure the
    caller does not use.

    ``pids`` is that subtree when the caller has ALREADY walked it, so the tree
    is not enumerated a second time to total the same processes -- the same
    hand-over ``_get_rss_tree_mb`` takes, and for the same reason: nearly all of
    the cost is the enumeration, not the per-process read. It also makes the CPU
    figure describe exactly the set the caller's other figures describe, where
    two enumerations could disagree (the walker stops at ``_SUBTREE_MAX_PROCS``
    and a caller's own walk need not). This is the route the Sessions session
    rows take, so their CPU figure spans their whole uncapped tree -- the same
    set every other figure on those rows spans -- rather than the walker's first
    ``_SUBTREE_MAX_PROCS`` processes.
    """
    if pids is not None:
        return platform_compat.proc_cpu_jiffies_for_pids(pids)
    return platform_compat.proc_subtree_sample(pid, rss=False, counts=False).jiffies


def _attributed_count(total: Optional[int], sharers: int, previous: Optional[int]) -> Optional[int]:
    """One co-tenant's share of a subtree *total*, or *previous* if unmeasured.

    Counts follow the same per-sharer split as the RSS/CPU attribution (see
    ``SubagentManager._live_shared_count``) so every attributed column on a row
    describes the same fraction of the runtime. Two differences follow from a
    count being a whole number:

    * The quotient is rounded to the nearest whole process.
    * A nonzero total never rounds down to zero. "This runtime carries stubs,
      your share is 0" is the reading that would reproduce the original bug in a
      new form, so the floor is 1 whenever anything was counted.

    Passing *previous* through on an unmeasured sweep (``total is None`` — the
    pid died, or the platform has no ``/proc``) keeps the last good reading
    rather than blanking a column mid-run, matching how RSS only writes when its
    own read succeeded.

    NOTE on the divisor: ``_live_shared_count`` counts SUBAGENT tenants. A
    subagent shares its parent session's runtime whenever one is available
    (``_create_shared_session``), and the parent session is not a subagent, so
    with a parent co-tenant the divisor is a lower bound and a task's share is an
    upper bound. That is the divisor RSS and CPU have always used; unifying it is
    a separate change to numbers users already read, not a side effect of adding
    two columns.
    """
    if total is None:
        return previous
    if sharers <= 1 or total <= 0:
        return total
    return max(1, round(total / sharers))


# Fail-safe concurrent cap, and the lower clamp bound for every computed cap.
_LEGACY_DEFAULT_MAX = 3


def _available_memory_gb(*, measured_only: bool = False) -> float:
    """Effective available memory (GB), dispatched per operating system.

    Each OS reports "available" memory through a different, non-portable
    interface, so the probe is a small per-platform branch. Every branch
    returns a best-effort available-GB figure, or ``-1.0`` when this platform
    has no probe yet / the read failed — in which case
    ``compute_max_subagents`` falls back to the legacy default cap, and the
    TaskRunner's ``compute_memory_sized_parallel_cap`` to its floor.

        • Linux  — ``/proc/meminfo`` ``MemAvailable`` clamped by cgroup headroom,
                   both read by ``check_memory_available``, so the tighter of a
                   container's limit and the agents slice's ceiling binds.
        • macOS  — the kernel's available figure via Mach ``host_statistics64``
                   (ctypes, in-process, no subprocess); see ``_macos_available_memory_gb``.
                   No cgroups.
        • Windows — ``GlobalMemoryStatusEx`` through
                   ``platform_compat.host_available_mib``. No cgroups.
        • other  — no probe yet → ``-1.0`` (fail open).

    NOTE (adding a new OS): implement a ``_<os>_available_memory_gb()`` helper
    returning GB or -1.0, add an ``IS_<OS>`` flag to ``platform_compat``, and
    wire one branch below. Keep the -1.0 fail-open contract so an unmeasurable
    host degrades to the safe legacy default rather than over-spawning.

    ``measured_only`` (Linux) returns the tightest reading that was actually
    measured: a cgroup level whose usage is unreadable is left out rather than
    counted as zero headroom, and still records its cause.
    """
    if platform_compat.IS_LINUX:
        # check_memory_available already takes the minimum with the cgroup
        # headroom, so its figure is the answer and the tree is walked once.
        if measured_only:
            _ok, available_gb = check_memory_available(min_gb=0.0, measured_only=True)
        else:
            _ok, available_gb = check_memory_available(min_gb=0.0)
        return available_gb
    if platform_compat.IS_MACOS:
        return _macos_available_memory_gb()
    if platform_compat.IS_WINDOWS:
        return _host_available_gb()
    # Unsupported platform: no probe yet → fail open.
    return -1.0


def _gateway_available_memory_gb() -> float:
    """Available memory (GB) for work inside this process, or -1.0 when unreadable.

    :func:`_available_memory_gb` counts only the cgroup levels agent work runs
    under. Memory this process allocates itself, or hands to a child it starts
    without the agents-slice wrapper (an in-process model, a recall child, a
    semantic-scoring set), is bounded by every level of its own cgroup too
    (``CGROUP_SCOPE_OWN``), such as a pod unit's ``MemoryMax``, and not by the
    agents slice it is not charged to. So on Linux this is the tighter of host
    ``MemAvailable`` and that walk.
    """
    if not platform_compat.IS_LINUX:
        return _available_memory_gb()
    own_gb = _container_cgroup_reading(scope=CGROUP_SCOPE_OWN)[1]
    readings = [gb for gb in (_host_available_gb(), own_gb) if gb >= 0]
    return min(readings) if readings else -1.0


def _host_available_gb() -> float:
    """``platform_compat.host_available_mib`` in GB, or ``-1.0`` when it cannot be read.

    Delegates instead of calling ``GlobalMemoryStatusEx`` or the Mach counters
    here. That shim is the single place the MiB unit and the "0 means
    unreadable, never zero memory" contract are defined, and a second reader
    would have to restate both to stay correct.

    Reader: Windows, everywhere, and :func:`_gateway_available_memory_gb` on
    Linux. Without it the cap loses its memory term on
    Windows entirely and falls open to ``_LEGACY_DEFAULT_MAX``, so a host with
    tens of GB free is held to the same three concurrent sub-agents as an
    unmeasurable one. macOS does not read it: every macOS figure here is
    ``_macos_available_memory_gb``.
    """
    available_mib = platform_compat.host_available_mib()
    if available_mib <= 0:
        return -1.0  # unreadable → caller fails open
    return available_mib / 1024.0


def _macos_vm_reclaimable_pages() -> Optional[int]:
    """The kernel's available memory in **pages** via Mach ``host_statistics64``, or ``None``.

    The Mach call itself lives in ``platform_compat.macos_vm_statistics``, so
    the kernel struct is declared in one place; what stays here is the sum.

    Available = ``free_count + active_count + inactive_count``: every page that
    is neither wired nor held by the compressor. That is the macOS kernel's own
    figure (xnu ``VM_CHECK_MEMORYSTATUS`` on macOS passes
    ``AVAILABLE_NON_COMPRESSED_MEMORY``, active + inactive + free + speculative),
    which ``memory_pressure`` prints as "System-wide memory free percentage" and
    which drives the pressure level Activity Monitor shows. macOS compresses or
    swaps idle app pages on demand, so counting only free and cache pages reads
    a healthy Mac as nearly full. ``free_count`` already holds
    ``speculative_count``, so speculative is not added again.

    Returns ``None`` on any failure (non-macOS, ``libSystem`` absent, non-zero
    ``kern_return_t``) so the caller falls back to the legacy default. It feeds
    the spawn floor, the memory posture, the TaskRunner's memory-sized auto
    value and the auto cap's disabled-floor fallback.

    A running runtime's resident pages are active or inactive, so this figure
    does not drop as our own runtimes start. The spawn floor therefore keeps
    charging each running dedicated runtime and shared session of ours its own
    start price after it settles (``_owes_price_once_settled``), and the
    memory-sized counts take what those settled rows hold off it (``_settled_runtime_hold_total_gb``).
    """
    probe = platform_compat.macos_vm_statistics()
    if probe is None:
        return None
    stats, _filled = probe
    return int(stats.free_count) + int(stats.active_count) + int(stats.inactive_count)


def _macos_available_memory_gb() -> float:
    """macOS available-memory probe (GB), or ``-1.0`` on failure.

    Combines the in-process Mach available-page count
    (``_macos_vm_reclaimable_pages``) with the page size from ``os.sysconf``.
    macOS has no ``/proc/meminfo`` and ``os.sysconf`` exposes only *total*
    physical pages (no ``SC_AVPHYS_PAGES``), so the Mach VM statistics are the
    only cheap, non-blocking source of *available* memory — which the sizing
    formula needs so a memory-pressured Mac is not handed an inflated cap. Any
    read failure returns -1.0 so the caller falls back to the legacy default.
    """
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError):
        return -1.0
    if page_size <= 0:
        return -1.0
    pages = _macos_vm_reclaimable_pages()
    if pages is None or pages <= 0:
        return -1.0
    avail_gb = pages * page_size / (1024**3)
    return round(avail_gb, 2) if avail_gb > 0 else -1.0


# Values at/above this are the kernel's "no limit" sentinel (PAGE_COUNTER_MAX).
_CGROUP_UNLIMITED = 1 << 62


def _read_int_file(path: str) -> int | None:
    """Read a single integer from *path*; None on absence/garbage. 'max' → None.

    Deliberately reads through ``kiro_crew.subagent``'s ``open`` so the sizing tests can
    fabricate every kernel input (membership, mounts, limits) by patching one
    name; the slice probe below shares it for the same reason.
    """
    try:
        with open(path, encoding="ascii") as fh:
            txt = fh.read().strip()
    except (OSError, UnicodeDecodeError):
        return None
    if txt == "max":  # cgroup v2 unlimited sentinel
        return None
    try:
        return int(txt)
    except ValueError:
        return None


#: Upper bound on one ``memory.stat`` read; the real file is a few KB.
_MEMORY_STAT_READ_CAP = 64 * 1024


def _read_reclaimable_file_bytes(directory: PurePosixPath | Path, v2: bool) -> int:
    """Clean page cache charged to a cgroup, in bytes; 0 when unreadable.

    A cgroup's ``memory.current`` (v1: ``memory.usage_in_bytes``) counts the
    page cache its members touched. On a build-heavy host that cache fills the
    group up to its ceiling and stays there, so ``limit - usage`` reads as zero
    headroom while almost all of it is cache the kernel drops on demand.
    Both file LRU lists are reclaimed before the kernel throttles at
    ``memory.high`` or OOM-kills at ``memory.max``: active pages are only
    demoted first. So the figure is ``active_file + inactive_file`` less the
    dirty and writeback pages, which must reach disk before they can go.
    Anonymous memory and ``shmem`` (tmpfs, which sits on the anon lists and
    cannot be dropped without swap) stay counted as used. Host ``MemAvailable``
    also counts most file cache as available, so the two probes roughly agree.

    v2 ``memory.stat`` is hierarchical. v1 keeps the subtree figures in the
    ``total_`` keys. Any unparseable value returns 0, so usage counts in full.
    Read through ``kiro_crew.subagent``'s ``open`` for the same reason as
    :func:`_read_int_file`.
    """
    # The file LRU lists, then the dirty and writeback pages on them.
    if v2:
        reclaimable = ("inactive_file", "active_file")
        unreclaimable = ("file_dirty", "file_writeback")
    else:
        reclaimable = ("total_inactive_file", "total_active_file")
        unreclaimable = ("total_dirty", "total_writeback")
    values: dict[str, int] = {}
    try:
        with open(str(directory / "memory.stat"), encoding="ascii") as fh:
            # A kernel-written file of ~40 short lines; the cap only keeps a
            # read on a fabricated or unexpected file bounded.
            text = fh.read(_MEMORY_STAT_READ_CAP)
        for line in text.splitlines():
            name, _, value = line.partition(" ")
            if name in reclaimable or name in unreclaimable:
                values[name] = max(0, int(value))
    except (OSError, UnicodeDecodeError, ValueError):
        return 0
    cache = sum(values.get(name, 0) for name in reclaimable)
    pinned = sum(values.get(name, 0) for name in unreclaimable)
    return max(0, cache - pinned)


def _working_set(directory: PurePosixPath | Path, v2: bool, usage: int) -> int:
    """*usage* minus the group's clean page cache, never below zero.

    The two files are read at different instants, so the cache figure can
    briefly exceed the usage figure; the floor keeps headroom from ever
    reading larger than the limit itself.
    """
    return max(0, usage - _read_reclaimable_file_bytes(directory, v2))


def _cgroup_memory_roots() -> list[tuple[PurePosixPath, PurePosixPath, bool]]:
    """Return (process directory, mount boundary, v2) for visible memory mounts.

    Both tables are read as bytes and split only at LF, and mountinfo's fields only at
    one space: the kernel prints a group's path raw, writes a space, tab, newline or
    backslash in a mount path as a backslash and three octal digits, and prints every
    other byte, a CR or a no-break space included, as it is.
    """
    try:
        with open("/proc/self/cgroup", "rb") as handle:
            memberships = handle.read().split(b"\n")
        with open("/proc/self/mountinfo", "rb") as handle:
            mounts = handle.read().split(b"\n")
    except OSError:
        memberships, mounts = [], []

    groups: dict[bool, PurePosixPath] = {}
    for line in memberships:
        fields = line.split(b":", 2)
        if len(fields) != 3:
            continue
        if fields[0] == b"0" and not fields[1]:
            v2 = True
        elif b"memory" in fields[1].split(b","):
            v2 = False
        else:
            continue
        membership = PurePosixPath(os.fsdecode(fields[2]))
        if membership.is_absolute() and ".." not in membership.parts:
            groups[v2] = membership

    roots = []
    for line in mounts:
        before, separator, after = line.partition(b" - ")
        fields, fs = before.split(b" "), after.split(b" ")
        if not separator or len(fields) < 6 or len(fs) < 3:
            continue
        v2 = fs[0] == b"cgroup2"
        if not v2 and not (fs[0] == b"cgroup" and b"memory" in fs[2].split(b",")):
            continue
        group = groups.get(v2)
        if group is None:
            continue
        paths = fields[3:5]
        if b"\\" in before:
            # Every escape starts with a backslash, and the kernel escapes a backslash
            # itself, so a line without one has nothing to decode. Imported only then,
            # so the common read does not load the launcher program and its parts.
            from kiro_crew.sandbox_launcher_program import _unescape_mount_point

            paths = [_unescape_mount_point(field) for field in paths]
        root, mount = (PurePosixPath(os.fsdecode(field)) for field in paths)
        if not root.is_absolute() or not mount.is_absolute():
            continue
        try:
            relative = group.relative_to(root)
        except ValueError:
            continue  # This bind mount does not expose our cgroup.
        roots.append((mount / relative, mount, v2))

    if not roots:
        # Preserve the root-only probe on hosts without readable proc metadata.
        for directory, v2 in (("/sys/fs/cgroup", True), ("/sys/fs/cgroup/memory", False)):
            path = PurePosixPath(directory)
            roots.append((path, path, v2))
    return roots


def _cgroup_available_gb(*, measured_only: bool = False) -> float:
    """Cgroup memory headroom (GB) from whichever ceiling binds, or -1.0 if none.

    Two cgroups can bound the agents this host runs, and either may be the
    binding one:

    * the **process's own cgroup ancestry** (the container's limit when the
      gateway runs inside a memory-limited container) -- see
      :func:`_container_cgroup_available_gb`;
    * the **agents slice** (``kirocrew-agents.slice``), the aggregate ceiling
      the sandbox itself places on every agent process on a bare Linux host --
      see :func:`_agents_slice_available_gb`.

    The slice is a sibling of the gateway's own cgroup, not an ancestor, so the
    ancestry walk never sees it; and the walk reads hard limits only, never
    ``memory.high``, which is the ceiling the kernel throttles at. Without the
    slice term a bare host with tens of GB free reads as "ample" while agent
    process memory has already filled that ceiling, so admission keeps
    admitting into a throttle that reclaim cannot relieve. Both terms measure
    the working set, so a slice held at ``memory.high`` only by clean page
    cache is not refused; ``sandbox.agents_slice_throttling`` still reports
    that state to the cold-start handshake. The tighter of the two readings is
    returned; -1.0 only when neither constrains (``dynamic-subagent-sizing.md``
    §9). ``measured_only`` is passed to :func:`_container_cgroup_available_gb`.
    """
    container_gb = (
        _container_cgroup_available_gb(measured_only=True)
        if measured_only
        else _container_cgroup_available_gb()
    )
    readings = [gb for gb in (container_gb, _agents_slice_available_gb()) if gb >= 0]
    return min(readings) if readings else -1.0


def _container_cgroup_available_gb(
    *, measured_only: bool = False, excluding: Path | None = None
) -> float:
    """Tightest visible cgroup headroom (GB) agent work runs under, or -1.0 if unlimited/unknown.

    The headroom half of :func:`_container_cgroup_reading` over the levels that
    hold the agents slice (``CGROUP_SCOPE_AGENTS``), leaving out the level at
    *excluding*.
    """
    return _container_cgroup_reading(
        measured_only=measured_only, scope=CGROUP_SCOPE_AGENTS, excluding=excluding
    )[1]


#: Which levels of the process's own cgroup ancestry a reading counts. ``own``:
#: every level, the limit this process is killed at. ``agents``: only the levels
#: whose subtree holds the agents slice, the limits agent work runs under.
#: ``gateway``: only the levels that do not, a cap on this process alone (a
#: dev-fleet pod unit's ``MemoryMax``) that stopping agents cannot relieve.
#: Without an agents slice in view, agents run in this process's own cgroup, so
#: ``agents`` counts every level and ``gateway`` none.
CGROUP_SCOPE_OWN = "own"
CGROUP_SCOPE_AGENTS = "agents"
CGROUP_SCOPE_GATEWAY = "gateway"


def _bounds_agents(directory: PurePosixPath, slice_dir: Path | None) -> bool:
    """Whether a limit at *directory* bounds agent work: True without a slice.

    It does when the slice sits at or under *directory* (a container or the user
    manager above both), and when *directory* sits at or under the slice (an
    agent's own scope, its instance slice, a tool server inside it).
    """
    if slice_dir is None:
        return True
    slice_path = PurePosixPath(slice_dir)
    return slice_path.is_relative_to(directory) or directory.is_relative_to(slice_path)


def _agent_spawns_wrapped() -> bool:
    """Whether this process places new agents in the agents slice.

    The same two checks ``sandbox.cgroup_scope_argv`` makes before it wraps a
    spawn: without them a spawn inherits this process's own cgroup, so every
    level of it bounds agent work, whichever slice another instance left active.
    """
    return _probe_cgroup_scope()[0] and bool(
        platform_compat.trusted_system_bin_quiet("systemd-run")
    )


def _cgroup_level_readings(
    *, measured_only: bool, scope: str, excluding: Path | None = None
) -> list[tuple[int, float]]:
    """``(limit bytes, headroom GB)`` for each limited level *scope* counts but *excluding*.

    Headroom is ``-1.0`` for a level whose usage cannot be read when
    *measured_only*, else ``0.0`` for it. See :func:`_container_cgroup_reading`.
    """
    readings: list[tuple[int, float]] = []
    skipped = None if excluding is None else PurePosixPath(excluding)
    slice_dir = None
    # An agent started while scopes were away still runs in this process's own
    # cgroup, so every level bounds agent work until it exits.
    if scope != CGROUP_SCOPE_OWN and _agent_spawns_wrapped() and not unscoped_agent_running():
        # Before the first scope brings the slice up its directory is absent, and
        # the next wrapped spawn still lands there.
        slice_dir = _agents_slice_cgroup_dir() or _agents_slice_expected_cgroup_dir()
    for leaf, mount, v2 in _cgroup_memory_roots():
        limit_name = "memory.max" if v2 else "memory.limit_in_bytes"
        usage_name = "memory.current" if v2 else "memory.usage_in_bytes"
        # A slice outside this mount cannot be placed in it, so every level counts.
        in_view = slice_dir if _bounds_agents(mount, slice_dir) else None
        directory = leaf
        while True:
            bounds = not v2 or _bounds_agents(directory, in_view)
            in_scope = directory != skipped and (
                scope == CGROUP_SCOPE_OWN
                or (scope == CGROUP_SCOPE_AGENTS and bounds)
                or (scope == CGROUP_SCOPE_GATEWAY and not bounds)
            )
            # Older v1 kernels can disable descendant accounting per group.
            if in_scope and (
                v2
                or directory == leaf
                or _read_int_file(str(directory / "memory.use_hierarchy")) == 1
            ):
                limit = _read_int_file(str(directory / limit_name))
                current = _read_int_file(str(directory / usage_name))
                if limit is not None and 0 <= limit < _CGROUP_UNLIMITED:
                    # No spare capacity is established when usage is unknown.
                    if current is not None and current >= 0:
                        headroom = max(
                            0.0, (limit - _working_set(directory, v2, current)) / (1024**3)
                        )
                    else:
                        headroom = -1.0 if measured_only else 0.0
                        # The cause names the spawn gate's figure, which a
                        # gateway-only level never reaches.
                        if scope != CGROUP_SCOPE_GATEWAY:
                            _memory_check_cause.value = MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE
                    readings.append((limit, headroom))
            if directory == mount:
                break
            directory = directory.parent
    return readings


def _container_cgroup_reading(
    *, measured_only: bool = False, scope: str = CGROUP_SCOPE_OWN, excluding: Path | None = None
) -> tuple[int | None, float]:
    """Tightest visible cgroup memory limit (bytes) and headroom (GB) under it.

    ``(None, -1.0)`` when no level carries a finite limit. *scope* picks the
    levels (:data:`CGROUP_SCOPE_OWN`), and a level at *excluding* is left out.
    Spawn admission and the posture read the ``agents`` headroom
    (:func:`_container_cgroup_available_gb`), and so does the dashboard's memory
    gauge; session import admission reads ``own``, because an import parses in
    this process; ``resource_status`` reports ``gateway`` apart
    (:func:`gateway_cgroup_levels`). A level bounds agents when the slice is at or
    under it or it is at or under the slice (:func:`_bounds_agents`). The slice is
    matched on the v2 hierarchy only, and only under the mount being walked: a v1
    level, or a level of a mount the slice is not under, always counts as one
    agents run under.

    Reads cgroup v2 (``memory.max``/``memory.current``) then v1
    (``memory.limit_in_bytes``/``memory.usage_in_bytes``) at the process's
    cgroup and its visible ancestors. Each limit is paired with usage at the
    SAME level, including siblings charged to a parent. A finite limit with
    unknown usage contributes zero headroom, never zero usage. Ancestors
    hidden above a mount cannot be measured. Usage excludes the level's
    clean page cache (:func:`_read_reclaimable_file_bytes`). An unknown usage
    records :data:`MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE` so a deferral can say
    the headroom is unknown rather than exhausted. ``measured_only`` leaves
    such a level out of the minimum instead, so the result is the tightest
    headroom that was measured (the cause is still recorded).
    """
    readings = _cgroup_level_readings(measured_only=measured_only, scope=scope, excluding=excluding)
    if not readings:
        return None, -1.0
    measured = [headroom for _limit, headroom in readings if headroom >= 0]
    return min(limit for limit, _headroom in readings), min(measured) if measured else -1.0


def gateway_cgroup_levels() -> list[tuple[int, float]]:
    """The caps on this process alone: ``(limit bytes, headroom GB)`` per measured level.

    The ``gateway`` scope: empty when every limited level also bounds agent work,
    as it does for any process inside the agents slice. Each limit stays paired
    with its own headroom, so a low level is judged against its own size.
    Reported and alerted on by ``resource_status``, never gated on: the agents it
    would stop run outside it.
    """
    return [
        reading
        for reading in _cgroup_level_readings(measured_only=True, scope=CGROUP_SCOPE_GATEWAY)
        if reading[1] >= 0
    ]


#: Upper bound on one small cgroup, PSI or kernel file read (``cgroup.controllers``,
#: ``cgroup.events``, ``/proc/cgroups``, ``/proc/cmdline``, ``memory.pressure``); each
#: is a few lines.
_CGROUP_FLAGS_READ_CAP = 4096


def _read_cgroup_text(path: str) -> str | None:
    """The text of a small cgroup or PSI file, or None when unreadable.

    Read through ``kiro_crew.subagent``'s ``open`` for the same reason as
    :func:`_read_int_file`.
    """
    try:
        with open(path, encoding="ascii") as fh:
            return fh.read(_CGROUP_FLAGS_READ_CAP)
    except (OSError, UnicodeDecodeError):
        return None


def _read_cgroup_flags(path: str) -> list[str] | None:
    """The whitespace-separated words of a small cgroup file, or None when unreadable."""
    text = _read_cgroup_text(path)
    return None if text is None else text.split()


def _memory_controller_off() -> bool:
    """Whether the kernel was booted with the memory controller off, on positive evidence only.

    ``cgroup_disable=`` naming ``memory`` on the kernel command line, or a ``memory`` row
    in ``/proc/cgroups`` whose ``enabled`` is 0. No cgroup anywhere then carries a memory
    limit, so none can be out of view. A missing row is no evidence: from Linux 6.12,
    ``/proc/cgroups`` lists ``memory`` only when the kernel also builds the cgroup v1
    memory controller (``CONFIG_MEMCG_V1``, off by default).
    """
    for word in (_read_cgroup_text("/proc/cmdline") or "").split():
        name, _, value = word.partition("=")
        if name == "cgroup_disable" and "memory" in value.split(","):
            return True
    for line in (_read_cgroup_text("/proc/cgroups") or "").splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[0] == "memory":
            return fields[3] == "0"
    return False


def out_of_view_memory_pressure_file() -> str | None:
    """The topmost visible cgroup's ``memory.pressure`` while the memory cgroup is out of view.

    Out of view, on Linux cgroup v2 and on positive evidence only: the topmost cgroup
    this process can see (its cgroup2 mount) is a child cgroup, which ``cgroup.events``
    marks (the real root has none), its ``cgroup.controllers`` does not list
    ``memory``, and the kernel was not booted with the memory controller off
    (:func:`_memory_controller_off`). The kernel then charges the process's memory to
    the nearest ancestor that has the controller, above the mount, so
    :func:`_container_cgroup_reading` finds no limit and the free figure is the host's
    ``MemAvailable`` while that ancestor's limit can already be forcing reclaim. That
    cgroup's own pressure file still counts the stalls of every task in view, and of no
    task outside it. Of several cgroup2 mounts in view, the topmost is the one farthest
    above this process's cgroup.

    None when any memory accounting is in view (a cgroup v1 memory hierarchy, which
    holds the controller so the cgroup2 files say nothing about memory, or a cgroup2
    mount at the real root or with the controller), when the kernel was booted with
    the memory controller off, when a cgroup file in view is unreadable, and off Linux.
    """
    if not platform_compat.IS_LINUX:
        return None
    views = []
    for leaf, mount, v2 in _cgroup_memory_roots():
        if not v2:
            return None
        controllers = _read_cgroup_flags(str(mount / "cgroup.controllers"))
        events = _read_cgroup_flags(str(mount / "cgroup.events"))
        if controllers is None or events is None or "memory" in controllers:
            return None
        views.append((len(leaf.relative_to(mount).parts), str(mount / "memory.pressure")))
    if not views or _memory_controller_off():
        return None
    return max(views)[1]


def out_of_view_memory_stall_us() -> int | None:
    """The topmost visible cgroup's total ``full`` memory stall while out of view.

    The ``total=`` field, in microseconds, of the ``full`` line in
    :func:`out_of_view_memory_pressure_file`: the time every task in that cgroup
    stalled on memory at once, counted since the cgroup was made. A caller turns two
    readings into the share of time stalled between them. None while the memory
    cgroup is in view, and when the line is missing or malformed.
    """
    path = out_of_view_memory_pressure_file()
    text = None if path is None else _read_cgroup_text(path)
    for line in (text or "").splitlines():
        if not line.startswith("full "):
            continue
        for field in line.split()[1:]:
            name, _, value = field.partition("=")
            if name == "total":
                return int(value) if value.isdigit() else None
    return None


def _agents_slice_available_gb() -> float:
    """Headroom (GB) under the agents slice's own ceiling, or -1.0 if none applies.

    The slice carries two ceilings: ``memory.high`` (past it the kernel
    throttles-and-reclaims the whole subtree) and ``memory.max`` (past it the
    kernel OOM-kills a process). The lower one binds, so headroom is
    ``min(high, max) - working set``, floored at zero: usage can sit ABOVE
    ``memory.high`` while the kernel reclaims, and a negative figure would
    mislead every threshold comparison downstream. The working set is
    ``memory.current`` minus clean page cache
    (:func:`_read_reclaimable_file_bytes`); without that, a slice whose cache has
    filled it to ``memory.high`` reads as zero headroom and raises a critical
    memory alert on a host with hundreds of GB available.

    The slice directory comes from ``sandbox._agents_slice_cgroup_dir`` (which
    knows systemd's dash-hierarchy), or for a wrapped spawn before the slice is
    up, ``_agents_slice_expected_cgroup_dir``; the files are read through the same
    ``_read_int_file`` as the container probe so ``max`` and an absent file
    both mean "does not constrain". The level that binds is
    :func:`_agents_slice_binding`'s. -1.0 when not Linux or no ceiling is set,
    and for an unwrapped spawn when the slice is not materialized.
    """
    return _agents_slice_binding()[1]


def _agents_slice_binding() -> tuple[Path | None, float]:
    """The slice level whose ceiling binds agent memory, and its headroom (GB).

    ``(None, -1.0)`` when no level carries a ceiling. A wrapped spawn
    (:func:`_agent_spawns_wrapped`) lands in this instance's own child of the
    shared slice, where a pod puts its ``MemoryMax``, so that child, the shared
    slice and its parent ``kirocrew.slice`` each bound it, every ceiling paired
    with its own level's usage, even before the shared slice's directory exists.
    The same three bound a reader already inside the shared slice, such as a tool
    server in an agent's scope, which the sandbox keeps from wrapping. Any other
    unwrapped spawn enters none of them, and the shared slice alone is read for
    it, as before.
    """
    measured = [
        (level, gb)
        for level in _agents_slice_levels()
        if (gb := _slice_dir_headroom_gb(level)) >= 0
    ]
    if not measured:
        return None, -1.0
    return min(measured, key=lambda reading: reading[1])


def _agents_slice_levels() -> list[Path]:
    """The agents-slice levels that bound agent memory (:func:`_agents_slice_binding`), or ``[]``."""
    wrapped = _agent_spawns_wrapped()
    slice_dir = _agents_slice_cgroup_dir()
    if slice_dir is None and wrapped:
        # Before the first scope brings the slice up, the next spawn still lands there.
        slice_dir = _agents_slice_expected_cgroup_dir()
    if slice_dir is None:
        return []
    if wrapped or any(
        v2 and leaf.is_relative_to(PurePosixPath(slice_dir))
        for leaf, _mount, v2 in _cgroup_memory_roots()
    ):
        return [slice_dir / _agents_slice_name(), slice_dir, slice_dir.parent]
    return [slice_dir]


def _slice_dir_headroom_gb(slice_dir: Path) -> float:
    """``min(memory.high, memory.max) - working set`` at *slice_dir* in GB, or -1.0 when unset."""
    ceilings = [
        limit
        for limit in (
            _read_int_file(str(slice_dir / "memory.high")),
            _read_int_file(str(slice_dir / "memory.max")),
        )
        if limit is not None and limit < _CGROUP_UNLIMITED
    ]
    if not ceilings:
        return -1.0
    current = _read_int_file(str(slice_dir / "memory.current")) or 0
    return max(0.0, (min(ceilings) - _working_set(slice_dir, True, current)) / (1024**3))


def agent_memory_total_gb() -> float:
    """The memory agents can use in total (GB), or ``-1.0`` when none of it can be read.

    The total behind :func:`_available_memory_gb`'s free figure: the smallest
    readable of host RAM, the agents-scope container memory limit and the
    smallest agents-slice ceiling. The posture's percentage
    lines (``resource_status.resolve_memory_lines``) are taken of it. On macOS
    and Windows only host RAM counts. The gateway-only cap is left out: it does
    not bound agents.

    Each call reads the limits again so changes to the slice or container limit
    affect the percentage lines on the next sample.
    """
    return _read_agent_memory_total_gb()


def _read_agent_memory_total_gb() -> float:
    totals: list[float] = []
    try:
        host_mib = platform_compat.host_total_mib()
    except Exception:
        logger.debug("host total memory unreadable", exc_info=True)
        host_mib = 0
    if host_mib > 0:
        totals.append(host_mib / 1024)
    if platform_compat.IS_LINUX:
        # The container reading records a cause for the spawn gate to read; this
        # read decides nothing about a spawn, so leave the thread's cause as it was.
        cause = getattr(_memory_check_cause, "value", "")
        try:
            limit_bytes, _ = _container_cgroup_reading(scope=CGROUP_SCOPE_AGENTS)
            if limit_bytes is not None and limit_bytes > 0:
                totals.append(limit_bytes / (1024**3))
            slice_gb = _agents_slice_ceiling_gb()
            if slice_gb > 0:
                totals.append(slice_gb)
        except Exception:
            logger.debug("agent memory limits unreadable", exc_info=True)
        finally:
            _memory_check_cause.value = cause
    return min(totals) if totals else -1.0


def _agents_slice_ceiling_gb() -> float:
    """The smallest ``min(memory.high, memory.max)`` over the agents-slice levels (GB), or -1.0.

    The smallest ceiling, not the ceiling of the level with the least headroom: a
    pod's 32 GB child slice bounds its agents even while a 96 GB shared slice above
    it has less room left.
    """
    ceilings = [
        limit
        for level in _agents_slice_levels()
        for limit in (
            _read_int_file(str(level / "memory.high")),
            _read_int_file(str(level / "memory.max")),
        )
        if limit is not None and limit < _CGROUP_UNLIMITED
    ]
    return min(ceilings) / (1024**3) if ceilings else -1.0


def _auto_ceiling(cfg: KiroCrewConfig) -> int:
    """``agent.subagent_auto_max``, never below 3: the auto cap's count ceiling.

    With the runtime fabric on, chats that share (or a structural refusal) and nothing
    stored, it is ``FABRIC_SUBAGENT_AUTO_MAX`` (``limits_off.unless_unshared``). The
    route to more is an ``agent.max_subagents`` pin."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew import limits_off  # noqa: PLC0415 -- on only
        from kiro_crew.config.sections_defaults import FABRIC_SUBAGENT_AUTO_MAX

        try:
            value = int(cfg.agent.subagent_auto_max)
        except (AttributeError, TypeError, ValueError):
            return _LEGACY_DEFAULT_MAX
        key = "agent.subagent_auto_max"
        return max(
            _LEGACY_DEFAULT_MAX, limits_off.unless_unshared(key, FABRIC_SUBAGENT_AUTO_MAX, value)
        )
    try:
        return max(_LEGACY_DEFAULT_MAX, int(cfg.agent.subagent_auto_max))
    except (AttributeError, TypeError, ValueError):
        return _LEGACY_DEFAULT_MAX


def _configured_max_subagents(cfg: KiroCrewConfig) -> int:
    """``agent.max_subagents`` as an int; an unparseable value reads as the legacy 3."""
    try:
        return int(cfg.agent.max_subagents)
    except (AttributeError, TypeError, ValueError):
        return _LEGACY_DEFAULT_MAX


def subagent_count_ceiling(cfg: KiroCrewConfig) -> int:
    """The highest cap :func:`resolve_max_subagents` can return, from config alone.

    An explicit pin (floored at 3), else the auto ceiling. It never reads host
    memory, so the gateway boot path can size the MCP spawn gate's ceiling with
    it before the subagent manager exists; the gate only needs an upper bound,
    and the resolved cap (memory-dependent only in its fallbacks) never exceeds
    this figure.
    """
    configured = _configured_max_subagents(cfg)
    if configured > 0:
        return max(configured, _LEGACY_DEFAULT_MAX)
    return _auto_ceiling(cfg)


def compute_max_subagents(cfg: KiroCrewConfig) -> int:
    """The AUTO subagent cap (``agent.max_subagents == 0``): a high count ceiling.

    ``agent.subagent_auto_max`` (32 by default, never below 3) as written. It is
    NOT sized from host memory: memory is bounded per start by the spawn floor
    (``agent.spawn_min_memory_gb``), which prices every start at what it will
    settle at and queues the ones that would not leave the floor free. A count
    cap sized from the same memory on top of that floor only made a second
    chat's subagents wait for slots the first chat's wave held while memory was
    still free. The ceiling stands in for what the floor does not model -- the
    LLM provider's concurrency, and fd / PID limits -- so on any 16-32 GB host
    the floor is reached long before it.

    Where host memory cannot be read at all (no probe on this platform, or the
    read failed) the floor fails open, so the count is the only guard left and
    the cap falls back to the legacy 3 (``_LEGACY_DEFAULT_MAX``). A floor the
    operator disabled (``agent.spawn_min_memory_gb <= 0``) admits every start
    the same way, so there the count is sized from host memory instead
    (:func:`compute_memory_sized_parallel_cap`), the bound the floor would
    otherwise have provided.

    See ``dynamic-subagent-sizing.md``.
    """
    ceiling = _auto_ceiling(cfg)
    try:
        floor_off = float(cfg.agent.spawn_min_memory_gb) <= 0
    except (AttributeError, TypeError, ValueError):
        floor_off = False
    if floor_off:
        cap = compute_memory_sized_parallel_cap(cfg, settled=True)
        logger.info(
            "subagent auto cap = %d (agent.spawn_min_memory_gb disables the spawn "
            "floor, so the count is sized from host memory)",
            cap,
        )
        return cap
    if _available_memory_gb() <= 0:
        logger.info(
            "subagent auto cap = %d (memory unreadable, so the spawn floor cannot "
            "bound starts; fail-safe to the legacy default)",
            _LEGACY_DEFAULT_MAX,
        )
        return _LEGACY_DEFAULT_MAX
    logger.info("subagent auto cap = %d (agent.subagent_auto_max)", ceiling)
    return ceiling


def compute_memory_sized_parallel_cap(cfg: KiroCrewConfig, *, settled: bool = False) -> int:
    """A parallel-step count sized from host memory, for the TaskRunner's auto value.

    TaskRunner steps run on the runner lane, which no per-start memory floor
    prices, so their auto value (``taskrunner.max_parallel_steps == 0``) is the
    memory arithmetic the subagent cap does not use: a buffered memory
    budget divided by a per-agent memory cost, clamped to ``[3,
    agent.subagent_auto_max]``. CPU is deliberately not a term: over-committing
    memory ends in the OOM killer, while over-committing CPU only slows work
    down. Fails safe to the legacy 3 when memory cannot be read.

    ``settled`` prices from the settled runtime instead of the whole run (see
    :func:`_host_mem_term`): the subagent cap's disabled-floor fallback passes
    it, since it stands in for a floor that prices starts that way. The
    TaskRunner never does: nothing re-checks memory when a step starts, so its
    figure keeps the whole-run reserve for what its steps build and test.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():  # the fabric's raised default, when it applies
        hard_cap = _auto_ceiling(cfg)
    else:
        agent = cfg.agent
        hard_cap = max(_LEGACY_DEFAULT_MAX, agent.subagent_auto_max)
    lo = _LEGACY_DEFAULT_MAX
    mem_term = _host_mem_term(cfg, settled=settled)
    if mem_term is None:
        return lo
    return max(lo, min(mem_term, hard_cap))


def _host_mem_term(cfg: KiroCrewConfig, *, settled: bool = False) -> int | None:
    """How many agents fit in this host's available memory, or None when unreadable.

    The one place the memory arithmetic lives, for
    :func:`compute_memory_sized_parallel_cap`. It sizes the subagent cap only
    when the spawn floor is disabled.

    ``floor((avail * buf - pool_size * typical - heavy_peak) / typical)``:
    every slot is priced at a typical agent (median across agents of each
    agent's p50), and the heaviest agent's p90 (``heavy_peak``) is reserved
    once. By default both come from the whole-run peak ``mem_gb``, so the
    reserve covers that agent's growth after it starts, which no per-start
    price models. With ``settled`` they come from ``settled_gb`` instead: the
    agent's own processes -- kiro-cli and the MCP servers up once its session
    answered, idle -- read from dedicated runs only and aged out after
    ``SETTLED_SAMPLE_MAX_AGE_SECS``, exactly the figure the spawn floor prices
    a start at. A run's builds and test suites are not in it, so one 132 GB
    whole-run sample does not hold that count at its floor; growth after start
    is left to the buffer, as the floor leaves it.

    On macOS ``avail`` is the kernel figure less what our settled runtimes and
    shared sessions hold (:func:`_settled_runtime_hold_total_gb`): that figure counts
    their resident pages as available, so without it a count sized while our
    runtimes run would count their memory a second time as free. Linux and
    Windows readings already drop with resident memory.
    """
    agent = cfg.agent
    avail_gb = _available_memory_gb()
    if avail_gb <= 0:
        return None
    # On macOS the reading does not drop as our runtimes start, so what our
    # settled runtimes hold comes off it here, as the floor's reserve charges it.
    avail_gb = max(0.0, avail_gb - _settled_runtime_hold_total_gb(agent.subagent_cost_gb))
    buf = 1.0 - agent.subagent_mem_buffer_pct / 100.0
    if settled:
        from kiro_crew.subagent_cost import SETTLED_SAMPLE_MAX_AGE_SECS

        typical, heavy_peak = read_cap_costs(
            "settled_gb", dedicated_only=True, max_age_secs=SETTLED_SAMPLE_MAX_AGE_SECS
        )
    else:
        typical, heavy_peak = read_cap_costs("mem_gb")
    mem_cost = typical or agent.subagent_cost_gb or DEFAULT_SUBAGENT_COST_GB
    heavy_peak = heavy_peak or 0.0
    pool_size = cfg.session.pool_size
    slots = (avail_gb * buf - pool_size * mem_cost - heavy_peak) / mem_cost
    # Finite learned costs can still overflow the sizing arithmetic.
    if not math.isfinite(slots):
        return None
    return math.floor(slots)


def resolve_max_subagents(cfg: KiroCrewConfig) -> int:
    """Resolve the subagent count ceiling: the explicit value when > 0, else auto.

    ``agent.max_subagents == 0`` is the "auto" sentinel: :func:`compute_max_subagents`,
    the high ``agent.subagent_auto_max`` ceiling that memory (the spawn floor)
    reaches first. Never 0, so every consumer -- the manager, the prompt's
    ``{{MAX_SUBAGENTS}}``, the spawn tool description -- has a defined figure.
    See ``dynamic-subagent-sizing.md``.
    """
    configured = _configured_max_subagents(cfg)
    if configured > 0:
        # Floor an explicit pin of 1 or 2 to 3. The config loader and dashboard
        # API enforce this too; this covers a directly constructed config.
        return max(configured, _LEGACY_DEFAULT_MAX)
    return compute_max_subagents(cfg)


_CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
