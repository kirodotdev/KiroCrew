"""Hand a KAS session its shared MCP servers as loopback HTTP, not stub processes.

The gateway side of :mod:`kiro_crew.mcp_gateway.http_front`. For one session it
mints a token of its own (never the stub token, which rides an ``env`` pair that
``/proc`` shows to the operator's uid), asks gatewayd to grant it for the
session's broker stubs (the servers main's sharing rule stubbed for its agent),
and replaces each stub the answer lists as served with an ``http`` element
carrying the token in an ``Authorization`` header. A stub not listed stays.

Where the token is: in this process's memory and KAS's (an http element's headers);
never in an env, an argv or a file (KAS keeps those headers out of its session files).
Any process of the same OS user that can read another's memory (``/proc/<pid>/mem``
under ``kernel.yama.ptrace_scope`` 0) can read it, as it can read anything else of
that user's: the same user is trusted here.

Anything short of a grant -- no daemon, an older daemon, a refusal, a timeout --
returns the elements unchanged, so the session keeps its stubs and nothing is
lost but the memory.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import functools
import json
import logging
import secrets
import time
from typing import Any, Awaitable, Callable, Optional, TypeVar
from urllib.parse import quote

from kiro_crew.call_origin import ORIGIN_ENV
from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_caller import ORIGIN_CONDUCTOR, ORIGIN_PERSON
from kiro_crew.mcp_gateway import http_listener, http_rule, transport
from kiro_crew.mcp_gateway.claim import build_claim_frame
from kiro_crew.mcp_gateway.hashing import expand_stub_flags
from kiro_crew.mcp_gateway.http_front_carry import SESSIONS_FIELD
from kiro_crew.mcp_gateway.http_rule import FRONT_RULE_VERSION
from kiro_crew.start_priority import START_PRIORITY_ENV, StartPriority

logger = logging.getLogger(__name__)

STUB_MODULE = "kiro_crew.mcp_gateway.stub"
_GRANT_TIMEOUT_SECS = 10.0
#: How long a turn waits to hear whether its session's stubs could leave (:func:`ready_on_front`).
_READY_TIMEOUT_SECS = 2.0
#: Most a session start waits for the next gatewayd (:func:`_start_grant`): a restart takes
#: about 2 s, and longer after a few in a row.
_DAEMON_WAIT_SECS = 10.0
#: How often it asks meanwhile.
_DAEMON_LOOK_SECS = 0.25
_TOKEN_BYTES = 32
#: The longest answer read from the daemon: every engine's handshake params come in one
#: line (:func:`keep_handshakes`), each of them up to ``per_chat_record``'s bound.
_ANSWER_LIMIT_BYTES = 64 * 1024 * 1024
_CONTROL_PLANE = frozenset({MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS})
#: The callback path in a front element's pinned ``oauth.redirectUri`` (KAS's own
#: default path for a callback it chooses).
_OAUTH_CALLBACK_PATH = "/kiro-mcp/oauth/callback"


def _env_value(element: Any, name: str) -> str:
    """The value *element*'s ACP ``env`` array gives *name*, or ``""``."""
    env = element.get("env") if isinstance(element, dict) else None
    for e in env if isinstance(env, list) else ():
        if isinstance(e, dict) and e.get("name") == name:
            return str(e.get("value") or "")
    return ""


def _waited_on_by_a_person(element: Any) -> bool:
    """Whether *element* names a start a person waited on (``attach_stub_start_priority``)."""
    return _env_value(element, START_PRIORITY_ENV) == StartPriority.FOREGROUND.value


def _waited(element: dict[str, Any]) -> bool:
    """Whether the engine holds the session's start for this server (``waitForReady``)."""
    meta = element.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    return True in (
        element.get("waitForReady"),
        kiro.get("waitForReady") if isinstance(kiro, dict) else None,
    )


def _stub_argv(element: Any) -> list[str] | None:
    """The stub's own argv when *element* is a broker stub an http element can stand for.

    A ``--refuse`` stub starts nothing and lists no tools, which an http element
    cannot say, so it stays.
    """
    if not isinstance(element, dict) or not element.get("name"):
        return None
    args = element.get("args")
    if not isinstance(args, list) or STUB_MODULE not in args:
        return None
    at = args.index(STUB_MODULE)
    if at == 0 or args[at - 1] != "-m":
        return None
    argv = [str(a) for a in args[at + 1 :]]
    try:
        # The rewriter carries the flags in one envelope token, which its process expands.
        refuses = "--refuse" in expand_stub_flags(argv)
    except ValueError:
        refuses = False  # gatewayd reads the same envelope and refuses the grant
    return None if refuses else argv


def http_element(element: dict[str, Any], port: int, token: str) -> dict[str, Any]:
    """The ``http`` session element that replaces stub *element*.

    It pins the engine's OAuth callback to the front's own port
    (``_meta.kiro.oauth.redirectUri``). KAS otherwise binds a loopback listener on
    port 0 for every http element it connects and holds it for the connection's
    life, 15 local ports a session with sharing on; with a pin it binds only when a
    browser sign-in starts. While the gateway lives, such a sign-in cannot listen
    on this port: the gateway holds it, and the front answers no registration.
    What is left once the gateway and gatewayd are gone: security.md, "MCP HTTP
    endpoint for a session's shared servers".
    """
    name = str(element["name"])
    out: dict[str, Any] = {
        "type": "http",
        "name": name,
        # One path segment whatever the name holds (``@org/server``); the front's
        # router hands its handlers the name decoded.
        "url": f"http://127.0.0.1:{port}/mcp/{quote(name, safe='')}",
        "headers": [{"name": "Authorization", "value": f"Bearer {token}"}],
    }
    for key in ("timeout", "timeoutMs"):
        # The server's declared connect budget, which the KAS pin reads off
        # the element (``kas_legacy_negotiation._pin_legacy_negotiation``) as off its stub.
        if key in element:
            out[key] = element[key]
    meta = element.get("_meta")
    meta = dict(meta) if isinstance(meta, dict) else {}
    kiro = meta.get("kiro")
    meta["kiro"] = {
        **(kiro if isinstance(kiro, dict) else {}),
        "oauth": {"redirectUri": f"http://127.0.0.1:{port}{_OAUTH_CALLBACK_PATH}"},
    }
    out["_meta"] = meta
    return out


