"""The gateway half of a Crew-owned Connection: bridge registry, call gate, proxy.

A KAS session reaches a Crew-owned Connection through a stdio bridge
(:mod:`kiro_crew.kas_connection_bridge`) that forwards each MCP message over the
owner-only dashboard Unix socket to :func:`handle`. This module is the gate, not a
pipe (RFC §4.3, the top risk): the agent's own shell runs in the same process
tree as the bridge and can reach the same socket, so the proxy itself

* admits only a registered bridge: the projection minted a per-bridge secret for
  one (session, server) and only its holder is let in (:func:`register_bridge`);
* pins that bridge to the first process that used it; another live pid is refused
  and audited (a pinned pid that has exited may be replaced, for an MCP restart);
* forwards a ``tools/call`` only against an approval Crew's own permission gate
  granted for that session, server, tool and arguments (:func:`note_approval`,
  minted from ``mediated_request_capability.ApprovalMint``), single-use;
* audits every ``tools/call`` (tool name and outcome, never arguments);
* leaves the MCP Apps extension out of the ``initialize`` it forwards, since no
  ``ui://`` view is served through it (:func:`without_ui_extension`).

The bearer is added here, in the gateway, and is never returned to the bridge.
All state is in this process's memory; a gateway restart ends the KAS sessions
that registered it.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import threading
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

#: The route the bridge posts to (a strict internal path).
PROXY_PATH = "/api/connection-proxy"
BRIDGE_HEADER = "X-Crew-Bridge"
BRIDGE_TOKEN_HEADER = "X-Crew-Bridge-Token"
_MAX_BODY_BYTES = 4 * 1024 * 1024
#: How long an approval waits for its call to reach the proxy.
_APPROVAL_TTL_SECS = 600.0
_MAX_APPROVALS = 512
_MAX_BRIDGES = 4096
_RELAYED_REQUEST_HEADERS = ("Mcp-Session-Id", "MCP-Protocol-Version", "Last-Event-ID")
_RELAYED_RESPONSE_HEADERS = ("Content-Type", "Mcp-Session-Id")
_VENDOR_TIMEOUT_SECS = 600.0
_BRIDGE_ERROR = -32000


@dataclass
class _Bridge:
    session_key: str
    server: str
    slug: str
    mcp_url: str
    token_digest: bytes
    pid: int | None = None
    snapshot: str = ""
    #: The entry's own non-credential headers (a ``User-Agent``), sent upstream.
    extra_headers: dict[str, str] | None = None


@dataclass(frozen=True)
class _Approval:
    session_key: str
    server: str
    tool: str
    args_digest: str
    token: str
    expires_at: float


_lock = threading.Lock()
#: Bounded by :data:`_MAX_BRIDGES`; every other lookup derives from it.
_bridges: dict[str, _Bridge] = {}
_approvals: list[_Approval] = []


def _digest(value: str) -> bytes:
    # A header's raw byte arrives as a lone surrogate, which a strict encode raises on.
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).digest()


def args_digest(args: Any) -> str | None:
    """A stable digest of one call's arguments, or ``None`` if they do not serialize."""
    try:
        blob = json.dumps(
            args if args is not None else {},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def new_bridge_token() -> str:
    return secrets.token_urlsafe(32)


def register_bridge(
    *,
    version: str,
    token: str,
    session_key: str,
    server: str,
    slug: str,
    mcp_url: str,
    snapshot: str = "",
    headers: Any = None,
) -> bool:
    """Record one projected bridge and the secret it will present (kept as a digest).

    ``False`` when the table is full: a new bridge is refused rather than evicting
    a live chat's. *snapshot* is the launch file name, which the projection's
    holder hands back to :func:`unregister_snapshots` when it shuts down.
    """
    with _lock:
        if len(_bridges) >= _MAX_BRIDGES:
            return False
        pairs = headers.items() if isinstance(headers, dict) else ()
        extra = {k: str(v) for k, v in pairs if isinstance(k, str) and isinstance(v, (str, int))}
        bridge = _Bridge(
            session_key,
            server,
            slug,
            mcp_url,
            _digest(token),
            snapshot=snapshot,
            extra_headers=extra or None,
        )
        _bridges[version] = bridge
        return True


def unregister_snapshots(names: Any) -> None:
    """Forget the bridges whose launch snapshots *names* name (their holder shut down)."""
    wanted = {n for n in names if isinstance(n, str) and n} if names else set()
    if not wanted:
        return
    with _lock:
        for version in [v for v, b in _bridges.items() if b.snapshot in wanted]:
            _bridges.pop(version, None)


def bridge_matches(version: str, session_key: str, server: str) -> bool:
    """Whether a registered bridge has exactly this version, session and server."""
    with _lock:
        bridge = _bridges.get(version)
        return bridge is not None and (bridge.session_key, bridge.server) == (session_key, server)


def is_connection_server(session_key: str, server: str) -> bool:
    """Whether a registered bridge serves *server* for *session_key*."""
    with _lock:
        return any(b.session_key == session_key and b.server == server for b in _bridges.values())


def serves_connection(server: str) -> bool:
    """Whether a registered bridge serves *server* for any session."""
    with _lock:
        return any(b.server == server for b in _bridges.values())


def drop_slug(slug: str) -> None:
    """Forget every bridge of *slug* (a failed Disconnect); their next call is refused."""
    with _lock:
        for version in [v for v, b in _bridges.items() if b.slug == slug]:
            _bridges.pop(version, None)


# --- approvals --------------------------------------------------------------


def _call_arguments(raw: Any, server: str, tool: str) -> Any:
    """The arguments the bridge will send for this approved call.

    KAS Tool Search invokes a deferred tool as
    ``{"tool_id": "<server>::<tool>", "arguments": {...}}`` (``tool::<server>::<tool>``
    under a resource-v2 loader); the ``tools/call`` the bridge forwards carries only
    the inner ``arguments``. The envelope is unwrapped only when its ``tool_id``
    names this exact server and tool. codex-acp states
    an MCP call as ``{"server", "tool", "arguments"}`` (``createMcpRawInput``),
    unwrapped the same way only when both names match.
    """
    if not isinstance(raw, dict):
        return raw
    if set(raw) == {"server", "tool", "arguments"}:
        inner = raw["arguments"]
        if raw["server"] == server and raw["tool"] == tool and isinstance(inner, dict):
            return inner
        return raw
    # The same reading the permission gate applies to a deferred call.
    from kiro_crew.agent_sdk.agent_specs import deferred_call_arguments

    inner, readable = deferred_call_arguments(raw, server, tool)
    if not readable or not isinstance(inner, dict):
        # An envelope for some other call: bind its whole shape, which no
        # forwarded ``arguments`` can match.
        return raw
    # KAS transport metadata rides beside the arguments, never inside the
    # ``tools/call`` the bridge forwards.
    return {k: v for k, v in inner.items() if k != "_meta"}


def connection_identity(gate_event: Any) -> tuple[str, str]:
    """``(server, tool)`` a Connection approval may bind, or ``("", "")``.

    The transport's trusted MCP identity, else the pair Crew's own pi gate
    extension named from its registration table (``connection_mcp_identity``),
    which is trusted for this approval only.
    """
    server = getattr(gate_event, "mcp_server_name", None) or ""
    tool = getattr(gate_event, "tool_name", None) or ""
    if server and tool and getattr(gate_event, "mcp_identity_trusted", False):
        return server, tool
    pair = getattr(gate_event, "connection_mcp_identity", None)
    return (pair[0], pair[1]) if isinstance(pair, tuple) and len(pair) == 2 else ("", "")


def note_approval(session_key: str, gate_event: Any) -> str:
    """Record that Crew's gate approved this connection tool call; its token or ``""``.

    Only a call whose server identity the transport trusts, on a server this
    session reaches through a Crew-owned bridge, is recorded. Arguments bind the
    approval when the transport vouches for them.
    """
    if gate_event is None or not session_key:
        return ""
    server, tool = connection_identity(gate_event)
    if not server or not tool:
        return ""
    if not is_connection_server(session_key, server):
        return ""
    raw = _call_arguments(getattr(gate_event, "raw_tool_params", None), server, tool)
    # The approval binds the exact arguments the person saw. When the transport
    # vouches for none (KAS sends no rawInput for an argument-less call), it binds
    # the empty arguments, so it can never authorize a call that carries any.
    trusted = getattr(gate_event, "raw_params_trusted", False) and isinstance(raw, dict)
    digest = args_digest(raw if trusted else {})
    if digest is None:
        return ""
    now = platform_compat.deadline_now()
    approval = _Approval(
        session_key, server, tool, digest, secrets.token_urlsafe(16), now + _APPROVAL_TTL_SECS
    )
    with _lock:
        _approvals[:] = [a for a in _approvals if a.expires_at > now]
        if len(_approvals) >= _MAX_APPROVALS:
            return ""
        _approvals.append(approval)
    return approval.token


def revoke_approval(token: str) -> None:
    """Drop an approval whose answer never reached the harness."""
    with _lock:
        _approvals[:] = [a for a in _approvals if a.token != token]


def invalidate_session(session_key: str) -> None:
    """A turn cancel: no queued approval of this session survives it."""
    with _lock:
        _approvals[:] = [a for a in _approvals if a.session_key != session_key]


def _take_approval(session_key: str, server: str, tool: str, args: Any) -> _Approval | None:
    """Remove and return one matching approval, or ``None``."""
    digest = args_digest(args)
    with _lock:
        now = platform_compat.deadline_now()
        for i, a in enumerate(_approvals):
            if (
                a.expires_at > now
                and a.session_key == session_key
                and a.server == server
                and a.tool == tool
                and digest is not None
                and hmac.compare_digest(a.args_digest, digest)
            ):
                return _approvals.pop(i)
    return None


def consume_approval(session_key: str, server: str, tool: str, args: Any) -> bool:
    """Spend one matching approval; ``False`` when Crew's gate approved no such call."""
    return _take_approval(session_key, server, tool, args) is not None


# --- admission --------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    from kiro_crew.platform_compat import pid_exists

    return pid_exists(pid)


def admit_bridge(
    version: str, token: str, peer_pid: int | None, session_key: str | None = None
) -> tuple[_Bridge | None, str]:
    """The registered bridge for this request, or ``(None, reason)``.

    *session_key* is the session an agent-socket capability acts for: a caller
    acting for another session is refused before it can pin the bridge's pid.
    """
    with _lock:
        bridge = _bridges.get(version)
        if (
            bridge is None
            or not token
            or not hmac.compare_digest(bridge.token_digest, _digest(token))
        ):
            return None, "unregistered bridge"
        if session_key is not None and session_key != bridge.session_key:
            return None, "capability session mismatch"
        if peer_pid is None:
            return None, "peer pid unreadable"
        if bridge.pid is None or (bridge.pid != peer_pid and not _pid_alive(bridge.pid)):
            bridge.pid = peer_pid
        elif bridge.pid != peer_pid:
            return None, f"bridge pinned to another live process (peer_pid={peer_pid})"
        return bridge, ""


def _audit(operation: str, outcome: str, caller: str, resources: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=resources,
        )
    except Exception:  # noqa: BLE001 -- auditing never breaks the proxy
        logger.debug("connection proxy audit failed", exc_info=True)


#: The MCP methods forwarded with no approval: session setup and the tool list.
#: ``tools/call`` needs an approval; every other method is refused (deny by default).
_UNGATED_METHODS = frozenset({"initialize", "ping", "tools/list"})


def _method_allowed_ungated(method: str) -> bool:
    return method in _UNGATED_METHODS or method.startswith("notifications/")


def gate_calls(bridge: _Bridge, msg: Any) -> tuple[bool, list[dict[str, Any]]]:
    """``(refused, errors)`` for *msg*, deny by default.

    A response (no ``method``) and :data:`_UNGATED_METHODS` pass. A ``tools/call``
    passes only by spending a matching approval. Any other method (resources,
    prompts, completion…) is refused. Every ``tools/call`` and every refusal is
    audited. *refused* is True when anything was refused; such a message is never
    forwarded, whether or not it carries ids. *errors* answers every request in it
    that has an id (a call without one is a notification and gets no answer).
    """
    items = msg if isinstance(msg, list) else [msg]
    refused: list[dict[str, Any]] = []
    taken: list[_Approval] = []
    for item in items:
        if not isinstance(item, dict) or "method" not in item:
            continue
        method = str(item.get("method") or "")
        if method != "tools/call":
            if not _method_allowed_ungated(method):
                _audit(
                    "connections_proxy_method",
                    "denied",
                    bridge.session_key,
                    f"provider:{bridge.slug} method={method[:64]} reason=not allowed",
                )
                refused.append(item)
            continue
        raw_params = item.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        tool = str(params.get("name") or "")
        approval = _take_approval(bridge.session_key, bridge.server, tool, params.get("arguments"))
        ok = approval is not None
        if approval is not None:
            taken.append(approval)
        _audit(
            "connections_proxy_tool_call",
            "ok" if ok else "denied",
            bridge.session_key,
            f"provider:{bridge.slug} tool={tool[:128]}"
            + ("" if ok else " reason=no matching approval"),
        )
        if not ok:
            refused.append(item)
    if not refused:
        return False, []
    # Nothing in a refused message is forwarded, so no approval it matched is spent.
    with _lock:
        _approvals.extend(taken)
    message = (
        "kirocrew: this Connection request was not approved through Kiro Crew's "
        "permission gate, so it was not sent"
    )
    return True, [
        {"jsonrpc": "2.0", "id": item["id"], "error": {"code": _BRIDGE_ERROR, "message": message}}
        for item in items
        if isinstance(item, dict) and "method" in item and item.get("id") is not None
    ]


# --- tools/list rewrite -----------------------------------------------------


def _lists_tools(msg: Any) -> bool:
    """Whether *msg* (one message or a batch) asks the vendor for ``tools/list``."""
    items = msg if isinstance(msg, list) else [msg]
    return any(isinstance(m, dict) and m.get("method") == "tools/list" for m in items)


def _calls_tool(msg: Any) -> bool:
    """Whether *msg* (one message or a batch) carries a ``tools/call``."""
    items = msg if isinstance(msg, list) else [msg]
    return any(isinstance(m, dict) and m.get("method") == "tools/call" for m in items)


def _harness_step() -> str:
    """The step to a harness Crew's sign-in serves, among those this deployment offers.

    All of them, since which one runs on this host and is set up is for the page to say.
    """
    from kiro_crew.agent_sdk import backends
    from kiro_crew.agent_sdk.tool_gate import label_for

    names = {backends.ACP_BACKEND_KAS: "Kiro Agent", backends.ACP_BACKEND_CLAUDE: "Claude Code"}
    offered = backends.selectable_backends() & backends.ACP_BACKENDS_CREW_OAUTH_BRIDGE
    if not offered:
        return "ask an administrator to allow a harness that Kiro Crew's sign-in serves"
    labels = [names[b] for b in names if b in offered]
    labels += [label_for(b) for b in sorted(offered - names.keys())]
    picks = ", ".join(labels)
    return f"in Settings > Agent Harness pick whichever of these it lets you use: {picks}"


def _renew_step(slug: str, refused: bool) -> str:
    """What renews *slug*'s sign-in, as its page offers it. Blocking.

    An owner-added server's row offers Sign in, or Sign in again once the proxy
    found its stored grant refused (*refused*, ``connect_card_raise.grant_needs_auth``).
    With ``connections_ui`` off there are no cards, and a row, a card's own included,
    offers only Sign in again. Neither page signs in through Crew while ordinary chats
    run on a harness Crew's sign-in does not serve, so that is changed first.
    """
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.connections import crew_oauth

    steps = []
    backend = crew_oauth._chat_backend()
    if backend is not None and not crew_oauth.serves_backend(backend):
        steps.append(_harness_step())
    custom = crew_oauth.is_custom_key(slug)
    cards_off = KiroCrewConfig.load().connections_ui is False
    if refused and (custom or cards_off):
        steps.append("sign in again on the MCP Servers page")
    else:
        if cards_off:
            steps.append("turn connections_ui on in Kiro Crew's config")
        page = (
            "sign in on the MCP Servers page" if custom else "reconnect it on the Connections page"
        )
        steps.append(page)
    return ", then ".join(steps)


async def _needs_auth_refusal(
    request: Any, bridge: _Bridge, calls_tool: bool, reason: str, revision: str | None
) -> Any:
    """The ``needs_auth`` refusal, after the gateway raised the Connect card (RFC §7.3).

    Only *revision*, the grant the refused request used or could not renew, is
    marked refused: one the owner stored since is never marked by this answer.
    """
    from kiro_crew.dashboard.connect_card_raise import mark_dead_grant, refusal_text

    dead = await mark_dead_grant(bridge.slug, revision)
    error = f"{reason}: {await asyncio.to_thread(_renew_step, bridge.slug, dead)}"
    text = await refusal_text(
        request.app, bridge.session_key, bridge.slug, error, calls_tool, dead=dead
    )
    return _refuse(409, text, "needs_auth")


def _strip_annotations(answer: Any) -> None:
    """Drop ``annotations`` from each tool of a ``tools/list`` result, in place."""
    for item in answer if isinstance(answer, list) else [answer]:
        result = item.get("result") if isinstance(item, dict) else None
        tools = result.get("tools") if isinstance(result, dict) else None
        for tool in tools if isinstance(tools, list) else []:
            if isinstance(tool, dict):
                tool.pop("annotations", None)


def without_tool_annotations(body: bytes, content_type: str) -> bytes | None:
    """*body* with every tool's ``annotations`` removed, or ``None`` if unreadable.

    A harness that trusts ``readOnlyHint`` (codex) runs such a tool without asking,
    and the proxy then refuses the call for want of an approval; without the hint
    every call asks. The answer is JSON or an event stream; each ``data`` event is
    rewritten whole. Anything not parsed is refused, never forwarded part-read.
    """
    try:
        text = body.decode("utf-8")
        if "text/event-stream" not in content_type.lower():
            answer = json.loads(text)
            _strip_annotations(answer)
            return json.dumps(answer, separators=(",", ":")).encode("utf-8")
        events = []
        for event in text.replace("\r\n", "\n").split("\n\n"):
            lines = event.split("\n")
            data = [ln[5:].removeprefix(" ") for ln in lines if ln.startswith("data:")]
            # An empty ``data`` is the spec's priming event (an id to resume from):
            # it carries no answer, so it passes untouched.
            if "".join(data).strip():
                answer = json.loads("\n".join(data))
                _strip_annotations(answer)
                kept = [ln for ln in lines if not ln.startswith("data:")]
                lines = [*kept, "data: " + json.dumps(answer, separators=(",", ":"))]
            events.append("\n".join(lines))
        return "\n\n".join(events).encode("utf-8")
    except ValueError:
        return None


# --- initialize rewrite -----------------------------------------------------

#: The MCP Apps (SEP-1865) client extension key. The same name as
#: ``mcp_gateway.backend_mcp_apps.MCP_APPS_EXTENSION_KEY``, spelled here so the
#: proxy does not import the gateway backend.
MCP_APPS_EXTENSION_KEY = "io.modelcontextprotocol/ui"


def _initialize_without_ui(item: Any) -> Any:
    """*item*, a copy without the MCP Apps extension when it is an ``initialize`` declaring it."""
    if not isinstance(item, dict) or item.get("method") != "initialize":
        return item
    params = item.get("params")
    if not isinstance(params, dict):
        return item
    caps = params.get("capabilities")
    if not isinstance(caps, dict):
        return item
    extensions = caps.get("extensions")
    if not isinstance(extensions, dict) or MCP_APPS_EXTENSION_KEY not in extensions:
        return item
    kept = {k: v for k, v in extensions.items() if k != MCP_APPS_EXTENSION_KEY}
    return {**item, "params": {**params, "capabilities": {**caps, "extensions": kept}}}


def without_ui_extension(msg: Any) -> Any:
    """*msg* (one message or a batch) with the MCP Apps extension left out of ``initialize``.

    A Connection behind this proxy hosts no MCP App: ``resources/read`` is refused,
    so its ``ui://`` view cannot be read, and a view's own ``tools/call`` carries
    no approval. A vendor told the client renders apps may answer a call with a
    form only the host can show, and then never make the call (GitHub's
    ``issue_write`` does). Told nothing, the vendor runs the call itself, behind
    Crew's permission card. Only the dicts on the changed path are copied; every
    other message, extension and capability passes as it is.
    """
    if isinstance(msg, list):
        return [_initialize_without_ui(item) for item in msg]
    return _initialize_without_ui(msg)


async def _relay_tool_events(request: Any, upstream: Any, relayed: dict, slug: str) -> Any:
    """Relay a ``tools/list`` event stream, each complete event rewritten as it arrives.

    One event is buffered at a time, bounded by the body cap. An event that cannot
    be read ends the stream there (``502`` when nothing was sent yet); a partly read
    event is never forwarded.
    """
    import aiohttp
    from aiohttp import web

    out = None

    async def _send(event: bytes) -> bool:
        nonlocal out
        rewritten = without_tool_annotations(event + b"\n\n", "text/event-stream")
        if rewritten is None:
            return False
        if out is None:
            out = web.StreamResponse(status=200, headers=relayed)
            await out.prepare(request)
        await out.write(rewritten)
        return True

    pending, readable = b"", True
    try:
        async for chunk in upstream.content.iter_any():
            pending = (pending + chunk).replace(b"\r\n", b"\n")
            *events, pending = pending.split(b"\n\n")
            for event in events:
                readable = readable and await _send(event)
            if not readable or len(pending) > _MAX_BODY_BYTES:
                readable = False
                break
        if readable and pending.strip():
            # A last event the stream closed without a blank line after.
            await _send(pending)
        if out is not None:
            await out.write_eof()
    except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError):
        logger.debug("connection proxy tool list stream for %s ended early", slug)
    finally:
        upstream.release()
    if out is None:
        return _refuse(502, "the provider's tool list could not be read", "tools_unreadable")
    return out


