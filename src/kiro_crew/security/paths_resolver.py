"""The bounded resolver: an agent-supplied path's canonical spellings, established under a deadline.

A path check runs synchronously on the event loop against an agent-supplied token, so a
stalled automount under that token would wedge the gateway. ``realpath`` therefore runs
in a child interpreter (``kiro_crew.subprocess_pool`` through
``executors.path_resolve_executor``) and the caller waits a bounded time. A miss raises
:class:`PathResolutionStalled`, which every gate refuses rather than falling back to the
lexical spelling, and opens a cooldown that refuses paths under the stalled prefix
without touching the filesystem until the mount answers again. The stall accounting
(the load arm, the blocked-syscall probe of the child) and the Windows alias folding live
here too. A change to how a path's canonical form is established goes here.

``kiro_crew.security.paths`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`); the target builder and the path
gates read it, and this module imports no other part of the path floor.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import ipaddress
import logging
import os
import platform
import posixpath
import re
import sys
import threading
import time
from concurrent.futures import TimeoutError as FuturesTimeoutError
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from kiro_crew.executors import path_resolve_executor
from kiro_crew.subprocess_pool import (
    OP_LONG_NAME_SPELLINGS,
    OP_NON_FOLDERS,
    OP_REALPATH_FILE_IN_FOLDER,
    OP_REALPATH_MANY,
    OP_REALPATH_SPELLINGS,
    OP_SAME_FOLDER,
    SubprocessPoolTimeout,
    SubprocessPoolUnavailable,
    pack_strings,
    unpack_strings,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

logger = logging.getLogger("kiro_crew.security.paths")


# ── Bounded symlink resolution for the sensitive-path gates ──
#
# ``os.path.realpath`` / ``Path.resolve`` ``lstat`` every component of the path
# they are handed.  The path gates hand them AGENT-SUPPLIED tokens -- including
# tokens that name nothing on this host at all, like the remote side of
# ``ssh host 'cd /home/user/ws && ...'`` -- and a component that lands on a
# stalled automount (macOS ``/home`` is an autofs map resolved through
# opendirectoryd; a dead NFS/SSHFS mount; a disconnected mapped drive) blocks in
# the kernel for as long as the mount does.  No exception is raised, so the
# ``except OSError`` around the call never fired: the call simply never
# returned.  Because :func:`is_sensitive_path` runs synchronously inside
# ``on_tool_call`` on the event loop, that was a loop
# wedge and the stall watchdog's dump-then-exit -- ten identical crash dumps on
# a corp macOS during a VPN transition, the loop parked in ``_joinrealpath`` for
# the full watchdog budget.  Widening the budget only moved the crash.
#
# So resolution runs on its own tiny pool and the caller waits a BOUNDED time.
# A timeout is NOT treated like the ``OSError`` fallback (lexical forms only):
# that would make the degraded state a lever -- stall one token under a wedged
# mount and, for the cooldown, a workspace symlink into a credential store
# would pass on its lexical spelling.  A path whose canonical form cannot be
# established is instead REFUSED (:class:`PathResolutionStalled`, fail-closed
# in every gate), the same posture the rest of the path floor takes when a proof
# is missing.  The cost is a false refusal of paths under a wedged mount for
# the cooldown window -- the ``ssh`` command above is refused for 30s during a
# VPN transition instead of killing the gateway -- and the refusal names why.
#
# A timeout also opens a short cooldown during which paths under the SAME
# prefix are refused without touching the filesystem: one tool call can
# carry many path tokens against the same wedged mount, each of which would
# otherwise pay the full timeout -- ten tokens at 2s would put the loop back
# past the watchdog.  The cooldown is scoped to the stalled prefix
# (:func:`_stall_prefix`), never process-wide, so a stall on ``/home/<user>``
# leaves ``/tmp`` and the workspace fully resolved.  It doubles on every
# repeat stall under the same prefix (up to the cap below).
#
# The ``realpath`` itself runs in a CHILD INTERPRETER (``kiro_crew.subprocess_pool``,
# ``executors.path_resolve_executor``), reached from the calling thread with
# ``call_op``: ``realpath`` is pure Python and reacquires the GIL twice per path
# component, so on a thread it paid one switch interval per component beside every
# other busy thread in the gateway and expired a budget the disk never touched.
# A child pays one handoff for the whole answer, and a child that misses
# the deadline is KILLED and respawned, so a stall costs one refused resolution
# rather than a pinned worker.
_PATH_RESOLVE_TIMEOUT_SECS = 2.0


# The ANCHOR REBUILD's own budget. One pool job there performs a few hundred
# `realpath` calls -- one per declared entry under `$HOME`, plus the override
# re-anchors -- where a candidate resolution performs one or two, so a single
# budget sized for the candidate leaves the rebuild running far closer to its
# ceiling -- measured with every override set: a cold rebuild resolves about 350
# paths in one request, ~21 ms median on an idle Linux host. Sizing this to the
# work actually done is what stops an
# ordinarily-slow rebuild from being mistaken for a wedged mount on a loaded host
# (4 xdist workers plus real-time antivirus on a 4-vCPU Windows runner is where it
# was first observed); raising `_PATH_RESOLVE_TIMEOUT_SECS` globally instead would
# relax the latency guarantee on the candidate path, which does not need it.
_PATH_RESOLVE_REBUILD_TIMEOUT_SECS = 8.0


# Fail-closed tightening: successful waits and stalls under DISTINCT prefixes all
# block the calling thread. Allow 12s total (one rebuild plus its maximum grace),
# leaving 13s of the 25s watchdog for heartbeat age and other tool-call work.
# Retain that spend until 25s after the LAST wait, not a fixed window boundary:
# otherwise two adjacent windows can spend twice the cap inside one watchdog gap.
#
# Only a thread that is RUNNING an event loop pays it (:func:`_running_event_loop`):
# the allowance exists for the loop's watchdog.  An off-loop caller has no cumulative
# allowance: under GIL contention its waits are mostly the thread's own wait for the
# GIL, so charging them refused plain files with no filesystem evidence.  A tool
# approval that judges agent-supplied paths off the loop (``HookManager.judge`` and
# the ACP tool-input scan) takes the same 12 s as ONE budget for its candidate paths
# instead (:func:`bounded_judgment`), so a call naming many distinct slow mounts
# cannot hold its worker for a budget per path.  Any other off-loop caller gets budget
# plus grace per path, and a wedged mount still refuses it: the first charged miss
# opens the prefix cooldown, which every thread honours, so later paths under that
# prefix are refused without a probe.
_PATH_RESOLVE_WAIT_CAP_SECS = 12.0


_PATH_RESOLVE_WAIT_WINDOW_SECS = 25.0


# A wait below this floor is resolver-pool round-trip overhead, not filesystem
# latency, so it is excluded from the cumulative spend above -- otherwise ordinary
# bulk work (a project-tree listing, a knowledge-indexing pass, a directory-wide
# path_contains_sensitive scan) accumulates thousands of sub-millisecond on-time
# waits and exhausts the allowance with zero mount evidence, trading the rare
# crash this bound removes for a reachable silent host-wide refusal instead.
# Measured on a 32-core host: 3000 calls against a healthy path cost 1.151s of
# accounted wait, 0.384ms/call -- 100ms is ~260x that overhead, so realistic pool
# jitter stays free, and 20x under the 2.0s default candidate budget, so it stays
# far below both a single missed-budget timeout and the slow-but-completing case
# this bound must still catch: a run of waits that each finish just under budget
# (13 at ~2s apiece is ~25s of loop block) all clear the floor and still count.
_PATH_RESOLVE_WAIT_FLOOR_SECS = 0.1


# How much longer a resolution that missed its budget is given to finish before the
# prefix is charged with a stall. A miss is not itself proof of a wedged mount -- a
# merely slow one completes -- and on any platform where the syscall probe below
# cannot discriminate, this is what separates the two, empirically rather than by
# syscall table. Paid at most once per prefix per cooldown, because the charge that
# follows a grace miss refuses later paths under the prefix without probing.
#
# The grace is FOLDED INTO the child's one deadline (budget plus grace) rather than
# waited as a second phase: a child that misses its deadline is destroyed, so there
# is nothing left to wait on, and a second request would be a re-probe, not a grace.
#
# Expressed as a FRACTION of the caller's budget, not a constant: the grace is "half
# again as long as this caller already agreed to wait", so a caller that deliberately
# chooses a tight budget keeps a tight worst case (the whole point of taking a budget
# per call) instead of inheriting a fixed multi-second tail. Capped so the generous
# rebuild budget cannot compound into the loop-stall watchdog this bound protects:
# 8s + 4s stays well inside 25s.
_PATH_RESOLVE_GRACE_FACTOR = 1.5


_PATH_RESOLVE_GRACE_MAX_SECS = 4.0


_PATH_RESOLVE_COOLDOWN_SECS = 30.0


_PATH_RESOLVE_COOLDOWN_MAX_SECS = 1800.0


# The load arm declines to charge the prefix, so it carries the event-loop bound the cooldown
# would otherwise supply: this many uncharged probes per prefix per window.
_PATH_RESOLVE_LOAD_WINDOW_SECS = 10.0


_PATH_RESOLVE_LOAD_MAX_PROBES = 3


# ``/proc/<pid>/syscall`` reports the syscall NUMBER, which is per-architecture. An unmapped
# architecture yields an empty set, which fails toward charging the prefix.
_FS_BLOCKING_SYSCALLS_BY_ARCH: dict[str, frozenset[int]] = {
    "x86_64": frozenset(
        {4, 5, 6, 89, 262, 267, 332}
    ),  # stat fstat lstat readlink newfstatat readlinkat statx
    "aarch64": frozenset({78, 79, 80, 291}),  # readlinkat newfstatat fstat statx
}


_FS_BLOCKING_SYSCALLS: frozenset[int] = _FS_BLOCKING_SYSCALLS_BY_ARCH.get(
    platform.machine(), frozenset()
)


# stall prefix -> (monotonic deadline until which paths under it are refused,
# consecutive stalls recorded under it -- drives the exponential backoff)
_path_resolve_degraded: dict[str, tuple[float, int]] = {}


_path_resolve_load_probes: dict[str, tuple[float, int]] = {}


# calling thread id -> (quiet-window end, accumulated seconds in result waits)
_path_resolve_thread_waits: dict[int, tuple[float, float]] = {}


# ``left``: the seconds of resolver wait the judgment open on this thread may still
# spend (:func:`bounded_judgment`); ``None`` or absent outside one.
_judgment_budget = threading.local()


_path_resolve_lock = threading.Lock()


_path_resolve_clock: Callable[[], float] = time.monotonic  # tests advance this


# The absolute ``time.monotonic`` deadline every child request made under the
# current :func:`_run_resolution_bounded` call shares.  Thread-local because the
# whole resolution -- the worker AND its child round trips -- runs on the calling
# thread.  It is ALSO the switch between the two places a ``realpath`` may run: a
# resolution with no deadline armed is one made OUTSIDE any bounded call -- the
# inline rebuild under :func:`is_sensitive_resolved_path`, a direct
# :func:`_resolved_env_root` -- and those run in this interpreter, as they always
# have, never in the pool.  The pool is sized and queued for the event loop's bounded
# calls; a caller with no deadline would hold a child up to the pool's ceiling and
# queue ahead of the loop, which is the starvation the inline entry point exists to
# prevent.
_child_budget = threading.local()


_child_fallback_warned = False


# Consecutive child TRANSPORT faults (the child started, then died or answered out of
# frame).  One fault is a debug-level event: a child is killed and respawned as a
# matter of course.  A RUN of them is a host where children spawn but keep dying (a
# half-upgraded interpreter, antivirus or a cgroup OOM killer reaping the child, a pool
# whose every slot is held by killed children that will not exit), and on that host
# every path gate would be refusing fail-closed -- an outage as total as a stalled
# mount.  So at this threshold the run is warned about once and resolution degrades to
# the bounded in-process fallback the cannot-spawn arm uses (still on the deadline,
# still fail-closed on a miss), and the counter resets on the next child answer.
_CHILD_FAULT_WARN_STREAK = 3


_child_fault_streak = 0


_child_fault_warned = False


def _running_event_loop() -> bool:
    """True when the calling thread is running an event loop, the only payer of the allowance."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@contextlib.contextmanager
