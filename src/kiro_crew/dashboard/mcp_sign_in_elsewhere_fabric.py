"""The rows that tell a chat an MCP sign-in waits in another chat (runtime fabric on).

Chats share one engine with the ``runtime_fabric`` preview on, and the engine opens one
sign-in per connection, not per chat: one chat draws the Authorize card, and every other
chat's call to that server waits for it with nothing on screen that says so. A second
sign-in a person asks for waits for the first. A worker's sign-in shows only in the
worker's chat, which a person may never open. So each of those chats gets one row naming
the chat to go to:

- a chat whose running turn holds the server when the card is drawn, or that starts a
  turn while the sign-in is open (:func:`card_drawn`, :func:`turn_admitted`), when the
  chats share one connection to the server;
- a chat with a connection of its own whose call may be the one the card is for, once it
  still has no card of its own after :data:`_OWN_CARD_SECS` (:func:`_tell_passed_over`);
- a chat whose own sign-in is in line behind another (:func:`turn_admitted`'s hook);
- the conductor of a worker whose chat drew the card (:func:`card_drawn`) or that started
  with a server nobody signed in to (:func:`worker_needs`), one row per worker: each one
  has no tools of that server until its own chat signs in.

An idle chat's card is closed here too when its sign-in ends (:func:`_ended`).

A row is for the person: it starts no turn and is no message to the model. The conductor
is the one the worker's binding names, else the chat whose agent opened it. Every entry
point is best-effort: a row that cannot be built is skipped and logged.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk import mcp_sign_in_fabric as engine
from kiro_crew.dashboard.gateway_notice import (
    GATEWAY_NOTICE_MCP_SIGN_IN_ELSEWHERE,
    GATEWAY_NOTICE_MCP_SIGN_IN_IN_LINE,
    GATEWAY_NOTICE_MCP_SIGN_IN_QUEUED,
    GATEWAY_NOTICE_MCP_SIGN_IN_UNNAMED,
    GATEWAY_NOTICE_MCP_SIGN_IN_WORKER,
    gateway_notice_meta,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger("kiro_crew.dashboard.chat_runner")

#: ``meta.kind`` of these rows, which keeps them visible in a folded turn.
MCP_SIGN_IN_ELSEWHERE_KIND = "mcp_sign_in_elsewhere"

#: How long a chat that called at the same time waits for its own card before it is told of
#: another's: its connection's link is seconds behind at most.
_OWN_CARD_SECS = 5.0

_TEXTS = {
    GATEWAY_NOTICE_MCP_SIGN_IN_ELSEWHERE: (
        "⚠ {server} needs a sign-in, and its sign-in card is in the chat “{chat}”. "
        "Calls to {server} from this chat wait until that sign-in is done."
    ),
    GATEWAY_NOTICE_MCP_SIGN_IN_IN_LINE: (
        "⚠ The sign-in to {server} starts by itself after the sign-in to {other} in the "
        "chat “{chat}” ends."
    ),
    GATEWAY_NOTICE_MCP_SIGN_IN_QUEUED: (
        "⚠ The sign-in to {server} starts by itself once another MCP server's sign-in or "
        "reconnect ends."
    ),
    GATEWAY_NOTICE_MCP_SIGN_IN_UNNAMED: (
        "⚠ {server} needs a sign-in, and its sign-in card is in another chat. "
        "Calls to {server} from this chat wait until that sign-in is done."
    ),
    GATEWAY_NOTICE_MCP_SIGN_IN_WORKER: (
        "⚠ The worker chat “{chat}” needs a sign-in to {server}. Open that chat to sign in."
    ),
}


def _tell(
    state: DashboardState,
    slot: _ChatSlot,
    token: str,
    server: str,
    holder: _ChatSlot | None,
    other: str,
) -> None:
    from kiro_crew.dashboard.state import SlotOrigin, append_and_surface
    from kiro_crew.security import redact

    if holder is not None and (
        slot._app != holder._app
        # An app granted ``slots:user`` reads a person's chats, and not a chat of the gateway's.
        # A worker's conductor holds its title already.
        or (slot._origin == SlotOrigin.USER != holder._origin)
        and token != GATEWAY_NOTICE_MCP_SIGN_IN_WORKER
    ):
        # An app that reads this chat may not read the other one: its title and its
        # server's name stay out.
        holder = None
        if token == GATEWAY_NOTICE_MCP_SIGN_IN_ELSEWHERE:
            token = GATEWAY_NOTICE_MCP_SIGN_IN_UNNAMED
        elif token == GATEWAY_NOTICE_MCP_SIGN_IN_IN_LINE:
            token = GATEWAY_NOTICE_MCP_SIGN_IN_QUEUED
        else:
            return
    args = {
        "server": redact(server),
        "chat": redact(holder.display_title) if holder is not None else "",
        "other": redact(other) if holder is not None else "",
    }
    append_and_surface(
        state,
        slot,
        "notice",
        _TEXTS[token].format(**args),
        "msg msg-warn",
        meta={"kind": MCP_SIGN_IN_ELSEWHERE_KIND, **gateway_notice_meta(token, **args)},
    )


def _provider(state: DashboardState, slot: _ChatSlot) -> Any:
    from kiro_crew.dashboard.chat_utils import effective_session_key

    return state.sessions.get_provider(effective_session_key(slot))


def _chat_of(state: DashboardState, session_id: str) -> _ChatSlot | None:
    """The open chat whose session is *session_id*, or None."""
    for slot in list(state._slots.values()):
        found = engine.session_of(_provider(state, slot))
        if found is not None and found[1] == session_id:
            return slot
    return None


def _card(slot: _ChatSlot, server: str) -> str:
    """The id of the sign-in whose open Authorize card *slot* shows for *server*, or ``""``.

    The id is the row id of the first card of that sign-in: a link the engine sends again
    draws a new card and retires the one before it (``superseded``), and is still the
    sign-in a waiting chat was told of. A server a Connections card owns has its sign-in
    there, for every chat, so its row here counts as no card while Connections is shown.
    """
    from kiro_crew.security import redact

    name = redact(server)
    first = ""
    for row in reversed(slot.messages):
        meta = row.get("meta") or {}
        if row.get("role") != "mcp_oauth" or meta.get("server_name") != name:
            continue
        if not (_is_open(meta) or (first and meta.get("superseded"))):
            break
        first = str(meta.get("mid") or "")
    return first


def _is_open(meta: dict[str, Any]) -> bool:
    from kiro_crew.config import live

    ended = ("completed", "failed", "superseded", "expired")
    if not meta.get("oauth_url") or any(meta.get(flag) for flag in ended):
        return False
    return not (meta.get("card_owned") and live.adopted().connections_ui)


def _tell_elsewhere(state: DashboardState, slot: _ChatSlot, server: str, holder: _ChatSlot) -> None:
    """Name *holder*'s card in *slot*, once per sign-in."""
    from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new

    card = _card(holder, server)
    if card and _session_notice_is_new(slot, MCP_SIGN_IN_ELSEWHERE_KIND, card):
        _tell(state, slot, GATEWAY_NOTICE_MCP_SIGN_IN_ELSEWHERE, server, holder, "")


