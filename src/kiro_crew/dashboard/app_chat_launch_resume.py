"""The resume an app-launched chat may start with: one owned step of the create that makes it.

``ctx.chat_launch.prepare(key, resume=<id>)`` (``apps/chat_launch_sdk.py``) checks the
record a pooled turn of the app left (``app_turn_transcripts``) and answers its id; it
writes nothing. The page's create then carries that id (``resume``) next to ``app_launch``
and ``embed_app``, and this module is everything the create does with it. A create that
names no resume takes none of it.

- **The gate** (:func:`resume_refusal`, the last check of ``app_launch_refusal``) holds the
  resume to the same record: this app's own, of an agent the declaration names and the body
  asks for, with its transcript still on disk, for a persistent chat whose ``embed_app`` names
  the launching app; and the key must hold nothing: no slot, no saved transcript, no session
  map entry, no live or starting session. It leaves the checked record on the request.
- **The mint** (:func:`resume_live_refusal`, inside ``live_slot_refusal``) asks the in-memory
  half again with no await before the slot is made, so a resume never merges into a chat that
  exists. In the same step it raises the session allocator's per-key fence
  (``SessionManager.ending_key(key, refuse_sends=RESUME_IN_PROGRESS)``) and arms the rollback
  (below) on the create's exit stack, where it unwinds after the newborn's own retraction and
  then lifts the fence. Until then every claim of the key (a first message's, an eager or
  focus start) is held at ``get_or_create``'s door, and a person's send to the new chat is a
  409 before it reserves the slot (:func:`send_refusal`, asked by ``POST /api/chat``), so no
  send admits a turn the create would have to keep.
- **The record line** (:func:`record_launched_slot`) is the create's first line naming the
  launching app, as for every page's chat; for a resume it must be the line this create
  wrote, told by the newborn's own tab id.
- **The seed** (:func:`seed_launched_resume`), the last step of the create that can refuse
  it, after every point where the create can still retract the new chat and before the
  writes made only for a create that stands (the folder's un-hide and claim). It takes the
  record out of the app's records first (``app_turn_transcripts.claim``), so a record
  resumes one chat: once a chat has resumed a session, its transcript also holds that
  chat's own conversation. Then, with no await from the check that the key still holds
  only the newborn, the newborn's session is seeded with the record's id, provider and
  directory, and the seed is awaited to disk, under the fence the mint raised, so no claim
  of the key reads a seed that is not saved or that the create then withdraws. A seed that
  is not saved is withdrawn at once, and the create answers its retryable 503; a record
  taken for a seed that never happened is put back at once.
- **The rollback** (:func:`_roll_back`): a create that leaves without its newborn as the live
  slot under the key (any retraction after the record line, a refused or failed seed, an
  exception or a cancellation) withdraws what it did, newest first, despite cancellation:
  the seed, then a saved map without it, then the record line, deleted while the
  transcript is still that one line (``ConversationLog.delete_if_metadata_only``, tried
  again when the platform refused the unlink), and last the record, put back. The key's
  delete-in-flight mark is held throughout, so a create of the key meanwhile is refused
  retryably. A map that cannot be saved keeps the record line and the record taken, so the
  key stays refused rather than readable.

So a mapping that resumes a recorded turn exists only while the person's new chat and its
record line own the key, and ``ChatSlotSDK`` decides by the slot's ``_app`` stamp and the
saved line's owner, never by the key prefix, so an app whose own key space covers the key
(its name a hyphen prefix of it) is refused the chat. Every refusal is the gate's uniform
403 with its reason in the security-event log under the app's name; a saved seed writes one
allowed row. Nothing here names an app.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.session_line_delete import delete_own_metadata_line

if TYPE_CHECKING:
    from types import TracebackType

    from kiro_crew.apps.app_turn_transcripts import TurnTranscript
    from kiro_crew.apps.chat_launch import ChatLaunch

logger = logging.getLogger(__name__)

#: The create body field naming the record ``ctx.chat_launch.prepare`` checked.
RESUME_FIELD = "resume"
#: Where the gate leaves the checked resume for the rest of the create.
_REQUEST_KEY = "app_chat_launch_resume"
#: The code a person's send to the new chat is refused with while its create runs.
RESUME_IN_PROGRESS = "resume_in_progress"


@dataclass
class _Resume:
    """One create's checked resume, from the gate to the create's end."""

    app: str
    recorded: TurnTranscript
    record_id: str
    #: The newborn whose first record line this create writes; its rollback's subject.
    slot: Any = None
    #: The create took the record out (``app_turn_transcripts.claim``), so a withdrawn
    #: chat puts it back.
    claimed: bool = False
    #: The seed reached the session map, so its removal is saved before the line goes.
    seeded: bool = False
    #: The rollback is on the create's exit stack, so the fence the seed raises is lifted.
    armed: bool = False
    #: The allocator's fence on the key, raised at the mint and lifted at the create's exit.
    fence: Any = None


def session_key_for(key: str) -> str:
    """The session key of the person's chat *key*."""
    return f"dashboard:{key}"


