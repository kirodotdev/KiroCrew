"""Refuse a new chat whose name holds a credential, which nothing could hide in its key."""

from __future__ import annotations

import asyncio
import contextlib
from itertools import chain, islice
from typing import Any
from urllib.parse import unquote

from aiohttp import web

from kiro_crew.edition_locks import runtime_fabric_on

CODE = "slot_name_holds_credential"
MESSAGE = (
    "This name looks like it holds a password or key. Use another, or open its chat from History."
)
REFUSED = (MESSAGE, CODE, 400)
#: A name over either bound is refused, so judging it stays short. A key keeps 249 characters
#: at most, and no page, app or gateway code makes a name that comes near this length.
MAX_NAME_CHARS, MAX_PARTS = 4096, 255


class ClearedName(str):
    """A name that may name a new chat: judged, a saved chat's, or the gateway's own code's."""

    reuse_only = False


class OpenChatName(ClearedName):
    """A name that holds a credential. It finds the chat that is there and never makes one."""

    reuse_only = True


def _changed(text: str) -> bool:
    """Whether the core or the installed rules change *text*, or fail on it."""
    from kiro_crew.platform.context import _redact_degrades, redact_via_context
    from kiro_crew.security import redact
    from kiro_crew.security.redaction_switch import always_scan

    before = _redact_degrades()
    try:
        with always_scan():  # a refusal does not follow the owner's display setting
            return redact(redact_via_context(text)) != text or _redact_degrades() != before
    except Exception:  # noqa: BLE001 -- rules that fail prove nothing about the name
        return True


def holds_credential(name: str, app: str = "") -> bool:
    """Whether a rule changes, or fails on, *name* or what follows a prefix that hides a label."""
    from kiro_crew.dashboard.state import _normalize_slot_key as fold

    if len(name) > MAX_NAME_CHARS:
        return True
    text = unquote(name).strip()
    seps = (at + 1 for at, char in enumerate(text) if char in ":-_")  # each can hide a label
    if len(ends := list(islice(seps, MAX_PARTS + 1))) > MAX_PARTS:
        return True
    forms = {name, text, text.removeprefix(f"{app}-"), fold(name), fold(name.strip()), fold(text)}
    parts = (text[end:] for end in ends)
    return any(map(_changed, chain(forms, parts)))


def makes_no_chat(name: str) -> bool:
    """The verdict *name* carries; one is made for a bare name, of a caller that did not ask."""
    verdict = getattr(name, "reuse_only", None)
    return holds_credential(name) if verdict is None else verdict


async def usable(
    state: Any, name: str, app: str = "", transcript: str = "", own: bool = False, key: str = ""
) -> Any:
    """The verdict on *name*, reuse only while its chat is open (the route decides who may use
    it, or with *own* only its app) or when it resumes from its own *transcript*, for an app
    *app*'s own; else ``None``. *key*: the chat's key, where the route folds *name* its own way.

    The chat such a name finds may be on its way back after a restart: the owner, and the app
    whose chat it is, wait for it. ``owed_tabs.ChatStillLoading`` says it was not in time, and
    ``owed_tabs.StoppedBeforeStart`` that it was stopped meanwhile."""
    from kiro_crew.dashboard import owed_tabs, tab_waits
    from kiro_crew.dashboard.slot_ownership import app_owns_slot_session, app_owns_transcript_meta
    from kiro_crew.dashboard.state import _normalize_slot_key as fold

    if isinstance(name, ClearedName):
        return name
    if runtime_fabric_on():
        from kiro_crew.turn_facts_fabric import here  # noqa: PLC0415 -- on only

    # A name as long as a chat's key gets is judged sooner than a worker thread would answer.
    if not await (here if runtime_fabric_on() and len(name) <= 64 else asyncio.to_thread)(
        holds_credential, name, app
    ):
        return ClearedName(name)
    key = key or fold(name)
    if app and not transcript:
        await tab_waits.until_free(state, key, app=app)
    elif not transcript and await state.session_still_loading(key):
        raise owed_tabs.ChatStillLoading  # answered here, before a route writes the name anywhere
    slot = state._slots.get(key)
    if slot is not None and not (own and app and not app_owns_slot_session(app, slot)):
        return OpenChatName(name)
    if transcript and fold(transcript) == key:
        with contextlib.suppress(OSError):  # a file that cannot be read proves nothing
            meta = await asyncio.to_thread(state.conversation_log.get_metadata, transcript)
            if meta and (not app or app_owns_transcript_meta(meta, app)):
                return OpenChatName(name)
    return None


def audited(op: str, app: str = "") -> str:
    """:data:`MESSAGE`, with the refusal's audit row, which does not hold the name."""
    from kiro_crew.sel import sel

    source = "app_isolation" if app else "dashboard"
    sel().log_api_access(caller=app, operation=op, outcome="denied", source=source, error=CODE)
    return MESSAGE


def refuse(op: str, app: str = "", openai: bool = False) -> Any:
    """A route's audited answer: 400, and for an app the 404 of a chat that is not there."""
    from kiro_crew.dashboard.slot_ownership import slot_not_found

    error: Any = audited(op, app)
    if openai:
        error = {"message": error, "type": "invalid_request_error", "code": CODE}
    if app:
        return slot_not_found()
    return web.json_response({"error": error, "code": CODE}, status=400)
