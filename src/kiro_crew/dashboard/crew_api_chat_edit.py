"""``PATCH /v1/crew/chats/{chat_id}``: change one thing about one of the user's chats.

The machine owner only: the route is not in ``APP_SERVED_ROUTES``, so the owner gate
refuses an app credential, and a Shared Crew teammate gets ``403 owner_only``. Which
chats: exactly the ids ``GET /v1/crew/chats`` lists to the owner now; any other, a closed
chat's included, is ``404 not_found``.

The body holds exactly one field, and each takes the dashboard's own path for it, so what
the dashboard refuses is refused here with its code:

* ``title``: ``chat_title.apply_manual_title``. Stricter than the rename box: a title past
  :data:`TITLE_MAX_CHARS` is refused where the box cuts it, and so is a control character.
* ``llm``: the language model, through ``switch_slot_model``; ``""`` follows the default.
  While a turn runs it is taken, and starts with the next turn. Not called ``model``, which
  means the agent on every ``/v1`` route.

The answer is the chat's ``ChatSummary`` with ``crew``: ``llm``, the language model the chat
is set to, and ``deferred``, whether that one still waits for a running turn to end. It is
read after the change and while no switch runs, so of two changes at once the answer to the
first can show the second, and never one that a switch then takes back.

The ``200`` comes only once the change is in the chat's own file, the one a restart reads.
A change that could not be saved there can stay in memory and be saved later, so the answer
is then ``503`` and a retry with the same body is safe.

``409 chat_read_only``, for every field and before anything is changed, is a chat that has no
file of its own name: one that shows a scheduled job's transcript, one opened to continue a
task's result, a saved run reopened from History. So is a chat with no file at all: some new
chats, one opened by the desktop agent for example, have none until their first message is
saved, and one that another gateway on the same folder deleted looks the same. So is a chat
that is permanently deleted while the request runs. This route never starts a chat's file
(:class:`~kiro_crew.transcript_witness.TranscriptWitness`), and a change that did not reach the
file is taken back from the live chat.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import unicodedata
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any, Final, NamedTuple

from aiohttp import web

from kiro_crew.dashboard import tab_waits
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_chat_names import CHAT_PATH
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.transcript_witness import TranscriptWitness

logger = logging.getLogger(__name__)

#: The audit operation, from the map the app-scope refusal reads.
OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[CHAT_PATH]
#: Room for the longest title with every character escaped, and no more than a small body.
BODY_MAX: Final = 16 * 1024
#: The length the dashboard's rename box cuts a title to (``api_chat_slot_rename``).
TITLE_MAX_CHARS: Final = 200
FIELDS: Final = frozenset({"title", "llm"})
#: Control characters, lone surrogates (no file can hold one) and line separators.
_NOT_IN_A_TITLE: Final = frozenset({"Cc", "Cs", "Zl", "Zp"})


def _bad(request: web.Request, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id_for(request))


def _not_found(request: web.Request) -> web.Response:
    return contract_error(404, "not_found", "no chat has that id", request_id_for(request))


def _unavailable(request: web.Request, message: str = "the chat is unavailable") -> web.Response:
    return contract_error(503, "instance_unavailable", message, request_id_for(request))


def _not_saved(request: web.Request) -> web.Response:
    return _unavailable(
        request,
        "the change is not confirmed as saved; the dashboard can already show it, and a"
        " retry with the same body is safe",
    )


def _read_only(request: web.Request, message: str) -> web.Response:
    return contract_error(409, "chat_read_only", message, request_id_for(request))


def _deleted(request: web.Request, still: Callable[[], bool]) -> web.Response:
    """The chat's file went while the request ran; the chat itself can be gone by now too."""
    return _read_only(request, "the chat was deleted") if still() else _not_found(request)


def _no_file(request: web.Request) -> web.Response:
    return _read_only(
        request,
        "this chat has no saved file of its own: it was never saved, or it was deleted. If it is new,"
        " send it a message first, then change it",
    )


def _refused(request: web.Request, response: web.Response) -> web.Response:
    """The dashboard path's refusal, under this contract's own code where it has one;
    ``owner_route`` writes the others in the contract shape."""
    from kiro_crew.dashboard.relay_archive import CRON_RUN_READ_ONLY_CODE, RELAY_ARCHIVE_CODE

    fields = json.loads(response.text or "{}")
    code = fields.get("code")
    if code in ("slot_not_found", "caller_not_permitted"):  # the second is _still_asked_for's
        return _not_found(request)
    if code in (CRON_RUN_READ_ONLY_CODE, RELAY_ARCHIVE_CODE):
        return _read_only(request, str(fields.get("error") or ""))
    return response


