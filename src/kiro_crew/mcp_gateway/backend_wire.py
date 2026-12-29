"""The JSON-RPC wire vocabulary a ``Backend`` and its collaborators share.

The bounded line writer every frame to a backend's stdin goes through, the pending-request
record that maps a gateway-minted id back to the stub that asked, :class:`BackendGone`, the
stub-id prefixes that mark a request as the gateway's own, the server-error code, the caller
and tenant ``_meta`` blocks the gateway strips from and injects into every forwarded frame
(its trust boundary), the log-safe rendering of the identifiers and error text a server
sends back, and the bounded ring of the last stderr lines it writes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from collections.abc import Callable

from kiro_crew.mcp_caller import (
    CALLER_META_KEY,
    TENANT_META_KEY,
    CallerContext,
    build_caller_meta,
    build_tenant_meta,
)
from kiro_crew.security import redact
from kiro_crew.security.pem_scan import HEADER_PREFIX as _PEM_HEADER_PREFIX

logger = logging.getLogger("kiro_crew.mcp_gateway.backend")

#: Stub-uuid prefix for a gateway-internal ``tools/list`` asked on a backend's
#: own behalf (see :meth:`Backend.probe_tool_surface`).
TOOL_SURFACE_STUB_PREFIX = "__tool_surface__"

#: Stub-uuid prefixes that mark a request as the gateway's own rather than a
#: session's. Neither the MCP Apps render path nor the model-visibility filter
#: applies to these: they carry no model to protect and no app to render for.
#: ``str.startswith`` takes the tuple directly, so adding a prefix here is the
#: whole registration.
INTERNAL_STUB_PREFIXES: tuple[str, ...] = ("__app_call__", TOOL_SURFACE_STUB_PREFIX)


# Upper bound on a single ``_write_json_line`` drain (writing a forwarded
# request to a backend's stdin). A backend that has stopped reading its stdin
# must not hang the forwarding coroutine — and the shared heartbeat sweeper —
# forever. On timeout the write raises a pipe error so the caller recycles the
# wedged backend. Mirrors gatewayd's bounded reply drain.
_WRITE_DRAIN_TIMEOUT_SECS = 30.0


# JSON-RPC error code for a gateway-refused request (server-defined range).
_JSONRPC_SERVER_ERROR = -32000


class BackendGone(RuntimeError):
    """Raised when a caller tries to forward into a backend that is dead
    or has lost its stdin pipe. The connection handler catches this and
    emits a clean JSON-RPC error to the originating stub."""


# Named by the path callers import it from: an error chain and a traceback render a
# raised class as ``module.qualname``, so this module's name must not leak into them.
BackendGone.__module__ = "kiro_crew.mcp_gateway.backend"


@dataclass
class _PendingRequest:
    """Tracks an in-flight request so the stdout pump can restore the
    stub's original JSON-RPC id on the response. ``stub_uuid`` can also
    be the sentinel ``"__init__"`` for the gateway's upstream initialize
    request — that case is handled separately in :meth:`Backend._route_backend_line`.

    ``t_start_ms`` is the monotonic clock at forward time. The stdout
    pump uses it to compute an authoritative gateway-e2e duration for
    every completed request — the only point where we can claim "this is
    MCP gateway wall time" without LLM inference mixed in.
    """

    stub_uuid: str
    original_id: Any
    method: str
    t_start_ms: float = 0.0
    # Monotonic ms of the last in-flight report that named this request
    # (``mcp_shared.INFLIGHT_NOTIFICATION``); 0 when never reported. The wedge
    # detector ages a request from this rather than from ``t_start_ms``, so a
    # parked call that keeps reporting never reads as hung.
    t_progress_ms: float = 0.0
    # A stub forwarded ``notifications/cancelled`` for this request. The
    # backend answers a cancelled call with no response, so the wedge detector
    # skips it; it stays in the table for notification attribution and for the
    # last-stub recycle check.
    cancelled: bool = False
    # The request's ``params._meta.progressToken`` if it set one, so a
    # server-emitted ``notifications/progress`` can be routed back to the
    # owning stub instead of broadcast across co-pooled tenants.
    progress_token: Any = None
    # The token the request carries upstream in place of ``progress_token`` on a
    # pooled backend (``backend_stubs``): unique to this request, so a progress
    # notification names its one owner even when two stubs chose the same token.
    # None when the token went upstream unchanged.
    upstream_progress_token: Optional[str] = None
    # MCP Apps: captured at forward time so the response-interception path can
    # populate the spool record without the original request params (which are
    # not otherwise retained). ``session_key`` is the authoritative caller id;
    # ``tool_name`` is ``params.name`` for a tools/call. Both empty for
    # non-tools/call requests and gateway-internal sentinels.
    session_key: str = ""
    tool_name: str = ""
    # True when a ``tools/list`` request carried a pagination ``cursor``, so its
    # response is a CONTINUATION page rather than the session's whole tool set.
    # Captured from the REQUEST because the response side cannot tell a final
    # page (no ``nextCursor``) from a complete listing on its own.
    list_paginated: bool = False
    # The tools/call ``params.arguments`` object, captured so an intercepted
    # app render can forward the ORIGINATING inputs to the app (SEP-1865
    # ``ui/notifications/tool-input``). ``None`` for non-tools/call requests.
    tool_arguments: Optional[dict] = None
    # Set only on the gateway-originated ``resources/read`` pending (stub_uuid
    # == ``_APPS_STUB_SENTINEL``): the future the stdout pump resolves with the
    # backend's resources/read response so the parked fetch coroutine wakes.
    apps_future: Optional["asyncio.Future[dict[str, Any]]"] = None
    # ``params.uri`` of a forwarded ``resources/subscribe`` /
    # ``resources/unsubscribe``, captured so the response arm can apply the
    # lease transition the reply confirms or refuses. Empty for every other
    # method.
    resource_uri: str = ""
    # The URIs a request's ``params.notifications.resourceSubscriptions`` names
    # (only a ``subscriptions/listen`` carries one), so a resource update
    # tagged with that listen reaches its stub only for a URI the stub itself
    # asked about. Empty for every other request.
    listen_uris: frozenset[str] = frozenset()
    # For a ``resources/subscribe``/``unsubscribe`` on an identity-capable
    # server: the caller whose block was injected into the forward. Recorded
    # into ``_grant_callers`` when the server GRANTS, so a later release can
    # be sent as the principal that actually holds the grant — releasing as
    # the connection (or as whatever caller a claim rekey later mapped the
    # stub to) would be adjudicated as a different principal and could
    # revoke a co-tenant's live subscription.
    caller: Optional["CallerContext"] = None
    # Set only on a gateway-originated post-respawn subscribe replay
    # (stub_uuid == ``_RELEASE_STUB_SENTINEL``): the stub whose routing grant
    # the replayed subscribe re-establishes on success.
    replay_stub: str = ""
    # The stub that ORIGINATED a subscribe later converted to the lease
    # sentinel (retract, eviction, detach). Sentinelizing removes the
    # pending from ``stub_uuid``-keyed accounting, and without this the
    # per-stub subscription cap loses sight of it — a stub cycling
    # subscribe/unsubscribe against an unresponsive server would grow the
    # pending table without bound. Cap accounting only; never routed to.
    origin_stub: str = ""
    # The frame as forwarded upstream, kept only for a method in
    # ``_REHANDSHAKE_RETRY_METHODS`` so the request can be sent once more after
    # the backend is handshaken again. ``None`` for every other request, and on
    # the retry itself, which is never retried a second time.
    retry_frame: Optional[dict[str, Any]] = None
    # Set only on a re-sent ``initialize`` (stub_uuid ==
    # ``_REHANDSHAKE_STUB_SENTINEL``): the ``attempt_id`` it was sent under, a
    # log join key read by no decision. Empty for every other request.
    attempt_id: str = ""
    # Identity server only: a release of this subscribe's URI for its caller
    # fell due while it was in flight (the caller's last routed stub left, or
    # the release sentinel's grant went unwanted) and was left to its verdict
    # (``Backend._hold_identity_release``). A grant that routes the stub
    # discharges it; any other verdict releases, unless a stub of the caller
    # is routed by then or another same-caller subscribe inherits it.
    release_owed: bool = False


# Named by the path callers import it from, as ``BackendGone`` is.
_PendingRequest.__module__ = "kiro_crew.mcp_gateway.backend"


def _strip_caller_meta(msg: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of ``msg`` with any stub-supplied
    ``params._meta.kirocrew.caller`` / ``params._meta.kirocrew.tenant``
    unconditionally removed.

    The gateway is the trust boundary: stubs are untrusted clients and must
    never be able to forge their caller identity by pre-populating
    ``_meta.kirocrew.caller`` in the request. This function is called on
    EVERY forwarded request regardless of method so a malicious stub cannot
    sneak a forged caller block through non-tools/call methods.

    BOTH gateway-owned blocks are stripped here, in ONE place, deliberately: the
    tenant nonce decides which namespace an unnamed co-tenant's per-tenant state
    lands in, so a stub allowed to supply its own could choose to land in a
    PEER's namespace — the same collision the nonce prevents, only chosen instead
    of accidental. Giving the nonce its own strip function would add a second
    site that every future forward path has to remember; both call sites of this
    one (``forward_from_stub`` and ``_handle_initialize``) already exist.
    """
    out = dict(msg)
    params = out.get("params")
    if not isinstance(params, dict):
        return out
    meta_raw = params.get("_meta")
    if not isinstance(meta_raw, dict):
        return out
    forged = [key for key in (CALLER_META_KEY, TENANT_META_KEY) if key in meta_raw]
    if not forged:
        return out
    # The caller block is a FLAT ``params._meta[CALLER_META_KEY]`` key
    # ("kirocrew.caller") — exactly the shape build_caller_meta writes and
    # CallerContext.from_meta reads. Strip that flat key. (An earlier nested
    # "_meta[kirocrew][caller]" strip was a no-op against the real wire format,
    # so a stub-forged block survived whenever no authoritative identity was
    # injected over it — e.g. a stub that registered without a session_key —
    # enabling cross-tenant identity forgery. Stripping on EVERY forwarded
    # request closes that regardless of whether injection happens.)
    params = dict(params)
    meta = dict(meta_raw)
    for key in forged:
        del meta[key]
    if meta:
        params["_meta"] = meta
    else:
        del params["_meta"]
    out["params"] = params
    return out


