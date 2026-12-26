"""The gateway's half of resource wakes through the Event service.

The Event service knows addresses only. This module is where a session becomes one: a row's
address is the inbox name of the conversation the subscribed session runs in
(:class:`kiro_crew.scheduling.chat_wakes.Conversation`), and its events go out through the
chat wakes' own :meth:`~kiro_crew.scheduling.chat_wakes.ChatWakes.send`, whose reader turns
them into turns. The grant is signed when the subscribing turn holds its row
(:func:`hold_row`), as a schedule's is: a wake that shows only the URI then keeps the
chat's mode, as today, and one that holds the server's own text is outside text, as today.
Pause notices are today's (:class:`~kiro_crew.dashboard.resource_wakes.ResourceWakeDispatcher`).
Imported only while ``mcp_gateway.resource_subscriptions.event_service`` is on.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.events.api import TYPE_MATCH
from kiro_crew.events.local import LocalEvents, source_key
from kiro_crew.events.resource_source import Binding, ResourceSource

if TYPE_CHECKING:  # pragma: no cover - typing only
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

    def __init__(self, wakes: Callable[[], "ChatWakes | None"]):
        self._wakes = wakes

    async def __call__(self, address: str, event: dict[str, Any]) -> dict[str, Any]:
        from kiro_crew.portable_events.api import Fault
        from kiro_crew.scheduling.chat_wakes import conversation_in

        chat = conversation_in(address)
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
    follows = own and wake_rights.grant_follows(row["grant"], row["to"], row["id"], said)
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


def _timing() -> dict[str, Any]:
    """The window and the daily cap, from where today's resource wakes have them, and the
    longest text the chat's reader shows."""
    from kiro_crew.channel_host.deliver import _TEXT_MAX
    from kiro_crew.dashboard import resource_wakes

    return {
        "window_secs": resource_wakes.COALESCE_WINDOW_SECS,
        "wakes_per_day": resource_wakes.WAKES_PER_DAY,
        "wake_chars_max": _TEXT_MAX,
    }


def build_source(
    service: "ResourceSubscriptionService",
    state: Callable[[], Optional["DashboardState"]],
    wakes: Callable[[], "ChatWakes | None"],
    *,
    events: LocalEvents,
) -> ResourceSource:
    """The resource source for *service* on the opened *events*. Call ``start`` on it once."""
    from kiro_crew.dashboard.resource_wakes import ResourceWakeDispatcher
    from kiro_crew.scheduling.chat_wakes import conversation_of

    # Fed no events: it is here for its notices and its slot lookup, which read the chat
    # as today.
    reports = ResourceWakeDispatcher(service, state)

    async def address_of(session_key: str) -> Optional[str]:
        current = state()
        slot = await reports._resolve_slot(current, session_key) if current else None
        if current is None or slot is None:
            return None
        if not reports._slot_is_current(current, slot, session_key):
            return None  # A tab that runs another session now is not this chat.
        chat = conversation_of(slot)
        return chat.inbox if chat is not None else None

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
        address_of,
        budget_paused=budget_paused,
        holder_paused=reports._report_liveness_pause,
        build_event=signed_event,
        redact=redact_via_context,
        async_send=ChatInbox(wakes),
        **_timing(),
    )


def calling_turn(state: Any, session_key: str) -> "tuple[Any, Any] | None":
    """The tab whose running turn calls now, and that turn, read before anything is
    awaited: a subscribe can take long, and another tab of the session may run by then.
    None while the Event service is off or no single tab runs the session."""
    from kiro_crew.dashboard.handlers.automation import _calling_slot

    if getattr(state, "_resource_events", None) is None:
        return None
    slot = _calling_slot(state, session_key)
    return (slot, slot.task) if slot is not None else None


def _still_runs(state: Any, session_key: str, slot: Any, task: Any) -> bool:
    """Whether *slot* still runs *task*, the turn that called, as the one running caller of
    *session_key*: only then may that turn's call frame be taken."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers.automation import _calling_slot

    return (
        state.get_slot(slot.key) is slot
        and effective_session_key(slot) == session_key
        and slot.task is task
        and task is not None
        and not task.done()
        and _calling_slot(state, session_key) is slot
    )


async def _its_own_call(
    state: Any, session_key: str, asked: dict[str, Any], slot: Any, task: Any
) -> bool:
    """Whether the calling turn's own open call is this subscribe, all of it. The harness's
    frame of the call may be read a moment after the call is here. A frame is taken only
    while the captured tab and turn still run; another turn's frame is left alone."""
    from kiro_crew.agent_sdk.open_calls import take_open_call
    from kiro_crew.dashboard.handlers import automation

    for _ in range(automation._OPEN_CALL_LOOKS):
        if not _still_runs(state, session_key, slot, task):
            return False
        if take_open_call(state.sessions.get_provider(session_key), _CALL, asked, exact=True):
            return True
        await asyncio.sleep(automation._OPEN_CALL_LOOK_SECS)
    return False