class _Granted:
    """One live grant as the gateway sent it, to send again to a restarted gatewayd."""

    def __init__(self, socket_path: str, frame: dict[str, Any], port: int, daemon_pid: int) -> None:
        self.socket_path = socket_path
        self.frame = frame
        self.port = port
        self.daemon_pid = daemon_pid
        #: The organization-rule verdict gatewayd last answered for (``http_rule``): one
        #: that differs from the frame's is sent again at the next pass.
        self.rule_taken: Any = frame.get("rule")
        #: Set by :func:`serve_over_http`: read by :func:`claim_may_wait`.
        self.claim_may_wait = False
        #: When it was granted, and whether its start then took longer than the front
        #: holds a request for the organization rule: set and read by :mod:`http_rule`.
        self.granted_at = time.monotonic()
        self.start_outlasted_rule_wait = False
        #: When its re-grant last ran out of time, 0 for never: it then goes last.
        self.stalled_at = 0.0


#: stub session token -> its live grant. Ended by :func:`revoke_http_session`; a
#: session whose process is gone is dropped at the next re-grant.
_GRANTED: dict[str, _Granted] = {}


def served_on_front(stub_session_token: str, server: str) -> bool:
    """Whether *server* is granted on the front to the session holding *stub_session_token*."""
    granted = _GRANTED.get(stub_session_token)
    return granted is not None and server in granted.frame.get("servers", ())


def granted_frame(stub_session_token: str) -> dict[str, Any]:
    """The frame of the live grant held under *stub_session_token*, or ``{}``."""
    granted = _GRANTED.get(stub_session_token)
    return granted.frame if granted is not None else {}


def grant_lost(stub_session_token: str) -> bool:
    """Whether the start running here was granted and *stub_session_token* holds no grant.

    True for a session that never held one too: the caller knows whether it did.
    """
    return bool(_START_GRANTS.get()) and stub_session_token not in _GRANTED


def claim_may_wait(stub_session_token: str) -> bool:
    """Whether nothing of this session waits for its claim on a restarted gatewayd.

    True only for a live grant of a session that is not confined, whose start kept no
    stub and whose servers are all Kiro Crew's control plane, which takes its caller
    from the grant. A stub's identity, a confinement and the folder a third-party
    server's paths are scoped to reach a restarted daemon only by the claim.
    """
    granted = _GRANTED.get(stub_session_token)
    return granted is not None and granted.claim_may_wait


#: socket path -> the daemon pid :func:`keep_handshakes` last heard from, and the number
#: of the last change it named: the next ask is answered with what changed since.
_HEARD: dict[str, tuple[int, int]] = {}
#: The pause between two asks of :func:`_follow_handshakes`.
_FOLLOW_GAP_SECS = 1.0
#: How long it goes on after the last grant or change: past one liveness interval (30 s).
_FOLLOW_SECS = 35.0
_follow_clock = time.monotonic
#: socket path -> its asks between pongs, and when they end.
_FOLLOWING: dict[str, asyncio.Task[None]] = {}
_FOLLOW_UNTIL: dict[str, float] = {}
#: socket path -> the daemon pid told its first re-grant pass is over.
_PASS_TOLD: dict[str, int] = {}

#: The stub tokens the session start running in this context was granted for
#: (:func:`revoke_on_failed_start`); ``None`` outside one.
_START_GRANTS: contextvars.ContextVar[Optional[list[str]]] = contextvars.ContextVar(
    "http_start_grants", default=None
)
#: The stub tokens the session start running here sent a grant for, noted before its
#: answer: gatewayd may apply a grant whose answer timed out or was cancelled.
_START_SENT: contextvars.ContextVar[Optional[list[str]]] = contextvars.ContextVar(
    "http_start_sent", default=None
)
#: The sessions the running start registered, each with its handle (:func:`_close_noted`).
_START_NOTED: contextvars.ContextVar[Optional[list[tuple[str, Any]]]] = contextvars.ContextVar(
    "kirocrew_http_start_noted", default=None
)


def stands_for_stub(element: Any) -> bool:
    """Whether *element* is an ``http`` element this gateway built in place of a broker stub.

    Read by ``acp.mcp_start_wait``, so a session start treats it exactly as it treats
    the stub it replaced. Known by its ``Authorization`` token: minted here for one
    session (:func:`serve_over_http`) and held only in memory, so no server's own
    config can name it. An element under a revoked grant is not one any more.
    """
    if not isinstance(element, dict) or element.get("type") != "http":
        return False
    headers = element.get("headers")
    bearer = ""
    for h in headers if isinstance(headers, list) else ():
        if isinstance(h, dict) and h.get("name") == "Authorization":
            bearer = str(h.get("value") or "")
    if not bearer.startswith("Bearer "):
        return False
    token = bearer[len("Bearer ") :]
    return bool(token) and any(g.frame.get("token") == token for g in _GRANTED.values())


