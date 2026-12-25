"""Single-use capabilities binding mediated secret egress to an approved MCP call."""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
from dataclasses import dataclass, replace
from typing import Any

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

_TOOL_SERVER = "kirocrew-secrets"
_TOOL_NAME = "call_api_with_secret"
#: Lifetime of a CLAIMED grant: the stub consumes it on the very next request,
#: so this only has to cover one loopback round trip.
_TTL_SECONDS = 30.0
#: Lifetime of an approved, not-yet-claimed grant. The approval lands before the
#: call runs, and the MCP server runs one call at a time with up to
#: ``PENDING_CALLS_MAX`` more queued behind it, each of which can hold the worker
#: for the dispatch ceiling (60 s, padded to the deadline). The grant must outlive
#: that whole queue or an approved call queued behind a slow one is refused.
#: Single use, digest-bound and dropped on deny/cancel, so the longer life widens
#: no replay window. The per-call budget is the stub's two loopback timeouts
#: (5 s claim + 75 s request); a test keeps both numbers in step.
_QUEUED_CALL_BUDGET_SECONDS = 80.0
_QUEUE_DEPTH = 33  # PENDING_CALLS_MAX queued + the one running
_PENDING_TTL_SECONDS = _QUEUE_DEPTH * _QUEUED_CALL_BUDGET_SECONDS
#: 1 MiB ceiling on a mediated-request JSON body. One source of truth for the
#: whole mediated path: the in-sandbox ``kirocrew-secrets`` tool caps the payload
#: it sends with this, and the two host endpoints that receive mediated bodies
#: (the capability claim and the request itself) cap the body with it BEFORE JSON
#: decoding, so an attested caller cannot exhaust gateway memory by streaming a
#: near-60 MB body that is parsed in full before validation.
MAX_REQUEST_PAYLOAD_BYTES = 1_048_576
#: One bound covers EVERY retained grant, pending or active: a claimed grant
#: moves from _pending to _active but still counts against this single ceiling,
#: so claiming is not an escape from the cap. At the ceiling a new mint is
#: REFUSED (fail-closed, surfaced as a 403 the caller can retry) rather than
#: silently evicting a valid pending grant whose own approved call would then 403.
_MAX_OUTSTANDING = 256
#: Caller-supplied identifiers retained on a grant are length-bounded at the
#: retention point; an over-long id is refused rather than stored. The token and
#: request digest are self-generated fixed-length values, so they need no bound.
_MAX_ID_LEN = 512
#: Mints refused because the shared ceiling was full — counted, never silent.
_overflow_refusals = 0
#: Bounded observability for the overflow condition: a sustained burst at the
#: ceiling must not itself produce an unbounded stream of log lines, so the
#: warning is rate-limited to at most one per window and the suppressed count is
#: folded into the next emitted line. This matches the "a bound bounds every
#: field it retains" invariant — the signal is as bounded as the state it reports.
_OVERFLOW_LOG_WINDOW_SECONDS = 60.0
#: deadline-clock time the last overflow warning was emitted; -inf so the first fires.
_overflow_last_logged_at = float("-inf")
#: Overflow refusals coalesced since the last emitted warning, reported in the next.
_overflow_suppressed = 0
#: Per-session cancellation generation: bumped by :func:`invalidate_session` on every
#: turn cancel. An approval captures it when it starts and mints only if it is
#: unchanged under the write lock, so a Stop that lands while the approval waits for
#: that lock leaves no grant behind, whether or not the caller passed ``withdraw_if``.
#: Bounded: the oldest entries are evicted past the cap, and a captured generation
#: whose entry was evicted reads as a mismatch, so eviction can only refuse a mint.
_cancel_generation: dict[str, int] = {}
_MAX_TRACKED_SESSIONS = 4096
_generation_seq = 0


@dataclass(frozen=True)
class _Grant:
    session_key: str
    tool_call_id: str
    request_digest: str
    token: str
    expires_at: float


_lock = threading.Lock()
_pending: dict[tuple[str, str], _Grant] = {}
_active: dict[str, _Grant] = {}