def _still_asked_for(state: Any, slot: Any, found: Mapping[str, Any], ctx: Any) -> bool:
    """Whether *slot* is still the chat the request named: open, listed to the owner, and
    on the transcript its id was made from. A scheduled job can link an open chat to its own
    transcript, and what is saved for *slot* then goes there."""
    from kiro_crew.dashboard.crew_api_chat_rows import listed

    if state._slots.get(slot.key) is not slot or slot.is_closing:
        return False
    row = state.serialize_slot(slot)
    return row.get("history_key") == found["history_key"] and listed(
        row, slot, ctx.is_owner(), shared=ctx.shared
    )


async def _not_kept(request: web.Request, state: Any, slot: Any) -> web.Response | None:
    """The refusal of any change to a chat whose own file cannot keep it, else ``None``.

    A chat linked to another transcript, a scheduled job's or a task's, is saved there, where
    that job or task writes too. A transcript History reopens without the session it belongs
    to shows one file and saves to another, and a chat deleted while open has none.
    """
    from kiro_crew.dashboard.chat_persistence import DeleteWitness, session_delete_witness
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.relay_archive import is_cron_run_read_only, relay_archive_refusal

    if slot_history_key(slot) != "dashboard:" + slot.key:
        return _read_only(
            request, "this chat continues another transcript; change it in the dashboard"
        )
    if is_cron_run_read_only(slot) and (refusal := relay_archive_refusal(slot)) is not None:
        return _refused(request, refusal)
    witness = await asyncio.to_thread(session_delete_witness, state, slot)
    if witness is DeleteWitness.UNVERIFIABLE:
        return _unavailable(request)
    if witness is DeleteWitness.DELETED:
        return _no_file(request)
    return None


async def _set_title(
    request: web.Request,
    state: Any,
    slot: Any,
    raw: str,
    still: Callable[[], bool],
    keeps: TranscriptWitness,
) -> web.Response | None:
    """Nothing here waits before the title is set, so the caller's check still holds."""
    from kiro_crew.dashboard import chat_title

    if any(unicodedata.category(char) in _NOT_IN_A_TITLE for char in raw):
        return _bad(request, "title must not hold a control character")
    title = raw.strip()
    if not 1 <= len(title) <= TITLE_MAX_CHARS:
        return _bad(request, f"title must be 1 to {TITLE_MAX_CHARS} characters")
    # As in the rename box, the same name is no rename: an automatic title stays automatic.
    if title != slot.title:
        saved = await chat_title.apply_manual_title(
            state,
            slot,
            title,
            route="crew_api",
            caller="dashboard",
            source="crew_api",
            keeps=keeps,
        )
        if not still():
            return _not_found(request)
    else:
        # Saved again: an earlier rename's save can have failed.
        saved = await chat_title._persist_title(state, slot, require_write=True, keeps=keeps)
    return None if saved else _not_saved(request)


def is_language_model_id(llm: str) -> bool:
    """Whether *llm* can name a language model at all. The per-turn routing entry is a setting
    of the picker, not a language model."""
    from kiro_crew.dashboard.chat_handlers import _is_jev_route_pick
    from kiro_crew.platform.context import redact_via_context
    from kiro_crew.security import refuses
    from kiro_crew.validation import MODEL_PICKER_HIDDEN_MODEL_ID_RE

    return not (
        _is_jev_route_pick(llm)
        or not MODEL_PICKER_HIDDEN_MODEL_ID_RE.fullmatch(llm)
        or refuses(llm, redact_via_context)
    )


def judged_on(llm: str, backend: str) -> tuple[str, str]:
    """*llm* as the engine *backend* names it, and why that engine would not run it or ``""``.
    The one judgment of a chat's language model, for a new chat and for a change of one."""
    from kiro_crew import model_registry
    from kiro_crew.agent_sdk.capabilities import MODEL_NAMESPACE_ACP, capabilities_for
    from kiro_crew.agent_sdk.provider_identity import is_claude_code
    from kiro_crew.dashboard.chat_handlers import _normalize_model
    from kiro_crew.dashboard.session_control_parts.model_switch import _unserved_model_reason

    if is_claude_code(capabilities_for(backend).provider_seam):
        return llm, ""  # takes names its list does not hold
    llm = _normalize_model(llm)
    takes_acp_ids = capabilities_for(backend).model_id_namespace == MODEL_NAMESPACE_ACP
    if takes_acp_ids and not model_registry.is_canonical_key(llm):
        # This engine does not take an alias: the next cold start would drop it and run the
        # default. A registry key stays as it is, for ``_model_rejected_reason`` to refuse.
        llm = model_registry.acp_id_correction(llm) or llm
    return llm, _unserved_model_reason(llm, backend)


