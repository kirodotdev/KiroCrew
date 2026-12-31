"""Memory routing adapters over canonical execution records.

Transport authentication and owner permissions remain independent of memory.
Member memory is routed by a captured record, not process ancestry or proof tokens.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
import weakref
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.config.paths import config_dir
from kiro_crew.execution_context import (
    bind_session_execution,
    execution_for_store,
    read_session_execution,
)
from kiro_crew.session_token_sig import verify_session_token

logger = logging.getLogger(__name__)

# Legacy per-pid member-memory binding records:
# ``<crew home>/member-memory-bindings/pids/<pid>.json`` and
# ``<pid>.namespace.json``. A removed routing path wrote one per agent process
# and deleted none, and no sweep ever collected them, so they accumulate for the
# install's life -- measured on an operator host at 165,975 files spanning nine
# days and 24 MB of directory inode, of which 165,816 named no live process.
# Nothing in this version writes the directory; this is the collector it never
# had.
_LEGACY_PID_BINDING_DIR = ("member-memory-bindings", "pids")
_LEGACY_PID_BINDING_NAME_RE = re.compile(r"^(\d+)\.(?:json|namespace\.json)\Z")
# A record is only ever removed when it is BOTH older than this AND names no
# live process. Age alone would race a just-written record; a dead pid alone
# would delete a record whose pid number has been recycled away from the process
# that owns it while that owner is still running under a re-read. Requiring both
# is what makes the prune safe against pid reuse in either direction.
_LEGACY_PID_BINDING_MIN_AGE_SECS = 24 * 3600.0
# Per-pass deletion budget. The first pass on a host that has accumulated for
# weeks would otherwise be a six-figure unlink run inside one maintenance-pool
# task; the sweep repeats on a bounded cadence, so a backlog drains over several
# passes instead of monopolising one.
_LEGACY_PID_BINDING_PRUNE_BUDGET = 2000


def prune_legacy_member_pid_bindings(
    *,
    budget: int = _LEGACY_PID_BINDING_PRUNE_BUDGET,
    min_age_secs: float = _LEGACY_PID_BINDING_MIN_AGE_SECS,
) -> int:
    """Delete aged per-pid binding records whose pid names no live process.

    Blocking filesystem work: callers on an event loop MUST offload it (the
    periodic sweep runs it on the maintenance executor). Returns the number of
    records removed; 0 when the directory is absent, which is the normal state on
    an install that never ran the path that wrote it.
    """
    root = config_dir().joinpath(*_LEGACY_PID_BINDING_DIR)
    cutoff = time.time() - max(0.0, float(min_age_secs))
    removed = 0
    try:
        scan = os.scandir(root)
    except (OSError, ValueError):
        return 0
    with scan:
        for entry in scan:
            if removed >= max(0, int(budget)):
                break
            match = _LEGACY_PID_BINDING_NAME_RE.fullmatch(entry.name)
            if match is None:
                # An unrecognised name is left alone: this sweep owns exactly the
                # record shape it can attribute to a pid, and a directory the
                # operator or a later version put something else in is not its
                # to empty.
                continue
            try:
                # follow_symlinks=False on BOTH the stat and the unlink scope:
                # the directory is agent-writable, so a planted link must not
                # redirect either the age reading or the deletion.
                if entry.is_symlink() or entry.stat(follow_symlinks=False).st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            try:
                pid = int(match.group(1))
            except ValueError:
                continue
            if platform_compat.pid_exists(pid):
                continue
            try:
                os.unlink(entry.path)
            except OSError:
                continue
            removed += 1
    if removed:
        logger.info(
            "Pruned %d stale per-pid member-memory binding record(s) from %s",
            removed,
            root,
        )
    return removed


def read_private_session_store(session_key: str) -> str | None:
    execution = read_session_execution(session_key)
    return (
        execution.store.store_id
        if execution is not None and execution.member_id is not None
        else None
    )


def bind_private_session_store(session_key: str, memory_store: str) -> None:
    current = read_session_execution(session_key)
    if current is not None:
        if current.store.store_id != memory_store or current.member_id is None:
            raise ValueError("The session already has another memory binding")
        return
    # Establishing, so it vouches. The store arrives as this function's ARGUMENT from
    # trusted gateway code -- never read back from the session's own record -- and the
    # early return above refuses to rebind a session that already has a record, so it
    # cannot re-point an existing session at a peer's store. Without the
    # vouch the session is published but unvouched, and its own-store dispatch is then
    # refused with "cannot verify delegation within the caller's memory assignment".
    bind_session_execution(session_key, execution_for_store(memory_store), vouch=True)


def private_memory_store_for_session(session_key: str | None) -> str:
    if not session_key:
        return ""
    execution = read_session_execution(session_key)
    return (
        execution.store.store_id
        if execution is not None and execution.member_id is not None
        else ""
    )


def protected_member_session_for_pid(peer_pid: int, *, home: Any | None = None) -> str | None:
    """Return an optional host-provided process identity for MCP fallback.

    Memory V2 authorizes database access through canonical execution records;
    PID ancestry, namespaces, and proof records provide no store authority.  The
    ordinary MCP identity resolver calls this
    narrow hook so host integrations can provide a process identity without
    coupling that resolver to memory routing.  The default implementation has
    no member-memory authority and therefore returns no identity.

    Host overrides must return ``None`` when a binding is missing *or*
    unreadable (for example a Seatbelt deny). Return ``""`` only for an
    explicit invalid/revoked record — callers treat a blank string as a hard
    refusal that must not fall through to ``KIROCREW_SESSION_KEY``.
    """
    del peer_pid, home
    return None


def session_key_is_attested(request: Any, key: str) -> bool:
    """Whether the transport attests the caller-declared *key*.

    ``X-Internal-Secret`` proves only that a request came through the local
    gateway, so a bare ``X-Session-Key`` is the caller's own word: any
    same-machine process holding that secret can read another session's key off
    a transcript and name it here.  Two positive channels answer for the two
    ways a client resolves its OWN key, and either one binds this request to the
    session that owns it:

    * the Unix-socket kernel peer attestation ``token_auth`` sets once the
      peer's process ancestry resolves to the declared key;
    * the signed per-session token the MCP launcher publishes into each server's
      environment, which verifies back to that same key.

    Every caller is an authorization decision over a caller-supplied session
    name, so they share one answer rather than one copy each.  Blocking file I/O
    on the token branch; callers on an event loop must offload it.
    """
    if request.get("peer_verified") is True:
        return True
    token = request.headers.get("X-Session-Token", "")
    if not isinstance(token, str) or not token:
        return False
    return verify_session_token(token) == key


def memory_request_identity(request: Any) -> tuple[str | None, bool]:
    """Authenticate the session used by an internal cron-memory request.

    The declared key is accepted only with a transport attestation behind it
    (:func:`session_key_is_attested`), and the canonical execution record is
    still read before the key is returned.  This is ordinary transport
    identity, not a member-memory confidentiality mechanism.
    """
    if request.get("internal_auth") is not True:
        return None, False
    key = request.headers.get("X-Session-Key", "")
    if not isinstance(key, str):
        return None, False
    if not key:
        return None, False
    if not session_key_is_attested(request, key):
        return None, False
    try:
        read_session_execution(key)
    except (OSError, ValueError):
        return None, False
    return key, True


def require_member_memory_creation(member: str) -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
    from kiro_crew.memory_stores import UnknownMemoryStore

    cfg = KiroCrewConfig.load()
    if cfg.degraded_sections & {"memory", DEGRADED_WHOLE_CONFIG}:
        raise UnknownMemoryStore("Memory configuration is unreadable")


def require_memory_consolidation_session_key(session_key: str, expected_store: str) -> None:
    if not session_key.startswith(f"memory-consolidation:{expected_store}:"):
        raise ValueError("Consolidation session does not match the store")


@dataclass(frozen=True)
class LocalOwnerProvenance:
    """Positive host provenance of a caller admitted to the local owner-token mint.

    ``app`` names the app whose gateway-spawned backend owns the calling process,
    read from the backend registry; it is ``None`` for an ordinary host process
    the registry does not know. The mint stamps it into its audit record, so an
    owner token minted by an app is attributed to that app. It is NOT a token
    claim: an ``app``-scoped token is refused by the owner-dashboard check, so
    carrying it in the token would withdraw the capability this admission grants.

    ``basis`` names the leg that admitted the caller, from a fixed vocabulary
    (:func:`_host_process_basis`, or ``spawned-app``), so the mint's success row
    tells an operator's mint from one no host check verified. It is recorded,
    never minted into a token.
    """

    app: str | None = None
    basis: str = ""


def local_owner_bootstrap_provenance(request: Any) -> LocalOwnerProvenance | None:
    """Positive host provenance of the caller, or ``None`` when it is refused.

    Admission is unchanged from the boolean gate: a kernel-identified peer with
    a readable process incarnation that is either an ordinary host process or a
    live backend this gateway spawned. The backend registry is consulted first
    so that a spawned backend is attributed by name even where it also passes as
    a host process (an unsandboxed backend shares the gateway's namespaces); the
    order changes what is RECORDED, never what is admitted.
    """
    try:
        pid = _request_peer_pid(request)
        if not isinstance(pid, int):
            return None
        start_id = platform_compat.get_process_start_id(pid)
        if not start_id:
            return None
        try:
            app = _gateway_spawned_app_backend(pid)
        except Exception:
            # A registry that cannot answer names no app; the host leg below still
            # decides admission exactly as it does for a caller no backend owns.
            app = None
        if app:
            found = LocalOwnerProvenance(app=str(app), basis="spawned-app")
        elif _verified_host_process(pid):
            found = LocalOwnerProvenance(basis=_host_process_basis())
        else:
            return None
        # Asked again last, so the answer is about the caller and not a later owner of its pid.
        if (
            _request_peer_pid(request) != pid
            or platform_compat.get_process_start_id(pid) != start_id
        ):
            return None
        return found
    except Exception:
        return None


def _host_process_basis() -> str:
    """The audit name of the host-process leg :func:`_verified_host_process` ran."""
    return {
        "linux": "linux-namespace-match",
        "darwin": "darwin-unsandboxed",
        "win32": "win32-outside-agents",
    }.get(sys.platform, "unknown")


def local_owner_bootstrap_allowed(request: Any) -> bool:
    """Require positive host provenance regardless of installed memory stores."""
    return local_owner_bootstrap_provenance(request) is not None


def called_by_the_owners_own_process(request: Any) -> bool:
    """Whether the caller is one the local owner-token mint admits and no App's backend,
    one this gateway adopted or finds in its pidfile included. What cannot be told is no."""
    process = local_owner_bootstrap_provenance(request)
    if process is None or process.app:
        return False
    try:
        from kiro_crew.apps.backend import known_backend_owner

        pid = _request_peer_pid(request)
        return pid is not None and known_backend_owner(pid) is None
    except Exception:
        return False


def _verified_host_process(pid: int) -> bool:
    """Require an ordinary host process for the local owner-token bootstrap."""
    if sys.platform == "linux":
        match = platform_compat.process_namespaces_match(pid, os.getpid())
        if match is None:
            match = platform_compat.process_mount_namespaces_match_without_user_namespaces(
                pid, os.getpid()
            )
        return match is True
    if sys.platform == "darwin":
        return platform_compat.process_is_sandboxed(pid) is False
    if sys.platform == "win32":
        return _windows_host_process(pid)
    return False


def _windows_host_process(pid: int) -> bool:
    """Whether the Windows peer *pid* is outside every agent this gateway runs.

    Windows has no OS sandbox to ask, so the check uses what the gateway itself
    holds. The peer must be neither a member of the agent job
    (``windows_agent_job``) nor a live agent runtime this gateway started or
    one of its descendants. Agent runtimes, script cron children, Task Runner
    test commands and script hooks join the agent job before they run, and
    every process they start joins it too. The owner's terminal, CLI and
    desktop app do not, and neither do the gateway's own helpers (an ssh
    ProxyCommand that mints for a managed environment runs under ssh, which the
    gateway starts directly). Gateway-spawned app backends never reach here:
    the backend registry admits them first.

    Nothing here opens the peer. Membership comes from the job's own process
    list, and the tree walk reads the process table and creation times, the
    same read :func:`local_owner_bootstrap_provenance` already makes of every
    caller on every platform. So an elevated owner terminal is answered like
    any other. The peer's user is not checked here: the local secret file
    under the owner's profile keeps other users out.

    The agent runtimes are every root this gateway recorded at spawn
    (``session_pid_tracking.live_agent_roots``: per-session clients and shared
    runtimes both record there), the pids it shields from its orphan sweep, and
    its live script cron children (:func:`_windows_agent_roots`). All are held
    in this process's memory, so an agent cannot edit them. Each root's process
    tree is walked down through one process-table snapshot
    (:func:`_windows_inside_agent_tree`). Every unreadable answer refuses: the
    job's member list, the table, the peer's creation time, or the creation
    time of a process in an agent's tree.

    shortcut: this is membership and ancestry, not confinement, so it refuses
    the ordinary paths and not a deliberate same-user agent. A process an agent
    asks another Windows service to start (WMI, the Task Scheduler), one it
    starts under a nominated out-of-job parent
    (``PROC_THREAD_ATTRIBUTE_PARENT_PROCESS``), and an agent process that
    outlived the gateway before this one are in neither. Upgrade when Windows
    agents run confined (a restricted token or AppContainer).
    """
    from kiro_crew import windows_agent_job

    own_pid = os.getpid()
    if pid == own_pid:
        return True

    # Membership survives a parent that exits first; an unreadable answer refuses.
    if windows_agent_job.contains(pid) is not False:
        return False
    roots = _windows_agent_roots()
    roots.pop(own_pid, None)
    if pid in roots:
        return False
    return not _windows_inside_agent_tree(pid, roots)


def _windows_inside_agent_tree(pid: int, roots: dict[int, str | None]) -> bool:
    """Whether *pid* is in the process tree of one of *roots*, from one snapshot.

    Walks down from each root. Toolhelp records a parent as a bare pid that
    Windows keeps after the parent exits, so an edge is dropped only when the
    child provably predates the parent (:func:`_created_before`): the orphan of
    a number a younger process recycled is left out. An equal creation time, or
    one that cannot be read, keeps the process in, with everything under it,
    because nothing proves it is outside. A root whose creation time differs from the one
    recorded for it (``None`` matches any) is not that agent. True when the
    peer's own creation time cannot be read, so the caller refuses.
    """
    if not platform_compat.get_process_start_id(pid):
        return True
    parents = platform_compat._windows_process_parent_map()
    children_of: dict[int, list[int]] = {}
    for child, parent in parents.items():
        children_of.setdefault(parent, []).append(child)
    seen: set[int] = set()
    for root, recorded in roots.items():
        root_start = platform_compat.get_process_start_id(root)
        if root_start and recorded and root_start != recorded:
            continue
        frontier: list[tuple[int, str | None]] = [(root, root_start)]
        while frontier:
            node, node_start = frontier.pop()
            for child in children_of.get(node, ()):
                if child in seen or child == node:
                    continue
                child_start = platform_compat.get_process_start_id(child)
                if _created_before(child_start, node_start):
                    continue
                if child == pid:
                    return True
                seen.add(child)
                frontier.append((child, child_start))
    return False


def _created_before(child_start: str | None, parent_start: str | None) -> bool:
    """Whether the child provably predates the parent, by the shared start-order rule.

    Equal, unreadable or unparseable times prove nothing, so they answer False
    and the edge stays in the agent's tree.
    """
    if not child_start or not parent_start:
        return False
    order = platform_compat._process_start_order(child_start, parent_start)
    return order is platform_compat._ProcessStartOrder.EARLIER


def _windows_agent_roots() -> dict[int, str | None]:
    """Every process this gateway runs agent-controlled code in, from its own memory.

    Maps each root to the creation time recorded for it, or ``None`` when none
    was recorded. Agent runtime roots recorded at spawn, the pids shielded from
    the orphan sweep, and live script cron children (a cron body is
    agent-writable, so a script cron is refused the owner token on every
    platform).
    """
    from kiro_crew import cron_script
    from kiro_crew.session_pid_tracking import _protected_pids, live_agent_roots

    roots: dict[int, str | None] = dict.fromkeys(_protected_pids())
    for proc in tuple(cron_script._RUNNING_PROCS.values()):
        if proc.poll() is None:
            roots[proc.pid] = None
    roots.update(live_agent_roots())
    return roots


def _gateway_spawned_app_backend(pid: int) -> str | None:
    """Name the live app backend launched and tracked by this gateway that owns *pid*.

    ``None`` when no spawned backend owns the process, and when the backend
    registry cannot be imported at all: an unanswerable question is a refusal of
    this leg, never an admission. While nothing has loaded the registry this gateway
    has started no backend, and it is not loaded only to say so.
    """
    if "kiro_crew.apps.backend" not in sys.modules:
        return None
    try:
        from kiro_crew.apps.backend import spawned_backend_owner
    except Exception:
        return None
    return spawned_backend_owner(pid)


# (pid, start id) per live loopback TCP connection: the transport key dies with the
# connection, and a pid whose start id changed (recycled) is resolved again.
_TCP_PEER_BY_TRANSPORT: weakref.WeakKeyDictionary[Any, tuple[int, str]] = (
    weakref.WeakKeyDictionary()
)


def _loopback_tcp_endpoints(request: Any) -> tuple[tuple[str, int], tuple[str, int]] | None:
    """The accepted connection's (server, client) endpoints when both are loopback."""
    from kiro_crew.dashboard.origin import is_loopback

    transport = getattr(request, "transport", None)
    if transport is None:
        return None
    server = transport.get_extra_info("sockname")
    client = transport.get_extra_info("peername")
    if not (
        isinstance(server, tuple)
        and isinstance(client, tuple)
        and len(server) >= 2
        and len(client) >= 2
        and is_loopback(server[0])
        and is_loopback(client[0])
    ):
        return None
    return server[:2], client[:2]


