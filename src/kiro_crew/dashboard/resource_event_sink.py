"""The gateway's half of resource wakes through the Event service.

The Event service knows addresses only. This module is where a session becomes one: a row's
address is the inbox name of the conversation the subscribed session runs in
(:class:`kiro_crew.scheduling.chat_wakes.Conversation`), and its events go out through the
chat wakes' own :meth:`~kiro_crew.scheduling.chat_wakes.ChatWakes.send`, whose reader turns
them into turns. A subscription belongs to the session's own chat (:func:`own_tab`): only
that chat subscribes and only it is woken. The setter's grant is signed inside the
subscribe commit (:func:`bind_for_call`) and stored with the subscription, as a
schedule's is with its job: a wake that shows only the URI then keeps the chat's mode, as
today, and one that holds the server's own text is outside text, as today.
Pause notices are today's (:class:`~kiro_crew.dashboard.resource_wakes.ResourceWakeDispatcher`).
Imported only while ``mcp_gateway.resource_subscriptions.event_service`` is on.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.events.api import TYPE_MATCH
from kiro_crew.events.local import LocalEvents, source_key
from kiro_crew.events.resource_source import ResourceSource

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.channel_host.bot_inbox import BotInbox
    from kiro_crew.channel_host.wake_rights import Follows
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.mcp_gateway.resource_subscriptions import EventSink, ResourceSubscriptionService
    from kiro_crew.scheduling.chat_wakes import ChatWakes

logger = logging.getLogger(__name__)

#: Where the rows live, under the data home.
STORE_DIRNAME = "events"
STORE_FILENAME = "events.db"
#: The longest a send waits for the chat inbox to store it.
SEND_TIMEOUT_SECS = 30.0
#: The tool whose call holds a resource subscription.
_CALL = "resource_subscribe"


def store_path(home: Path) -> Path:
    return home / STORE_DIRNAME / STORE_FILENAME


class ChatInbox:
    """The Event service's sender: an address is a conversation's inbox name, and a send goes
    through the chat wakes, so a reader takes it. Awaited on the loop, so a send holds no
    worker thread while the inbox works (:meth:`ResourceSource._deliver`)."""

    def __init__(
        self, wakes: Callable[[], "ChatWakes | None"], bots: Optional["BotInbox"] = None
    ) -> None:
        self._wakes = wakes
        #: The Bot handler, which takes a Bot's address (``channel_host.bot_inbox``).
        self._bots = bots

    async def __call__(self, address: str, event: dict[str, Any]) -> dict[str, Any]:
        from kiro_crew.portable_events.api import Fault
        from kiro_crew.scheduling.chat_wakes import conversation_in

        chat = conversation_in(address)
        if chat is None and self._bots is not None:
            await asyncio.wait_for(self._bots.send(address, event), SEND_TIMEOUT_SECS)
            return {"delivery_id": ""}
        if chat is None:
            raise Fault("forbidden")
        wakes = self._wakes()
        if wakes is None:
            raise Fault("unavailable")  # Still starting: the send stays owed.
        await asyncio.wait_for(wakes.send(chat, event), SEND_TIMEOUT_SECS)
        return {"delivery_id": ""}

    def send(self, *, address: str, event: dict) -> dict:
        """The blocking sender :class:`LocalEvents` holds: never used on this path."""
        raise RuntimeError("chat inbox sends are awaited, never sent from a thread")


def uri_only_texts(server: str, sub_id: str, uri: str, instruction: str) -> list[str]:
    """The whole text of each wake of a row that shows only the URI: today's ``[Webhook
    wake]``, as an update and as "may have changed". Its grant signs exactly these."""
    from kiro_crew.dashboard.resource_wakes import build_wake_text

    return [
        build_wake_text(server, sub_id, uri, instruction, may_have_changed=changed)
        for changed in (False, True)
    ]


def _said(server: str, sub_id: str, uri: str, instruction: str) -> list[Any]:
    """What a row's grant signs: the row, and the whole text of every wake that may follow
    the chat's mode. A wake with any other text (the server's own words) is not covered."""
    return [server, uri, instruction, uri_only_texts(server, sub_id, uri, instruction)]


def signed_event(
    row: dict[str, Any],
    occurrence: str,
    text: str,
    payload: dict[str, Any],
    due: float,
    instruction: str,
) -> dict[str, Any]:
    """One wake, signed with no more than the setter's grant. A wake that holds the server's
    own text never follows the chat's mode, whatever the grant says. Blocking."""
    from kiro_crew.channel_host import wake_rights

    source = row["source"]
    said = _said(source["server"], row["id"], source["uri"], instruction)
    # The whole text is the setter's own only when it is one of the texts the grant signed.
    own = not payload.get("server_text") and text in said[-1]
    follows = wake_rights.grant_follows(row["grant"], row["to"], row["id"], said) if own else False
    extra: dict[str, Any] = {
        "v": 1,
        "source": source_key(source["kind"], source["server"]),
        "subject": f"sub:{row['id']}",
        "coalesce": f"sub:{row['id']}",
    }
    # No payload: the receiver shows one as outside text and runs its turn untrusted. What
    # it would say (the URI, the kind) is in the text already.
    return wake_rights.signed_event(
        row["to"],
        f"evt_{row['id']}_{occurrence}",
        due,
        text,
        follows=follows,
        own=own,
        kind=TYPE_MATCH,
        extra=extra,
    )