async def _ask(socket_path: str, frame: dict[str, Any]) -> Any:
    """The daemon's answer to one control frame (``{}`` when it sent none)."""
    reader, writer = await transport.connect(socket_path, limit=_ANSWER_LIMIT_BYTES)
    try:
        writer.write(json.dumps(frame).encode("utf-8") + b"\n")
        await writer.drain()
        raw = await reader.readline()
    except BaseException:
        # A close would wait to flush what a daemon that stopped reading never takes, and
        # the caller's time bound, which is what ended this, would not end that wait.
        writer.transport.abort()
        raise
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return json.loads(raw.decode("utf-8")) if raw else {}


async def send_listener_again(socket_path: str, daemon_pid: object) -> None:
    """Send the front's listener to a daemon that says it has none (Windows).

    The hand-over at its spawn failed, and the sessions that hold the front's URL wait on
    that listener. One that does not take it is sent it again on its next pong.
    """
    data = await asyncio.to_thread(http_listener.duplicate_for, socket_path, daemon_pid)
    if data is None:
        return
    frame = {"type": "http_listener", "share": base64.b64encode(data).decode("ascii")}
    try:
        answer = await asyncio.wait_for(_ask(socket_path, frame), _GRANT_TIMEOUT_SECS)
    except (OSError, ValueError, asyncio.TimeoutError) as exc:
        answer = type(exc).__name__
    logger.warning("gatewayd had no HTTP listener; it was sent one: %s", answer)


async def _grant(
    socket_path: str, frame: dict[str, Any]
) -> tuple[int, int, list[str] | None, list[str]]:
    """``(port, daemon_pid, served, per_chat)`` of the grant, or ``(0, 0, [], [])``.

    ``ConnectionError`` from a daemon that closed unanswered or whose front is not serving: a session start keeps
    its stubs, and a re-grant keeps its record for the next pass.

    ``served`` is ``None`` from a daemon whose answer names no list; it served the
    control plane only. ``per_chat`` names the served servers that run one copy per
    chat (``http_per_chat``); empty from a daemon that names none. A daemon whose
    answer does not name the organization rule's gate (``http_rule``) serves the
    control plane only: no server that is not Kiro Crew's reaches a front that would
    serve it whatever the rule says.
    """
    answer = await _ask(socket_path, frame)
    if answer == {}:
        raise ConnectionError("gatewayd closed the grant's connection unanswered")
    if isinstance(answer, dict) and answer.get("type") == "http-granted":
        port = answer.get("port")
        daemon_pid = answer.get("daemon_pid")
        served = answer.get("served")
        per_chat = answer.get("per_chat")
        if answer.get("rule_gate") != FRONT_RULE_VERSION:
            served = (
                [n for n in served if n in _CONTROL_PLANE] if isinstance(served, list) else None
            )
            per_chat = []
        if isinstance(port, int) and 0 < port < 65536:
            return (
                port,
                daemon_pid if type(daemon_pid) is int else 0,
                [str(n) for n in served] if isinstance(served, list) else None,
                [str(n) for n in per_chat] if isinstance(per_chat, list) else [],
            )
    reason = answer.get("reason") if isinstance(answer, dict) else None
    if reason == "no listener":
        # The daemon answers before its front serves, or after it stopped: not a verdict.
        raise ConnectionError("gatewayd's HTTP front is not serving")
    logger.info("http MCP grant not given (%s); the session keeps its stubs", reason)
    return 0, 0, [], []


async def _start_grant(
    socket_path: str, frame: dict[str, Any]
) -> tuple[int, int, list[str] | None, list[str]]:
    """:func:`_grant` for a session start; while gatewayd is away it waits for the next one.

    A start that kept its stubs then would run Kiro Crew's own servers under the engine,
    which holds other chats too. Such a server cannot tell which chat calls it and refuses
    every call, in the first turn at least (``acp.front_upgrade_fabric``). One wait per
    absent daemon: the starts after it keep their stubs at once.
    """
    loop = asyncio.get_running_loop()
    began = loop.time()
    waited = False
    while True:
        try:
            answer = await asyncio.wait_for(_grant(socket_path, frame), _GRANT_TIMEOUT_SECS)
        except (ConnectionError, FileNotFoundError):
            if not http_listener.next_daemon_due(socket_path):
                raise
            if loop.time() - began >= _DAEMON_WAIT_SECS:
                http_listener.note_missed(socket_path)
                raise
        else:
            if waited:
                logger.info("http MCP grant waited %.1fs for gatewayd", loop.time() - began)
            return answer
        waited = True
        await asyncio.sleep(_DAEMON_LOOK_SECS)


class KeptStubs:
    """The stubs a session runs for servers the front could serve, as its start left them."""

    def __init__(self, socket_path: str, pid: int, servers: dict[str, list[str]]) -> None:
        self.socket_path = socket_path
        self.pid = pid
        self.servers = servers
        #: Whether the session called a server not Kiro Crew's own since that start.
        self.called = False
        #: What gatewayd would serve when a move was last tried and changed nothing.
        self.tried: frozenset[str] = frozenset()
        #: Whether the re-send this turn makes is a move, not a config change.
        self.moving = False


#: stub session token -> the stubs its session kept. Dropped at the session's end; past the
#: bound the oldest goes (an engine that died ends its sessions with no such end).
_KEPT_STUBS: dict[str, KeptStubs] = {}
_MAX_KEPT_STUBS = 4096


def kept_stubs(stub_session_token: str) -> Optional[KeptStubs]:
    """The stubs the session holding *stub_session_token* runs though the front could serve them."""
    return _KEPT_STUBS.get(stub_session_token)


