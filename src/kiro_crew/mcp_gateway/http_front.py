"""Serve a KAS session its shared MCP servers over loopback HTTP, with no stub process.

A broker stub is one Python process per session per server (about 19 MB each), and
for a server gatewayd shares it does nothing but relay frames to the pooled
backend. That is Kiro Crew's own control-plane servers, and every server main's
sharing rule stubbed for the session (a person's server they shared). KAS 0.66.117
speaks Streamable HTTP MCP and keeps an http server's ``headers`` in memory only (a test host: the header value was found in no
file under its homes). So gatewayd serves those servers itself, and a session's
array carries ``{"type": "http", "url": ..., "headers": [Authorization]}`` in place
of the stub element.

Which servers
-------------
The gateway sends a session's stub entries, and only those, so a grant names a
person's server only for a session whose own spec declares it. Kiro Crew's own
are always served. A person's server is served only when the backend it would
attach to is up at the grant (``backend_up``). The first session that finds it down
keeps that server's stub, whose own fallback (an exec per chat, a typed capacity error)
is what a first open that fails needs. That stub starts the backend, and a grant that
comes meanwhile waits for it, at most ``http_front_probes.START_WAIT_SECS``. A session
left on a stub moves to the front once, before a later turn (``http_session.kept_stubs``,
``acp.front_upgrade_fabric``).
Nothing here opens a person's server only to start it: an open that never sends an
``initialize`` holds a spawn permit for the gate's whole window (30 s), ahead of
Kiro Crew's own servers a session start waits for.

Who may call
------------
* The listener is the ``127.0.0.1`` socket the gateway bound on a kernel-chosen port
  and handed to gatewayd (:mod:`kiro_crew.mcp_gateway.http_listener`), never another
  address.
* Every request carries ``Authorization: Bearer <token>``. The token is minted per
  session by the gateway (:mod:`kiro_crew.mcp_gateway.http_session`), is NOT the
  session's stub token (that one rides an ``env`` pair), is in no env, argv or file,
  and reaches gatewayd only in an ``http_grant`` frame whose peer the kernel names as
  this daemon's owner, the gateway process. It is readable from the memory of the
  gateway and of KAS by a process of the same OS user, which is trusted here. A missing, unknown
  or revoked token is answered ``401`` with no body, and no token is ever logged:
  grants are keyed by its SHA-256 and the log names none of it.
* A grant names the session's caller, the runtime pid it was granted for (with
  that pid's start token) and the servers it may reach. It ends when the gateway
  revokes it, or when that runtime process is gone.
* ``Host`` must be the listener's own loopback address and an ``Origin`` header is
  refused, so a web page cannot reach the endpoint through DNS rebinding.
* Any OS user can connect to a loopback port, so the listener holds at most
  :func:`_connection_cap` connections (one past it is closed at once), its connections
  and its sessions share one descriptor budget (``http_front_budget``), and it runs on
  the dashboard's hardened runner (``dashboard.slowloris``): a connection that has
  not finished a request's headers within its bound (30 s), or sits idle between
  requests past 75 s, is closed.
* A POST body must be one JSON-RPC 2.0 message (``"jsonrpc": "2.0"``); anything else
  is ``400`` and reaches no backend.
* A request to a server that is not Kiro Crew's waits for the session's verdict under
  the organization's sandbox rule and is served only when no sandbox is asked for
  (:mod:`kiro_crew.mcp_gateway.http_rule`). Every session's opening passes the same gate
  (:meth:`_VirtualSession.open`), whatever asked for it: a request, an event stream's
  rejoin, an open ahead of any request, a per-chat copy's start.
  One to Kiro Crew's own servers never waits, and is refused only when the engine could
  not read the rules. Its own are told by their launch, checked by gatewayd
  (:func:`_own_servers`), never by the name alone.

After a restart
---------------
gatewayd serves only the listening socket the gateway handed it
(:mod:`kiro_crew.mcp_gateway.http_listener`), which the gateway keeps open itself, so
the port is never free while the gateway lives and a token is only honoured on a
listener that has been ours since it was minted. A gatewayd handed none runs no front.
A restarted gatewayd is handed the same socket and has no grant, so the gateway grants
each live session again (``regrant`` in the frame).

What a request reaches
----------------------
Each MCP session (``Mcp-Session-Id``) is one virtual stub connection on the handler a
stub's socket gets (``gatewayd._handle_connection``), so pooling, admission, caller
injection and respawn are the stub path's own. Its identity is the grant's caller, never
anything the request says. A response goes back on the ``POST`` that asked for it; the
server's own notifications and requests go out on the session's ``GET`` event stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import os
import secrets
import socket
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from typing import Any, Optional

from kiro_crew.mcp_caller import ORIGINS, CallerContext
from kiro_crew.mcp_gateway import (
    http_front_accept,
    http_front_carry,
    http_front_handshakes,
    http_rule,
)
from kiro_crew.mcp_gateway.http_front_budget import (  # noqa: F401
    _MIN_CONNECTIONS,
    _cap_connections,
    _connection_cap,
    is_background,
    open_pair,
    pair_when_room,
    room_for_pairs,
    turn_away_late,
)
from kiro_crew.mcp_gateway.http_front_events import (
    ID_IN_FLIGHT,
    CallNames,
    CopyCalls,
    EventQueue,
    OpenAsks,
    _not_delivered,
    _void,
    id_key,
    is_ask,
    sized,
)
from kiro_crew.mcp_gateway.http_front_probes import (  # noqa: F401
    _ask_edition,
    _await_starts,
    _backend_up,
    _kept_per_chat,
    _open_ahead,
    _open_one_ahead,
    _own_servers,
    _per_chat_keys,
    _ready,
    _retreated,
    _take_ahead,
)
from kiro_crew.mcp_gateway.http_front_stop import (  # noqa: F401
    _drop,
    _end_serve,
    _make_room,
    _read_to_eof,
    _runtime_gone,
    _sweep_loop,
    apply_revoke,
    begin_stop,
    leaves_to_next_daemon,
    stop,
    stopping,
    sweep_gone,
)
from kiro_crew.mcp_gateway.http_front_stream import (  # noqa: F401
    OUTCOME_UNKNOWN,
    _handle_get,
    _next_event,
    _sent,
    call_event,
    naming_limit,
)
from kiro_crew.mcp_gateway.http_sent_file import naming_sent_file
from kiro_crew.mcp_gateway.pool import READ_BUFFER_LIMIT_BYTES
from kiro_crew.mcp_gateway.stub_connect_fabric import CONNECT_METHODS

logger = logging.getLogger(__name__)

#: The loopback address the listener binds. Nothing else is ever bound.
LOOPBACK = "127.0.0.1"
#: Largest request body or frame read: a stub's bound, which an operator can raise.
_MAX_BODY_BYTES = max(64 * 1024 * 1024, READ_BUFFER_LIMIT_BYTES)
#: The name of the task that drains a closed session's socket (:func:`_read_to_eof`).
_DRAIN_TASK = "mcp-http-drain"
#: How long a closed session waits for the daemon's serve task to end on its own.
_SERVE_END_SECS = 5.0
#: How long the listener's stop waits, once every session is closed, for a response
#: still being written: an engine that stopped reading, or a body that never ends, must
#: not use up the time the pool's own shutdown has (``shutdown_budget``).
_STOP_SECS = 2.0
#: How long a registered virtual connection may take to get its backend.
_ENSURE_BUDGET_SECS = 600
#: How often a grant's runtime is checked for still being the same process.
_PID_RECHECK_SECS = 5.0
#: The longest a restarted daemon holds requests of unknown tokens, whatever re-grants still
#: come (:func:`_extend_regrant_window`); past it, a ``401``. 275 sessions took about 20 s.
_REGRANT_WINDOW_MAX_SECS = 120.0
#: What one request's line and headers may hold before the token is checked: the
#: parser buffers them all first. KAS's MCP client sends about 15 headers (undici's
#: own, ``Authorization``, ``mcp-session-id``, ``mcp-protocol-version``, ``mcp-method``,
#: ``mcp-name``, ``accept``, ``content-type``, ``last-event-id``), the longest being
#: ``mcp-name`` (a tool name or resource URI) or ``Authorization`` (78 bytes); the
#: request line is ``POST /mcp/<server> HTTP/1.1``. About 1.5x the count, and 2 KiB
#: for a header's name and 2 KiB for its value (aiohttp bounds each), so the input
#: held before the token check is at most 24 x 4 KiB + a 2 KiB line, about 98 KiB,
#: against about 2 MiB at aiohttp's defaults. A value past 2 KiB (a resource URI that
#: long in ``mcp-name``) is refused.
_MAX_HEADERS = 24
_MAX_FIELD_SIZE = 2048
_MAX_LINE_SIZE = 2048
_SSE_KEEPALIVE_SECS = 15.0
#: How long a POST waits to answer with plain JSON; past it the answer is streamed.
_ANSWER_AS_JSON_SECS = 10.0
#: The same for a ``tools/call``, sooner: a daemon killed under one not streamed yet
#: leaves its client a bare "fetch failed", which does not say that it may have run.
_CALL_AS_JSON_SECS = 1.0
#: The same for a request of an engine's connect (``CONNECT_METHODS``): longer than the
#: engine's connect timeout (60 s or 120 s) and under its fetch's 300 s. A stream cut by
#: a restart is answered with an error by the next daemon (``_answer_cut_call``), which
#: ends the connect; one not begun leaves "fetch failed", and the engine connects again.
_CONNECT_AS_JSON_SECS = 240.0
#: Live grants: sha256(token) -> grant, at most one per live KAS session. A grant
#: ends when its session ends (the gateway's ``http_revoke``) or its KAS process is
#: gone (:func:`sweep_gone`), so this bounds live sessions, not tokens. A memory
#: bound only: a grant is a few hundred bytes. When full, a new grant is refused and
#: that session keeps its stubs (``http_session.serve_over_http``); a live grant is
#: never dropped to make room (:func:`_make_room`).
_MAX_GRANTS = 65536
#: Stub tokens revoked, oldest first and as many as :data:`_MAX_GRANTS`: a grant
#: for one that lands after its revoke (a start cancelled while gatewayd prepared
#: it) is refused. Each start mints its own stub token, so none is granted again.
_REVOKED_STUBS: dict[str, None] = {}
#: Open MCP sessions one grant keeps at least (:func:`_session_cap`); past the cap
#: the oldest is closed. A KAS session opens one per server, and again after one
#: expires.
_MAX_SESSIONS_PER_GRANT = 32
#: How often grants whose KAS process is gone are dropped, with their sessions.
_SWEEP_SECS = 30.0

#: Runs one virtual connection on the daemon's stub handler.
ServeVirtual = Callable[
    [asyncio.StreamReader, asyncio.StreamWriter, "VirtualIdentity"], Coroutine[Any, Any, None]
]


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


class VirtualIdentity:
    """Who a virtual connection is: the grant's caller, fixed for its life."""

    def __init__(
        self,
        caller: CallerContext,
        pid: int,
        stub_session_token: str,
        per_chat: Any = None,
        pid_start_id: Optional[str] = None,
        request_callers: Optional[dict[str, CallerContext]] = None,
    ) -> None:
        self.caller = caller
        #: A per-chat copy's request id -> its sender, for audit rows only.
        self.request_callers = request_callers
        self.pid = pid
        self.stub_session_token = stub_session_token
        #: The grant's process-start token for *pid*: the agent binding the owner
        #: sent for this session is honoured only for that same process.
        self.pid_start_id = pid_start_id
        #: The chat engine's launch (``per_chat_copy.PerChatLaunch``) for a per-chat
        #: server's session; ``None`` for every other.
        self.per_chat = per_chat


