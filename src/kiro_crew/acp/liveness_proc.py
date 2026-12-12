"""Process-tree readers for the liveness oracle: ``/proc`` helpers and darwin
``libproc`` backend.

Verdict readers are best-effort and answer None or empty on an error, so an
introspection failure never raises into liveness policy. Signal authorization
uses the separate ``strict_*`` readers: one unreadable task or child branch
answers None and withholds the whole cleanup tree. The ``/proc`` helpers take
``proc_root`` so tests can hand them a fake tree; :func:`select_darwin_backend`
picks :class:`LibprocBackend` on a host without procfs. A new process-tree reader
goes in this module; :mod:`kiro_crew.acp.liveness` re-exports every name here.
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from kiro_crew import platform_compat
from kiro_crew.acp.liveness_evidence import _DISPATCH_START_TOLERANCE_SECS, _READ_SYSCALL_NRS

#: The kernel serves ``/proc/<pid>/net/tcp{,6}`` a page per ``read()`` and resumes each
#: page by position inside a hash bucket, so a socket closing between two reads can make
#: one pass skip a row that was live the whole time. A caller that acts on "none found"
#: reads again, up to this many passes in all.
_NET_TCP_PASSES = 3

# ── /proc helpers (pure, best-effort — return None/empty on any error) ──


def _read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def read_pid_stat(proc_root: str, pid: int) -> tuple[str, float, int] | None:
    """Return ``(state, starttime_ticks, cpu_ticks)`` from ``/proc/<pid>/stat``.

    ``comm`` may contain spaces/parens, so fields are parsed after the LAST
    ``)``. Returns None when the process is gone or the line is malformed.
    """
    raw = _read_text(f"{proc_root}/{pid}/stat")
    if not raw:
        return None
    rparen = raw.rfind(")")
    if rparen < 0:
        return None
    fields = raw[rparen + 1 :].split()
    # fields[0] is stat field 3 (state); utime=14, stime=15, starttime=22
    # (1-based stat numbering) -> indexes 11, 12, 19 here.
    try:
        state = fields[0]
        cpu = int(fields[11]) + int(fields[12])
        starttime = float(fields[19])
    except (IndexError, ValueError):
        return None
    return state, starttime, cpu


def read_ppid(proc_root: str, pid: int) -> int | None:
    """Return the parent pid (stat field 4) of *pid*, or None when unreadable."""
    raw = _read_text(f"{proc_root}/{pid}/stat")
    if not raw:
        return None
    rparen = raw.rfind(")")
    fields = raw[rparen + 1 :].split() if rparen >= 0 else []
    try:
        return int(fields[1])
    except (IndexError, ValueError):
        return None


def descends_from(proc_root: str, pid: int, root: int) -> bool:
    """Whether *root* is *pid* or one of its ancestors, by following parent pids.

    The same answer as ``pid in iter_descendants(proc_root, root)``: a task's
    ``children`` file and its child's stat parent field are one kernel link. It
    reads one stat per generation instead of every task of the whole subtree,
    which is what a check on one tracked child of a shared runtime needs.
    """
    seen: set[int] = set()
    current: int | None = pid
    while current is not None and current > 0 and current not in seen:
        if current == root:
            return True
        seen.add(current)
        current = read_ppid(proc_root, current)
    return False


def iter_descendants(proc_root: str, pid: int) -> list[int]:
    """Return ``[pid, *descendants]`` via ``/proc/<p>/task/<tid>/children``.

    Best-effort BFS (mirrors runtime._iter_descendant_pids, parameterized on
    ``proc_root`` so the oracle stays a leaf module and tests can fake the
    tree). Returns ``[pid]`` when the children interface is unavailable.
    """
    order: list[int] = []
    visited: set[int] = set()
    stack = [pid]
    while stack:
        p = stack.pop()
        if p in visited:
            continue
        visited.add(p)
        order.append(p)
        try:
            entries = os.listdir(f"{proc_root}/{p}/task")
        except OSError:
            continue
        for tid in entries:
            tokens = (_read_text(f"{proc_root}/{p}/task/{tid}/children") or "").split()
            for tok in tokens:
                try:
                    cpid = int(tok)
                except ValueError:
                    continue
                if cpid not in visited:
                    stack.append(cpid)
    return order


def strict_direct_children(proc_root: str, pid: int) -> list[int] | None:
    """Return every direct child of *pid*, or None if any branch is unreadable.

    Cleanup authority cannot use :func:`direct_children`'s empty-on-error
    contract. Every numeric task must expose its ``children`` file, every token
    must be a positive PID, and one child cannot appear under two task rows.
    """
    try:
        tids = os.listdir(f"{proc_root}/{pid}/task")
    except OSError:
        return None
    numeric_tids = [tid for tid in tids if tid.isdigit()]
    if not numeric_tids:
        return None
    children: list[int] = []
    seen: set[int] = set()
    for tid in numeric_tids:
        raw = _read_text(f"{proc_root}/{pid}/task/{tid}/children")
        if raw is None:
            return None
        for token in raw.split():
            try:
                child = int(token)
            except ValueError:
                return None
            if child <= 0:
                return None
            if child in seen:
                return None
            seen.add(child)
            children.append(child)
    return children


def strict_descendants(proc_root: str, pid: int) -> list[int] | None:
    """Return ``[pid, *descendants]`` only after a complete procfs walk.

    A process disappearing, an unreadable task row, or one PID appearing below
    two parents makes the snapshot inconclusive. This stricter contract is for
    signal authorization; liveness keeps using :func:`iter_descendants`.
    """
    order = [pid]
    parents: dict[int, int] = {}
    index = 0
    while index < len(order):
        parent = order[index]
        index += 1
        children = strict_direct_children(proc_root, parent)
        if children is None:
            return None
        for child in children:
            previous_parent = parents.get(child)
            if child == pid or (previous_parent is not None and previous_parent != parent):
                return None
            if previous_parent is None:
                parents[child] = parent
                order.append(child)
    return order


def direct_children(proc_root: str, pid: int) -> list[int]:
    """*pid*'s direct children from ``/proc/<pid>/task/<tid>/children``.

    Empty both for a childless process and for an unreadable interface; the one
    caller only uses it to widen an exclusion, where either reading is safe.
    """
    children: list[int] = []
    try:
        tids = os.listdir(f"{proc_root}/{pid}/task")
    except OSError:
        return children
    for tid in tids:
        for tok in (_read_text(f"{proc_root}/{pid}/task/{tid}/children") or "").split():
            try:
                children.append(int(tok))
            except ValueError:
                continue
    return children


def children_interface_readable(proc_root: str, pid: int) -> bool:
    """Whether *pid*'s child list can be read at all.

    ``iter_descendants`` walks ``/proc/<p>/task/<tid>/children`` and returns just
    ``[pid]`` both for a genuinely childless process and for a host where that
    interface does not exist (no procfs, a kernel built without
    CONFIG_PROC_CHILDREN, a sandbox that hides the subtree). Only the first case
    is evidence about the tree, so the absent-shell-child claim requires this to
    be True — the file reading as EMPTY is the proof, its content is not.
    """
    try:
        tids = os.listdir(f"{proc_root}/{pid}/task")
    except OSError:
        return False
    return any(_read_text(f"{proc_root}/{pid}/task/{tid}/children") is not None for tid in tids)


def read_cmdline(proc_root: str, pid: int) -> str:
    raw = _read_text(f"{proc_root}/{pid}/cmdline")
    if not raw:
        return ""
    return raw.replace("\0", " ").strip()


def read_io_bytes(proc_root: str, pid: int) -> int | None:
    """Sum of rchar+wchar from ``/proc/<pid>/io`` (any byte movement counts)."""
    raw = _read_text(f"{proc_root}/{pid}/io")
    if not raw:
        return None
    total = 0
    seen = False
    for line in raw.splitlines():
        if line.startswith(("rchar:", "wchar:")):
            try:
                total += int(line.split(":", 1)[1])
                seen = True
            except (IndexError, ValueError):
                continue
    return total if seen else None


def read_wchan(proc_root: str, pid: int) -> str:
    return (_read_text(f"{proc_root}/{pid}/wchan") or "").strip()


def blocked_read_fd(proc_root: str, pid: int) -> int | None:
    """The fd a process is blocked in read(2) on, from ``/proc/<pid>/syscall``.

    Returns None when the process is not blocked in a read syscall (or the
    interface is unavailable). Accepts the x86_64 and aarch64 read numbers.
    """
    raw = _read_text(f"{proc_root}/{pid}/syscall")
    if not raw:
        return None
    parts = raw.split()
    if len(parts) < 2:
        return None
    try:
        nr = int(parts[0])
        fd = int(parts[1], 16)
    except ValueError:
        return None
    if nr not in _READ_SYSCALL_NRS:
        return None
    return fd


def fd_target(proc_root: str, pid: int, fd: int) -> str:
    try:
        return os.readlink(f"{proc_root}/{pid}/fd/{fd}")
    except OSError:
        return ""


def pipe_writer_pid(proc_root: str, pids: list[int], target: str, reader: int) -> int | None:
    """A pid in *pids* other than *reader* holding pipe *target* open for writing.

    Reads ``/proc/<pid>/fd`` links and the ``flags`` line of ``fdinfo``
    (``O_WRONLY`` / ``O_RDWR``). None when no such holder is found.
    """
    for p in pids:
        if p == reader:
            continue
        try:
            fds = os.listdir(f"{proc_root}/{p}/fd")
        except OSError:
            continue
        for fd in fds:
            if not fd.isdigit() or fd_target(proc_root, p, int(fd)) != target:
                continue
            m = re.search(
                r"^flags:\s*([0-7]+)$", _read_text(f"{proc_root}/{p}/fdinfo/{fd}") or "", re.M
            )
            if m and int(m.group(1), 8) & 3:
                return p
    return None


def socket_inodes(proc_root: str, pid: int) -> set[str]:
    """Socket inode numbers held open by *pid* (from ``/proc/<pid>/fd``)."""
    inodes: set[str] = set()
    try:
        fds = os.listdir(f"{proc_root}/{pid}/fd")
    except OSError:
        return inodes
    for fd in fds:
        try:
            target = os.readlink(f"{proc_root}/{pid}/fd/{fd}")
        except OSError:
            continue
        if target.startswith("socket:["):
            inodes.add(target[len("socket:[") : -1])
    return inodes


def established_inodes(proc_root: str, pid: int) -> set[str]:
    """Inodes of ESTABLISHED TCP sockets in *pid*'s network namespace.

    Reads ``/proc/<pid>/net/tcp{,6}`` (namespace-correct — the sandboxed
    runtime may not share the host's net view). State ``01`` = ESTABLISHED.
    """
    inodes: set[str] = set()
    for name in ("tcp", "tcp6"):
        raw = _read_text(f"{proc_root}/{pid}/net/{name}")
        if not raw:
            continue
        for line in raw.splitlines()[1:]:
            parts = line.split()
            if len(parts) > 9 and parts[3] == "01":
                inodes.add(parts[9])
    return inodes


def _is_loopback_hex(addr: str) -> bool:
    """Whether a ``/proc/net/tcp{,6}`` address column names a loopback peer.

    IPv4 is one little-endian word, so the first octet is the LAST byte
    (``0100007F`` is 127.0.0.1). IPv6 is four little-endian words: ``::1`` is
    ``...01000000`` and a v4-mapped ``::ffff:127.x`` ends in a word whose last
    byte is ``7F``.
    """
    host = addr.split(":", 1)[0].upper()
    if len(host) == 8:
        return host.endswith("7F")
    if len(host) == 32:
        if host == "00000000000000000000000001000000":
            return True
        return host[:24] == "0000000000000000FFFF0000" and host.endswith("7F")
    return False


def remote_established_inodes(proc_root: str, pid: int) -> set[str]:
    """Inodes of ESTABLISHED TCP sockets whose peer is not loopback.

    Same source as :func:`established_inodes`. A loopback peer is a local
    service, most often Kiro Crew's own gateway, which the in-tree MCP servers
    reach over ``127.0.0.1`` and which a long-blocking tool such as
    ``spawn_sub_agents`` legitimately waits on for its whole run.
    """
    inodes: set[str] = set()
    for name in ("tcp", "tcp6"):
        raw = _read_text(f"{proc_root}/{pid}/net/{name}")
        if not raw:
            continue
        for line in raw.splitlines()[1:]:
            parts = line.split()
            if len(parts) > 9 and parts[3] == "01" and not _is_loopback_hex(parts[2]):
                inodes.add(parts[9])
    return inodes


def steady_now() -> float | None:
    """A step-immune reading paired with :func:`boottime_now` on darwin.

    ``CLOCK_MONOTONIC`` there keeps counting through sleep (unlike
    ``time.monotonic()``, which is ``mach_absolute_time`` and stops), so the pair
    (wall stamp, steady stamp) taken at dispatch lets a later probe check whether
    the wall clock has since moved by anything other than elapsed time. None on
    a platform whose process-start clock cannot step (Linux dates processes on
    ``CLOCK_BOOTTIME``), and wherever the clock is unavailable — a consumer
    reads None as "cannot validate the wall clock", never as a time.
    """
    if sys.platform != "darwin":
        return None
    try:
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    except (AttributeError, OSError):  # pragma: no cover - platform dependent
        return None


# ── Darwin process backend (a host without procfs) ──

# Sample key for the darwin subtree CPU probe. Distinct from the ``/proc``
# walk's jiffies keys and from the portable root-only nanosecond key: three
# counters in three units, and a host must never diff one against another.
_DARWIN_CPU_KEY = "darwin_cpu"
# Evidence label naming what the darwin movement probe can and cannot see: CPU
# time across the subtree, no IO — libproc has no per-process byte counter.
_DARWIN_CPU_LABEL = "darwin cpu-only"
# Smallest subtree CPU delta, in nanoseconds per sample, the darwin probes count
# as movement: one Linux clock tick (10 ms at the usual 100 Hz). libproc reports
# CPU time at nanosecond resolution, so the idle timers of the runtime's MCP
# servers move the sum on every sample; ``/proc`` reads whole ticks, so that
# housekeeping reads as zero there. Below this floor a darwin sample reads flat,
# which is the same answer the Linux walk gives for the same quiet tree.
_DARWIN_CPU_FLOOR_NANOS = 10_000_000


@dataclass(frozen=True)
class ProcessRow:
    """One live, non-zombie process in the shape the shell-child matcher reads.

    ``started`` is the process's start on the :func:`boottime_now` clock (None
    when it cannot be dated, which the matcher reads as possibly-this-tool's).
    ``cmdline`` is argv joined by single spaces — the executable path alone when
    argv is unreadable, "" when nothing is — so the fragment match and the
    program-basename match run unchanged against it.
    """

    pid: int
    started: float | None
    cmdline: str


class DarwinProcessBackend(Protocol):
    """What the oracle asks of a host that has no ``/proc``.

    ``descendants`` answers the whole live subtree under ``root_pid`` (the root
    itself excluded, any order, zombies may be included) or None when the tree
    cannot be enumerated. ``direct_children`` returns one parent's complete
    child set or None; cleanup uses that narrower edge to bind a shell root to
    its harness. The two are kept apart because only an enumerated tree supports
    the absent-shell-child claim. ``row`` describes one live process, or answers
    None for one that is gone, a zombie, or unreadable — the shapes the ``/proc``
    walk skips as ``stat is None or state == "Z"``.
    ``cpu_nanos`` is the process's total CPU time, None when unreadable.
    ``established_tcp`` counts the process's ESTABLISHED TCP sockets to a
    non-loopback peer, None when unreadable. It is optional: the oracle reads a backend without it as having
    no socket view, so the socket-keyed tag is simply never set.
    ``environ`` is the exec-time environment, None when unreadable; also optional,
    and a backend without it names no shell child's session (:mod:`liveness_owner`).
    """

    def descendants(self, root_pid: int) -> list[int] | None: ...

    def direct_children(self, parent_pid: int) -> list[int] | None: ...

    def row(self, pid: int) -> ProcessRow | None: ...

    def cpu_nanos(self, pid: int) -> int | None: ...

    def established_tcp(self, pid: int) -> int | None: ...


class LibprocBackend:
    """The production darwin backend, over ``platform_compat``'s libproc probes.

    Every call is an in-process syscall on a same-uid process: no fork, no
    ``ps``, so it holds up on the oracle's cadence and inside the offloaded
    consult's timeout. Matching fidelity is argv when ``KERN_PROCARGS2`` reads
    (the normal case for the runtime's own children) and the executable path
    otherwise, where only the program-basename rule can match.
    """

    def direct_children(self, parent_pid: int) -> list[int] | None:
        # proc_listchildpids answers [] for both a childless and an unknown pid;
        # the parent's own facts make only the first one an observable edge set.
        if platform_compat.darwin_process_facts(parent_pid) is None:
            return None
        return platform_compat.darwin_child_pids(parent_pid)

    def descendants(self, root_pid: int) -> list[int] | None:
        # Only the root needs facts to tell "empty" from "gone"; an inner node
        # that is a zombie or already reaped is still part of a live tree here.
        if platform_compat.darwin_process_facts(root_pid) is None:
            return None
        order: list[int] = []
        visited = {root_pid}
        stack = [root_pid]
        while stack:
            parent = stack.pop()
            children = platform_compat.darwin_child_pids(parent)
            if children is None:
                # One unreadable branch makes the whole tree unobservable — a
                # partial list would ground an absence claim on missing data.
                return None
            for child in children:
                if child not in visited:
                    visited.add(child)
                    order.append(child)
                    stack.append(child)
        return order

    def row(self, pid: int) -> ProcessRow | None:
        facts = platform_compat.darwin_process_facts(pid)
        if facts is None or facts.zombie:
            return None
        argv = platform_compat.darwin_process_argv(pid)
        if argv:
            cmdline = " ".join(argv)
        else:
            cmdline = platform_compat.darwin_process_path(pid) or ""
        return ProcessRow(pid=pid, started=facts.start_secs, cmdline=cmdline)

    def cpu_nanos(self, pid: int) -> int | None:
        return platform_compat.proc_cpu_nanos_for_pid(pid)

    def established_tcp(self, pid: int) -> int | None:
        return platform_compat.darwin_established_tcp_count(pid)

    def environ(self, pid: int) -> list[bytes] | None:
        return platform_compat.darwin_process_environ(pid)


def select_darwin_backend(proc_root: str) -> DarwinProcessBackend | None:
    """The backend an oracle uses for *proc_root*, or None to walk ``/proc``.

    Selected on the platform AND on ``proc_root`` being absent, so a fake
    ``/proc`` tree handed to the oracle under test keeps the ``/proc`` walk on
    any host, and a Linux host with procfs never sees libproc.
    """
    if sys.platform == "darwin" and not os.path.exists(proc_root):
        return LibprocBackend()
    return None


# ── Windows process backend (Toolhelp, shell-tool checks only) ──

# Evidence label for the Windows movement probe: CPU time across the processes
# started since the dispatch, from ``GetProcessTimes``; no byte counter is read.
_WINDOWS_CPU_LABEL = "windows cpu-only"
# Seconds between the Windows FILETIME epoch (1601-01-01) and the Unix epoch.
_FILETIME_UNIX_OFFSET_SECS = 11_644_473_600


class WinProcessBackend:
    """The Windows backend for the oracle's SHELL-tool check, which only proves life.

    The MCP and model-wait probes keep their no-tree readings. Every read is
    query-only (a Toolhelp snapshot, ``GetProcessTimes`` and
    ``GetExitCodeProcess`` through query-limited handles): nothing is opened
    with terminate rights and nothing is signalled.
    """

    def descendants_created(self, root_pid: int) -> dict[int, float] | None:
        """*root_pid*'s live descendants -> creation time in Unix seconds.

        The walk is :func:`platform_compat.attributed_descendants`, so a child
        created before the parent it is listed under (a recycled pid's stray) is
        left out with its subtree. A descendant that has exited, or whose
        creation time cannot be read, is left out too: leaving a process out
        can only keep the verdict UNKNOWN. None when the root's own creation
        time cannot be read or the root has exited. A failed snapshot reads as
        no descendants.
        """
        root_token = platform_compat.process_start_time(root_pid)
        if not root_token or not platform_compat.pid_exists(root_pid):
            return None
        out: dict[int, float] = {}
        for pid in platform_compat.attributed_descendants(root_pid, root_token):
            try:
                # FILETIME: 100 ns ticks since 1601-01-01.
                created = int(platform_compat.process_start_time(pid) or "") / 10_000_000
            except ValueError:
                continue
            if platform_compat.pid_exists(pid):
                out[pid] = created - _FILETIME_UNIX_OFFSET_SECS
        return out

    def cpu_nanos(self, pid: int) -> int | None:
        return platform_compat.proc_cpu_nanos_for_pid(pid)


def select_windows_backend(proc_root: str) -> WinProcessBackend | None:
    """The Windows backend for *proc_root*, or None.

    Selected on the platform AND on ``proc_root`` being absent, as
    :func:`select_darwin_backend` is, so a fake ``/proc`` tree handed to the
    oracle under test keeps the ``/proc`` walk on any host.
    """
    if platform_compat.IS_WINDOWS and not os.path.exists(proc_root):
        return WinProcessBackend()
    return None


#: How long one walk of a runtime's subtree answers every oracle that asks for it,
#: counted from when the walk STARTED reading the tree to when the oracle asks. A
#: shared runtime hosts many sessions, so one tool check per session in a tool call
#: walked the same subtree once each, and at 4 conductors x 1000 workers those walks
#: held every subprocess-pool worker. A shared sample started at most this much
#: before the asking oracle's own reading would have, so a stuck tool is seen at
#: most one check cycle later; the oracle's own two-sample window
#: (``sample_min_secs``) is unchanged and is measured between walk starts.
TREE_SAMPLE_SHARE_SECS = 1.0
#: Entries older than this are dropped when a new one is stored, by a pass over the
#: table run at most once per :data:`TREE_SAMPLE_SHARE_SECS`, so no entry outlives
#: ``_TREE_SAMPLE_KEEP_SECS + TREE_SAMPLE_SHARE_SECS`` while walks run.
_TREE_SAMPLE_KEEP_SECS = 60.0

#: key -> (when its walk started reading, sample).
_tree_samples: dict[tuple[str, int], tuple[float, tuple[int, bool, int]]] = {}
_tree_walk_locks: dict[tuple[str, int], threading.Lock] = {}
_tree_samples_lock = threading.Lock()
#: ``"at"`` -> when the last pass over the table ran, on the walks' clock.
_tree_pruned: dict[str, float] = {}


class WalkDone:
    """One running shared walk: when it started reading, and its sample once it ends.

    Set once when the walk ends; callbacks added later run at once. ``sample`` stays
    None for a walk that raised. ``kind`` names what the walk reads (``"tree"``: the
    counters of :func:`shared_tree_sample`; ``"scan"``: the rows of
    :func:`shared_shell_scan`), so a rerun is never answered with the other kind.
    ``ended_at`` is set by a scan, on the clock its start was read from.
    """

    def __init__(self, key: tuple[str, int], started: float, kind: str = "tree") -> None:
        self.key = key
        self.started = started
        self.kind = kind
        self.ended_at: float | None = None
        self.read_at: float | None = None  # a scan's start on its caller's clock
        self.owners: dict[int, str | None] = {}  # pid -> its shell owner, in this reading
        self.sample: Any = None
        self._lock = threading.Lock()
        self._ended = False
        self._callbacks: list[Callable[[], None]] = []
        self._event = threading.Event()

    def add_callback(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if not self._ended:
                self._callbacks.append(callback)
                return
        callback()

    def set(self, sample: Any = None) -> None:
        with self._lock:
            self.sample = sample
            self._ended = True
            callbacks, self._callbacks = self._callbacks, []
        self._event.set()
        for callback in callbacks:
            callback()

    def wait(self) -> None:
        """Block this thread until the walk ends: for a caller that may not defer."""
        self._event.wait()

    @staticmethod
    def take_answer() -> Any:
        """The answer this thread's last shell scan call handed out, taken once."""
        answer, _waited.answer = getattr(_waited, "answer", None), None
        return answer

    @staticmethod
    def owner(pid: int, read: Callable[[], str | None]) -> str | None:
        """*pid*'s owner, read once per shell scan reading this thread was last handed."""
        owners = getattr(_waited, "owners", None)
        if owners is None:
            return read()
        if pid not in owners:
            owners[pid] = read()
        return owners[pid]


class WalkInFlight(BaseException):
    """Raised, instead of waiting, by a consult on the liveness pool.

    A ``BaseException``, so the oracle's ``except Exception`` guards let it through
    to ``consult_offloaded``, which waits for the walk on the event loop and runs the
    consult again. Carries the running walk's :class:`WalkDone`, and whether its
    sample can answer this consult (``joinable``: it started after the consult's
    ``newer_than``). The rerun takes a joinable walk's sample whatever its age; a walk
    that started too early is only waited for.
    """

    def __init__(self, done: WalkDone, *, joinable: bool) -> None:
        super().__init__("shared walk in flight")
        self.done = done
        self.joinable = joinable


_running_walks: dict[tuple[str, int], WalkDone] = {}
#: The walk a rerun waited for, set only while that rerun runs (:func:`after_walk`):
#: ``walk`` when it was joinable, ``too_early`` when it started before the consult ran.
_waited = threading.local()


def _hands_back_its_thread() -> bool:
    """Whether this thread is a liveness-pool worker, whose consult can run again."""
    from kiro_crew.executors import LIVENESS_THREAD_PREFIX

    return threading.current_thread().name.startswith(LIVENESS_THREAD_PREFIX)


def after_walk(
    done: WalkDone | None, call: Callable[..., tuple[str, str]], *args: Any
) -> tuple[str, str]:
    """Run a deferred consult's *call* again, answered by *done*'s sample if it fits.

    *done* is the joinable walk the consult waited for, or None for one that started
    too early. Its sample answers the rerun with no age test: the walk was already
    reading when the consult first ran, so the reading is no older than one the
    consult would have joined then.
    """
    return after_walk_since(done, None, call, *args)


def after_walk_since(
    done: WalkDone | None,
    too_early: WalkDone | None,
    call: Callable[..., tuple[str, str]],
    *args: Any,
) -> tuple[str, str]:
    """:func:`after_walk`, also told the walk that started too early, if that was it.

    *too_early* was still claimed in the table when the consult first looked. A new
    walk can only be claimed after *too_early* is popped from it, and that pop comes
    after the consult looked (its ``ended_at`` is written just before the pop), so any
    walk claimed later started after the consult first arrived and no earlier than
    *too_early*'s ``ended_at`` (:func:`shared_shell_scan`).
    """
    _waited.walk = done
    _waited.too_early = too_early
    try:
        return call(*args)
    finally:
        _waited.walk = None
        _waited.too_early = None


def shared_tree_sample(
    proc_root: str,
    root_pid: int,
    walk: Callable[[], tuple[int, bool, int]],
    *,
    newer_than: float | None = None,
    now: Callable[[], float] = time.monotonic,
    may_defer: bool = True,
) -> tuple[float, tuple[int, bool, int]]:
    """``(started_at, (io_total, io_seen, cpu_total))`` for *root_pid*'s subtree, shared.

    Every time here is when a walk STARTED reading the tree. A sample answers again
    if its walk started under :data:`TREE_SAMPLE_SHARE_SECS` before this call, and
    only one that started AFTER *newer_than* (the oracle passes its stored baseline's
    start plus its sample interval): a caller is never answered with the sample it
    already holds, nor with one whose start is too close to its baseline's to show
    movement. Otherwise it walks, and its walk answers the others.

    Callers asking for the same subtree at once wait for one walk. A liveness-pool
    consult (with *may_defer*) that finds the walk running raises
    :class:`WalkInFlight` instead of holding its thread while it waits; its rerun
    (:func:`after_walk`) takes that walk's sample if the walk started after
    *newer_than*, and otherwise starts or joins a newer one. The counters, not a
    verdict: every caller judges movement against its own baseline.
    """
    key = (proc_root, root_pid)

    def _fits(started: float) -> bool:
        return newer_than is None or started > newer_than

    def _reusable(held: tuple[float, tuple[int, bool, int]] | None, at: float) -> bool:
        # A walk that started after this call is as fresh as one of its own.
        return held is not None and held[0] > at - TREE_SAMPLE_SHARE_SECS and _fits(held[0])

    waited: WalkDone | None = getattr(_waited, "walk", None)
    if (
        waited is not None
        and waited.kind == "tree"
        and waited.key == key
        and waited.sample is not None
        and _fits(waited.started)
    ):
        return waited.started, waited.sample
    called_at = now()
    while True:
        # The claim IS the registration: in one critical section a caller either
        # finds a sample, finds the running walk, or becomes the walker and is
        # registered, so no thread ever waits on a walk nobody can see.
        with _tree_samples_lock:
            held = _tree_samples.get(key)
            if _reusable(held, called_at):
                assert held is not None
                return held
            running = _running_walks.get(key)
            if running is None:
                walk_lock = _tree_walk_locks.setdefault(key, threading.Lock())
                done = WalkDone(key, now())
                _running_walks[key] = done
                break
        if may_defer and _hands_back_its_thread():
            raise WalkInFlight(running, joinable=_fits(running.started))
        # One walk at a time per key: a caller that may not defer waits for the
        # running one, then looks again.
        running.wait()
    started = done.started
    try:
        # Taken only by the registered walker, so it is never waited on.
        with walk_lock:
            sample = walk()
    except BaseException:
        # Nothing was stored for this key, so no ageing would ever drop its lock.
        with _tree_samples_lock:
            _running_walks.pop(key, None)
            if key not in _tree_samples:
                _tree_walk_locks.pop(key, None)
        done.set()
        raise
    try:
        ended = now()
        with _tree_samples_lock:
            # A clock that went back counts as due, so an injected one never stalls it.
            last = _tree_pruned.get("at")
            due = last is None or not ended - TREE_SAMPLE_SHARE_SECS < last <= ended
            if due:
                _tree_pruned["at"] = ended
            stored = _tree_samples.items() if due else ()
            for old in [k for k, (t, _) in stored if ended - t > _TREE_SAMPLE_KEEP_SECS]:
                _tree_samples.pop(old, None)
                if old != key:
                    _tree_walk_locks.pop(old, None)
            _tree_samples[key] = (started, sample)
            _running_walks.pop(key, None)
    finally:
        # Whatever raised above, the claim is dropped and the waiters are woken,
        # outside any lock: a waiter finds the stored sample, or nothing and walks;
        # a deferred rerun takes this walk's sample from ``done`` even if it was
        # never stored (:func:`after_walk`), stamped by the same start.
        with _tree_samples_lock:
            if _running_walks.get(key) is done:
                _running_walks.pop(key)
        done.set(sample)
    return started, sample


#: Shell scans: (proc root, runtime pid) -> the scan of that runtime's subtree now
#: reading. Nothing is kept once a scan ends.
_running_scans: dict[tuple[str, int], WalkDone] = {}
_scans_lock = threading.Lock()
#: How long a finished scan answers a check dispatched before it: the blind window it adds.
SHELL_SCAN_SHARE_SECS = 10.0
_last_scans: dict[tuple[str, int], WalkDone] = {}


def shared_shell_scan(
    proc_root: str,
    runtime_pid: int,
    scan: Callable[[], list[Any]],
    *,
    now: Callable[[], float] = time.monotonic,
    may_defer: bool = True,
    since: float | None = None,
    clock: Callable[[], float] | None = None,
    trusted: Callable[[list[Any]], Any] = lambda _rows: None,
) -> list[Any]:
    """The rows of one scan of *runtime_pid*'s subtree that started after this call.

    The unmatched shell check reads every process under the runtime (its children,
    then each one's ``stat`` and ``cmdline``), and each session on a shared runtime
    read the same tree for itself. Here the checks that ask for the same subtree at
    once take one scan's rows: a scan answers a caller only if it STARTED READING
    after that caller arrived, so a caller is never answered with a reading older
    than its own would have been. A scan already reading when a caller arrives is
    waited for, and the next one answers it. No rows are kept once a scan ends: the
    callers that were waiting for it take them from its :class:`WalkDone`.

    A liveness-pool consult (with *may_defer*) that must wait raises
    :class:`WalkInFlight` instead of holding its thread, as
    :func:`shared_tree_sample` does; its rerun (:func:`after_walk_since`) takes a
    joinable scan's rows, or counts a too-early scan's end as its arrival.

    With *since* and *clock*, a finished scan read after *since* and under the window
    ago answers too, if *trusted* gives its rows an answer (left in ``_waited.answer``).
    """
    key = (proc_root, runtime_pid)
    _waited.answer = _waited.owners = None
    waited: WalkDone | None = getattr(_waited, "walk", None)
    if (
        waited is not None
        and waited.kind == "scan"
        and waited.key == key
        and waited.sample is not None
    ):
        return list(waited.sample)
    if since is not None and clock is not None:
        held = _last_scans.get(key)
        read_at = held.read_at if held is not None else None
        since += _DISPATCH_START_TOLERANCE_SECS  # one read just after the dispatch may predate it
        if read_at is not None and since < read_at <= clock() <= read_at + SHELL_SCAN_SHARE_SECS:
            _waited.owners = held.owners  # type: ignore[union-attr]
            if answer := trusted(rows := list(held.sample)):  # type: ignore[union-attr]
                _waited.answer = answer
                return rows
            _waited.owners = None
    too_early: WalkDone | None = getattr(_waited, "too_early", None)
    arrived = now()
    if (
        too_early is not None
        and too_early.kind == "scan"
        and too_early.key == key
        and too_early.ended_at is not None
    ):
        # The scan this consult waited for was still claimed when the consult first
        # looked. A new scan is claimed only after that one is popped, which is after
        # the consult looked and after its ``ended_at`` was written, so any scan
        # claimed since started after the consult's first arrival.
        arrived = min(arrived, too_early.ended_at)
    while True:
        with _scans_lock:
            running = _running_scans.get(key)
            if running is None:
                done = WalkDone(key, now(), kind="scan")
                done.read_at = clock() if clock is not None else None
                _running_scans[key] = done
                break
        joinable = running.started >= arrived
        if may_defer and _hands_back_its_thread():
            raise WalkInFlight(running, joinable=joinable)
        running.wait()
        if joinable and running.sample is not None:
            return list(running.sample)
    try:
        rows = scan()
    except BaseException:
        # A scan that raised gives its waiters no rows; they share the next scan.
        _end_scan(key, done, None, now)
        raise
    _end_scan(key, done, rows, now)
    _waited.owners = done.owners  # this caller's own reads fill the reading's answers
    return list(rows)


def _end_scan(
    key: tuple[str, int], done: WalkDone, rows: list[Any] | None, now: Callable[[], float]
) -> None:
    """Drop *done*'s claim and wake its waiters, outside any lock."""
    done.ended_at = now()
    with _scans_lock:
        if _running_scans.get(key) is done:
            _running_scans.pop(key)
    done.set(rows)
    with _scans_lock:  # only once its rows are set: a reader of _last_scans takes them
        if rows is not None and done.read_at is not None:
            keep = done.read_at - _TREE_SAMPLE_KEEP_SECS
            for old in [k for k, d in _last_scans.items() if (d.read_at or 0) < keep]:
                _last_scans.pop(old)
            _last_scans[key] = done
