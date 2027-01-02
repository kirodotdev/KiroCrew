"""Port reservation and listener attribution.

A backend's port is reserved BEFORE its child binds it, under ``_lock`` and gated on the
spawn still owning its STARTING placeholder, so concurrent boot spawns can never be
handed one number. Whether a listener on a port is OURS is answered by process
identity -- our spawn or a descendant of it, or for an adopted backend owner PIDs whose
start-time identities were captured inside a health-check consistency sandwich --
never by the port merely being open.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import weakref
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps.backend_runtime import _FACADE
from kiro_crew.apps.backend_runtime.pidfile import (
    _proc_start_time,
    _read_pidfile,
    _read_pidfile_for_update,
)
from kiro_crew.apps.backend_runtime.probe import _health_probe
from kiro_crew.apps.backend_runtime.tracking import (
    _in_motion,
    _lock,
    _processes,
    _spawn_publication_owner,
    _spawn_withdrawn,
)
from kiro_crew.apps.manager import get_app_manifest
from kiro_crew.platform_compat_ancestry import process_ancestry

logger = logging.getLogger(_FACADE)


_MIN_PORT = 9100
_MAX_PORT = 9200

# Spawn survival check: poll the freshly-spawned child over a short grace window to
# confirm it survived its initial bind (an immediate exit -> EADDRINUSE crash-loop must
# be caught, see _start_app_backend_body). The loop returns early on either outcome -
# the child exiting, or our own child owning the listener - so a healthy backend pays
# the full window only where ownership cannot be proven (no port to observe, or no
# port->PID tool on the host); see _survived_spawn. Exposed as module constants so the
# test harness can widen the window: under heavy pytest-xdist parallelism (-n auto, ~32
# workers) a sandboxed child can take longer than the default window just to reach its
# exit, which would otherwise make the immediate-exit detection test flaky.
_SPAWN_SURVIVAL_CHECKS = 8
_SPAWN_SURVIVAL_INTERVAL = 0.2
_PID_ANCESTRY_MAX_DEPTH = 8  # bound the parent walk when proving listener ownership
_PORT_PROBE_TIMEOUT = 0.15  # cheap loopback gate before the costly port->PID lookup


_allocated_ports: dict[str, int] = {}  # app_name -> port
# Every backend child this gateway spawned, Popen -> app name, from the spawn until
# the child exits. Weakly held, so this record keeps no stopped backend's ``Popen``
# (and its OS handle) alive. Guarded by ``_lock``. It answers only "which app's process
# is this" for a session-less internal call, so a backend still starting or being
# stopped keeps its app's scope; it admits nothing, and the owner-token mint never
# reads it (see ``spawned_backend_owner``).
_spawned_children: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
# POSIX: root pid -> (app name, the root's start id) for the same children, kept after
# the root exits for as long as its process group has members, so a worker that outlives
# the root is still its app's. Guarded by ``_lock``.
_spawned_sessions: dict[int, tuple[str, str | None]] = {}
# Windows: root ``Popen`` -> app name for the same children, kept after the root exits
# for as long as the Job of its cleanup tree has members. Strongly held: the ``Popen``
# holds the process handle, so while a record exists its pid cannot be reused and names
# no other tree in the cleanup registry. Guarded by ``_lock``.
_spawned_job_roots: dict[Any, str] = {}
# Held across a backend's spawn and its entry above, and by every lookup, so no
# lookup can run between a child starting and its attribution being recorded.
_spawn_attribution_lock = threading.Lock()


def _prune_exited_children_locked() -> None:
    """Drop children that have exited, releasing their handles. Caller holds ``_lock``."""
    for proc in [p for p in _spawned_children if p.poll() is not None]:
        del _spawned_children[proc]
    running = {proc.pid for proc in _spawned_children}
    for root in [r for r in _spawned_sessions if r not in running]:
        if not _exited_root_left_workers(root):
            del _spawned_sessions[root]
    for proc in [p for p in _spawned_job_roots if p.poll() is not None]:
        if _spawned_job_members(proc.pid) == []:
            del _spawned_job_roots[proc]


def _spawned_job_members(root: int) -> list[int] | None:
    """The live members of the Job kept for the Windows backend *root*.

    Empty when it keeps no Job (none was assigned, or its tree retired, which ends
    every member first). None when the Job is there but could not be read.
    """
    members = platform_compat.windows_tree_job_member_pids(root)
    if members is None and not platform_compat.windows_tree_keeps_job(root):
        return []
    return members


def _exited_root_left_workers(root: int) -> bool:
    """Whether the process group *root* led still has members after *root* exited.

    The kernel does not reuse a pid while a group carries it, so a live process with
    that pid means the group emptied and the pid is someone else's now.
    """
    return platform_compat.pgroup_exists(root) and not platform_compat.pid_exists(root)


def _leads_recorded_session(leader: int, start_id: str | None, running: dict[int, Any]) -> bool:
    """Whether the session *leader* names is still the recorded backend root's.

    A live leader must have the root's start id: another one is a later process that was
    given the pid. A leader with no readable start id is the root while its unreaped
    ``Popen`` holds the pid (*running*), or once it exited and left workers.
    """
    now = platform_compat.get_process_start_id(leader)
    if now is None or start_id is None:
        return leader in running or _exited_root_left_workers(leader)
    return now == start_id


def _attributed_spawn(app_name: str, start: Any) -> Any:
    """Run *start* (which spawns a backend child) and record the child for *app_name*.

    The child is recorded before any attribution lookup can run, so a call it makes
    while starting is already its app's. Exited children are pruned on each spawn,
    so a restart releases the handles of the backends it replaced.

    On Windows the child is also tied to this process's life first of all, so a gateway
    that is killed, or exits with stops unfinished, leaves none of it running. POSIX has
    the stop sweep and the next start's stale-reap.
    """
    # Deferred: a module-level name here would become a backend facade export.
    from kiro_crew.windows_lifetime_job import end_with_this_process

    with _spawn_attribution_lock:
        proc = start()
        end_with_this_process(proc)
        # Nothing has polled the child yet, so its pid is its own even if it exited.
        start_id = platform_compat.get_process_start_id(proc.pid) if proc.pid > 0 else None
        with _lock:
            _prune_exited_children_locked()
            _spawned_children[proc] = app_name
            if platform_compat.IS_POSIX and proc.pid > 0:
                _spawned_sessions[proc.pid] = (app_name, start_id)
            elif platform_compat.IS_WINDOWS and proc.pid > 0:
                _spawned_job_roots[proc] = app_name
    return proc


class PortUnavailableError(RuntimeError):
    """A backend has no port to start on: another app holds its fixed one, or none is free."""


def _find_free_port() -> int:
    """Find a free TCP port in the app range.

    A port nothing used lately comes first. On POSIX a port that only closed connections
    still hold (``TIME_WAIT``, up to a minute after its last server ended) comes next: a
    plain bind is refused there, but not one that asks for address reuse, as app servers
    do. Without it, two quick restarts with many apps leave none free. Windows never asks
    for it: a plain bind takes such a port there, and ``SO_REUSEADDR`` would also take
    one that a live server listens on.

    Callers that go on to SPAWN must use ``_reserve_free_port`` instead: this
    function only probes, so two concurrent callers can be handed the same port.

    Raises:
        PortUnavailableError: every port in the range is in use. Its text is for the person.
    """
    taken = set(_allocated_ports.values())
    ports = [port for port in range(_MIN_PORT, _MAX_PORT) if port not in taken]
    for reuse in (False, True):
        for port in ports:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    if reuse and platform_compat.IS_POSIX:
                        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.bind(("127.0.0.1", port))
            except OSError:
                continue
            # macOS lets a reusing bind in beside a server that listens on every address.
            if not (reuse and _port_is_listening(port)):
                return port
    raise PortUnavailableError(
        f"all {_MAX_PORT - _MIN_PORT} ports for app backends ({_MIN_PORT} to {_MAX_PORT - 1}) "
        "are in use. Turn off an app you do not use, then turn this one off and on again."
    )


def port_shortage(app_name: str) -> str | None:
    """Why *app_name*'s backend finds no free port now, for the person. None when it finds one.

    ``start_app_backend`` logs the shortage and returns None, as it does for an app with
    no backend, so whoever answers a person asks here for the reason.
    """
    manifest = get_app_manifest(app_name)
    if manifest is None or not manifest.backend.entryPoint or manifest.backend.port != "auto":
        return None
    try:
        with _lock:
            _find_free_port()
    except PortUnavailableError as exc:
        return str(exc)
    return None


def _survived_spawn(proc: Any, port: int | None = None) -> bool:
    """Return whether a just-spawned child survived its initial bind.

    Detects the failure this guards against — an immediate exit, e.g. EADDRINUSE
    from a port collision — while NOT paying the full grace window when the child
    is healthy. Sleeping the whole ~1.6s budget on the happy path would add that
    much pure boot latency per app, which under concurrent boot is the single
    largest startup cost.

    The early exit is driven by POSITIVE evidence: once OUR OWN child owns the
    listening socket on *port*, it has completed the very bind whose failure this
    function exists to catch, so waiting longer cannot change the answer.

    Two things are deliberately NOT accepted as success:

    * **Elapsed liveness alone** — a child that crashes a few polls in (slow
      sandboxed interpreter, loaded host) would be mis-reported as started.
    * **Someone else's listener** — "the port is open" is not the same claim as
      "our child bound it". With a fixed manifest port, another app (or any
      unrelated process) can already hold it, and our child is then the one about
      to die of EADDRINUSE; treating that as survival would report a doomed pid as
      started and route two apps at one backend.

    Ownership accepts our pid OR any descendant of it, because the sandbox
    launcher execs the real server as a child. When ownership cannot be
    established at all (no port to observe, or no port->PID tool on the host), it
    degrades to polling the full budget.

    The ownership probe shells out to lsof (~150ms), so it is gated behind a cheap
    loopback connect and is not run on every poll: the deadline below stays honest
    about wall-clock rather than adding the probe's cost to each interval, which
    would otherwise make the failure path take LONGER than that budget.

    A withdrawn spawn (``_spawn_withdrawn``) stops waiting at the next poll: its caller
    ends the child instead of publishing it, whatever the child is doing.
    """

    can_check_owner = port is not None and platform_compat.listening_pid_tool_available()
    deadline = time.monotonic() + _SPAWN_SURVIVAL_CHECKS * _SPAWN_SURVIVAL_INTERVAL
    while True:
        time.sleep(_SPAWN_SURVIVAL_INTERVAL)
        if proc.poll() is not None:
            return False
        if _spawn_withdrawn():
            return True
        if (
            can_check_owner
            # Cheap gate first: no listener at all means there is nothing to
            # attribute, so skip the expensive port->PID lookup entirely.
            and _port_is_listening(port)  # type: ignore[arg-type]
            and _spawn_owns_listener(port, proc.pid)  # type: ignore[arg-type]
        ):
            return True
        if time.monotonic() >= deadline:
            return proc.poll() is None


def _port_is_listening(port: int) -> bool:
    """Whether anything accepts TCP connections on *port* (loopback, cheap)."""

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=_PORT_PROBE_TIMEOUT):
            return True
    except OSError:
        return False


def _listening_pids(port: int) -> list[int]:
    """PIDs holding a LISTEN socket on *port* (best-effort, never raises)."""

    try:
        return platform_compat.find_listening_pids(port)
    except Exception:  # noqa: BLE001 — a probe failure must never fail a spawn
        return []


def _probe_adoption_health(port: int, health_path: str) -> bool:
    """Whether an already-running backend answers its health check."""

    return _health_probe(port, health_path, timeout=3).healthy


def _adoption_allowed() -> bool:
    """Whether a healthy listener on an app's port may be adopted or re-bound.

    ``agent.apps_never_adopt_backend_listener`` on means never: the gateway adopts or
    re-binds no listener it did not start in this run. Off keeps the default of adopting,
    and so does a config that fails to load, with one warning.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        return cfg.agent.apps_never_adopt_backend_listener is not True
    except Exception as exc:  # noqa: BLE001 - an unreadable setting keeps the default
        logger.warning(
            "Could not read apps_never_adopt_backend_listener (%s); adopting, as when the setting is off",
            exc,
        )
        return True


