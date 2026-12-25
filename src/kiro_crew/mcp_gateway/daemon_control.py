"""Operator-side control of the MCP gateway daemon: find it, describe it, stop it,
and recycle one server's backends (:func:`recycle_server`, behind
``kirocrew mcp reload``).

The daemon (``mcp_gateway.gatewayd``) is spawned by a gateway process and, since
it carries ``--owner-pid``, exits on its own once that process is gone. This
module is the belt to that suspender: ``kirocrew stop`` / ``kirocrew restart``
call :func:`stop_daemon` so the daemon is gone BEFORE the replacement gateway
starts probing the socket, and ``kirocrew doctor`` calls
:func:`describe_daemon_detailed`
so an operator can see which code revision the daemon runs next to the one the
gateway runs. Both are synchronous, because the CLI is.

Everything here is best-effort and never raises past its own boundary: a stop
that cannot find a daemon is a no-op, not a failed stop, and a daemon that is
already draining is left to finish.

Both platforms are reached, over the endpoint ``mcp_gateway.transport`` owns for
each: an ``AF_UNIX`` socket on POSIX, a named pipe on Windows. There is ONE
client, ``transport.connect``, shared with ``manager``'s async probe and driven
here through ``asyncio.run`` because the CLI has no loop of its own -- so the
endpoint's platform handling, including the Windows pipe's read mode and its
server-principal check, is inherited rather than restated.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from kiro_crew import platform_compat
from kiro_crew.code_fingerprint import code_fingerprint
from kiro_crew.mcp_gateway import backend_record, transport
from kiro_crew.mcp_gateway.rewriter import default_socket_path
from kiro_crew.mcp_gateway.shutdown_budget import TOTAL_SHUTDOWN_BUDGET_SECS

logger = logging.getLogger(__name__)

#: One ping round-trip; the daemon answers a ping before touching its pool.
_PING_TIMEOUT_SECS = 2.0

#: The daemon's module path as it appears on its own command line. The pid the
#: pong names is verified against this before any signal is sent, so a pong
#: forged by something else listening on the path cannot aim a SIGTERM.
_DAEMON_ARGV_MARKER = "kiro_crew.mcp_gateway.gatewayd"

#: Every way one probe can end. ``ok`` decoded a pong and ``absent`` found
#: nothing listening; every other value is a probe that could not verify the
#: daemon either way, so Doctor never reports it as absence.
PROBE_OK = "ok"
PROBE_ABSENT = "absent"
PROBE_CONNECT_TIMEOUT = "connect_timeout"
PROBE_CONNECT_ERROR = "connect_error"
PROBE_REFUSED_PRINCIPAL = "refused_principal"
PROBE_RESPONSE_TIMEOUT = "response_timeout"
PROBE_CONNECTION_LOST = "connection_lost"
PROBE_MALFORMED = "malformed_response"
PROBE_NOT_PONG = "not_pong"
PROBE_INVALID_CONTEXT = "invalid_context"
PROBE_OUTCOMES = frozenset(
    {
        PROBE_OK,
        PROBE_ABSENT,
        PROBE_CONNECT_TIMEOUT,
        PROBE_CONNECT_ERROR,
        PROBE_REFUSED_PRINCIPAL,
        PROBE_RESPONSE_TIMEOUT,
        PROBE_CONNECTION_LOST,
        PROBE_MALFORMED,
        PROBE_NOT_PONG,
        PROBE_INVALID_CONTEXT,
    }
)
#: The endpoint failed the connect, timed out, or lost the connection before a
#: reply, so a daemon may still be running there: a stop reports these. An answer
#: the probe could not trust still reads as ``absent`` to a stop.
_UNREACHABLE_OUTCOMES = frozenset(
    {PROBE_CONNECT_TIMEOUT, PROBE_CONNECT_ERROR, PROBE_RESPONSE_TIMEOUT, PROBE_CONNECTION_LOST}
)


@dataclass(frozen=True)
class DaemonInfo:
    """What one ping learned about the daemon on a socket."""

    socket_path: Path
    pid: int
    owner_pid: int
    fingerprint: str
    targets: tuple[str, ...]
    #: The daemon's own ``process_start_time`` as it reported it in the pong.
    #: Empty on a pre-fingerprint daemon; a stop then refuses to signal.
    start_time: str = ""

    @property
    def matches_this_code(self) -> bool:
        return bool(self.fingerprint) and self.fingerprint == code_fingerprint()

    @property
    def owner_alive(self) -> Optional[bool]:
        """Whether the gateway that spawned it still exists; None when unknown."""
        if self.owner_pid <= 0:
            return None
        return platform_compat.pid_exists(self.owner_pid)


def _ping(socket_path: Path) -> Optional[dict[str, Any]]:
    """Blocking ping; the decoded pong or None on any failure.

    ``None`` means "no daemon answered on this endpoint", on BOTH platforms, and
    that equivalence is a requirement rather than an accident. A reader of ``None``
    cannot tell an inconclusive probe from absence, so a platform that cannot ask
    the question reports a running daemon as gone and leaves it for the
    replacement gateway to adopt across a code change. Both platforms therefore
    ask it for real, and everything below :func:`stop_daemon`'s gate -- the
    handle-pinned kill, the WMI command-line check -- is reachable on each.

    The round trip is ONE client, ``transport.connect``, driven through
    :func:`asyncio.run` because this module is synchronous and the CLI has no
    loop. That client is the same one ``manager._ping_raw`` uses, so this path
    inherits its endpoint handling on each platform rather than restating it: the
    ``AF_UNIX`` connect on POSIX, and on Windows the named-pipe connect together
    with the byte-read-mode fix and the ``socketsec.check_server_is_self`` gate
    that refuses a pipe served by another principal. That gate matters here
    beyond the confidentiality reason it was written for -- the pong names the pid
    and start token :func:`stop_daemon` signals, so an unauthenticated server
    would get to choose the process an operator kills.

    :func:`_ping_detailed` carries the same probe with its outcome kept, for the
    readers that can render an inconclusive answer (Doctor and
    :func:`stop_daemon`).
    """
    return _ping_detailed(socket_path)[1]


def _ping_detailed(socket_path: Path) -> tuple[str, Optional[dict[str, Any]]]:
    """The probe behind :func:`_ping`: ``(outcome, pong)``, never raises.

    *outcome* is one of :data:`PROBE_OUTCOMES`; the pong is set only on
    ``PROBE_OK``.
    """
    try:
        return asyncio.run(_ping_async(socket_path))
    except RuntimeError:
        # asyncio.run refuses to nest. Both callers are synchronous CLI paths, so
        # this is a caller in the wrong context rather than a missing daemon --
        # report it and keep the never-raises contract.
        logger.warning(
            "mcp-gateway: cannot ping %s from inside a running event loop; "
            "use manager's async probe there",
            socket_path,
        )
        return PROBE_INVALID_CONTEXT, None


def _refused_outcome(exc: ConnectionRefusedError) -> str:
    # transport.connect raises ServerPrincipalRefused on every platform when the
    # listener is not confirmed as our own. On POSIX any other refusal is
    # ECONNREFUSED on a socket file with no listener, which is absence; a pipe
    # connect on Windows refuses only on the principal.
    if isinstance(exc, transport.ServerPrincipalRefused) or platform_compat.IS_WINDOWS:
        return PROBE_REFUSED_PRINCIPAL
    return PROBE_ABSENT


async def _ping_async(socket_path: Path) -> tuple[str, Optional[dict[str, Any]]]:
    """One ping round-trip over the shared transport client; ``(outcome, pong)``.

    Every step is bounded by ``_PING_TIMEOUT_SECS`` rather than the whole trip
    sharing one budget, matching ``manager._ping_raw``'s fast path: a loaded
    daemon that needs most of a second to accept and most of another to answer
    is alive, and reading it as dead is the misverdict this exists to avoid.
    """
    try:
        reader, writer = await asyncio.wait_for(
            transport.connect(socket_path), timeout=_PING_TIMEOUT_SECS
        )
    except asyncio.TimeoutError:
        return PROBE_CONNECT_TIMEOUT, None
    except FileNotFoundError:
        return PROBE_ABSENT, None
    except ConnectionRefusedError as exc:
        return _refused_outcome(exc), None
    except OSError:
        return PROBE_CONNECT_ERROR, None
    try:
        writer.write(b'{"type":"ping"}\n')
        try:
            await asyncio.wait_for(writer.drain(), timeout=_PING_TIMEOUT_SECS)
            line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=_PING_TIMEOUT_SECS)
        except asyncio.TimeoutError:
            return PROBE_RESPONSE_TIMEOUT, None
        except asyncio.LimitOverrunError:
            return PROBE_MALFORMED, None
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            return PROBE_CONNECTION_LOST, None
        try:
            msg = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return PROBE_MALFORMED, None
        if isinstance(msg, dict) and msg.get("type") == "pong":
            return PROBE_OK, msg
        return PROBE_NOT_PONG, None
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), timeout=_PING_TIMEOUT_SECS)


#: Reply bound for ``recycle-server``. The daemon shuts the server's idle
#: backends down before it answers (each bounded at 2 s), so this is longer
#: than a ping's but still finite: a daemon that never answers is reported, not
#: waited on.
_RECYCLE_TIMEOUT_SECS = 30.0


@dataclass(frozen=True)
class RecycleResult:
    """How one ``recycle-server`` request ended.

    ``outcome`` is ``"recycled"`` (the daemon retired the server's backends; the
    counts say how), ``"rejected"`` (it refused the frame; ``reason`` says why),
    or a :data:`PROBE_OUTCOMES` value other than ``ok`` when no reply was read
    (``absent`` means no daemon is running, so there is nothing to recycle).
    """

    outcome: str
    evicted: int = 0
    draining: int = 0
    private: int = 0
    deadline_secs: float = 0.0
    reason: str = ""


def _count(reply: dict[str, Any], field: str) -> int:
    value = reply.get(field)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


async def _recycle_async(socket_path: Path, server: str) -> RecycleResult:
    """One ``recycle-server`` round trip over the shared transport client."""
    try:
        reader, writer = await asyncio.wait_for(
            transport.connect(socket_path), timeout=_PING_TIMEOUT_SECS
        )
    except asyncio.TimeoutError:
        return RecycleResult(PROBE_CONNECT_TIMEOUT)
    except FileNotFoundError:
        return RecycleResult(PROBE_ABSENT)
    except ConnectionRefusedError as exc:
        return RecycleResult(_refused_outcome(exc))
    except OSError:
        return RecycleResult(PROBE_CONNECT_ERROR)
    try:
        frame = json.dumps({"type": "recycle-server", "server": server}) + "\n"
        writer.write(frame.encode("utf-8"))
        try:
            await asyncio.wait_for(writer.drain(), timeout=_PING_TIMEOUT_SECS)
            line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=_RECYCLE_TIMEOUT_SECS)
        except asyncio.TimeoutError:
            return RecycleResult(PROBE_RESPONSE_TIMEOUT)
        except asyncio.LimitOverrunError:
            return RecycleResult(PROBE_MALFORMED)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            return RecycleResult(PROBE_CONNECTION_LOST)
        try:
            reply = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return RecycleResult(PROBE_MALFORMED)
        if not isinstance(reply, dict):
            return RecycleResult(PROBE_MALFORMED)
        if reply.get("type") == "recycled":
            deadline = reply.get("deadline_secs")
            return RecycleResult(
                "recycled",
                evicted=_count(reply, "evicted"),
                draining=_count(reply, "draining"),
                private=_count(reply, "private"),
                deadline_secs=(
                    float(deadline)
                    if isinstance(deadline, (int, float)) and not isinstance(deadline, bool)
                    else 0.0
                ),
            )
        if reply.get("type") == "recycle-server-rejected":
            return RecycleResult("rejected", reason=str(reply.get("reason") or "")[:200])
        # A daemon that predates the frame answers the unknown first frame as a
        # Register attempt and rejects it; whatever it said, nothing was recycled.
        return RecycleResult("rejected", reason="this daemon does not support recycle-server")
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), timeout=_PING_TIMEOUT_SECS)


def recycle_server(server: str, socket_path: Optional[Path] = None) -> RecycleResult:
    """Ask the running daemon to recycle one MCP server's pooled backends; never raises.

    The daemon and every other server keep running. Idle backends of *server*
    are shut down at once and in-use ones finish their in-flight calls before
    the drain deadline takes them down, so the next session to attach starts a
    fresh process that re-reads its boot-time input.
    """
    path = Path(socket_path) if socket_path else configured_socket_path()
    try:
        return asyncio.run(_recycle_async(path, server))
    except RuntimeError:
        logger.warning(
            "mcp-gateway: cannot send recycle-server to %s from inside a running event loop",
            path,
        )
        return RecycleResult(PROBE_INVALID_CONTEXT)


def configured_socket_path() -> Path:
    """The socket the running gateway actually spawns its daemon on.

    ``mcp_gateway.socket_path`` in config wins when set, exactly as
    ``slack/gateway.py`` resolves it for ``GatewaySpec``; otherwise the data
    home default. Reading the default alone would make ``kirocrew stop`` and
    ``kirocrew doctor`` look at an endpoint nothing listens on whenever an
    operator has moved the socket, and report ``absent`` for a daemon that is
    running. A config that cannot be read falls back to the default rather
    than failing the command that asked.
    """
    try:
        from kiro_crew.config import KiroCrewConfig

        configured = KiroCrewConfig.load().mcp_gateway.socket_path
    except Exception:
        configured = ""
    return Path(configured) if configured else default_socket_path()


def describe_daemon(socket_path: Optional[Path] = None) -> Optional[DaemonInfo]:
    """The daemon serving *socket_path* (default: the configured one), or None."""
    path = Path(socket_path) if socket_path else configured_socket_path()
    return _info_from_pong(path, _ping(path))


@dataclass(frozen=True)
class DaemonProbe:
    """One probe's outcome, for a reader that must tell absence from doubt.

    The probe fields carry no endpoint path, principal, command line, or reply
    payload; ``info`` is the :class:`DaemonInfo` a successful probe decoded.
    """

    outcome: str
    elapsed_secs: float
    #: ``"named_pipe"`` on Windows, ``"unix_socket"`` elsewhere.
    transport: str
    pong_decoded: bool
    info: Optional[DaemonInfo] = None


def describe_daemon_detailed(socket_path: Optional[Path] = None) -> DaemonProbe:
    """:func:`describe_daemon` with the probe's outcome kept; never raises.

    The probe itself -- deadlines, the principal check -- is the one
    :func:`describe_daemon` and :func:`stop_daemon` use.
    """
    path = Path(socket_path) if socket_path else configured_socket_path()
    started = time.monotonic()
    outcome, pong = _ping_detailed(path)
    return DaemonProbe(
        outcome=outcome,
        elapsed_secs=time.monotonic() - started,
        transport="named_pipe" if platform_compat.IS_WINDOWS else "unix_socket",
        pong_decoded=pong is not None,
        info=_info_from_pong(path, pong),
    )


def _info_from_pong(path: Path, pong: Optional[dict[str, Any]]) -> Optional[DaemonInfo]:
    if pong is None:
        return None
    pid = pong.get("pid")
    owner = pong.get("owner_pid")
    targets = pong.get("targets")
    return DaemonInfo(
        socket_path=path,
        pid=int(pid) if isinstance(pid, int) and not isinstance(pid, bool) else 0,
        owner_pid=int(owner) if isinstance(owner, int) and not isinstance(owner, bool) else 0,
        fingerprint=str(pong.get("fingerprint") or ""),
        targets=tuple(str(t) for t in targets) if isinstance(targets, list) else (),
        start_time=str(pong.get("start_time") or ""),
    )


def _is_daemon_process(pid: int) -> bool:
    if pid <= 0:
        return False
    cmdline = platform_compat.process_command_line(pid)
    return _DAEMON_ARGV_MARKER in cmdline


def stop_daemon(
    socket_path: Optional[Path] = None,
    *,
    wait_secs: float = TOTAL_SHUTDOWN_BUDGET_SECS,
    expect: tuple[int, str] | None = None,
) -> str:
    """SIGTERM the daemon on *socket_path* and wait for it to release the lock.

    Returns one of ``"stopped"`` (it was there and is gone), ``"absent"`` (no
    daemon answered), ``"unreachable"`` (the probe could not reach the endpoint,
    so a daemon may still be running -- nothing signalled), ``"unverified"`` (a
    daemon answered but named a pid whose command line is not gatewayd's --
    nothing signalled), ``"denied"`` (the signal was refused), or ``"draining"``
    (signalled, but the lock was still held when the wait ran out; the daemon
    finishes on its own).

    SIGTERM, never SIGKILL: on POSIX the daemon's handler runs
    ``pool.shutdown_all()``, which is what takes the pooled MCP backends down
    with it. On Windows SIGTERM is ``TerminateProcess`` and no drain runs, so
    once the daemon is gone its backend record is reaped here instead.
    """
    path = Path(socket_path) if socket_path else configured_socket_path()
    probe = describe_daemon_detailed(path)
    info = probe.info
    if info is None:
        if probe.outcome not in _UNREACHABLE_OUTCOMES:
            return "absent"
        logger.warning(
            "mcp-gateway: could not reach the daemon on %s (%s); it is not verified "
            "absent, so nothing was signalled",
            path,
            probe.outcome,
        )
        return "unreachable"
    if expect is not None and expect != (info.pid, info.start_time):
        return "absent"  # another daemon answers now than the (pid, start) the caller checked
    if not _is_daemon_process(info.pid):
        logger.warning(
            "mcp-gateway: the daemon on %s reports pid %d but that process is not "
            "gatewayd; refusing to signal it",
            path,
            info.pid,
        )
        return "unverified"
    # Pinned on the start time the DAEMON reported about itself in the pong,
    # not on one read here: a read after the command-line check has its own
    # window in which the daemon exits and the number is reused, and the
    # replacement's token would then be the one accepted. The pong's token
    # names the process that answered; a mismatch signals nothing and reads
    # as the daemon having exited on its own. A daemon that reported no token
    # is refused rather than guessed at.
    start = info.start_time
    if not start:
        return "unverified"
    # ``kill_pid_pinned`` holds the identity open across the signal on Windows
    # but on POSIX delegates straight to ``os.kill`` -- there is no handle to
    # hold, so the comparison has to be made HERE, immediately before the
    # signal. A token that does not match means the daemon exited and the
    # number was reused: nothing is signalled.
    if not platform_compat.IS_WINDOWS:
        if platform_compat.process_start_time(info.pid) != start:
            return "stopped"
    try:
        if not platform_compat.kill_pid_pinned(info.pid, start, platform_compat.SIGTERM):
            return "stopped"
    except ProcessLookupError:
        return "stopped"
    except PermissionError:
        return "denied"
    deadline = time.monotonic() + max(0.0, wait_secs)
    while time.monotonic() < deadline:
        if transport.singleton_lock_free(path) and not platform_compat.pid_exists(info.pid):
            if platform_compat.IS_WINDOWS:
                # No loop is running here: describe_daemon_detailed's asyncio.run
                # ping above decodes no pong inside one, and this function then
                # returned "absent".
                asyncio.run(
                    backend_record.reap(
                        backend_record.record_path(path),
                        reason="TerminateProcess skips gatewayd's drain on Windows",
                    )
                )
            return "stopped"
        time.sleep(0.1)
    return "draining"
