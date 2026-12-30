"""Deliver a webhook connection's message to the one place it is bound to.

The route has already admitted the call; the target comes from the stored connection,
never from the request. A busy chat queues the message behind the running turn, an idle
one starts a turn for it (``session_deliver``). That turn follows the chat's own Trust and
YOLO like any other turn of the owner's crew: the owner or the chat's own agent made the
connection, and which chat it wakes was their choice. A connection an app made
(``created_by`` ``app:<name>``) wakes its target as the app itself would: the turn takes
neither, and the app's grant is read again for every message. Nothing of the turn reaches
memory (``external_message_contract``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kiro_crew.webhook_connections import (
    TARGET_BOT,
    TARGET_CHAT,
    TARGET_NEW,
    app_of,
    frame_message,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

STARTED = "started"
QUEUED = "queued"

#: Why a message, or a new connection, was refused.
CHAT_UNAVAILABLE = "chat_unavailable"
BOT_UNAVAILABLE = "bot_unavailable"
AGENT_UNAVAILABLE = "agent_unavailable"
AGENT_IS_A_BOT = "agent_is_a_bot"
QUEUE_FULL = "queue_full"
CHAT_LIMIT = "chat_limit_reached"
APP_NOT_ALLOWED = "app_not_allowed"
NOT_NOW = "try_again"
#: A message over what the webhook inbox can keep (``webhook_inbox``).
TOO_LARGE_TO_KEEP = "too_large_to_keep"

REASONS = {
    CHAT_UNAVAILABLE: "the chat this connection sends to is closed, read-only or gone; connect to another chat",
    BOT_UNAVAILABLE: "the Bot this connection sends to could not be opened",
    AGENT_UNAVAILABLE: "the agent this connection starts is not installed",
    AGENT_IS_A_BOT: "this agent is a Bot: connect to the Bot instead of a new chat",
    QUEUE_FULL: "the chat already has the most messages it can hold; try again later",
    CHAT_LIMIT: "Kiro Crew already has the most chats it can hold open; close some and try again",
    APP_NOT_ALLOWED: "the app that made this connection may not use webhooks now",
    NOT_NOW: "the chat or Bot could not take it just now; try again",
    TOO_LARGE_TO_KEEP: "the message is too large to keep until the chat can take it; send a shorter one",
}


@dataclass(frozen=True)
class Delivery:
    """What became of one message: ``status`` when it was taken, else ``refused``."""

    status: str = ""
    refused: str = ""
    session_key: str = ""
    #: The queue entry of a message that waits.
    queue_id: str = ""


#: A slot, or None and why there is none.
Opened = tuple["_ChatSlot | None", str]


def _open_or(slot: _ChatSlot | None, refusal: str) -> Opened:
    from kiro_crew.dashboard.relay_archive import is_cron_run_read_only, is_relay_archive

    # A read-only transcript runs no turn, so a message to it would be taken and lost.
    if slot is None or slot.is_closing or is_cron_run_read_only(slot) or is_relay_archive(slot):
        return None, refusal
    return slot, ""


async def _load_chat(state: DashboardState, slot_key: str) -> Opened:
    """The chat *slot_key* names, loaded from its transcript when it is not open.

    A chat the user closed stays closed, except a Bot's own thread, which every wake
    reopens (``goal_reminder._load_thread``).
    """
    from kiro_crew.dashboard.goal_reminder import UNLOADABLE_SKIP, _load_thread
    from kiro_crew.dashboard.state import load_window_off_loop

    if skip := await _load_thread(state, slot_key):
        # Any other answer is a gateway that stops or a read that failed: it passes.
        return None, CHAT_UNAVAILABLE if skip == UNLOADABLE_SKIP else NOT_NOW
    slot = state.get_slot(slot_key)
    if slot is not None and getattr(slot, "window_pending", False) is True:
        await load_window_off_loop(slot)
        slot = state.get_slot(slot_key)
    return _open_or(slot, CHAT_UNAVAILABLE)


async def _open_bot(state: DashboardState, slug: str) -> Opened:
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard.handlers.members import open_member_thread
    from kiro_crew.dashboard.state import SlotOrigin

    try:
        members_mod.validate_slug(slug)
    except members_mod.MemberSlugError:
        return None, BOT_UNAVAILABLE
    try:
        answer = await open_member_thread(
            state, slug, caller="webhook-connection", origin=SlotOrigin.USER
        )
    except OSError:  # HistoryLockTimeout too: the thread's last save still runs
        logger.warning("webhook: opening the Bot %s failed", slug, exc_info=True)
        return None, NOT_NOW
    fields = json.loads(answer.body) if isinstance(answer.body, bytes) else {}
    if answer.status != 200:
        passes = answer.status >= 500 or fields.get("code") == "member_slot_conflict"
        return None, NOT_NOW if passes else BOT_UNAVAILABLE
    return _open_or(state.get_slot(str(fields.get("slot_key") or "")), BOT_UNAVAILABLE)


def _agent_refusal(agent: str) -> str:
    """Why a new chat may not run *agent*, or ``""``. Reads files: off the loop."""
    if not agent:
        return ""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers import hooks

    if agent in KiroCrewConfig.load().agents:
        return AGENT_IS_A_BOT
    return "" if agent in hooks._installed_agent_names() else AGENT_UNAVAILABLE


@dataclass(frozen=True)
class NamedTarget:
    """A target's name for people, or why it cannot take messages now."""

    label: str = ""
    refused: str = ""