def _capture_adopted_owners(
    app_name: str, port: int, health_path: str
) -> tuple[list[int], dict[int, str]] | None:
    """Owner PIDs + start-time identities for the backend answering on loopback.

    The health probe and the owner lookup are separate observations, so the
    responder can exit between them and the lookup would attribute ownership to
    a bystander (e.g. a coexisting v6-only wildcard listener the probe never
    reached). Close that window with a consistency sandwich: capture owners and
    identities, then require the health check to STILL answer and the owner set
    to read back unchanged. Any drift means the observations do not describe one
    stable backend — refuse adoption; the next start simply re-probes.

    Returns ``None`` (with a logged reason) when no owner is attributable, an
    owner's start-time identity is unreadable (an owner that cannot be
    positively named later cannot be stopped — refuse rather than adopt a
    backend the gateway could never revoke), or the sandwich detects drift.
    """
    owners: list[int] = platform_compat.loopback_owner_pids(
        platform_compat.find_port_listeners(port)
    )
    if not owners:
        logger.warning(
            "App %s: cannot record owning PIDs on 127.0.0.1:%d "
            "(port->PID tool unavailable?) — skipping adoption",
            app_name,
            port,
        )
        return None
    start_times: dict[int, str] = {}
    for pid in owners:
        st = _proc_start_time(pid)
        if st is not None:
            start_times[pid] = st
    if set(start_times) != set(owners):
        # An owner with no readable identity could never be signalled later —
        # stop and uninstall would skip it, leaving a third-party backend
        # running after its trust was revoked. Adoption is only offered when
        # every owner can be positively named, so refusal here fails closed:
        # the gateway declines to manage what it could not later stop.
        logger.warning(
            "App %s: start-time identity unreadable for owner PID(s) %s on "
            "port %d — refusing adoption (an owner that cannot be identified "
            "cannot be stopped later)",
            app_name,
            sorted(set(owners) - set(start_times)),
            port,
        )
        return None
    if not _probe_adoption_health(port, health_path):
        logger.warning(
            "App %s: backend on port %d stopped answering its health check "
            "while ownership was being recorded — skipping adoption",
            app_name,
            port,
        )
        return None
    owners_recheck = platform_compat.loopback_owner_pids(platform_compat.find_port_listeners(port))
    if set(owners_recheck) != set(owners):
        logger.warning(
            "App %s: port %d owners changed while ownership was being recorded "
            "(%s -> %s) — skipping adoption",
            app_name,
            port,
            owners,
            owners_recheck,
        )
        return None
    return owners, start_times