async def bind(
    state: Any, session_key: str, server: str, uri: str, turn: "tuple[Any, Any] | None"
) -> "Binding | None":
    """The binding of a subscribe, made before it is awaited: the calling tab's chat
    address, so the first update finds where to go. Its address is "" (no row at all)
    when no single tab runs the session or that tab has no chat. None while the Event
    service is off."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers.automation import _conversation

    source: ResourceSource | None = getattr(state, "_resource_events", None)
    if source is None:
        return None
    to, slot, task = "", None, None
    if turn is not None:
        slot, task = turn
        if state.get_slot(slot.key) is slot and effective_session_key(slot) == session_key:
            # A chat whose transcript is not saved yet has no name an inbox can carry.
            chat = await _conversation(state, slot, "schedule")
            to = chat.inbox if chat is not None else ""
    return source.bind(session_key, server, uri, to, tab=slot, task=task)


async def hold_row(
    state: Any,
    session_key: str,
    server: str,
    uri: str,
    sub_id: str,
    instruction: str,
    binding: "Binding | None",
) -> None:
    """Write the row of a subscribe that returned, with its grant, through its *binding*.

    The grant says yes only when the bound turn still runs, it follows the chat's mode,
    and its own open call is the one that subscribed. The row is written only while the
    binding is current, so a re-subscribe or an unsubscribe meanwhile wins. A failure
    leaves the row to its binding at the first update, with no grant."""
    from kiro_crew.channel_host import wake_rights

    source: ResourceSource | None = getattr(state, "_resource_events", None)
    if source is None or binding is None or not binding.to:
        return
    slot, task = binding.tab, binding.task
    follows = (
        slot is not None
        and _still_runs(state, session_key, slot, task)
        and wake_rights.setter_follows(slot)
    )
    # The open call must be this call, all of it: the arguments the grant signs and no other.
    asked = {"server": server, "uri": uri, "instruction": instruction}
    follows = follows and await _its_own_call(state, session_key, asked, slot, task)
    try:
        grant = await asyncio.to_thread(
            wake_rights.sign_grant,
            binding.to,
            sub_id,
            _said(server, sub_id, uri, instruction),
            follows=follows,
        )
        await source.adopt(binding, session_key, server, uri, sub_id, grant)
    except Exception:  # noqa: BLE001 - the subscribe stands; its row comes at the first update
        logger.warning("events: could not hold the row of %s", sub_id, exc_info=True)


def unbind(state: Any, session_key: str, server: str, uri: str, binding: "Binding | None") -> None:
    """End the binding of a subscribe the holder refused."""
    source: ResourceSource | None = getattr(state, "_resource_events", None)
    if source is not None and binding is not None:
        source.unbind(session_key, server, uri, binding)


async def through_events(
    orch: Any,
    direct: "Callable[[ResourceSubscriptionService], EventSink]",
    closers: list[Any],
) -> Any:  # the sink factory the broker passes on, named as it names it
    """*direct*'s place as the holder service's sink factory: the resource source, or
    *direct* itself while the chat wakes are off or the store cannot open, so wakes keep
    coming straight into the chat. The store is opened here, off the loop, before the
    holders restore. Each source started goes on *closers*, which the caller closes."""
    from kiro_crew.config.paths import data_home
    from kiro_crew.scheduling.chat_wakes import entry_error

    entry = orch._cfg.channel_servers.wakes
    if not entry or entry_error(entry):
        logger.warning(
            "events: event_service is on but channel_servers.wakes is not usable; "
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
        source = build_source(
            service,
            lambda: orch.dashboard_state,
            lambda: getattr(orch, "_wakes", None),
            events=events,
        )
        closers.append(source)
        state._resource_events = source
        task = asyncio.ensure_future(source.start())
        task.set_name("events-resource-start")
        orch._background_tasks.add(task)
        task.add_done_callback(orch._background_tasks.discard)
        return source.handle

    return sink_for
