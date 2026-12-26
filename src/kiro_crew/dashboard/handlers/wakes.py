"""``POST /api/wakes``: the gateway leg of the ``wake_me`` tool.

An MCP-only machine route (``_STRICT_INTERNAL_API_PATHS``): the caller must hold the
internal authority and a session key the transport attests. That key is the chat the wake
is for; a body cannot name another. Bound through ``mcp_routes._deferred``, so the gateway
boot path never imports it.

Whether the wake may follow the chat's mode is read here from the turn that calls, however
the call was approved: a tool the agent's own spec pre-allows raises no card, and an
outside turn that calls it still sets only an untrusted wake.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.member_memory_auth import session_key_is_attested

if TYPE_CHECKING:
    from kiro_crew.channel_host.wakes import Conversation, Wakes

logger = logging.getLogger(__name__)

#: How often, and after how long, the running turn's open calls are looked at: 1 s in all.
_OPEN_CALL_LOOKS = 20
_OPEN_CALL_LOOK_SECS = 0.05
_OFF = "Wakes are off on this Kiro Crew."
_NOT_SAVED = "This chat could not be saved, and a wake finds only a saved chat. Nothing was set."
_NO_CHAT = "wake_me works only from the running turn of an open chat."
#: The call may have worked: a wake may be gone from the list because it was cancelled or came.
_UNCLEAR = (
    "The store for wakes gave no clear answer, so this may have worked. In a minute, list "
    "the wakes, and call again only if it is still needed."
)
_WHY = {
    "too_many": "20 wakes of this chat wait already, those that are due too. Cancel one first, or "
    "set this one after some have come.",
    "too_many_chats": "Wakes wait in 1,000 chats already. Try again when some have come.",
    "invalid": "The name of this chat is too long for the store of wakes. Nothing was set.",
    "no_key": "This Kiro Crew has no saved key to sign a wake with. Nothing was set.",
    "full": "The store for wakes is full. Nothing was set.",
}


def _when(body: dict[str, Any], now: float) -> float | str:
    """The time *body* asks for, or what is wrong with it."""
    from kiro_crew.channel_host.wakes import LATEST_SECS, SOONEST_SECS

    seconds, at = body.get("in_seconds"), body.get("at")
    if (seconds is None) == (at is None):
        return "Give in_seconds or at, one of them."
    if seconds is not None:
        if type(seconds) is not int:
            return "in_seconds must be a whole number."
        due = now + seconds
    else:
        try:
            moment = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
        except ValueError:
            return "at must be a time such as 2026-05-04T09:00:00+02:00."
        if moment.tzinfo is None:
            return "at needs its UTC offset, such as +02:00."
        due = moment.timestamp()
    if not SOONEST_SECS <= round(due - now) <= LATEST_SECS:
        return "The time must be 10 seconds to 365 days from now."
    return due


def _line(wake: dict[str, Any]) -> str:
    from kiro_crew.channel_host.deliver import _framed
    from kiro_crew.channel_host.wakes import _utc

    line = f"- {wake['wake_id']} at {_utc(wake['due'])}"
    if not wake["follows"]:
        line += ", will ask, as an outside turn set it"
    return f"{line}: {_framed(' '.join(wake['text'].split())[:200])}"


async def _answer(
    wakes: Wakes, chat: Conversation | None, follows: bool, body: dict[str, Any]
) -> str:
    from kiro_crew.channel_host.wakes import TEXT_MAX, _utc

    action = body.get("action")
    if action == "set":
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return "text must say what to do then."
        if len(text) > TEXT_MAX:
            return f"text may have {TEXT_MAX} characters at most."
        due = _when(body, time.time())
        if isinstance(due, str):
            return due
        if chat is None:
            return _NOT_SAVED
        wake = await wakes.set(chat, text, due, follows=follows)
        return f"Set. This chat wakes at {_utc(due)}. wake_id: {wake['wake_id']}"
    if action == "list":
        waiting, others = await wakes.list(chat) if chat is not None else ([], 0)
        lines = [_line(wake) for wake in waiting]
        if others:
            lines.append(f"{others} more that this gateway did not set.")
        return "\n".join(lines) or "No wake waits for this chat."
    if action == "cancel":
        if chat is not None and await wakes.cancel(chat, str(body.get("wake_id") or "")):
            return "Cancelled."
        return "No such wake waits for this chat. It may have come already."
    return "action must be set, list or cancel."


async def _conversation(state: Any, slot: Any, action: object) -> Conversation | None:
    """The conversation of the calling tab, which a wake can be set for once it is saved."""
    from kiro_crew.channel_host.wakes import conversation_of
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    if conversation_of(slot) is None and action == "set":
        await save_slot_off_loop(state, slot, expected_slot_name=slot.key)
    return conversation_of(slot)


def _calling_slot(state: Any, session_key: str) -> Any:
    """The tab whose running turn is the caller's. None with no such turn, and with two:
    tabs can share a session, and neither may lend the other its rights."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    running = [
        slot
        for slot in list(state._slots.values())
        if slot.turn_running and effective_session_key(slot) == session_key
    ]
    return running[0] if len(running) == 1 else None


