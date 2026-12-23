"""A mid-session MCP sign-in on an engine the gateway's chats share (runtime fabric on).

Loaded only with the ``runtime_fabric`` preview on:
``kas_mcp_lazy_sign_in.deliver_mid_session_consent`` reads the switch first and asks
:func:`turn_holder` only when main's rule (``lone_holder``) found no session. Off,
main's rule alone decides.

The engine's link names no session, and main refuses it unless exactly one session
on the runtime holds the server and nothing unseen might, because a link handed to
the wrong session would bind a sign-in to a connection that session does not use.
With the fabric on, chats share one engine by default, so two chats holding one
OAuth-gated remote server is the ordinary case: after the authorization server
forgets its tokens, every re-sign-in is refused, the chat that needs it is shown no
card, and its tool call fails with "more than one session may hold that MCP server".

On an engine the fabric placed, every session shares the engine's connections: every
lease on it was taken under a ``ChatRuntimeKey`` whose ``trust_scope`` names the
gateway's one sharing pool (``chat_runtime_sharing_fabric.share_principal_of``), and a
child, a workflow step or a chat's background session joins its own chat's process.
So when every live lease on the runtime carries one trust scope, every session there,
seen or not, is in that pool. The engine keeps one connection to such a server per
chat, a child on its parent's (``kas_mcp_session_scope``), and every one of them keeps
the sign-in under one key (the server's URL, headers and OAuth config). A sign-in
finished from any of them serves them all: the others read it at their next 401. This
holds on a Shared Crew gateway as on one person's: the owner and every admitted
teammate share engines as one person's chats do.

Which chat is shown the link: the one that called. The 401 came from a call, and the
engine announced that call on its session, or Crew sent it for an MCP App view, before it
left (``kas_mcp_open_calls_fabric.callers``). So the link goes to the likeliest caller
whose MCP report holds the server (``server_claim`` ``held``) and whose chat draws the
card (it installed the session's consent hook at turn admission). Two chats that call at
once meet the 401 on two connections, which open two flows: a caller already shown another
open flow of the server is passed over (:func:`flow_open`), so each chat gets a card, as
on an engine of its own. Which of several fresh callers a link is for is a likely guess,
so the ones passed over are kept with it (:func:`might_wait`): one that still has its call
open and no card a moment later is told which chat has it. A link that names no flow may
be a re-send of the one a caller was shown, so it passes nobody over.

When no chat that draws cards has such a call (a sub-agent called, or the engine did not
name the call's server), a session whose turn is running and holds the server gets the
link (``session_prompt_unanswered``). Of several, one running a person's turn comes first
(:func:`note_turn`, which each dashboard chat calls at turn admission: a ledger worker is
a dashboard chat too, so a consent hook alone does not tell where the person looks), then
one a dashboard chat shows, then the turn the engine was sent first (the lowest unanswered
prompt request id); one already shown another open flow comes last.
When no chat shows any of them (sub-agents), the link goes to an idle dashboard chat
that holds the server, the one whose person's turn was latest: nobody can act on a card
no chat draws, and a sign-in finished from any of them serves them all.
A re-sent link of a flow already shown stays with the session it went to while that
session lives and holds the server: the engine made a new code verifier, so only the
newest link can finish the sign-in, and moving it would leave the first card dead.

Only registered sessions are looked at. A session this runtime cannot see (a start
still running, an unconfirmed teardown, a native subagent) and a child announced to
another session are not, so with one pool proven the link is shown where main
refuses it with "a session this runtime cannot see may hold that MCP server" or
"another session's child session may hold that MCP server": such a session is in
that pool too. A running session whose report does not show the server (missing,
partial, not yet heard from the host) is not a candidate and does not block one.

Kept as main's refusal, with main's words: an engine no sharing lease names (a
registration lease names the runtime itself) or one beside a sharing lease, leases
under two scopes (a ``_place_alone`` start's scope is its own), a scope whose pool is
empty, and neither a caller nor a running holder. The explicit-sign-in
slot check runs after this, in main's code.

What this cannot tell, all within one pool: whose sub-agent called, when no chat that
draws cards did (the chat shown the link may then be another of the owner's chats, or a
teammate's on a Shared Crew gateway); which of two chats' cards finishes which chat's
held call, when both called within the same seconds; more open flows than
running holders (a chat and its worker both on one connection need one), whose later
card replaces the earlier in the chat picked, so the earlier flow's held call waits for
its own attempt to end; a turn ended
by Crew without the engine's answer (a cancel never acknowledged, a stalled tool, the
turn ceiling) still reads as running.

A sign-in a chat was shown and that did not finish closes the engine to new chats
(:func:`close_after_failed_sign_in`, asked by ``settle_mid_session_sign_in`` for a
``_kiro/mcp/oauthCompleted`` without ``success: true`` whose flow is one this runtime
delivered and whose session is still the one the link went to). An engine keeps the client it
registered at the authorization server (dynamic client registration) for its whole life;
once the server forgets that client (a restart that drops its registrations), every
re-sign-in link the engine opens is refused at the server with 400
``unauthorized_client``, in the person's browser, where Crew never sees it, and the
engine's held call waits out its 300 s. Off, each chat has its own engine and a new chat's
engine registers again; on, a new chat would join the same engine and fail the same way.
So the closest thing Crew sees, the engine reporting that a sign-in a chat was shown
ended without success, retires the engine for new chats: a new chat founds its own engine,
which registers again. A sign-in of the same server that another chat finished meanwhile
proves the client, so the ones left open beside it close nothing (:func:`signed_in`).
The chats already there stay, so each of their calls to that server
meets the same refused link until they leave. Crew cannot tell that case from a person who
did not finish a sign-in in time or stopped the turn, so those retire the engine too; that
costs the next new chat one engine start, and the old engine drains and ends with its last
chat (a closed engine is never kept as the warm spare). An end nobody was shown a link
for says nothing about the client, so it leaves the engine open: a link Crew refused, a
flow forgotten past the cap, or a session that left before the end came. A stale client
still retires the engine then, at the next link a chat is shown and cannot use.

The end of a sign-in goes to the chat that shows its card twice: on its session's queue,
as main sends it, and to the hook the chat set (:func:`set_ended_hook`). No turn reads an
idle chat's queue, and its next turn drops what waits there, so with the queue alone an
idle chat that was handed the link would offer it for good.

Each function here whose first parameter is ``self`` takes an ``AcpRuntime``.

Instance fields read: ``_mcp_consent_hooks``, ``_mcp_lazy_sign_in_flows``,
``_mcp_reports``, ``_prompt_request_ids``, ``_routed_requests``, ``_session_queues``,
``pid``, ``session_prompt_unanswered``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Hashable
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from kiro_crew.acp import kas_mcp_open_calls_fabric as open_calls
from kiro_crew.acp.kas_mcp_lazy_sign_in import LazySignInFlow, flow_open
from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")

#: The ``error`` of the init-failure frame a failed sign-in becomes once it closed its
#: engine to new chats: a chat that stays there meets the same refused link again.
SIGN_IN_IN_NEW_CHAT = "sign-in did not finish; open a new chat to sign in"

#: Each engine's dashboard sessions, whether their latest turn is a person's, latest last.
_TURNS: WeakKeyDictionary[AcpRuntime, dict[str, bool]] = WeakKeyDictionary()
#: Each engine's open sign-ins of a server another chat has signed in to since.
_PROVEN: WeakKeyDictionary[AcpRuntime, set[LazySignInFlow]] = WeakKeyDictionary()
#: ``(session shown a link, server)`` -> the other sessions that link may be for, and whether
#: each was seen calling the server (False: only running a turn that holds it).
_MAYBE: WeakKeyDictionary[AcpRuntime, dict[tuple[str, str], tuple[frozenset[str], bool]]] = (
    WeakKeyDictionary()
)
#: Told ``(server, whether it signed in, the failure's text or "")``.
EndedHook = Callable[[str, bool, str], None]
_ENDED_HOOKS: WeakKeyDictionary[AcpRuntime, dict[str, EndedHook]] = WeakKeyDictionary()


def set_ended_hook(self: AcpRuntime, session_id: str, hook: EndedHook) -> None:
    """Have *hook* told when a mid-session sign-in *session_id* was shown ends."""
    hooks = _ENDED_HOOKS.setdefault(self, {})
    for gone in [sid for sid in hooks if sid not in self._session_queues]:
        del hooks[gone]
    hooks[session_id] = hook


def tell_ended(self: AcpRuntime, session_id: str, server_name: str, error: str | None) -> None:
    """The sign-in *session_id* was shown ended: *error* is None for a success."""
    hook = _ENDED_HOOKS.get(self, {}).get(session_id)
    if hook is None:
        return
    try:
        hook(server_name, error is None, error or "")
    except Exception:  # noqa: BLE001 -- a display hook never breaks the runtime
        logger.warning("MCP sign-in end hook failed", exc_info=True)


def note_turn(self: AcpRuntime, session_id: str, *, person: bool) -> None:
    """Record at its admission that *session_id*'s turn is, or is not, a person's."""
    turns = _TURNS.setdefault(self, {})
    for gone in [sid for sid in turns if sid == session_id or sid not in self._session_queues]:
        del turns[gone]
    turns[session_id] = person


def turn_holder(
    self: AcpRuntime, server_name: str, refusal: str, flow_id: str = ""
) -> tuple[str, str]:
    """The session shown *server_name*'s link on a one-pool engine, or ``""`` and *refusal*.

    *refusal* is main's reason (``lone_holder``); it is returned unchanged whenever
    this cannot name the session, so the engine's error reads as main's. *flow_id*
    is the link's ``oauthFlowId`` (``""`` without one).
    """
    clean = sanitize_sink_text(server_name, NAME_CAP)
    if not clean or clean != server_name or len(clean) >= NAME_CAP:
        return "", refusal
    if not one_pool(self):
        return "", refusal
    reports = self._mcp_reports()

    def holds(session_id: str) -> bool:
        report = reports.get(session_id)
        return report is not None and report.server_claim(clean) == "held"

    kept = _flow_session(self, clean, flow_id)
    if kept and holds(kept):
        logger.info(
            "Mid-session MCP sign-in link for %s stays with session %s, which this "
            "flow's link went to on this one-pool engine; main's rule refused it: %s",
            clean,
            kept,
            refusal,
        )
        return kept, ""

    def shown_another(session_id: str) -> bool:
        return bool(flow_id) and flow_open(self, session_id, server_name)

    running = [
        session_id
        for session_id in list(self._session_queues)
        if self.session_prompt_unanswered(session_id) and holds(session_id)
    ]
    calling = [
        session_id
        for session_id in open_calls.callers(self, server_name)
        if session_id in self._mcp_consent_hooks
        and holds(session_id)
        and not shown_another(session_id)
    ]
    if calling:
        chosen = calling[0]
    elif running:
        chosen = min(
            running,
            key=lambda session_id: (
                shown_another(session_id),
                *_pick_order(self, session_id),
            ),
        )
        if chosen not in self._mcp_consent_hooks:
            chosen = _latest_idle_chat(self, holds) or chosen
    else:
        return "", refusal
    maybe = _MAYBE.setdefault(self, {})
    for gone in [key for key in maybe if key[0] not in self._session_queues]:
        del maybe[gone]
    others = frozenset(calling or running) - {chosen}
    maybe[chosen, server_name] = (others, bool(calling))
    logger.info(
        "Mid-session MCP sign-in link for %s goes to session %s, with %d calling it and %d "
        "whose turn runs on this one-pool engine and holds it; main's rule refused it: %s",
        clean,
        chosen,
        len(calling),
        len(running),
        refusal,
    )
    return chosen, ""


def _latest_idle_chat(self: AcpRuntime, holds: Callable[[str], bool]) -> str:
    """The dashboard chat holding the server whose turn was latest, a person's first, or ``""``."""
    turns = _TURNS.get(self, {})
    chats = [
        session_id
        for session_id in turns
        if session_id in self._session_queues
        and session_id in self._mcp_consent_hooks
        and holds(session_id)
    ]
    return next((sid for sid in reversed(chats) if turns[sid]), chats[-1] if chats else "")


