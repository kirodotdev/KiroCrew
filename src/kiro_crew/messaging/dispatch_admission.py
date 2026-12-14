"""Whether an inbound message is let into the channel turn pipeline, and its answer back out.

Callback admission (:func:`admit_inbound_callback`, :func:`hold_inbound_callback`) counts a
handler in the restart census or durably refuses it; :func:`inbound_permitted` is the
per-message governance gate with its pure-cancel exemption; :func:`delivery_is_muted` is the
one mute predicate the channels on this pipeline (and Telegram's own loop) consult before
writing output back; Slack is gated by ``slack_mirror_is_paused`` instead. Callers import these
names from :mod:`kiro_crew.messaging.dispatch`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Awaitable, Callable

from kiro_crew.embeddings_shared import warm_embedder_for_person_soon
from kiro_crew.hooks import HOOK_REPLY
from kiro_crew.messaging.dispatch_contract import ChannelTurn
from kiro_crew.messaging.identity import channel_inbound_permitted
from kiro_crew.messaging.inbound_spool import (
    InboundRoute,
    spool_refused_turn,
    spool_refused_turn_sync,
)
from kiro_crew.messaging.link import channel_namespace_of, is_channel_session_key
from kiro_crew.quiescence import note_user_input
from kiro_crew.security import redact

logger = logging.getLogger("kiro_crew.messaging.dispatch")


async def admit_inbound_callback(
    sessions: Any,
    *,
    channel_type: str,
    route: InboundRoute | None,
    restricted: bool | Callable[[], Awaitable[bool]] = False,
    human_input: bool = True,
) -> bool:
    """Reserve one handler task or durably refuse it before pre-turn effects.

    A callable restriction is resolved only after admission refuses the task.
    Resume-capable channels use that form because their effective session takes
    an awaited routing decision to determine. The upstream client handler task
    remains census-visible during that decision, while the happy path keeps the
    synchronous reserve-before-effects boundary and pays no routing lookup.

    *human_input* is whether this admission is an authorized person's message.
    A caller that admits a raw transport envelope before it knows the sender
    (Slack's socket listener sees reactions, bot traffic and unauthorized users)
    passes ``False``, so that traffic never refills the typing window of the
    restart gate; the later admission of the routed message counts it.
    """
    if human_input:
        # Recorded before admission can refuse: a message that arrives while an
        # update holds the gate is still a person at the keyboard.
        note_user_input(sessions)
    reserve = getattr(sessions, "reserve_inbound_callback", None)
    if not callable(reserve):
        # Compatibility for focused embedders/test doubles that are not a
        # SessionManager. Production channel dispatch always receives the real
        # facade, whose structural contract requires this method.
        return True
    reservation = reserve()
    if reservation is None:
        try:
            refusal_restricted = bool(await restricted()) if callable(restricted) else restricted
        except Exception:
            logger.warning(
                "%s: could not resolve refused callback privacy; suppressing durable spool",
                channel_type,
                exc_info=True,
            )
            refusal_restricted = True
        if not refusal_restricted:
            if getattr(sessions, "update_restart_fenced", False):
                spool_refused_turn_sync(channel_type=channel_type, route=route)
            else:
                await spool_refused_turn(channel_type=channel_type, route=route)
        return False
    task = asyncio.current_task()
    if task is None:
        reservation.release()
        raise RuntimeError("inbound callback has no owning asyncio task")
    task.add_done_callback(lambda _done: reservation.release())
    if human_input and route is not None:  # a person's routed message, never a monitor's
        warm_embedder_for_person_soon()
    return True


class _InboundCallbackAdmission:
    """Explicit callback lease for dispatchers running on a long-lived task."""

    def __init__(
        self,
        sessions: Any,
        *,
        channel_type: str,
        route: InboundRoute | None,
        restricted: bool,
    ) -> None:
        self._sessions = sessions
        self._channel_type = channel_type
        self._route = route
        self._restricted = restricted
        self._reservation: Any = None

    async def __aenter__(self) -> bool:
        note_user_input(self._sessions)
        reserve = getattr(self._sessions, "reserve_inbound_callback", None)
        if not callable(reserve):
            return True
        self._reservation = reserve()
        if self._reservation is not None:
            if self._route is not None:  # a person's routed message
                warm_embedder_for_person_soon()
            return True
        if not self._restricted:
            if getattr(self._sessions, "update_restart_fenced", False):
                spool_refused_turn_sync(channel_type=self._channel_type, route=self._route)
            else:
                await spool_refused_turn(channel_type=self._channel_type, route=self._route)
        return False

    async def __aexit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        if self._reservation is not None:
            self._reservation.release()


def hold_inbound_callback(
    sessions: Any,
    *,
    channel_type: str,
    route: InboundRoute | None,
    restricted: bool = False,
) -> _InboundCallbackAdmission:
    """Hold callback census ownership only for the surrounding async scope."""
    return _InboundCallbackAdmission(
        sessions,
        channel_type=channel_type,
        route=route,
        restricted=restricted,
    )


#: Every spelling a channel accepts for "abort the running turn". The union of
#: the per-channel command tables (``/stop`` and ``/cancel`` everywhere, plus
#: Discord's ``!`` bang forms and WeCom's ``停止``), owned here because the
#: governance exemption below is channel-neutral.
#:
#: This is a MIRROR of data that lives in the channel packages, so it cannot be
#: kept correct by intention alone. A channel whose own table carries a spelling
#: this set lacks (WeCom's ``停止``) leaves a denied conversation with no reachable
#: off-switch in the language that channel exists for. Deriving the union here
#: would mean the shared layer importing all nine channel packages, which
#: inverts the dependency it exists to hold. So the tripwire lives in
#: ``test_messaging_dispatch.py``, and it DISCOVERS the channel tables rather
#: than listing them: a hand-picked list is blind to the channels it omits.
_CANCEL_ALIASES = frozenset(("/stop", "/cancel", "!stop", "!cancel", "停止"))


def is_pure_cancel(text: str, *, has_attachments: bool = False) -> bool:
    """Whether *text* is nothing but a cancellation, carrying nothing with it.

    PURE is the load-bearing word, and it is why the match is exact rather than a
    prefix or a search:

    * **Whole message.** A cancel alias with anything else on the line is an
      ordinary message that happens to start with one, and every channel's own
      ``parse_command`` already matches only the whole message.
    * **No attachments.** A channel fetches media AFTER it authorizes the message,
      so exempting an attachment-bearing cancel would spend an authenticated
      download, a transcription, and a ``channel_history`` write on a conversation
      policy has denied -- the exact leak the gate exists to stop -- before any
      turn is refused. Such a message is gated like any other.

    Case- and whitespace-insensitive, matching the per-channel tables.
    """
    if has_attachments:
        return False
    return text.strip().lower() in _CANCEL_ALIASES


async def inbound_permitted(
    channel_type: str, *, text: str = "", has_attachments: bool = False
) -> bool:
    """Per-message governance gate.

    Rechecked on every message (not just at connect) so a host-profile deny
    added while the transport is live stops dispatch without a restart. The
    pipeline calls this itself, so a channel cannot forget it.

    A PURE cancellation is the one exemption, matching the native Slack route's
    ``!stop`` carve-out: a denied channel must still be able to halt a runaway
    session it already STARTED, and on a channel with no interactive buttons
    (``max_buttons=0``) the typed cancel is the only affordance there is, so
    gating it makes the off-switch unreachable exactly when it is needed. Nothing
    else is exempt -- a restart is not a cancellation.

    Callers pass *text* and *has_attachments* only where a cancel can arrive: the
    dispatcher's per-message entry, ahead of command parsing. The defaults leave
    the gate strict, which is what keeps the pipeline's backstop a backstop -- a
    cancel runs no turn, so it never reaches it.
    """
    if await channel_inbound_permitted(channel_type):
        return True
    if text and is_pure_cancel(text, has_attachments=has_attachments):
        # Logged, not silent: an operator reading the trail needs to see that a
        # governed-off channel was still allowed to stop its own session.
        logger.info("%s cancellation allowed through a channels governance deny", channel_type)
        return True
    logger.info("%s inbound dropped: denied by channels governance policy", channel_type)
    return False


def delivery_is_muted(sessions: Any, session_key: str, channel_type: str) -> bool:
    """True when output to *channel_type* must NOT be written back for this session.

    The primitive behind :func:`conversation_is_muted`, taking explicit arguments
    because :class:`ChannelTurns` reads it without a ``ChannelTurn`` and Telegram
    runs its OWN copy of the turn loop. Every channel that can be disconnected
    must consult this, or the dashboard control is a label with nothing behind it.

    ``origin`` is resolved rather than passed because a session can hold two
    non-Slack deliveries at once, and they mute independently: the conversation
    it was BORN in, and an explicit mirror it was told to post to. This turn came
    from the born-in conversation exactly when the session key IS a channel key
    in this turn's own namespace — a channel-born session's key is its
    conversation. Anything else arriving here is a mirror/resume binding, so it
    reads the mirror flag.

    Slack never reaches these pipelines (it drives its own gateway and is gated by
    ``slack_mirror_is_paused``), so no Slack special-case is needed here.

    Fails OPEN, matching the dashboard-side predicates: ``sessions`` is a bare
    ``MagicMock`` across much of the suite and would return a truthy child for an
    unstubbed accessor, which would silence every channel in the test suite. A
    muted conversation that stays noisy is a visible bug; a live conversation
    silently dead is a much worse one.
    """
    origin = is_channel_session_key(session_key) and (
        channel_namespace_of(session_key) == channel_type
    )
    try:
        return sessions.is_mirror_paused(session_key, origin=origin) is True
    except Exception:
        logger.debug(
            "%s: mirror pause lookup failed session=%s",
            channel_type,
            session_key,
            exc_info=True,
        )
        return False


def conversation_is_muted(sessions: Any, turn: ChannelTurn) -> bool:
    """:func:`delivery_is_muted` for a turn on the shared pipeline."""
    return delivery_is_muted(sessions, turn.session_key, turn.channel_type)


def hook_auto_reply(ctx_builder: Any, text: str) -> str | None:
    """The canned answer a user-defined ``on_message`` hook gives *text*, else None.

    ``None`` means no hook claimed the message (passthrough, modify, context
    injection, or no hooks at all), so the caller runs a normal turn. A string --
    including an empty one -- means a hook ANSWERED it and the turn must not run:
    that is the whole point of an auto-reply, and running the model anyway would
    both contradict the operator's rule and bill them for it.

    The text is redacted here because this path skips :class:`TurnDriver`, which
    is what redacts everything else on its way to a channel. The pair applied is
    the driver's own (exfiltration URLs, then credentials); mention syntax is
    deliberately NOT defanged, because a hook reply is operator-authored config
    rather than model or remote output, so an ``@name`` in it is intended.

    Every lookup is defensive: the hook manager is optional on this seam, and a
    channel that supplies a context builder without one must fall through to a
    normal turn rather than fail the message.

    Asking the hooks here means ``build_message`` asks them again on the turn
    path, which is what Slack does too and is safe because ``on_message`` is a
    pure pattern match over the text. The alternative -- reading the hook result
    ``build_message`` already returns -- is too late: by then the session has been
    cold-started, which is the cost an auto-reply exists to avoid.
    """
    hooks = getattr(ctx_builder, "hooks", None)
    on_message = getattr(hooks, "on_message", None)
    if not callable(on_message):
        return None
    result = on_message(text)
    if getattr(result, "action", "") != HOOK_REPLY:
        return None
    return redact(str(getattr(result, "text", "") or ""))


def person_built(person: bool) -> bool:
    """Whether the turn's prompt builds as a person's turn (``build_message``'s
    ``person_turn``): *person*, with the runtime fabric on; False off, as on main."""
    from kiro_crew.edition_locks import runtime_fabric_on

    return bool(person) and runtime_fabric_on()


def person_window(person: bool) -> "contextlib.AbstractContextManager[object]":
    """``cpu_lane.person_turn()`` for a person's message with the runtime fabric on: its
    builds go first and background builds narrow until its prompt is built. Off, nothing."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not (person and runtime_fabric_on()):
        return contextlib.nullcontext()
    from kiro_crew import cpu_lane

    return cpu_lane.person_turn()


def end_person_window() -> None:
    """End :func:`person_window`'s count once the prompt is built (fabric on only)."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew import cpu_lane

        cpu_lane.end_person_window()
