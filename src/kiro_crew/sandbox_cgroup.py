"""Probe and size the per-spawn systemd cgroup scope.

Whether a transient user scope can be created, the agents slice it nests under, and the
limits read from config. One of the owners ``kiro_crew.sandbox`` is carved into: every
name here stays readable and patchable as ``kiro_crew.sandbox.<name>``.
"""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import socket
import sys
import threading
import time
import urllib.parse
from typing import TYPE_CHECKING

from kiro_crew import platform_compat
from kiro_crew.config.paths import config_dir

if TYPE_CHECKING:
    from kiro_crew.config.sections_limits import ResourceLimitsConfig

# The single source of the agents-slice name is sandbox_tiers (beside
# _IN_SANDBOX_MARKER, in the lowest sandbox layer); re-exported below so this
# module's public _CGROUP_AGENTS_SLICE name and every reader of it stay unchanged.
from kiro_crew.sandbox_tiers import _CGROUP_AGENTS_SLICE  # noqa: F401

# Logged under the sandbox's name, which operator log filters, level settings
# and the tests' caplog scopes key on.
logger = logging.getLogger("kiro_crew.sandbox")


# ── cgroup v2 scope enforcement (fork bomb + memory DoS) ──
# The RLIMIT preexec (resource_limit_preexec) caps a SINGLE process's FDs, but
# RLIMIT is the wrong tool for the headline threats: RLIMIT_NPROC is
# per-real-UID (not per-spawn-subtree) and RLIMIT_AS caps virtual not resident
# memory. cgroup v2 pids.max / memory.max are the correct per-cgroup ceilings —
# they bound the agent + all its MCP-server/tool descendants as one unit, and
# the kernel enforces at fork()/alloc time (no reaper race). We place each
# agent-influenced spawn in a transient systemd --user --scope, which works
# UNPRIVILEGED when the user session has cgroup v2 delegation (pids + memory
# controllers). See docs/architecture/resource-protection.md.

# Default cgroup ceilings (per agent scope). Overridable via the same
# ``resource_limits`` config block used by apply_resource_limits.
_CGROUP_DEFAULT_MAX_PROCESSES = 8192  # pids.max counts TASKS (threads), not processes;
# 1024 starved legitimate JVM build trees (Gradle + parallel test workers need
# thousands of threads -> pthread_create EAGAIN / 'unable to create native thread'
# while the host is idle); 8192 still bounds fork bombs which spawn tens of
# thousands of tasks near-instantly. Override via resource_limits.max_processes.

# CPUWeight — proportional CPU share for agent scopes (systemd default is 100).
# Setting 50 makes agent scopes yield to interactive work under CPU contention
# while still using 100% of idle CPU — proportional share, never a hard throttle.
# Both grok-build and OpenClaw ship no default CPU quota; fair-share weight is
# the correct default for agent workloads that include legitimate builds.
_CGROUP_DEFAULT_CPU_WEIGHT = 50
# CPUWeight for an agent engine no person waits on (``cgroup_scope_argv(background=)``):
# under contention a person's engine (50) gets the CPU ahead of the background
# engines beside it; idle CPU is still theirs (docs/architecture/resource-protection.md).
_CGROUP_DEFAULT_BACKGROUND_CPU_WEIGHT = 1

# MemoryHigh for each agent scope, as a percent of that scope's own MemoryMax.
# A scope at memory.high=max is never reclaimed on its own: page cache it fills
# grows until the SHARED slice MemoryHigh, where the kernel throttles every
# runtime together. The gap up to MemoryMax must stay about 1%: above memory.high
# the kernel puts the allocating task to sleep for a time that grows with the
# SQUARE of the overage, up to 2 s per allocation batch, and skips sleeps under
# 10 ms, which is where a 1% overage stays. With swap off and no cache left to
# reclaim, a wider gap never reaches MemoryMax, so the command hangs for minutes
# instead of being ended. Override via resource_limits.scope_memory_high_pct;
# 0 emits no MemoryHigh at all.
_CGROUP_DEFAULT_SCOPE_MEMORY_HIGH_PCT = 99