#: The edition's MCP tooling provider for ``mcp_call_meta``, composed once by
#: :func:`_compose_call_meta_provider` at gatewayd start, before it serves a stub;
#: ``None`` in a process that never composed it.
_CALL_META_PROVIDER: Any = None
#: A lookup that could not run (no provider, the hook raised or answered a
#: malformed value) is said once per process at WARNING.
_CALL_META_FAILED_SAID = False


def _compose_call_meta_provider() -> None:
    """Compose the provider :func:`_edition_call_meta` asks, once. Blocking; never raises.

    This process's own provider when it has a platform context, else the edition's,
    composed alone (``bootstrap.compose_mcp_tooling_provider``): gatewayd boots no
    platform, so on a non-standalone profile ``current_context()`` raises. A provider
    that cannot be composed leaves none, and every lookup then fails closed.
    """
    global _CALL_META_PROVIDER
    from kiro_crew.platform.context import PlatformCompositionError, current_context

    try:
        try:
            _CALL_META_PROVIDER = current_context().mcp_tooling
            return
        except PlatformCompositionError:
            pass
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.platform.bootstrap import compose_mcp_tooling_provider

        _CALL_META_PROVIDER = compose_mcp_tooling_provider(KiroCrewConfig.load())
    except Exception as exc:  # noqa: BLE001 -- every lookup fails closed instead
        logger.warning(
            "mcp-gateway: the mcp_call_meta provider could not be composed (%s)",
            type(exc).__name__,
        )