def request_digest(payload: Any) -> str:
    """Return stable bytes binding a capability to one exact request intent."""
    if not isinstance(payload, dict):
        raise TypeError("request intent must be an object")
    normalized = {
        "secret_name": payload.get("secret_name"),
        "method": payload.get("method"),
        "url": payload.get("url"),
        "headers": dict(payload.get("headers") or {}),
        "query": dict(payload.get("query") or {}),
        "json_body": payload.get("json_body"),
        "timeout_s": float(payload.get("timeout_s") or 20.0),
    }
    encoded = json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _prune(now: float) -> None:
    for key, grant in list(_pending.items()):
        if grant.expires_at <= now:
            _pending.pop(key, None)
    for token, grant in list(_active.items()):
        if grant.expires_at <= now:
            _active.pop(token, None)


def _request_arguments(tool_args: Any) -> Any:
    """Return the inner request arguments to digest, unwrapping a Codex wrapper.

    kiro-cli and goose hand the mediated-secret tool's bare arguments
    (``{secret_name, method, url, ...}``) as ``raw_tool_params``. codex-acp
    reuses its shell builder, so an MCP call arrives wrapped as
    ``{server, tool, arguments}`` with the real arguments one level down (see
    ``acp/_dispatch.classify_tool_call``). The capability CLAIM always digests
    the inner request fields the tool actually sends, so approval must digest the
    SAME inner representation or the two digests never match and every approved
    Codex MCP call is refused 403. Unwrap only the Codex shape — a payload
    carrying ``arguments`` as a dict while lacking the request's own
    ``secret_name`` at top level — so the bare-arguments path is untouched.
    """
    if (
        isinstance(tool_args, dict)
        and "secret_name" not in tool_args
        and isinstance(tool_args.get("arguments"), dict)
    ):
        return tool_args["arguments"]
    return tool_args


def _note_overflow(now: float) -> None:
    """Count an overflow refusal and emit a BOUNDED, coalescing warning.

    Called with ``_lock`` held at the one site a mint is refused for capacity.
    Without a signal here the refused mint returns empty and the downstream claim
    reports a generic "no matching approved tool call", so an operator cannot tell
    capacity overflow (the ceiling is full of outstanding approvals) from a
    genuine no-match. The warning is RATE-LIMITED to one per
    ``_OVERFLOW_LOG_WINDOW_SECONDS`` and folds the refusals suppressed since the
    last emit into the next line, so a sustained burst at the ceiling cannot turn
    this diagnostic into an unbounded log stream — the signal is as bounded as the
    state it reports.
    """
    global _overflow_refusals, _overflow_last_logged_at, _overflow_suppressed
    _overflow_refusals += 1
    if now - _overflow_last_logged_at >= _OVERFLOW_LOG_WINDOW_SECONDS:
        coalesced = _overflow_suppressed
        _overflow_suppressed = 0
        _overflow_last_logged_at = now
        logger.warning(
            "mediated-secret capability mint refused: %d outstanding approvals at "
            "the ceiling of %d (capacity overflow, not a no-match); %d further "
            "overflow refusal(s) coalesced since the last warning. Total overflow "
            "refusals: %d.",
            len(_pending) + len(_active),
            _MAX_OUTSTANDING,
            coalesced,
            _overflow_refusals,
        )
    else:
        _overflow_suppressed += 1