async def describe_target(state: DashboardState, target: dict[str, str]) -> NamedTarget:
    """Name *target* and check it exists, before a connection to it is made."""
    kind, target_id = target["kind"], target["id"]
    if kind == TARGET_CHAT:
        slot, refusal = await _load_chat(state, target_id)
        if slot is None:
            return NamedTarget(refused=refusal)
        return NamedTarget(label=slot.title or "")
    if kind == TARGET_BOT:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.handlers.members import _resolve

        known = await asyncio.to_thread(lambda: _resolve(KiroCrewConfig.load(), target_id))
        return NamedTarget(label=known) if known else NamedTarget(refused=BOT_UNAVAILABLE)
    refusal = await asyncio.to_thread(_agent_refusal, target_id)
    return NamedTarget(refused=refusal) if refusal else NamedTarget(label=target_id)


def _new_chat(state: DashboardState, agent: str, label: str) -> _ChatSlot:
    from kiro_crew.dashboard.state import SlotOrigin

    # One push once the title is on it, so no client draws it untitled first.
    with state.suspend_slots_push():
        slot = state.get_or_create_slot(None, agent=agent, origin=SlotOrigin.WEBHOOK)
        slot.title = label
        slot._titled = True
        state.push_slots_update()
    return slot


async def _resolve_slot(state: DashboardState, target: dict[str, str], label: str) -> Opened:
    kind, target_id = target["kind"], target["id"]
    if kind == TARGET_CHAT:
        return await _load_chat(state, target_id)
    if kind == TARGET_BOT:
        return await _open_bot(state, target_id)
    if kind == TARGET_NEW:
        from kiro_crew.dashboard.state import MAX_LIVE_SLOTS

        refusal = await asyncio.to_thread(_agent_refusal, target_id)
        # No await between the count and the create, so two messages cannot share the last place.
        if not refusal and state.live_slot_count() >= MAX_LIVE_SLOTS:
            refusal = CHAT_LIMIT
        return (None, refusal) if refusal else (_new_chat(state, target_id, label), "")
    # A target this build does not know (a newer one wrote it) delivers nowhere.
    return None, CHAT_UNAVAILABLE


def _clean(text: str) -> str:
    """*text* with credentials and exfiltration links redacted and prompt markers inert.

    The dashed turn fences go too: the turn scan leaves them alone, and this text is
    placed in the turn.
    """
    from kiro_crew.context_assembly.markers import (
        _neutralize_dashed_turn_fences,
        neutralize_untrusted_text,
    )
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return _neutralize_dashed_turn_fences(neutralize_untrusted_text(text))


def _app_refusal(app: str, target: dict[str, str]) -> str:
    """Why *app*'s connection may not deliver now, or ``""``. Reads files: off the loop."""
    from kiro_crew.apps import webhook_connections_sdk as sdk

    if sdk.grant_refusal(app):
        return APP_NOT_ALLOWED
    refusal = sdk.bot_refusal(app, target["id"]) if target["kind"] == TARGET_BOT else ""
    if refusal:
        return NOT_NOW if refusal == sdk.UNAVAILABLE else BOT_UNAVAILABLE
    return ""