# The memory.max default is HOST-PROPORTIONAL, not a flat cap: the agent
# subprocess tree may occupy up to this fraction of physical RAM before the
# kernel OOM-kills a process in the scope. This is a PER-SCOPE ceiling (each spawn gets its
# own transient scope), so 65% bounds a single runaway tree to a share that
# leaves headroom for the OS + gateway — it is NOT an aggregate host guarantee
# across many concurrent scopes. It gives the agent real headroom on the 16–32
# GB machines this targets (16 GB → ~10.6 GB, 32 GB → ~21.3 GB) — where a flat
# 8 GB cap was both too tight on big boxes and too loose on small ones. There
# is deliberately NO floor: a floor could push a tiny box above 65%, and 65% is
# the ceiling on our take.
_CGROUP_MEMORY_FRACTION = 0.65
# Fallback memory.max (MB) used only when physical RAM can't be read (sysconf
# missing/unknown). The cgroup path is Linux-only, where SC_PHYS_PAGES exists,
# so this is a belt-and-suspenders default, not the normal path.
_CGROUP_FALLBACK_MAX_MEMORY_MB = 8192
# Memory the slice's and a scope's default line always leave outside, for the
# system, the gateway and the kernel's own margin, so the slice's kill comes
# before a host-wide one. On a 7.6 GiB host 1.9 GB was in use outside the slice
# and the kernel ran its host-wide killer with 0.7-0.9 GB still available,
# under the 0.80 line. It is 0.20 of RAM at 15 GiB: larger hosts keep 0.80.
_CGROUP_HOST_ROOM_MB = 3072