async def _judged_llm(state: Any, slot: Any, llm: str) -> tuple[str, str, str]:
    """*llm* as the chat's engine names it, then the code and the reason it cannot run there,
    or two empty strings.

    The dashboard's own switch asks a running session. A chat with none would store any
    text, and its next turn would run the default instead.
    """
    from kiro_crew.agent_sdk.capabilities import SessionCapabilities
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable
    from kiro_crew.dashboard.chat_handlers import _configured_backend_for_slot
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    if not llm:
        return llm, "", ""
    if not is_language_model_id(llm):
        return llm, "invalid_request", "llm is not a language model id"
    running = getattr(
        state.sessions.get_provider(effective_session_key(slot)), "capabilities", None
    )
    runs_on = running.backend if isinstance(running, SessionCapabilities) else None
    try:
        backend = await _configured_backend_for_slot(slot)
    except CrewmateHarnessUnavailable as exc:
        return (llm, exc.code, str(exc)) if runs_on is None else (llm, "", "")
    # A change of the engine in Settings leaves a running session on its own: that session
    # judges the model, not the engine the chat's next session starts on.
    if runs_on is not None and runs_on != backend:
        return llm, "", ""
    llm, reason = judged_on(llm, backend)
    return llm, "model_unavailable" if reason else "", reason


async def _set_llm(
    request: web.Request,
    state: Any,
    slot: Any,
    llm: str,
    still: Callable[[], bool],
) -> web.Response | None:
    from kiro_crew.dashboard.chat_handlers import SlotAgentSwitchCaller, switch_slot_model

    llm, code, reason = await _judged_llm(state, slot, llm)
    if code:
        status = 400 if code in ("invalid_request", "model_unavailable") else 409
        return contract_error(status, code, reason, request_id_for(request))
    caller = SlotAgentSwitchCaller.for_request(request)._replace(still_permitted=still)
    response = await switch_slot_model(state, slot, slot.key, llm, caller)
    return None if response.status < 300 else _refused(request, response)


async def _take_llm_back(
    request: web.Request, state: Any, slot: Any, before: tuple[str, bool], pick: int
) -> None:
    """Undo a language model that did not reach the chat's file, on its session too. A later
    pick, one that moved ``_model_pick_gen`` past *pick*, stands."""
    from kiro_crew.dashboard.chat_handlers import SlotAgentSwitchCaller, switch_slot_model

    if state._slots.get(slot.key) is not slot or slot._model_pick_gen != pick:
        return
    caller = SlotAgentSwitchCaller.for_request(request)
    await switch_slot_model(state, slot, slot.key, before[0], caller)
    if slot._model_pick_gen in (pick, pick + 1):
        # Also when the switch refused: the chat is gone, so no session has to agree.
        slot.model, slot.jev_route = before
        state.push_slots_update()