def mint_for_approved_call(
    *,
    session_key: str,
    tool_call_id: str,
    mcp_server_name: str,
    tool_name: str,
    tool_args: dict[str, Any],
    identity_trusted: bool,
    args_trusted: bool,
) -> str:
    """Mint a pending capability only for the trusted mediated-secret tool identity."""
    if (
        not session_key
        or not tool_call_id
        or mcp_server_name != _TOOL_SERVER
        or tool_name != _TOOL_NAME
        or not identity_trusted
        or not args_trusted
    ):
        return ""
    if len(session_key) > _MAX_ID_LEN or len(tool_call_id) > _MAX_ID_LEN:
        return ""
    try:
        digest = request_digest(_request_arguments(tool_args))
    except (TypeError, ValueError, OverflowError):
        return ""
    now = platform_compat.deadline_now()
    grant = _Grant(
        session_key=session_key,
        tool_call_id=tool_call_id,
        request_digest=digest,
        token=secrets.token_urlsafe(32),
        expires_at=now + _PENDING_TTL_SECONDS,
    )
    with _lock:
        _prune(now)
        # One ceiling over pending AND active. Re-minting the same
        # (session_key, tool_call_id) replaces its own pending grant and does
        # not grow the count, so it is exempt; any other mint at the ceiling is
        # refused (counted) rather than evicting a valid grant.
        key = (session_key, tool_call_id)
        if key not in _pending and len(_pending) + len(_active) >= _MAX_OUTSTANDING:
            _note_overflow(now)
            return ""
        _pending[key] = grant
    return grant.token


def mint_for_gate_event(session_key: str, gate_event: Any) -> str:
    """:func:`mint_for_approved_call` from the ACP permission event being approved.

    The one spelling both approval transports (``AcpClient`` and
    ``AcpSessionHandle``) use, so their mint conditions cannot drift. Returns
    ``""`` for an event with no trusted tool arguments, which is every tool call
    but the mediated-secret one.
    """
    if gate_event is None or not isinstance(gate_event.raw_tool_params, dict):
        return ""
    return mint_for_approved_call(
        session_key=session_key,
        tool_call_id=gate_event.tool_call_id or "",
        mcp_server_name=gate_event.mcp_server_name or "",
        tool_name=gate_event.tool_name or "",
        tool_args=gate_event.raw_tool_params,
        identity_trusted=bool(gate_event.mcp_identity_trusted),
        args_trusted=bool(gate_event.raw_params_trusted),
    )


def invalidate_for_gate_event(session_key: str, gate_event: Any) -> None:
    """:func:`invalidate_call` for a denied or canceled ACP permission event."""
    if gate_event is not None and gate_event.tool_call_id:
        invalidate_call(session_key, gate_event.tool_call_id)


def revoke_minted(session_key: str, tool_call_id: str, token: str) -> None:
    """Remove a mint whose ACP approval response failed to reach the harness.

    Both stages: the grant may still be pending, or a caller may already have
    claimed it into ``_active`` while the write was draining. Either way the
    approval never reached the harness, so nothing minted for it may be consumed.
    """
    with _lock:
        grant = _pending.get((session_key, tool_call_id))
        if grant is not None and secrets.compare_digest(grant.token, token):
            _pending.pop((session_key, tool_call_id), None)
        active = _active.get(token)
        if (
            active is not None
            and active.session_key == session_key
            and active.tool_call_id == tool_call_id
        ):
            _active.pop(token, None)