def bounded_judgment() -> Iterator[None]:
    """Give every resolver request in an off-loop judgment one shared wait budget.

    For a caller that judges agent-supplied paths off the event loop, such as a
    tool-gate worker, every candidate and anchor request checks the budget before
    it is sent, and each request's wait for its answer is spent from it. Time the
    judgment spends between requests, on regex tiers or waiting for the GIL, is not
    filesystem evidence and spends nothing. Once the budget is spent, later requests
    are refused without a probe or prefix charge. Candidate waits are also clamped to
    the remaining budget, and a wait cut short by that clamp cannot charge a prefix.
    Anchor waits are not clamped: an admitted anchor gets its full budget plus grace
    so a wedged home can charge its prefix instead of being re-probed by every later
    call. On the event loop the loop's own allowance applies instead. A nested block
    shares the budget of the judgment already open.
    """
    if getattr(_judgment_budget, "left", None) is not None:
        yield
        return
    _judgment_budget.left = _PATH_RESOLVE_WAIT_CAP_SECS
    try:
        yield
    finally:
        _judgment_budget.left = None


def _outside_bounded_call() -> bool:
    """True when no :func:`_run_resolution_bounded` deadline is armed on this thread."""
    return getattr(_child_budget, "deadline", None) is None


def _pool_down_to_last_child() -> bool:
    """True when the resolver pool has at most one child it can still lease.

    Read through :meth:`SubprocessPoolExecutor.serviceable_children`, which counts
    live children plus slots the reaper can still fill; an executor without that
    method (a test stub) reports plenty, so the re-probe guard in
    :func:`_run_resolution_bounded` stays out of the way.
    """
    count = getattr(path_resolve_executor(), "serviceable_children", None)
    if count is None:
        return False
    return count() <= 1


def _child_request(op: int, payload: bytes) -> bytes | None:
    """One round trip to the resolver child, on THIS thread, inside the shared deadline.

    Only ever called under an armed deadline (callers check :func:`_outside_bounded_call`
    first and resolve in-process otherwise), so the pool never holds a child for a request
    with no bound.  ``None`` means the child could not be STARTED at all (``Popen`` raised),
    or that children have faulted ``_CHILD_FAULT_WARN_STREAK`` times in a row: the caller
    resolves in-process instead, today's behaviour, after one warning.  Below that streak
    every other fault propagates: :class:`SubprocessPoolUnavailable` (the child died,
    faulted or answered out of frame) and :class:`SubprocessPoolTimeout` (it took the
    request and missed the deadline) are the caller's to classify, and neither may ever
    read as an empty answer.  A run of ``_CHILD_FAULT_WARN_STREAK`` consecutive transport
    faults is logged once at warning level and, from then until a child answers again,
    resolved in-process, because a gate that refuses everything on a host whose children
    keep dying is an outage, not a defence.
    """
    global _child_fallback_warned, _child_fault_streak, _child_fault_warned
    deadline = getattr(_child_budget, "deadline", None)
    if deadline is None:  # pragma: no cover - callers route inline first
        raise RuntimeError("resolver child requested outside a bounded call")
    timeout = max(0.0, deadline - time.monotonic())
    try:
        answer = path_resolve_executor().call_op(op, payload, timeout)
    except SubprocessPoolUnavailable as exc:
        if exc.held:
            raise  # a refusal, not a fault: if counted, the streak would resolve in-process
        with _path_resolve_lock:
            _child_fault_streak += 1
            streak = _child_fault_streak
            degraded = streak >= _CHILD_FAULT_WARN_STREAK
            escalate = degraded and not _child_fault_warned
            if escalate:
                _child_fault_warned = True
        if escalate:
            logger.warning(
                "sensitive-path resolver child has faulted %d times in a row (%s); "
                "resolving in-process, where interpreter load counts against the budget, "
                "until a child answers again",
                streak,
                exc,
            )
        if degraded:
            # A sustained run of faults is a host where children start and keep dying (antivirus,
            # an OOM killer, a pool with every slot held by killed children that will not exit).
            # Refusing every gate for as long as that lasts would take file reads, edits and
            # shell calls down with the child on a host that worked with the thread pool, so the
            # run degrades to the same bounded in-process fallback the cannot-spawn arm uses:
            # still on the deadline, still fail-closed when it misses, and never an empty
            # answer.  A single fault stays a refusal -- one fault is a killed-and-respawned
            # child, and an answer computed in this interpreter for it would be the load-shaped
            # refusal the pool exists to remove, taken for no reason.
            return None
        raise
    except TimeoutError:
        raise  # an ``OSError`` subclass, but the caller's to classify, not a spawn failure
    except OSError as exc:
        if not _child_fallback_warned:
            _child_fallback_warned = True
            logger.warning(
                "sensitive-path resolver child could not be started (%s); resolving "
                "in-process, where interpreter load counts against the budget",
                type(exc).__name__,
            )
        return None
    if _child_fault_streak:
        with _path_resolve_lock:
            _child_fault_streak = 0
            _child_fault_warned = False
    return answer


def _absolutized(path: str) -> str:
    """*path* anchored to THIS process's working directory, with no other rewriting.

    Deliberately not ``os.path.abspath``: that also ``normpath``s, which collapses a
    ``..`` LEXICALLY before the child has resolved the symlink in front of it, so
    ``ws/link/../credentials`` (``link`` pointing into a credential home) would be
    sent as ``ws/credentials`` and the sensitive form ``realpath`` finds would be
    lost.  ``realpath`` resolves each component in order, so joining against the
    CWD and leaving the rest alone answers exactly what the in-process resolver
    answers for the same relative input.
    """
    if os.path.isabs(path):
        return path
    return os.path.join(os.getcwd(), path)


def _inline_bounded(path: str, fn: Callable[[], _ResolvedT]) -> _ResolvedT:
    """Run *fn* in-process when no child can be started, still inside the deadline.

    The fallback keeps the gate alive on a host where ``Popen`` fails, but an
    unbounded ``realpath`` on the calling thread is the original stall; so when a
    bounded call is in progress the work goes to the pool's internal thread pool
    and this thread waits on the future with the shared deadline.  A miss raises
    :class:`PathResolutionStalled` uncharged: a thread wedged in the kernel says
    nothing this code can classify, and the thread itself is not reclaimable.
    Outside a bounded call (no deadline) *fn* simply runs here, as before.
    """
    deadline = getattr(_child_budget, "deadline", None)
    if deadline is None:  # pragma: no cover - the callers resolve inline before asking a child
        return fn()
    future = path_resolve_executor().submit(fn)
    try:
        return future.result(timeout=max(0.0, deadline - time.monotonic()))
    except FuturesTimeoutError:
        logger.debug("in-process fallback resolution missed the budget; prefix not charged")
        raise PathResolutionStalled(
            path, _stall_prefix(path), cause=StallCause.INLINE_TIMEOUT
        ) from None


def _resolved_spellings_inline(expanded: str, *, long_names: bool = False) -> set[str]:
    """Symlink-resolved spellings of *expanded*, computed in THIS interpreter.

    What the child mirrors (``_child_realpath.realpath_spellings``), and the fallback when no
    child can be started. With *long_names* on WSL it mirrors ``long_name_spellings``.
    """
    out: set[str] = set()
    try:
        out.add(os.path.realpath(expanded))
    except (OSError, ValueError):
        pass
    try:
        # Guarded false-positive: this resolve() is INSIDE is_sensitive_path — the
        # sanitizer itself — building candidate forms to CHECK a path against the
        # sensitive denylist. It performs no read/write. CodeQL surfaces
        # py/path-injection here only because a new caller (artifact relocate)
        # reaches it with user input; the function's whole purpose is to vet that
        # input, so suppress the alert on the resolution step.
        out.add(str(Path(expanded).resolve()))  # lgtm[py/path-injection]
    except (OSError, ValueError, RuntimeError):
        pass
    if out and long_names and _short_names_open():
        # Imported here: a name bound at module level would be one more the facade serves.
        from ._child_realpath import long_name_spelling

        for value in {*out, os.path.abspath(expanded)}:  # abspath: the child's normalized input
            if (spelled := long_name_spelling(value)) != value:
                out.add(spelled)
    return out


def _short_names_open() -> bool:
    """True on WSL, where DrvFs opens a Windows 8.3 short name its folder does not list.

    There a caller that passes ``long_names`` (the deny-side checks) also gets each resolved
    spelling and the path normalized with their short names spelled as their folders list them
    (``_child_realpath.long_name_spelling``), so a deny matches ``AWS~1`` as the ``.aws`` it
    opens, as Windows' own ``realpath`` does.
    """
    # Call-time: sandbox_probe load-imports the sandbox tier lists, which import this package.
    from kiro_crew.sandbox_probe import is_wsl

    return is_wsl()


