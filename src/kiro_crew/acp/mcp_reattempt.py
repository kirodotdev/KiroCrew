"""Bounded re-attempt of an MCP server that lacked credentials, started too slowly, or dropped.

A stdio MCP server whose signer resolves credentials lazily (``mcp-proxy-for-aws``
is the reported case) fails its first ``initialize`` when the session starts
before any credential exists, then works once a credential is vended later in
the session. The engine marks such a server ``failed`` and never initializes it
again on its own, so its tools stay missing for the whole session.

On a host that takes ``_kiro/mcp/resetServer`` (KAS), Crew asks the engine to
connect the server again at a turn start, at most :data:`MAX_ATTEMPTS` times per
server per session. Two readings decide which failures qualify:
:func:`is_recoverable_auth_failure`, an error that reads as a missing or rejected
credential, which a later credential can cure; and :func:`is_start_timeout_failure`,
a start that ran out of time (a slow credential or cache warm-up), which a later
attempt can finish. A failure the session never saw start qualifies too, whatever
its error: KAS keeps one binding per identical declaration and hands a later session
the one that already failed, and a launcher entry is the same declaration in every
chat of its agent (``kas_env_launch.SHARED_SESSION``), so nothing started it for this
session (``session_handle_mcp._note_mcp_sign_in_status``). Any other start failure
(a bad command, a crash, a protocol error) is left alone: re-running it costs a
process spawn and cannot succeed. A
kiro-cli session is not re-attempted: that engine exposes no client request that
re-initializes one server, so the session's MCP report names a credential failure
for a restart instead.

A required managed server that ran out of time starting is also re-attempted
earlier: the KAS readiness barrier (``session_handle_mcp.wait_mcp_ready``)
re-attempts it once, while the session start is still waiting for it.

A connected server that loses its connection mid-session (a stdio server whose
process exited) is the third: KAS keeps it ``connected`` and fails each later
call with :data:`MCP_NOT_CONNECTED`. Such a failed call
(``session_handle_mcp._note_mcp_call_disconnected``) queues the server for the
same turn-start re-attempt, from the same per-server budget.

:func:`is_sse_fallback_failure` reads the one failure KAS reports for a remote OAuth
server it holds no grant for, the error its legacy SSE fallback gets back; the
KAS sign-in probe (``session_handle_mcp._probe_mcp_sign_in``) runs on it. A remote
server re-attempted for a start timeout is probed once too, without consulting the
grant vault: a saved sign-in whose refresh hangs fails this way on every
re-attempt, and only signing in again replaces it. Its answer counts only when a
user message names the server after a re-attempt sent since its last connect also
timed out, and never for a server :func:`mcp_pre_registered` names.

:func:`sandbox_refusal_hint` reads one failure no re-attempt can cure: the engine
refusing, under an organization's sandbox rule, every server it would start
itself. The readiness barrier's start error carries its wording.

:func:`retried_over_loopback` is the one re-attempt of a whole session start:
when the engine refused Crew's own stdio servers under an organization's sandbox
rule (:class:`SandboxRuleRefusal`, decided by
``kas_registry_loopback.sandbox_rule_refused``), the start runs once more with
them as web entries on Crew's loopback site.
"""

from __future__ import annotations

import functools
import logging
import re
import time
import weakref
from collections.abc import Awaitable, Callable, Container, Mapping
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.acp.transport_errors import is_auth_failure_output
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.kas_registry_loopback import LOOPBACK_HOST
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway.backend_handshake import INITIALIZE_DEADLINE_REASON
from kiro_crew.mcp_utils import KIRO_OAUTH_KEY, kiro_entry_client_id

logger = logging.getLogger(__name__)

#: Re-attempts per server per session. Each is one connect attempt of a server
#: that is already failed or dropped, so a server that never recovers costs at
#: most this many spawns over the session's life.
MAX_ATTEMPTS = 3

#: KAS's ``rawOutput.message`` for a call to a server whose transport closed.
MCP_NOT_CONNECTED = "MCP tool call failed: Not connected"