def _pid_is_self_or_descendant_of(pid: int, ancestor: int) -> bool:
    """Whether *pid* is *ancestor* or is descended from it (bounded walk)."""

    if pid == ancestor:
        return True
    current = pid
    for _ in range(_PID_ANCESTRY_MAX_DEPTH):
        try:
            parent = platform_compat.get_ppid(current)
        except Exception:  # noqa: BLE001
            return False
        if parent <= 0:
            return False
        if parent == ancestor:
            return True
        current = parent
    return False


def _spawn_owns_listener(port: int, spawn_pid: int) -> bool:
    """Whether the listener on *port* is our spawn (or one of its descendants)."""

    return any(_pid_is_self_or_descendant_of(pid, spawn_pid) for pid in _listening_pids(port))


class _SpawnOwnershipLost(RuntimeError):
    """The spawn does not own the placeholder that authorizes reservation."""


def _reserve_free_port(app_name: str) -> int:
    """Atomically pick a free port and record it against *app_name*.

    Boot starts app backends CONCURRENTLY, so selection and reservation must be
    one critical section. Probing without reserving lets two apps be handed the
    same port — both children then bind it and the loser dies with EADDRINUSE,
    which is the crash-loop the post-spawn survival check exists to catch. The
    reservation is overwritten with the real port on success and cleared on
    failure by the existing spawn bookkeeping.

    When the current spawn has an owner, its placeholder identity is checked in
    the same critical section as the reservation. A retired spawn therefore cannot
    claim a port after a later start has replaced its placeholder.
    """
    _spawn_owner = _spawn_publication_owner.get()
    with _lock:
        if _spawn_owner is not None and _processes.get(app_name) is not _spawn_owner:
            raise _SpawnOwnershipLost(app_name)
        port = _find_free_port()
        # Reservation ownership follows the process-table slot: a runtime writer must
        # own `_processes[app_name]`. Boot pre-claims run before placeholders exist;
        # the first owning spawn's identity-gated failure cleanup releases that claim.
        _allocated_ports[app_name] = port
    return port