def _keeps_short_name(path: str) -> bool:
    """True on WSL when a name in *path* is shaped like a Windows 8.3 short name.

    Such a path can be a ``realpath`` output and still not be the spelling the folder
    lists, so ``paths_targets._candidate_forms`` resolves a caller's own canonical spelling
    of it again, with ``long_names``: a ``caller_canonicalised`` one by the bounded gate, as
    if it were not marked, and a pre-resolved one inline on the calling thread, unless the
    caller follows no link.
    """
    if not _short_names_open():
        return False
    # Imported here: a name bound at module level would be one more the facade serves.
    from ._child_realpath import has_short_name

    return has_short_name(path)


def _resolved_spellings(expanded: str, *, long_names: bool = False) -> set[str]:
    """Symlink-resolved spellings of *expanded*, resolved in the child.

    Absolutized here, against THIS process's working directory, before it is sent:
    ``realpath`` anchors a relative path to the CWD, and the child's CWD is not the
    caller's guarantee.  A transport fault raises :class:`PathResolutionStalled`
    rather than returning an empty set, because an empty set reads as "resolved,
    no other spelling" and would leave a workspace symlink into a credential store
    matched on its lexical spelling alone.  No cooldown is charged for it: the disk
    did not stall.  Outside a bounded call the resolution runs in this interpreter
    (see the note on ``_child_budget``).  *long_names* on WSL asks for each spelling's, and the
    normalized path's, short names spelled as listed, too (:func:`_short_names_open`).
    """
    if _outside_bounded_call():
        return _resolved_spellings_inline(expanded, long_names=long_names)
    try:
        long_op = long_names and _short_names_open()
        op = OP_LONG_NAME_SPELLINGS if long_op else OP_REALPATH_SPELLINGS
        payload = _child_request(op, os.fsencode(_absolutized(expanded)))
    except SubprocessPoolUnavailable as exc:
        logger.debug("resolver child faulted on a candidate: %s", exc)
        raise PathResolutionStalled(
            expanded, _stall_prefix(expanded), cause=StallCause.CHILD_FAULT
        ) from None
    if payload is None:
        return _inline_bounded(
            expanded, lambda: _resolved_spellings_inline(expanded, long_names=long_names)
        )
    return {os.fsdecode(value) for value in unpack_strings(payload)}


class StallCause:
    """Which branch refused a resolution: the closed id :class:`PathResolutionStalled`
    carries as ``cause``, so a refusal's audit row can say why a path went unverified.

    :data:`FILESYSTEM_STALL` and :data:`LOAD_BUDGET_SPENT` charge the prefix;
    :data:`COOLDOWN_OPEN` and :data:`REPROBE_DEFERRED` refuse under a charge already
    made, and every other id refuses one resolution and charges nothing.
    """

    #: A raise that names no branch.
    UNCLASSIFIED = "unclassified"
    #: The off-loop judgment's shared resolver budget was spent before this request.
    JUDGMENT_BUDGET_SPENT = "judgment-budget-spent"
    #: The calling event-loop thread's cumulative wait allowance was spent.
    WAIT_ALLOWANCE_SPENT = "wait-allowance-spent"
    #: The prefix is inside the cooldown an earlier charged miss opened.
    COOLDOWN_OPEN = "cooldown-open"
    #: A re-probe of a stalled prefix was held back: the pool was down to its last child.
    REPROBE_DEFERRED = "reprobe-deferred"
    #: No child took the request within the budget.
    POOL_SATURATED = "pool-saturated"
    #: The wait was clamped by the allowance or the judgment budget, so it proves nothing.
    GRACE_CLAMPED = "grace-clamped"
    #: A child missed the deadline in no stat or readlink syscall (on CPU, in a futex or in
    #: another syscall), so not in the filesystem.
    UNDER_LOAD = "under-load"
    #: A child missed the deadline after the prefix's misses under load used up their
    #: allowance (``_load_arm_budget_spent``), so this one charges although the child was
    #: not in the filesystem.
    LOAD_BUDGET_SPENT = "load-budget-spent"
    #: A child missed the deadline blocked in the filesystem, or with no readable sample of
    #: what it was doing (none on this host, an unmapped architecture, the child already
    #: gone), which charges the same (``_child_blocked_in_filesystem``).
    FILESYSTEM_STALL = "filesystem-stall"
    #: The pool could not serve the request (``SubprocessPoolUnavailable``): the child died,
    #: faulted or answered out of frame, or no live child was left to lease or kept back.
    CHILD_FAULT = "child-fault"
    #: The child answered a different number of anchors than it was sent.
    ANSWER_MISMATCH = "answer-mismatch"
    #: The in-process fallback (no child could be started, or children kept faulting)
    #: missed the deadline.
    INLINE_TIMEOUT = "inline-timeout"
    #: The pool refused or faulted in a way the worker did not classify.
    RESOLUTION_FAILED = "resolution-failed"
    #: ``KIROCREW_HOME`` changed between an app-row listing's submission and its start.
    HOME_CHANGED = "home-changed"
    #: An app-row listing missed its deadline.
    LISTING_TIMEOUT = "listing-timeout"
    #: An earlier app-row listing that missed its deadline is still running.
    LISTING_IN_FLIGHT = "listing-in-flight"
    #: Two app-row listings in a row were overtaken by an install, update or uninstall.
    LISTING_OVERTAKEN = "listing-overtaken"


class StallStage:
    """What was being resolved when :class:`PathResolutionStalled` was raised (``stage``)."""

    #: The agent-supplied path (:func:`_resolved_forms_bounded`).
    CANDIDATE = "candidate"
    #: ``$HOME`` and the override roots (``paths_targets._resolved_root_key``).
    ROOTS = "roots"
    #: The home-directory target set (``paths_targets._rebuild_targets_bounded``).
    TARGETS = "targets"
    #: The installed apps' declared rows (``paths_targets._listed_rows``).
    APP_ROWS = "app-rows"


class PathResolutionStalled(RuntimeError):
    """Symlink resolution of an agent-supplied path did not complete in time.

    Raised by :func:`_resolved_forms_bounded` when the bounded ``realpath``
    times out, and for the cooldown that follows under the same path prefix.
    The sensitive-path gates treat it as FAIL-CLOSED: a path whose canonical
    form cannot be established is refused, never matched on its lexical
    spelling alone -- a lexical-only match would let a workspace symlink into a
    credential store pass while the mount it does not even live on is wedged.

    ``cause`` names the branch that raised it (:class:`StallCause`) and ``stage`` what
    was being resolved (:class:`StallStage`). An anchor stall is raised again by the
    anchor set's own resolver, which keeps the inner ``cause`` and names its ``stage``.
    ``sampled_in_filesystem`` is True only when this timeout read the child waiting in a
    filesystem syscall; a ``FILESYSTEM_STALL`` charged with no such sample leaves it False.
    """

    def __init__(
        self,
        path: str,
        prefix: str,
        *,
        cause: str = StallCause.UNCLASSIFIED,
        stage: str = StallStage.CANDIDATE,
        sampled_in_filesystem: bool = False,
    ) -> None:
        super().__init__(
            f"symlink resolution of {path!r} is unavailable (stalled mount under {prefix!r})"
        )
        self.path = path
        self.prefix = prefix
        self.cause = cause
        self.stage = stage
        self.sampled_in_filesystem = sampled_in_filesystem


# Tracebacks and logs name the class at the import path callers use.
PathResolutionStalled.__module__ = "kiro_crew.security.paths"


def _stall_prefix(expanded: str) -> str:
    """The path prefix a stall is charged to: the first two components, extended
    by one when the second names a container of home directories.

    A wedged mount stalls everything beneath its mount point, and mount points
    sit at depth one or two (``/home/<user>`` autofs, ``/Volumes/<share>``,
    ``/net/<host>``, ``C:\\Users\\<user>``), so two components is the narrowest key
    that still covers the whole stalled subtree.  Scoping the cooldown here is
    what keeps a stall on the REMOTE half of an ``ssh`` command from switching
    resolution off for the local workspace where a bypass symlink would live.

    **The DRIVE is split off first, and on Windows that is what makes the key two
    components rather than one.**  A POSIX absolute path starts with an empty
    component (``"/a/b"`` -> ``["", "a", "b"]``), which is why three are kept; a
    Windows path does not (``"C:\\Users\\bob"`` -> ``["C:", "Users", "bob"]``), so
    counting components without splitting the drive kept ``C:`` as one of the two
    and collapsed every user path to ``C:\\Users``.  That single key contains
    ``$HOME``, ``%TEMP%``, the workspace and the checkout, so one stall anywhere in
    the profile refused path resolution for essentially the whole host -- the exact
    opposite of the per-mount isolation this function exists to provide.

    **The key never ENDS on a container of homes**, a component spelled ``home``.
    A host whose homes sit one level deeper than ``/home`` reproduces the
    ``C:\\Users`` collapse on POSIX: two components of ``/local/home/<user>/ws/f``
    is ``/local/home``, which holds every user, every workspace and checkout, the
    data home and the credential stores, so one stall anywhere under it refused
    path resolution for the whole host (kirodotdev/KiroCrew#12386).  When the
    second component is such a container the key takes one more, so the boundary
    is the home directory itself -- ``/local/home/<user>`` -- exactly the key a
    ``/home/<user>`` layout already gets.  Every other key is unchanged, and the
    container alone (``/local/home``) stays its own key.

    The rule is lexical, like the rest of this function: it must not touch the
    filesystem, because it is consulted BEFORE deciding whether to probe at all
    and it names the prefix charged when the ``$HOME`` anchor itself stalls.  A
    mount-derived key (``os.path.ismount`` walked upward) would both ``lstat``
    the very mount that may be wedged and, on a single-filesystem host, reach
    ``/`` -- a process-wide key, worse than the collapse.  The price of a lexical
    key stands: two spellings of one tree (``/home/<user>`` and its
    ``/local/home/<user>`` target) remain two keys, each paying its own timeout.
    And when the container is itself ONE wedged mount (an NFS ``/export/home``),
    each user's tree pays its own timeout and pins its own worker -- the cost a
    ``/home/<user>`` autofs layout already carries per user, bounded the same
    way, by the pool size -- in exchange for the isolation this key exists for.

    A UNC share root is returned whole: ``\\\\server\\share`` IS the mount point,
    and ``splitdrive`` already reports it as the drive, so no component of the
    remainder belongs in the key.
    """
    normalized = os.path.normpath(expanded)
    drive, rest = os.path.splitdrive(normalized)
    if drive[:1] in ("\\", "/") and drive[1:2] in ("\\", "/"):
        return drive
    parts = rest.split(os.sep)
    keep = 3 if parts and parts[0] == "" else 2  # leading "" for an absolute path
    # A component spelled ``home`` is a CONTAINER of home directories, never a home:
    # ``/home/<user>`` is the common layout, and the layouts that put the homes one
    # level deeper all keep the word -- ``/local/home/<user>`` on a cloud desktop
    # (where ``/home/<user>`` is a symlink into it), ``/usr/home`` on FreeBSD,
    # ``/var/home`` on Fedora Silverblue, ``/export/home`` on Solaris and NFS
    # servers.  ``Users`` needs no entry: it only ever sits at depth one
    # (``/Users/<user>``, ``C:\Users\<user>``), where the key already ends on the
    # user.  Matched exactly: the container is spelled by the OS or the
    # administrator, not by the agent.
    if len(parts) > keep and parts[keep - 1] == "home":
        keep += 1  # the container holds every user: key on the home beneath it
    return (drive + os.sep.join(parts[:keep])) or normalized


