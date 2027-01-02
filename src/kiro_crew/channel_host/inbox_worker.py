"""Deliver the messages of durable inboxes into Crew sessions.

``channel_servers.inboxes`` names each inbox and the session it feeds. With none, the
gateway never imports this module. Another machine, a script or another Crew sends to
the inbox through :mod:`kiro_crew.portable_events`; what it sends waits there while
the gateway is down or the session is busy, and then starts an untrusted turn.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.worker import Message, NotNow, Receiver, dispatch_one

logger = logging.getLogger(__name__)

#: The name governance judges: an ``mcp`` rule on ``@crew-inbox`` allows or denies it.
GOVERNED_AS = "crew-inbox"
IDLE_SECS = 2.0
RETRY_MAX_SECS = 30.0
#: Why a message waits for a chat with no open tab.
NOT_OPEN = "the session is not open"
_LOCAL = {"session", "address", "path", "account"}
_REMOTE = {"session", "address", "url", "token"}


def _entry_error(entry: dict[str, Any], used: set[str]) -> str:
    """What is wrong with one ``channel_servers.inboxes`` entry, naming no value."""
    if set(entry) not in (_LOCAL, _REMOTE):
        return "needs session and address, with path and account, or with url and token"
    if not all(isinstance(value, str) and value.strip() for value in entry.values()):
        return "every value must be text"
    if entry["address"] in used:
        return "another entry already reads this address"
    if "token" in entry and not entry["token"].startswith("secret://"):
        return "token must be a secret:// reference"
    return ""


def _open(entry: dict[str, Any]) -> Port:
    """The provider of one entry. Blocking."""
    from kiro_crew.config.paths import data_home

    home = data_home()
    if "url" in entry:
        from kiro_crew.mcp_gateway.secret_uri import resolve_secret_uris
        from kiro_crew.portable_events.http import Remote

        token = resolve_secret_uris({"token": entry["token"]}, home, subject="inbox")[0]["token"]
        return Remote(entry["url"], token)
    from kiro_crew.channel_host.boot import STATE_DIRNAME
    from kiro_crew.portable_events.store import SqliteStore

    # A plain file name is in the host's state folder, which agents cannot write.
    return SqliteStore(home / STATE_DIRNAME / Path(entry["path"])).for_account(entry["account"])


def _message_text(name: str, message: Message) -> str:
    """The line the model reads, framed as an outside event with its sender and id."""
    from kiro_crew.channel_host.deliver import _TEXT_MAX, mcp_event_text

    data = message.event["data"]
    text = mcp_event_text(
        f"{GOVERNED_AS} {name} from {message.sender}",
        {"eventId": message.delivery_id, "name": message.event["type"], "data": data},
    )
    said = data.get("text")
    size = len(said if isinstance(said, str) else json.dumps(data, separators=(",", ":")))
    if size > _TEXT_MAX:
        text += f"\n(Cut: the first {_TEXT_MAX} of {size} characters.)"
    return text


def _turns_admitted(state: Any) -> bool:
    """Whether the gateway starts turns now: the two questions the chat's own queue asks.
    What else can refuse a turn is the session's to decide and to show in the chat."""
    from kiro_crew.dashboard.chat_runner import _gateway_shutdown_requested
    from kiro_crew.memory_startup import memory_prepared

    return memory_prepared() and not _gateway_shutdown_requested(state)


def _grant_holds(orch: Any, slot: Any) -> bool:
    """Whether Trust or YOLO holds a message: a workflow it starts would take the grant."""
    from kiro_crew.channel_host.boot import workflows_on
    from kiro_crew.channel_host.deliver import _session_has_workflows, _slot_trusted, _yolo_holds

    return (workflows_on(orch) or _session_has_workflows(orch.dashboard_state, slot)) and (
        _yolo_holds(slot) or _slot_trusted(slot)
    )