def turn_admitted(state: DashboardState, slot: _ChatSlot, client: Any, *, person: bool) -> None:
    """A turn of *slot* starts on *client*: record whose it is, and name each open sign-in
    another chat shows for a server this one holds."""
    try:
        waiting = functools.partial(_in_line, state, slot)
        ended = functools.partial(_ended, state, slot)
        for server, session_id in engine.note_turn(
            client, person=person, on_waiting=waiting, on_ended=ended
        ):
            holder = _chat_of(state, session_id)
            if holder is not None and holder is not slot:
                _tell_elsewhere(state, slot, server, holder)
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.warning("Failed to name a sign-in another chat shows", exc_info=True)


def _in_line(
    state: DashboardState, slot: _ChatSlot, server: str, busy_session: str, busy_server: str
) -> None:
    """The sign-in *slot* asked for waits behind the one *busy_session* runs, whose chat may
    be gone, or behind a reconnect (*busy_session* ``""``)."""
    holder = _chat_of(state, busy_session) if busy_session else None
    if holder is slot:
        return
    if holder is None:
        _tell(state, slot, GATEWAY_NOTICE_MCP_SIGN_IN_QUEUED, server, None, busy_server)
        return
    token = GATEWAY_NOTICE_MCP_SIGN_IN_IN_LINE
    if server == busy_server:
        token = GATEWAY_NOTICE_MCP_SIGN_IN_ELSEWHERE
    _tell(state, slot, token, server, holder, busy_server)


def _ended(state: DashboardState, slot: _ChatSlot, server: str, success: bool, error: str) -> None:
    """The sign-in whose card *slot* shows ended: close the card now. A running turn that
    reads the same end later finds it closed."""
    from kiro_crew.dashboard import chat_runner

    runner: Any = chat_runner  # its owners' names are bound at import, where mypy sees none
    if state._slots.get(slot.key) is slot:
        runner._mark_mcp_oauth_completed(state, slot, server, success=success, error=error)


async def card_drawn(state: DashboardState, slot: _ChatSlot, client: Any, server: str) -> None:
    """*slot* drew the card of a sign-in a call opened: tell its conductor and the chats
    whose running turn waits for it too."""
    try:
        card = _card(slot, server)
        if not card or not engine.is_mid_session(client, server):
            return
        conductor = await _tell_conductor(state, slot, server, card)
        for other in list(state._slots.values()):
            if other is slot or other is conductor:
                continue
            provider = _provider(state, other)
            if engine.waits_on_card(provider, server, client, admitted=other.turn_running):
                _tell_elsewhere(state, other, server, slot)
        if _passed_over(state, slot, client, server):
            task = asyncio.get_running_loop().create_task(
                _tell_passed_over(state, slot, client, server)
            )
            state._background_tasks.add(task)
            task.add_done_callback(state._background_tasks.discard)
    except Exception:  # noqa: BLE001 - the card itself is drawn
        logger.warning("Failed to tell other chats of a sign-in card", exc_info=True)