@contextlib.asynccontextmanager
async def _no_switch_runs(slot: Any) -> AsyncIterator[None]:
    """Hold the locks a switch of the chat holds, in its order. A switch shows its agent or
    language model before it is settled, and takes it back when it is refused; that one must
    be neither saved nor answered."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.llm_helpers import slot_switch_session_lock

    async with slot._lock, slot_switch_session_lock(effective_session_key(slot)):
        yield


class _Shown(NamedTuple):
    """What a switch sets, read with :func:`_no_switch_runs` held."""

    agent: str
    crew: dict[str, Any]


def _shown(slot: Any) -> _Shown:
    from kiro_crew.platform.context import redact_via_context

    deferred = bool(slot._deferred_model_switch_key)
    return _Shown(str(slot.agent), {"llm": redact_via_context(slot.model), "deferred": deferred})


async def _llm_saved(state: Any, slot: Any, keeps: TranscriptWitness) -> bool:
    """Write the language model a switch set to the chat's file now. The switch leaves it to
    the next save of the chat, which nothing asks for. ``False`` when it is not on disk.
    Called with :func:`_no_switch_runs` held."""
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

    log = state.conversation_log
    if not log:
        return True
    fields: dict[str, Any] = {}

    def _current(_line: dict[str, Any]) -> bool:
        # Under the file's lock too: a close or a new link does not wait for the switch's locks.
        if state._slots.get(slot.key) is not slot or slot.is_closing:
            return False
        if slot_history_key(slot) != keeps.key:
            return False
        fields["model"] = slot.model
        return True

    write = functools.partial(
        keeps.update_metadata_if, log, keeps.key, fields, _current, require_write=True
    )
    try:
        saved = await drained_to_thread(write)
    except Exception as exc:
        logger.warning("Crew API chat edit not saved: %s", type(exc).__name__)
        saved = False
    if not saved and not keeps.gone:
        slot._dirty = True  # the dashboard's next pass still owes it
    return bool(saved)


async def _answer(
    request: web.Request, state: Any, slot: Any, ctx: Any, shown: _Shown
) -> web.Response:
    from kiro_crew.dashboard.crew_api_chats import _rows

    # The whole list: a chat's ``parent_id`` is null unless its parent is listed too.
    rows = await _rows(state, ctx, titles=True)
    wanted = request.match_info["chat_id"]
    row = next((row for row in rows if row["id"] == wanted), None)
    if row is None or state._slots.get(slot.key) is not slot:
        return _not_found(request)  # closed since
    # The list is read without the switch's locks, so its agent can be one that is taken back.
    model = shown.agent if shown.agent in ctx.models else None
    return web.json_response({**row, "model": model, "crew": shown.crew})


async def _edit(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.crew_api_chat_stream_route import _find
    from kiro_crew.dashboard.crew_api_conversations import audit
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    if (denied := await _host_owner_refusal(request, OPERATION)) is not None:
        return denied
    body, error = await read_bounded_json(request, max_bytes=BODY_MAX)
    if body is None:
        if error is not None and error.status != 400:
            return error
        return _bad(request, "the body must be a JSON object")
    if len(body) != 1 or not FIELDS.issuperset(body):
        return _bad(request, "the body must hold exactly one of title and llm")
    ((field, value),) = body.items()
    if not isinstance(value, str):
        return _bad(request, f"{field} must be a string")
    state = request.app.get("state")
    try:
        if state is None:
            raise RuntimeError("no dashboard state")
        chat = request.match_info["chat_id"]
        found, loading = await tab_waits.crew_api_find(request, lambda: _find(state, chat))
    except Exception as exc:
        logger.warning("Crew API chat edit read failed: %s", type(exc).__name__)
        return _unavailable(request)
    if loading is not None:
        return loading
    if found is None:
        await audit(request, OPERATION, "found=no")
        return _not_found(request)
    row, slot, ctx = found
    still = functools.partial(_still_asked_for, state, slot, row, ctx)
    # The field's name only: a title is the user's own text.
    await audit(request, OPERATION, f"found=yes field={field}")
    log = state.conversation_log
    keeps = TranscriptWitness(row["history_key"])
    if log:
        try:
            keeps = await asyncio.to_thread(TranscriptWitness.read, log, keeps.key)
        except Exception as exc:
            logger.warning("Crew API chat edit read failed: %s", type(exc).__name__)
            return _unavailable(request)
    refusal = await _not_kept(request, state, slot)
    # These waited: a chat closed, replaced or linked meanwhile is not the one found.
    if not still():
        return _not_found(request)
    if refusal is not None:
        return refusal
    if keeps.gone:
        return _no_file(request)
    before = (slot.model, slot.jev_route)
    if field == "llm":
        refusal = await _set_llm(request, state, slot, value, still)
    else:
        refusal = await _set_title(request, state, slot, value, still, keeps)
    if keeps.gone:
        return _deleted(request, still)
    if refusal is not None:
        return refusal
    pick = slot._model_pick_gen
    async with _no_switch_runs(slot):
        # Read with the write, so the answer names what is on disk.
        saved = field == "title" or await _llm_saved(state, slot, keeps)
        shown = _shown(slot)
    if keeps.gone:
        if field == "llm":
            await _take_llm_back(request, state, slot, before, pick)
        return _deleted(request, still)
    if not saved:
        return _not_saved(request)
    answer = await _answer(request, state, slot, ctx, shown)
    if log and await asyncio.to_thread(keeps.deleted, log):
        return _deleted(request, still)
    return answer


#: The machine owner only: no app credential reaches it.
api_chat_edit = owner_route(_edit, OPERATION)