async def _receive(
    orch: Any,
    name: str,
    session_key: str,
    audited: dict[str, Any],
    message: Message,
    *,
    own_text: str | None = None,
    row_meta: dict[str, Any] | None = None,
    signed: bool = False,
    crew: bool = False,
    listed: bool = False,
    tab: str = "",
    is_for: Callable[[Any], bool] | None = None,
    turn_ids: tuple[str, ...] = (),
    admit_also: Callable[[Any], bool] | None = None,
    nudge: dict[str, Any] | None = None,
) -> NotNow | None:
    """Start a turn with *message* in *session_key*, or say why it must wait.

    *audited* keeps this inbox's last audited policy answer between messages. *own_text*
    is the line of a wake, and *row_meta* what its row says of it; with *signed* the chat set it itself, so no outside server's
    policy is asked. *nudge* (a loop job's wake, ``scheduling.loops``) starts it as that
    loop's own cycle (``deliver.deliver_to_session``).
    *crew* starts its turn as the chat's own background turn, and *listed* as the turn of the
    listed channel sender whose turn set the wake (``wake_rights.LISTED``); else it is
    untrusted. *tab*
    is the one tab that may take it, whatever its session is, while *is_for* says yes to it.
    """
    from kiro_crew import crew_pause
    from kiro_crew.channel_host.auto_boot import _slot_binding, _slot_bound_as, mcp_server_permitted
    from kiro_crew.channel_host.deliver import _resolve_slot, _resolve_tab, deliver_to_session
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    # Off the loop: an over-long event is redacted whole.
    text = (
        own_text if own_text is not None else await asyncio.to_thread(_message_text, name, message)
    )
    try:
        state = orch.dashboard_state
        slot = None
        if state is not None:
            slot = await (_resolve_tab(state, tab) if tab else _resolve_slot(state, session_key))
        if slot is None or slot.is_closing:
            return NotNow(NOT_OPEN)
        if is_for is not None and not is_for(slot):
            return NotNow(NOT_OPEN)  # The name belongs to another chat now.
        if tab:
            session_key = effective_session_key(slot)
        # The chat's agent and app as they are now: a key can be used again by a chat
        # with another agent. *admit* asks the slot that takes the text, with no wait
        # before the turn starts, whether it still is what the ceiling judged.
        binding = _slot_binding(slot)
        # Only a loop's wake names one, so every other call is as it was.
        loop_wake: dict[str, Any] = {"nudge": nudge} if nudge is not None else {}
        if not signed:
            permitted = functools.partial(
                mcp_server_permitted, session_key, binding[0], GOVERNED_AS, app=binding[3]
            )
            allowed = await asyncio.to_thread(permitted)
            asked = (binding[0], binding[3])
            if audited.get("answer") != (*asked, allowed):
                # Audited when it is new or changes, and the audited answer is acted on.
                allowed = await asyncio.to_thread(functools.partial(permitted, audit=True))
                audited["answer"] = (*asked, allowed)
            if not allowed:
                return NotNow("the policy does not permit it for this session's agent")
        if await deliver_to_session(
            lambda: orch.dashboard_state,
            session_key,
            text,
            admit=lambda taker: (
                _slot_bound_as(taker, session_key, binding)
                and (is_for is None or is_for(taker))
                and _turns_admitted(state)
                # A turn that follows the grant need not wait for its end.
                and (crew or listed or not _grant_holds(orch, taker))
                and (admit_also is None or admit_also(taker))
            ),
            delivery_id=message.delivery_id,
            trusted=crew or listed,
            crew=crew,
            tab=tab,
            turn_ids=turn_ids,
            row_meta=row_meta,
            **loop_wake,
        ):
            return None
    except (OSError, sqlite3.Error) as exc:
        # The disk's fault, not the row's: parking would set aside every row in turn.
        # A chat that can be read but is damaged raises another error, which counts.
        logger.warning("inbox %s: %s", name, exc)
        return NotNow(f"{type(exc).__name__} on this host")
    if not _turns_admitted(state):
        return NotNow("the gateway is not ready to run a turn")
    if crew_pause.holds_slot(slot):
        return NotNow("the session is paused")
    if slot.running:
        return NotNow("the session runs a turn")
    if not (crew or listed) and _grant_holds(orch, slot):
        return NotNow("Trust or YOLO is on in this session while Kiro Workflows can run")
    return NotNow("the session cannot start a turn yet")


async def _serve(orch: Any, name: str, entry: dict[str, Any]) -> None:
    """Deliver one inbox for as long as the gateway runs."""
    session_key = entry["session"]

    async def idle(_port: Port) -> bool:
        await asyncio.sleep(IDLE_SECS)
        return True

    await pump(
        orch,
        name,
        session_key,
        entry["address"],
        functools.partial(_open, entry),
        functools.partial(_receive, orch, name, session_key, {}),
        idle,
    )


async def pump(
    orch: Any,
    name: str,
    session_key: str,
    address: str,
    open_port: Callable[[], Port],
    receive: Receiver,
    idle: Callable[[Port], Awaitable[bool]],
    *,
    dispatch: Callable[[Port, str, Receiver], Awaitable[bool | None]] = dispatch_one,
) -> None:
    """Hand the rows of *address* to *receive*, one by one. With none left, *idle* waits
    for the next look, or answers False to end this. *dispatch* hands rows over as
    ``worker.dispatch_one`` does, and answers as it does."""
    from kiro_crew.channel_host.boot import running_turn

    port: Port | None = None
    said = ""
    delay = 1.0
    while True:
        turn, problem = None, ""
        try:
            # Read before the claim, so it is the turn that may refuse the message.
            turn = running_turn(orch, session_key)
            if port is None:
                port = await asyncio.to_thread(open_port)
            left = await dispatch(port, address, receive)
            if left is None and not await idle(port):
                return
        except Exception as exc:  # noqa: BLE001 - one inbox must not stop another
            problem = exc.code if isinstance(exc, Fault) else type(exc).__name__
            # Opened again: the secret or the file may have been put right.
            port, left = None, False
        if problem != said:
            said = problem
            logger.warning("inbox %s: %s", name, problem or "works again")
        if left is not False:
            delay = 1.0
        else:
            if turn is not None and not problem:
                # Tried again as soon as that turn ends; waiting never cancels it.
                await asyncio.wait({turn}, timeout=delay)
            else:
                await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX_SECS)


def start_inboxes(orch: Any, entries: dict[str, dict[str, Any]]) -> None:
    """One task per usable entry, on *orch*. Not in an LTS build, as with every preview."""
    from kiro_crew.edition_locks import locked_off

    if locked_off():
        logger.warning("channel_servers.inboxes is ignored in this build")
        return
    tasks = []
    used: set[str] = set()
    for name, entry in entries.items():
        problem = _entry_error(entry, used)
        if problem:
            logger.warning("inbox %r skipped: %s", name, problem)
            continue
        used.add(entry["address"])
        tasks.append(asyncio.create_task(_serve(orch, name, entry), name=f"inbox-{name}"))
    orch._inbox_tasks = tasks


async def stop_inboxes(orch: Any) -> None:
    tasks = getattr(orch, "_inbox_tasks", [])
    orch._inbox_tasks = []
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def apply_inboxes(orch: Any, entries: dict[str, dict[str, Any]]) -> None:
    """Serve *entries*, the ``channel_servers.inboxes`` saved now, in place of what runs.

    Every pump stops and the saved entries start, as a gateway start does. A message is
    taken off its inbox only once its turn holds it, so one a stopped pump was handing
    over waits in the inbox for the pump that follows.
    """
    await stop_inboxes(orch)
    if entries:
        start_inboxes(orch, entries)
