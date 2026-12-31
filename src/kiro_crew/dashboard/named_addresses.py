"""The local addresses the owner named in a chat, which the agent's browser may open there.

The owner writes or says "open localhost:5173", and that chat opens it, with nothing added in
Settings. What counts as naming is :func:`.url_gate.named_origins`'s; this module says who may
name: only the owner of this computer. A composer and the desktop panel send their own text beside
the message, as ``typed``, only while every part of it is the person's (``ownDraft.ts``). The
chat's send route reads it there alone, from the owner's own dashboard, and it counts once the
message is accepted for a turn of its own (:func:`note_when_accepted`). So nothing a page, a file,
an app, a teammate, a channel, a job or a model wrote names one. A chat keeps its newest
:data:`MOST` in memory; another chat, a sub-agent and a restarted gateway have none.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from kiro_crew.browser_harness import url_gate
from kiro_crew.dashboard.chat_utils_slots import (
    _history_key_for,
    effective_session_key,
    session_key_for,
)
from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane
from kiro_crew.sel import sel, sel_is_warm
from kiro_crew.shared_crew.send_race import ON_ACCEPTED_REQUEST_KEY

logger = logging.getLogger(__name__)

#: The most local addresses one chat keeps.
MOST = 32
#: A longer text names none: it is a paste, not a request. The page does not send one
#: (``sendTurn.ts``).
MOST_CHARS = 10_000


def note_when_accepted(request: web.Request, slot: Any, typed: Any) -> None:
    """Keep the local addresses that *typed* names for the chat *slot*, once this send is accepted:
    a refused one, a retry of an old one and words into a running turn name nothing. The caller has
    found that the owner's own dashboard sent it, and that it is no card's and no launch's text. A
    pane on another machine that relays the owner's send names none."""
    if request.get("is_dashboard_user") is not True or not isinstance(typed, str):
        return
    if len(typed) > MOST_CHARS or relayed_by_pane(request):
        return
    named = url_gate.named_origins(typed)
    if named:
        caller = str(request.get("user") or request.remote or "")
        request[ON_ACCEPTED_REQUEST_KEY] = lambda: _note(slot, named, caller)


def _note(slot: Any, named: tuple[str, ...], caller: str) -> None:
    # With the session that hears it: a chat can be bound to another one later.
    session = effective_session_key(slot)
    now = tuple((session, origin) for origin in named)
    before = slot._named_origins
    slot._named_origins = after = (*(one for one in before if one not in now), *now)[-MOST:]
    added = {origin for _, origin in {*after} - {*before}}
    dropped = {origin for _, origin in {*before} - {*after}}

    def write() -> None:
        try:
            sel().log_api_access(
                caller=caller,
                operation="browser_address_named",
                outcome="allowed",
                source="browser",
                resources=slot.key,
                metadata={"added": sorted(added), "dropped": sorted(dropped)},
            )
        except Exception:  # noqa: BLE001 - auditing never fails the send
            logger.debug("named address audit failed", exc_info=True)

    if not added and not dropped:
        return
    if sel_is_warm():
        write()  # only enqueues
    else:
        asyncio.get_running_loop().run_in_executor(None, write)


def _keys_of(session_key: str) -> set[str]:
    """What *session_key* is known by: as it is, or a chat's bare name."""
    return {session_key, _history_key_for(session_key)}


def _chats_of(state: Any, session_key: str) -> list[Any]:
    """The open chats whose turns run in exactly the session *session_key*. Most often one; a
    result tab can share its chat's session."""
    slots = getattr(state, "_slots", None)
    return [
        slot
        for name, slot in (slots.items() if isinstance(slots, dict) else ())
        if session_key_for(name, getattr(slot, "linked_session_key", "") or "")
        in _keys_of(session_key)
    ]


def chat_origins(own: tuple[str, ...], state: Any, session_key: str) -> tuple[str, ...]:
    """What the browser's address gate has to know for *session_key*'s chat beside the setting:
    *own*, the origins this gateway is served on, and the ones the owner named there
    (:class:`.url_gate.Named`). An app's chat has none of the second."""
    named = (
        origin
        for slot in _chats_of(state, session_key)
        if not _is_an_apps(slot)
        for session, origin in getattr(slot, "_named_origins", ())
        if session in _keys_of(session_key)
    )
    return (*own, *map(url_gate.Named, named))


def _is_an_apps(slot: Any) -> bool:
    return bool(getattr(slot, "_app", ""))


def how_to_open(
    url: str, own: tuple[str, ...], state: Any, session_key: str, port: "int | None"
) -> str:
    """What the refusal of *url* adds when naming it in *session_key*'s chat would open it, or
    ``""``."""
    chats = _chats_of(state, session_key)
    if any(map(_is_an_apps, chats)) or not url_gate.may_be_named(url, port):
        return ""
    # As the person would write it, with none of the path.
    parts = urlsplit(url.strip())
    named = map(url_gate.Named, url_gate.named_origins(f"{parts.scheme}://{parts.netloc}"))
    if not url_gate.url_allowed(url, frozenset(), port, (*own, *named)):
        return ""
    if not chats:
        return ". Report it to the chat you work for: its user can name it there"
    return (
        ". Only the owner of this computer can have it opened. If they want it, end your turn "
        "with the question: ask them to write it in this chat with its port, such as "
        "localhost:5173. What they write while your turn runs does not count, nor what a "
        "teammate writes"
    )


__all__ = ["MOST", "chat_origins", "how_to_open", "note_when_accepted"]