def _claim_port(app_name: str, port: int) -> None:
    """Reserve a FIXED manifest port, refusing one another app already holds.

    ``_find_free_port`` skips ports already in ``_allocated_ports``, but
    without this up-front claim a fixed-port app's port would be recorded only
    AFTER spawning. During concurrent
    boot an auto-port app selecting inside that window could be handed the same
    number, so one of the two children would die of EADDRINUSE and its backend
    would stay unavailable. Claiming the fixed port up front closes that window.

    The claim must also FAIL when the port is already reserved: fixed ports are
    required to sit inside the auto range, so the reverse race is real (the auto
    app gets there first). Recording it anyway would map two apps to one port and
    reintroduce exactly the EADDRINUSE crash this is meant to prevent. Re-claiming
    the SAME app's own port is idempotent, so a retry/restart is never refused.

    Raises:
        PortUnavailableError: another app already holds *port*.
    """
    _spawn_owner = _spawn_publication_owner.get()
    with _lock:
        if _spawn_owner is not None and _processes.get(app_name) is not _spawn_owner:
            raise _SpawnOwnershipLost(app_name)
        holder = next(
            (name for name, taken in _allocated_ports.items() if taken == port),
            None,
        )
        if holder is not None and holder != app_name:
            raise PortUnavailableError(
                f"app {app_name} declares fixed port {port}, already reserved by {holder}"
            )
        # Reservation ownership follows the process-table slot: a runtime writer must
        # own `_processes[app_name]`. Boot pre-claims run before placeholders exist;
        # the first owning spawn's identity-gated failure cleanup releases that claim.
        _allocated_ports[app_name] = port