class _Grant:
    def __init__(
        self,
        caller: CallerContext,
        pid: int,
        pid_start_id: Optional[str],
        stub_session_token: str,
        registers: dict[str, dict[str, Any]],
    ) -> None:
        self.caller = caller
        self.pid = pid
        self.pid_start_id = pid_start_id
        self.stub_session_token = stub_session_token
        self.registers = registers
        #: server -> (copy key, record key, launch) for each per-chat server this
        #: grant serves (``http_per_chat``); every other server is served shared.
        self.per_chat: dict[str, tuple[str, str, Any]] = {}
        self.launch: Any = None  #: The engine's launch (:mod:`http_sent_file`).
        self.sessions: dict[str, Any] = {}
        #: Its sessions not kept yet, from the start of :meth:`_VirtualSession.open` until
        #: their handshake is answered (:mod:`http_front_handshakes`) or their close,
        #: whoever waits for them: the grant's end closes
        #: these as it closes ``sessions``. Set to ``None`` by that end: nothing opens after.
        self.opening: Optional[set[Any]] = set()
        #: One session per server opened when the grant was recorded, for KAS's
        #: first ``initialize`` of that server (:func:`_open_ahead`).
        self.ahead: dict[str, asyncio.Future[Optional[_VirtualSession]]] = {}
        self.checked_at = time.monotonic()
        #: Whether KAS ever opened an MCP session on it: a grant with none open is
        #: either not used yet (kept) or used and closed (may make room).
        self.opened = False
        #: Set when this daemon took the grant as a re-grant: its sessions' ids were
        #: minted by the daemon before, so an id it does not know is rebuilt
        #: (:func:`_rejoin`). A first grant's unknown id is one this daemon ended.
        self.rejoined = False
        #: The params of the last ``initialize`` the engine sent this daemon on this
        #: grant, for its process's rebuilt sessions (:func:`_engine_init`).
        self.init_params: Optional[dict[str, Any]] = None
        #: What a re-grant says of the sessions of the daemon before, and when what this
        #: grant would say last changed (:mod:`http_front_carry`).
        self.carried: Optional[dict[str, str]] = None
        self.changed = 0
        #: Its bearer's digest: names its sessions in :data:`http_front_carry._ENDED`.
        self.key = ""
        #: ``(server, session id, request id)`` of each request of a session, its handshake
        #: apart, that arrived and is not sent yet -> whether a cancel or a hard stop named
        #: it since (:func:`_withdraw`).
        self.arriving: dict[tuple[str, str, str], bool] = {}
        #: Old session id -> its rebuild, until the rebuild's handshake is answered.
        self.rebuilding: dict[str, asyncio.Future[Any]] = {}
        #: The session's verdict under the organization's sandbox rule, and its
        #: arrival; every server that is not Kiro Crew's waits for it (``http_rule``).
        self.rule = http_rule.PENDING
        self.rule_known = asyncio.Event()
        #: The servers here that are Kiro Crew's own, exempt from that wait: as named, until
        #: :func:`apply_grant` puts in those whose launch is too (:func:`_own_servers`).
        self.own: frozenset[str] = http_rule.CREW_NAMES


_GRANTS: dict[str, _Grant] = {}
#: ``calls``: the requests whose answer the front has not handed to its client yet
#: (:func:`calls_in_flight`), counted by the daemon's stop drain.
_STATE: dict[str, Any] = {"port": 0, "runner": None, "serve": None, "calls": 0}


def http_port() -> int:
    """The listener's port, or 0 when none is listening."""
    return int(_STATE["port"] or 0)


def calls_in_flight() -> int:
    """Requests the front is still answering; a clean stop's drain waits for them."""
    return int(_STATE.get("calls") or 0)


# -- grants -----------------------------------------------------------------
def _register_for(name: str, argv: list[str], pid: int, stub_session_token: str) -> dict[str, Any]:
    """The Register frame a stub launched with *argv* would send, built here."""
    from kiro_crew.mcp_gateway import stub as stub_mod

    args = stub_mod._parse_args(argv)
    if args.server != name:
        raise ValueError("the stub argv names another server")
    payload = stub_mod.build_register_payload(args)
    payload["ancestor_pids"] = [pid]
    payload.pop("parent_pid", None)
    if stub_session_token:
        payload["stub_session_token"] = stub_session_token
    return payload


def _mark_from_grant(register: dict[str, Any], caller_raw: dict[str, Any]) -> None:
    """Give *register* the session's marks from the grant, not from gatewayd's env.

    A stub reads them from its own env (``stub_register.build_register_payload``);
    built here, that env is gatewayd's, which holds none. A person's session is
    named by the grant's ``origin`` (``http_session.serve_over_http``), so its
    spawn waits in the gate's foreground queue as its stub's would. The origin
    itself needs no field: the virtual connection's caller is the grant's.
    """
    from kiro_crew.mcp_caller import ORIGIN_PERSON
    from kiro_crew.start_priority import StartPriority

    register.pop("start_priority", None)
    register.pop("origin", None)
    if caller_raw.get("origin") == ORIGIN_PERSON:
        register["start_priority"] = StartPriority.FOREGROUND.value