def _audit(app: str, resource: str, reason: str = "") -> None:
    from kiro_crew.apps.chat_launch_sdk import OPERATION
    from kiro_crew.dashboard.handlers.sessions import _audit_app_allow, _audit_app_denial

    if reason:
        _audit_app_denial(app, OPERATION, resource, reason)
    else:
        _audit_app_allow(app, OPERATION, resource)


def sessions_reason(state: Any) -> str:
    """Why the session manager cannot seed a resume, or ``""``."""
    sessions = getattr(state, "sessions", None)
    if sessions is None or not callable(getattr(sessions, "ending_key", None)):
        return "sessions are not available"
    return ""


def conversation_taken_reason(state: Any, key: str) -> str:
    """Why *key*'s session already holds a conversation or a turn, or ``""``. In memory."""
    if reason := sessions_reason(state):
        return reason
    sessions = state.sessions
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


async def other_harness_reason(state: Any, key: str, recorded: TurnTranscript) -> str:
    """Why the new chat *key* could not load *recorded*'s session, or ``""``.

    The chat's first claim drops a session of another harness and starts empty
    (``detect_provider_switch``), so its two labels are compared before the record is taken.
    """
    from kiro_crew.agent_sdk.backends import backend_to_stored
    from kiro_crew.agent_sdk.drivers.acp import provider_label_for_backend
    from kiro_crew.agent_sdk.kas_tool_names import is_kas_provider_label
    from kiro_crew.apps.agent_launch import app_agent_turn_backend
    from kiro_crew.crewmate_harness import harness_label

    session_key = session_key_for(key)
    backend = await app_agent_turn_backend(state.sessions, session_key, new_chat=True) or ""
    if recorded.provider == provider_label_for_backend(backend):
        return ""
    if not is_kas_provider_label(recorded.provider):
        return "the recorded turn ran on a harness that new chats do not run on"
    kas, chosen = harness_label("kas"), harness_label(backend_to_stored(backend))
    return (
        f"the recorded turn ran on {kas} and new chats run on {chosen}: "
        f"to open it, pick {kas} in Settings > Agent Harness first"
    )


async def resume_refusal(
    request: web.Request, state: Any, body: dict[str, Any], app: str, launch: ChatLaunch, key: str
) -> str:
    """Why the create's ``resume`` may not start the chat *key*, or ``""`` once it may.

    On ``""`` the checked record is left on *request* for the rest of the create.
    """
    if body.get("embed_app") != app:
        return "a resumed chat must name its launching app"
    if body.get("memory_mode", "persistent") != "persistent":
        return "a resumed chat keeps its memory"
    if taken := fresh_key_reason(state, key):
        return taken
    log = getattr(state, "conversation_log", None)
    if log is None:
        return "the conversation log is not available"
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for

    if await asyncio.to_thread(log.has_log, _history_key_for(key)):
        return "the key already has a saved conversation"
    recorded, _code, reason = await resolve_resume(app, launch, body.get(RESUME_FIELD))
    if recorded is None:
        return reason
    if recorded.agent != body.get("agent"):
        return "the chat's agent is not the recorded turn's"
    if reason := await other_harness_reason(state, key, recorded):
        return reason
    request[_REQUEST_KEY] = _Resume(app=app, recorded=recorded, record_id=body[RESUME_FIELD])
    return ""