def release_unused_claim(app_name: str) -> None:
    """Give back the port reserved for *app_name* before its start, which brought up no
    backend: another app that declares the same one may take it."""
    with _lock:
        if app_name not in _processes:
            _allocated_ports.pop(app_name, None)


def spawned_backend_owner(pid: int) -> str | None:
    """The name of the app whose backend THIS gateway spawned owns *pid*, or None.

    Owning means *pid* is the spawned root or descends from it, because
    ``wrap_argv`` places a sandbox launcher between us and the real server —
    the same ownership shape :func:`_spawn_owns_listener` reads off a listener.

    Only a record holding a LIVE ``Popen`` answers, and that is the whole
    security value: an unreaped child's pid cannot be recycled by the kernel, so
    a root that answers here is a process this gateway started and still owns.
    ``poll() is None`` is what carries that, not ``proc is not None`` on its own —
    once a child exits and is reaped its pid is free for anyone. An ADOPTED
    backend belongs to another supervisor and carries no handle at all (see
    :func:`spawned_backend_names`), so it is refused rather than trusted on a pid
    this gateway cannot vouch for.

    The answer is the registry key the backend was started under, which is the
    app identity every other registry read uses; the owner-token mint stamps it
    into its audit record so a token minted by an app is attributed to that app
    rather than to an anonymous local process.

    The ancestry walk runs OUTSIDE ``_lock``: it reads ``/proc`` per candidate,
    and the snapshot taken under the lock is all the registry state it needs.
    """
    with _lock:
        roots = [
            (name, ap.pid)
            for name, ap in _processes.items()
            if ap.proc is not None and ap.pid > 0 and ap.proc.poll() is None
        ]
    for name, root in roots:
        if _pid_is_self_or_descendant_of(pid, root):
            return str(name)
    return None