_NO_LOOKUP = object()

#: The edition's last ``mcp_share_now`` answer per server: (shares, monotonic time).
_SHARE_ANSWERS: dict[str, tuple[bool, float]] = {}
#: The ask running for a server, which every attach that comes meanwhile waits on.
_SHARE_ASKS: dict[str, "asyncio.Future[bool]"] = {}
#: How long an answer is kept: a "share" 10 minutes, a "per_chat" 60 seconds.
_SHARE_KEEP_SECS = 600.0
_PER_CHAT_KEEP_SECS = 60.0
#: How long an attach waits for the hook; one that does not answer in time runs per chat.
_SHARE_ASK_SECS = 10.0


def _ask_share_now(server: str) -> bool:
    """The edition's ``mcp_share_now(server)``, ``True`` for ``"share"``. Blocking.

    A provider that was never composed, or one without the hook, shares, as before. A
    hook that raises or answers anything else runs the server per chat, where the
    chat's own sandbox and sign-in apply.
    """
    hook = getattr(_CALL_META_PROVIDER, "mcp_share_now", None)
    if not callable(hook):
        return True
    try:
        answer = hook(server)
    except Exception as exc:  # noqa: BLE001 -- runs the server per chat instead
        answer = f"raised {type(exc).__name__}"
    if answer not in ("share", "per_chat"):
        logger.warning("mcp-gateway: mcp_share_now(%r): %r; running it per chat", server, answer)
        return False
    return answer == "share"