@dataclass(frozen=True)
class Admitted:
    """A message ready for its chat: framed and cleaned, with the admission it holds."""

    slot: _ChatSlot
    label: str
    framed: str
    untrusted: bool
    admission: dict


async def admit_message(
    state: DashboardState,
    target: dict[str, str],
    *,
    label: str,
    text: str,
    instruction: str = "",
    created_by: str = "",
) -> Admitted | Delivery:
    """*text* framed for *target*'s chat, or the :class:`Delivery` that refuses it.

    *created_by* is who made the connection, from the stored entry.
    """
    from kiro_crew.dashboard import session_control

    app = app_of(created_by)
    if app and (refusal := await asyncio.to_thread(_app_refusal, app, target)):
        return Delivery(refused=refusal)

    def _framed() -> tuple[str, str]:
        name = _clean(label)
        return name, frame_message(name, _clean(text), _clean(instruction), created_by=created_by)

    # Off the loop: the body may be long, and the scrubs scan all of it. The cleaned name
    # is the one every surface shows: the frame, the row, the queue card and a new chat's title.
    label, framed = await asyncio.to_thread(_framed)
    slot, refusal = await _resolve_slot(state, target, label)
    if app and slot is not None and target["kind"] == TARGET_CHAT and slot._app != app:
        # The app's chat is gone, and a chat that is not the app's has its key now.
        slot, refusal = None, CHAT_UNAVAILABLE
    if slot is None:
        return Delivery(refused=refusal)
    admission = session_control.containment_meta(state, slot)
    return Admitted(slot, label, framed, bool(app), admission)


async def deliver_admitted(
    state: DashboardState,
    message: Admitted,
    *,
    connection: str = "",
    cut_mark: str = "",
    delivery_id: str = "",
    admit: Callable[[], bool] | None = None,
) -> Delivery:
    """Put an admitted *message* into its chat: a turn now, or queued behind one.

    *connection* is the connection's id and *cut_mark* its ``webhooks.cut_mark``, read
    before the call's token was checked. *delivery_id* is the id the webhook inbox keeps the message
    under (``webhook_inbox``), or ``""``; its queue entry and row carry it. *admit*,
    when given, is asked right before the message joins the queue; False takes nothing.
    """
    from kiro_crew.dashboard import session_deliver, webhook_queue
    from kiro_crew.dashboard.chat_utils import effective_session_key

    slot = message.slot
    outcome = await session_deliver.deliver(
        state,
        slot,
        message.framed,
        session_deliver.webhook(
            message.label,
            connection=connection,
            cut_mark=cut_mark,
            untrusted=message.untrusted,
            delivery_id=delivery_id,
            admit=admit,
        ),
        admission=message.admission,
    )
    session_key = effective_session_key(slot)
    if outcome == session_deliver.DELIVERED_TURN:
        return Delivery(status=STARTED, session_key=session_key)
    if outcome == session_deliver.DELIVERED_QUEUED:
        # A sender has one message on its way at a time, so the newest entry is this one.
        waiting = webhook_queue.waiting_ids(slot, connection)
        queue_id = waiting[-1] if waiting else ""
        return Delivery(status=QUEUED, session_key=session_key, queue_id=queue_id)
    if outcome == session_deliver.QUEUE_FULL:
        return Delivery(refused=QUEUE_FULL, session_key=session_key)
    gone = slot.is_closing or state.get_slot(slot.key) is not slot
    return Delivery(refused=CHAT_UNAVAILABLE if gone else NOT_NOW, session_key=session_key)


async def deliver_message(
    state: DashboardState,
    target: dict[str, str],
    *,
    label: str,
    text: str,
    instruction: str = "",
    connection: str = "",
    cut_mark: str = "",
    created_by: str = "",
) -> Delivery:
    """Put *text* into *target* as a webhook message from the connection called *label*.

    *connection* is its id and *created_by* who made it, both from the stored entry.
    *cut_mark* is that entry's ``webhooks.cut_mark``, read before the call's token was checked.
    """
    admitted = await admit_message(
        state, target, label=label, text=text, instruction=instruction, created_by=created_by
    )
    if isinstance(admitted, Delivery):
        return admitted
    return await deliver_admitted(state, admitted, connection=connection, cut_mark=cut_mark)