def spawned_child_app(pid: int) -> str | None:
    """The app whose backend child, spawned by this gateway, owns *pid*.

    Wider than :func:`spawned_backend_owner`: it also answers for a child that is
    still starting or is being stopped, so it never mints an owner token. A call it
    attributes is admitted only inside that app's scope. An unreaped child's pid
    cannot be recycled, so a live entry is a process this gateway started.

    Matched by the whole chain of *pid*'s parents (:func:`process_ancestry`), however
    long: one of them is the backend's root or, on POSIX, *pid* or one of them is still in
    the OS session that root led, also after the root itself exited. On Windows also by
    the Job the backend's cleanup tree keeps.

    Two limits of naming a process by its parents, where this answers None:

    * a detached worker: neither its chain of parents nor the session of any process in
      that chain leads to a backend. On POSIX the backend's session also stops counting
      once the root exited and left its process group empty. On Windows the worker broke
      away from the Job, or its backend was given none, and then lost a parent (or the
      clock was set back between its start and its parent's);
    * on a Linux host whose ``/proc`` is mounted with ``hidepid=``, a worker below a
      process that runs as another user, or below a hidden one whose session leader
      does: the readable part of the chain ends there.

    Raises ``OSError`` when nothing matched and that proves nothing: a backend's Job or
    one of *pid*'s parents could not be read, or a backend exited during the lookup.
    *pid* may then be a backend's, so the caller must not take it for a process of no app.
    """
    with _spawn_attribution_lock, _lock:
        _prune_exited_children_locked()
        roots = {proc.pid: (proc, name) for proc, name in _spawned_children.items()}
        sessions = dict(_spawned_sessions)
        # Holds each ``Popen``, so its pid stays its own for the reads below.
        job_roots = list(_spawned_job_roots.items())

    def session_app(process: int) -> str | None:
        leader = os.getsid(process) if sessions else 0
        name, start_id = sessions.get(leader, ("", None))
        return name if name and _leads_recorded_session(leader, start_id, roots) else None

    try:
        name = session_app(pid)
    except (OSError, OverflowError):
        name = None  # Exited, or not readable: the ancestry below still answers.
    if name:
        return name
    unread: list[int] = []
    for proc, name in job_roots:
        members = _spawned_job_members(proc.pid)
        if members is None:
            unread.append(proc.pid)
        elif pid in members:
            return name
    if pid in roots:
        return roots[pid][1]
    if roots or sessions:
        # A parent that exits in between has no session to read: that raises here too.
        chain = process_ancestry(pid)
        found = (roots[p][1] if p in roots else session_app(p) for p in chain)
        above = next((app for app in found if app), None)
        # Still the same chain after its sessions are read, so none of them was read from
        # a later process that took an exited parent's pid.
        if process_ancestry(pid) != chain:
            raise OSError(f"the parents of process {pid} changed while it was looked up")
        # A backend that exits hands its workers to another parent, and its pid back.
        if any(proc.poll() is not None for proc, _name in roots.values()):
            raise OSError(f"an app backend exited while process {pid} was looked up")
        if above is not None:
            return above
    if unread:
        raise OSError(f"Job members unreadable for app backend root pid(s) {unread}")
    return None


# Displaced or stopping owners: (app, pid) -> recorded identity. Guarded by ``_lock``.
_retiring_adopted: dict[tuple[str, int], str] = {}


# The in-process start id read when an adopted owner last matched its record:
# ``pid -> (recorded identity, start id)``.
_verified_adopted: dict[int, tuple[str, str]] = {}


def _adopted_owner_live(pid: int, recorded: str) -> bool | None:
    """Whether *pid* is still the process adopted with *recorded*, or None if unreadable.

    Asked on every matched call, and reading *recorded*'s form spawns ``ps`` on macOS, so
    it is read once and the in-process start id answers after that.
    """
    now = platform_compat.get_process_start_id(pid)
    if now is None and not platform_compat.pid_exists(pid):
        return False
    if now is not None and _verified_adopted.get(pid) == (recorded, now):
        return True
    observed = _proc_start_time(pid)
    if observed is None:
        return None
    if observed != recorded:
        return False
    if now is not None:
        _verified_adopted[pid] = (recorded, now)
    return True


def _retire_adopted_locked(
    app_name: str, ap: Any, *, replacement: dict[int, str] | None = None
) -> None:
    """Keep naming owners displaced by a stop or rebind. Caller holds ``_lock``."""
    if ap is not None and ap.proc is None:
        for pid in ap.adopted_pids:
            if start := ap.adopted_start_times.get(pid):
                if replacement is None or replacement.get(pid) != start:
                    _retiring_adopted[app_name, pid] = start