def _request_peer_pids(request: Any, among: frozenset[int] | None = None) -> frozenset[int]:
    """Every process on the caller's end of this connection, read afresh.

    With *among*, a cheaper read that only has to answer for those pids.

    A TCP connection's owners can change between two requests, so the owner
    :func:`_request_peer_pid` remembers is not used, and an owner that has exited since
    the read is still named: the caller decides what that means. Empty when no owner can
    be read. A unix socket has one kernel-recorded peer, named only while it runs.
    """
    from kiro_crew.dashboard.token_auth import _unix_request_socket

    if _unix_request_socket(request) is not None:
        pid = _request_peer_pid(request)
        return frozenset() if pid is None else frozenset({pid})
    endpoints = _loopback_tcp_endpoints(request)
    if endpoints is None:
        return frozenset()
    return platform_compat.get_tcp_peer_pids(*endpoints, among)


def _unix_peer_unchanged(request: Any, sock: Any, pid: int) -> bool:
    """Whether *pid*, the peer *sock* names, is still the process that connected.

    The kernel records the pid at connect and still names it once that process has
    exited. It binds ``SO_PEERPIDFD`` to that process and not to its number, so a pidfd
    opened now that shows it running proves the number was its own all along. Where
    there is none, the peer's start id must be the one noted when the gateway accepted
    the connection (``slowloris.SlowlorisRequestHandler.unix_peer``).

    shortcut: without a pidfd (Linux before 6.5, macOS), a peer that exits before the
    gateway accepts its connection, and whose pid is taken by then, is read as the
    process that took it; upgrade when those systems can name the process itself.
    """
    pidfd = platform_compat.unix_socket_peer_pidfd(sock) if platform_compat.IS_LINUX else -1
    if pidfd is None:
        return False
    if pidfd >= 0:
        try:
            return platform_compat.pidfd_is_running(pidfd, pid)
        finally:
            os.close(pidfd)
    accepted = getattr(getattr(request, "protocol", None), "unix_peer", None)
    return (
        accepted == (pid, platform_compat.get_process_start_id(pid))
        and platform_compat.pid_is_zombie(pid) is not True
    )