# Wording of a credential that is absent, the case a later vend cures. Word-
# bounded so that an error naming an "author" or a port "4013" is not read as
# one. The word "credential" alone does not qualify: a start failure that merely
# mentions one ("loaded credentials from profile default", then a crash) is not
# cured by a later credential, so it counts only next to wording that says the
# credential is absent or bad. A hyphen right after the word makes it part of a
# program or file name (a credential helper such as ``git-credential-manager``),
# and a missing program is a start failure a later credential cannot cure. A
# refused or expired login is not spelled here: it is the shared auth
# vocabulary, ``transport_errors.is_auth_failure_output``.
_CREDENTIAL_ABSENT = re.compile(
    r"\b(?:"
    r"(?:no|missing|invalid|expired|bad|partial)\s+(?:[\w-]+\s+){0,2}credentials?"
    r"|(?:unable|failed|could\s+not|cannot|can't)\s+(?:to\s+)?"
    r"(?:locate|load|find|resolve|obtain|get|refresh|retrieve)\s+"
    r"(?:[\w-]+\s+){0,2}credentials?"
    r"|credentials?\b(?!-)[^\n]{0,40}?\b(?:not\s+(?:found|available|provided|set)"
    r"|missing|expired|invalid|rejected|unavailable|required)"
    r"|(?:security|session)\s+token\b[^.\n]{0,60}?\bexpired"
    r"|nocredentials\w*"
    r")\b",
    re.IGNORECASE,
)


def is_recoverable_auth_failure(error_message: object) -> bool:
    """Whether a failed server's error reads as a credential it lacked."""
    if not isinstance(error_message, str) or not error_message:
        return False
    if _CREDENTIAL_ABSENT.search(error_message) is not None:
        return True
    return is_auth_failure_output(error_message)


# KAS's wording for a refresh the token endpoint answered with a client error
# and no OAuth error code. Anchored on the closing parenthesis: the engine names
# a code there only for ``server_error`` and ``temporarily_unavailable``, and a
# 5xx or an unreachable endpoint may answer the same tokens later.
_REFRESH_REFUSED = re.compile(r"could not be refreshed \(token endpoint answered (4\d\d)\)")
# Timeouts, early-data refusals and throttling do not reject the saved sign-in.
_TRANSIENT_REFRESH_STATUSES = frozenset({408, 425, 429})
# An OAuth error code as the whole message: KAS reports a token endpoint's own
# ``error`` that way when it is neither one it drops the tokens for nor one it
# reads as passing.
_OAUTH_ERROR_CODE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+")
_PASSING_OAUTH_ERRORS = frozenset({"server_error", "temporarily_unavailable"})


def is_refused_sign_in(error_message: object) -> bool:
    """Whether a failed server's error says its OAuth server refused the saved sign-in.

    KAS deletes a remote server's tokens, and reports ``failedAuthorization``,
    only for ``invalid_grant``, ``invalid_client`` and ``unauthorized_client``.
    Any other refusal of a refresh keeps the tokens and reports the server
    ``failed`` with one of the two shapes read here, so signing in again is the
    only cure. An answer a later attempt may reverse (a 5xx, an unreachable
    endpoint, ``server_error``) is not one: a sign-in reset drops the tokens.
    """
    if not isinstance(error_message, str) or not error_message:
        return False
    if match := _REFRESH_REFUSED.search(error_message):
        return int(match.group(1)) not in _TRANSIENT_REFRESH_STATUSES
    return (
        _OAUTH_ERROR_CODE.fullmatch(error_message) is not None
        and error_message not in _PASSING_OAUTH_ERRORS
    )


# A host's own connect timeout ("connection timed out after 60000ms" from KAS).
# Word-bounded so a config error that merely names a "timeout" does not qualify.
_TIMED_OUT = re.compile(r"\btimed\s+out\b", re.IGNORECASE)


def is_start_timeout_failure(error_message: object) -> bool:
    """Whether a failed server's error reads as a start that ran out of time.

    True for the gateway's first-``initialize`` deadline
    (:data:`~kiro_crew.mcp_gateway.backend_handshake.INITIALIZE_DEADLINE_REASON`)
    and for a host connect timeout. A bad command, a crash or a protocol error
    is not one: a second spawn of it fails the same way.
    """
    if not isinstance(error_message, str) or not error_message:
        return False
    if INITIALIZE_DEADLINE_REASON in error_message:
        return True
    return _TIMED_OUT.search(error_message) is not None


#: Node's fetch error for a request whose connection was refused, reset or closed
#: under it; KAS reports a failed connect's ``error.message`` whole, so the cause
#: that names which never reaches the status entry.
_FETCH_FAILED = "fetch failed"