def _adopted_records_locked() -> list[tuple[str, int, str | None]]:
    """``(app, pid, start identity)`` for every adopted owner, a stopping one included.
    Caller holds ``_lock``."""
    for key, start in list(_retiring_adopted.items()):
        if _adopted_owner_live(key[1], start) is False:
            del _retiring_adopted[key]
    records = [(name, pid, start) for (name, pid), start in _retiring_adopted.items()] + [
        (name, pid, ap.adopted_start_times.get(pid))
        for name, ap in _processes.items()
        for pid in ap.adopted_pids
    ]
    for pid in _verified_adopted.keys() - {pid for _name, pid, _start in records}:
        del _verified_adopted[pid]
    return records


def backends_may_be_running() -> bool:
    """Whether any backend, spawned or adopted, may be running. Takes no lock.

    It never answers False while one runs, so a caller may skip a process lookup on False.
    A record of an exited child answers True until the next lookup prunes it.
    """
    return bool(
        _spawn_attribution_lock.locked()
        or _spawned_children
        or _spawned_sessions
        or _spawned_job_roots
        or _retiring_adopted
        or any(ap.adopted_pids for ap in list(_processes.values()))
    )


def backend_process_candidates() -> frozenset[int] | None:
    """Linux: every process that could be matched to a backend, so only theirs need reading.

    The recorded roots and session leaders, the adopted owners, and everything below them
    or in their sessions. None where the processes cannot be listed: look at all of them.
    """
    with _spawn_attribution_lock, _lock:
        _prune_exited_children_locked()
        frontier = [proc.pid for proc in _spawned_children] + list(_spawned_sessions)
        # An owner that exited on its own stays recorded for its health watch.
        frontier += [
            pid
            for _name, pid, start in _adopted_records_locked()
            if start and _adopted_owner_live(pid, start)
        ]
    # A Windows Job can hold workers with no root left in the frontier.
    if not frontier and not _spawned_job_roots:
        return frozenset()
    children = platform_compat.proc_child_map(session_members=True, below=frontier)
    if children is None:
        return None
    found = set(frontier)
    while frontier:
        new = set(children.get(frontier.pop(), ())) - found
        found |= new
        frontier += new
    return frozenset(found)


# Not an app name. Paired with a matched app, it makes an incomplete lookup ambiguous.
_INCONCLUSIVE_OWNER = "<inconclusive>"


def adopted_backend_apps(pid: int) -> set[str]:
    """Matched adopted apps, with an ambiguity marker if the walk was inconclusive."""
    with _lock:
        records = _adopted_records_locked()
    by_owner: dict[tuple[int, str], set[str]] = {}
    for name, root, start in records:
        if start:
            by_owner.setdefault((root, start), set()).add(name)
    roots = {
        root: (start, names)
        for (root, start), names in by_owner.items()
        if _adopted_owner_live(root, start)
    }
    if not roots:
        return set()

    apps: set[str] = set()

    def match(root: int) -> None:
        if root in roots:
            start, names = roots[root]
            if _adopted_owner_live(root, start):
                apps.update(names)
                del roots[root]  # Other processes can share this session leader.

    def match_process(process: int) -> None:
        match(process)
        if platform_compat.IS_POSIX:
            match(os.getsid(process))

    try:
        match_process(pid)
        chain = process_ancestry(pid)
        for process in chain:
            if process == os.getpid():
                break
            if process != pid:
                match_process(process)
        if process_ancestry(pid) != chain:
            raise OSError(f"the parents of process {pid} changed while it was looked up")
    except OSError:
        if not apps:
            raise
        apps.add(_INCONCLUSIVE_OWNER)
    return apps


def backend_process_apps(pid: int) -> set[str]:
    """App claims for this process. An inconclusive lookup is not a negative match."""
    try:
        spawned = spawned_child_app(pid)
    except OSError:
        if adopted := adopted_backend_apps(pid):
            return adopted | {_INCONCLUSIVE_OWNER}
        raise
    try:
        adopted = adopted_backend_apps(pid)
    except OSError:
        if spawned:
            return {spawned, _INCONCLUSIVE_OWNER}
        raise
    if spawned:
        adopted.add(spawned)
    return adopted


def spawned_backend_owns_pid(pid: int) -> bool:
    """Whether a backend THIS gateway spawned owns *pid*.

    The boolean form of :func:`spawned_backend_owner`, for callers that need the
    verdict and not the identity.
    """
    return spawned_backend_owner(pid) is not None