def _with_host_room(share_mb: int, total_bytes: int) -> int:
    """*share_mb* of a host with *total_bytes* of RAM, lowered to leave
    :data:`_CGROUP_HOST_ROOM_MB` outside, never under half the RAM. With the
    runtime fabric off, *share_mb* as it is."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return share_mb
    total_mb = total_bytes // (1024 * 1024)
    return max(min(share_mb, total_mb - _CGROUP_HOST_ROOM_MB), total_mb // 2)


def _instance_slice_token() -> str:
    """A short, systemd-safe token identifying THIS instance's data home.

    Hex only, and specifically NO dashes: systemd reads a dash in a slice name
    as a hierarchy separator, so a token containing one would silently insert
    another slice level (and two tokens could collide on a shared prefix).

    Keyed on the resolved data home because that is already the ownership key
    the rest of the codebase uses — ``cleanup_orphaned_session_roots`` reaps
    from a per-data-home account book, which is exactly why it cannot reach a
    co-resident instance's children. Deriving the slice from the same key keeps
    one notion of "whose process is this" instead of adding a second.
    """
    return hashlib.sha256(str(config_dir()).encode("utf-8")).hexdigest()[:12]


def _agents_slice_name() -> str:
    """The slice new agent scopes are placed in: one child per instance.

    Every gateway on a host shared ONE slice, because the name was a module
    constant with no per-instance component. Nothing downstream could then tell
    one instance's scopes from another's, since a scope's identity is its slice
    plus a timestamp and neither names an owner. That is a correctness floor
    for anything operating on scopes as a population: a host routinely runs
    several gateways at once — ``kirocrew pod up`` creates one per pod by
    design — so "every scope in the agents slice" is not "my scopes", and a
    sweep that assumes it is reaches into a live co-resident session.

    Returns a dash-nested CHILD of :data:`_CGROUP_AGENTS_SLICE`, so the parent
    stays the aggregate enforcement boundary: cgroup v2 bounds a descendant by
    the minimum effective limit along its ancestor chain, so the MemoryHigh /
    MemoryMax on the parent keep applying to every instance's scopes exactly as
    before. Callers that match on the parent's name in a cgroup path (it is a
    path component of every scope either way) are likewise unaffected.

    Degrades to the bare parent slice if the data home cannot be resolved: a
    missing ownership component must not fail the spawn, matching how an
    unavailable cgroup backend is handled.
    """
    try:
        token = _instance_slice_token()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(
            "could not derive a per-instance agent slice (%s); falling back to "
            "the shared %s — scopes from this instance will not be "
            "distinguishable from a co-resident gateway's",
            exc,
            _CGROUP_AGENTS_SLICE,
        )
        return _CGROUP_AGENTS_SLICE
    return f"{_CGROUP_AGENTS_SLICE[: -len('.slice')]}-{token}.slice"


def _default_max_memory_mb() -> int:
    """Return the default cgroup ``memory.max`` in MB: a fixed fraction
    (:data:`_CGROUP_MEMORY_FRACTION`) of physical RAM, so the ceiling scales
    with the machine instead of being a flat cap. Falls back to
    :data:`_CGROUP_FALLBACK_MAX_MEMORY_MB` if host RAM can't be determined.
    """
    try:
        total_bytes = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        # The slice's room too: 0.65 of RAM is above the slice's own line on a
        # host under 8.6 GiB, and the same room keeps it at or below that line.
        mb = _with_host_room(
            int(total_bytes * _CGROUP_MEMORY_FRACTION) // (1024 * 1024), total_bytes
        )
        if mb > 0:
            return mb
    except (ValueError, OSError, AttributeError):
        pass
    # Windows has no ``os.sysconf``, so the probe above raises AttributeError and
    # would leave a FLAT cap that ignores the machine entirely. That is not a
    # cosmetic gap now that ``apply_windows_resource_ceiling`` consumes this
    # value: on an 8 GB host the fallback EQUALS physical RAM and on a smaller
    # one it exceeds it, so the Job object's memory limit could never engage
    # before the host was exhausted — the ceiling would exist and enforce
    # nothing. Ask the kernel instead. ``system_memory()`` returns None off
    # Windows, so POSIX still reaches the fallback below unchanged.
    mem = platform_compat.system_memory()
    if mem is not None:
        mb = int(mem[0] * _CGROUP_MEMORY_FRACTION) // (1024 * 1024)
        if mb > 0:
            return mb
    return _CGROUP_FALLBACK_MAX_MEMORY_MB


# Cached (available, reason) probe result. Half of what it depends on is NOT
# process-stable: the systemd user manager, its bus and its delegated controllers
# belong to the user's LOGIN, and logind tears all three down at the last logout
# on a host without lingering while ``XDG_RUNTIME_DIR`` stays set in our
# environment. So the cache is keyed on a cheap fingerprint of that session state
# (:func:`_cgroup_scope_session_fingerprint`) and re-validated on a TTL; see
# :func:`_probe_cgroup_scope`.
_CGROUP_SCOPE_PROBE: tuple[bool, str] | None = None
# The fingerprint and monotonic timestamp the cached probe was computed against.
_CGROUP_SCOPE_PROBE_SESSION: tuple[object, ...] | None = None
_CGROUP_SCOPE_PROBE_AT = 0.0
# Upper bound on how long a cached probe is trusted without recomputing it. The
# fingerprint catches the normal logout (logind removes the runtime directory);
# this catches a manager that died and left its socket file behind, which no
# stat can tell apart from a live one. A recompute is a handful of small file
# reads and one non-blocking connect(), so once a minute costs nothing.
_CGROUP_SCOPE_PROBE_TTL_SECONDS = 60.0
_CGROUP_SCOPE_PROBE_LOCK = threading.Lock()
# Counts the user-manager sessions this process has seen enforcement in: it goes
# up each time the probe computes "available" for the first time, after an
# "unavailable" answer, or under a new session fingerprint. The slice-level
# ceilings are ``--runtime`` properties that vanish with the login session, so
# state recorded for an earlier epoch (an applied value, a failed apply) says
# nothing about the current user manager; the slice reconcilers compare their
# stamp with :func:`_cgroup_scope_epoch` to re-apply after a re-login.
_CGROUP_SCOPE_EPOCH = 0
_CGROUP_WARNED = False
# Appended to every "no reachable user manager" reason, so both the one-time
# warning and the mid-run transition warning name the fix an operator can apply.
_CGROUP_LINGER_REMEDY = (
    "the systemd user manager is not running for this user, which logind does "
    "when the last login session ends on a host without lingering; "
    "`loginctl enable-linger $USER` keeps it running (it needs sudo on a managed "
    "host), and the ceiling returns on its own once the "
    "manager is back"
)


def _warn_cgroup_unavailable(reason: str) -> None:
    """Emit the one-time SECURITY warning for a host without cgroup enforcement.

    Shared by the per-spawn wrapper and the slice-limit application so a host
    where delegation is missing produces exactly ONE warning, no matter which
    site notices first — both react to the same host condition.
    """
    global _CGROUP_WARNED
    if _CGROUP_WARNED:
        return
    _CGROUP_WARNED = True
    logger.warning(
        "SECURITY: cgroup v2 scope enforcement unavailable (%s); %s See "
        "https://github.com/kirodotdev/KiroCrew/blob/main/"
        "docs/architecture/resource-protection.md",
        reason,
        _cgroup_unavailable_effect(),
    )


def _cgroup_unavailable_effect() -> str:
    """What the warning says is and is not enforced, read from what is live here.

    On Windows a per-spawn Job object (``apply_windows_resource_ceiling``) caps the
    processes and memory of the ACP agent runtime and of pod gateways only; a pod's
    descendants inherit its Job. Outside a pod, other subprocesses -- cron scripts,
    app backends -- get no Job of their own, so the warning must not say "each agent
    tree is capped". ``RLIMIT_NOFILE`` is named only where
    the ``resource`` module exists to install it -- not on Windows.

    On Linux the line also says where the tree stays: with no scope wrapper nothing
    moves it, so it keeps the cgroup of the process that spawned it, and logind and
    polkit read a process's login session from its cgroup.
    """
    try:
        import resource  # noqa: F401 -- presence is the question: POSIX only
    except ImportError:
        rlimit_live = False
    else:
        rlimit_live = True
    if platform_compat.IS_WINDOWS:
        effect = (
            "agent subprocess fork-bomb / memory-DoS ceilings are NOT enforced on this "
            "host, except under a per-spawn Job object: it caps the ACP agent runtime's "
            "processes and memory, and in a pod the gateway's Job also covers what it "
            "launches; other subprocesses get no ceiling of their own."
        )
    else:
        effect = "agent subprocess fork-bomb / memory-DoS ceilings are NOT enforced on this host."
    if rlimit_live:
        effect += " RLIMIT_NOFILE still applies."
    if platform_compat.IS_LINUX:
        effect += (
            " Agent subprocesses also stay in the cgroup of the process that spawned them, "
            "normally the gateway's: when that is a login session's scope, logind and "
            "polkit count them as part of that session."
        )
    return effect


# cgroup v2 directory of the systemd user manager's subtree (transient
# --user units always live under user@<uid>.service on the unified
# hierarchy); ``{uid}`` is filled at resolve time. Module-level so tests can
# point the resolver at a fabricated tree.
_USER_MANAGER_CGROUP_BASE = "/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service"


def _user_slice_controllers_path() -> str:
    """The ``cgroup.controllers`` that says what this uid's agent scopes can use.

    The scopes live under the user manager (``user@<uid>.service``), which has only
    the controllers its ``Delegate=`` passed down, so its file decides. The logind
    user slice one level up can list more; it is read only when the manager's file
    does not exist. One that cannot be looked at is still returned, so its reader fails
    and reports no delegation.
    """
    uid = platform_compat.effective_uid()
    manager = f"{_USER_MANAGER_CGROUP_BASE.format(uid=uid)}/cgroup.controllers"
    try:
        os.stat(manager)
    except FileNotFoundError:
        return f"/sys/fs/cgroup/user.slice/user-{uid}.slice/cgroup.controllers"
    except OSError:
        pass
    return manager


def _user_bus_socket_paths() -> tuple[str, ...]:
    """Every socket of each route ``systemd-run --user`` can take to a user manager.

    ``systemd-run --scope`` dials ``$XDG_RUNTIME_DIR/systemd/private`` and falls
    back to the session bus (``DBUS_SESSION_BUS_ADDRESS``), but only a user
    manager can admit the scope. A bus that answers is not one: a gateway under
    its own ``dbus-run-session`` bus keeps that bus after the manager stops, and a
    plain ``dbus-daemon --session`` can listen with no manager behind it. Only the
    manager creates ``<runtime dir>/systemd/private`` (its own bus is
    ``<runtime dir>/bus``), so there are two kinds of route:

    * ``$XDG_RUNTIME_DIR/systemd/private``, first and on its own: systemd-run
      dials it directly.
    * For each ``DBUS_SESSION_BUS_ADDRESS`` ``unix:path=<dir>/bus`` entry whose
      ``<dir>`` is not ``XDG_RUNTIME_DIR``, ``<dir>/systemd/private`` followed by
      ``<dir>/bus``. systemd-run never dials that ``systemd/private``; it proves
      the manager runs there, and the bus is systemd-run's way to it, so the
      route needs both. A ``<dir>`` equal to ``XDG_RUNTIME_DIR`` adds nothing:
      its manager socket is the first route.

    The tuple is flat, in that order, so the probe's stat fingerprint covers
    every socket the probe dials; :func:`_user_bus_reachable` reads the routes
    back from each path's shape. A bus socket with any other name (a
    ``dbus-run-session`` socket) has no manager beside it and is skipped, and so
    are abstract and non-unix transports -- they have no path to stat or dial
    here.

    A D-Bus address value may percent-escape any byte (the spec's escaping is
    ``%XX`` over the raw bytes), so it is decoded before use; probing the
    escaped spelling literally would miss a live bus and drop the ceiling. A
    decoded value carrying a NUL cannot name any filesystem socket and would
    make ``os.stat`` raise ``ValueError`` on the spawn path, so it is skipped.
    """
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "")
    direct = os.path.join(runtime_dir, "systemd", "private") if runtime_dir else ""
    paths: list[str] = [direct] if direct else []
    for entry in os.environ.get("DBUS_SESSION_BUS_ADDRESS", "").split(";"):
        transport, _, params = entry.partition(":")
        if transport != "unix":
            continue
        for param in params.split(","):
            key, _, value = param.partition("=")
            if key != "path" or not value:
                continue
            decoded = urllib.parse.unquote_to_bytes(value)
            if decoded and b"\0" not in decoded:
                bus = os.fsdecode(decoded)
                manager = os.path.join(os.path.dirname(bus), "systemd", "private")
                if os.path.basename(bus) == "bus" and manager != direct:
                    paths.extend((manager, bus))
    return tuple(dict.fromkeys(paths))


def _stat_identity(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _cgroup_scope_session_fingerprint() -> tuple[object, ...]:
    """Cheap per-spawn identity of the login-scoped state the probe depends on.

    Stats only -- no reads, no connects -- so it is safe on the event loop at
    every spawn. Changes when logind removes or recreates the runtime directory,
    when the user manager re-creates its sockets (new inode), when its cgroup
    comes or goes, or when the gateway's bus locators change. Off Linux it
    is constant: nothing there is session-scoped.
    """
    if sys.platform != "linux":
        return ()
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "")
    sockets = _user_bus_socket_paths()
    return (
        runtime_dir,
        _stat_identity(runtime_dir) if runtime_dir else None,
        sockets,
        tuple(_stat_identity(path) for path in sockets),
        _stat_identity(_user_slice_controllers_path()),
    )


def _user_bus_reachable() -> tuple[bool, str]:
    """True when every socket of some :func:`_user_bus_socket_paths` route answers.

    The routes are read back from the flat tuple by shape: the
    ``XDG_RUNTIME_DIR`` ``systemd/private`` is a route on its own, and each
    ``<dir>/bus`` is a route together with the ``<dir>/systemd/private`` listed
    before it. That manager socket is dialed with its bus and never counts
    alone: systemd-run reaches that manager only through the bus, so a live
    manager socket beside a dead bus still fails every spawn.

    A socket FILE is not a manager: one that died leaves it behind (refused),
    and a seccomp or LSM policy can refuse ``connect()`` outright (EPERM) --
    either way ``systemd-run`` dies with ``Failed to connect to bus`` before it
    execs the command it wraps. The connect is NON-BLOCKING, so a listener with
    a full backlog answers EAGAIN instead of stalling the caller; that still
    proves something is listening and counts as reachable. The connection is
    closed at once, before any D-Bus authentication, which the bus treats as an
    ordinary client hang-up. When no route answers, the reason lists every
    socket that failed with its error.
    """
    paths = _user_bus_socket_paths()
    if not paths:
        return (False, "no XDG_RUNTIME_DIR (no systemd user session)")

    def _connect_error(path: str) -> int:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.setblocking(False)
                err = sock.connect_ex(path)
        except OSError as exc:
            err = exc.errno or errno.EIO
        return 0 if err in (0, errno.EAGAIN, errno.EINPROGRESS) else err

    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "")
    direct = os.path.join(runtime_dir, "systemd", "private") if runtime_dir else ""
    failures: list[str] = []
    for path in paths:
        if path == direct:
            route: tuple[str, ...] = (path,)
        elif os.path.basename(path) == "bus":
            route = (os.path.join(os.path.dirname(path), "systemd", "private"), path)
        else:
            continue  # a bus route's manager socket, dialed with that bus
        failed = [f"{p}: {os.strerror(err)}" for p in route if (err := _connect_error(p))]
        if not failed:
            return (True, "ok")
        failures.extend(failed)
    return (False, f"user bus unreachable ({'; '.join(failures)}): {_CGROUP_LINGER_REMEDY}")


def _probe_cgroup_scope() -> tuple[bool, str]:
    """Return (available, reason) for unprivileged cgroup-v2 scope enforcement.

    Requires, on Linux: a pure cgroup-v2 mount, the ``pids`` and ``memory``
    controllers delegated to our user manager, a ``systemd-run`` binary, and a
    REACHABLE user manager. Any missing piece → not available.

    The answer follows the user's login rather than the process: it is
    recomputed whenever :func:`_cgroup_scope_session_fingerprint` changes and at
    most every :data:`_CGROUP_SCOPE_PROBE_TTL_SECONDS`. A gateway started inside
    an SSH session therefore stops prepending ``systemd-run`` once logind has
    stopped the user manager -- which it would otherwise keep doing, failing
    every spawn with ``Failed to connect to bus`` -- and takes the same no-scope
    path a gateway started after the logout takes; and it bounds spawns again
    when the manager comes back. Either flip is logged (see
    :func:`_log_cgroup_scope_transition`), so the ceiling is never lost quietly.
    """
    global _CGROUP_SCOPE_PROBE, _CGROUP_SCOPE_PROBE_SESSION, _CGROUP_SCOPE_PROBE_AT
    global _CPU_DELEGATED, _CGROUP_SCOPE_EPOCH
    session = _cgroup_scope_session_fingerprint()
    now = time.monotonic()
    cached = _CGROUP_SCOPE_PROBE
    if (
        cached is not None
        and session == _CGROUP_SCOPE_PROBE_SESSION
        and now - _CGROUP_SCOPE_PROBE_AT < _CGROUP_SCOPE_PROBE_TTL_SECONDS
    ):
        return cached
    with _CGROUP_SCOPE_PROBE_LOCK:
        cached = _CGROUP_SCOPE_PROBE
        if (
            cached is not None
            and session == _CGROUP_SCOPE_PROBE_SESSION
            and now - _CGROUP_SCOPE_PROBE_AT < _CGROUP_SCOPE_PROBE_TTL_SECONDS
        ):
            return cached
        previous_session = _CGROUP_SCOPE_PROBE_SESSION
        result = _compute_cgroup_scope_probe()
        if result[0] and (cached is None or not cached[0] or session != previous_session):
            _CGROUP_SCOPE_EPOCH += 1
        _CGROUP_SCOPE_PROBE = result
        _CGROUP_SCOPE_PROBE_SESSION = session
        _CGROUP_SCOPE_PROBE_AT = now
        # The cpu controller is listed in the same file; re-read it with the rest.
        _CPU_DELEGATED = None
    if cached is not None and cached[0] != result[0]:
        _log_cgroup_scope_transition(result)
    return result


def _cgroup_scope_epoch() -> int:
    """Return the current enforcement epoch (see :data:`_CGROUP_SCOPE_EPOCH`).

    Read through this function, not by importing the name, so a caller in
    another module always sees the value the last probe wrote.
    """
    return _CGROUP_SCOPE_EPOCH


def expire_cgroup_scope_probe() -> None:
    """Make the next :func:`_probe_cgroup_scope` read the host again.

    For a caller that knows the user manager just exited
    (``acp.user_manager_exit.settle``): its socket files can outlive it for a moment,
    and no stat tells them from live ones, so the cached answer would last until the
    TTL. The answer is kept, so the next probe still compares against it and logs
    the flip.
    """
    global _CGROUP_SCOPE_PROBE_AT
    with _CGROUP_SCOPE_PROBE_LOCK:
        _CGROUP_SCOPE_PROBE_AT = float("-inf")


def _log_cgroup_scope_transition(result: tuple[bool, str]) -> None:
    """Report a mid-run flip of scope availability, once per flip.

    Losing the ceiling is a SECURITY warning even when the one-time startup
    warning already fired for an earlier outage: the operator must be able to
    see from the log WHEN new spawns stopped being bounded. It also marks the
    one-time warning as spent, so ``cgroup_scope_argv`` does not repeat it.
    """
    global _CGROUP_WARNED
    available, reason = result
    if available:
        logger.info(
            "cgroup v2 scope enforcement is available again; new agent subprocesses "
            "are bounded by the fork-bomb / memory-DoS ceilings once more."
        )
        return
    _CGROUP_WARNED = True
    logger.warning(
        "SECURITY: cgroup v2 scope enforcement became unavailable while the gateway "
        "was running (%s). New agent subprocesses start WITHOUT the fork-bomb / "
        "memory-DoS ceilings (RLIMIT_NOFILE still applies) instead of failing with "
        "'Failed to connect to bus'. Agent subprocesses also stay in the cgroup of the "
        "process that spawned them, normally the gateway's: when that is a login "
        "session's scope, logind and polkit count them as part of that session. See "
        "https://github.com/kirodotdev/KiroCrew/blob/main/"
        "docs/architecture/resource-protection.md",
        reason,
    )


def _compute_cgroup_scope_probe() -> tuple[bool, str]:
    """Uncached capability check backing :func:`_probe_cgroup_scope`."""
    if sys.platform != "linux":
        return (False, "not Linux")
    # The same fixed-directory lookup ``cgroup_scope_argv`` pins its wrapper
    # with, minus its PATH-walking miss diagnostic: this runs on the event loop
    # each time the probe refreshes, so it must stay a handful of stats and
    # never touch a PATH entry that may sit on a stalled mount. The miss is
    # reported through the reason below instead.
    if platform_compat.trusted_system_bin_quiet("systemd-run") is None:
        return (False, "systemd-run not found in a trusted system directory")
    # A user session bus is required for `systemd-run --user`. The variable
    # alone proves nothing: a login shell sets it from $UID by formula, so it
    # stays set after logind removed the directory it names.
    if not os.environ.get("XDG_RUNTIME_DIR"):
        return (False, "no XDG_RUNTIME_DIR (no systemd user session)")
    # Pure cgroup v2 unified hierarchy.
    try:
        # Bytes: the kernel prints a group's path raw, and a line ends only at LF.
        with open("/proc/self/cgroup", "rb") as fh:
            # v2 is a single line beginning "0::".
            if not any(line.startswith(b"0::") for line in fh):
                return (False, "not a cgroup v2 unified hierarchy")
    except OSError as exc:
        return (False, f"cannot read /proc/self/cgroup: {exc}")
    # After the v2 check: this reason carries the linger remedy, which cannot
    # help a cgroup v1 host.
    bus_ok, bus_reason = _user_bus_reachable()
    if not bus_ok:
        return (False, bus_reason)
    # The pids + memory controllers must be delegated to our user manager, else
    # systemd-run --scope can set the knobs but the kernel won't enforce them.
    try:
        with open(_user_slice_controllers_path(), encoding="utf-8") as fh:
            controllers = set(fh.read().split())
        missing = {"pids", "memory"} - controllers
        if missing:
            return (False, f"controllers not delegated: {sorted(missing)}")
    except OSError as exc:
        return (False, f"cannot read delegated controllers: {exc}")
    return (True, "ok")


_CPU_DELEGATED: bool | None = None


def _cpu_controller_delegated() -> bool:
    """Return True when the ``cpu`` controller is delegated to our user manager.

    CPUWeight / CPUQuota on a ``systemd-run --user`` scope are only enforced
    when the cpu controller is delegated; emitting them without delegation is
    a silent no-op at best and a warning at worst, so callers gate the CPU
    properties on this check. Cached alongside the main probe, and dropped
    whenever :func:`_probe_cgroup_scope` recomputes, because the cgroup it
    reads belongs to the login session. Failure to read → False (skip CPU
    properties, keep pids/memory enforcement).
    """
    global _CPU_DELEGATED
    if _CPU_DELEGATED is None:
        try:
            with open(_user_slice_controllers_path(), encoding="utf-8") as fh:
                _CPU_DELEGATED = "cpu" in fh.read().split()
        except OSError:
            _CPU_DELEGATED = False
    return _CPU_DELEGATED


def _read_resource_limits() -> ResourceLimitsConfig | None:
    """Parse the ``resource_limits`` block once, or ``None`` when unavailable.

    The one config read behind a scope's limits: :func:`cgroup_scope_argv`
    calls it once per scope start and hands the result to
    :func:`_cgroup_limits_from_config` and :func:`_scope_memory_high_mb`, so a
    spawn reads ``config.json`` once. ``None`` (config unreadable) makes both
    fall back to their module defaults.
    """
    try:
        # circular import: sandbox is a low-level module imported by
        # config/security consumers — importing kiro_crew.config.loader at
        # module load would create an import cycle, so it stays function-level
        # (same pattern as resource_limit_preexec below).
        from kiro_crew.config.loader import ResourceLimitsConfig, _raw_config

        # One validated read for the whole block. ResourceLimitsConfig.from_raw
        # is the only place these keys are coerced, and it is what refuses a
        # fraction, a NaN/Infinity from json.loads, and a non-number before
        # ``int()`` can raise on them and abort the remaining fields.
        return ResourceLimitsConfig.from_raw(_raw_config().get("resource_limits"))
    except Exception:
        logger.debug("cgroup limits: config unavailable, using defaults")
        return None


def _cgroup_limits_from_config(
    rl: ResourceLimitsConfig | None = None,
) -> tuple[int, int, int, int]:
    """Return ``(max_processes, max_memory_mb, cpu_weight, max_cpu_percent)``
    for the cgroup scope.

    Reads the same ``resource_limits`` config block as apply_resource_limits;
    falls back to the module defaults. ``0`` (or junk) means "use default" for
    the cgroup ceiling — unlike the RLIMIT path, we never leave the cgroup DoS
    ceiling unset by default (that is the whole point of this control). The
    memory default is host-proportional (see :func:`_default_max_memory_mb`).

    ``max_cpu_percent`` is the OPT-IN hard CPU quota (``CPUQuota``): ``0``
    (the default) means "no quota property emitted at all" — hard CPU caps
    slow legitimate builds, so unlike the other ceilings this one is off
    unless an operator explicitly sets ``resource_limits.max_cpu_percent``.

    *rl* is an already-parsed block (:func:`_read_resource_limits`); without
    one this reads the config itself.
    """
    max_procs = _CGROUP_DEFAULT_MAX_PROCESSES
    max_mem_mb = _default_max_memory_mb()
    cpu_weight = _CGROUP_DEFAULT_CPU_WEIGHT
    max_cpu_percent = 0  # opt-in: 0 = emit no CPUQuota
    if rl is None:
        rl = _read_resource_limits()
    if rl is not None:
        # ``>= 1``, so 0 lands on the default with everything else out of domain:
        # TasksMax=0 / MemoryMax=0M are rejected by systemd and the scope would
        # never start, so this ceiling is never left unset. On the rlimit path
        # in security.apply_resource_limits 0 means "leave inherited" for its
        # own keys -- ResourceLimitsConfig carries both domains so neither side
        # can be tightened without seeing the other.
        if rl.max_processes is not None and rl.max_processes >= 1:
            max_procs = rl.max_processes
        if rl.max_memory_mb is not None and rl.max_memory_mb >= 1:
            max_mem_mb = rl.max_memory_mb
        # Range-checked at the parse site (1..10000), so any value that arrives
        # here is usable as-is.
        if rl.cpu_weight is not None:
            cpu_weight = rl.cpu_weight
        # Opt-in: 0 keeps the "emit no CPUQuota" default rather than capping.
        if rl.max_cpu_percent is not None and rl.max_cpu_percent > 0:
            max_cpu_percent = rl.max_cpu_percent
    return max_procs, max_mem_mb, cpu_weight, max_cpu_percent


def _background_cpu_weight(cpu_weight: int, rl: ResourceLimitsConfig | None) -> int:
    """The ``CPUWeight`` of a background agent scope: ``resource_limits.background_cpu_weight``,
    or :data:`_CGROUP_DEFAULT_BACKGROUND_CPU_WEIGHT` when unset; ``0`` is the off
    switch (the scope gets *cpu_weight*, as every scope did). Never above *cpu_weight*.
    Read only with the runtime fabric on (``background_scope_argv``)."""
    weight = _CGROUP_DEFAULT_BACKGROUND_CPU_WEIGHT
    if rl is not None and rl.background_cpu_weight is not None:
        weight = rl.background_cpu_weight
    return cpu_weight if weight <= 0 else min(weight, cpu_weight)


def _scope_memory_high_mb(max_mem_mb: int, rl: ResourceLimitsConfig | None) -> int | None:
    """Return the per-scope ``MemoryHigh`` in MB, or ``None`` to emit none.

    A percent (``resource_limits.scope_memory_high_pct``, default
    :data:`_CGROUP_DEFAULT_SCOPE_MEMORY_HIGH_PCT`) of *max_mem_mb*, the scope's
    own ``MemoryMax`` as resolved by :func:`_cgroup_limits_from_config`. ``0``
    is the off switch: no property, so the scope stays at ``memory.high=max``.
    Unset, *rl* ``None`` (config unreadable) or anything the parser refuses (outside 0..100, a fraction
    that truncates to 0, a bool, a string) uses the default. The result is
    floored at 1 MB -- ``MemoryHigh=0M`` would throttle the scope from its
    first page -- and never exceeds ``MemoryMax``.

    *rl* is the block :func:`cgroup_scope_argv` already parsed for this scope,
    so the percent costs no second config read. Kept apart from
    :func:`_cgroup_limits_from_config` so that function's four-value return,
    which several readers unpack, stays as it is.
    """
    from kiro_crew.edition_locks import limit_lifted

    if limit_lifted("host_memory") and (rl is None or rl.scope_memory_high_pct is None):
        # No automatic soft ceiling while memory limits are lifted (a stored
        # percentage is kept below): the scope's hard MemoryMax still stops a
        # runaway tree.
        return None
    pct = _CGROUP_DEFAULT_SCOPE_MEMORY_HIGH_PCT
    # Range-checked at the parse site (0..100), so a value that arrives here is
    # usable as-is.
    if rl is not None and rl.scope_memory_high_pct is not None:
        pct = rl.scope_memory_high_pct
    if pct <= 0:
        return None
    return min(max_mem_mb, max(1, max_mem_mb * pct // 100))
