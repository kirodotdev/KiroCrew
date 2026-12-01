"""The resume an app-launched chat may start with, applied only by the create that makes it.

``ctx.chat_launch.prepare(key, resume=<id>)`` (``apps/chat_launch_sdk.py``) checks the
record a pooled turn of the app left (``app_turn_transcripts``) and answers its id; it
writes nothing. The page's create then carries that id (``resume``) next to
``app_launch``, and this module is what the create does with it:

- the gate (:func:`resume_refusal`, inside ``app_launch_refusal``) holds it to the same
  record: this app's own, of an agent the declaration names and the body asks for, with
  its transcript still on disk, for a persistent chat the app names as its launcher
  (``embed_app``); and the key must be new: no slot, no saved conversation, no session map
  entry, no live or starting session under it;
- the mint (:func:`resume_live_refusal`, inside ``live_slot_refusal``) asks the in-memory
  half again with no await before the slot is made, so the create never merges into a
  chat that exists;
- the record (:func:`record_launched_slot`, in place of the create's own
  ``ensure_slot_recorded``) writes the new chat's first line, naming the launching app,
  and only then seeds the chat's session with the recorded transcript
  (``SessionManager.seed_conversation``) and awaits it to disk. A seed that cannot be
  written is forgotten and the create answers its retryable 503, so the chat is not made.

So the mapping that resumes the transcript exists only under a key whose owner is
already the person's new chat: an app's own slot under that key is refused by
``ChatSlotSDK``, whose open requires the slot to be stamped with that app. A refusal is
the gate's uniform 403, with its reason in the security-event log under the app's name.
The slots list is not pushed until the create ends, so no client opens the chat before
its seed is saved; a send that names the new key directly during the record write is the
one path that could start a turn first.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.apps.app_turn_transcripts import TurnTranscript
    from kiro_crew.apps.chat_launch import ChatLaunch

logger = logging.getLogger(__name__)

#: The create body field naming the record ``ctx.chat_launch.prepare`` checked.
RESUME_FIELD = "resume"
#: Where the gate leaves the checked record for :func:`record_launched_slot`.
_REQUEST_KEY = "app_chat_launch_resume"


def session_key_for(key: str) -> str:
    """The session key of the person's chat *key*."""
    return f"dashboard:{key}"


def conversation_taken_reason(state: Any, key: str) -> str:
    """Why *key*'s session already holds a conversation or a turn, or ``""``. In memory."""
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return "sessions are not available"
    session_key = session_key_for(key)
    if sessions.resumable_hint(session_key):
        return "the key already maps a conversation"
    if session_key in sessions.session_keys():
        return "a session is live or starting under the key"
    return ""


def fresh_key_reason(state: Any, key: str) -> str:
    """Why *key* is not a new chat a resume may start, or ``""``. In memory, synchronous.

    Any slot under the key refuses, the person's own included: a resume never merges into
    a chat that exists.
    """
    if key in getattr(state, "_slots", {}):
        return "the key already holds a chat"
    return conversation_taken_reason(state, key)


async def resolve_resume(
    app: str, launch: ChatLaunch, resume: Any
) -> tuple[TurnTranscript | None, str, str]:
    """The record *resume* names for *app*, or ``(None, code, reason)`` when it may not seed.

    The codes are ``ctx.chat_launch``'s (``chat_launch_sdk``).
    """
    from kiro_crew.apps import app_turn_transcripts
    from kiro_crew.apps.chat_launch_sdk import AGENT_NOT_DECLARED, TRANSCRIPT_GONE
    from kiro_crew.session_map import session_files_resumable

    if not isinstance(resume, str) or not resume:
        return None, app_turn_transcripts.NOT_RECORDED, "the resume is not a record id"
    try:
        recorded = await asyncio.to_thread(app_turn_transcripts.lookup, app, resume)
    except app_turn_transcripts.OwnershipUnknown as exc:
        return None, exc.code, f"the resume is not a turn recorded for this app ({exc.code})"
    if recorded.agent not in launch.agents:
        return None, AGENT_NOT_DECLARED, "the recorded turn's agent is not declared"
    # The rule the map's own read applies before it hands an id out, off the loop.
    if not await asyncio.to_thread(session_files_resumable, recorded.sid, recorded.provider):
        return None, TRANSCRIPT_GONE, "the recorded transcript is no longer on disk"
    return recorded, "", ""