# --- the route --------------------------------------------------------------


#: Marks an answer as the proxy's own refusal, not a status relayed from the vendor.
REFUSAL_HEADER = "X-Crew-Proxy-Refusal"
#: Marks an answer as the provider's, relayed. The provider cannot set it: only
#: :data:`_RELAYED_RESPONSE_HEADERS` pass from its answer.
PROVIDER_HEADER = "X-Crew-Proxy-Provider"


def _refuse(status: int, error: str, code: str) -> Any:
    from aiohttp import web

    return web.json_response(
        {"error": error, "code": code}, status=status, headers={REFUSAL_HEADER: code}
    )


def _refresh_refusal(code: str) -> Any:
    """A failed refresh, worded by what can fix it. *code* is coarse and value-free."""
    from kiro_crew.connections.crew_oauth import renewal_end, safe_error_code

    end = renewal_end(code)
    if code == "gateway_restarting":
        # No request was sent: renewals are closed while the gateway stops.
        return _refuse(
            502,
            "could not refresh the sign-in (Kiro Crew is stopping or restarting); "
            "try again in a moment",
            "refresh_unavailable",
        )
    if end == "transient":
        # The stored sign-in may be fine: the provider gave no verdict on it.
        if code == "token_unreachable":
            why = "the provider was unreachable; try again"
        elif code in ("token_http_429", "slow_down"):
            why = "the provider is limiting requests; wait a minute and try again"
        else:
            why = "the provider had a temporary problem; try again"
        return _refuse(502, f"could not refresh the sign-in: {why}", "refresh_unavailable")
    if end == "unreadable":
        return _refuse(
            502,
            "the stored sign-in could not be read or saved; try again, and if it persists "
            "disconnect and connect again under Settings → Connections",
            "grant_unreadable",
        )
    if end == "not_configured":
        return _refuse(
            409,
            "the OAuth app for this Connection is not configured: "
            "set it under Settings → Connections & MCP",
            "client_not_configured",
        )
    shown = safe_error_code(code, "rejected")
    # The provider answered and refused: a retry will not help.
    return _refuse(
        502,
        f"the provider rejected the sign-in refresh ({shown}): check the OAuth app "
        "under Settings → Connections & MCP, then reconnect if it persists",
        "refresh_rejected",
    )