async def _edition_shares_now(server: str) -> bool:
    """Whether the edition lets *server* run in the gateway for a chat attaching now.

    Asked off the loop, then kept (:data:`_SHARE_KEEP_SECS`, :data:`_PER_CHAT_KEEP_SECS`)
    so a probe behind the hook runs once for a burst of chats, not once per chat.
    """
    kept = _SHARE_ANSWERS.get(server)
    if kept is not None:
        keep = _SHARE_KEEP_SECS if kept[0] else _PER_CHAT_KEEP_SECS
        if time.monotonic() - kept[1] < keep:
            return kept[0]
    ask = _SHARE_ASKS.get(server)
    if ask is None:
        ask = asyncio.ensure_future(asyncio.to_thread(_ask_share_now, server))
        _SHARE_ASKS[server] = ask
        ask.add_done_callback(lambda _done: _SHARE_ASKS.pop(server, None))
    try:
        shares = await asyncio.wait_for(asyncio.shield(ask), _SHARE_ASK_SECS)
    except asyncio.TimeoutError:
        logger.warning("mcp-gateway: mcp_share_now(%r) did not answer; running it per chat", server)
        shares = False
    _SHARE_ANSWERS[server] = (shares, time.monotonic())
    return shares


def _edition_call_meta(server: str, session_key: str, command_args_hash: str, env_hash: str) -> Any:
    """The edition's ``params._meta`` keys for a ``tools/call`` to *server* (``mcp_call_meta``).

    Synchronous, on the loop, in the same step as the caller block it goes with, so
    nothing the call was routed on can change between the two. ``{}`` from a
    provider without the hook (it names no key). ``_NO_LOOKUP`` when the lookup
    could not be made: no provider was composed, or the hook raised or answered
    something other than a mapping of ``prefix/name`` keys to a string or ``None``.
    """
    global _CALL_META_FAILED_SAID
    try:
        provider = _CALL_META_PROVIDER
        if provider is None:
            raise LookupError("no mcp_call_meta provider was composed")
        hook = getattr(provider, "mcp_call_meta", None)
        if not callable(hook):
            return {}
        answer = hook(server, session_key, command_args_hash, env_hash)
        if not isinstance(answer, dict) or not all(
            _is_namespaced(k) and (v is None or isinstance(v, str)) for k, v in answer.items()
        ):
            raise TypeError("mcp_call_meta answered a malformed value")
        return answer
    except Exception as exc:  # noqa: BLE001 -- the caller fails closed on it
        if not _CALL_META_FAILED_SAID:
            _CALL_META_FAILED_SAID = True
            logger.warning(
                "mcp-gateway: mcp_call_meta lookup failed (%s); namespaced _meta keys "
                "are dropped from tools/call until it works",
                type(exc).__name__,
            )
        return _NO_LOOKUP