def known_backend_owner(pid: int) -> str | None:
    """The name of the app whose backend *pid* is or descends from, or None.

    Wider than :func:`spawned_child_app`, for a caller that must refuse every app: it also
    names one this gateway adopted, and one an earlier gateway started that is still in the
    pidfile. A recorded pid counts unless its start time shows it is another process now.
    Raises ``OSError`` when it cannot tell: as :func:`spawned_child_app` does, when the
    pidfile or a row of it cannot be read, or while a backend is being stopped.
    """
    with _lock:
        if _in_motion:
            raise OSError("an app backend is being stopped")
        roots = [
            (name, root, ap.adopted_start_times.get(root))
            for name, ap in _processes.items()
            for root in ap.adopted_pids
        ]
    rows = _read_pidfile_for_update()
    if rows is None:
        raise OSError("the app-backend pidfile cannot be read")
    if not all(isinstance(row, dict) and isinstance(row.get("pid"), int) for row in rows.values()):
        raise OSError("a row of the app-backend pidfile names no process")
    if app := spawned_child_app(pid):
        return app
    roots += [(name, row["pid"], row.get("start_time")) for name, row in rows.items()]
    over = set(process_ancestry(pid))
    if platform_compat.IS_POSIX:
        # A backend leads the session of what it starts, also once it has exited.
        over.add(os.getsid(pid))
    for name, root, recorded in roots:
        if root in over:
            live = _proc_start_time(root)
            if live is None or recorded in (None, live):
                return str(name)
    return None


def recorded_backend_port(app_name: str) -> int | None:
    """The port THIS GATEWAY recorded for *app_name*'s backend, or None.

    Gateway-owned provenance, in preference order: the live tracking entry, then
    the pidfile written at spawn/adoption. Neither is reachable by the app — the
    pidfile lives under ``KIROCREW_HOME``, not in the app directory — which is
    what makes this usable as evidence when the app's own manifest is not.

    Must be read BEFORE :func:`stop_app_backend`, which drops both records.
    """
    with _lock:
        ap = _processes.get(app_name)
        if ap and ap.port:
            return int(ap.port)
    entry = _read_pidfile().get(app_name)
    if isinstance(entry, dict):
        port = entry.get("port")
        if isinstance(port, int) and _MIN_PORT <= port <= _MAX_PORT:
            return port
    return None


def unstopped_backend_port(app_name: str, *, port_hint: int | None = None) -> int | None:
    """The port *app_name*'s backend is still listening on after a stop, else None.

    Answers the one question :func:`stop_app_backend`'s boolean cannot: it returns
    ``False`` both for "there was nothing to stop" (never started, already dead,
    crashed) and for "something is running that I did not stop" (never adopted at
    boot, or adopted with no usable PIDs) — and ``True`` only means the process it
    was TRACKING is gone, which says nothing about a detached worker the app
    spawned for itself. Those need opposite handling, so the caller observes the
    port instead of reading a flag.

    ``port_hint`` is the gateway-recorded port from :func:`recorded_backend_port`,
    captured before the stop. It is preferred over the manifest because the
    manifest is ``app.json`` INSIDE the app directory — writable by any app trusted
    to run code, so an app could otherwise relabel its port (or claim ``auto``) to
    hide from this probe. The hint also covers ``port: auto`` backends, whose real
    port only the gateway ever knew.

    The manifest is the fallback for the case the hint cannot cover: a fixed-port
    backend this gateway never tracked at all (adoption skipped at boot), where the
    declared port is the only lead available. Only ``backend.entryPoint`` apps are
    considered there — an app whose backend is a loopback ``mcpServers`` URL is a
    process the gateway never spawned and does not own, so a listener on it is not
    an unstopped child. ``None`` means "nothing observed", not "definitely stopped".
    """
    if port_hint is not None:
        return port_hint if _port_is_listening(port_hint) else None
    try:
        manifest = get_app_manifest(app_name)
        if manifest is None or not manifest.backend.entryPoint:
            return None
        port_str = str(manifest.backend.port)
        if not port_str or port_str == "auto":
            return None
        port = int(port_str)
    except (AttributeError, TypeError, ValueError):
        return None
    if not (_MIN_PORT <= port <= _MAX_PORT):
        return None
    return port if _port_is_listening(port) else None
