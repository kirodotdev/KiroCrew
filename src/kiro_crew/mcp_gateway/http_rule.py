"""The organization's sandbox rule on the HTTP front: one verdict per session, and its gate.

Fabric-only: reached from the HTTP front (``http_front``, ``http_per_chat``,
``http_session``), the reader loop's and the turn boundary's runtime-fabric branches,
gatewayd's ``http_rule`` control branch, and the adoption branch of
``manager_http_regrant``. With the runtime fabric off nothing imports it: main has no
front, so the engine decides every server itself.

**Why it exists.** Under an organization's sandbox rule the engine refuses every stdio
server it would start itself while Kiro's sandbox is not running, and starts them inside
that sandbox while it runs (``kas_registry_loopback`` reads the same two frames). On main
every server that is not Kiro Crew's reaches the engine as a stdio element (a broker stub
or its own command), so the engine decides it. Over the front the engine starts nothing
for such a server: it connects to gatewayd, which would serve it, or start a per-chat copy
outside Kiro's sandbox, whatever the rule says. So each session's third-party requests on
the front wait for the session's verdict, and get main's answer.

**The verdict** (:func:`verdict`) pairs the latest frame of each kind the engine sent for
the session (main keeps the same pair, ``kas_registry_loopback._RULE_SEEN``):

1. ``_kiro/governance/state`` first. ``isEnterprise: false`` with no ``policyState`` is
   :data:`NOT_IN_FORCE`, whatever the sandbox frame says (kiro-cli 3.5.0's personal
   account sends nothing else). ``policyState: unavailable`` is :data:`STOPPED` (the
   engine could not read the rules). ``undecided``, an enterprise frame with no
   ``policyState``, any other value, or no such frame yet, is :data:`PENDING`.
2. Only under ``policyState: in-force`` is ``_kiro/sandbox/status`` read: ``disabled``
   (no sandbox asked for) is :data:`NOT_IN_FORCE`, ``unavailable`` is :data:`REFUSE`,
   ``running`` is :data:`HAND_BACK`, none yet or any other value is :data:`PENDING`.

What each one does with a server that is not Kiro Crew's, against main's answer:

* NOT_IN_FORCE: served, as main's engine starts it.
* REFUSE and STOPPED: refused, as main's engine refuses it.
* HAND_BACK: refused on the front, and the session's entries are sent again as main's
  (:func:`hand_back_at_turn`, close plus ``session/load`` before the turn), so the
  engine starts the server inside its sandbox. Every later assembly for that chat on
  that engine process (a reinjection, a resume) keeps them so (:func:`handed_back`).
* PENDING: waits for a verdict, at most :data:`RULE_WAIT_SECS`, then refused. A session
  still PENDING at its first turn is handed back.

Kiro Crew's own servers (``mcp_cleanup.KIROCREW_BIN_MCP_SERVERS``, the set main's rule
path names, ``kas_registry_loopback._is_control_plane``) are served under every verdict
but STOPPED and never wait: under REFUSE main serves their stubs over its loopback web
entries (``kas_registry_loopback.web_entries``), and under HAND_BACK the engine starts
their stubs itself. Under STOPPED main does not route around the engine's refusal, so
the start fails at Kiro Crew's first server (``KAS managed MCP initialization failed``);
the front refuses them too. A request to one of them that reaches gatewayd before the
session's STOPPED verdict is served, and every later one is refused.

**The gateway's half.** :func:`note_frame` keeps the latest frame of each kind per KAS
session on the runtime (from the reader loop: these frames arrive before the
``session/new`` answer, so before the session is registered). :func:`bind` joins the
session to its grant once the start succeeds (``http_session.note_http_session``),
writes the verdict into the grant record (``http_session._GRANTED``, so the re-grant
after a gatewayd restart carries it) and sends gatewayd an ``http_rule`` frame; a later
frame that changes the verdict sends another. :func:`forget` drops the session's frames
at its end, so the table holds the starts in flight and the live sessions only.

**gatewayd's half.** :func:`apply_rule` takes the frame from the owning gateway and sets
the verdict on every grant of the session's stub token; :func:`take_from_frame` takes the
one a grant or re-grant carries. :func:`held_back` is the gate: the front asks it for
every request and event stream to a third-party server (``http_front._handle_post``,
``_handle_get``) and for every session it opens (``http_front._VirtualSession.open``: a
rejoin after a gatewayd restart and an open ahead of any request included), and the
per-chat copy for every start (``http_per_chat.PerChatCopy._ensure``), so nothing starts
before the verdict. A grant's answer says the daemon holds this
gate (``rule_gate``), and the gateway serves third-party servers over the front only from
a daemon that says so; the daemon's pong names it too (:data:`FRONT_RULE_VERSION`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any, Optional

from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

logger = logging.getLogger(__name__)

PENDING = "pending"
NOT_IN_FORCE = "not_in_force"
REFUSE = "refuse"
HAND_BACK = "hand_back"
STOPPED = "stopped"
VERDICTS = frozenset({PENDING, NOT_IN_FORCE, REFUSE, HAND_BACK, STOPPED})

GOVERNANCE = "_kiro/governance/state"
SANDBOX = "_kiro/sandbox/status"
#: The fields of each frame the verdict reads; nothing else of a frame is kept.
_FIELDS: Mapping[str, tuple[str, ...]] = {
    GOVERNANCE: ("isEnterprise", "policyState"),
    SANDBOX: ("status",),
}

#: The longest a third-party request waits for its session's verdict. The gateway names
#: it as soon as the session's start is answered (the engine sends both frames before
#: that answer), so the wait is a re-grant's gap after a gatewayd restart. Shorter than
#: the engine's own patience with one MCP request (60 s): the handshake gets an answer.
RULE_WAIT_SECS = 20.0
#: What a daemon names in its pong and a grant's answer when it holds :func:`held_back`.
FRONT_RULE_VERSION = 1

#: Kiro Crew's own servers: every one main's rule path serves over its loopback web
#: entries when the engine refuses its stub (``kas_registry_loopback._is_control_plane``).
_CONTROL_PLANE = frozenset(KIROCREW_BIN_MCP_SERVERS)
_SEND_TIMEOUT_SECS = 10.0

_REFUSALS: Mapping[str, str] = {
    REFUSE: (
        "your organization requires Kiro's sandbox for MCP servers, and it is not "
        "running, so Kiro does not start this server"
    ),
    STOPPED: "Kiro could not read your organization's rules, so it starts no MCP server",
    HAND_BACK: (
        "your organization requires Kiro's sandbox for MCP servers, so Kiro starts this "
        "server itself; it is sent to Kiro again before the next turn"
    ),
    PENDING: (
        f"Kiro named no organization rule for this session within {RULE_WAIT_SECS:.0f}s, "
        "so this server is not started"
    ),
}


def verdict(governance: Optional[Mapping[str, Any]], sandbox: Optional[Mapping[str, Any]]) -> str:
    """The session's verdict from the latest frame of each kind (the module's table)."""
    if governance is None:
        return PENDING
    policy = governance.get("policyState")
    if policy is None and governance.get("isEnterprise") is False:
        return NOT_IN_FORCE
    if policy == "unavailable":
        return STOPPED
    if policy != "in-force":
        return PENDING
    status = sandbox.get("status") if sandbox is not None else None
    return {"disabled": NOT_IN_FORCE, "unavailable": REFUSE, "running": HAND_BACK}.get(
        str(status), PENDING
    )


# ── the gateway's half ──

#: Runtime attributes: KAS session id -> frame kind -> its kept fields; session id -> the
#: stub token of its grant; the chat keys whose third-party servers are handed back.
_FRAMES_ATTR = "_http_rule_frames"
_BOUND_ATTR = "_http_rule_bound"
_HANDED_BACK_ATTR = "_http_rule_handed_back"
#: Sessions one engine's tables keep, the oldest dropped first (it is asked again as
#: PENDING), and the longest name or state the engine gives that is kept: a frame may
#: name a session this gateway never starts, so no session's end drops its row.
_MAX_SESSIONS = 4096
_MAX_TEXT = 256
#: Sends in flight, so the loop keeps a reference to each until it lands.
_SENDS: set[asyncio.Task[bool]] = set()


def _table(runtime: Any, attr: str, kind: type) -> Any:
    return runtime.__dict__.setdefault(attr, kind())


def _bounded(table: dict[str, Any]) -> None:
    while len(table) > _MAX_SESSIONS:
        del table[next(iter(table))]


def _kept(value: Any) -> Any:
    """A frame's field as :func:`verdict` compares it; one no verdict names is not held."""
    if value is None or isinstance(value, bool):
        return value
    return value if isinstance(value, str) and len(value) <= _MAX_TEXT else "unreadable"