def _is_namespaced(key: Any) -> bool:
    """``prefix/name``: the only shape an edition key may have (a hook answering any
    other key is malformed), so the fail-closed drop below covers every edition key."""
    if not isinstance(key, str):
        return False
    prefix, sep, name = key.partition("/")
    return bool(prefix and sep and name)


def _without_namespaced_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """*meta* without its ``prefix/name`` keys: the shape every edition key has."""
    return {k: v for k, v in meta.items() if not (isinstance(k, str) and "/" in k)}


def _apply_edition_call_meta(msg: dict[str, Any], owned: Any) -> dict[str, Any]:
    """*msg* with the call meta *owned* (:func:`_edition_call_meta`'s answer) applied.

    Every key it names is the gateway's alone: first removed from the stub's
    ``params._meta``, so a value a stub forged never reaches the server, then set
    when its value is a non-empty string. When the lookup could not be made
    (``_NO_LOOKUP``) the gateway cannot tell which keys are its own, so it fails
    closed: every namespaced (``prefix/name``, the only shape an edition key may
    have) key the stub sent is dropped and none is set. ``tools/call`` only.
    """
    if msg.get("method") != "tools/call" or owned is None:
        return msg
    params = msg.get("params")
    if not isinstance(params, dict):
        return msg
    meta_raw = params.get("_meta")
    meta = dict(meta_raw) if isinstance(meta_raw, dict) else {}
    if owned is _NO_LOOKUP:
        meta = _without_namespaced_meta(meta)
    elif not owned:
        return msg
    else:
        for key, value in owned.items():
            meta.pop(key, None)
            if value:
                meta[key] = value
    params = dict(params)
    if meta:
        params["_meta"] = meta
    else:
        params.pop("_meta", None)
    out = dict(msg)
    out["params"] = params
    return out


# Maximum length of the error string carried in the per-call failure WARNING.
# The point is a greppable breadcrumb an operator can anchor on, not the whole
# payload; a multi-KB tool error would otherwise push the useful fields
# (server, tool, session) off the end of a wrapped log line.
_TOOL_ERROR_LOG_MAX = 300

# Upper bound on the untrusted error prefix handed to ``redact`` before the
# final ``_TOOL_ERROR_LOG_MAX`` truncation. Far larger than the logged cap (so
# redaction still sees enough context to match a secret spanning a few hundred
# bytes) but small enough that the credential/exfiltration scan on the shared
# stdout pump is bounded regardless of the frame size.
_TOOL_ERROR_PRESCAN_MAX = 8192