def resume_live_refusal(
    request: web.Request,
    body: dict[str, Any],
    state: Any,
    key: str,
    stack: contextlib.AsyncExitStack,
) -> str:
    """Why the mint may not make the resumed chat *key* now, or ``""``. Synchronous.

    On ``""`` the session allocator's fence on the key goes up, refusing a person's send
    (:data:`RESUME_IN_PROGRESS`) and holding every claim at ``get_or_create``'s door, and
    the resume's rollback is pushed on *stack*, the create's exit stack, before the mint
    registers the newborn's retraction: the rollback unwinds after it and then lifts the
    fence, so nothing reaches the new chat until the create stands or is withdrawn.
    """
    if RESUME_FIELD not in body:
        return ""
    pending = request.get(_REQUEST_KEY)
    if not isinstance(pending, _Resume):
        return "the resume was not checked"
    if taken := fresh_key_reason(state, key):
        return taken
    pending.fence = state.sessions.ending_key(session_key_for(key), refuse_sends=RESUME_IN_PROGRESS)
    pending.fence.__enter__()
    stack.push_async_exit(_rollback_on_exit(state, pending))
    pending.armed = True
    return ""


def send_refusal(state: Any, slot: Any) -> web.Response | None:
    """The 409 for a person's send to a chat whose resumed create is still running, else ``None``.

    Read off the allocator's fence the create holds from its mint to its end
    (:func:`resume_live_refusal`), with one SEL denial row. Synchronous.
    """
    sessions = getattr(state, "sessions", None)
    reader = getattr(sessions, "send_refusal", None)
    code = reader(session_key_for(str(slot.key))) if callable(reader) else ""
    if not isinstance(code, str) or code != RESUME_IN_PROGRESS:
        return None
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller="",
        operation="chat_send",
        outcome="denied",
        source="chat_launch_resume",
        resources=f"slot={slot.key}",
        error="the chat's resumed create is still running",
    )
    return web.json_response(
        {"error": "this chat is still being opened; try again", "code": RESUME_IN_PROGRESS},
        status=409,
    )


def _is_this_creates_line(meta: Any, slot: Any, app: str) -> bool:
    """Whether *meta* is the record line this create wrote for *slot*, naming *app*.

    Told by the newborn's own tab id (minted fresh for each slot), the launching app's
    stamp and no owning app, never by the key.
    """
    from kiro_crew.history_schema import EMBED_APP_META_KEY

    tab_id = getattr(slot, "_tab_id", "")
    return (
        isinstance(meta, dict)
        and bool(tab_id)
        and meta.get("tab_id") == tab_id
        and meta.get(EMBED_APP_META_KEY) == app
        and not meta.get("app")
    )