class ApprovalMint:
    """The capability mint of ONE approval, taken at the last moment before it is written.

    :meth:`mint` is meant to run as the final check under the transport's write
    lock, after the withdrawal, liveness and grant-deadline checks: a grant that
    exists before then could be claimed while the approval still waits for the
    lock, and stopping the member could not withdraw it then. :meth:`settle`
    revokes the grant unless the answer went out.

    Construct it when the approval STARTS: it records the session's cancellation
    generation then, and :meth:`mint` leaves no grant if a turn cancel bumped that
    generation in the meantime (a Stop while the approval waited for the lock),
    whatever optional withdrawal check the caller did or did not pass.
    """

    __slots__ = (
        "_aws_token",
        "_connection_token",
        "_gate_event",
        "_generation",
        "_owner",
        "_session_key",
        "_token",
    )

    def __init__(self, session_key: str, gate_event: Any, owner: Any = None) -> None:
        self._session_key = session_key
        self._gate_event = gate_event
        # The session's own transport object, which an AWS access approval keeps
        # so a later hand-out can check the session is still on its process.
        self._owner = owner
        self._token = ""
        self._connection_token = ""
        self._aws_token = ""
        self._generation = _cancel_generation_of(session_key) if session_key else 0

    @property
    def applies(self) -> bool:
        """Whether this approval is for the mediated-secret tool at all.

        Every other approval mints nothing, so a transport hands it no extra
        write check and its answer is sent exactly as before.
        """
        return self._is_mediated() or self._is_connection() or self._is_aws_access()

    def _is_aws_access(self) -> bool:
        """The AWS access tool (``aws_vend``), by the transport's trusted identity."""
        from kiro_crew.aws_vend import state as aws_state

        return self._gate_event is not None and aws_state.is_access_call(self._gate_event)

    def _is_mediated(self) -> bool:
        event = self._gate_event
        return (
            event is not None
            and getattr(event, "mcp_server_name", None) == _TOOL_SERVER
            and getattr(event, "tool_name", None) == _TOOL_NAME
        )

    @property
    def for_connection(self) -> bool:
        """Whether this approval is for a Crew-owned Connection's tool."""
        return self._is_connection()

    @property
    def once_only(self) -> bool:
        """Whether the harness is answered allow-once whatever was pressed.

        A Crew-owned Connection's tool and the AWS access tool: an allow-always
        would stop the harness asking, and the next call would then reach a route
        that refuses it for want of an approval.
        """
        return self.for_connection or self._is_aws_access()

    def _is_connection(self) -> bool:
        """A tool of a Crew-owned Connection this session reaches through its bridge.

        Always False unless ``dashboard.feature_previews.crew_oauth`` projected a bridge for it.
        """
        event = self._gate_event
        if event is None or not self._session_key:
            return False
        from kiro_crew.connections import crew_oauth_proxy

        # The stated server, else pi's envelope owner: a match only ever adds the
        # allow-once downgrade and a mint attempt, which ``note_approval`` gates.
        server = getattr(event, "mcp_server_name", None) or ""
        server = server or crew_oauth_proxy.connection_identity(event)[0]
        return crew_oauth_proxy.is_connection_server(self._session_key, server)

    def mint(self) -> None:
        if not self.applies or _cancel_generation_of(self._session_key) != self._generation:
            return
        if self._is_connection():
            from kiro_crew.connections import crew_oauth_proxy

            # The proxy forwards this call only against this approval.
            self._connection_token = crew_oauth_proxy.note_approval(
                self._session_key, self._gate_event
            )
            return
        if self._is_aws_access():
            from kiro_crew.aws_vend import state as aws_state

            # Recorded only for a call the hold saw (``aws_vend.hold``), so an
            # approval a rung wrote without asking it authorizes nothing.
            self._aws_token = aws_state.note_approval(
                self._session_key, self._gate_event, self._owner
            )
            if self._aws_token and _cancel_generation_of(self._session_key) != self._generation:
                aws_state.revoke_approval(self._aws_token)
                self._aws_token = ""
            return
        token = mint_for_gate_event(self._session_key, self._gate_event)
        if not token:
            return
        # Checked again AFTER the insert: a cancel landing between the check above
        # and the insert bumped the generation, so the grant it could not see is
        # removed here; one landing after this check removes the grant itself.
        if _cancel_generation_of(self._session_key) != self._generation:
            revoke_minted(self._session_key, self._gate_event.tool_call_id, token)
            return
        self._token = token

    def settle(self, *, sent: bool) -> None:
        if self._connection_token and not sent:
            from kiro_crew.connections import crew_oauth_proxy

            crew_oauth_proxy.revoke_approval(self._connection_token)
        if self._aws_token and not sent:
            from kiro_crew.aws_vend import state as aws_state

            aws_state.revoke_approval(self._aws_token)
        # A token is only ever minted from a non-None gate event.
        if self._token and not sent:
            revoke_minted(self._session_key, self._gate_event.tool_call_id, self._token)