async def resume_refusal(
    request: web.Request, state: Any, body: dict[str, Any], app: str, launch: ChatLaunch, key: str
) -> str:
    """Why the create's ``resume`` may not start the chat *key*, or ``""`` once it may.

    On ``""`` the checked record is left on *request* for :func:`record_launched_slot`.
    """
    if body.get("embed_app") != app:
        return "a resumed chat must name its launching app"
    if body.get("memory_mode", "persistent") != "persistent":
        return "a resumed chat keeps its memory"
    taken = fresh_key_reason(state, key)
    if taken:
        return taken
    log = getattr(state, "conversation_log", None)
    if log is not None:
        from kiro_crew.dashboard.chat_utils_slots import _history_key_for

        if await asyncio.to_thread(log.has_log, _history_key_for(key)):
            return "the key already has a saved conversation"
    recorded, _code, reason = await resolve_resume(app, launch, body.get(RESUME_FIELD))
    if recorded is None:
        return reason
    if recorded.agent != body.get("agent"):
        return "the chat's agent is not the recorded turn's"
    request[_REQUEST_KEY] = (app, recorded, body[RESUME_FIELD])
    return ""


def resume_live_refusal(body: dict[str, Any], state: Any, key: str) -> str:
    """Why the mint may not make the resumed chat *key* now, or ``""``. Synchronous."""
    if RESUME_FIELD not in body:
        return ""
    return fresh_key_reason(state, key)


async def record_launched_slot(request: web.Request, state: Any, slot: Any, embed_app: str) -> bool:
    """Write the new chat's first record line, then seed its checked resume. True when saved.

    The line names *embed_app*, as the create always records a page's chat. A resume the
    gate checked then seeds the chat's session, which the new slot already owns, and is
    awaited to disk; one whose key took a conversation meanwhile is refused, and one that
    is not saved is forgotten. False sends the create to its retryable 503, which removes
    the new chat.
    """
    from kiro_crew.apps.chat_launch_sdk import OPERATION
    from kiro_crew.dashboard.handlers.sessions import _audit_app_allow, _audit_app_denial
    from kiro_crew.history_schema import EMBED_APP_META_KEY
    from kiro_crew.shared_crew.host_hooks import ensure_slot_recorded

    if not await ensure_slot_recorded(state, slot, extra={EMBED_APP_META_KEY: embed_app}):
        return False
    checked = request.get(_REQUEST_KEY)
    if checked is None:
        return True
    app, recorded, resume = checked
    key = str(slot.key)
    resource = f"session={key}"
    # The record write is the only await since the mint: a conversation that landed
    # under the key meanwhile is the chat's own, never replaced.
    taken = conversation_taken_reason(state, key)
    if taken:
        _audit_app_denial(app, OPERATION, resource, taken)
        return False
    sessions = state.sessions
    session_key = session_key_for(key)
    sessions.seed_conversation(
        session_key, recorded.sid, provider=recorded.provider, cwd=recorded.cwd
    )
    try:
        await sessions.aflush()
    except asyncio.CancelledError:
        sessions.forget_conversation(session_key)
        raise
    except Exception:  # noqa: BLE001 - an unsaved resume is forgotten, the chat not made
        sessions.forget_conversation(session_key)
        logger.warning("app %s: a launched chat's resume could not be saved", app)
        return False
    _audit_app_allow(app, OPERATION, f"{resource} resume={resume}")
    return True


__all__ = [
    "RESUME_FIELD",
    "conversation_taken_reason",
    "fresh_key_reason",
    "record_launched_slot",
    "resolve_resume",
    "resume_live_refusal",
    "resume_refusal",
    "session_key_for",
]