async def record_launched_slot(request: web.Request, state: Any, slot: Any, embed_app: str) -> bool:
    """Write the new chat's first record line, naming *embed_app*; True when it has one.

    A person's create on an app's page names that app (the app SDK's client adds it). Only
    a first line this create writes records it, ahead of the owner's selection record,
    which writes a line of its own; so uninstalling the app drops the resume pointer of a
    conversation its page began, a key already on disk stays the person's, and the record
    grants the app nothing. For a resumed launch the line must be the one this create wrote
    (:func:`_is_this_creates_line`), else the key took a saved conversation during the
    create and the resume is refused with a denial row. False sends the create to its
    retryable 503, which removes the new chat.
    """
    from kiro_crew.dashboard.chat_utils import drained_to_thread, slot_history_key
    from kiro_crew.history_schema import EMBED_APP_META_KEY
    from kiro_crew.members import note_session_backend_pick
    from kiro_crew.shared_crew.host_hooks import ensure_slot_recorded

    pending = request.get(_REQUEST_KEY)
    if isinstance(pending, _Resume):
        from kiro_crew.agent_sdk.backends import backend_to_stored
        from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label

        # From here a retraction withdraws the line, whether or not the write lands.
        pending.slot = slot
        # The chat's own harness, on its line too: a later change of the owner's selected
        # one would have its first claim drop the recorded session.
        slot.backend = backend_to_stored(backend_of_provider_label(pending.recorded.provider) or "")
        note_session_backend_pick(slot.key, slot.backend)
    if not await ensure_slot_recorded(state, slot, extra={EMBED_APP_META_KEY: embed_app}):
        return False
    try:
        meta, readable = await drained_to_thread(
            state.conversation_log.get_metadata_status, slot_history_key(slot)
        )
    except Exception:  # noqa: BLE001 - an unreadable line proves nothing
        meta, readable = {}, False
    if not isinstance(pending, _Resume):
        # The key keeps its saved chat's harness, never that of a deleted one.
        if readable:
            note_session_backend_pick(slot.key, str(meta.get("backend") or ""))
        return True
    if readable and _is_this_creates_line(meta, slot, pending.app):
        return True
    taken = "the key took a saved conversation during the create"
    _audit(pending.app, f"session={slot.key}", taken)
    return False


def _newborn_taken_reason(state: Any, slot: Any, pending: _Resume) -> str:
    """Why the newborn holds more than what this create made, or ``""``. In memory."""
    if pending.slot is not slot or state._slots.get(slot.key) is not slot:
        return "the new chat was replaced during the create"
    if getattr(slot, "_app", ""):
        return "the new chat is not the person's"
    if slot.running or slot.messages:
        return "a turn started on the new chat during the create"
    return conversation_taken_reason(state, slot.key)


def _claim(pending: _Resume) -> None:
    """Take *pending*'s record out of its app's records. Blocking."""
    from kiro_crew.apps import app_turn_transcripts

    pending.recorded = app_turn_transcripts.claim(pending.app, pending.record_id)
    pending.claimed = True


async def _put_back(pending: _Resume) -> None:
    """Put back the record the create took, once; a failure loses the resume, never grants one."""
    from kiro_crew.apps import app_turn_transcripts
    from kiro_crew.dashboard.chat_utils import drained_to_thread

    if not pending.claimed:
        return
    pending.claimed = False
    try:
        await drained_to_thread(
            app_turn_transcripts.restore, pending.app, pending.record_id, pending.recorded
        )
    except Exception:  # noqa: BLE001 - a lost record loses a resume, never grants one
        logger.warning("app %s: a withdrawn chat's resume was not put back", pending.app)


def _lift(pending: _Resume) -> None:
    """Lift the fence the seed raised, once."""
    fence, pending.fence = pending.fence, None
    if fence is not None:
        fence.__exit__(None, None, None)


def _unsaved() -> web.Response:
    return web.json_response(
        {"error": "Could not save the new session. Try again.", "code": "history_unavailable"},
        status=503,
    )