def _pick_order(self: AcpRuntime, session_id: str) -> tuple[bool, bool, int, str]:
    """Sort key: a person's turn first, then a dashboard chat's, then the turn sent first.

    A dashboard chat, a ledger worker's included, installs its session's consent hook at
    turn admission (``_watch_mcp_consent_between_turns``); a sub-agent or a workflow step
    does not. Request ids grow by one per request, so the lowest unanswered prompt
    id is the turn the engine has owed longest. The id breaks a tie.
    """
    first = min(
        (
            req_id
            for req_id in self._prompt_request_ids
            if self._routed_requests.get(req_id) == session_id
        ),
        default=0,
    )
    person = _TURNS.get(self, {}).get(session_id, False)
    return not person, session_id not in self._mcp_consent_hooks, first, session_id


def _flow_session(self: AcpRuntime, server_name: str, flow_id: str) -> str:
    """The live session an earlier link of flow *flow_id* for *server_name* went to, or ``""``.

    Live means its queue is still the one that link was put on: a session that left,
    or a new one registered under its id, keeps nothing.
    """
    flows = getattr(self, "_mcp_lazy_sign_in_flows", None) if flow_id else None
    flow = flows.get(flow_id) if flows else None
    if flow is None or flow.server_name != server_name:
        return ""
    if self._session_queues.get(flow.session_id) is not flow.queue:
        return ""
    return str(flow.session_id)