def kept_stubs_of(runtime: Any, session_id: Any) -> Optional[KeptStubs]:
    """:func:`kept_stubs` of the session *runtime* serves as *session_id*."""
    tokens = getattr(runtime, "__dict__", {}).get(_SESSION_STUB_TOKENS)
    if not _KEPT_STUBS or not tokens or not isinstance(session_id, str):
        return None
    return _KEPT_STUBS.get(tokens.get(session_id, ""))


def servers_cut_lately(runtime: Any, session_id: str, within: float) -> frozenset[str]:
    """The servers gatewayd serves that session, when it was cut in the last *within* seconds.

    On the front or through a stub the session kept; none when no restart is that recent
    (``http_listener.cut_ago``).
    """
    tokens = getattr(runtime, "__dict__", {}).get(_SESSION_STUB_TOKENS) or {}
    stub = tokens.get(session_id, "")
    granted, kept = _GRANTED.get(stub), _KEPT_STUBS.get(stub)
    names: set[str] = set()
    if granted is not None and http_listener.cut_ago(granted.socket_path) < within:
        names.update(granted.frame.get("servers", ()))
    if kept is not None and http_listener.cut_ago(kept.socket_path) < within:
        names.update(kept.servers)
    return frozenset(names)


def kept_stubs_called(runtime: Any, session_id: str) -> list[KeptStubs]:
    """The kept stubs a server call of *session_id* counts for: its own session's and those
    of the chat on *runtime* whose copies of the servers it uses."""
    handles = getattr(runtime, "__dict__", {}).get(_SESSION_HANDLES) or {}
    if not _KEPT_STUBS:
        return []
    sessions = [session_id]
    if key := getattr(handles.get(session_id), "_session_key", ""):
        from kiro_crew.agent_sdk.kas_mcp_sessions import scope_owner

        if (owner := scope_owner(key)) != key:
            sessions += [s for s, h in handles.items() if getattr(h, "_session_key", "") == owner]
    return [kept for one in sessions if (kept := kept_stubs_of(runtime, one)) is not None]


async def ready_on_front(kept: KeptStubs) -> list[str]:
    """Which of *kept*'s servers a grant sent now would serve; none when no daemon says so."""
    if not http_listener.held_port(kept.socket_path):
        return []
    frame = {"type": "http_grant", "ready": True, "pid": kept.pid, "caller": {}}
    try:
        answer = await asyncio.wait_for(
            _ask(kept.socket_path, {**frame, "servers": kept.servers}), _READY_TIMEOUT_SECS
        )
    except (OSError, ValueError, asyncio.TimeoutError):
        return []
    ready = answer.get("ready") if isinstance(answer, dict) else None
    return [str(n) for n in ready] if isinstance(ready, list) else []


async def serve_over_http(
    socket_path: str,
    pid: int,
    session_key: str,
    stub_session_token: str,
    entries: list[dict[str, Any]],
    launch: dict[str, Any] | None = None,
    confined: bool = False,
    work_dir: str = "",
) -> list[dict[str, Any]]:
    """:func:`_serve_over_http`, noting the stubs it kept (:func:`kept_stubs`)."""
    out = await _serve_over_http(
        socket_path, pid, session_key, stub_session_token, entries, launch, confined, work_dir
    )
    could = _front_servers(entries, confined)
    kept = {e["name"]: could[e["name"]] for e in out if _stub_argv(e) and e["name"] in could}
    if kept and socket_path and stub_session_token:
        _KEPT_STUBS[stub_session_token] = KeptStubs(socket_path, pid, kept)
        while len(_KEPT_STUBS) > _MAX_KEPT_STUBS:
            del _KEPT_STUBS[next(iter(_KEPT_STUBS))]
    return out


def _front_servers(entries: list[dict[str, Any]], confined: bool) -> dict[str, list[str]]:
    """The stub argv of each of *entries* the front may serve, by server name."""
    from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

    # A confined session's stubs carry the per-chat mark (``session_confinement``):
    # only Kiro Crew's own control plane reaches the gateway; every other server
    # stays a stub and runs per chat inside the session's sandbox, as on main. So does
    # one that declares ``waitForReady``: the engine names the session's rule only once
    # that server is ready (``http_rule``).
    return {
        e["name"]: argv
        for e in entries
        if (argv := _stub_argv(e)) is not None
        and e["name"] not in (".", "..")  # every client folds these out of the URL
        and (
            e["name"] in _CONTROL_PLANE
            # The engine answers ``session/new`` only once a waited server is up, and the
            # front serves a third-party one only under the session's rule, which is
            # bound to the grant by that answer (``http_rule``): each would wait for the other.
            or not (confined or _waited(e) or _env_value(e, PER_CHAT_ENV) == "1")
        )
    }