async def seed_launched_resume(request: web.Request, state: Any, slot: Any) -> web.Response | None:
    """Seed the newborn with the resume the gate checked, saved before any claim reads it.

    The record is taken out first (``app_turn_transcripts.claim``), so it resumes this chat
    alone. ``None`` when the create names no resume, or once the seed is on disk (one
    allowed row); else the response the create answers after retracting the newborn: the
    gate's 403 when the record is gone or the key holds anything but the newborn, the
    retryable 503 when the seed could not be saved. The check and the seed run with no
    await between them, under the fence the mint raised.
    """
    pending = request.get(_REQUEST_KEY)
    if not isinstance(pending, _Resume):
        return None
    from kiro_crew.apps import app_turn_transcripts
    from kiro_crew.dashboard.app_chat_launch import _refused

    key = str(slot.key)
    resource = f"session={key}"
    if not pending.armed or pending.fence is None:
        return _refused(pending.app, resource, "the resume's rollback was not armed")
    if taken := _newborn_taken_reason(state, slot, pending):
        return _refused(pending.app, resource, taken)
    from kiro_crew.dashboard.chat_utils import drained_to_thread

    # One chat per record: taken before the seed, put back by the rollback. Drained, so a
    # cancellation leaves the rollback knowing whether the record was taken.
    try:
        await drained_to_thread(_claim, pending)
    except app_turn_transcripts.OwnershipUnknown as exc:
        return _refused(pending.app, resource, f"the recorded turn is no longer there ({exc.code})")
    except Exception:  # noqa: BLE001 - an unclaimed record seeds nothing
        logger.warning("app %s: a launched chat's resume could not be taken", pending.app)
        _audit(pending.app, resource, "the recorded turn could not be taken")
        return _unsaved()
    # Asked again after the claim's await, with none from here to the seed.
    if taken := _newborn_taken_reason(state, slot, pending):
        await _put_back(pending)
        return _refused(pending.app, resource, taken)
    sessions = state.sessions
    session_key = session_key_for(key)
    recorded = pending.recorded
    # The fence raised at the mint holds every claim and send off the key until the
    # create's exit, so no turn reads the seed before the create stands or withdraws it.
    sessions.seed_conversation(
        session_key, recorded.sid, provider=recorded.provider, cwd=recorded.cwd
    )
    pending.seeded = True
    try:
        await sessions.aflush()
    except asyncio.CancelledError:
        sessions.forget_conversation_if_sid(session_key, recorded.sid)
        raise
    except Exception:  # noqa: BLE001 - an unsaved resume is withdrawn, the chat not made
        sessions.forget_conversation_if_sid(session_key, recorded.sid)
        logger.warning("app %s: a launched chat's resume could not be saved", pending.app)
        _audit(pending.app, resource, "the resume could not be saved")
        return _unsaved()
    _audit(pending.app, f"{resource} resume={pending.record_id}")
    return None


def _rollback_on_exit(state: Any, pending: _Resume) -> Any:
    """The create's exit callback: roll the resume back unless its newborn stands, then lift
    the seed's fence."""

    async def _exit(
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        slot = pending.slot
        try:
            if slot is not None and state._slots.get(slot.key) is not slot:
                from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

                await run_to_completion(_roll_back(state, pending, slot))
        finally:
            _lift(pending)
        return False

    return _exit


async def _roll_back(state: Any, pending: _Resume, slot: Any) -> None:
    """Withdraw a retracted newborn's seed and then its record line, so the key is free again."""
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for
    from kiro_crew.members import note_session_backend_pick

    note_session_backend_pick(slot.key, getattr(state._slots.get(slot.key), "backend", ""))
    log = getattr(state, "conversation_log", None)
    if log is None:
        return
    history_key = _history_key_for(str(slot.key))
    with log.delete_in_flight_window(history_key):
        if pending.seeded:
            sessions = state.sessions
            sessions.forget_conversation_if_sid(
                session_key_for(str(slot.key)), pending.recorded.sid
            )
            try:
                await sessions.aflush()
            except Exception:  # noqa: BLE001 - the line keeps the key refused, never readable
                logger.warning(
                    "app %s: a withdrawn resume could not be saved; its chat's record is kept",
                    pending.app,
                )
                return
        try:
            await asyncio.to_thread(
                delete_own_metadata_line,
                log,
                history_key,
                lambda meta: _is_this_creates_line(meta, slot, pending.app),
            )
        except Exception:  # noqa: BLE001 - a kept line refuses the key, it grants nothing
            logger.warning(
                "app %s: a withdrawn chat's record line could not be removed", pending.app
            )
        await _put_back(pending)


__all__ = [
    "RESUME_FIELD",
    "RESUME_IN_PROGRESS",
    "conversation_taken_reason",
    "fresh_key_reason",
    "other_harness_reason",
    "record_launched_slot",
    "resolve_resume",
    "resume_live_refusal",
    "resume_refusal",
    "seed_launched_resume",
    "send_refusal",
    "session_key_for",
    "sessions_reason",
]