def signed_in(self: AcpRuntime, server_name: str) -> None:
    """A sign-in for *server_name* finished: the engine's client is known to its server.

    The other open sign-ins of that server (each chat has a connection of its own) say
    nothing against that client when nobody finishes them, so their ends close nothing.
    """
    open_now = set((getattr(self, "_mcp_lazy_sign_in_flows", None) or {}).values())
    _PROVEN[self] = {
        flow
        for flow in open_now
        if flow.server_name == server_name or flow in _PROVEN.get(self, ())
    }


def close_after_failed_sign_in(self: AcpRuntime, flow: LazySignInFlow) -> bool:
    """Close this engine to new chats: the sign-in *flow* did not finish.

    True when the engine takes no new chat now, also when an earlier end closed it. False
    for a flow another chat's finished sign-in of the server cleared (:func:`signed_in`).

    The caller matched the end to a link one of this runtime's live sessions was shown.
    Every live lease on this runtime keeps it, and the release of the last one ends it
    (``RuntimeOwnership.close_runtimes_to_joins``). Never raises: a close that fails
    leaves the sign-in's end to main's handling.
    """
    from kiro_crew import runtime_ownership

    server_name = flow.server_name
    if flow in _PROVEN.get(self, ()):
        return False
    try:
        table = runtime_ownership.table()
        closed = table.close_runtimes_to_joins(lambda runtime: runtime is self)
    except Exception:  # noqa: BLE001 - the sign-in's end still reaches its chat
        logger.debug("Closing an engine after a failed MCP sign-in failed", exc_info=True)
        return False
    if closed:
        from kiro_crew.metrics.chat_runtime_share import record_reclaimed

        record_reclaimed("sign_in")
        logger.warning(
            "Mid-session MCP sign-in for %s did not finish on runtime PID %s: closed to "
            "new chats, so a new chat starts its own engine, which registers again",
            sanitize_sink_text(server_name, NAME_CAP),
            self.pid,
        )
    return closed > 0 or table.leases_on_runtime(self) > 0