async def _serve_over_http(
    socket_path: str,
    pid: int,
    session_key: str,
    stub_session_token: str,
    entries: list[dict[str, Any]],
    launch: dict[str, Any] | None = None,
    confined: bool = False,
    work_dir: str = "",
) -> list[dict[str, Any]]:
    """*entries* with each stub gatewayd serves as an ``http`` element, when granted.

    *confined* is the session's own confinement (``crew_placement.session_confined``),
    for a runtime whose tier confines it with no per-chat mark on its stubs.

    *work_dir* is the session's folder, as its claim carries it: gatewayd scopes a
    third-party server's calls to it even when the claim was not applied, and the
    re-grant after a restart replays it.

    *launch* is the session engine's launch object (``per_chat_copy.launch_wire``),
    sent by a KAS session only: with it gatewayd may serve a server it keeps one
    copy per chat on the front too, and start that copy at the chat's first call.
    Its values cross only in this frame, to the daemon serving the held socket.
    """
    servers = _front_servers(entries, confined)
    if not servers or not socket_path or not session_key or pid <= 1:
        return entries
    held = http_listener.held_port(socket_path)
    if not held:
        # No listener this gateway holds for that daemon: a token there could be
        # honoured on a port that was once free. The session keeps its stubs.
        return entries
    token = secrets.token_hex(_TOKEN_BYTES)
    loop = asyncio.get_running_loop()
    frame = await loop.run_in_executor(
        None, build_claim_frame, pid, session_key, None, stub_session_token, work_dir
    )
    frame.update(type="http_grant", token=token, servers=servers)
    # Noted before the answer: a start that fails after a timed-out or cancelled
    # grant revokes it too. gatewayd refuses a grant that lands after its revoke.
    sent = _START_SENT.get()
    if sent is not None and stub_session_token:
        sent.append(stub_session_token)
    if launch is not None:
        frame["launch"] = launch
    if any(_waited_on_by_a_person(e) for e in entries):
        frame["caller"]["origin"] = ORIGIN_PERSON
    elif any(_env_value(e, ORIGIN_ENV) == ORIGIN_CONDUCTOR for e in entries):
        frame["caller"]["origin"] = ORIGIN_CONDUCTOR
    try:
        port, daemon_pid, served, per_chat = await _start_grant(socket_path, frame)
    except (OSError, ValueError, asyncio.TimeoutError) as exc:
        logger.info("http MCP grant failed (%s); the session keeps its stubs", type(exc).__name__)
        return entries
    if not port:
        return entries
    if port != held or daemon_pid != http_listener.serving_daemon(socket_path):
        # Not the daemon serving our socket: nothing is converted, so the token
        # is never sent anywhere.
        logger.warning("http MCP grant came from a daemon not serving this gateway's socket")
        return entries
    names = set(servers) & (set(served) if served is not None else _CONTROL_PLANE)
    if not names:
        return entries
    out = [
        http_element(e, port, token) if isinstance(e, dict) and e.get("name") in names else e
        for e in entries
    ]
    if stub_session_token:
        # A re-grant names only what this session holds as http elements.
        regrant = dict(
            frame,
            servers={n: servers[n] for n in servers if n in names},
            per_chat_names=sorted(set(per_chat) & names),
            **{SESSIONS_FIELD: {}},
        )
        record = _GRANTED[stub_session_token] = _Granted(socket_path, regrant, port, daemon_pid)
        minted = _START_GRANTS.get()
        if minted is not None:
            minted.append(stub_session_token)
        kept_a_stub = any(isinstance(e, dict) and STUB_MODULE in (e.get("args") or ()) for e in out)
        _follow(socket_path)
        record.claim_may_wait = names <= _CONTROL_PLANE and not (kept_a_stub or confined)
    return out


#: The runtime attribute mapping a session id to its stub token, for revocation.
_SESSION_STUB_TOKENS = "_http_grant_stub_tokens"
#: The runtime attribute mapping a session id to its handle, whose session key a warm
#: claim can change (:func:`kept_stubs_called`).
_SESSION_HANDLES = "_http_session_handles"
#: Revocations in flight, so the loop keeps a reference to each until it lands.
_REVOKES: set[asyncio.Task[Any]] = set()
#: stub session token -> the socket its revoke goes to, oldest first: every revoke no
#: gatewayd has taken yet. A revoke that met a full accept queue, timed out, was refused
#: or found no daemon is sent again before the next re-grant pass sends any grant
#: (:func:`regrant_after_restart`, on each liveness pong and after each spawn), so it
#: reaches the live daemon or the next one; ``http-revoked`` forgets it.
_UNREVOKED: dict[str, str] = {}
#: The most revokes kept unanswered, the oldest dropped first (``http_front._MAX_GRANTS``).
_MAX_UNREVOKED = 65536


def note_http_session(
    runtime: Any,
    session_id: str,
    stub_session_token: str,
    handle: Any = None,
    sent_at: float | None = None,
) -> None:
    """Remember *session_id*'s stub token on *runtime*, to revoke its grant at its end.

    With the runtime fabric off no grant is minted, so nothing is noted and a session's
    end sends gatewayd no revoke, as on main."""
    if not session_id or not runtime_fabric_on():
        return
    if handle is not None:
        runtime.__dict__.setdefault(_SESSION_HANDLES, {})[session_id] = handle
        if (started := _START_NOTED.get()) is not None:
            started.append((session_id, handle))
    if not stub_session_token:
        return
    tokens = runtime.__dict__.setdefault(_SESSION_STUB_TOKENS, {})
    tokens[session_id] = stub_session_token
    # The session's verdict under the organization's sandbox rule, from the frames
    # its start received, goes to gatewayd with the grant's stub token.
    http_rule.bind(runtime, session_id, stub_session_token, sent_at)


def revoke_http_session(runtime: Any, session_id: str) -> None:
    """End the HTTP grant *session_id* holds in gatewayd, without waiting for it.

    A grant otherwise outlives its session until its engine exits, holding a place
    in gatewayd's table and the sessions opened for it (final review I1).
    """
    tokens = getattr(runtime, "__dict__", {}).get(_SESSION_STUB_TOKENS)
    stub = tokens.pop(session_id, "") if isinstance(tokens, dict) else ""
    (getattr(runtime, "__dict__", {}).get(_SESSION_HANDLES) or {}).pop(session_id, None)
    _GRANTED.pop(stub, None)
    _KEPT_STUBS.pop(stub, None)
    http_rule.forget(runtime, session_id)
    _send_revoke(runtime, stub)