def _sample_shows_filesystem_wait(sampled: bytes | None) -> bool:
    """Whether *sampled* (the child's syscall at the deadline) is a mapped filesystem wait.

    Unlike :func:`_child_blocked_in_filesystem`, no sample and an unmapped architecture
    answer False: they are the absence of evidence, not evidence of a hung mount.
    """
    if sampled is None or sampled == b"running" or not _FS_BLOCKING_SYSCALLS:
        return False
    try:
        return int(sampled) in _FS_BLOCKING_SYSCALLS
    except ValueError:
        return False


def _child_blocked_in_filesystem(sampled: bytes | None) -> bool:
    """True when the child's syscall at the deadline was one a path resolution blocks in.

    *sampled* is what the executor read from ``/proc/<pid>/syscall`` the instant the
    budget ran out, before it killed the child (:class:`SubprocessPoolTimeout`).  It
    separates the two causes of a started-but-unfinished resolution, which the budget
    alone cannot: a child stuck on a wedged mount versus one that was starved of the
    CPU.  Both consume almost no CPU, so a CPU-time comparison cannot tell them apart,
    and neither can the ``/proc`` state field: measured on a 48-core host, a thread
    doing ordinary ``lstat`` work and a thread doing nothing but burn CPU BOTH
    alternate between ``R`` and ``S`` from one sample to the next.

    What does separate them is WHICH syscall the process is in.  One genuinely blocked
    in a kernel wait reports that syscall on every sample; one merely contending
    reports ``running`` or a ``futex``.  And these syscalls complete in microseconds
    on a healthy filesystem, so sampling one at all is itself evidence that it is not
    completing.  The child has no GIL to wait on -- it is alone in its interpreter --
    so the starved case is now the rarer one, but it is still the one that must not
    open a prefix-wide cooldown.

    UNVERIFIED, and deliberately not claimed: that a process stuck in one of these
    syscalls on a real wedged NFS, FUSE or CIFS mount reports it stably.  No wedged
    mount could be produced where this was measured (an unprivileged ``fusermount3``
    and ``unshare(CLONE_NEWUSER)`` both return EPERM).  What IS confirmed is the
    sampling this rests on, including for the state class a wedged FUSE or CIFS mount
    actually waits in: an ``openat`` on a FIFO with no writer blocks INTERRUPTIBLY on a
    real filesystem path and reported state ``S`` with syscall 257 on 15 of 15
    samples.  See ``test_an_in_s_filesystem_wait_is_sampled_stably_and_reads_as_blocked``.

    The table covers ``readlink`` as well as the stat family because CPython's
    ``posixpath.realpath`` calls ``os.lstat`` AND ``os.readlink`` per component: a
    mount that answers the lstat from cache and hangs the readlink would otherwise
    read as not blocked, take the load arm, and pay an uncharged full-budget probe per
    token rather than opening one cooldown.

    Fails toward the EXISTING behaviour -- no sample (non-Linux, or the child was
    already gone), or an architecture whose syscall numbers are not mapped -- by
    returning True, so the caller still charges the prefix rather than silently
    withholding an escalation the gate would otherwise make.
    """
    if sampled is None or not _FS_BLOCKING_SYSCALLS:
        return True
    if sampled == b"running":
        blocked = False
    else:
        try:
            blocked = int(sampled) in _FS_BLOCKING_SYSCALLS
        except ValueError:
            blocked = True
    logger.debug(
        "resolver child syscall=%s blocked_in_filesystem=%s",
        sampled.decode("ascii", "replace"),
        blocked,
    )
    return blocked


def _load_arm_budget_spent(prefix: str) -> bool:
    """Record a load-arm probe under *prefix*; True once the window's allowance is gone.

    The per-prefix cooldown has a second job besides remembering a dead mount: it BOUNDS how
    much event-loop time one call can spend probing. A single tool call can carry many path
    tokens, and ten tokens each paying the full budget puts the event loop back past the
    watchdog this whole bound exists to protect. Declining to charge the prefix removes that
    bound, so the load arm has to carry it: the first ``_PATH_RESOLVE_LOAD_MAX_PROBES`` probes
    in a window are free, and the next one charges the prefix normally.

    The count is cleared ONLY by the window expiring, never by a successful resolution. It
    measures event-loop time already spent, which a later success cannot refund: clearing it on
    success let an alternating success / CPU-starved-timeout run under one prefix pay the full
    budget on every timeout while never crossing the allowance.
    """
    now = _path_resolve_clock()
    with _path_resolve_lock:
        if len(_path_resolve_load_probes) > 64:
            _path_resolve_load_probes.clear()
        window_end, probes = _path_resolve_load_probes.get(prefix, (0.0, 0))
        if now >= window_end:
            window_end, probes = now + _PATH_RESOLVE_LOAD_WINDOW_SECS, 0
        probes += 1
        _path_resolve_load_probes[prefix] = (window_end, probes)
        return probes > _PATH_RESOLVE_LOAD_MAX_PROBES


def _extend_cooldown(prefix: str) -> None:
    """Re-arm *prefix*'s existing cooldown WITHOUT recording a new stall.

    For a refusal that observed nothing -- the re-probe guard in
    :func:`_run_resolution_bounded` declines to probe a stalled prefix while the pool
    is down to its last child -- so the stall count, the backoff it drives and the
    warning :func:`_mark_stalled` emits all stay as the last real observation left
    them.  The window re-armed is the one that count already earned. If an answer
    cleared the history meanwhile, the refusal does not recreate it.
    """
    now = _path_resolve_clock()
    with _path_resolve_lock:
        history = _path_resolve_degraded.get(prefix)
        if history is None:
            return
        _, stalls = history
        cooldown = min(
            _PATH_RESOLVE_COOLDOWN_SECS * (2 ** (stalls - 1)),
            _PATH_RESOLVE_COOLDOWN_MAX_SECS,
        )
        _path_resolve_degraded[prefix] = (now + cooldown, stalls)


def _mark_stalled(
    prefix: str,
    budget: float,
    *,
    cause: str = StallCause.FILESYSTEM_STALL,
    also: str | None = None,
) -> None:
    """Record a charged miss under *prefix*: back off exponentially on repeats.

    Two misses are recorded, and *cause* names which one this is.  One is a
    resolution that actually RAN in a child and timed out blocked in the
    filesystem (:data:`StallCause.FILESYSTEM_STALL`).  The other is a miss with
    the child off the filesystem after the prefix's uncharged load-arm probes are
    used up (:data:`StallCause.LOAD_BUDGET_SPENT`): it says nothing about the
    mount, and is charged only to bound the event-loop time repeated probes can
    spend (:func:`_load_arm_budget_spent`).  A refusal issued because no child
    took the request, or because the child was on the CPU rather than in a
    syscall while those probes last, says nothing about the filesystem and must
    not charge the refused prefix -- often the local workspace -- a backoff it
    never earned, or a transient dual-mount outage would keep refusing healthy
    paths for the accrued window after the mounts recover.  The log line
    deliberately omits the path: the token is agent-supplied and is what the
    gates exist to keep out of clear-text logs.

    *also* is a second prefix the same miss charges, recorded in the same update so the
    map's size cap cannot drop the first charge while it makes room for the second.
    """
    now = _path_resolve_clock()
    charges: list[tuple[float, int]] = []
    with _path_resolve_lock:
        if len(_path_resolve_degraded) > 64:
            _path_resolve_degraded.clear()
        for key in dict.fromkeys(p for p in (prefix, also) if p):
            _, stalls = _path_resolve_degraded.get(key, (0.0, 0))
            stalls += 1
            cooldown = min(
                _PATH_RESOLVE_COOLDOWN_SECS * (2 ** (stalls - 1)),
                _PATH_RESOLVE_COOLDOWN_MAX_SECS,
            )
            _path_resolve_degraded[key] = (now + cooldown, stalls)
            charges.append((cooldown, stalls))
    for cooldown, stalls in charges:
        logger.warning(
            "sensitive-path symlink resolution did not complete in %.1fs (%s); refusing "
            "paths under the stalled prefix for the next %.0fs (stall #%d)",
            budget,
            (
                "under load, uncharged probes used up"
                if cause == StallCause.LOAD_BUDGET_SPENT
                else "stalled mount?"
            ),
            cooldown,
            stalls,
        )


_UNC_PREFIX_RE = re.compile(r"^[\\/]{2,}[^\\/]")


_ON_WINDOWS = os.name == "nt"


#: Local-drive namespace prefixes and default-stream suffixes: Windows opens each
#: spelling as the plain drive path. UNC, volume GUID and named streams stay as written.
_WIN_LOCAL_NS_RE = re.compile(r"^(?:[\\/]{2}[?.]|\\\?\?)[\\/](?=[A-Za-z]:(?:[\\/]|$))")


#: A namespace prefix whose remainder is neither a drive nor ``UNC``: a volume GUID,
#: ``GLOBALROOT`` or another device root, as ``hook_runtime.windows_paths.is_unc_shape`` reads it.
_WIN_DEVICE_NS_RE = re.compile(
    r"^(?:[\\/]{2}[?.]|\\\?\?)[\\/](?![A-Za-z]:(?:[\\/]|$)|UNC(?:[\\/]|$))", re.IGNORECASE
)


def _is_device_namespace(path: str) -> bool:
    r"""Whether Windows reads *path* through a device root the floors cannot fold to a drive.

    Such a spelling can name a protected local file, and resolving it would open a handle
    on agent-chosen text, so the floors refuse it as written. A drive spelling whose ``..``
    climbs past the drive counts too: Windows folds it up to the device prefix
    (``\\.\C:\..\GLOBALROOT\...``). ``False`` off Windows.
    """
    return _ON_WINDOWS and any(
        _WIN_DEVICE_NS_RE.match(p) or _climbs_past_drive(p) for p in _expanded_spellings(path)
    )