def _hand_back(runtime: Any, session_key: str) -> None:
    keys = _table(runtime, _HANDED_BACK_ATTR, dict)
    keys.pop(session_key, None)
    keys[session_key] = None
    _bounded(keys)


def note_frame(runtime: Any, method: Any, params: Any) -> None:
    """Keep what a rule frame says of its session; send a changed verdict of a bound one."""
    fields = _FIELDS.get(method) if isinstance(method, str) else None
    if fields is None or not isinstance(params, Mapping):
        return
    session_id = params.get("sessionId")
    if not isinstance(session_id, str) or not 0 < len(session_id) <= _MAX_TEXT:
        return
    table = _table(runtime, _FRAMES_ATTR, dict)
    table.setdefault(session_id, {})[method] = {
        f: _kept(params.get(f)) for f in fields if f in params
    }
    _bounded(table)
    if session_id in _table(runtime, _BOUND_ATTR, dict):
        _decide(runtime, session_id)


def bind(runtime: Any, session_id: str, stub_session_token: str) -> None:
    """Join *session_id* to its grant and give gatewayd the session's verdict."""
    from kiro_crew.mcp_gateway.http_session import _GRANTED

    if not session_id or stub_session_token not in _GRANTED:
        return
    _table(runtime, _BOUND_ATTR, dict)[session_id] = stub_session_token
    _decide(runtime, session_id)