def _revoke_unnoted(runtime: Any, stub_session_token: str) -> None:
    """End *stub_session_token*'s grant unless a session of *runtime* holds it."""
    tokens = getattr(runtime, "__dict__", {}).get(_SESSION_STUB_TOKENS)
    if isinstance(tokens, dict) and stub_session_token in tokens.values():
        return
    _GRANTED.pop(stub_session_token, None)
    _KEPT_STUBS.pop(stub_session_token, None)
    _send_revoke(runtime, stub_session_token)


def _revoke_all_unnoted(runtime: Any, stubs: list[str]) -> None:
    for stub in stubs:
        _revoke_unnoted(runtime, stub)


async def _close_noted(runtime: Any, noted: list[tuple[str, Any]]) -> None:
    """Close, with its record kept, each session of *noted* that a failed start left
    registered: a resume stopped after its answer has no holder. That ends its grant too."""
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_SESSION_EVICTION
    from kiro_crew.agent_sdk.kas_mcp_sessions import close_left

    held = getattr(runtime, "__dict__", {}).get(_SESSION_HANDLES) or {}
    if getattr(runtime, "acp_backend", None) in ACP_BACKENDS_SESSION_EVICTION:
        for sid, handle in noted:
            if held.get(sid) is handle:
                await asyncio.shield(close_left(runtime, sid, handle._session_key or ""))


_Start = TypeVar("_Start", bound=Callable[..., Awaitable[Any]])


def revoke_on_failed_start(start: _Start) -> _Start:
    """Wrap a session start so a grant it was given ends when the start fails.

    The grant is sent before ``session/new`` and noted under the session's id only
    once the start succeeds (:func:`note_http_session`), so a start that fails or is
    cancelled leaves a grant no session end revokes, with the sessions gatewayd
    opened ahead for it. Every grant the start sent is revoked, answered or not. A
    start handed to a late-start collector (``AcpSessionStartTimeout.collector``) is
    ended when that collector settles, unless the session it adopted noted it.
    """

    @functools.wraps(start)
    async def wrapper(runtime: Any, *args: Any, **kwargs: Any) -> Any:
        minted: list[str] = []
        sent: list[str] = []
        noted: list[tuple[str, Any]] = []
        reset = _START_GRANTS.set(minted)
        reset_sent = _START_SENT.set(sent)
        reset_noted = _START_NOTED.set(noted)
        try:
            return await start(runtime, *args, **kwargs)
        except BaseException as exc:
            task = getattr(getattr(exc, "collector", None), "_task", None)
            if isinstance(task, asyncio.Future):
                task.add_done_callback(lambda _t: _revoke_all_unnoted(runtime, sent))
            else:
                _revoke_all_unnoted(runtime, sent)
                await _close_noted(runtime, noted)
            raise
        finally:
            _START_NOTED.reset(reset_noted)
            _START_SENT.reset(reset_sent)
            _START_GRANTS.reset(reset)

    # Name the wrapper's code after the method, as the start's other wrappers do
    # (``mcp_reattempt.retried_over_loopback``): a coroutine's repr prints it.
    code = wrapper.__code__  # type: ignore[attr-defined]
    if hasattr(code, "co_qualname"):
        wrapper.__code__ = code.replace(  # type: ignore[attr-defined]
            co_name=start.__name__, co_qualname=start.__code__.co_qualname  # type: ignore[attr-defined]
        )
    return wrapper  # type: ignore[return-value]


def _send_revoke(runtime: Any, stub: str) -> None:
    """Send gatewayd the revoke of *stub*'s grants, without waiting for it."""
    _spawn_revoke(getattr(runtime, "_mcp_gateway_socket", "") or "", stub)


def _spawn_revoke(socket_path: str, stub: str) -> None:
    """Note *stub*'s revoke as owed (:data:`_UNREVOKED`) and send it, without waiting."""
    if not stub or not socket_path:
        return
    _UNREVOKED.pop(stub, None)
    _UNREVOKED[stub] = socket_path
    while len(_UNREVOKED) > _MAX_UNREVOKED:
        del _UNREVOKED[next(iter(_UNREVOKED))]
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # sent before the next re-grant pass
    task = loop.create_task(_deliver_revoke(socket_path, stub))
    _REVOKES.add(task)
    task.add_done_callback(_REVOKES.discard)


async def _deliver_revoke(socket_path: str, stub: str) -> bool:
    """Send *stub*'s owed revoke once; whether a daemon took it (then it is forgotten)."""
    try:
        await _revoke(socket_path, stub)
    except (OSError, ValueError, asyncio.TimeoutError):
        logger.debug("http MCP revoke not delivered; sent again before the next re-grant pass")
        return False
    if _UNREVOKED.get(stub) == socket_path:
        del _UNREVOKED[stub]
    return True


async def _revoke(socket_path: str, stub_session_token: str) -> None:
    """Send gatewayd the revoke of *stub_session_token*'s grants; raises unless it says done."""
    frame = {"type": "http_revoke", "stub_session_token": stub_session_token}
    answer = await asyncio.wait_for(_ask(socket_path, frame), _GRANT_TIMEOUT_SECS)
    if not isinstance(answer, dict) or answer.get("type") != "http-revoked":
        # Closed unanswered, or refused: the kernel did not name this gateway as the peer.
        raise ConnectionError("gatewayd did not take the revoke")


async def _resend_revokes(socket_path: str) -> None:
    """Send again, oldest first, every revoke owed on *socket_path* (:data:`_UNREVOKED`).

    Stops at the first that is not delivered: the rest wait for the next pass. The
    re-grants go on either way, since they name only live sessions.
    """
    for stub in [s for s, path in _UNREVOKED.items() if path == socket_path]:
        if not await _deliver_revoke(socket_path, stub):
            return