def _build_registers(frame: dict[str, Any]) -> dict[str, Optional[dict[str, Any]]]:
    """Each server's Register for grant *frame*; ``None`` for one whose launch is unusable.

    Blocking: it reads env sidecars and hashes binaries (up to 4 MiB each), so the
    daemon runs it off its loop (:func:`prepare_per_chat`), as a stub's own build
    runs in an executor. Empty for a frame :func:`apply_grant` refuses as malformed.
    """
    servers = frame.get("servers")
    pid = frame.get("pid")
    caller_raw = frame.get("caller")
    if not isinstance(servers, dict) or type(pid) is not int or not isinstance(caller_raw, dict):
        return {}
    stub_token = str(frame.get("stub_session_token") or "")
    built: dict[str, Optional[dict[str, Any]]] = {}
    for name, argv in servers.items():
        if not isinstance(argv, list):
            continue
        try:
            register = _register_for(name, [str(a) for a in argv], pid, stub_token)
        except (SystemExit, ValueError, OSError) as exc:
            logger.warning("http grant refused for %s: %s", name, exc)
            built[name] = None
            continue
        _mark_from_grant(register, caller_raw)
        built[name] = register
    return built


async def prepare_per_chat(
    frame: dict[str, Any], peer_pid: Optional[int], owner_pid: int
) -> dict[str, Any]:
    """What :func:`apply_grant` needs, read off the loop.

    ``registers`` is each server's Register (:func:`_build_registers`), ``own`` those that
    are Kiro Crew's own (:func:`_own_servers`), ``engine`` the launch the owning gateway
    sent. No ``launch`` (no server is served per chat) unless this daemon can reproduce it
    (``per_chat_copy.reproducible``). ``secret`` names the servers whose declared env keeps
    them on their stub (``keeps_its_stub``).
    """
    from kiro_crew.mcp_gateway import per_chat_copy

    if owner_pid <= 0 or peer_pid != owner_pid:
        return {}
    out: dict[str, Any] = {"arrived": next(http_rule.ARRIVALS)}  # before the first await
    out["registers"] = await _ask_edition(await asyncio.to_thread(_build_registers, frame), frame)
    out["own"] = await _own_servers(out["registers"])
    if frame.get("ready") is True:
        return out
    if frame.get("regrant") is not True:
        await _await_starts(out["registers"])
    if "launch" not in frame:
        return out
    launch = out["engine"] = per_chat_copy.parse_launch(frame.get("launch"))
    if launch is None or not await asyncio.to_thread(per_chat_copy.reproducible, launch):
        return out
    if per_chat_copy.secret_reference_names(launch.env):
        # The engine's own environment names a vault secret: no copy could start,
        # so every server keeps its stub.
        return out
    servers = frame.get("servers")
    secret: set[str] = set()
    # A re-grant serves per chat only the names it carries (``apply_grant``), so only
    # those are asked: the answer decides nothing for any other server.
    named = set(frame.get("per_chat_names") or ()) if frame.get("regrant") is True else None
    if isinstance(servers, dict):
        for name, argv in servers.items():
            if named is not None and name not in named:
                continue
            if isinstance(argv, list) and await asyncio.to_thread(
                per_chat_copy.keeps_its_stub, str(name), [str(a) for a in argv]
            ):
                secret.add(str(name))
    out.update(launch=launch, secret=secret)
    return out