async def _is_its_call(state: Any, session_key: str, body: dict[str, Any]) -> bool:
    """Whether the running turn itself made this call: a late one of the turn before it
    comes with the same session. The harness's frame of the call may be read a moment
    after the call is here."""
    from kiro_crew.agent_sdk.open_calls import take_open_call
    from kiro_crew.mcp_tools.catalog.wakes import TOOL_NAME

    for _ in range(_OPEN_CALL_LOOKS):
        if take_open_call(state.sessions.get_provider(session_key), TOOL_NAME, body):
            return True
        await asyncio.sleep(_OPEN_CALL_LOOK_SECS)
    logger.info("wakes: no open call of the running turn matches, so the wake will ask")
    return False


async def api_wakes(request: web.Request) -> web.Response:
    """Answer one ``wake_me`` call for the caller's own, attested chat."""
    from kiro_crew.channel_host import wake_rights
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    session_key = request.headers.get("X-Session-Key", "").strip()
    state = request.app["state"]
    # The turn that calls, read before anything is awaited: another one, with other
    # rights, may run by the time the caller is proven.
    slot = _calling_slot(state, session_key)
    turn = slot.task if slot is not None else None
    follows = slot is not None and wake_rights.setter_follows(slot)
    attested = (
        request.get("internal_auth") is True
        and bool(session_key)
        # Attestation reads key files, so it runs off the event loop.
        and await asyncio.to_thread(session_key_is_attested, request, session_key)
    )
    if not attested:
        return web.json_response(
            {"error": "caller session is not attested", "code": "session_unattested"}, status=403
        )
    body, error = await read_bounded_json(request)
    if error is not None:
        return error
    wakes = getattr(state, "_wakes", None)
    if follows and wakes is not None and body and body.get("action") == "set":
        follows = await _is_its_call(state, session_key, body)
    chat = None
    if slot is not None and wakes is not None and body:
        chat = await _conversation(state, slot, body.get("action"))
    if wakes is None:
        text = _OFF
    elif (
        slot is None
        or turn is None
        or slot.task is not turn
        or turn.done()
        or state.get_slot(slot.key) is not slot
        or effective_session_key(slot) != session_key
    ):
        text = _NO_CHAT
    else:
        from kiro_crew.portable_events.api import Fault

        try:
            text = await _answer(
                wakes,
                chat,
                follows and wake_rights.setter_follows(slot),
                body or {},
            )
        except (Fault, OSError, sqlite3.Error) as exc:
            code = exc.code if isinstance(exc, Fault) else type(exc).__name__
            logger.warning("wakes: a call of %s failed: %s", slot.key, code)
            text = _WHY.get(code, _UNCLEAR)
    return web.json_response({"ok": True, "text": text})