def invalidate_call(session_key: str, tool_call_id: str) -> None:
    """Drop EVERY grant for one call id when its approval is canceled or denied.

    A grant must not outlive the approval decision for its call. ``mint`` fires on
    APPROVAL and the mint is keyed by ``(session_key, tool_call_id)``, so a call
    that was approved, then canceled or denied before the token was claimed, would
    otherwise leave its pending grant behind — and a later call reusing the SAME id
    with identical arguments could then claim that stale approval and send the
    secret-bearing request despite the denial. The deny/cancel path does not hold
    the mint token, so this invalidation is token-INDEPENDENT: it removes the
    pending grant for the id outright, and also any grant already moved to
    ``_active`` under that id (defense in depth, should a claim have raced the
    decision), so the current decision for the id is the only one that can
    authorize egress.
    """
    with _lock:
        _pending.pop((session_key, tool_call_id), None)
        for tok, grant in list(_active.items()):
            if grant.session_key == session_key and grant.tool_call_id == tool_call_id:
                _active.pop(tok, None)
    # Outside the lock: the AWS hand-out state has its own.
    from kiro_crew.aws_vend import state as aws_state

    aws_state.invalidate_call(session_key, tool_call_id)


def invalidate_session(session_key: str) -> None:
    """Drop every grant, pending or claimed, of one session when its turn is cancelled.

    An approval that already reached the harness keeps its grant for the queued
    call, so a turn the operator stops would otherwise leave that call able to
    claim and send the secret-bearing request without a fresh approval. Both ACP
    cancellation paths call this before the cancel goes out. Other sessions'
    grants are untouched, and a session with no key holds none.
    """
    global _generation_seq
    if not session_key:
        return
    with _lock:
        # A new generation first, so an approval already waiting for the write
        # lock sees that a cancel happened and mints nothing (ApprovalMint.mint).
        _generation_seq += 1
        _cancel_generation.pop(session_key, None)
        _cancel_generation[session_key] = _generation_seq
        while len(_cancel_generation) > _MAX_TRACKED_SESSIONS:
            _cancel_generation.pop(next(iter(_cancel_generation)))
        for key in [k for k in _pending if k[0] == session_key]:
            _pending.pop(key, None)
        for tok in [t for t, g in _active.items() if g.session_key == session_key]:
            _active.pop(tok, None)
    # Outside the lock: the connection proxy has its own.
    from kiro_crew.aws_vend import state as aws_state
    from kiro_crew.connections import crew_oauth_proxy

    crew_oauth_proxy.invalidate_session(session_key)
    aws_state.invalidate_session(session_key)


def _cancel_generation_of(session_key: str) -> int:
    with _lock:
        return _cancel_generation.get(session_key, 0)


def claim(session_key: str, tool_call_id: str, tool_args: dict[str, Any]) -> str:
    """Move one approved call's pending token into the endpoint-consumable set."""
    try:
        digest = request_digest(tool_args)
    except (TypeError, ValueError, OverflowError):
        return ""
    with _lock:
        now = platform_compat.deadline_now()
        stale = _pending.get((session_key, tool_call_id))
        if stale is not None and stale.expires_at <= now:
            # Named apart from a no-match so an operator can tell an approval that
            # waited too long from a forged or replayed claim.
            logger.warning(
                "mediated-secret capability claim refused: the approval for "
                "tool_call_id=%s expired before the call ran",
                tool_call_id[:64],
            )
        _prune(now)
        grant = _pending.pop((session_key, tool_call_id), None)
        if grant is None or not secrets.compare_digest(grant.request_digest, digest):
            return ""
        # A claimed grant is consumed on the next request, so it gets the short
        # lifetime from here on, whatever was left of the queued-call budget.
        grant = replace(grant, expires_at=now + _TTL_SECONDS)
        _active[grant.token] = grant
        return grant.token


def consume(session_key: str, token: str, tool_args: dict[str, Any]) -> bool:
    """Verify and irreversibly consume a capability bound to this exact request."""
    if not token:
        return False
    try:
        digest = request_digest(tool_args)
    except (TypeError, ValueError, OverflowError):
        return False
    with _lock:
        now = platform_compat.deadline_now()
        _prune(now)
        grant = _active.pop(token, None)
        return bool(
            grant is not None
            and secrets.compare_digest(grant.session_key, session_key)
            and secrets.compare_digest(grant.request_digest, digest)
        )