def _request_peer_pid(request: Any) -> int | None:
    from kiro_crew.dashboard.token_auth import _unix_request_socket
    from kiro_crew.mcp_gateway.socketsec import PeerCredResult, check_peer_is_self, get_peer_pid

    sock = _unix_request_socket(request)
    if sock is not None:
        if check_peer_is_self(sock) is not PeerCredResult.MATCH:
            return None
        pid = get_peer_pid(sock)
        if pid is not None and not _unix_peer_unchanged(request, sock, pid):
            return None
    else:
        endpoints = _loopback_tcp_endpoints(request)
        if endpoints is None:
            return None
        server, client = endpoints
        transport = request.transport
        resolve_tcp = getattr(platform_compat, "get_tcp_peer_pid", None)
        if resolve_tcp is None:
            return None
        cached = _TCP_PEER_BY_TRANSPORT.get(transport)
        if cached is not None and platform_compat.get_process_start_id(cached[0]) == cached[1]:
            return cached[0]
        pid = resolve_tcp(server, client)
        if isinstance(pid, int) and not isinstance(pid, bool):
            start_id = platform_compat.get_process_start_id(pid)
            if start_id:
                # Still the owner after its start id is read, so that id is its own.
                if pid not in platform_compat.get_tcp_peer_pids(server, client, frozenset({pid})):
                    return None
                _TCP_PEER_BY_TRANSPORT[transport] = (pid, start_id)
    return pid if isinstance(pid, int) and not isinstance(pid, bool) else None