def is_front_connection_failure(
    error_message: object, stub_session_token: str, server: str
) -> bool:
    """Whether a failed server lost its connection to Crew's loopback HTTP front.

    A stopping gatewayd closes its keep-alive connections, and a POST the engine
    writes onto one fails with :data:`_FETCH_FAILED`; the next connect waits on the
    socket the gateway holds and reaches the next daemon. Only for a *server* this
    session (*stub_session_token*) was granted on the front: an engine-run http
    server's ``fetch failed`` says nothing about gatewayd. The front runs only with
    the Runtime Fabric on; off this is always ``False``.
    """
    if not runtime_fabric_on():
        return False
    if error_message != _FETCH_FAILED:
        return False
    from kiro_crew.mcp_gateway import http_session  # noqa: PLC0415

    return http_session.served_on_front(stub_session_token, server)


#: What KAS reports for a POST the front answered with an error status and no body, as
#: it does while it cannot open the session (a restarting daemon, no descriptors left).
_FRONT_REFUSED = "Error POSTing to endpoint:"
#: How a start that ran into a passing shortage reads: gatewayd refusing a start while
#: it is full, a spawn the host refused, and the front holding a server back because the
#: engine's organization rule did not arrive in time.
_SHORTAGE = re.compile(
    r"^MCP gateway at capacity for (?!.*circuit breaker OPEN)"
    r"|^spawn .* (?:EAGAIN|EMFILE|ENFILE|ENOMEM)$|named no organization rule for this session within"
)
#: How a start reads whether it met a shortage or its server is broken (not signed in, not
#: installed): the server gone before the handshake, a stub or launcher that ended, and
#: gatewayd's breaker, which opens on either. ``mcp_start_history_fabric`` tells them apart.
_SHORTAGE_OR_BROKEN = re.compile(
    r"^MCP gateway at capacity for .*circuit breaker OPEN"
    r"|^(?:the MCP server '.*' did not start: )?backend gone: "
    r"|^Connection closed\Z|^the MCP server is not accepting requests\Z"
)
#: :func:`start_reattempt_reason`'s answer for a lost front connection, the one failure
#: that is over within seconds and so is re-attempted at once (:func:`reattempt_front_now`).
LOST_FRONT = "lost its front connection starting"


def is_passing_shortage(error_message: object, stub_session_token: str, server: str) -> bool:
    """Whether a failed server's start met a shortage that a later start may not.

    One shared engine's death moves dozens of chats at once, so the shortage that killed
    it (no process or descriptor left, gatewayd's breaker open) would take the server from
    all of them for good. A failure a broken server gives too counts only for one that
    connected here lately: each try of the others ends the same way, on an engine whose
    chats wait behind it. The front's empty refusal (:data:`_FRONT_REFUSED`) counts only
    for a *server* this session was granted there. Off this is always ``False``.
    """
    if not runtime_fabric_on() or not isinstance(error_message, str):
        return False
    if _SHORTAGE.search(error_message) is not None:
        return True
    if _SHORTAGE_OR_BROKEN.search(error_message) is not None:
        from kiro_crew.acp.mcp_start_history_fabric import may_recover  # noqa: PLC0415

        return may_recover(server)
    if error_message.strip() != _FRONT_REFUSED:
        return False
    from kiro_crew.mcp_gateway import http_session  # noqa: PLC0415

    return http_session.served_on_front(stub_session_token, server)


#: Tries a server gets while each fails on a passing shortage, on top of
#: :data:`MAX_ATTEMPTS`: a shortage can outlast three turns of a busy chat. The waits
#: between them double from the first to the longest, so ten reach about a quarter hour.
SHORTAGE_TRIES = 10
_SHORTAGE_FIRST_WAIT_SECS = 15.0
_SHORTAGE_LONGEST_WAIT_SECS = 120.0
#: Per session: each server's shortage tries so far and when the next one may go.
_SHORTAGES: "weakref.WeakKeyDictionary[Any, dict[str, tuple[int, float]]]" = (
    weakref.WeakKeyDictionary()
)


def note_start_status(handle: Any, server: str, status: object) -> None:
    """Record whether *server* is up in *handle*'s session (``may_recover``). Off: nothing."""
    if runtime_fabric_on():
        from kiro_crew.acp.mcp_start_history_fabric import note_status  # noqa: PLC0415

        note_status(handle, server, status)


def note_shortage(handle: Any, server: str, error_message: object) -> None:
    """A re-attempt of *server* failed on a passing shortage: give the try back, later.

    Off, and for any other failure, it changes nothing: the try stays spent.
    """
    if not runtime_fabric_on():
        return
    token = getattr(handle, "stub_session_token", "") or ""
    if not is_passing_shortage(error_message, token, server):
        return
    held = _SHORTAGES.setdefault(handle, {})
    tries = held.get(server, (0, 0.0))[0]
    if tries >= SHORTAGE_TRIES or handle._mcp_reattempt_counts.get(server, 0) < 1:
        return
    wait = min(_SHORTAGE_FIRST_WAIT_SECS * 2**tries, _SHORTAGE_LONGEST_WAIT_SECS)
    held[server] = (tries + 1, time.monotonic() + wait)
    counts = handle._mcp_reattempt_counts
    counts[server] -= 1
    if not counts[server]:
        del counts[server]  # as never tried: a zero would be refused a place it holds