def _timing(
    window_secs: Optional[float] = None, wakes_per_day: Optional[int] = None
) -> dict[str, Any]:
    """The window and the daily cap (each the given value, else the default), and the
    longest text the chat's reader shows."""
    from kiro_crew.channel_host.deliver import _TEXT_MAX
    from kiro_crew.dashboard import resource_wakes

    return {
        "window_secs": resource_wakes.COALESCE_WINDOW_SECS if window_secs is None else window_secs,
        "wakes_per_day": resource_wakes.WAKES_PER_DAY if wakes_per_day is None else wakes_per_day,
        "wake_chars_max": _TEXT_MAX,
    }


def build_source(
    service: "ResourceSubscriptionService",
    state: Callable[[], Optional["DashboardState"]],
    wakes: Callable[[], "ChatWakes | None"],
    *,
    events: LocalEvents,
    window_secs: Optional[float] = None,
    wakes_per_day: Optional[int] = None,
) -> ResourceSource:
    """The resource source for *service* on the opened *events*. Call ``start`` on it once."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.resource_wakes import ResourceWakeDispatcher, own_tab
    from kiro_crew.events.resource_source import OTHER, THIS, UNKNOWN
    from kiro_crew.scheduling.chat_wakes import conversation_in, conversation_of

    # Fed no events: it is here for its notices and its lookup of the own chat. Its limit
    # is the source's, so a budget-pause notice names the one in force.
    timing = _timing(window_secs, wakes_per_day)
    reports = ResourceWakeDispatcher(
        service, state, slot_key=own_tab, wakes_per_day=timing["wakes_per_day"]
    )

    async def holds(session_key: str) -> Optional[str]:
        """The inbox of the conversation the own chat holds now; ``""`` when it runs
        another session; None when it cannot tell (closed, closing, not loaded, or a
        conversation not saved yet)."""
        current = state()
        slot = await reports._resolve_slot(current, session_key) if current else None
        if current is None or slot is None or slot.is_closing:
            return None
        if current.get_slot(own_tab(session_key)) is not slot:
            return None
        if effective_session_key(slot) != session_key:
            return ""
        chat = conversation_of(slot)
        return chat.inbox if chat is not None else None

    async def where(session_key: str, to: str) -> str:
        now = await holds(session_key)
        return UNKNOWN if now is None else THIS if now == to else OTHER

    async def fill(session_key: str, row_to: str) -> Optional[str]:
        named = conversation_in(row_to)
        if named is not None and named.tab == own_tab(session_key):
            return row_to  # The row's own conversation, birth and all.
        return await holds(session_key) or None

    async def budget_paused(session_key: str, server: str, uri: str, sub_id: str, day: str) -> None:
        current = state()
        slot = await reports._resolve_slot(current, session_key) if current else None
        if current is not None and slot is not None:
            await reports._report_budget_pause(
                current, slot, (session_key, server, uri), sub_id, day
            )

    from kiro_crew.platform import redact_via_context

    return ResourceSource(
        events,
        service,
        where,
        fill=fill,
        budget_paused=budget_paused,
        holder_paused=reports._report_liveness_pause,
        build_event=signed_event,
        redact=redact_via_context,
        async_send=ChatInbox(wakes),
        **timing,
    )


def calling_turn(state: Any, session_key: str) -> "tuple[Any, Any, Follows] | None":
    """The tab whose running turn calls now, that turn, and the setter's right as it is at
    the moment of this call (a wake never has more). Read before anything is awaited.
    None when no tab runs the session; a tab of None when two do, so the caller is not
    known."""
    from kiro_crew.channel_host import wake_rights
    from kiro_crew.dashboard.handlers.automation import _running_slots

    running = _running_slots(state, session_key)
    if len(running) != 1:
        return (None, None, False) if running else None
    slot = running[0]
    return slot, slot.task, wake_rights.setter_follows(slot)


async def bind_for_call(
    state: Any,
    turn: "tuple[Any, Any, Follows] | None",
    session_key: str,
    server: str,
    uri: str,
    instruction: str,
    steer: bool | None = None,
    request_id: object = "",
) -> "tuple[Callable[[str], Awaitable[tuple[str, str]]] | None, str]":
    """What the calling *turn*'s subscribe stores with the subscription, and a refusal.

    Only the session's own chat may subscribe: another tab, or a call while two tabs of
    the session run, is told which chat to use. Every subscribe stores the own chat's
    address, saving the chat first; with no running turn it has no right. Refused only
    when no address can be made. The binder answers that address and the signed right;
    it is awaited inside the holder's commit, under its lock. *request_id* is the
    harness id the call came under, which a claude call's frame must have."""
    from kiro_crew.channel_host import wake_rights
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers.automation import (
        _conversation,
        _is_its_call,
        _running_slots,
    )
    from kiro_crew.dashboard.resource_wakes import own_tab

    own = own_tab(session_key)
    follows: Follows
    if turn is not None and (turn[0] is None or turn[0].key != own):
        return None, (
            f"resource subscriptions of this session belong to its own chat {own!r}; "
            "subscribe from that chat"
        )
    if turn is None:
        # No turn calls: the own chat, when it is open on this session. No right.
        slot, task, follows = state.get_slot(own), None, False
        if slot is None or slot.is_closing or effective_session_key(slot) != session_key:
            return None, (
                f"this session's chat {own!r} is not open, so there is no chat to wake; "
                "open it and subscribe again"
            )
    else:
        slot, task, follows = turn

    def running() -> bool:
        return task is not None and not task.done() and slot.task is task

    def alone() -> bool:
        # The same turn, and still the only tab that runs the session: a frame another
        # tab's turn put there is not this call's.
        return running() and len(_running_slots(state, session_key)) == 1

    chat = await _conversation(state, slot, "subscribe")
    if chat is None:
        return None, f"the chat {own!r} could not be saved, so it has no address; try again"
    inbox = chat.inbox
    # The open call must be this turn's own call, all of it: the arguments the grant
    # signs. Its frame may come a moment after the request, and only while it runs.
    asked: dict[str, Any] = {"server": server, "uri": uri, "instruction": instruction}
    if steer is not None:
        asked["steer"] = steer
    if follows and not await _is_its_call(
        state, session_key, _CALL, asked, alive=alone, request_id=request_id
    ):
        follows = False

    async def bind(sub_id: str) -> tuple[str, str]:
        # Under the holder's lock: a turn stopped before the commit lends no right, and one
        # that text of someone else entered meanwhile lends none either.
        def lends() -> bool:
            return bool(follows) and running() and wake_rights.setter_follows(slot) == follows

        if not lends():
            return inbox, ""
        said = _said(server, sub_id, uri, instruction)
        try:
            grant = await asyncio.to_thread(
                wake_rights.sign_grant, inbox, sub_id, said, follows=follows
            )
        except Exception:  # noqa: BLE001 - the subscribe stands, with no right
            logger.warning("events: could not sign the grant of %s", sub_id, exc_info=True)
            return inbox, ""
        return inbox, grant if lends() else ""

    return bind, ""