#: How long the pass waits for one re-grant before it starts the next beside it.
_SLOW_GRANT_SECS = 1.0
#: The re-grants one pass has on the wire at most.
_MAX_SLOW_GRANTS = 8


def _pass_rank(item: tuple[str, _Granted]) -> tuple[float, int]:
    """A session a person waits on is re-granted first, then a conductor's, then the rest.

    One whose re-grant ran out of time goes behind them all, the longest untried first. The pass is serial and can outlast a held request's patience; ``sorted`` keeps the
    order within each group.
    """
    caller = item[1].frame.get("caller")
    origin = caller.get("origin") if isinstance(caller, dict) else None
    first = (ORIGIN_PERSON, ORIGIN_CONDUCTOR)
    return item[1].stalled_at, first.index(origin) if origin in first else len(first)


def _follow(socket_path: str) -> None:
    """Ask between the pongs too for a while: a grant was made, or a session changed."""
    _FOLLOW_UNTIL[socket_path] = _follow_clock() + _FOLLOW_SECS
    task = _FOLLOWING.get(socket_path)
    if task is None or task.done():
        _FOLLOWING[socket_path] = asyncio.ensure_future(_follow_handshakes(socket_path))


async def _follow_handshakes(socket_path: str) -> None:
    """:func:`keep_handshakes` every :data:`_FOLLOW_GAP_SECS` while sessions still open.

    One line of asks for every session on the daemon, one at a time, so at most one a gap
    however many chats open. It ends when nothing changed for :data:`_FOLLOW_SECS`, with
    the last grant, or when the daemon does not answer; the pongs go on.
    """
    while True:
        await asyncio.sleep(_FOLLOW_GAP_SECS)
        if _follow_clock() >= _FOLLOW_UNTIL[socket_path]:
            return
        if not any(record.socket_path == socket_path for record in _GRANTED.values()):
            return
        heard = _HEARD.get(socket_path)
        if not await keep_handshakes(socket_path):
            return
        if _HEARD.get(socket_path) != heard:
            _FOLLOW_UNTIL[socket_path] = _follow_clock() + _FOLLOW_SECS


async def keep_handshakes(socket_path: str) -> bool:
    """Keep, on each grant record, what the next daemon rebuilds its sessions from.

    The handshake its engine sent the daemon on *socket_path*, and what each of its MCP
    sessions was told and asked for (``http_front_carry``). Asked while sessions open
    (:func:`_follow`), so a crash loses about the last second's, on each liveness pong
    (:func:`regrant_after_restart`), and before a restart the gateway starts; the re-grant
    carries it back (``http_front._rejoin``). Bounded by the grant timeout; any failure
    keeps nothing new. Whether the daemon answered.
    """
    daemon = http_listener.serving_daemon(socket_path)
    heard_from, seq = _HEARD.get(socket_path, (0, 0))
    since = seq if heard_from == daemon else 0
    try:
        answer = await asyncio.wait_for(
            _ask(socket_path, {"type": "http_grant", "handshakes": True, "since": since}),
            _GRANT_TIMEOUT_SECS,
        )
    except (ValueError, asyncio.TimeoutError):  # before OSError: TimeoutError is one
        answer = None
    except OSError:
        answer = {"reason": "no listener"}  # gone: nothing could have been carried
    if isinstance(answer, dict) and answer.get("reason") == "no listener":
        logger.debug("http MCP handshakes not carried: no gatewayd or no HTTP front")
        return False
    handshakes = answer.get("handshakes") if isinstance(answer, dict) else None
    if not isinstance(handshakes, list):
        logger.warning("http MCP handshakes not carried: the old gatewayd's answer was unreadable")
        return False
    last = answer.get("seq") if isinstance(answer, dict) else None
    heard_from, seq = _HEARD.get(socket_path, (0, 0))
    if heard_from == daemon and type(last) is int and last < seq:
        return True  # a later ask was answered first, with all this one names and more
    by_engine: dict[tuple[Any, Any], dict[str, Any]] = {}
    for group in handshakes:
        params = group.get("init_params") if isinstance(group, dict) else None
        if not isinstance(params, dict):
            continue
        engines = group.get("engines")
        for engine in engines if isinstance(engines, list) else ():
            # A (pid, start id) pair; no start id names no one process.
            if isinstance(engine, list) and [type(e) for e in engine] == [int, str]:
                by_engine[(engine[0], engine[1])] = params
    for record in _GRANTED.values():
        params = by_engine.get((record.frame.get("pid"), record.frame.get("pid_start_id")))
        if record.socket_path == socket_path and params is not None:
            record.frame = dict(record.frame, init_params=params)
    sessions = answer.get(SESSIONS_FIELD) if isinstance(answer, dict) else None
    for stub, known in sessions.items() if isinstance(sessions, dict) else ():
        held = _GRANTED.get(stub)
        if held is not None and held.socket_path == socket_path and isinstance(known, dict):
            held.frame = dict(held.frame, **{SESSIONS_FIELD: known})
    if type(last) is int:
        _HEARD[socket_path] = (daemon, last)
    return True