def shortage_holds(handle: Any, server: str) -> bool:
    """Whether *server*'s next try still waits out its last shortage. Off: never."""
    if not runtime_fabric_on():
        return False
    return time.monotonic() < _SHORTAGES.get(handle, {}).get(server, (0, 0.0))[1]


def start_reattempt_reason(error_message: object, handle: Any, server: str) -> str:
    """Why a failed start may be re-attempted, as the barrier's log line says, or ``""``."""
    if is_start_timeout_failure(error_message):
        return "timed out starting"
    if not runtime_fabric_on():
        return ""
    token = getattr(handle, "stub_session_token", "") or ""
    if is_front_connection_failure(error_message, token, server):
        return LOST_FRONT
    if is_passing_shortage(error_message, token, server):
        return "met a passing shortage starting"
    return ""


def reattempt_front_now(handle: Any, names: list[str]) -> None:
    """Connect *names* again at once: servers whose front connection closed under the connect.

    A gatewayd restart is over within seconds and the reconnect waits for the next daemon,
    so these need not wait for the next turn start. Each attempt counts in the session's
    per-server budget (:data:`MAX_ATTEMPTS`). A server of Crew's own is left out: the
    readiness barrier re-attempts it, and a reset already under way would refuse the
    barrier's. One the runtime refuses now stays waiting for the next turn start.
    """
    if not names or not handle._session_id:
        return
    begin = getattr(handle._runtime, "begin_mcp_reattempt", None)
    if begin is None:
        return
    from kiro_crew.acp.mcp_session_report import (  # noqa: PLC0415
        BUCKET_CAP,
        NAME_CAP,
        sanitize_sink_text,
    )

    session_id = handle._session_id
    if (report := getattr(handle, "_mcp_report", None)) is not None:
        # The chat waits for these instead of being told they failed (``mcp_problems``).
        running: set[tuple[str, str]] = getattr(handle._runtime, "_mcp_reattempts", set())
        report.reconnecting = lambda name: (session_id, name) in running
    for name in names:
        attempts = handle._mcp_reattempt_counts.get(name, 0)
        if name in KIROCREW_BIN_MCP_SERVERS or attempts >= MAX_ATTEMPTS:
            continue
        if not attempts and len(handle._mcp_reattempt_counts) >= BUCKET_CAP:
            continue
        if not begin(handle._session_id, name):
            continue
        # A failed entry the host sent before it acts on the reset is the old failure.
        handle._mcp_reattempt_phase[name] = "sent"
        handle._mcp_reattempt_counts[name] = attempts + 1
        logger.info(
            "MCP server %s on %s lost its front connection starting; re-attempting it now",
            sanitize_sink_text(name, NAME_CAP),
            handle._session_id,
        )


#: How the legacy SSE transport reports a stream request answered with anything but
#: 200; the status code follows in parentheses.
_SSE_NON_200 = "SSE error: Non-200 status code"
_SSE_STATUS = re.compile(re.escape(_SSE_NON_200) + r" \((\d{3})\)")


def is_sse_fallback_failure(error_message: object) -> bool:
    """Whether a failed server's error is its legacy SSE fallback's non-200 answer.

    KAS reports a remote OAuth server it holds no grant for this way
    (``SSE error: Non-200 status code (405)``), with any status code, and one
    whose stored grant the server refuses at connect.
    """
    return isinstance(error_message, str) and _SSE_NON_200 in error_message