async def through_events(
    orch: Any,
    direct: "Callable[[ResourceSubscriptionService], EventSink]",
    closers: list[Any],
    window_secs: Optional[float] = None,
    wakes_per_day: Optional[int] = None,
) -> Any:  # the sink factory the broker passes on, named as it names it
    """*direct*'s place as the holder service's sink factory: the resource source, or
    *direct* itself while the chat wakes are off or the store cannot open, so wakes keep
    coming straight into the chat. The store is opened here, off the loop, before the
    holders restore. Each source started goes on *closers*, which the caller closes."""
    from kiro_crew.config.paths import data_home
    from kiro_crew.scheduling.default_store import events_inbox

    no_crons = getattr(orch, "_no_crons", False)
    if events_inbox(orch._cfg.channel_servers.wakes, no_crons=no_crons) is None:
        logger.warning(
            "events: event_service is on but the chat inbox does not start here "
            "(channel_servers.wakes names no usable inbox, or KIROCREW_SCHEDULES is off); "
            "resource wakes go straight into the chat"
        )
        return direct
    wakes = ChatInbox(lambda: getattr(orch, "_wakes", None))
    try:
        events = await asyncio.to_thread(LocalEvents, store_path(data_home()), wakes)
    except Exception:  # noqa: BLE001 - an unreadable store must not stop the wakes
        logger.exception("events: the events store did not open; wakes go into the chat")
        return direct

    def sink_for(service: "ResourceSubscriptionService") -> "EventSink":
        state = orch.dashboard_state
        if state is None:
            return direct(service)
        if wakes_per_day is not None:
            service.wakes_per_day = wakes_per_day
        source = build_source(
            service,
            lambda: orch.dashboard_state,
            lambda: getattr(orch, "_wakes", None),
            events=events,
            window_secs=window_secs,
            wakes_per_day=wakes_per_day,
        )
        closers.append(source)
        state._resource_events = source
        task = asyncio.ensure_future(source.start())
        task.set_name("events-resource-start")
        orch._background_tasks.add(task)
        task.add_done_callback(orch._background_tasks.discard)
        return source.handle

    return sink_for
