"""Which Authorize card a finished MCP sign-in may close: the attempt the card belongs to.

The session's MCP report numbers each server's sign-in attempts
(:mod:`kiro_crew.acp.mcp_sign_in_attempts`): a consent link starts one, and the
server connecting after it waited, or the host's ``mcp_server_initialized`` frame,
settles it. A card is stamped with the attempt current when its link was drawn
(:func:`sign_in_card_stamp`), and a settled attempt closes only a card of that
attempt or an older one, never a card drawn for a newer link.

Three readers settle a card: the chat's report watch, the moment the report moves
(``chat_turn.mcp_session._watch_session_mcp_report``), the draw of a card, whose
attempt may have settled while the draw awaited, and the turn that reads the
engine's event (``chat_turn.mcp_session._on_mcp_server_initialized``). The slot
remembers, for its current session, each settle a card was closed for, so a later
reader takes it as the repeat it is; a settle is recorded only once a card took it.
It also remembers which attempts were the engine's mid-session sign-in (a connected
server that answered 401). Such an attempt closes its card only on the host's
frame: while it is open, and after it failed (a failed end is not folded into the
report), a status snapshot can still list the server connected.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.mcp_sign_in_attempts import SignInAttempts

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot

#: Card meta keys: the attempt id, and the report's name for the server (scrubbed
#: as the card's ``server_name`` is).
ATTEMPT_KEY = "sign_in_attempt"
REPORT_NAME_KEY = "report_name"

#: Scrubs an ACP-controlled name for a card (``chat_turn.mcp_session``'s).
NameScrub = Callable[[str], str]


def attempts_of(provider: Any) -> SignInAttempts | None:
    """The attempts of *provider*'s session's MCP report, or None when it keeps none."""
    try:
        report = provider.mcp_session_report() if provider is not None else None
    except Exception:  # noqa: BLE001 - a report is never worth a failed draw
        return None
    attempts = getattr(report, "sign_in_attempts", None)
    return attempts if isinstance(attempts, SignInAttempts) else None


def sign_in_card_stamp(provider: Any, server_name: str, scrub: NameScrub) -> dict[str, Any]:
    """The meta that ties a card drawn now for *server_name* to its attempt; empty without one."""
    attempts = attempts_of(provider)
    attempt = attempts.attempt(server_name) if attempts is not None else 0
    if not attempt:
        return {}
    return {ATTEMPT_KEY: attempt, REPORT_NAME_KEY: scrub(SignInAttempts.key(server_name))}


def _seen(slot: "_ChatSlot", provider: Any) -> tuple[dict[int, bool], set[tuple[str, int]]]:
    """This slot's record for *provider*'s session: attempt -> mid-session, and settles taken."""
    session_id = str(getattr(provider, "session_id", "") or "")
    held_for, kinds, acted = slot._mcp_sign_in_attempts
    if held_for != session_id:
        kinds, acted = {}, set()
        slot._mcp_sign_in_attempts = (session_id, kinds, acted)
    return kinds, acted


def note_sign_in_attempts(slot: "_ChatSlot", provider: Any) -> None:
    """Record, once per attempt, whether it is the engine's mid-session sign-in.

    Read when the attempt is first seen, while its consent link is fresh: the
    session's open mid-session flow (``LLMProvider.mcp_signing_in``) is gone once
    that sign-in ends. An attempt that began during the session's explicit sign-in
    of its server is that sign-in's.
    """
    attempts = attempts_of(provider)
    if attempts is None:
        return
    kinds, acted = _seen(slot, provider)
    for name, (attempt, _) in attempts.current.items():
        if attempt not in kinds:
            kinds[attempt] = (
                attempt not in attempts.explicit and provider.mcp_signing_in(name) is True
            )
    live = {attempt for attempt, _ in attempts.current.values()}
    live |= {attempt for attempt, _ in attempts.settled.values()}
    for attempt in [attempt for attempt in kinds if attempt not in live]:
        del kinds[attempt]
    acted.intersection_update({pair for pair in acted if pair[1] in live})


def open_sign_in_settles(slot: "_ChatSlot", provider: Any) -> list[tuple[str, int]]:
    """Each (server, attempt) that settled, may close its card, and no card took yet."""
    attempts = attempts_of(provider)
    if attempts is None:
        return []
    note_sign_in_attempts(slot, provider)
    kinds, acted = _seen(slot, provider)
    return [
        (name, attempt)
        for name, (attempt, by_frame) in sorted(attempts.settled.items())
        if (name, attempt) not in acted
        and not attempts.ambiguous(name)
        and not (kinds.get(attempt) and not by_frame)
    ]


def sign_in_settle_taken(slot: "_ChatSlot", provider: Any, name: str, attempt: int) -> None:
    """Record that a card took the settle of *name*'s *attempt*."""
    _seen(slot, provider)[1].add((SignInAttempts.key(name), attempt))


def sign_in_event_settle(
    slot: "_ChatSlot", provider: Any, server_name: str
) -> tuple[bool, int | None]:
    """Whether a turn's ``mcp_server_initialized`` for *server_name* may close a card, and the
    attempt it closes up to.

    Up to the attempt the report settled, when no card took that settle yet.
    Nothing when a card already took it, or it is a mid-session attempt the host's
    frame has not settled. With no settled attempt in the report for the server,
    the event closes the newest open card (``None``).
    """
    attempts = attempts_of(provider)
    settled = attempts.settled_attempt(server_name) if attempts is not None else None
    if settled is None:
        return True, None
    note_sign_in_attempts(slot, provider)
    kinds, acted = _seen(slot, provider)
    attempt, by_frame = settled
    if (SignInAttempts.key(server_name), attempt) in acted or (kinds.get(attempt) and not by_frame):
        return False, None
    return True, attempt


def sign_in_card_may_close(
    meta: dict[str, Any], server_name: str, up_to: int | None, scrub: NameScrub
) -> bool:
    """Whether a card with *meta* is *server_name*'s and may take a settle of attempt *up_to*.

    With an attempt, a stamped card is matched by the report's name for its server
    and must not be newer than that attempt; an unstamped card is matched by its
    ``server_name``, as every card is without an attempt.
    """
    if up_to is None or ATTEMPT_KEY not in meta:
        return meta.get("server_name") == scrub(server_name)
    attempt = meta.get(ATTEMPT_KEY)
    return (
        meta.get(REPORT_NAME_KEY) == scrub(SignInAttempts.key(server_name))
        and isinstance(attempt, int)
        and attempt <= up_to
    )
