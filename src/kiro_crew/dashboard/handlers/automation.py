"""``POST /api/automation``: the gateway leg of the ``schedule``, ``list``, ``cancel`` and
``wake_me`` tools.

An MCP-only machine route (``_STRICT_INTERNAL_API_PATHS``): the caller must hold the
internal authority and a session key the transport attests. That key is the chat the
schedule is for; a body cannot name another (``to`` is ``self`` or absent). Bound through
``mcp_routes._deferred``, so the gateway boot path never imports it.

Whether the wake-up may follow the chat's mode is read here from the turn that calls,
however the call was approved: a tool the agent's own spec pre-allows raises no card, and an
outside turn that calls it still sets only an untrusted wake-up.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.member_memory_auth import session_key_is_attested

if TYPE_CHECKING:
    from kiro_crew.channel_host.wake_rights import Follows
    from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation

logger = logging.getLogger(__name__)

#: How often, and after how long, the running turn's open calls are looked at: 1 s in all.
_OPEN_CALL_LOOKS = 20
_OPEN_CALL_LOOK_SECS = 0.05
_OFF = "Schedules for this chat are off on this Kiro Crew."
_NOT_SAVED = (
    "This chat could not be saved, and a schedule finds only a saved chat. Nothing was set."
)
_NO_CHAT = "This tool works only from the running turn of an open chat."
_UNCLEAR = (
    "The store gave no clear answer ({}), so this may have worked. In a minute, list the "
    "schedules, and call again only if it is still needed."
)
_TIMES = ("at", "in_seconds", "cron", "idle_seconds")


def _when(body: dict[str, Any], now: float) -> dict[str, Any] | str:
    """The time rule *body* asks for, or what is wrong with it."""
    from kiro_crew.scheduling.chat_wakes import LATEST_SECS, SOONEST_SECS

    given = [name for name in _TIMES if body.get(name) is not None]
    if len(given) != 1:
        return "Give one of at, in_seconds, cron or idle_seconds."
    zone = body.get("timezone")
    if zone is not None and not isinstance(zone, str):
        return "timezone must be an IANA name such as Europe/Berlin."
    kind = given[0]
    if kind == "idle_seconds":
        from kiro_crew.scheduling import idle

        quiet = body["idle_seconds"]
        if type(quiet) is not int or not idle.SOONEST_SECS <= quiet <= idle.LATEST_SECS:
            return f"idle_seconds must be a whole number from {idle.SOONEST_SECS} to 86400."
        return {"every_secs": quiet}
    if kind == "cron":
        expr = body["cron"]
        if not isinstance(expr, str) or not expr.strip():
            return "cron must be five fields such as '0 9 * * *'."
        return {"cron_expr": expr.strip(), "timezone": zone or ""}
    if kind == "in_seconds":
        seconds = body["in_seconds"]
        if type(seconds) is not int:
            return "in_seconds must be a whole number."
        # Bounded before it is added: a huge whole number does not fit a float.
        due = now + max(-1, min(seconds, LATEST_SECS + 1))
    else:
        try:
            moment = datetime.fromisoformat(str(body["at"]).replace("Z", "+00:00"))
        except ValueError:
            return "at must be a time such as 2026-05-04T09:00:00+02:00."
        if moment.tzinfo is None:
            return "at needs its UTC offset, such as +02:00."
        due = moment.timestamp()
    if not SOONEST_SECS <= round(due - now) <= LATEST_SECS:
        return f"The time must be {SOONEST_SECS} seconds to 365 days from now."
    return {"at_ts": due}


def _is_event_call(body: dict[str, Any]) -> bool:
    """A call for MCP event rows (``dashboard.mcp_event_sink``), read without importing it
    while MCP event subscriptions are off."""
    op = body.get("op")
    return (
        op == "subscribe"
        or (op == "list" and body.get("kind") in ("sources", "event", "subscriptions"))
        or (op == "cancel" and str(body.get("id") or "").startswith("evs_"))
    )


def _line(row: dict[str, Any]) -> str:
    from kiro_crew.channel_host.deliver import _framed
    from kiro_crew.scheduling.chat_wakes import utc

    said = " ".join(row["text"].split())
    nxt = utc(row["next"]) if row["next"] else "not again"
    return f"- {row['id']} ({row['when']}), next {nxt}: {_framed(said[:200])}"


def _after_set(when: dict[str, Any], made: dict[str, Any]) -> str:
    """How the schedule just set ends: the model loads a tool by name, so the answer names
    the one that ends it, and a cron rule that comes at all has no end date of its own."""
    from kiro_crew.cron_service.schedule import returns_in_later_years

    said = " To cancel or replace it, use kirocrew-core's cancel tool with that id."
    expr = when.get("cron_expr")
    if not expr or not made["next"]:
        return said
    again = "comes back in later years" if returns_in_later_years(expr) else "repeats"
    return (
        f"{said} It {again} with no end date. If the user gave one, now also schedule, with at "
        f"just after the last time, a text that says to cancel {made['id']}. If that is not set, "
        "or no end was given, it goes on, and you tell the user so. To stop early, cancel both."
    )


async def _answer(
    wakes: ChatWakes,
    chat: Conversation | None,
    follows: Follows,
    op: object,
    args: dict[str, Any],
    *,
    lends: Callable[[], bool],
    agents_of: Callable[[str], tuple[str, ...]] | None = None,
) -> str:
    """What *op* answers, acting on *args*: the one copy of the call's arguments whose open
    call was checked. *lends* says whether the turn that calls still has the right *follows*."""
    from kiro_crew.scheduling.api import listed
    from kiro_crew.scheduling.chat_wakes import TEXT_MAX, utc
    from kiro_crew.scheduling.local_port import LocalScheduling

    body = args
    if op == "schedule":
        if body.get("to") not in (None, "self"):
            return "to may only be self: a schedule wakes the chat that sets it."
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return "text must say what to do then."
        if len(text) > TEXT_MAX:
            return f"text may have {TEXT_MAX} characters at most."
        when = _when(body, time.time())
        if isinstance(when, str):
            return when
        if chat is None:
            return _NOT_SAVED
        try:
            made = await wakes.schedule(
                chat, text, when, follows=follows, lends=lends, agents_of=agents_of
            )
        except ValueError as exc:
            return f"Not set: {exc}"
        nxt = utc(made["next"]) if made["next"] else "never (check the time rule)"
        if "every_secs" in when:
            from kiro_crew.scheduling import idle

            hours = idle.MAX_RUNTIME_SECS // 3600
            # The second wake-up is due after two quiet times, and the time limit drops it.
            if 2 * when["every_secs"] >= idle.MAX_RUNTIME_SECS:
                return (
                    f"Set. This chat wakes once, at {nxt}: a repeat has to come within {hours} "
                    f"hours from now, and this quiet time is too long for one. id: {made['id']}"
                )
            return (
                f"Set. This chat wakes next at {nxt}, and it repeats: again "
                f"{when['every_secs']} s after each wake-up's turn ends, until the cancel tool "
                f"removes it, at most {idle.MAX_WAKES} times and within {hours} hours from "
                "now. A message does not restart the count: a wake-up waits for a running turn "
                f"to end, or for a closed chat to open. id: {made['id']}. To wake once, cancel "
                "it and use in_seconds."
            )
        return f"Set. This chat wakes next at {nxt}. id: {made['id']}.{_after_set(when, made)}"
    port = LocalScheduling(wakes)
    if op == "list":
        rows = await listed(port, to=chat.inbox) if chat is not None else []
        return "\n".join(_line(row) for row in rows) or "No schedule wakes this chat."
    if op == "cancel":
        job_id = str(body.get("id") or "")
        quiet = wakes.idle_every(job_id) is not None
        if chat is not None and await port.delete(to=chat.inbox, id=job_id):
            if quiet:
                return "Cancelled. A wake-up it already sent is dropped."
            return "Cancelled. A wake-up it already sent still comes once."
        return "No such schedule wakes this chat."
    return "op must be schedule, list or cancel."


async def _conversation(state: Any, slot: Any, op: object) -> Conversation | None:
    """The conversation of the calling tab, which a schedule can be set for once it is saved."""
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.scheduling.chat_wakes import conversation_of

    if conversation_of(slot) is None and op in ("schedule", "subscribe"):
        await save_slot_off_loop(state, slot, expected_slot_name=slot.key)
    return conversation_of(slot)


def _running_slots(state: Any, session_key: str) -> list[Any]:
    """The tabs that run a turn on *session_key* now: tabs can share a session."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return [
        slot
        for slot in list(state._slots.values())
        if slot.turn_running and effective_session_key(slot) == session_key
    ]