def _climbs_past_drive(path: str) -> bool:
    """Whether a namespace-prefixed drive *path* has a ``..`` that climbs above its drive."""
    prefix = _WIN_LOCAL_NS_RE.match(path)
    if not prefix:
        return False
    depth = 0
    for part in re.split(r"[\\/]", path[prefix.end() + 2 :]):  # the names after ``C:``
        if part == "..":
            depth -= 1
            if depth < 0:
                return True
        elif part not in ("", "."):
            depth += 1
    return False


_WIN_DEFAULT_STREAM_RE = re.compile(
    r"(?:::\$DATA|::\$INDEX_ALLOCATION|:\$I30:\$INDEX_ALLOCATION)$", re.IGNORECASE
)


# kiro-cli's expansion: ``$VAR``/``${VAR}`` only, whatever OS this host runs.
_tool_expandvars = posixpath.expandvars


def _expanded_spellings(path_str: str) -> list[str]:
    """*path_str* with ``~`` and variables expanded as the tool does, then as this host does.

    kiro-cli keeps a ``%VAR%`` literal; Windows ``expandvars`` expands it. Gates judge both.
    """
    tool = os.path.expanduser(_tool_expandvars(path_str))
    host = os.path.expanduser(os.path.expandvars(path_str))
    return [tool] if host == tool else [tool, host]


def gate_expands_spelling(path_str: str) -> bool:
    """Whether the path gates judge *path_str* by an expansion of it (``~`` or a variable).

    Such a spelling names a different path from the one written, so a caller's own
    ``realpath`` of the written path does not stand in for the gate's resolution of it.
    """
    return _expanded_spellings(path_str) != [path_str]


#: A drive's administrative share: the ``\\``, ``\\?\UNC\``, ``\\.\UNC\`` or ``\??\UNC\``
#: prefix, the SMB redirector's provider name (``;LanmanRedirector\``) and the one
#: ``;`` name it skips after it (``;Z:<logon id>\``) if present, the server (group 1) and
#: the drive (group 2). On THIS machine (:func:`_local_admin_share`) it opens the local
#: drive for a member of the local Administrators group. A share on any other host stays
#: lexical and is never probed.
#: shortcut: a hosts-file alias or another DNS name of this machine, an address it gains
#: after the set is read (gateway boot or the first check), are not folded, nor the
#: spellings Windows does not open as this machine (``127.1``, ``0x7f000001``,
#: ``::ffff:127.0.0.1``, ``::1%1``, a padded own address, another provider's name).
_SHARE_PREFIX = (
    r"^(?:[\\/]{2}(?:[?.][\\/]UNC[\\/])?|\\\?\?[\\/]UNC[\\/])"
    r"(?:;LanmanRedirector[\\/](?:;[^\\/]*[\\/])?)?"
)
_ADMIN_SHARE_RE = re.compile(
    _SHARE_PREFIX + r"([^\\/]+)[\\/]([A-Za-z])\$(?=[\\/]|$)", re.ASCII | re.IGNORECASE
)
#: The ``ADMIN$`` share, which opens ``%SystemRoot%`` (group 2 is ``ADMIN``), with the
#: same prefixes and server as a drive's share.
_SYSTEM_ROOT_SHARE_RE = re.compile(
    _SHARE_PREFIX + r"([^\\/]+)[\\/](ADMIN)\$(?=[\\/]|$)", re.ASCII | re.IGNORECASE
)
#: A ``%SystemRoot%`` this fold reads ``ADMIN$`` as: a drive and at least one name.
_SYSTEM_ROOT_RE = re.compile(r"[A-Za-z]:\\(?:[^\\/]+\\)*[^\\/]+\\?", re.ASCII)
#: The loopback IPv4 spellings this fold has always matched as text, zero-padded ones
#: (``127.000.000.001``) too.
_LOOPBACK_V4_TEXT_RE = re.compile(r"127(?:\.\d{1,3}){3}", re.ASCII)