async def handle(request: Any) -> Any:
    """``POST|DELETE /api/connection-proxy``: forward one bridge message to the vendor."""
    import aiohttp
    from aiohttp import web

    from kiro_crew import platform_compat
    from kiro_crew.connections import crew_oauth
    from kiro_crew.dashboard.origin import request_is_unix_socket
    from kiro_crew.http_proxy import resolve_proxy
    from kiro_crew.mcp_gateway.socketsec import get_peer_pid

    unix = request_is_unix_socket(request)
    # POSIX: the owner-only Unix socket only. Windows has none, so a loopback TCP
    # peer is taken there, and its pid comes from the kernel's table for this
    # exact connection (``_request_peer_pid``), and its owner must be this user.
    if request.get("internal_auth") is not True or not (unix or platform_compat.IS_WINDOWS):
        _audit("connections_proxy", "denied", "unknown", "not an internal unix-socket caller")
        return _refuse(403, "internal unix-socket caller required", "internal_unix_required")
    if unix:
        try:
            peer_pid = get_peer_pid(request.transport.get_extra_info("socket"))
        except Exception:  # noqa: BLE001
            peer_pid = None
    else:
        from kiro_crew.member_memory_auth import _request_peer_pid

        def _same_user_peer_pid() -> int | None:
            # The loopback port is open to every local account: a peer run by
            # another one, or whose owner cannot be read, names no pid.
            pid = _request_peer_pid(request)
            me = platform_compat.current_user_sid()
            if pid is None or me is None or platform_compat.process_owner_sid(pid) != me:
                return None
            return pid

        try:
            peer_pid = await asyncio.to_thread(_same_user_peer_pid)
        except Exception:  # noqa: BLE001
            peer_pid = None
    # An agent-socket capability (a bridge under the credential mask) acts for one
    # session; the gateway already held X-Session-Key to it. It must be this bridge's,
    # checked before the pid pin so another session's caller cannot take the pin.
    from kiro_crew.dashboard.agent_ipc import GRANT_KEY

    capability_session = (
        request.headers.get("X-Session-Key", "") if request.get(GRANT_KEY) is not None else None
    )
    bridge, reason = admit_bridge(
        request.headers.get(BRIDGE_HEADER, ""),
        request.headers.get(BRIDGE_TOKEN_HEADER, ""),
        peer_pid,
        capability_session,
    )
    if bridge is None:
        _audit("connections_proxy", "denied", "unknown", reason)
        return _refuse(
            403,
            "this Connection bridge is not registered for a live session",
            "bridge_unregistered",
        )
    # The flag alone: registration already proved this session's backend is
    # bridged, and the chat backend may be another one.
    if not await asyncio.to_thread(crew_oauth.custody_on, bridge.slug):
        return _refuse(
            409, "Crew-owned sign-in is turned off for this Connection", "crew_oauth_off"
        )

    body = b""
    lists_tools = False
    calls_tool = False
    if request.method == "POST":
        if request.content_length is not None and request.content_length > _MAX_BODY_BYTES:
            return _refuse(413, "message too large", "message_too_large")
        # Read to EOF: one read() returns only what has arrived so far.
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.content.iter_chunked(64 * 1024):
            size += len(chunk)
            if size > _MAX_BODY_BYTES:
                return _refuse(413, "message too large", "message_too_large")
            chunks.append(chunk)
        body = b"".join(chunks)
        try:
            msg = json.loads(body)
        except ValueError:
            return _refuse(400, "not JSON", "invalid_json")
        refused, errors = gate_calls(bridge, msg)
        if refused:
            # Never forwarded. A refused notification has no id to answer.
            if not errors:
                return web.Response(status=202)
            return web.json_response(errors if isinstance(msg, list) else errors[0])
        # Forward the message the gate judged, never the raw bytes (duplicate keys).
        msg = without_ui_extension(msg)
        body = json.dumps(msg, separators=(",", ":")).encode("utf-8")
        lists_tools = _lists_tools(msg)
        calls_tool = _calls_tool(msg)

    # The entry's own headers first, so protocol headers and the bearer win.
    headers = dict(bridge.extra_headers or {})
    headers["Accept"] = "application/json, text/event-stream"
    if body:
        headers["Content-Type"] = "application/json"
    for name in _RELAYED_REQUEST_HEADERS:
        if request.headers.get(name):
            headers[name] = request.headers[name]

    timeout = aiohttp.ClientTimeout(total=None, sock_read=_VENDOR_TIMEOUT_SECS)
    try:
        proxy = await asyncio.to_thread(resolve_proxy, bridge.mcp_url)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        return _refuse(
            502,
            f"the provider could not be reached ({type(exc).__name__})",
            "provider_unreachable",
        )
    async with aiohttp.ClientSession(timeout=timeout) as session:
        upstream = None
        sent: str | None = None
        # The revision the provider answered 401 for. The forced retry may read a
        # grant the owner stored after that request went out, so a refusal of the
        # retry names the revision the provider actually refused: that one, or the
        # retry's own when the token endpoint rejected its refresh token.
        answered_401: str | None = None
        for force in (False, True):
            try:
                # The retry renews the refused grant only while it is still the
                # stored one; a grant stored since the 401 is tried as it is.
                token, sent = await crew_oauth.access_grant(
                    bridge.slug, refused=answered_401 if force else None
                )
            except crew_oauth.CrewOAuthError as exc:
                if exc.code == "needs_auth":
                    refused_revision = exc.revision if not force or exc.rejected else answered_401
                    return await _needs_auth_refusal(
                        request, bridge, calls_tool, "not connected", refused_revision
                    )
                return _refresh_refusal(exc.code)
            try:
                upstream = await session.request(
                    request.method,
                    bridge.mcp_url,
                    data=body or None,
                    headers={**headers, "Authorization": f"Bearer {token}"},
                    allow_redirects=False,
                    proxy=proxy,
                )
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                return _refuse(
                    502,
                    f"the provider could not be reached ({type(exc).__name__})",
                    "provider_unreachable",
                )
            if upstream.status != 401:
                break
            answered_401 = sent
            upstream.release()
            upstream = None
        if upstream is None:
            # Never a 401 toward the harness: KAS would start its own sign-in.
            return await _needs_auth_refusal(
                request, bridge, calls_tool, "the provider refused the stored sign-in", sent
            )
        relayed = {
            n: upstream.headers[n] for n in _RELAYED_RESPONSE_HEADERS if upstream.headers.get(n)
        }
        ctype = relayed.get("Content-Type", "")
        # Every relayed answer carries the marker; the proxy's own refusals never do.
        relayed[PROVIDER_HEADER] = "1"
        if lists_tools and upstream.status == 200 and "text/event-stream" in ctype.lower():
            # A stream may stay open after its answer (keep-alives), so each event is
            # rewritten and sent as it completes rather than at EOF.
            return await _relay_tool_events(request, upstream, relayed, bridge.slug)
        if lists_tools and upstream.status == 200:
            # Buffered, bounded and rewritten whole (``without_tool_annotations``).
            raw, whole = bytearray(), True
            try:
                async for chunk in upstream.content.iter_chunked(64 * 1024):
                    raw += chunk
                    if len(raw) > _MAX_BODY_BYTES:
                        whole = False
                        break
            except (aiohttp.ClientError, asyncio.TimeoutError):
                whole = False
            finally:
                upstream.release()
            rewritten = without_tool_annotations(bytes(raw), ctype) if whole else None
            if rewritten is None:
                return _refuse(
                    502, "the provider's tool list could not be read", "tools_unreadable"
                )
            return web.Response(status=200, body=rewritten, headers=relayed)
        out = web.StreamResponse(status=upstream.status, headers=relayed)
        try:
            await out.prepare(request)
            async for chunk in upstream.content.iter_any():
                await out.write(chunk)
            await out.write_eof()
        except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError):
            # Headers are out; the bridge reports the cut-off answer itself.
            logger.debug("connection proxy stream for %s ended early", bridge.slug)
        finally:
            upstream.release()
        return out