def _calling_slot(state: Any, session_key: str) -> Any:
    """The tab whose running turn is the caller's. None with no such turn, and with two:
    tabs can share a session, and neither may lend the other its rights."""
    running = _running_slots(state, session_key)
    return running[0] if len(running) == 1 else None


async def _is_its_call(
    state: Any,
    session_key: str,
    tool: str,
    args: dict[str, Any],
    alive: Callable[[], bool] = lambda: True,
    request_id: object = "",
) -> bool:
    """Whether the running turn itself made this call: a late one of the turn before it
    comes with the same session. The harness's frame of the call may be read a moment
    after the call is here. *alive* is asked before each look: once it says no, the frame
    a later look would find is not this turn's. *request_id* is the harness id the call
    came under, which a claude call's frame must have (``take_open_call``)."""
    from kiro_crew.agent_sdk.open_calls import take_open_call

    for _ in range(_OPEN_CALL_LOOKS):
        if not alive():
            return False
        if take_open_call(
            state.sessions.get_provider(session_key),
            tool,
            args,
            exact=True,
            request_id=request_id if isinstance(request_id, str) else "",
        ):
            return True
        await asyncio.sleep(_OPEN_CALL_LOOK_SECS)
    logger.info("automation: no open call of the running turn matches, so the wake-up will ask")
    return False