def _tool_call_error_text(msg: dict[str, Any]) -> Optional[str]:
    """Return a truncated error string when ``msg`` is a FAILED tool-call
    response, else ``None``.

    Two distinct wire shapes mean "this tool call failed":

    * a JSON-RPC ``error`` object — the server could not run the tool at all;
    * a ``result`` carrying ``isError: true`` — the tool ran and reported a
      failure in its own content (the MCP ``CallToolResult`` error channel).

    Both reach the model as a failed call. A plain ``"error" not in msg``
    check misses the second shape (``isError`` lives inside ``result``), so
    this recognises both and extracts a short, greppable description for the
    breadcrumb.

    Returns ``None`` for a settled success and for a malformed frame carrying
    neither ``error`` nor ``result`` (nothing to attribute as a failure).
    """
    err = msg.get("error")
    if isinstance(err, dict):
        text = err.get("message")
        if not isinstance(text, str) or not text:
            text = json.dumps(err, separators=(",", ":"))
    elif isinstance(err, str) and err:
        text = err
    else:
        result = msg.get("result")
        if not isinstance(result, dict) or result.get("isError") is not True:
            return None
        text = _mcp_result_error_text(result)
    # ``text`` is untrusted server output. Slice it to a bounded prefix FIRST
    # (well above ``_TOOL_ERROR_LOG_MAX``) so the credential/exfiltration
    # ``redact`` pass — the same one the backend stderr pump applies — runs on
    # a few KiB rather than a frame bounded only by ``READ_BUFFER_LIMIT_BYTES``;
    # this routing happens on the shared stdout pump, so an O(payload) scan here
    # would add head-of-line latency to every co-pooled session's frames.
    # ``_collapse_nonprintable`` then maps every control character (newlines,
    # escapes, NUL included) to a space so the value cannot forge a second log
    # line or clear the operator's terminal, and the record stays one line.
    if len(text) > _TOOL_ERROR_PRESCAN_MAX:
        text = text[:_TOOL_ERROR_PRESCAN_MAX]
    text = _collapse_nonprintable(redact(text))
    if len(text) > _TOOL_ERROR_LOG_MAX:
        text = text[: _TOOL_ERROR_LOG_MAX - 1] + "\u2026"
    return text