def forget(runtime: Any, session_id: str) -> None:
    """Drop *session_id*'s frames and binding at the session's end."""
    for attr in (_FRAMES_ATTR, _BOUND_ATTR):
        table = getattr(runtime, "__dict__", {}).get(attr)
        if isinstance(table, dict):
            table.pop(session_id, None)


def handed_back(runtime: Any, session_key: str) -> bool:
    """Whether *session_key*'s third-party servers go to the engine as main's entries."""
    keys = getattr(runtime, "__dict__", {}).get(_HANDED_BACK_ATTR)
    return bool(session_key) and keys is not None and session_key in keys


def _third_party_on_front(frame: Mapping[str, Any]) -> bool:
    servers = frame.get("servers")
    return isinstance(servers, Mapping) and any(n not in _CONTROL_PLANE for n in servers)


def _session_key(frame: Mapping[str, Any]) -> str:
    caller = frame.get("caller")
    return str(caller.get("session_key") or "") if isinstance(caller, Mapping) else ""


def _decide(runtime: Any, session_id: str) -> None:
    from kiro_crew.mcp_gateway.http_session import _GRANTED

    stub = _table(runtime, _BOUND_ATTR, dict).get(session_id, "")
    granted = _GRANTED.get(stub)
    if granted is None:
        return
    frames = _table(runtime, _FRAMES_ATTR, dict).get(session_id, {})
    now = verdict(frames.get(GOVERNANCE), frames.get(SANDBOX))
    if (granted.frame.get("rule") or PENDING) == now:
        # The grant is PENDING until a verdict is named, and again once one is withdrawn.
        return
    _set(runtime, stub, granted, now, session_id)


def _set(runtime: Any, stub: str, granted: Any, rule: str, session_id: str) -> None:
    granted.frame = dict(granted.frame, rule=rule)
    if rule == HAND_BACK:
        _hand_back(runtime, _session_key(granted.frame))
    logger.info("http MCP organization rule for session %s: %s", session_id, rule)
    _send(granted.socket_path, stub, rule)