def elsewhere(self: AcpRuntime, session_id: str) -> list[tuple[str, str]]:
    """``(server, session shown its link)`` of each open sign-in *session_id* shares but was
    not shown: a call it makes to that server waits until that sign-in ends.

    Only a server the chats share a connection to (``chats_share_remote``): a call over a
    chat's own connection opens a sign-in of its own, whose card goes to the chat that
    called (:func:`turn_holder`; :func:`might_wait` for one it may have passed over)."""
    from kiro_crew.acp.kas_mcp_session_scope import chats_share_remote

    report = self._mcp_reports().get(session_id)
    flows = getattr(self, "_mcp_lazy_sign_in_flows", None) or {}
    return [
        (flow.server_name, flow.session_id)
        for flow in flows.values()
        if flow.session_id != session_id
        and chats_share_remote(flow.server_name)
        and self._session_queues.get(flow.session_id) is flow.queue
        and report is not None
        and report.server_claim(sanitize_sink_text(flow.server_name, NAME_CAP)) == "held"
    ]


def might_wait(self: AcpRuntime, session_id: str, holder: str, server_name: str) -> bool:
    """Whether the open sign-in *holder* was shown for *server_name* may be *session_id*'s.

    True for a session :func:`turn_holder` passed over for it that was shown no card of its
    own since and still waits: its call is open, or its turn when no call was seen.
    """
    others, called = _MAYBE.get(self, {}).get((holder, server_name), (frozenset(), False))
    if session_id not in others or flow_open(self, session_id, server_name):
        return False
    if not flow_open(self, holder, server_name):
        return False
    if called:
        return session_id in open_calls.callers(self, server_name)
    return self.session_prompt_unanswered(session_id)


def one_pool(self: AcpRuntime) -> bool:
    """Whether every live lease on this runtime is in one sharing pool (see the module docstring)."""
    from kiro_crew import runtime_ownership
    from kiro_crew.acp.chat_runtime_sharing_fabric import ChatRuntimeKey

    table = runtime_ownership.table()
    read = getattr(table, "lease_keys_on_runtime", None)
    keys: list[Hashable] = read(self) if callable(read) else []
    scopes = {key.trust_scope for key in keys if isinstance(key, ChatRuntimeKey)}
    if not keys or len(scopes) != 1 or not all(isinstance(k, ChatRuntimeKey) for k in keys):
        return False
    return bool(next(iter(scopes))[0])


__all__ = [
    "SIGN_IN_IN_NEW_CHAT",
    "close_after_failed_sign_in",
    "elsewhere",
    "might_wait",
    "note_turn",
    "one_pool",
    "set_ended_hook",
    "signed_in",
    "tell_ended",
    "turn_holder",
]