async def api_automation(request: web.Request) -> web.Response:
    """Answer one call of the schedule tools for the caller's own, attested chat."""
    from kiro_crew.channel_host import wake_rights
    from kiro_crew.dashboard import webhook_wake_rows
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.portable_events.api import Fault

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
    body = body or {}
    wakes = getattr(state, "_wakes", None)
    op, given = body.get("op"), body.get("args")
    args: dict[str, Any] = given if isinstance(given, dict) else {}
    if op == "schedule":
        # The open call is matched on the same copy that is acted on below.
        if follows and not (
            wakes is not None
            and body.get("tool") == "schedule"
            and await _is_its_call(
                state, session_key, "schedule", args, request_id=body.get("tool_call_id")
            )
        ):
            follows = False
    chat = None
    if slot is not None and wakes is not None:
        chat = await _conversation(state, slot, op)
    ours = not (
        slot is None
        or turn is None
        or slot.task is not turn
        or turn.done()
        or state.get_slot(slot.key) is not slot
        or effective_session_key(slot) != session_key
    )
    if wakes is None:
        # No chat inbox on this gateway (``default_store.inbox``): no schedule, no event.
        if _is_event_call({**args, "op": op}):
            from kiro_crew.scheduling.default_store import events_not_running

            text = await asyncio.to_thread(events_not_running)
        else:
            text = _OFF
    elif not ours:
        text = _NO_CHAT
    else:
        try:
            # The MCP event calls read the same one copy of the arguments.
            call = {**args, "op": op}
            if _is_event_call(call):
                from kiro_crew.dashboard import owner_turn as _owner
                from kiro_crew.dashboard.mcp_event_sink import answer, binding_of

                caller = slot

                # A late call of the turn before comes with the same session: the owner's
                # rights go only to one of this turn's own open calls.
                def its_call() -> Awaitable[bool]:
                    return _is_its_call(
                        state,
                        session_key,
                        str(op),
                        args,
                        alive=lambda: caller.task is turn,
                        # A claude call's frame counts only under its own harness id.
                        request_id=body.get("tool_call_id"),
                    )

                # A discovery read has its own proof (``owner_turn.read_asker``).
                ask = await (
                    _owner.read_asker(slot, turn, call, body.get("tool"), its_call)
                    if op == "list"
                    else _owner.call_asker(slot, turn, op, body.get("tool"), its_call)
                )
                text = await answer(
                    state, session_key, chat, call, binding=binding_of(slot), owner_turn=ask
                )
            else:
                caller = slot

                def lends() -> bool:
                    # Text of someone else may enter the turn while the schedule is made.
                    return caller.task is turn and wake_rights.setter_follows(caller) == follows

                from kiro_crew.dashboard.cron_creator_agents import creating_agents

                agents_of = functools.partial(creating_agents, state)
                text = await _answer(
                    wakes, chat, follows, op, args, lends=lends, agents_of=agents_of
                )
        except (Fault, OSError, sqlite3.Error) as exc:
            code = exc.code if isinstance(exc, Fault) else type(exc).__name__
            logger.warning("automation: a call of %s failed: %s", slot.key, code)
            text = _UNCLEAR.format(code)
    if ours and slot is not None and op == "list" and not _is_event_call({**args, "op": op}):
        # Webhook connections need no chat inbox and no saved chat: they send to the tab.
        # Read from the token store, the one record of a connection.
        hooked = await webhook_wake_rows.listing(state, slot.key, session_key)
        text = f"{text}\n{hooked}" if hooked else text
    return web.json_response({"ok": True, "text": text})