#: Lower case for ASCII letters only, as the own-name match has always compared.
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _share_host_key(host: str) -> str | ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The host a UNC server name *host* names: an IPv6 address, bare, in brackets or as an
    ``ipv6-literal.net`` name (``s`` for its zone's ``%``), as that address (``[::1]``,
    ``0:0:0:0:0:0:0:1``, ``--1.ipv6-literal.net`` and ``::1`` are one, an IPv4-mapped one
    is not) with its zone, a decimal one read as a number, 0 as none, an IPv4 address in
    plain dotted decimal as that address, anything else as its name, its ASCII letters in
    lower case; one trailing dot is dropped unless the name holds a ``:``."""
    name = (host[:-1] if host[-1:] == "." and ":" not in host else host).translate(_ASCII_LOWER)
    if name.endswith(".ipv6-literal.net"):
        text = name[: -len(".ipv6-literal.net")].replace("-", ":").replace("s", "%")
    else:
        text = name[1:-1] if name[:1] == "[" and name[-1:] == "]" else name
    if ":" in text:
        addr, _, zone = text.partition("%")
        with contextlib.suppress(ValueError):
            if zone.isascii() and zone.isdigit():
                text = f"{addr}%{int(zone)}".removesuffix("%0")
            ip = ipaddress.IPv6Address(text)
            return name if ip.ipv4_mapped else ip
    elif text == name:
        with contextlib.suppress(ValueError):
            return ipaddress.IPv4Address(name)
    return name


@functools.cache
def _own_share_hosts() -> frozenset[str]:
    """This machine's own names and addresses, read once per process; empty off Windows.

    The names ``GetComputerNameExW`` reports (NetBIOS, DNS host, DNS fully qualified),
    the ``gethostname`` forms and interface addresses the ssh-to-self floor seeds from
    (``argv_floor_hosts._own_host_seed``), and the adapter table's addresses, a link-local
    one with its zone (``host_addresses._windows_interface_addresses``). All are read
    locally: no DNS lookup, no file read. The gateway fills it at boot in the own-host
    warm worker (``warm_own_host_names``), so a check on the event loop reads the cached set.
    """
    if sys.platform != "win32":
        return frozenset()
    from kiro_crew.security.argv_floor_hosts import _own_host_seed
    from kiro_crew.security.host_addresses import (
        _windows_computer_names,
        _windows_interface_addresses,
    )

    hosts = set(_own_host_seed()) | _windows_computer_names() | _windows_interface_addresses()
    return frozenset(host for host in hosts if host)


def _system_root() -> str:
    """The folder ``ADMIN$`` serves, or ``""`` off Windows and when it cannot be read.

    The one reader of it, ``launch_windows._system_windows_folder``
    (``GetSystemWindowsDirectoryW``), so a ``SystemRoot`` variable this process inherited
    cannot move it.
    """
    if not _ON_WINDOWS:
        return ""
    from kiro_crew.computer_use.launch_windows import _system_windows_folder

    return _system_windows_folder()


def _local_admin_share(path: str) -> re.Match[str] | None:
    """The admin-share prefix of *path* when its host is this machine, else ``None``.

    ``ADMIN$`` counts only while the folder it serves (:func:`_system_root`) reads as a folder
    on a drive.
    """
    m = _ADMIN_SHARE_RE.match(path) or _SYSTEM_ROOT_SHARE_RE.match(path)
    if m is None or (len(m[2]) > 1 and not _SYSTEM_ROOT_RE.fullmatch(_system_root())):
        return None
    host: str | ipaddress.IPv4Address | ipaddress.IPv6Address | None = _share_host_key(m[1])
    if isinstance(host, ipaddress.IPv6Address) and host.scope_id and not host.is_link_local:
        # With a zone Windows opens this machine's own address, but not the loopback one. A
        # link-local one keeps its zone: it is this machine's only on the link it names.
        host = None if host.is_loopback else ipaddress.IPv6Address(int(host))
    elif host == "localhost" or getattr(host, "is_loopback", False):
        return m
    elif _LOOPBACK_V4_TEXT_RE.fullmatch(m[1]):
        return m
    return m if host in set(map(_share_host_key, _own_share_hosts())) else None


_DOT_DOT_SEGMENT_RE = re.compile(r"(?:^|[\\/])\.\.(?:[\\/]|$)")
#: The device-UNC prefixes the admin-share regex accepts (``\\?\UNC\``, ``\\.\UNC\``,
#: ``\??\UNC\``), read from the path itself, never from its host.
_UNC_DEVICE_PREFIX_RE = re.compile(
    r"(?:[\\/]{2}[?.]|\\\?\?)[\\/]UNC[\\/]", re.ASCII | re.IGNORECASE
)


def _fold_loopback_admin_share(path: str, *, apply_dots: bool = True) -> str:
    """Fold an admin-share prefix on this machine to its drive (``\\\\localhost\\C$\\x`` -> ``C:\\x``).

    With ``apply_dots`` a device form or a ``\\\\;LanmanRedirector`` form holding ``..`` is
    normalized first, and also loses its ``.`` and empty names and a name's trailing dot;
    the recursion turns it off for a form already normalized. Identity off Windows.
    """
    if not _ON_WINDOWS:
        return path
    # Win32 normalizes a device path other than an exact ``\\?\`` one (``\\.\``, ``//?/``)
    # below its four-character prefix: it drops ``.`` and empty names and a name's single
    # trailing dot, and applies each ``..``, which can bring the path onto a loopback share
    # (``\\.\UNC\localhost\C$\..\C$\x`` and ``\\.\C:\..\UNC\localhost.\C$\x`` open ``C:\x``)
    # or take it to another host.
    dev = re.match(r"[\\/]{2}[.?][\\/]", path) and not path.startswith("\\\\?\\")
    # It roots ``\\;LanmanRedirector\host\C$\..\D$\x`` at its first two names, so there
    # too a ``..`` after the drive can climb onto another drive of that host.
    prov = None if dev else re.match(r"(?ai)[\\/]{2};LanmanRedirector[\\/]+[^\\/]+(?=[\\/])", path)
    if apply_dots and (dev or prov) and re.search(r"[\\/][\\/]|\.(?:[\\/]|$)", path[3:]):
        names: list[str] = []
        for name in re.split(r"[\\/]+", path[prov.end() if prov else 4 :]):
            if name == "..":
                del names[-1:]
            elif name not in ("", "."):
                names.append(name[:-1] if name[-1:] == "." and name[-2:] != ".." else name)
        top = "\\\\" + re.sub(r"[\\/]+", r"\\", prov[0][2:]) + "\\" if prov else "\\\\.\\"
        normal = top + "\\".join(names)
        looped = _local_admin_share(normal)
        return _fold_loopback_admin_share(normal, apply_dots=False) if looped else path
    m = _local_admin_share(path)
    if m is None:
        return path
    rest = path[m.end() :]
    # Win32 hands a verbatim form (``\\?\UNC\``, ``\??\UNC\``) to the redirector as
    # written and applies none of its ``..``. One that climbs past the share root does not
    # name a file below ``C:\``, where ``C:\..`` would stay on the drive: leave it. A ``..``
    # that only removes a name inside the share is applied here, so
    # ``\\?\UNC\localhost\C$\x\..\y`` is judged as ``C:\y``.
    if _UNC_DEVICE_PREFIX_RE.match(path) and _DOT_DOT_SEGMENT_RE.search(rest):
        kept: list[str] = []
        for name in re.split(r"[\\/]", rest):
            if name == "..":
                if not kept:
                    return path
                kept.pop()
            elif name not in ("", "."):
                kept.append(name)
        rest = "\\" + "\\".join(kept)
    if len(m[2]) > 1:
        # Win32 stops a ``..`` at the share root, and ``%SystemRoot%`` is that root here:
        # apply each one now, so a later ``normpath`` cannot climb above it.
        under: list[str] = []
        for name in re.split(r"[\\/]", rest):
            if name == "..":
                del under[-1:]
            elif name not in ("", "."):
                under.append(name)
        tail = "".join("\\" + name for name in under)
        return _system_root().rstrip("\\") + (tail or "\\" * bool(rest))
    return m[2].upper() + ":" + (rest or "\\")


def _fold_windows_namespace(path: str) -> str:
    """``_fold_windows_alias`` without the loopback-share fold; identity off Windows.

    The item governance also matches a rule against as written, so a rule that names
    a share in a spelling the loopback fold cannot rewrite (``\\\\*\\C$\\x``) keeps
    meeting what it met before that fold existed.
    """
    if not _ON_WINDOWS:
        return path
    folded = _WIN_LOCAL_NS_RE.sub("", path, count=1)
    folded += "\\" if folded != path and len(folded) == 2 else ""  # bare volume -> drive root
    return _WIN_DEFAULT_STREAM_RE.sub("", folded)


def _fold_windows_alias(path: str) -> str:
    """Lexically fold a Windows alias of a local path to its plain spelling; identity off Windows."""
    return _fold_windows_namespace(_fold_loopback_admin_share(path))


def _fold_same_file_alias(path: str, *, loopback: bool = True) -> str:
    """:func:`_fold_windows_alias` of *path* when Win32 opens that plain spelling as the
    same file, else *path* as written (a verbatim-only name, a ``.``/``..``, a volume).

    ``loopback=False`` folds with :func:`_fold_windows_namespace`, for a reader that
    grants: a loopback admin share then stays as written and meets no drive entry."""
    from kiro_crew.platform_compat_links import names_a_verbatim_only_file

    folded = (_fold_windows_alias if loopback else _fold_windows_namespace)(path)
    plain = os.path.normcase(folded)
    if folded != path and (
        os.path.normcase(os.path.abspath(folded)) != plain
        or (path.startswith(("\\\\?\\", "\\??")) and "/" in path)  # verbatim "/", or rooted \??/
        or plain.endswith(":\\")  # the volume, not the folder
        or names_a_verbatim_only_file("\\\\?\\" + folded)
    ):
        return path
    return folded


def _trim_windows_name_ends(path: str, *, loopback: bool = True) -> str:
    """Drop each name's trailing dots and spaces (more than Win32 does), then fold; else as is.

    ``loopback=False`` folds as :func:`_fold_windows_namespace` does."""
    if not _ON_WINDOWS:
        return path
    names = path.replace("/", "\\").split("\\")
    trimmed = [name if name in (".", "..") else name.rstrip(". ") for name in names]
    if trimmed == names:
        return path
    return (_fold_windows_alias if loopback else _fold_windows_namespace)("\\".join(trimmed))


def _spelling_joins(raw: str, base_dir: str | None) -> tuple[str, str]:
    """``(folded, unfolded)``: *raw* by :func:`_fold_windows_alias` and by
    :func:`_fold_windows_namespace`, a relative one joined under *base_dir*.

    ``unfolded`` keeps *base_dir* as written and folds only the local namespace, so a deny
    reader that adds ``folded`` keeps every candidate the namespace fold gives (a home
    spelled as a loopback share is matched as written). The two differ only for a *raw*
    on a loopback share or a relative *raw* under a *base_dir* that a fold changes.
    ``folded`` joins the folded *base_dir*: Win32 ``abspath`` reads a leading ``\\??\\``
    as root-relative."""
    folded, unfolded = _fold_windows_alias(raw), _fold_windows_namespace(raw)
    if base_dir and not os.path.isabs(folded):
        joined = os.path.join(base_dir, folded)
        if _SYSTEM_ROOT_SHARE_RE.match(base_dir) and _fold_windows_alias(joined) != joined:
            # Joined first: the fold stops a ``..`` at the ``ADMIN$`` root, as Win32 does.
            folded = os.path.abspath(_fold_windows_alias(joined))
        else:
            folded = os.path.join(os.path.abspath(_fold_windows_alias(base_dir)), folded)
    if base_dir and not os.path.isabs(unfolded):
        unfolded = os.path.join(os.path.abspath(base_dir), unfolded)
    return folded, unfolded


def _is_unc_path(expanded: str) -> bool:
    """``\\\\server\\share\\...``: two or more leading separators, either style (as ``is_unc_shape``).

    On Windows ``os.path.realpath`` on a UNC path opens it
    (``GetFinalPathNameByHandle``), which is a network round-trip to the named
    host -- a dead or slow host stalls the caller for the SMB timeout, and a
    UNC token in an agent's command is the ordinary way to name a share, not a
    symlink-bypass vector: the fence's targets are local drive spellings that a
    UNC realpath never produces (``\\\\?\\UNC\\...``).  So a UNC token is matched
    lexically and never probed, the same stance the mapped-drive fence below
    takes for a foreign drive letter.
    """
    return bool(_UNC_PREFIX_RE.match(expanded))


def _on_drive_of(path: str, *homes: str) -> bool:
    r"""Whether *path* is on the drive or share of one of *homes* (spellings of one home).

    ``\\?\C:\x`` reads as ``C:\x`` and a share's namespace spellings (``\\?\UNC\host\share``,
    ``\\.\UNC\host\share``) as ``\\host\share`` (:func:`_fold_unc_namespace`); a ``..`` that
    climbs past the drive (``\\.\C:\..\GLOBALROOT``) leaves it. Lexical: it never touches a
    volume.
    """

    def drive(spelling: str) -> str:
        folded = spelling if _climbs_past_drive(spelling) else _fold_windows_namespace(spelling)
        return os.path.normcase(os.path.splitdrive(_fold_unc_namespace(folded))[0])

    return any(drive(path) == drive(home) for home in homes)


def _fold_unc_namespace(path: str) -> str:
    r"""A share named through a namespace prefix in its plain spelling (``\\?\UNC\h\s\x`` and
    ``\\.\UNC\h\s\x`` -> ``\\h\s\x``), else *path* as written; identity off Windows.

    A verbatim prefix (exactly ``\\?\`` or ``\??\``) gets none of its ``..`` applied by Win32:
    one inside the share is applied here, and one that would remove the share, or a ``/``,
    leaves *path* as written. Below a device prefix (``\\.\``, ``//?/``) Win32 normalizes, so
    a ``..`` there can move the path to another share. Lexical: it never asks a share anything,
    and another name for the same host (another DNS name, an address) stays a different spelling.
    """
    if not _ON_WINDOWS or path[4:7].upper() != "UNC" or path[7:8] not in ("\\", "/"):
        return path
    verbatim = path[:4] in ("\\\\?\\", "\\??\\")
    if verbatim and "/" in path:
        return path
    if not verbatim and path[:4].replace("/", "\\") not in ("\\\\?\\", "\\\\.\\"):
        return path
    names: list[str] = []
    for name in (path[8:] if verbatim else path[8:].replace("/", "\\")).split("\\"):
        if name == "..":
            if len(names) <= (2 if verbatim else 0):
                return path
            names.pop()
        elif name not in ("", "."):
            trailing_dot = not verbatim and name[-1:] == "." and name[-2:] != ".."
            names.append(name[:-1] if trailing_dot else name)
    return "\\\\" + "\\".join(names) if len(names) >= 2 else path


_ResolvedT = TypeVar("_ResolvedT")


def _resolve_on_calling_thread(
    worker: Callable[[str], _ResolvedT], expanded: str, timeout: float
) -> _ResolvedT:
    """Run *worker(expanded)* HERE, with *timeout* as the deadline its child requests share.

    On the calling thread by design, not for want of a pool: the answer comes back
    from the child over a pipe, and the thread that wants it must be the one blocked
    in that read.  Handing the round trip to a worker thread puts two more GIL
    handoffs between question and answer (worker pickup, caller wake-up), each up to a
    switch interval behind every other runnable thread, which is what made the
    thread-pool version of this resolver a no-op under load -- measured at 48
    contenders, 81 ms this way against 2681 ms pooled, the latter over the budget.
    The worker's own Python (env reads, casefolding) is microseconds; only the
    ``realpath`` was ever the cost, and that now runs one process over.
    """
    _child_budget.deadline = time.monotonic() + timeout
    try:
        return worker(expanded)
    finally:
        _child_budget.deadline = None


def _run_resolution_bounded(
    expanded: str,
    worker: Callable[[str], _ResolvedT],
    *,
    budget: float | None = None,
    candidate: bool = False,
    also: str | None = None,
) -> _ResolvedT | None:
    """Run *worker(expanded)*, its ``realpath`` work in the resolver child, within the budget.

    The shared core under :func:`_resolved_forms_bounded` (the agent-supplied
    CANDIDATE), :func:`_resolved_root_key` and :func:`_rebuild_targets_bounded`
    (the TARGET anchors: ``$HOME``, the override roots and the keystone leaves).
    Both kinds of resolution stat the same filesystem from the event loop, so they
    share one child pool, one budget and one per-prefix cooldown: a stall observed
    while anchoring ``$HOME`` refuses candidate resolution under that prefix for
    the same window, and a stall on a candidate keeps the anchors from re-probing
    the same wedged mount every time the target cache expires.

    Returns the worker's value, or ``None`` when resolution FAILED -- the pool
    refused work at interpreter exit, or faulted in a way the worker did not
    classify.  A resolution that does not COMPLETE is different and raises
    :class:`PathResolutionStalled` instead, both on the timing-out call and,
    without touching the filesystem, for every later call under the same
    :func:`_stall_prefix` until the cooldown lapses.  Repeated stalls under one
    prefix double the cooldown up to ``_PATH_RESOLVE_COOLDOWN_MAX_SECS``.  Never
    blocks the caller for longer than *budget* plus its grace -- a capped fraction
    of *budget* folded into the child's single deadline, since a child that misses
    it is destroyed rather than waited on.  The wait also consumes the calling
    thread's cumulative allowance -- excluding a wait below the floor, round-trip
    overhead rather than filesystem latency; exhaustion refuses without a request
    or a charge until the quiet window expires.

    WHAT A TIMEOUT MEANS, and how the prefix is charged.  The thread pool this
    replaced classified a miss by thread-shaped signals -- was the future ever
    claimed, was the worker started, what syscall was that thread in -- and none of
    those has a referent once the work is a process reached from this thread.  The
    child-shaped signals are the exception the pool raises:

    * a plain ``TimeoutError`` means NO child ever took the request (every child was
      leased to another caller for the whole budget): evidence about load, not the
      mount, so this call alone is refused and nothing is charged;
    * :class:`SubprocessPoolTimeout` means a child took it and missed the deadline,
      and carries what that child was doing when the budget ran out.  Blocked in a
      stat/readlink syscall, or unsampleable (non-Linux, unmapped architecture), and
      the mount is charged; on-CPU or in a ``futex``, and it is the load arm:
      refused, not charged, bounded by :func:`_load_arm_budget_spent`.  Charging
      ALSO requires that the budget and grace were granted in full: a wait clamped by
      the allowance proves nothing about the mount.

    The UNC shortcut is NOT here: skipping a ``\\\\server\\share`` token is a
    stance about agent-supplied CANDIDATES (:func:`_resolved_forms_bounded`),
    whose fence targets a UNC realpath never produces.  The anchors are the
    fence itself, and a UNC home with a junction inside ``KIROCREW_HOME`` must
    still be canonicalised or a canonical-spelling request would miss the
    governance file (found in review); the bound makes that probe safe.

    Every off-loop request made inside :func:`bounded_judgment` checks its shared
    deadline before submission. *candidate* marks the only kind whose granted wait
    is also clamped to the remaining judgment budget; an admitted anchor keeps its
    full budget plus grace.

    *budget* sizes the wait to the work the caller submits: the anchor REBUILD is
    one request carrying a few hundred paths and passes
    ``_PATH_RESOLVE_REBUILD_TIMEOUT_SECS``, while a candidate resolution keeps the
    default.

    *also* is a second path the same request looks up (a folder comparison's other
    spelling). A child killed at the deadline cannot say which of the two it was on, so
    *also*'s prefix is admitted like *expanded*'s, charged with it when the child was
    blocked in the filesystem, and cleared with it when the request answers.
    """
    if budget is None:
        budget = _PATH_RESOLVE_TIMEOUT_SECS
    now = _path_resolve_clock()
    prefix = _stall_prefix(expanded)
    also_prefix = prefix if also is None else _stall_prefix(also)
    on_loop = _running_event_loop()
    judgment_left = getattr(_judgment_budget, "left", None) if not on_loop else None
    if judgment_left is not None and judgment_left <= 0:
        logger.debug(
            "sensitive-path symlink resolution refused without probing: the "
            "judgment's shared resolver budget is spent; prefix not charged"
        )
        raise PathResolutionStalled(expanded, prefix, cause=StallCause.JUDGMENT_BUDGET_SPENT)
    with _path_resolve_lock:
        histories = {
            key: _path_resolve_degraded.get(key) for key in dict.fromkeys((prefix, also_prefix))
        }
    spelled = {also_prefix: also or expanded, prefix: expanded}
    for key, history in histories.items():
        if history is not None and now < history[0]:
            raise PathResolutionStalled(spelled[key], key, cause=StallCause.COOLDOWN_OPEN)
    stalled_before = [key for key, history in histories.items() if history is not None]
    if stalled_before and _pool_down_to_last_child():
        # A re-probe of a prefix that has already stalled, with one live child left:
        # the probe is expected to wedge, and a wedged child is killed and replaced
        # only while the pool's list of killed-but-unexited children has room, so
        # spending the last child here would leave every OTHER prefix refused
        # uncharged for as long as that mount stays wedged.  Extend
        # the prefix's own cooldown instead and refuse; the mount is probed again when
        # a second child is back.  Nothing was observed, so no stall is recorded.
        logger.debug(
            "sensitive-path re-probe of a stalled prefix refused: the resolver pool is "
            "down to its last child; prefix cooldown extended"
        )
        for key in stalled_before:
            _extend_cooldown(key)
        key = stalled_before[0]
        raise PathResolutionStalled(spelled[key], key, cause=StallCause.REPROBE_DEFERRED)
    caller_tid = threading.get_ident()
    seconds_spent = 0.0
    if on_loop:
        with _path_resolve_lock:
            if len(_path_resolve_thread_waits) > 64:
                # Clearing live entries would let thread churn refund the loop's spend.
                expired = [
                    tid for tid, (end, _) in _path_resolve_thread_waits.items() if now >= end
                ]
                for expired_tid in expired:
                    del _path_resolve_thread_waits[expired_tid]
            window_end, seconds_spent = _path_resolve_thread_waits.get(caller_tid, (0.0, 0.0))
            if now >= window_end:
                seconds_spent = 0.0
    if on_loop:
        remaining = _PATH_RESOLVE_WAIT_CAP_SECS - seconds_spent
    elif candidate and judgment_left is not None:
        remaining = judgment_left
    else:
        remaining = float("inf")
    if remaining <= 0:
        # No work ran, so this refusal says nothing about the prefix's mount.
        logger.debug(
            "sensitive-path symlink resolution refused without probing: %s; prefix not " "charged",
            (
                "calling thread's cumulative wait allowance exhausted"
                if on_loop
                else "the judgment's shared resolver budget is spent"
            ),
        )
        raise PathResolutionStalled(
            expanded,
            prefix,
            cause=(
                StallCause.WAIT_ALLOWANCE_SPENT if on_loop else StallCause.JUDGMENT_BUDGET_SPENT
            ),
        )
    # Budget plus grace, as ONE deadline (see the note above _PATH_RESOLVE_GRACE_FACTOR).
    entitled = budget + min(budget * _PATH_RESOLVE_GRACE_FACTOR, _PATH_RESOLVE_GRACE_MAX_SECS)
    granted = min(entitled, remaining)
    wait_start = _path_resolve_clock()
    try:
        value = _resolve_on_calling_thread(worker, expanded, granted)
    except TimeoutError as exc:
        sampled = exc.child_syscall if isinstance(exc, SubprocessPoolTimeout) else None
        if not isinstance(exc, SubprocessPoolTimeout):
            # No child took the request: every child was leased for the whole budget.
            # Evidence about load, not the mount.
            logger.debug(
                "sensitive-path symlink resolution refused: the resolver pool was "
                "saturated and the resolution never started; prefix not charged"
            )
            raise PathResolutionStalled(expanded, prefix, cause=StallCause.POOL_SATURATED) from None
        if granted < entitled:
            # The deadline was clamped by the calling thread's allowance or its
            # judgment's budget, not by
            # anything the filesystem did -- and on a host where the syscall probe
            # cannot discriminate (every Windows host, Apple silicon) the grace is
            # the ONLY signal, so a truncated one answers nothing.  Refuse this call.
            logger.debug(
                "sensitive-path resolution timed out with its budget or grace clamped "
                "by the calling thread's wait allowance or judgment budget; prefix not "
                "charged"
            )
            raise PathResolutionStalled(expanded, prefix, cause=StallCause.GRACE_CLAMPED) from None
        blocked = _child_blocked_in_filesystem(sampled)
        if not blocked and not _load_arm_budget_spent(prefix):
            # The child RAN but was not in the filesystem when the budget ran out: the
            # same conclusion as the saturated-pool arm, reached one step later.  Refuse THIS
            # resolution instead of opening a cooldown across every path under the
            # prefix.
            logger.debug("sensitive-path resolution timed out under load; prefix not charged")
            raise PathResolutionStalled(expanded, prefix, cause=StallCause.UNDER_LOAD) from None
        cause = StallCause.FILESYSTEM_STALL if blocked else StallCause.LOAD_BUDGET_SPENT
        if blocked:
            logger.debug("sensitive-path resolution timed out blocked in the filesystem")
        else:
            logger.debug(
                "sensitive-path resolution timed out under load with the prefix's uncharged "
                "probes used up; prefix charged"
            )
        # A miss under load says nothing about either mount, so only the first is charged.
        _mark_stalled(prefix, budget, cause=cause, also=also_prefix if blocked else None)
        getattr(path_resolve_executor(), "note_filesystem_stall", lambda: None)()  # hold evidence
        raise PathResolutionStalled(
            expanded,
            prefix,
            cause=cause,
            sampled_in_filesystem=_sample_shows_filesystem_wait(sampled),
        ) from None
    except PathResolutionStalled:
        # The worker itself refused (a transport fault to the child): fail-closed,
        # exactly like a stall, and never the lexical forms.
        raise
    except Exception:
        # The worker's own exceptions are already swallowed inside the worker;
        # anything else here is a pool fault, and the gate's contract is to keep
        # the lexical forms rather than fail the tool call.
        logger.debug("sensitive-path symlink resolution failed", exc_info=True)
        return None
    finally:
        wait_end = _path_resolve_clock()
        elapsed = max(0.0, wait_end - wait_start)
        if on_loop and elapsed >= _PATH_RESOLVE_WAIT_FLOOR_SECS:
            with _path_resolve_lock:
                _path_resolve_thread_waits[caller_tid] = (
                    wait_end + _PATH_RESOLVE_WAIT_WINDOW_SECS,
                    seconds_spent + elapsed,
                )
        if judgment_left is not None:
            # From the value read at the start, so a resolution nested in this
            # one's worker is not counted twice.
            _judgment_budget.left = judgment_left - elapsed
    if stalled_before:
        # The mount answered again: forget the stall history so the next stall
        # starts from the base cooldown rather than an inherited backoff. A deadline
        # extension is not a new observation, but a new charge increments the stall
        # count and is newer evidence, so only that charge stays.
        with _path_resolve_lock:
            for key in stalled_before:
                history = _path_resolve_degraded.get(key)
                expected = histories[key]
                if history is not None and expected is not None and history[1] == expected[1]:
                    del _path_resolve_degraded[key]
    return value


def _resolved_forms_bounded(expanded: str, *, long_names: bool = False) -> set[str]:
    """Return the symlink-resolved spellings of *expanded*, or an empty set.

    Empty means resolution FAILED (see :func:`_run_resolution_bounded`) or was
    deliberately not attempted -- a UNC path on Windows, see
    :func:`_is_unc_path`: the caller keeps the lexical forms, exactly as before
    the bound existed.  A resolution that does not COMPLETE raises
    :class:`PathResolutionStalled` through here, and every gate turns that into
    a refusal.  Tests swap :func:`_resolved_spellings` at module level for a
    blocking stub and advance ``_path_resolve_clock``.  *long_names* is for the deny-side
    checks: on WSL each spelling and *expanded* normalized also come with their short names
    spelled as listed (:func:`_short_names_open`); an allow-side check keeps ``realpath``'s.
    """
    if _ON_WINDOWS and _is_unc_path(expanded):
        return set()
    worker: Callable[[str], set[str]] = _resolved_spellings
    if long_names and _short_names_open():
        worker = functools.partial(_resolved_spellings, long_names=True)
    forms = _run_resolution_bounded(expanded, worker, candidate=True)
    return set() if forms is None else forms


def _realpaths_or_none(paths: list[str]) -> list[str | None]:
    """``os.path.realpath`` of every anchor in *paths*, in order, in ONE child round trip.

    ``None`` per entry where ``realpath`` raised.  Absolutized before sending, for
    the reason :func:`_resolved_spellings` gives.  A transport fault raises
    :class:`PathResolutionStalled` for the first anchor: the target set is never
    rebuilt from lexical spellings (see :func:`_resolved_root_key` for the fallbacks
    review found open), and no cooldown is charged, because a child fault is not a
    stalled mount.
    """
    # The child's own batch walk, run here when a batch resolves in this interpreter, so
    # the two places a batch can resolve share one reading of it. Imported here: a name
    # bound at module level would be one more the ``paths`` facade has to serve.
    from ._child_realpath import realpaths_sharing_folders

    return _child_batch(OP_REALPATH_MANY, paths, realpaths_sharing_folders)


def _realpaths_of_files_in_folders(paths: list[str]) -> list[str | None]:
    """:func:`_realpaths_or_none` for files a loader opens as written: ``None`` also where
    the folder that spelling walks to is missing, or the path names a folder
    (``_child_realpath.realpaths_of_files_in_folders``). Absolutized first, since that
    walk reads each path's folder off its text."""
    from ._child_realpath import realpaths_of_files_in_folders

    absolute = [_absolutized(path) for path in paths]
    return _child_batch(OP_REALPATH_FILE_IN_FOLDER, absolute, realpaths_of_files_in_folders)


def _non_folders(paths: list[str]) -> list[str | None]:
    """Each path whose name exists and leads to no folder, ``None`` otherwise, in one
    child round trip (``_child_realpath.non_folders``)."""
    from ._child_realpath import non_folders

    return _child_batch(OP_NON_FOLDERS, paths, non_folders)


def _same_folder_on_disk(first: str, second: str, *, candidate: bool) -> bool:
    """Whether the volume reads *first* and *second* as one folder
    (``_child_realpath.same_folder``), asked of the resolver child within the gate's budget,
    so a share that does not answer costs a killed child instead of a stalled check.

    No answer has a safe boolean: one caller refuses on "one folder", another drops the
    hooks fence on it. So a stall, a child fault, a pool failure or a child that cannot
    start raises :class:`PathResolutionStalled`, which every gate refuses.

    *candidate* is the caller's role: true when *first* comes from the agent's path, whose
    wait is clamped to the judgment's remaining budget, and false for a comparison of
    configured folders, which keeps an anchor's full bound and is recorded as the targets'
    stall. Both spellings' prefixes are admitted and charged (``also``)."""
    pair = [_absolutized(first), _absolutized(second)]
    stage = StallStage.CANDIDATE if candidate else StallStage.TARGETS

    def _ask(_expanded: str) -> bool:
        try:
            payload = _child_request(OP_SAME_FOLDER, pack_strings(os.fsencode(p) for p in pair))
        except SubprocessPoolUnavailable as exc:
            logger.debug("resolver child faulted on a folder comparison: %s", exc)
            raise PathResolutionStalled(
                pair[0], _stall_prefix(pair[0]), cause=StallCause.CHILD_FAULT
            ) from None
        if payload is None:
            # No thread fallback: a lookup stranded on a hung share could not be reclaimed.
            raise PathResolutionStalled(
                pair[0], _stall_prefix(pair[0]), cause=StallCause.CHILD_FAULT
            )
        return payload != b"0"

    try:
        same = _run_resolution_bounded(pair[0], _ask, candidate=candidate, also=pair[1])
    except PathResolutionStalled as exc:
        raise PathResolutionStalled(exc.path, exc.prefix, cause=exc.cause, stage=stage) from None
    if same is None:
        raise PathResolutionStalled(
            pair[0], _stall_prefix(pair[0]), cause=StallCause.RESOLUTION_FAILED, stage=stage
        )
    return same


def _child_batch(
    op: int, paths: list[str], inline: Callable[[list[str]], list[str | None]]
) -> list[str | None]:
    """*op*'s answer for every path in one child round trip, or *inline*'s, run here
    outside a bounded call or when no child can start; ``None`` per empty answer."""
    if not paths:
        return []
    if _outside_bounded_call():
        return inline(paths)
    try:
        payload = _child_request(op, pack_strings(os.fsencode(_absolutized(p)) for p in paths))
    except SubprocessPoolUnavailable as exc:
        logger.debug("resolver child faulted on the anchors: %s", exc)
        raise PathResolutionStalled(
            paths[0], _stall_prefix(paths[0]), cause=StallCause.CHILD_FAULT
        ) from None
    if payload is None:
        return _inline_bounded(paths[0], lambda: inline(paths))
    answers = unpack_strings(payload)
    if len(answers) != len(paths):
        raise PathResolutionStalled(
            paths[0], _stall_prefix(paths[0]), cause=StallCause.ANSWER_MISMATCH
        )
    return [os.fsdecode(value) if value else None for value in answers]


def _realpath_inline(path: str) -> str | None:
    """``os.path.realpath`` in THIS interpreter, ``None`` where it raises (the child's mirror)."""
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return None


def _realpath_or_none(path: str) -> str | None:
    """``os.path.realpath`` for one target anchor; see :func:`_realpaths_or_none`."""
    return _realpaths_or_none([path])[0]


def _git_home_root(logical_home: str) -> str | None:
    """Git for Windows' ``HOME`` when it names a folder other than *logical_home*.

    ``Path.home()`` reads ``USERPROFILE`` on Windows and never ``HOME``, while Git
    for Windows takes ``HOME`` unconditionally when it is set. When that folder
    differs, the ``.git-credentials``, ``.netrc`` and ``.ssh`` Git reads live there,
    so ``paths_targets`` anchors the read floor and publish-artifact parents
    (``_GIT_HOME_LEAVES``) under it too. Off Windows ``Path.home()`` already reads
    ``HOME``, so nothing is added.

    ``HOMEDRIVE`` plus ``HOMEPATH`` is not read: Git uses that pair only when it
    names an existing folder, and checking that would probe a home share, which
    may be disconnected, on every gate decision.
    shortcut: a ``HOME``-unset domain home is not covered; add it with a directory
    check run in the resolver child if such hosts need it.

    It reads the environment only. A value naming no folder still anchors read-gate
    targets, which refuse names that hold nothing; the sandbox mask, which labels
    real files, drops such a root itself (``paths._anchored_home_targets``).
    """
    if not _ON_WINDOWS:
        return None
    raw = os.environ.get("HOME", "")
    if not raw:
        return None
    root = os.path.normpath(os.path.expanduser(raw))
    if not os.path.isabs(root):
        return None
    if os.path.normcase(root) == os.path.normcase(os.path.normpath(logical_home)):
        return None
    return root


def _resolved_env_root(name: str) -> str | None:
    """Resolve an environment home override, or ``None`` when it is unset.

    Falls back to the unresolved absolute form on OSError/ValueError the same way
    the builder does. No validity check: an unsafe override falls back to its
    default inside the owning helper, and that default is already covered by the
    ``$HOME``-rooted entry, so an extra target under a bogus value is harmless
    and fail-safe.

    The value is read VERBATIM -- deliberately not stripped. Whitespace is a legal
    POSIX path character, and the owning resolvers take the variable raw
    (``_valid_override_home`` does ``Path(os.environ.get("KIROCREW_HOME"))``, and
    ``config_dir`` then ``mkdir``s whatever that names). Stripping here would
    anchor the target set on ``<root>`` while the process actually runs out of
    ``"<root> "``, leaving the real ``.env``, signing keys and governance files
    outside the floor this set defines. Emptiness is the only test, so an unset
    or empty override still resolves to ``None``.
    """
    expanded = _expanded_env_root(name)
    if expanded is None:
        return None
    # One child round trip; the gate itself batches every root through
    # _resolve_root_anchors instead, so go through _resolved_root_key from the
    # event loop.  A failure keeps the lexical form, exactly as the OSError arm
    # did.  ``Path.resolve()`` is ``os.path.realpath`` underneath, so the
    # resolved spelling is unchanged.
    return _realpath_or_none(expanded) or _lexical_root(expanded)


def _expanded_env_root(name: str) -> str | None:
    """The ``~``-expanded value of an environment home override, or ``None``."""
    raw = os.environ.get(name, "")
    if not raw:
        return None
    return os.path.expanduser(raw)


def _qualified_env_root(name: str) -> str | None:
    """A store row's root as staging reads it (``identity_stores.configured_store_root``: no ``~``
    or variable expanded), fully qualified (``provider_check_settings.qualify_path``: a relative,
    drive-relative or drive-less value names the folder this process opens), then normalized as
    :func:`_lexical_root` does. Lexical: it asks no volume anything."""
    from kiro_crew.identity_stores import configured_store_root  # kept off the floor's imports
    from kiro_crew.provider_check_settings import qualify_path

    value = configured_store_root(name, os.environ)
    return None if value is None else os.path.normpath(qualify_path(value))


def _held_off_drive(root: str | None, logical_home: str) -> bool:
    """Whether *root*, a qualified root only profile-folder rows name, is off *logical_home*'s
    drive: it is never probed, so those rows are held in that spelling alone. Lexical."""
    return root is not None and not _on_drive_of(root, logical_home)


def _lexical_root(expanded: str) -> str:
    """Absolute, normalized spelling of *expanded* WITHOUT touching the filesystem.

    Deliberately not ``os.path.abspath``: on Windows that calls
    ``GetFullPathName``, which strips a trailing space or dot -- and the
    verbatim contract above says the anchor must keep it, because the owning
    resolvers run out of exactly the spelling the variable carries.
    """
    if not os.path.isabs(expanded):
        expanded = os.path.join(os.getcwd(), expanded)
    return os.path.normpath(expanded)