def _passed_over(
    state: DashboardState, slot: _ChatSlot, client: Any, server: str
) -> list[_ChatSlot]:
    """The other chats whose open call *slot*'s card may be for."""
    return [
        other
        for other in list(state._slots.values())
        if other is not slot and engine.might_wait_on_card(_provider(state, other), server, client)
    ]


async def _tell_passed_over(
    state: DashboardState, slot: _ChatSlot, client: Any, server: str
) -> None:
    """Name *slot*'s card in each chat that called too and still has none of its own."""
    try:
        await asyncio.sleep(_OWN_CARD_SECS)
        for other in _passed_over(state, slot, client, server):
            _tell_elsewhere(state, other, server, slot)
    except Exception:  # noqa: BLE001 - an informational row
        logger.warning("Failed to tell other chats of a sign-in card", exc_info=True)


def worker_needs(
    state: DashboardState, slot: _ChatSlot, payload: dict[str, Any] | None, provider: Any
) -> None:
    """*slot* published its session's MCP report *payload*: tell its conductor, if it has one,
    of each server that waits for a sign-in, once per worker and server.

    Whatever main's own row (``_notice_mcp_sign_in_needed``) did: that one is held back once
    any person's chat named the server, and a worker's conductor may never have seen it. A
    server whose card a call opened is :func:`card_drawn`'s.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_OPEN_EXTERNAL_URL
    from kiro_crew.agent_sdk.capabilities import capabilities_of

    try:
        waiting = [
            name
            for name in (payload or {}).get("awaiting_auth") or ()
            if isinstance(name, str) and name and not engine.is_mid_session(provider, name)
        ]
        if not waiting or capabilities_of(provider).backend not in ACP_BACKENDS_OPEN_EXTERNAL_URL:
            return
        task = asyncio.get_running_loop().create_task(_tell_worker_needs(state, slot, waiting))
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
    except Exception:  # noqa: BLE001 - an informational row must never fail a publish
        logger.warning("Failed to tell a conductor of a sign-in", exc_info=True)


async def _tell_worker_needs(state: DashboardState, slot: _ChatSlot, servers: list[str]) -> None:
    from kiro_crew.dashboard.state import load_window_off_loop

    try:
        told = [server for server in servers if await _tell_conductor(state, slot, server, "")]
        if told:
            await load_window_off_loop(slot)
            _say_how(state, slot, told)
    except Exception:  # noqa: BLE001 - an informational row
        logger.warning("Failed to tell a conductor of a sign-in", exc_info=True)


def _say_how(state: DashboardState, slot: _ChatSlot, servers: list[str]) -> None:
    """Main's "needs you to sign in" row in the worker chat its conductor now points to, when
    main held it back because another chat named the server."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.state import append_and_surface
    from kiro_crew.security import redact

    runner: Any = chat_runner
    kind = runner.MCP_SIGN_IN_NEEDED_KIND
    if slot._mcp_sign_in_notice_shown or any(
        (row.get("meta") or {}).get("kind") == kind for row in slot.messages
    ):
        return
    slot._mcp_sign_in_notice_shown = True
    shown = [redact(server) for server in servers[: runner._MCP_SIGN_IN_NOTICE_NAMES]]
    more = len(servers) - len(shown)
    append_and_surface(
        state,
        slot,
        "notice",
        runner._mcp_sign_in_needed_notice(shown, more),
        "msg msg-warn",
        meta={"kind": kind, "servers": shown, "more": more},
    )


async def _tell_conductor(
    state: DashboardState, slot: _ChatSlot, server: str, card: str
) -> _ChatSlot | None:
    """Name *slot* and *server* in its conductor's chat, once per sign-in *card* (``""``: the
    worker started unsigned, which a card already told covers); that chat or None."""
    from kiro_crew import session_ledger, work_ledger
    from kiro_crew.dashboard.handlers.work_ledger import _worker_slot
    from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new
    from kiro_crew.dashboard.state import load_window_off_loop
    from kiro_crew.dashboard.work_dispatch_batch import _conductor_slot

    binding = await asyncio.to_thread(work_ledger.read_binding, session_ledger.ledger_key(slot.key))
    key = binding[0] if binding is not None else str(slot._created_by or "")
    # A channel conductor's tab has another name than the key its board is under.
    conductor = (_worker_slot(state, key) or _conductor_slot(state, key)) if key else None
    if conductor is None or conductor is slot:
        return None
    await load_window_off_loop(conductor)  # the row below is appended to its messages
    if state._slots.get(conductor.key) is not conductor:
        return None
    # Kept on the worker: a conductor of many workers would drop its oldest marks.
    marks = {
        mark: _session_notice_is_new(
            slot, GATEWAY_NOTICE_MCP_SIGN_IN_WORKER, conductor.key, server, mark
        )
        for mark in {card, ""}
    }
    if marks[card]:
        _tell(state, conductor, GATEWAY_NOTICE_MCP_SIGN_IN_WORKER, server, slot, "")
    return conductor


__all__ = ["MCP_SIGN_IN_ELSEWHERE_KIND", "card_drawn", "turn_admitted", "worker_needs"]