def _mcp_result_error_text(result: dict[str, Any]) -> str:
    """Best-effort human string from an ``isError: true`` CallToolResult.

    An MCP tool error is reported in the result's ``content`` list (text parts
    carry the message); fall back to a compact JSON dump when no text part is
    present so there is always something to log."""
    content = result.get("content")
    if isinstance(content, list):
        parts = [
            part["text"]
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        if parts:
            return " ".join(parts)
    return json.dumps(result, separators=(",", ":"))


# A caller/server-supplied identifier (tool name, session key, server name)
# interpolated into the failed-tool-call WARNING. Cap it so a long name cannot
# push the structured fields off a wrapped log line.
_MCP_IDENT_LOG_MAX = 120


def _collapse_nonprintable(value: str) -> str:
    """Replace every non-printable character (and whitespace run) with a single
    space.

    ``str.split()`` only recognises Python's whitespace set, so an escape
    (``\\x1b``), NUL, BEL or DEL would otherwise survive into the log line and
    could clear the terminal or overwrite preceding records. Map every
    character ``str.isprintable()`` rejects to a space, then collapse runs.
    """
    return " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())


#: How many of a backend's last stderr lines are kept, and the bound on each kept
#: line, for the warning that names a death the backend reached on its own. A
#: traceback ends in its verdict, so the end of the stream is what is kept.
_STDERR_TAIL_LINES = 20
_STDERR_TAIL_LINE_MAX = 500

#: The literal a PEM block's END line carries; ``_PEM_HEADER_PREFIX`` opens one.
_PEM_END_PREFIX = "-----END "

#: Kept once in place of every line of a PEM block, from its header through its
#: END line.
_STDERR_PEM_WITHHELD = "PEM block withheld"


def _keep_stderr_line(tail: list[str], text: str, redacted: str, in_pem_block: bool) -> bool:
    """Keep one stderr line in ``tail``, the last ``_STDERR_TAIL_LINES``, and
    return whether a PEM block is still open after it.

    ``text`` is the line as the server wrote it and ``redacted`` the same line
    redacted on its own. The tail keeps ``text``, so the warning's
    ``agent_sdk.published_stderr_tail`` judges what the server wrote: a line
    redacted on its own loses the context, such as a PEM header, that the
    joined tail needs to recognise a secret spread over several lines.

    A PEM block is kept as one ``_STDERR_PEM_WITHHELD`` line, from the line that
    opens it through the line that closes it, so no line of its body enters the
    tail, even once the ring has dropped its header. A block that never closes
    withholds the rest of the stream.

    The PEM test and the redactor read the whole line; only then is any other
    line made one printable line and cut to ``_STDERR_TAIL_LINE_MAX``, which
    bounds the ring however long a line on the pipe is. When the cut or the
    collapse removes what the redactor found in the whole line, the line is kept
    in its redacted spelling, so no fragment of that secret is left at the cut.
    One residual: a secret wrapped from the cut-off end of an overlong line onto
    the next line is judged without the part the cut removed. A blank line is
    not kept, so blank lines cannot push out what the server said.
    """
    opened = text.rfind(_PEM_HEADER_PREFIX)
    closed = text.rfind(_PEM_END_PREFIX)
    if in_pem_block or opened != -1:
        line = "" if in_pem_block else _STDERR_PEM_WITHHELD
        # The later of the two markers on the line decides; a line with neither
        # is inside the open block.
        still_open = in_pem_block if opened == closed == -1 else opened > closed
    else:
        line = _collapse_nonprintable(text)[:_STDERR_TAIL_LINE_MAX]
        if redacted != text and redact(line) == line:
            line = _collapse_nonprintable(redacted)[:_STDERR_TAIL_LINE_MAX]
        still_open = False
    if line:
        tail.append(line)
        del tail[:-_STDERR_TAIL_LINES]
    return still_open


def _log_safe_identifier(value: str, fallback: str = "?") -> str:
    """Make a caller/server-supplied identifier safe to interpolate into a log
    line.

    A tool name or session key is caller input (``params.name`` on a
    tools/call) and a server name is operator/registry input; any of them could
    carry a newline (forging a second gateway/dashboard log entry), a terminal
    escape, or a credential/exfiltration URL. Run the module's ``redact`` pass,
    map every non-printable character to a space, cap the length, and fall back
    to ``fallback`` when nothing printable remains.
    """
    cleaned = _collapse_nonprintable(redact(value))
    if len(cleaned) > _MCP_IDENT_LOG_MAX:
        cleaned = cleaned[: _MCP_IDENT_LOG_MAX - 1] + "\u2026"
    return cleaned or fallback


def _carry_tool_call_id(caller: CallerContext, msg: dict[str, Any]) -> CallerContext:
    """Return ``caller`` carrying the request's harness ACP ``toolCallId``.

    kiro-cli sends that id as the ``tools/call`` ``_meta.progressToken``. The
    gateway promotes it onto the caller so :func:`build_caller_meta` emits it in
    the gateway-authored block, giving an identity-aware backend the SAME id the
    approval gate keyed its grant by. Returns ``caller`` unchanged when the
    request carried no token, so the backend's own progressToken fallback still
    applies.
    """
    params = msg.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    token = meta.get("progressToken") if isinstance(meta, dict) else None
    if isinstance(token, bool) or not isinstance(token, (str, int)):
        return caller
    call_id = str(token)
    if not call_id:
        return caller
    return replace(caller, tool_call_id=call_id)


def _inject_caller_meta(msg: dict[str, Any], caller: CallerContext) -> dict[str, Any]:
    """Return a shallow copy of ``msg`` with ``params._meta.kirocrew.caller``
    unconditionally set from ``caller``.

    Assumes any pre-existing stub-supplied caller block has already been
    stripped by :func:`_strip_caller_meta`. Other ``_meta`` fields
    (``progressToken`` etc.) pass through unchanged.
    """
    out = dict(msg)
    params = out.get("params")
    if isinstance(params, dict):
        params = dict(params)
    else:
        params = {}
    meta_raw = params.get("_meta")
    meta = dict(meta_raw) if isinstance(meta_raw, dict) else {}
    # Inject the authoritative caller block from the gateway.
    meta.update(build_caller_meta(caller))
    params["_meta"] = meta
    out["params"] = params
    return out


def _inject_tenant_meta(msg: dict[str, Any], nonce: str) -> dict[str, Any]:
    """Return a shallow copy of ``msg`` with ``params._meta.kirocrew.tenant``
    set to this connection's *nonce*.

    Injected on every request FORWARDED FROM A STUB by an advertising backend,
    including the ones with no caller — that is the case it exists for. A backend
    serving a caller the gateway cannot name falls back to a per-PROCESS
    namespace, which on a pooled backend is one namespace for every unnamed
    co-tenant; the nonce splits it per connection.

    Deliberately NOT on the gateway's own synthesized lease frames
    (``resources/subscribe`` / ``resources/unsubscribe`` replays): those carry the
    caller because a subscription is held per caller, and no backend keys
    subscription state by tenant. A backend that ever needs to would have to have
    the nonce threaded into the lease bookkeeping, which is why this says
    forwarded-from-a-stub rather than "always".

    It is NOT an identity and must not be read as one: the block carries no
    session key, so :meth:`CallerContext.from_meta` still finds nothing to parse
    and every identity resolver keeps returning empty for an unnamed caller.

    Copy discipline mirrors :func:`_inject_caller_meta`; assumes any stub-supplied
    block was already removed by :func:`_strip_caller_meta`.
    """
    out = dict(msg)
    params = out.get("params")
    if isinstance(params, dict):
        params = dict(params)
    else:
        params = {}
    meta_raw = params.get("_meta")
    meta = dict(meta_raw) if isinstance(meta_raw, dict) else {}
    meta.update(build_tenant_meta(nonce))
    params["_meta"] = meta
    out["params"] = params
    return out


# --- Helpers ----------------------------------------------------------------


class ForwardWithdrawn(Exception):
    """A frame was not written: its sender stopped being admitted while it waited.

    Raised by :func:`_write_json_lines` when its ``admitted`` check, asked once the
    backend's write lock is held, answers False.
    """


ForwardWithdrawn.__module__ = "kiro_crew.mcp_gateway.backend"


async def _write_json_line(
    writer: asyncio.StreamWriter, obj: Any, admitted: Optional[Callable[[], bool]] = None
) -> None:
    """Serialize ``obj`` as one JSON-RPC line and drain the writer.

    Backpressure matters: without ``drain()`` a slow backend can let the
    OS pipe buffer fill and silently stall the gateway loop (Phase-0
    item #2). Every write goes through this helper.
    """
    await _write_json_lines(writer, [obj], admitted=admitted)


async def _write_json_lines(
    writer: asyncio.StreamWriter,
    objs: list[Any],
    *,
    before_write: Optional[Callable[[], bool]] = None,
    admitted: Optional[Callable[[], bool]] = None,
) -> bool:
    """:func:`_write_json_line` for several frames in ONE write and one drain,
    so no other writer's frame can land between them.

    *before_write* runs once the write lock is held; when it returns False
    nothing is written and this returns False (a serialized call cancelled
    while it waited behind another write, ``backend_caller_scope``).
    *admitted*, when given, is asked next, right before the write; False raises
    :class:`ForwardWithdrawn` with nothing written."""
    payload = b"".join(
        json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n" for obj in objs
    )
    lock = getattr(writer, "_mc_write_lock", None)
    guard: Any = lock if lock is not None else contextlib.nullcontext()
    async with guard:
        if before_write is not None and not before_write():
            return False
        if admitted is not None and not admitted():
            raise ForwardWithdrawn("the sender is no longer admitted")
        writer.write(payload)
        # Bounded: a backend that stopped reading its stdin must not hang the
        # forwarding coroutine (and the heartbeat sweeper) forever. On timeout
        # raise a pipe error so the caller recycles the wedged backend (callers
        # treat BrokenPipeError/ConnectionResetError as BackendGone).
        try:
            await asyncio.wait_for(writer.drain(), timeout=_WRITE_DRAIN_TIMEOUT_SECS)
        except asyncio.TimeoutError as exc:
            raise BrokenPipeError("backend stdin drain timed out") from exc
    return True