def apply_grant(
    frame: dict[str, Any],
    peer_pid: Optional[int],
    owner_pid: int,
    prepared: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Record one session's HTTP grant. Only the owning gateway may grant.

    *prepared* is :func:`prepare_per_chat`'s answer: with a launch in it, a server
    gatewayd keeps one copy per chat is served per chat (``http_per_chat``)
    instead of staying a stub.
    """
    from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER
    from kiro_crew.mcp_gateway import folder_scope
    from kiro_crew.mcp_gateway.claim import classify_session_type

    if http_port() <= 0:
        return {"type": "http-refused", "reason": "no listener"}
    if owner_pid <= 0 or peer_pid != owner_pid:
        logger.warning("http grant refused: the peer is not this daemon's owning gateway")
        return {"type": "http-refused", "reason": "not the owner"}
    if frame.get("regrant_done") is True:
        # The gateway's first re-grant pass is over (:func:`_authorized_or_held`).
        _STATE["regrant_done"] = True
        _wake_held()
        return {"type": "http-regrant-done"}
    if frame.get("handshakes") is True:
        # What a later daemon needs to rebuild these sessions; the re-grants bring it back.
        return http_front_carry.answer(_GRANTS.values(), frame.get("since"))
    if frame.get("ready") is True:
        # A session on stubs asks whether a new grant would serve them; it grants nothing.
        return _ready(
            (prepared or {}).get("own", frozenset()), (prepared or {}).get("registers", {})
        )
    token = frame.get("token")
    pid = frame.get("pid")
    caller_raw = frame.get("caller")
    servers = frame.get("servers")
    if (
        not isinstance(token, str)
        or len(token) < 32
        or not isinstance(pid, int)
        or isinstance(pid, bool)
        or pid <= 1
        or not isinstance(caller_raw, dict)
        or not isinstance(servers, dict)
        or not servers
    ):
        return {"type": "http-refused", "reason": "malformed"}
    session_key = str(caller_raw.get("session_key") or "")
    if not session_key:
        return {"type": "http-refused", "reason": "no session"}
    control_plane = {MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS}
    stub_token = str(frame.get("stub_session_token") or "")
    if stub_token in _REVOKED_STUBS:
        return {"type": "http-refused", "reason": "revoked"}
    # A re-grant after a gatewayd restart: that session already holds an http
    # element for every server in it, so all are served.
    rejoin = frame.get("regrant") is True
    registers: dict[str, dict[str, Any]] = {}
    stubbed: list[str] = []
    launch = (prepared or {}).get("launch")
    secret = (prepared or {}).get("secret") or set()
    per_chat: dict[str, tuple[str, str, Any]] = {}
    # The per-chat servers this session already holds, on a re-grant: they are
    # served per chat again, never shared.
    rejoin_per_chat = set(frame.get("per_chat_names") or ()) if rejoin else set()
    # Built off the loop by :func:`prepare_per_chat`; a caller that sent no
    # *prepared* (a direct, synchronous one) builds them here.
    built = (prepared or {}).get("registers") or _build_registers(frame)
    own = frozenset((prepared or {}).get("own", http_rule.CREW_NAMES & set(servers)))
    for name, argv in servers.items():
        if not isinstance(argv, list):
            return {"type": "http-refused", "reason": f"not served over http: {name}"}
        register = built.get(name)
        if register is None:
            return {"type": "http-refused", "reason": f"unusable launch: {name}"}
        if name in http_rule.CREW_NAMES and name not in own and not rejoin:
            # Another server under one of Kiro Crew's own names. The gateway and the
            # engine tell theirs by name, so it stays a stub, which the engine starts
            # or refuses as on main.
            stubbed.append(name)
            continue
        eligible = launch is not None and name not in control_plane and name not in secret
        keys = None
        if name in rejoin_per_chat or (not rejoin and eligible and _kept_per_chat(register)):
            keys = _per_chat_keys(name, register, launch) if eligible else None
            if keys is None and rejoin:
                # A re-grant runs the first grant's checks: a server that is not
                # to be served per chat now answers 404 rather than reach a shared
                # or daemon-environment backend.
                continue
        if keys is not None:
            registers[name] = register
            per_chat[name] = keys
        elif rejoin or name in control_plane or _backend_up(register):
            registers[name] = register
        else:
            # Not served: this session keeps its stub, which starts the backend
            # and does what it does today when the first open fails (an exec
            # per chat, a typed error).
            stubbed.append(name)
    caller = CallerContext(
        session_key=session_key,
        session_type=str(caller_raw.get("session_type") or classify_session_type(session_key)),
        principal_id=str(caller_raw.get("principal_id") or ""),
        channel_id=str(caller_raw.get("channel_id") or ""),
        from_gateway=True,
        origin=str(caller_raw.get("origin")) if caller_raw.get("origin") in ORIGINS else "",
    )
    pid_start_id = frame.get("pid_start_id")
    digest = token_digest(token)
    held = _GRANTS.get(digest)
    if held is not None and held.pid == pid and held.stub_session_token == stub_token:
        # The same grant again (a re-grant this daemon already has): keep its sessions.
        http_rule.take_from_frame(held, frame, (prepared or {}).get("arrived", 0))
        return _granted(frame, served=sorted(held.registers), per_chat=sorted(held.per_chat))
    _drop(digest, "replaced by a new grant")
    grant = _Grant(
        caller,
        pid,
        pid_start_id if isinstance(pid_start_id, str) else None,
        stub_token,
        registers,
    )
    if not registers:
        # Nothing to serve: no grant is kept.
        return _granted(frame, served=[])
    if len(_GRANTS) >= _MAX_GRANTS and not _make_room():
        logger.warning(
            "http grant refused: %d live grants; the session keeps its stubs", len(_GRANTS)
        )
        return {"type": "http-refused", "reason": "full"}
    pairs = len(registers) - len(per_chat)
    if not rejoin and not room_for_pairs(pairs, background=is_background(grant)):
        # Its first ``initialize`` would be refused; a stub holds one descriptor here.
        logger.warning("http grant refused: descriptors run short; the session keeps its stubs")
        return {"type": "http-refused", "reason": "full"}
    grant.per_chat, grant.launch = per_chat, (prepared or {}).get("engine")
    grant.own = own
    grant.rejoined = rejoin
    grant.key = digest
    http_rule.take_from_frame(grant, frame, (prepared or {}).get("arrived", 0))
    if rejoin and isinstance(frame.get("init_params"), dict):
        # Its engine's own handshake, as this daemon's predecessor took it, whole.
        grant.init_params = frame["init_params"]
    if rejoin:
        http_front_carry.take(grant, frame, _session_cap(grant))
    _GRANTS[digest] = grant
    # The session's folder, as its claim carries it, from the same owner a claim's
    # folder is taken from: a third-party call is scoped to it even when the claim
    # was not applied (timed out, or a restart's replay stopped). A first grant
    # writes like a claim (it follows its own start's claim); a re-grant replays a
    # frame from memory, so it only fills a session with no folder yet.
    folder_scope.record_session_folder(
        session_key,
        frame.get("work_dir"),
        if_unknown=rejoin,
        pid=pid,
        pid_start_id=grant.pid_start_id,
    )
    if rejoin:
        _extend_regrant_window()
    _wake_held(digest)
    if per_chat:
        from kiro_crew.mcp_gateway import http_per_chat

        for copy_key, _record_key, _launch in per_chat.values():
            http_per_chat.hold(copy_key, digest)
    logger.info(
        "http grant recorded: pid=%d session=%r origin=%r regrant=%r servers=%s per chat=%s"
        " kept as stubs=%s",
        pid,
        caller.session_key,
        caller.origin,
        rejoin,
        sorted(registers),
        sorted(per_chat),
        sorted(stubbed),
    )
    if not rejoin:
        _open_ahead(_GRANTS[digest])
    return _granted(frame, served=sorted(registers), per_chat=sorted(per_chat))


def _granted(
    frame: dict[str, Any], served: list[str], per_chat: Sequence[str] = ()
) -> dict[str, Any]:
    """The grant's answer: the listener's port, and the servers it serves over http.

    Every other server in the frame stays a stub. ``per_chat`` names the served
    ones that run one copy per chat (``http_per_chat``), for the re-grant.
    """
    return {
        "type": "http-granted",
        "port": http_port(),
        "daemon_pid": _daemon_pid(),
        "served": served,
        "per_chat": list(per_chat),
        "rule_gate": http_rule.FRONT_RULE_VERSION,
    }


def _daemon_pid() -> int:
    """This daemon's pid, the one the gateway spawned with its held socket."""
    return os.getpid()


def _live_grant(digest: str) -> Optional[_Grant]:
    """The grant for *digest*, or ``None`` when absent or its runtime is gone."""
    grant = _GRANTS.get(digest)
    if grant is None:
        return None
    now = time.monotonic()
    if now - grant.checked_at >= _PID_RECHECK_SECS:
        grant.checked_at = now
        if _runtime_gone(grant):
            _drop(digest, "runtime gone")
            return None
    return grant


# -- one MCP session ---------------------------------------------------------
class _VirtualSession:
    """One MCP session of one server, as a stub connection the daemon serves."""

    def __init__(self, grant: _Grant, server: str, per_chat: Any = None) -> None:
        self.grant = grant
        self.server = server
        #: Set for a per-chat server's copy (``http_per_chat``): the daemon then
        #: starts its backend from the chat engine's launch.
        self.per_chat = per_chat
        self.session_id = secrets.token_hex(16)
        self.events = EventQueue()
        #: What a shared server asked this session's client and it has not answered (a
        #: per-chat copy keeps its own, ``http_per_chat.PerChatCopy._owner_of``).
        self.asked = OpenAsks()
        self.waiters: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.names = CallNames(unique=per_chat is not None)
        self.writer: Optional[asyncio.StreamWriter] = None
        self.reader: Optional[asyncio.StreamReader] = None
        self.tasks: list[asyncio.Task[Any]] = []
        #: The daemon's ``serve`` of this session's socket (:meth:`open`).
        self.serve_task: Optional[asyncio.Task[Any]] = None
        #: Cancels :attr:`serve_task` if it has not ended by itself after a close.
        self.serve_timer: Optional[asyncio.TimerHandle] = None
        self.closed = False
        #: Set by :meth:`close`: wakes this session's GET streams (:func:`_next_event`).
        self.ended = asyncio.Event()
        self.write_lock = asyncio.Lock()
        #: A per-chat copy's calls (``http_per_chat``), shared with the daemon.
        self.request_callers = CopyCalls()
        #: Its connection's name on the daemon (:meth:`_attach`).
        self.stub_uuid = ""

    async def open(self, serve: ServeVirtual) -> None:
        """Connect to the daemon's stub handler and get the backend, starting it if none runs.

        The one place a session's backend is asked for, so the organization's rule is
        asked here (``http_rule.held_back``), before anything opens. ``ConnectionError``
        or ``OSError`` when it does not open; then nothing of it stays open. A shared
        server's session is the grant's from here on (``_Grant.opening``); a per-chat one
        is its copy's (``http_per_chat.PerChatCopy._starting``).
        """
        if self.per_chat is None:
            if self.grant.opening is None:
                raise ConnectionError("the grant ended")
            self.grant.opening.add(self)
        try:
            await self._open(serve)
        except BaseException:
            self.close()  # its descriptors go now, not with the garbage collector
            raise

    async def _open(self, serve: ServeVirtual) -> None:
        refusal = await http_rule.held_back(self.grant, self.server)
        if refusal is not None:
            raise ConnectionError(refusal)
        if self.closed:
            raise ConnectionError("the MCP session is closed")
        mine, theirs = await pair_when_room(self.ended, is_background(self.grant))
        daemon_end: Any = theirs
        try:
            daemon_reader, daemon_writer = await asyncio.open_connection(
                sock=theirs, limit=_MAX_BODY_BYTES + 1
            )
            daemon_end = daemon_writer
            reader, writer = await asyncio.open_connection(sock=mine, limit=_MAX_BODY_BYTES + 1)
        except BaseException:
            # Cancelled or failed before the session holds its writer: nothing else
            # closes these ends, so they would wait for the garbage collector.
            daemon_end.close()
            mine.close()
            raise
        self.writer, self.reader = writer, reader
        if self.closed:  # while the ends were made: its close found no writer to end
            daemon_writer.close()
            writer.close()
            raise ConnectionError("the MCP session is closed")
        identity = VirtualIdentity(
            self.grant.caller,
            self.grant.pid,
            self.grant.stub_session_token,
            self.per_chat,
            self.grant.pid_start_id,
            self.request_callers,
        )
        self.serve_task = asyncio.create_task(
            serve(daemon_reader, daemon_writer, identity), name=f"mcp-http-{self.server}"
        )
        self.tasks.append(self.serve_task)
        await self._attach(reader)
        self.tasks.append(asyncio.create_task(self._pump(reader), name="mcp-http-pump"))

    async def _attach(self, reader: asyncio.StreamReader) -> None:
        """Register on the daemon and wait until it says the backend is ready."""
        register = dict(self.grant.registers[self.server])
        register["stub_uuid"] = self.stub_uuid = str(uuid.uuid4())
        await self._write(register)
        first = await self._read_control(reader)
        if first.get("type") != "registered":
            raise ConnectionError(f"the daemon refused the register: {first.get('reason')}")
        self.sent_key = str(first.get("sent_key") or "")  # :func:`naming_sent_file`
        ensure = {"type": "ensure_backend", "wait_budget_secs": _ENSURE_BUDGET_SECS}
        await self._write(ensure, self.grant)
        while True:
            frame = await self._read_control(reader)
            if frame.get("type") == "ready":
                return
            if frame.get("type") in ("queued", "keepalive", "pong"):
                continue
            raise ConnectionError(f"no backend for {self.server}: {frame.get('reason')}")

    async def _read_control(self, reader: asyncio.StreamReader) -> dict[str, Any]:
        line = await reader.readline()
        if not line:
            raise ConnectionError("the daemon closed the connection")
        frame = json.loads(line)
        return frame if isinstance(frame, dict) else {}

    async def _write(self, frame: dict[str, Any], asker: Optional[_Grant] = None) -> None:
        writer = self.writer
        if writer is None or self.closed:
            raise ConnectionError("the MCP session is closed")
        async with self.write_lock:
            if self.closed:  # a close while this waited half-closed the writer
                raise ConnectionError("the MCP session is closed")
            if asker is not None:
                http_rule.still_served(asker, self.server)
            writer.write(json.dumps(frame, separators=(",", ":")).encode("utf-8") + b"\n")
            await writer.drain()

    async def _pump(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                line = msg = waiter = None  # a wait holds no message: the last one is a tool list
                if not (line := await reader.readline()):
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict) or not ("method" in msg or "id" in msg):
                    continue  # the daemon's own control frame (a keepalive), no MCP message
                if "method" not in msg and "id" in msg:
                    waiter = self.waiters.pop(self.names.came(msg), None)
                    lost = _server_lost(msg)
                    if waiter is not None and waiter.done():
                        waiter = None
                    if waiter is not None:
                        waiter.set_result(msg)  # before any wait: a close cancels the pump there
                    if self.per_chat is None:
                        if waiter is None:
                            logger.debug(
                                "http_front: %r answered %r late, which no call awaits; dropped",
                                self.server,
                                msg.get("id"),
                            )
                        # Whoever waited for it, a lost server's questions are void.
                        if lost and self._queue(_void(self.asked.lost())):
                            await self._room()
                        continue
                    if waiter is not None and not lost:
                        continue
                    # A per-chat copy's relay drops its own late answers, and reads a loss
                    # behind every frame the server sent first (``http_per_chat._answered``).
                if self._queue([sized(m, len(line)) for m in self._as_asked(msg)]):
                    await self._room()
        finally:
            self.close()

    def _queue(self, frames: list[dict[str, Any]]) -> bool:
        """Queue *frames* for the client; whether a server request was dropped for them.

        Every frame has its place before the pump waits (:meth:`_room`), which a close
        cancels: the new ones are queued, and each dropped request's refusal is written.
        """
        refused = False
        for frame in frames:
            for old in self.events.admit(frame):
                self._refuse_dropped(old, "the client's event queue was full")
                refused = refused or is_ask(old)
        return refused

    async def _room(self) -> None:
        """Wait for the daemon to read, so a serve that stops reading stops the pump."""
        if self.writer is not None:
            with contextlib.suppress(ConnectionError, OSError):
                await self.writer.drain()

    def _as_asked(self, msg: dict[str, Any]) -> list[dict[str, Any]]:
        """The frames the client gets for *msg*: a shared server's request, and its own
        cancel of one, under the client's id for it (``http_front_events.OpenAsks``)."""
        if self.per_chat is not None:
            return [msg]  # the copy names its own (``PerChatCopy._ask``)
        if is_ask(msg):
            client_id, void = self.asked.opened(msg["id"])
            return [*_void(void), dict(msg, id=client_id)]
        params = msg.get("params")
        if msg.get("method") != "notifications/cancelled" or not isinstance(params, dict):
            return [msg]
        client_id = self.asked.client_id(params.get("requestId"))
        if self.asked.server_id(client_id) is None:
            return []  # answered already, or never handed over
        self.asked.closed(client_id)
        return [dict(msg, params=dict(params, requestId=client_id))]

    def _refusal(self, frame: dict[str, Any], why: str) -> Optional[dict[str, Any]]:
        """The JSON-RPC error for a server request dropped unread, ``None`` for any other frame."""
        if not is_ask(frame):
            return None
        logger.warning("http_front: %r sent %r; %s; refused", self.server, frame["method"], why)
        named = (frame["id"],) if self.per_chat is not None else self.asked.server_id(frame["id"])
        if named is None:
            return None  # its server is gone, or it was answered
        self.asked.closed(frame["id"])
        return _not_delivered(named[0], why)

    def _refuse_dropped(self, frame: dict[str, Any], why: str) -> None:
        """Answer *frame* to its server if it is a request, so that waits for nothing.

        Written now, not behind the write lock: a close cancels what waits. A dropped
        notification is owed nothing. As ``PerChatSession``'s does.
        """
        if (refusal := self._refusal(frame, why)) is not None and self.writer is not None:
            _write_line(self.writer, refusal)

    async def request(self, msg: dict[str, Any], asker: Optional[_Grant] = None) -> dict[str, Any]:
        key = id_key(msg.get("id"))
        if self.names.busy(key, self.waiters):  # each call keeps its own answer
            return {"jsonrpc": "2.0", "id": msg.get("id"), "error": dict(ID_IN_FLIGHT)}
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        sent, sent_key = self.names.sent(msg)
        self.waiters[sent_key] = future
        try:
            await self._write(sent, asker or (self.grant if self.per_chat is None else None))
            # No time bound, as on the stdio path: each tool bounds its own hold.
            return dict(await future, id=msg.get("id"))
        except http_rule.Withdrawn as why:
            error = {"code": -32603, "message": str(why)}
            return {"jsonrpc": "2.0", "id": msg.get("id"), "error": error}
        finally:
            if future.done() and not future.cancelled():
                future.exception()
            if self.waiters.get(sent_key) is future:
                del self.waiters[sent_key]
            self.names.over(key, sent_key, None if self.per_chat is not None else future)

    async def send(self, msg: dict[str, Any]) -> None:
        if "method" not in msg and self.per_chat is None:
            named = self.asked.server_id(msg.get("id"))
            if named is None:
                logger.debug("http_front: %r: an answer to no open question", self.server)
                return
            await self._write(dict(msg, id=named[0]))
            self.asked.closed(msg.get("id"))
            return
        await self._write(msg := self.names.cancel(msg))
        params = msg.get("params")
        if msg.get("method") == "notifications/cancelled" and isinstance(params, dict):
            # The server answers no cancelled call (``mcp_shared_dispatch``): its POST ends now.
            waiter = self.waiters.pop(key := id_key(params.get("requestId")), None)
            if waiter is not None and not waiter.done():  # a close may have failed it
                waiter.set_result(self.names.cancelled(key))

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.ended.set()
        # No answer can come any more: a stopping front looks again, and the server is told.
        asked = {} if self.per_chat is not None else self.asked.take_all()
        loop = None
        draining = None
        if self.writer is not None:
            writer = self.writer
            try:
                loop = asyncio.get_running_loop()
                # Only the pump reads after open: no pump, and open holds the reader.
                pump = next((t for t in self.tasks if t is not self.serve_task), None)
                loop.call_soon(self._end_writer, writer, asked, pump is not None)
                if pump is not None and self.reader is not None:
                    draining = loop.create_task(
                        _read_to_eof(self.reader, writer, pump), name=_DRAIN_TASK
                    )
                    # A drain cancelled before its first step never reaches its own close.
                    draining.add_done_callback(lambda _: writer.close())
            except RuntimeError:
                self._end_writer(writer, asked)
        for task in self.tasks:
            if task is asyncio.current_task():
                continue
            if task is self.serve_task and loop is not None:
                # serve reads the refusals _end_writer writes, then ends at their EOF.
                timer = self.serve_timer = loop.call_later(
                    _SERVE_END_SECS, _end_serve, task, writer
                )
                task.add_done_callback(lambda _: timer.cancel())
            else:
                task.cancel()
        if draining is not None:
            self.tasks.append(draining)
        for waiter in self.waiters.values():
            if not waiter.done():
                waiter.set_exception(ConnectionError("the MCP session closed"))
        self.grant.sessions.pop(self.session_id, None)
        if self.grant.opening is not None:
            self.grant.opening.discard(self)

    def _end_writer(
        self, writer: asyncio.StreamWriter, asked: dict[str, Any], half: bool = False
    ) -> None:
        """Answer each server request still queued or read and open (*asked*), then close
        *writer*, which flushes it.

        Run one loop turn after :meth:`close`: a GET stream woken in the same tick
        takes its event first (:func:`_next_event`), and no stream reads the rest.
        """
        while not self.events.empty():
            frame = self.events.get_nowait()
            if self.per_chat is not None:
                self._refuse_dropped(frame, "the MCP session closed")
            elif is_ask(frame) and (named := self.asked.named_in(frame["id"])) is not None:
                asked[frame["id"]] = named[0]  # one past those kept by name, too
        for server_id in asked.values():
            _write_line(writer, _not_delivered(server_id, "the MCP session closed"))
        with contextlib.suppress(Exception):
            writer.write_eof() if half else writer.close()


def _write_line(writer: asyncio.StreamWriter, frame: dict[str, Any]) -> None:
    with contextlib.suppress(Exception):
        writer.write(json.dumps(frame, separators=(",", ":")).encode("utf-8") + b"\n")


def _per_chat_session(grant: _Grant, server: str, session_id: Optional[str] = None) -> Any:
    """A new MCP session on the chat's copy of per-chat *server* (``http_per_chat``)."""
    from kiro_crew.mcp_gateway import gatewayd as facade
    from kiro_crew.mcp_gateway import http_per_chat

    key, record_key, launch = grant.per_chat[server]

    def open_virtual() -> tuple[_VirtualSession, Any]:
        return _VirtualSession(grant, server, launch), _STATE["serve"]

    def closed(sid: str) -> None:
        if grant.sessions.get(sid) is session:
            del grant.sessions[sid]
        if grant.opening is not None:
            grant.opening.discard(session)

    copy = http_per_chat.copy_for(key, server, record_key, open_virtual)
    if session_id in copy.sessions:
        # Another grant's live session on this copy: never taken over.
        return None
    session = http_per_chat.PerChatSession(copy, closed, open_virtual, session_id)
    session.grant, session.caller = grant, grant.caller
    session.stub_session_token = grant.stub_session_token
    session.admit = functools.partial(http_rule.held_back, grant, server)
    # One row per MCP session on a copy, as a stub's Register writes for its own.
    facade._audit_peer_allowed(grant.caller.session_key, f"{server} (per-chat copy)")
    return session


def _session_cap(grant: _Grant) -> int:
    """Open MCP sessions *grant* keeps: two per server it serves, at least the floor."""
    return max(_MAX_SESSIONS_PER_GRANT, 2 * len(grant.registers))


def _server_lost(reply: dict[str, Any]) -> bool:
    from kiro_crew.mcp_gateway import http_per_chat

    return http_per_chat.server_lost(reply)


# -- HTTP ---------------------------------------------------------------------
def _authorized(request: Any) -> Optional[_Grant]:
    """The grant a request's bearer token names, after the loopback checks."""
    if request.headers.get("Origin"):
        return None
    host, _, port = request.headers.get("Host", "").rpartition(":")
    if host not in (LOOPBACK, "localhost") or not port.isdigit():
        return None
    # A stopping front still takes what a call in flight needs to finish (:func:`_drains`).
    if int(port) != (http_port() or _STATE.get("drain_port", 0)):
        return None
    auth = request.headers.get("Authorization", "")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return _live_grant(token_digest(token.strip()))


def _in_regrant_window() -> bool:
    """Whether this daemon still waits for the gateway's first re-grant pass."""
    return (
        http_port() > 0
        and not _STATE.get("regrant_done", True)
        and time.monotonic() < _STATE.get("regrant_until", 0.0)
    )


def _extend_regrant_window() -> None:
    """Keep the window open while the gateway's pass still re-grants (:func:`apply_grant`).

    Each re-grant taken moves its end to one grant frame's timeout from now, so it
    closes at the pass's end or that long after its last re-grant. A first grant does
    not: no session start can keep it open. No re-grant moves the end past
    :data:`_REGRANT_WINDOW_MAX_SECS` from the front's start.
    """
    from kiro_crew.mcp_gateway import http_session

    _STATE["regrant_until"] = min(
        time.monotonic() + http_session._GRANT_TIMEOUT_SECS,
        _STATE.get("regrant_last", float("inf")),
    )


def _wake_held(digest: Optional[str] = None) -> None:
    """Wake the requests :func:`_authorized_or_held` holds for *digest*, or every one."""
    held = _STATE.get("held") or {}
    for waiters in [held.get(digest, ())] if digest is not None else list(held.values()):
        for waiter in waiters:
            waiter.set()


#: The SEL reason of each refusal the front audits, by status: fixed words, never
#: request text, so one caller's refusals of a kind coalesce (``audit._audit_front``).
_REFUSAL_REASONS = {401: "no live grant", 404: "not served by this grant"}


def _refuse(request: Any, status: int, grant: Optional[_Grant] = None) -> Any:
    """The refusal *status*, or, from :func:`begin_stop` on, no answer at all.

    A stopping front serves nothing more, and the engine meets a ``401`` with OAuth and
    a ``404`` with a reset of that server; with its connection closed and nothing
    written it reconnects, and the gateway's held listener hands that to the next daemon.
    """
    from aiohttp import web

    from kiro_crew.mcp_gateway import gatewayd as facade

    if status in _REFUSAL_REASONS:
        who = grant.caller.session_key if grant is not None and status == 404 else ""
        server = str(getattr(request, "match_info", {}).get("server", ""))[:64]
        facade._audit_front(
            "mcp-gateway.http-request", "denied", who, _REFUSAL_REASONS[status], f"server={server}"
        )
    if _STATE.get("stopping"):
        return _hang_up(request, status)
    return web.Response(status=status)


def _hang_up(request: Any, status: int) -> Any:
    """Close *request*'s connection with nothing written: its client reads ``fetch failed``."""
    from aiohttp import web

    if request.transport is not None:
        request.transport.close()  # aiohttp then writes nothing and logs nothing
    return web.Response(status=status)


async def _authorized_or_held(request: Any) -> Optional[_Grant]:
    """:func:`_live_or_held`'s grant; ends a connection past the share kept for people."""
    grant = await _live_or_held(request)
    turn_away_late(request, grant)
    return grant


async def _live_or_held(request: Any) -> Optional[_Grant]:
    """:func:`_authorized`, after a restarted daemon's re-grant window for this token.

    KAS drops a server for the session when its connect meets a ``401``, so a request
    no live grant admits yet waits for a grant, the pass's end, the window's end or the
    stop, and is judged again each time: nothing is served without a live grant. One
    whose body is still arriving is held too: its connection reads nothing meanwhile, so
    it holds no more than what aiohttp had buffered before the hold, as a complete one.
    """
    grant = _authorized(request)
    if grant is not None or not _in_regrant_window():
        return grant
    # Held, the connection reads nothing more (a request pipelined behind this one would
    # be parsed and its body buffered); a transport aiohttp paused is left to aiohttp.
    transport = request.transport
    paused = transport is not None and transport.is_reading()
    if paused:
        transport.pause_reading()
    # Parked under its bearer's digest: only that token's grant, the marker, the stop and
    # the window's end wake it. Judged again once parked, so a grant just recorded counts.
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    key = token_digest(token.strip()) if scheme.lower() == "bearer" and token.strip() else ""
    # In the order they came, which their wakes keep: a cancel stays behind its call.
    waiter, waiters = asyncio.Event(), _STATE["held"].setdefault(key, {})
    waiters[waiter] = None
    try:
        grant = _authorized(request)
        while grant is None and _in_regrant_window():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(waiter.wait(), _STATE["regrant_until"] - time.monotonic())
            waiter.clear()
            grant = _authorized(request)
    finally:
        waiters.pop(waiter, None)
        if not waiters:
            _STATE["held"].pop(key, None)
        if paused and not transport.is_closing():
            transport.resume_reading()
    return grant


def _drains(grant: _Grant, server: str, session_id: str, msg: dict[str, Any]) -> bool:
    """Whether *msg* helps a call in flight end: an answer to a server, or a cancel.

    All a front past :func:`begin_stop` takes, on a session it already has.
    """
    session = grant.sessions.get(session_id)
    if session is None or session.server != server or session_id in grant.rebuilding:
        return False
    return "method" not in msg or msg.get("method") == "notifications/cancelled"


async def _handle_post(request: Any) -> Any:
    from aiohttp import web

    grant = await _authorized_or_held(request)
    if grant is None:
        return _refuse(request, 401)
    draining = bool(_STATE.get("stopping"))  # as it arrived: one before the stop is work
    server = request.match_info.get("server", "")
    if server not in grant.registers:
        return _refuse(request, 404, grant)
    try:
        msg = json.loads(await request.read())
    except ValueError:
        return _refuse(request, 400)
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "type" in msg:
        # A JSON-RPC batch (KAS sends none, the stub path takes none), no JSON-RPC 2.0
        # message, or a body naming a ``type``: no MCP message does, and the daemon's
        # frame loop dispatches control frames on it (``daemon/connection.py``).
        return _refuse(request, 400)
    if "method" in msg and "id" in msg and type(msg["id"]) not in (str, int, float):
        return _refuse(request, 400)  # MCP: a request's id is a string or a number, never null
    session_id = request.headers.get("Mcp-Session-Id", "")
    if draining and not _drains(grant, server, session_id, msg):
        return _refuse(request, 503)
    if not session_id and msg.get("method") == "server/discover":
        # Kiro Crew's servers speak the session protocol; KAS then initializes.
        error = {"code": -32601, "message": "server/discover is not supported"}
        return web.json_response({"jsonrpc": "2.0", "id": msg.get("id"), "error": error})
    if _withdraw(grant, server, session_id, msg):
        return web.Response(status=202)  # it names a call not sent yet: none goes out
    # A handshake is none of them: it names no session, every server's has the same id (KAS
    # numbers each 0), and a chat opens its servers at once, on this one grant.
    arriving = None
    if session_id and "id" in msg and msg.get("method", "initialize") != "initialize":
        arriving = (server, session_id, id_key(msg["id"]))
    if arriving is not None:
        if arriving in grant.arriving:
            again = {"jsonrpc": "2.0", "id": msg["id"], "error": dict(ID_IN_FLIGHT)}
            return web.json_response(again)
        grant.arriving[arriving] = False
    try:
        return await _handle_message(request, grant, server, session_id, msg)
    finally:
        if arriving is not None:
            grant.arriving.pop(arriving, None)


def _withdraw(grant: _Grant, server: str, session_id: str, msg: dict[str, Any]) -> bool:
    """Whether *msg* cancels a request of its session that waits to be sent; it is not then.

    That one may wait for its session's rebuild or verdict while this one passes it: sent
    on, the cancel would reach the server first and the call would run.
    """
    params = msg.get("params")
    if msg.get("method") != "notifications/cancelled" or not isinstance(params, dict):
        return False
    key = (server, session_id, id_key(params.get("requestId")))
    if key not in grant.arriving:
        return False
    grant.arriving[key] = True
    return True


def withdraw_arriving(stub_session_token: str) -> int:
    """A hard stop of that session: none of its requests still waiting is sent; how many."""
    held = [g for g in _GRANTS.values() if g.stub_session_token == stub_session_token]
    for grant in held:
        grant.arriving.update(dict.fromkeys(grant.arriving, True))
    return sum(len(grant.arriving) for grant in held)


async def _handle_message(
    request: Any, grant: _Grant, server: str, session_id: str, msg: dict[str, Any]
) -> Any:
    from aiohttp import web

    refusal = await http_rule.held_back(grant, server)
    if refusal is not None:
        if stopping():  # the stop's wake, no verdict: the next daemon's to give
            return _refuse(request, 503)
        return http_rule.refused(request, grant, msg, refusal)
    session = grant.sessions.get(session_id) if session_id else None
    if session_id and (session is None or session_id in grant.rebuilding):
        session = await _rejoin(request, grant, server, session_id)
    if session is None:
        if grant.rejoined and msg.get("method") == "notifications/initialized":
            # Its ``initialize`` was answered by a daemon already stopping, so the gateway
            # never heard of this session. A 404 ends the connect; unanswered, as if that
            # daemon had cut it, the engine connects again (``mcp_reattempt``).
            return _hang_up(request, 503)
        if session_id or msg.get("method") != "initialize":
            return _refuse(request, 404 if grant in _GRANTS.values() else 401, grant)
        if grant not in _GRANTS.values():
            # Revoked while the body was read: make no chat copy no grant would hold.
            return _refuse(request, 401)
        session = _per_chat_session(grant, server) if server in grant.per_chat else None
        if session is None:
            session = await _take_ahead(grant, server)
        if session is None:
            session = await _open_virtual(grant, server)
            if session is None:  # a grant that ended meanwhile is told so, not retried
                return _refuse(request, 503 if grant in _GRANTS.values() else 401)
        if not http_front_handshakes.begin(grant, session, request):
            return _refuse(request, 401)
        if isinstance(msg.get("params"), dict):
            grant.init_params = http_front_carry.kept_init(msg["params"])
            http_front_carry.changed(grant)
    elif session.server != server:
        return _refuse(request, 404, grant)
    if msg.get("method") == "resources/subscribe":
        # Its subscription dies with this daemon: on record before the server has it.
        if not await http_front_carry.end_rebuilds(grant, session.session_id):
            error = {"code": -32603, "message": "not subscribed: gatewayd could not record it"}
            return web.json_response({"jsonrpc": "2.0", "id": msg.get("id"), "error": error})
    if "method" not in msg or "id" not in msg:
        try:
            await session.send(msg)
        except ConnectionError:
            return _refuse(request, 404)
        return web.Response(status=202)
    _STATE["calls"] = calls_in_flight() + 1
    try:
        return await _answer_call(request, grant, session, msg)
    finally:
        _STATE["calls"] = calls_in_flight() - 1


async def _open_virtual(
    grant: _Grant, server: str, session_id: str = ""
) -> Optional[_VirtualSession]:
    """A new shared-server session of *grant*, or ``None`` when it did not open. Rebuilt
    under *session_id*, it has that from the start, so a DELETE meanwhile finds it."""
    if stopping():  # one opened ahead was cut by the stop: the next daemon opens it
        return None
    session = _VirtualSession(grant, server)
    session.session_id = session_id or session.session_id
    try:
        await session.open(_STATE["serve"])
    except (ConnectionError, OSError, ValueError) as exc:
        logger.warning("http MCP session for %s did not open: %s", server, exc)
        return None
    return session


def _engine_init(grant: _Grant) -> Optional[dict[str, Any]]:
    """The params of an ``initialize`` this daemon took from *grant*'s engine process.

    The first live grant of that process found that has one: KAS builds these params
    once per process, so any of its grants gives the same.
    """
    for other in _GRANTS.values():
        same = (other.pid, other.pid_start_id) == (grant.pid, grant.pid_start_id)
        if same and other.init_params is not None:
            return other.init_params
    return None


def _keep(grant: _Grant, session: Any) -> bool:
    """Record *session*, its handshake answered, on *grant*; past the cap one is closed
    (:func:`http_front_handshakes.to_close`).

    False, with *session* closed, when the grant was revoked meanwhile.
    """
    if grant not in _GRANTS.values():
        session.close()
        return False
    grant.sessions[session.session_id] = session
    if grant.opening is not None:
        grant.opening.discard(session)
    grant.opened = True
    while len(grant.sessions) > _session_cap(grant):
        grant.sessions.pop(http_front_handshakes.to_close(grant.sessions)).close()
    return True


async def _rejoin(request: Any, grant: _Grant, server: str, session_id: str) -> Any:
    """The session *session_id* named at the daemon before a restart, rebuilt here.

    Only on a re-granted grant, for a server it serves, from a request naming its
    protocol version: the engine keeps its session id across the restart, and a 404
    makes it reset the server and report the call as maybe not run. The session's own
    ``initialize`` died with that daemon, so the rebuilt one replays one this daemon
    took from the same engine process: on a shared backend with the request's protocol
    version, on a per-chat copy whole (with the request's version only when it names
    none), as a first start of the copy sends it (:func:`_rejoin_init`). The copy's
    record then answers a later ``initialize`` with those same params, which one engine
    process sends from every client; one with other params gets an error from a running
    copy. Neither is handed capabilities the engine did not declare. A
    server request on it reaches only this session. Kiro Crew's own servers, which take
    nothing from it, need none seen. ``None`` when it does not qualify, no such
    ``initialize`` was seen yet, it cannot be resumed as it was (:mod:`http_front_carry`),
    or it takes no handshake: the caller answers as for
    any unknown id. One rebuild per id, which every request naming the id waits for:
    none is served on the session before its handshake is answered.
    """
    pending = grant.rebuilding.get(session_id)
    if pending is None:
        init = None
        if http_front_carry.may_rebuild(grant, server, session_id):
            init = _rejoin_init(request, grant, server)
        if init is None:
            return None
        pending = asyncio.ensure_future(_rebuild(grant, server, session_id, init))
        grant.rebuilding[session_id] = pending
        pending.add_done_callback(lambda _done: grant.rebuilding.pop(session_id, None))
    # Shielded: a request that hangs up does not end the rebuild the others wait for.
    session = await asyncio.shield(pending)
    return session if session is not None and not session.closed else None


def _rejoin_init(request: Any, grant: _Grant, server: str) -> Optional[dict[str, Any]]:
    """The ``initialize`` params a rebuild of *server* on *grant* sends, or ``None``."""
    version = request.headers.get("MCP-Protocol-Version", "")
    if not (grant.rejoined and version and server in grant.registers):
        return None
    from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER

    params = _engine_init(grant)
    managed = {MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS}
    if params is None and server in managed and server in grant.own:
        # Kiro Crew's own servers read nothing of a client's ``initialize`` but the
        # in-flight key the daemon adds itself, so the version is all it needs.
        params = {"capabilities": {}}
    if params is not None and server in grant.per_chat and "protocolVersion" in params:
        # A chat's copy starts on the engine's own handshake, as a first start does, so the
        # record it fills answers the engine's next ``initialize`` (http_per_chat).
        return dict(params)
    return None if params is None else dict(params, protocolVersion=version)


async def _rebuild(grant: _Grant, server: str, session_id: str, init: dict[str, Any]) -> Any:
    """The session for *session_id*, opened and handshaken, or ``None``."""
    if server in grant.per_chat:
        if grant not in _GRANTS.values():
            # Revoked: refused before a copy exists, so nothing is built or started.
            return None
        session = _per_chat_session(grant, server, session_id)
    else:
        session = await _open_virtual(grant, server, session_id)
    if session is None:
        return None
    if http_front_carry.is_ended(grant, session_id):  # deleted while it opened
        session.close()
        return None
    # The grant's from here, so a revoke or the stop ends it while its handshake is out. A
    # per-chat one was refused above if revoked; a shared one revoked while it opened is
    # closed here, and its handshake below then fails.
    http_front_handshakes.begin(grant, session)
    try:
        reply = await session.request(
            {"jsonrpc": "2.0", "id": "rejoin", "method": "initialize", "params": init}
        )
        if "result" in reply and not http_front_carry.same_handshake(grant, session, reply):
            reply = {}
        if "result" in reply:
            await session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    except ConnectionError:
        reply = {}
    # A DELETE meanwhile found no session to close: its mark says so.
    if "result" not in reply or session.closed or http_front_carry.is_ended(grant, session_id):
        session.close()
        return None
    session.asker = None
    _keep(grant, session)
    # A session that closed meanwhile is answered as unknown by :func:`_rejoin`.
    return session


async def _answer_call(request: Any, grant: _Grant, session: Any, msg: dict[str, Any]) -> Any:
    """The HTTP answer to one request on *session*: plain JSON, or an SSE stream if held."""
    from aiohttp import web

    arriving = (session.server, request.headers.get("Mcp-Session-Id", ""), id_key(msg.get("id")))
    msg = naming_limit(msg, session.server in grant.own)
    call = asyncio.ensure_future(_answer(session, msg, grant.arriving, arriving))
    opens = http_front_handshakes.is_out(grant, session)
    if msg.get("method") == "initialize":
        note = http_front_handshakes.answered if opens else http_front_carry.note_answered
        call.add_done_callback(functools.partial(note, grant, session))
    plain = _ANSWER_AS_JSON_SECS
    if msg.get("method") == "tools/call":
        plain = min(plain, _CALL_AS_JSON_SECS)
    elif msg.get("method") in CONNECT_METHODS:
        plain = _CONNECT_AS_JSON_SECS
    done, _ = await asyncio.wait({call}, timeout=plain)
    # Not kept yet when its handshake is held: its client learns the id from these headers.
    named = session.session_id in grant.sessions or http_front_handshakes.is_out(grant, session)
    headers = {"Mcp-Session-Id": session.session_id} if named else {}
    if done:
        if isinstance(call.exception(), ConnectionError):
            return _refuse(request, 503)  # stopping: closed unanswered, for the next daemon
        return web.json_response(http_front_handshakes.told(msg, call), headers=headers)
    # A held call (an unanswered question, a long wait): the client's HTTP stack ends a
    # request that sends no response headers within its own timeout (300 s in KAS's
    # fetch), so the answer goes as an SSE stream: headers now, keepalives, the message.
    sse = {"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
    response = web.StreamResponse(headers={**sse, **headers})
    try:
        # Names the call, so its client asks the next daemon for it if this one dies.
        opening = call_event(msg.get("id"))
        there = await _sent(response.prepare(request)) and await _sent(response.write(opening))
        while there and not (await asyncio.wait({call}, timeout=_SSE_KEEPALIVE_SECS))[0]:
            there = await _sent(response.write(b": keepalive\n\n"))
        if there:
            answer = json.dumps(http_front_handshakes.told(msg, call)).encode("utf-8")
            await _sent(response.write(b"event: message\ndata: " + answer + b"\n\n"))
    finally:
        # Still waited for: the client went away, and nobody reads this answer, as with a
        # JSON reply it hung up on. The call itself is not cancelled in the backend.
        call.cancel()
    return response


async def _answer(
    session: "_VirtualSession",
    msg: dict[str, Any],
    arriving: dict[tuple[str, str, str], bool],
    key: tuple[str, str, str],
) -> dict[str, Any]:
    """The JSON-RPC answer to *msg*, or, when its session ended, that it may have run.

    Here it stops arriving (``_Grant.arriving``): from the next line on the session holds
    it, and a cancel finds it there.
    """
    msg = await naming_sent_file(session, msg)
    if arriving.pop(key, False):
        error = {"code": -32603, "message": "request cancelled"}
        return {"jsonrpc": "2.0", "id": msg.get("id"), "error": error}
    try:
        return await session.request(msg)
    except ConnectionError:
        if leaves_to_next_daemon(msg.get("method")):
            raise  # it changed nothing: the engine connects again (``mcp_reattempt``)
        error = {"code": -32603, "message": f"the MCP session ended, so {OUTCOME_UNKNOWN}"}
        return {"jsonrpc": "2.0", "id": msg.get("id"), "error": error}


async def _handle_delete(request: Any) -> Any:
    from aiohttp import web

    grant = await _authorized_or_held(request)
    if grant is None or _STATE.get("stopping"):
        return _refuse(request, 401)
    session_id, server = request.headers.get("Mcp-Session-Id", ""), request.match_info.get("server")
    held = grant.sessions.get(session_id)
    if held is not None and held.server != server:
        return web.Response(status=200)
    # On record before it is answered: no daemon, this one included, may rebuild it. A
    # grant's first daemon rebuilds none, so an id it does not hold is over already.
    if held is not None or grant.rejoined:
        if not await http_front_carry.end_rebuilds(grant, session_id):
            return _refuse(request, 500)  # nothing closed: a retry has it to write again
    # Looked up again: a rebuild under way may have kept it meanwhile.
    session = grant.sessions.get(session_id)
    if session is not None:
        session.close()
    for pending in [s for s in grant.opening or () if s.session_id == session_id]:
        pending.close()  # its rebuild hangs up, at the spawn gate or in its handshake
    return web.Response(status=200)


async def start(
    serve: ServeVirtual,
    sock: socket.socket,
    backend_up: Optional[Callable[[dict[str, Any]], bool]] = None,
    retreated: Optional[Callable[[dict[str, Any]], bool]] = None,
    attested: Optional[Callable[[dict[str, Any]], Awaitable[bool]]] = None,
) -> int:
    """Serve granted sessions on *sock*, the listener the gateway handed. Returns the port.

    *backend_up* answers, without waiting, whether the backend a Register frame
    would attach to is already up (:func:`_backend_up`); *attested* whether one under one
    of Kiro Crew's own names is that server (:func:`_own_servers`).
    """
    from aiohttp import web

    from kiro_crew.dashboard.slowloris import build_hardened_runner

    app = web.Application(client_max_size=_MAX_BODY_BYTES)
    app.router.add_post("/mcp/{server}", _handle_post)
    app.router.add_get("/mcp/{server}", _handle_get, allow_head=False)
    app.router.add_delete("/mcp/{server}", _handle_delete)
    # The dashboard's hardened runner: a connection that has not finished a
    # request's headers within its bound is closed, and an idle keep-alive one too.
    runner = build_hardened_runner(
        app,
        access_log=None,
        max_headers=_MAX_HEADERS,
        max_field_size=_MAX_FIELD_SIZE,
        max_line_size=_MAX_LINE_SIZE,
        shutdown_timeout=_STOP_SECS,
    )
    await runner.setup()
    _cap_connections(runner.server)
    await http_front_accept.site(runner, sock).start()
    port = int(sock.getsockname()[1])
    _STATE.update(port=port, runner=runner, serve=serve, backend_up=backend_up, retreated=retreated)
    _STATE["attested"] = attested
    from kiro_crew.mcp_gateway import http_session

    # The re-grant window, bounded by the gateway's own wait for a grant frame.
    _STATE.update(
        stopping=False,
        drain_port=0,
        sock=sock,
        regrant_done=False,
        regrant_until=time.monotonic() + http_session._GRANT_TIMEOUT_SECS,
        held={},
        regrant_last=time.monotonic() + _REGRANT_WINDOW_MAX_SECS,
    )
    _STATE["sweep"] = asyncio.ensure_future(_sweep_loop())
    logger.info("http MCP endpoint listening on %s:%d", LOOPBACK, port)
    return port