def mcp_pre_registered(
    spec: object, wire_servers: object, admitted: Container[str]
) -> frozenset[str]:
    """The names of one session's MCP servers whose entry names an OAuth client id.

    Pure, and never raises. Read from the agent spec's ``mcpServers`` map and the
    ``mcpServers`` array the session sent, the sources of
    ``session_handle_mcp.mcp_network_urls``; a name counts when either names a
    client id (``mcp_utils.kiro_entry_client_id``), or a non-empty
    ``oauth.clientId`` beside an empty top-level one. The engine may sign such a
    client in with a client secret and then key its tokens by that secret too,
    which ``mcp_grant_kas.kas_saved_sign_in_names`` cannot name, so its sign-in
    cannot be kept apart from the vault. Only a name in *admitted* (the
    session's ``mcp_network_urls``) counts, so the set keeps that map's bounds;
    a name the map left out has no url to probe, so it is never taken.
    """
    names: set[str] = set()

    def _add(name: object, entry: object) -> None:
        if isinstance(name, str) and name in admitted and isinstance(entry, dict):
            oauth = entry.get(KIRO_OAUTH_KEY)
            nested = oauth.get("clientId") if isinstance(oauth, dict) else None
            # Either spelling counts on its own: an empty top-level ``clientId``
            # clears the id, yet the block's secret may still reach the engine.
            if kiro_entry_client_id(entry) or (isinstance(nested, str) and nested.strip()):
                names.add(name)

    try:
        servers = spec.get("mcpServers") if isinstance(spec, Mapping) else None
        if isinstance(servers, Mapping):
            for name, entry in servers.items():
                _add(name, entry)
        if isinstance(wire_servers, (list, tuple)):
            for element in wire_servers:
                if isinstance(element, Mapping):
                    _add(element.get("name"), element)
    except Exception:
        logger.debug("MCP pre-registered clients unreadable", exc_info=True)
    return frozenset(names)


def is_sse_passing_failure(error_message: object) -> bool:
    """Whether that fallback's stream request was answered with a status that passes.

    A ``5xx``, or a ``408``, ``425`` or ``429`` (:data:`_TRANSIENT_REFRESH_STATUSES`):
    the server erred or asked for a later try, so a stored grant was not refused there.
    """
    match = _SSE_STATUS.search(error_message) if isinstance(error_message, str) else None
    if match is None:
        return False
    status = int(match.group(1))
    return status >= 500 or status in _TRANSIENT_REFRESH_STATUSES


#: The engine's ``errorMessage`` for a server it refused to start itself under an
#: organization's sandbox rule. Matched whole, so any other wording gets no hint.
_SANDBOX_REFUSAL = "Your organization requires the sandbox for MCP servers, and it is not running."


def sandbox_refusal_hint(state: object, error_message: object) -> str:
    """What the engine's sandbox refusal means, for a start error; ``""`` otherwise.

    The engine refuses every server it would start itself, and a start error
    names only the first required one, so it reads as that one server's own
    fault. The hint never advises a step that would drop the organization's rule.
    """
    if state != "failed" or error_message != _SANDBOX_REFUSAL:
        return ""
    return (
        " This is not a fault in the named server, and turning it off will not help."
        " Kiro starts no Kiro Crew tool server when it cannot read your account's rules,"
        " or when your organization requires Kiro's sandbox and that sandbox is not"
        " running. If you signed in with an API key, check the key first: a wrong"
        " key gives this error (Settings → Kiro account). If the key is right,"
        " check with your organization's admin."
    )


class SandboxRuleRefusal(AcpRuntimeError):
    """A start whose stdio servers of Crew's the engine refused under the sandbox rule."""


def retried_over_loopback(
    start: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Run a session start once more, with web entries, after a :class:`SandboxRuleRefusal`.

    Wraps ``create_session`` and ``load_session``. The refused start has freed
    its session by the time it raises. Every start decides for itself, from its
    own frames: nothing is remembered, so a later start whose rules the engine
    cannot read is not sent web entries. Without a listener, and on Windows,
    the refusal stands.
    """

    @functools.wraps(start)
    async def run(self: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return await start(self, *args, **kwargs)
        except SandboxRuleRefusal:
            if platform_compat.IS_WINDOWS:
                # shortcut: only kiro-cli's engine refuses today, and this retry has
                # not been run on Windows. The refusal stands there until it has.
                raise
            from kiro_crew.dashboard import registry_loopback_site  # noqa: PLC0415

            port = await registry_loopback_site.web_port()
            if not port:
                raise
            logger.info(
                "the organization's sandbox rule refused Crew's stdio MCP servers on "
                "runtime pid %s; starting the session with them as web entries on %s:%s",
                self.pid,
                LOOPBACK_HOST,
                port,
            )
            return await start(self, *args, **{**kwargs, "crew_web_port": port})

    # Name the wrapper's code after the method, as the Bot-chat start record
    # above it does (a coroutine's and a task's repr print it).
    code = run.__code__  # type: ignore[attr-defined]
    if hasattr(code, "co_qualname"):
        run.__code__ = code.replace(  # type: ignore[attr-defined]
            co_name=start.__name__, co_qualname=start.__code__.co_qualname  # type: ignore[attr-defined]
        )
    return run