def _send(socket_path: str, stub: str, rule: str) -> None:
    """Send gatewayd the ``http_rule`` frame without waiting; a lost one is sent again."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_send_rule(socket_path, stub, rule))
    _SENDS.add(task)
    task.add_done_callback(_SENDS.discard)


async def _send_rule(socket_path: str, stub: str, rule: str) -> bool:
    """Send one verdict; whether gatewayd answered at all.

    One it took for a grant it holds is not sent again (:func:`resend_owed`).
    """
    from kiro_crew.mcp_gateway.http_session import _GRANTED, _ask

    frame = {"type": "http_rule", "stub_session_token": stub, "rule": rule}
    try:
        answer = await asyncio.wait_for(_ask(socket_path, frame), _SEND_TIMEOUT_SECS)
    except (OSError, ValueError, asyncio.TimeoutError) as exc:
        logger.info("http MCP organization rule not delivered (%s)", type(exc).__name__)
        return False
    if not isinstance(answer, dict) or answer.get("type") != "http-rule-taken":
        logger.info("http MCP organization rule not taken (%r)", answer)
        return True
    if answer.get("grants") and (granted := _GRANTED.get(stub)) is not None:
        granted.rule_taken = rule
    return True


async def resend_owed(socket_path: str, daemon_pid: int) -> None:
    """Send each verdict the daemon has not answered for again, on every liveness pong.

    A verdict that replaced another would otherwise leave gatewayd serving under the old
    one. A record another daemon granted is left to its re-grant, which carries it.
    Stops at the first the daemon does not answer: the rest wait for the next pong.
    """
    from kiro_crew.mcp_gateway.http_session import _GRANTED

    for stub, granted in list(_GRANTED.items()):
        rule = granted.frame.get("rule")
        if (granted.socket_path, granted.daemon_pid) != (socket_path, daemon_pid):
            continue
        if rule is not None and rule != granted.rule_taken and _GRANTED.get(stub) is granted:
            if not await _send_rule(socket_path, stub, rule):
                return


def hand_back_at_turn(provider: Any) -> None:
    """Before a turn: send a handed-back session's entries again, as main's.

    A session whose grant serves a third-party server over the front and whose verdict
    is HAND_BACK, or still PENDING (the engine named none by its first turn), is marked
    for the re-send that a config change takes (close plus ``session/load``, applied by
    the caller right after this). That load's assembly keeps the third-party servers as
    main's entries (:func:`handed_back`), so the fingerprint differs and it is sent.
    """
    from kiro_crew.mcp_gateway.http_session import _GRANTED

    runtime = getattr(provider, "_runtime", None)
    session_id = getattr(getattr(provider, "_handle", None), "session_id", "")
    if runtime is None or not session_id:
        return
    stub = _table(runtime, _BOUND_ATTR, dict).get(session_id, "")
    granted = _GRANTED.get(stub)
    if granted is None or not _third_party_on_front(granted.frame):
        return
    rule = granted.frame.get("rule") or PENDING
    if rule == PENDING:
        _set(runtime, stub, granted, HAND_BACK, session_id)
        rule = HAND_BACK
    if rule != HAND_BACK:
        return
    _hand_back(runtime, _session_key(granted.frame))
    logger.info(
        "session %s: the organization's sandbox rule hands its other MCP servers back to "
        "Kiro; sending them again before this turn",
        session_id,
    )
    provider.mark_mcp_config_changed()


# ── gatewayd's half ──


def _put(grant: Any, rule: str) -> None:
    grant.rule = rule
    if rule == PENDING:
        grant.rule_known.clear()
    else:
        grant.rule_known.set()


def take_from_frame(grant: Any, frame: Mapping[str, Any]) -> None:
    """Take the verdict a grant or re-grant frame carries; none leaves the grant PENDING."""
    rule = frame.get("rule")
    if isinstance(rule, str) and rule in VERDICTS:
        _put(grant, rule)


def apply_rule(frame: Mapping[str, Any], peer_pid: Optional[int], owner_pid: int) -> dict[str, Any]:
    """Set the verdict ``http_rule`` names on every grant of its stub token. Owner only."""
    from kiro_crew.mcp_gateway import http_front

    if owner_pid <= 0 or peer_pid != owner_pid:
        return {"type": "http-refused", "reason": "not the owner"}
    stub, rule = frame.get("stub_session_token"), frame.get("rule")
    if not isinstance(stub, str) or not stub or not isinstance(rule, str) or rule not in VERDICTS:
        return {"type": "http-refused", "reason": "malformed"}
    grants = [g for g in http_front._GRANTS.values() if g.stub_session_token == stub]
    for grant in grants:
        _put(grant, rule)
    if grants:
        logger.info(
            "http MCP organization rule for session %r: %s",
            grants[0].caller.session_key,
            rule,
        )
    return {"type": "http-rule-taken", "grants": len(grants)}


async def held_back(grant: Any, server: str) -> Optional[str]:
    """Why *server*'s request on *grant* is not served under the rule, or ``None``.

    Kiro Crew's own servers never wait and are refused only under STOPPED, as main's
    start stops there. Any other server waits for the session's verdict at most
    :data:`RULE_WAIT_SECS` and is served only under NOT_IN_FORCE.
    """
    if server in _CONTROL_PLANE:
        return _refusal(server, grant.rule) if grant.rule == STOPPED else None
    if grant.rule == PENDING:
        t0 = time.monotonic()
        try:
            await asyncio.wait_for(grant.rule_known.wait(), RULE_WAIT_SECS)
        except asyncio.TimeoutError:
            pass
        logger.info(
            "http MCP request for %s waited %.3fs for session %r's organization rule: %s",
            server,
            time.monotonic() - t0,
            grant.caller.session_key,
            grant.rule,
        )
    if grant.rule == NOT_IN_FORCE:
        return None
    return _refusal(server, grant.rule)


def _refusal(server: str, rule: str) -> str:
    return f"the MCP server {server!r} is not started: {_REFUSALS[rule]}"


def refused(request: Any, grant: Any, msg: Optional[Mapping[str, Any]], why: str) -> Any:
    """The front's answer to a request :func:`held_back` refused, audited as a refusal.

    A request gets a JSON-RPC error naming *why* (the engine drops a server whose
    ``initialize`` fails, and shows a call's error to the model); a notification gets
    ``403`` with no body. An event stream (*msg* ``None``) gets the front's ``405``, "no
    stream here", which a client takes without ending the session.
    """
    from aiohttp import web

    from kiro_crew.mcp_gateway import gatewayd as facade

    server = str(getattr(request, "match_info", {}).get("server", ""))[:64]
    facade._audit_front(
        "mcp-gateway.http-request",
        "denied",
        grant.caller.session_key,
        "organization sandbox rule",
        f"server={server}",
    )
    if msg is None:
        return web.Response(status=405)
    if "id" not in msg:
        return web.Response(status=403)
    error = {"code": -32603, "message": why}
    return web.json_response({"jsonrpc": "2.0", "id": msg.get("id"), "error": error})