async def _regrant(
    socket_path: str,
    daemon_pid: int,
    held: int,
    stub: str,
    record: _Granted,
    before: Optional[Callable[[str], Awaitable[Any]]],
) -> bool:
    """Grant *record* again; whether the daemon took it. Raises when it did not answer."""
    if before is not None:
        await before(stub)
        if _GRANTED.get(stub) is not record:
            return False
    frame = dict(record.frame, regrant=True)
    try:
        port, now_pid, _, _ = await asyncio.wait_for(
            _grant(socket_path, frame), _GRANT_TIMEOUT_SECS
        )
    except asyncio.TimeoutError:
        record.stalled_at = time.monotonic()
        raise
    record.stalled_at = 0.0
    if _GRANTED.get(stub) is not record:
        # The session ended while the grant was on the wire: its revoke may have
        # reached the daemon before this grant did, so it is sent again, and owed
        # until a daemon answers it.
        _spawn_revoke(socket_path, stub)
        return False
    if port != held or now_pid != daemon_pid:
        _GRANTED.pop(stub, None)
        return False
    record.daemon_pid = now_pid
    record.rule_taken = frame.get("rule")
    http_rule.resend_if_changed(stub, record, frame.get("rule"))
    return True


async def regrant_after_restart(
    socket_path: str,
    daemon_pid: Any,
    before: Optional[Callable[[str], Awaitable[Any]]] = None,
) -> int:
    """Grant every live session again to the gatewayd now answering as *daemon_pid*.

    A restarted gatewayd holds no grant, while each KAS session keeps the URL and
    token it was given. Sent only to the daemon this gateway spawned with its held
    socket (``http_listener``), so the URL is the same listener the token was minted
    for and never a port that was free in between. A record the daemon does not
    grant again on that socket is dropped: its session's servers then answer 401.
    Returns how many were granted. *before* is awaited with each stub token right before
    its grant is sent (its claim, on a restart's replay: ``manager_http_regrant``).

    A stub token's revoke ends every grant of it whatever order it and a re-grant
    arrive in, on every daemon: each revoke still owed is sent first, a record is read
    again right before its grant is sent, and a session that ended while its grant
    was on the wire is revoked again.

    One slow re-grant (gatewayd reads a server's files, which may be on a mount that
    hangs) holds no other up: past :data:`_SLOW_GRANT_SECS` the next starts beside it. One
    that ran out of time is tried again on later passes, behind the rest, and the first
    of those to run out again ends the pass. The pass's end is told only when each
    record was granted or dropped.
    """
    from kiro_crew.platform_compat import pid_exists

    if type(daemon_pid) is not int or daemon_pid <= 1:
        return 0
    if daemon_pid != http_listener.serving_daemon(socket_path):
        return 0
    held = http_listener.held_port(socket_path)
    sent: list[asyncio.Task[bool]] = []
    over = False
    await _resend_revokes(socket_path)
    await http_rule.resend_owed(socket_path, daemon_pid)
    rows = sorted(_GRANTED.items(), key=_pass_rank)
    # Each engine is asked for once, off the loop: one holds many chats' records.
    pids = {int(r.frame.get("pid") or 0) for _, r in rows if r.socket_path == socket_path}
    gone = await asyncio.to_thread(lambda: {pid for pid in pids if not pid_exists(pid)})
    try:
        for stub, record in rows:
            if _GRANTED.get(stub) is not record:
                # The session ended after the pass took its list; its revoke is owed.
                continue
            if record.socket_path != socket_path:
                continue
            if int(record.frame.get("pid") or 0) in gone:
                # Its engine exited without ending the session: nothing else drops the row.
                _GRANTED.pop(stub, None)
                continue
            if record.daemon_pid == daemon_pid:
                continue
            if record.port != held:
                _GRANTED.pop(stub, None)
                continue
            again = record.stalled_at > 0
            task = asyncio.ensure_future(
                _regrant(socket_path, daemon_pid, held, stub, record, before)
            )
            sent.append(task)
            await asyncio.wait({task}, timeout=None if again else _SLOW_GRANT_SECS)
            failure = task.exception() if task.done() else None
            if failure is not None and (again or not isinstance(failure, asyncio.TimeoutError)):
                break  # no daemon to ask, or the rest ran out of time before as well
            if sum(not t.done() for t in sent) >= _MAX_SLOW_GRANTS:
                break
        else:
            over = True
        if sent:
            await asyncio.wait(sent)
    finally:
        for task in sent:
            task.cancel()
    failures = [exc for t in sent if (exc := t.exception()) is not None]
    granted = sum(t.result() for t in sent if t.exception() is None)
    for exc in failures:
        if not isinstance(exc, (OSError, ValueError, asyncio.TimeoutError)):
            raise exc
        logger.info("http MCP re-grant failed (%s); retried next ping", type(exc).__name__)
    if any(not isinstance(exc, asyncio.TimeoutError) for exc in failures):
        return granted
    if over and not failures and _PASS_TOLD.get(socket_path) != daemon_pid:
        # The daemon holds the requests of tokens it does not know until this pass is
        # over (``http_front._authorized_or_held``); told once per daemon.
        try:
            answer = await asyncio.wait_for(
                _ask(socket_path, {"type": "http_grant", "regrant_done": True}),
                _GRANT_TIMEOUT_SECS,
            )
        except (OSError, ValueError, asyncio.TimeoutError) as exc:
            answer = {"type": type(exc).__name__}
        if not isinstance(answer, dict):
            answer = {"type": type(answer).__name__}
        if answer.get("type") != "http-regrant-done":
            logger.info(
                "http MCP re-grant end not taken (%r, %r); retried next ping",
                answer.get("type"),
                answer.get("reason"),
            )
            return granted
        _PASS_TOLD[socket_path] = daemon_pid
    if granted:
        logger.info("http MCP re-granted %d session(s) to restarted gatewayd", granted)
    if any(record.socket_path == socket_path for record in _GRANTED.values()):
        heard = _HEARD.get(socket_path)
        await keep_handshakes(socket_path)
        if granted or _HEARD.get(socket_path) != heard:
            _follow(socket_path)
    return granted
