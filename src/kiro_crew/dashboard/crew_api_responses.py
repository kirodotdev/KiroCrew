"""``POST /v1/responses``: run one turn for the machine owner, or for an app with a Bot
of its grant, answered as JSON or a stream.

The Crew API's Responses subset (``docs/request-for-change/rfc-crew-api.md``, section
3.3). Each request runs on a session of its own, through the engine entry every turn
uses (``_run_chat``). It is answered with one ``Response`` object once the turn ends,
or, with ``stream: true``, as the stream events of ``crew_api_response_stream`` that
end on that same object.

What this route serves:

* The machine owner, and an app credential of local authorization that holds
  ``responses:write`` and ``bots:chat``, with a Bot of its grant as ``model``
  (``crew_api_grant_turn``). A Bot outside the grant is ``404 model_not_found``, as
  a name nobody has. The app's turn runs on a session that belongs to its grant
  (``crew_api_app_turn``): every tool call waits for the owner's answer, the Bot's
  memory is used as the grant's memory setting says, and the turn's conversation is
  the grant's own, which no other Crew API caller reads; the owner's dashboard
  still shows the session. A Shared Crew teammate, an installed
  app's token and an internal caller get ``403 owner_only``.
* A turn in a conversation (``crew_api_conversations``). ``conversation`` names one;
  ``previous_response_id`` names the one that turn ran in; with neither, the turn
  starts a new one. The session is still the request's own: a turn in a conversation
  that holds earlier turns is given them as context ahead of its input
  (:func:`_continued`), read from their records. So it is given what those records
  keep: the turns that completed and were kept, their texts as redacted for the
  record, and no ``instructions`` of an earlier turn. Earlier turns and the new input
  together fit one prompt, or the turn is ``413 payload_too_large``. A conversation
  runs one turn at a time: a second one is ``409 response_in_progress``.
* An ``input_file`` part that names a text file the caller uploaded
  (``crew_api_file_records``): the agent reads its text as context ahead of the
  conversation, the part holds its ``[file: <file_id>]`` line, and the record keeps that
  line alone, never the file's name or text
  (:func:`_content_text`).
* ``background``, tools and the other phase 2 fields answer
  ``422 capability_unavailable``: the endpoint exists and this Kiro Crew cannot do
  them yet.
* A turn charged to its caller. Fair admission (``shared_crew.turn_gate``) judges the
  turn inside ``_run_chat``, as for every turn. A turn it refuses never reaches the
  engine and is answered ``200`` with ``status: failed`` and the capacity message.

A turn that ended is kept as a record (``crew_api_response_records``) for the
retention period, and ``crew_api_response_reads`` reads it back. A request with an
``Idempotency-Key`` runs its turn once per key (``crew_api_idempotency``): a retry gets
the kept turn again, as JSON or as its stream.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

from aiohttp import web

from kiro_crew.agent_sdk import TURN_STOP_REASON_CANCELLED
from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCEL_UNACKED
from kiro_crew.context_assembly.markers import _apply_marker_spans, _marker_spans
from kiro_crew.dashboard import crew_api_chat_conversations as work_chats
from kiro_crew.dashboard import crew_api_grant_turn
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY
from kiro_crew.dashboard.chat_handlers import (
    _retract_failed_newborn,
    slot_is_live,
    stop_slot_turn,
    write_sse_or_abort,
)
from kiro_crew.dashboard.chat_regenerate import PERSON_REQUEST_META_KEY
from kiro_crew.dashboard.chat_runner import _run_chat
from kiro_crew.dashboard.chat_utils import (
    CARRIED_USER_SEGMENT_META_KEY,
    TEXT_INJECTED_META_KEY,
    TURN_END_WIRE_CLS,
    _sync_dashboard_slots,
)
from kiro_crew.dashboard.crew_api_app_turn import GRANT_SLOT_PREFIX, session_memory_mode
from kiro_crew.dashboard.crew_api_approvals import (
    ApprovalIndex,
    gateway_approval_index,
    record_raised,
)
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_conversations import (
    CHAT_FIELD,
    CONVERSATIONS_KEY,
    OWNER,
    Caller,
    ConversationStore,
    busy_is_callers,
    metadata_refusal,
)
from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    contract_error,
    request_id_for,
)
from kiro_crew.dashboard.crew_api_event_records import (
    APPROVAL_DECIDED,
    APPROVAL_REQUESTED,
    MESSAGE_CREATED,
    TURN_COMPLETED,
    TURN_STARTED,
    EventLog,
)
from kiro_crew.dashboard.crew_api_file_records import STORE_KEY as FILES_STORE_KEY
from kiro_crew.dashboard.crew_api_file_records import FileStore
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_grant_turn import GrantTurn
from kiro_crew.dashboard.crew_api_models import usable_models_off_loop
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_reads import replay_turn
from kiro_crew.dashboard.crew_api_response_records import (
    MAX_REQUEST_BYTES,
    NAMESPACE,
    STORE_KEY,
    RecordNotDurable,
    ResponseStore,
    belongs_to,
    is_conversation_id,
    is_response_id,
    request_bytes,
    turn_task,
)
from kiro_crew.dashboard.crew_api_response_stream import Events, encode
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.kiro_readiness import (
    KAS_TURN_REFUSED_CODE,
    reject_if_kiro_unverified,
    rerun_signs_in_via_kiro_cli,
    turn_gate_target,
)
from kiro_crew.dashboard.openai_compat import (
    _FENCE_NEUTRALIZED,
    _MAX_MESSAGES,
    _MAX_PROMPT_BYTES,
    _flatten_messages,
    _neutralize_structural_markers,
    _redact,
    _scrub_caller_fences,
    _TurnOutcome,
)
from kiro_crew.dashboard.slot_buffers import (
    drain_stale_pending,
    flush_restored_hold,
    stream_frames,
    stream_reader,
    stream_wait,
)
from kiro_crew.dashboard.state import (
    MAX_LIVE_SLOTS,
    DashboardState,
    append_and_surface,
    is_stop_event_row,
    parse_cls_meta,
    row_mid,
)
from kiro_crew.dashboard.turn_dispatch import (
    TurnTimeoutError,
    native_cancel_ack_timeout_secs,
    spawn_guarded_turn,
)
from kiro_crew.prompt_segments import (
    SOURCE_INJECTED,
    SegmentedPrompt,
    segments_of,
    sole_user_segment,
)
from kiro_crew.sel import sel
from kiro_crew.shared_crew.admission_gate import actor_budget
from kiro_crew.shared_crew.turn_gate import initiated_by

logger = logging.getLogger(__name__)

ROUTE_KEY: Final = ("POST", "/v1/responses")
OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[ROUTE_KEY[1]]

#: The longest the reader sleeps before it looks again for a caller that left. The
#: Crew API's own keepalive interval for a stream (15 seconds).
WAKE_SECS: float = 15.0

#: The state ``turn_stop`` settles a Stop card on when the press stopped nothing.
_STOP_DECLINED: Final = "stop_declined_compacting"

# How the engine ended the turn, as the slot's ``_last_stop_reason`` says it.
_ENDED_CANCELLED: Final = "cancelled"  # the engine reported ``cancelled``
_ENDED_SILENT: Final = "silent"  # no last word, or ``error: cancel unacked``
_ENDED_ITSELF: Final = "itself"  # any other reason: ``end_turn``, a refusal, a stall
# The Stop card in the turn's rows.
_CARD_NONE: Final = "none"
_CARD_DECLINED: Final = "declined"  # the press stopped nothing
_CARD_PRESSED: Final = "pressed"  # any other state; a late press reads the same

#: Whether the answer is ``cancelled``: the turn's ending crossed with its Stop card.
#: A silent ending is what a turn that absorbed the cancel leaves, so the card
#: decides there and nowhere else.
_STOPPED: Final = {
    (_ENDED_CANCELLED, _CARD_NONE): True,
    (_ENDED_CANCELLED, _CARD_DECLINED): True,
    (_ENDED_CANCELLED, _CARD_PRESSED): True,
    (_ENDED_SILENT, _CARD_NONE): False,
    (_ENDED_SILENT, _CARD_DECLINED): False,
    (_ENDED_SILENT, _CARD_PRESSED): True,
    (_ENDED_ITSELF, _CARD_NONE): False,
    (_ENDED_ITSELF, _CARD_DECLINED): False,
    (_ENDED_ITSELF, _CARD_PRESSED): False,
}

_ROLES: Final = {
    "user": "user",
    "assistant": "assistant",
    "system": "system",
    "developer": "system",
}
#: Fields this route acts on. Any other field is accepted, not acted on and listed in
#: the answer; ``reasoning`` is one of those unless it asks for a summary (a 422).
_READ_FIELDS: Final = frozenset(
    {
        "model",
        "input",
        "instructions",
        "stream",
        "background",
        "metadata",
        "tools",
        "tool_choice",
        "store",
        "text",
        "conversation",
        "previous_response_id",
        "prompt",
    }
)
_INPUT_ITEMS_NOT_SERVED: Final = frozenset({"function_call_output", "mcp_approval_response"})
_CONTENT_PARTS_NOT_SERVED: Final = frozenset({"input_image"})
_TOOLS_NOT_SERVED: Final = frozenset({"function", "mcp"})


class Refusal(Exception):
    """A request this route does not serve, as the contract error it is answered with."""

    def __init__(
        self, status: int, code: str, message: str, extra: dict[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


class CallerGone(Refusal):
    """The caller's connection was lost while its turn ran, and the turn was stopped."""


def _invalid(message: str) -> Refusal:
    return Refusal(400, "invalid_request", message)


def _not_served(what: str) -> Refusal:
    return Refusal(422, "capability_unavailable", f"{what} is not available on this Kiro Crew yet")


#: What an ``input_file`` part names: the file's name and its UTF-8 text. Raises the
#: :class:`Refusal` a file id is answered with. ``None`` serves no ``input_file``.
FileReader = Callable[[str], tuple[str, str]]

# The file block's own fence, kept out of the file's name and text so neither can end
# its block early. Matched on the raw text, then on the markers module's normalized
# view, as ``openai_compat._scrub_caller_fences`` matches its fences.
_FILE_FENCE_RE: Final = re.compile(r"(?<!-)[-]{3,}\s*FILE\b", re.IGNORECASE)


def _scrub_file_fences(text: str) -> str:
    text = _FILE_FENCE_RE.sub(_FENCE_NEUTRALIZED, text)
    spans = _marker_spans(text, (_FILE_FENCE_RE,), drop_controls=True)
    return _apply_marker_spans(text, spans, _FENCE_NEUTRALIZED)


@dataclass(frozen=True)
class ParsedRequest:
    """A request this route serves: who runs it, the prompt, and what the answer echoes."""

    model: str
    prompt: str
    metadata: dict[str, str] = field(default_factory=dict)
    ignored: list[str] = field(default_factory=list)
    stream: bool = False
    #: The input items, each its role and its text: an ``input_file`` part is its
    #: ``[file: <file_id>]`` line. ``instructions`` is not one.
    items: tuple[tuple[str, str], ...] = ()
    #: File texts as injected context ahead of the conversation, in request order.
    files: str = ""
    instructions: str = ""
    #: The request's ``conversation`` and ``previous_response_id``, as sent: neither
    #: is known to name anything yet.
    conversation: str | None = None
    previous_response_id: str | None = None


def _flag(body: dict[str, Any], name: str) -> bool:
    value = body.get(name)
    if value is None or value is False:
        return False
    if value is not True:
        raise _invalid(f"{name} must be a boolean")
    return True


def _switch(body: dict[str, Any], name: str) -> None:
    if _flag(body, name):
        raise _not_served(f"{name}: true")


def _content_text(
    content: object, files: FileReader | None, role: str, read: list[int], blocks: list[str]
) -> str:
    """The text a message gives the agent and its record keeps.

    An ``input_file`` part is its ``[file: <file_id>]`` line: a gateway-made id, so
    no path or markup. The file's name and text go into *blocks* as injected
    context, never a user segment. Only a user message takes one. *read* holds the
    bytes of file text read so far for the whole request: past the input limit of
    one turn the request is ``413`` at once, so no request holds more than one
    file's text over that limit.
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise _invalid("a message's content must be a string or a list of parts")
    texts: list[str] = []
    for part in content:
        kind = part.get("type") if isinstance(part, dict) else None
        if isinstance(kind, str) and kind in _CONTENT_PARTS_NOT_SERVED:
            raise _not_served(f"an {kind} part")
        if kind == "input_file":
            if files is None:
                raise _not_served("an input_file part")
            file_id = part.get("file_id")
            if set(part) != {"type", "file_id"} or not isinstance(file_id, str):
                raise _invalid("an input_file part takes a file_id string only")
            if role != "user":
                raise _invalid("only a user message takes an input_file part")
            filename, text = files(file_id)
            read[0] += len(text.encode("utf-8"))
            if read[0] > _MAX_PROMPT_BYTES:
                raise Refusal(413, "payload_too_large", "the input is too large")
            name, body = _scrub_file_fences(filename), _scrub_file_fences(text)
            block = f"--- FILE {file_id}: {name} BEGIN ---\n{body}\n--- FILE {file_id} END ---\n"
            blocks.append(_scrub_caller_fences(_neutralize_structural_markers(block)))
            texts.append(f"[file: {file_id}]")
            continue
        if kind != "input_text" or not isinstance(part.get("text"), str):
            raise _invalid("a content part must be input_text with a text string")
        texts.append(part["text"])
    return "\n".join(texts)


def _messages(given: object, files: FileReader | None, blocks: list[str]) -> list[dict[str, str]]:
    """The input's messages: each one's role for the prompt, the role it was sent
    with (``sent_role``) and its text (``content``)."""
    if isinstance(given, str):
        return [{"role": "user", "sent_role": "user", "content": given}]
    if not isinstance(given, list) or not given:
        raise _invalid("input must be a non-empty string or a non-empty list of items")
    if len(given) > _MAX_MESSAGES:
        raise _invalid(f"input holds too many items (at most {_MAX_MESSAGES})")
    messages: list[dict[str, str]] = []
    read = [0]
    for item in given:
        if not isinstance(item, dict):
            raise _invalid("each input item must be an object")
        kind, sender = item.get("type", "message"), item.get("role")
        if isinstance(kind, str) and kind in _INPUT_ITEMS_NOT_SERVED:
            raise _not_served(f"a {kind} item")
        role = _ROLES.get(sender) if isinstance(sender, str) else None
        if kind != "message" or role is None:
            raise _invalid(
                "an input item must be a message from user, assistant, developer or system"
            )
        sender = str(sender)  # one of _ROLES' keys: checked above
        text = _content_text(item.get("content"), files, sender, read, blocks)
        messages.append({"role": role, "sent_role": sender, "content": text})
    return messages


def _metadata(given: object) -> dict[str, str]:
    if given is None:
        return {}
    refusal = metadata_refusal(given)
    if refusal is not None or not isinstance(given, dict):
        raise _invalid(refusal or "metadata must be an object")
    return dict(given)


def _tools(body: dict[str, Any]) -> None:
    tools = body.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            raise _invalid("tools must be a list")
        for tool in tools:
            kind = tool.get("type") if isinstance(tool, dict) else None
            if not isinstance(kind, str):
                raise _invalid("each tool must be an object with a type")
            if kind not in _TOOLS_NOT_SERVED:
                raise Refusal(400, "unsupported_tool_type", f"tool type {kind!r} is not supported")
            raise _not_served("tools in the request")
    choice = body.get("tool_choice")
    if choice == "none":
        raise _not_served("tool_choice: none")
    if choice not in (None, "auto"):
        raise _invalid("tool_choice must be auto or none")


def _output_format(body: dict[str, Any]) -> None:
    text = body.get("text")
    if text is None:
        return
    output_format = text.get("format") if isinstance(text, dict) else "invalid"
    kind = output_format.get("type") if isinstance(output_format, dict) else output_format
    if kind == "json_schema":
        raise _not_served("text.format: json_schema")
    if kind not in (None, "text"):
        raise _invalid("text.format.type must be text")


def _with_files(files: str, prompt: str) -> str:
    """Keep uploaded text out of user segments, including a plain-string prompt."""
    if not files:
        return prompt
    return SegmentedPrompt([(SOURCE_INJECTED, files + "\n"), *segments_of(prompt)])


def parse_request(body: object, files: FileReader | None = None) -> ParsedRequest:
    """*body* as a request this route serves, or the :class:`Refusal` it is answered with.

    *files* reads the caller's own files for ``input_file`` parts; it may block, so a
    caller that passes one runs this off the event loop.
    """
    if not isinstance(body, dict):
        raise _invalid("the body must be a JSON object")
    model = body.get("model")
    if not isinstance(model, str) or not model:
        raise _invalid("model must be a non-empty string")
    if body.get("store") is False or body.get("prompt") is not None:
        name = "prompt" if body.get("prompt") is not None else "store: false"
        raise Refusal(400, "unsupported_parameter", f"{name} is not supported")
    if body.get("store") is not None and body.get("store") is not True:
        raise _invalid("store must be true")
    for name in ("conversation", "previous_response_id"):
        if body.get(name) is not None and not isinstance(body[name], str):
            raise _invalid(f"{name} must be a string")
    stream = _flag(body, "stream")
    _switch(body, "background")
    _tools(body)
    _output_format(body)
    reasoning = body.get("reasoning")
    if isinstance(reasoning, dict) and reasoning.get("summary") is not None:
        raise _not_served("reasoning.summary")
    instructions = body.get("instructions")
    if instructions is not None and not isinstance(instructions, str):
        raise _invalid("instructions must be a string")
    blocks: list[str] = []
    messages = _messages(body.get("input"), files, blocks)
    items = tuple((message["sent_role"], message["content"]) for message in messages)
    if instructions:
        # Context ahead of the conversation: it never replaces the agent's own prompt.
        messages.insert(0, {"role": "system", "content": instructions})
    prompt = _flatten_messages([{"role": m["role"], "content": m["content"]} for m in messages])
    if not prompt:
        raise _invalid("input must hold a user message with text")
    file_context = "".join(blocks)
    prompt = _with_files(file_context, prompt)
    try:
        size = len(prompt.encode("utf-8"))
    except UnicodeEncodeError:
        # JSON can escape half of a surrogate pair; no text holds one.
        raise _invalid("input must be valid Unicode text") from None
    if size > _MAX_PROMPT_BYTES:
        raise Refusal(413, "payload_too_large", "the input is too large")
    return ParsedRequest(
        model=model,
        prompt=prompt,
        metadata=_metadata(body.get("metadata")),
        ignored=sorted(name for name in body if name not in _READ_FIELDS),
        stream=stream,
        items=items,
        files=file_context,
        instructions=instructions or "",
        conversation=body.get("conversation"),
        previous_response_id=body.get("previous_response_id"),
    )


def _input_items(parsed: ParsedRequest) -> list[dict[str, Any]]:
    """The turn's input as the items ``GET .../input_items`` lists, each text redacted."""
    return [
        {
            "type": "message",
            "id": "msg_" + uuid.uuid4().hex,
            "role": role,
            "status": "completed",
            "content": [{"type": "input_text", "text": _redact(text)}],
        }
        for role, text in parsed.items
    ]


@dataclass(frozen=True)
class _Answering:
    """One response being answered: what every ``Response`` object of it repeats."""

    response_id: str
    created_at: int
    parsed: ParsedRequest
    #: The conversation the turn runs in; ``None`` when none could be recorded for it.
    conversation: str | None = None
    item_id: str = field(default_factory=lambda: "msg_" + uuid.uuid4().hex)

    def response(
        self,
        status: str,
        text: str = "",
        *,
        error: str | None = None,
        incomplete: str | None = None,
    ) -> dict[str, Any]:
        """The ``Response`` object: the JSON answer, and what a stream's events carry."""
        output: list[dict[str, Any]] = []
        if text:
            output.append(
                {
                    "type": "message",
                    "id": self.item_id,
                    "role": "assistant",
                    "status": "completed" if status == "completed" else "incomplete",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                }
            )
        response = {
            "id": self.response_id,
            "object": "response",
            "created_at": self.created_at,
            "status": status,
            "model": self.parsed.model,
            "output": output,
            "error": None if error is None else {"code": "server_error", "message": error},
            "incomplete_details": None if incomplete is None else {"reason": incomplete},
            "metadata": self.parsed.metadata,
            # Token counts are not known at this layer: null, never a made-up zero.
            "usage": None,
            "crew": {"ignored_parameters": self.parsed.ignored},
        }
        if self.conversation is not None:
            response["conversation"] = {"id": self.conversation}
        return response


def _client_gone(request: web.Request) -> bool:
    """Whether the caller's connection is lost. Nothing cancels a handler for it."""
    return request.transport is None


async def _settled(task: "asyncio.Task[Any]") -> BaseException | None:
    """How *task* ended: its exception, a ``CancelledError`` when it was cancelled,
    ``None`` for a clean end or a task still running when the wait ran out.

    The ``done`` row is written inside the turn, so the task ends just after it. The
    wait is bounded by the engine's own cancel-acknowledgement budget.
    """
    await asyncio.wait({task}, timeout=native_cancel_ack_timeout_secs())
    if not task.done():
        return None
    if task.cancelled():
        return asyncio.CancelledError()
    return task.exception()


def _stop_took_effect(slot: Any) -> bool:
    """Stop evidence for a private request or wake session, which has no successor."""
    return _stop_evidence(slot._last_stop_reason, slot.messages)


def _stop_evidence(reason: str, rows: list[dict[str, Any]]) -> bool:
    """Whether a Stop cut this turn short, by the turn's own account.

    The whole rule is :data:`_STOPPED`: the captured ending, crossed with the
    Stop card in the supplied turn rows.
    """
    if reason == TURN_STOP_REASON_CANCELLED:
        ending = _ENDED_CANCELLED
    elif reason in ("", STOP_REASON_CANCEL_UNACKED):
        ending = _ENDED_SILENT
    else:
        ending = _ENDED_ITSELF
    card = _CARD_NONE
    for row in rows:
        if is_stop_event_row(row):
            state = (parse_cls_meta(row.get("cls") or "") or {}).get("state")
            if state != _STOP_DECLINED:
                card = _CARD_PRESSED
                break
            card = _CARD_DECLINED
    return _STOPPED[ending, card]


async def _answer(
    request: web.Request,
    state: DashboardState,
    slot: Any,
    task: "asyncio.Task[Any] | None",
    answering: _Answering,
    said: "Callable[[str | None], Awaitable[None]] | None" = None,
    turn_stream: "_TurnStream | None" = None,
    epoch: int | None = None,
    turn: int | None = None,
) -> dict[str, Any]:
    """Read the turn's rows until it ends, and build the ``Response`` it is answered with.

    *epoch* and *turn* are set for a turn in a chat an app opened, a session the owner
    types in too (``crew_api_chat_conversations``): the turn reads only its own epoch's
    frames (``slot_buffers.stream_frames``), so an owner's send that starts a new
    epoch never feeds this answer, and it ends at its own turn's boundary row. It
    follows only the tasks that run *turn* (``turn_task``), its own recoveries, never
    a later turn in the session.

    *said* is how a stream follows the turn: it is awaited with each piece of reply
    text as it is read, and with ``None`` when a wait ended with nothing new.
    *turn_stream* is the turn's conversation stream, which is told of each tool
    prompt as its row is read.
    """
    if task is None:  # Stop landed while the chat was reserved, before dispatch.
        return answering.response("cancelled")
    collected: list[str] = []
    stop_rows: list[dict[str, Any]] = []
    stop_reason = ""
    outcome = _TurnOutcome()
    ended = False
    while not ended:
        # Recovery hands the cycle to a new task. Keep its ending, not the
        # predecessor's; the terminal done row clears slot.task before settling.
        task = turn_task(slot, turn) or task
        # Read before the drain: a turn that ended meanwhile has written its last row.
        finished = task.done()
        asked: set[tuple[str, str]] = set()
        rows = slot.drain() if epoch is None else stream_frames(slot, epoch)
        for row in rows:
            if epoch is not None and row.get("cls") == TURN_END_WIRE_CLS:
                # This turn is over: what follows is a turn the session queued after
                # it (in a chat an app opened, the owner's), never a recovery of it.
                stop_reason = row.get("content") or ""
                ended = True
                break
            if epoch is not None and is_stop_event_row(row):
                stop_rows.append(row)
            outcome.observe(row)
            if row.get("cls") == "done":
                ended = True
                break
            # Capture the exact request before any await can replace it in this slot.
            if row.get("role") == "permission":
                request_id = (parse_cls_meta(row.get("cls") or "") or {}).get("approval_id")
                instance = row_mid(row)
                if isinstance(request_id, str) and instance is not None:
                    asked.add((request_id, instance))
            if row.get("role") == "chunk" or (row.get("role") == "assistant" and not collected):
                collected.append(row.get("content") or "")
                if said is not None:
                    await said(collected[-1])
        if ended or finished:
            break
        if asked and turn_stream is not None:
            await turn_stream.approvals_raised(state, slot.key, asked)
        if _client_gone(request):
            if turn is None or turn_task(slot, turn) is not None:
                # Only while this turn holds the session: a later one is not the caller's.
                await stop_slot_turn(state, slot, source="crew_api", escalate=False)
            await _settled(task)
            raise CallerGone(500, "internal_error", "the caller closed the connection")
        # A new row or the turn's end, whichever comes first: a turn that dies
        # without a row sets no event.
        row_written = asyncio.ensure_future(
            slot.event.wait() if epoch is None else stream_wait(slot, epoch)
        )
        try:
            woke, _ = await asyncio.wait(
                {row_written, task}, timeout=WAKE_SECS, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            row_written.cancel()
        if not woke and said is not None:
            await said(None)
    stopped = _stop_evidence(stop_reason, stop_rows) if epoch is not None else False
    failure = await _settled(task)
    text = _redact("".join(collected))
    if isinstance(failure, TurnTimeoutError):
        return answering.response("incomplete", text, incomplete="turn_time_limit")
    cancelled = isinstance(failure, asyncio.CancelledError)
    if failure is not None and not cancelled:
        # It raised: the same answer whether or not a Stop was pressed meanwhile.
        logger.warning("Crew API turn %s failed: %s", answering.response_id, type(failure).__name__)
        raise Refusal(500, "internal_error", "the turn could not be run")
    # The owner can stop this session from another client: the turn absorbs the
    # cancel and still ends its cycle.
    if epoch is None:
        stopped = _stop_took_effect(slot)
    if cancelled or stopped:
        return answering.response("cancelled", text)
    if not ended:
        # It ended without the row that closes a turn's cycle.
        logger.warning("Crew API turn %s failed: no end", answering.response_id)
        raise Refusal(500, "internal_error", "the turn could not be run")
    if outcome.reason is not None:
        return answering.response("failed", error=outcome.reason)
    return answering.response("completed", text)


async def _stream(
    request: web.Request,
    state: DashboardState,
    slot: Any,
    task: "asyncio.Task[Any] | None",
    answering: _Answering,
    keep: "Callable[[dict[str, Any], dict[str, Any] | None], Awaitable[None]]",
    turn_stream: "_TurnStream | None",
    epoch: int | None = None,
    turn: int | None = None,
) -> web.StreamResponse:
    """Answer the turn as Responses stream events, and *keep* how it ended.

    The events end on the ``Response`` the JSON answer would be. The headers leave
    before the turn ends, so a turn that cannot be answered is an ``error`` event.
    """
    resp = web.StreamResponse()
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    # The owner gate adds these after the handler returns, when a stream's headers have left.
    resp.headers[REQUEST_ID_HEADER] = request_id_for(request)
    resp.headers[VERSION_HEADER] = CREW_API_VERSION
    events = Events(answering.item_id)

    async def _write(batch: list[dict[str, Any]]) -> None:
        for event in batch:
            await write_sse_or_abort(request, resp, encode(event))

    async def _said(text: str | None) -> None:
        if text is None:
            await write_sse_or_abort(request, resp, b": keepalive\n\n")
        else:
            await _write(events.text(text))

    kept = False
    answered = False
    try:
        await resp.prepare(request)
        await _write(events.start(answering.response("in_progress")))
        try:
            final = await _answer(
                request, state, slot, task, answering, _said, turn_stream, epoch, turn
            )
            answered = True
        except CallerGone:
            # Stopped for a reader that left: the ending the write path below keeps.
            raise ConnectionResetError from None
        except Refusal as refusal:
            batch = events.error(refusal.message)
            final = answering.response("failed", error=refusal.message)
            closed_on_error = True
        else:
            batch = events.end(final)
            final = batch[-1]["response"]
            closed_on_error = False
        # Kept before the last events leave: a reader that saw the turn end finds it.
        kept = True
        await keep(
            final,
            {
                "deltas": list(events.deltas),
                "item_id": answering.item_id,
                "error": closed_on_error,
            },
        )
        await _write(batch)
    except ConnectionResetError:
        # The reader is gone: nobody is left to read this turn. A recovery may have
        # handed it to a new task meanwhile. In a chat's session the turn that holds
        # it may be the owner's, and once the answer is read this turn has ended.
        own = turn_task(slot, turn) if task is not None else None
        task = own or task
        if (
            task is not None
            and not task.done()
            and (turn is None or (not answered and own is task))
        ):
            await stop_slot_turn(state, slot, source="crew_api", escalate=False)
            await _settled(task)
        if not kept:
            # The reader holds the id. The stream it was sent has no end, so the
            # record keeps nothing of it and a later stream is made from this Response.
            await keep(answering.response("cancelled", events.text_sent), None)
    return resp


async def _engine_refusal(request: web.Request, state: DashboardState, slot: Any) -> Refusal | None:
    """Why the engine cannot take this turn, or ``None``. Asked as the frozen route asks."""
    if not await rerun_signs_in_via_kiro_cli(state.sessions, slot, reuses_live=True):
        return None
    harness_turn, turn_session = turn_gate_target(state, slot.key)
    blocked = await reject_if_kiro_unverified(
        request, harness_turn=harness_turn, session_key=turn_session, rewrites_history=False
    )
    if blocked is None:
        return None
    message = "Kiro CLI setup or sign-in is required before a turn can run."
    try:
        gate = json.loads(blocked.text or "{}")
    except ValueError:
        gate = {}
    if not isinstance(gate, dict):
        gate = {}
    if gate.get("code") == KAS_TURN_REFUSED_CODE and isinstance(gate.get("error"), str):
        message = gate["error"]
    return Refusal(503, "instance_unavailable", message)


async def _audit(
    request: web.Request, response_id: str, slot_key: str, model: str, grant: GrantTurn | None
) -> None:
    """The row that says a turn was let in: who asked, the turn, its session and its
    ``model``; for a grant's turn also the grant, its app and the Bot's member id.
    Never the request's text."""
    caller = str(request.get("user") or "unknown")
    resources = f"response={response_id} slot={slot_key} model={model}"
    if grant is not None:
        # The app's client_id is in the credential's own row (``crew_api_auth``).
        resources += f" grant={grant.grant_id} member={grant.member_id}"

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=OPERATION,
            outcome="allowed",
            source="crew_api",
            resources=resources,
        )

    try:
        # Off the loop: the audit log can open its files on the first call.
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s %s", OPERATION, response_id)


async def _record(
    store: ResponseStore,
    response: dict[str, Any],
    items: list[dict[str, Any]],
    stream: dict[str, Any] | None,
    caller: Caller,
) -> bool:
    """Keep the turn that ended as *response*, so it can be read back; whether a
    read finds it.

    *stream* is what a stream's events are made from again
    (``crew_api_response_stream.rebuilt``), ``None`` for a turn answered as JSON.
    """
    record = {
        "id": response["id"],
        "created_at": response["created_at"],
        "response": response,
        "input": items,
        "stream": stream,
        # kept_turn uses this owner to decide which caller may read the turn.
        "created_by_grant": caller.grant,
        "namespace": NAMESPACE,
    }
    try:
        await asyncio.to_thread(store.save, record)
    except RecordNotDurable as exc:
        logger.warning(
            "Crew API response %s was recorded, and it is not confirmed that the record "
            "survives a power loss: %s",
            response["id"],
            type(exc.__cause__ or exc).__name__,
        )
    except Exception as exc:  # the record must never change the turn's answer
        logger.warning(
            "Crew API response %s was not recorded: %s", response["id"], type(exc).__name__
        )
        return False
    return True


# ── the conversation a turn runs in ─────────────────────────────────────────


def _no_conversation() -> Refusal:
    # One answer for an id that never existed, one of another shape and one whose
    # time is up.
    return Refusal(404, "not_found", "no such conversation, or it is no longer kept")


def _records_unreadable() -> Refusal:
    return Refusal(503, "instance_unavailable", "the records cannot be read right now")


async def _conversation_of(
    store: ResponseStore, conversations: ConversationStore, response_id: str, caller: Caller
) -> str:
    """The conversation the turn *response_id* of *caller* ran in, or the :class:`Refusal`.

    A kept turn is one its conversation lists: a record the conversation does not
    list cannot be named, as it cannot be read back.
    """
    missing = Refusal(404, "not_found", "no such response, or it is no longer kept")
    if not is_response_id(response_id):
        raise missing
    # Read before the disk is, as a read of the turn does (``crew_api_response_reads``).
    running = store.live.get(response_id)
    if running is not None and not belongs_to(running, caller.grant):
        # Another caller's running turn reads as absent, as its record does.
        running = None
    try:
        kept = await asyncio.to_thread(conversations.kept_turn, store, response_id, caller)
    except OSError:
        raise _records_unreadable() from None
    found = kept if kept is not None else running
    if found is None:
        raise missing
    conversation = found["response"].get("conversation")
    if conversation is None:
        # Kept by a build that knew no conversations.
        raise _invalid("the response previous_response_id names ran in no conversation")
    return str(conversation["id"])


async def _named_conversation(
    parsed: ParsedRequest, store: ResponseStore, conversations: ConversationStore, caller: Caller
) -> str | None:
    """The id of the conversation the request asks to continue; ``None`` when it
    names none. The id has this gateway's shape and is not known to exist yet."""
    named = parsed.conversation
    if named is not None and not is_conversation_id(named):
        raise _no_conversation()
    if parsed.previous_response_id is None:
        return named
    via = await _conversation_of(store, conversations, parsed.previous_response_id, caller)
    if named is not None and named != via:
        raise _invalid("conversation and previous_response_id name different conversations")
    return via


def _replies_after_the_next_question(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """*messages*, in the order that makes ``_flatten_messages`` list them as they ran.

    That function writes an assistant message into the context as it reads it, and a
    user message only once it reads the next user message. Handed the messages as
    they ran, it lists each reply ahead of the question it answers. So each reply is
    handed over after the user message that follows it, and the context comes out
    question first, reply second.

    shortcut: tied to that one behaviour of ``_flatten_messages``; the conversation
    tests pin the order the prompt comes out in, so a change there shows as a red
    test and this function goes.
    """
    arranged: list[dict[str, str]] = []
    replies: list[dict[str, str]] = []
    question_held = False
    for message in messages:
        if message["role"] == "assistant" and question_held:
            replies.append(message)
            continue
        arranged.append(message)
        if message["role"] == "user":
            arranged.extend(replies)
            replies.clear()
            question_held = True
    return arranged + replies


def _continued(
    parsed: ParsedRequest,
    conversation_id: str,
    conversations: ConversationStore,
    store: ResponseStore,
    caller: Caller,
) -> tuple[str, dict[str, Any] | None]:
    """The prompt of a turn that continues *conversation_id*: its earlier turns as
    context, then the request's own input; and the conversation's chat, ``None`` when
    it is not one. Blocks: it reads the records.

    A chat's turns run in its own session, which holds what came before: the prompt
    is the request's own input (``crew_api_chat_conversations``). Which Bot a chat
    runs is the live session's alone, checked in ``_run``: the record's ``model`` is
    not compared, so an owner's Bot switch after an app turn is followed.

    Only the turns the conversation's own record lists are read, and each one's
    record must name this conversation, so no turn of another conversation is ever
    given. A turn's record is kept as long as its conversation, so a listed turn
    whose record is gone is a damaged or removed file: the turn is refused, never
    run with part of what came before.
    """
    record = conversations.load(conversation_id, caller)
    if record is None:
        raise _no_conversation()
    chat = record.get(CHAT_FIELD)
    if chat is None:
        record = conversations.turn_started(conversation_id, caller, keep_turns=store.keep_with)
        if record is None:
            raise _no_conversation()
    messages: list[dict[str, str]] = []
    if parsed.instructions:
        messages.append({"role": "system", "content": parsed.instructions})
    for response_id in [] if chat is not None else record["turns"]:
        kept = store.load(response_id)
        if kept is None:
            raise Refusal(
                404,
                "not_found",
                "a turn of this conversation is no longer kept, so it cannot be continued",
            )
        if kept["response"].get("conversation") != {"id": conversation_id}:
            logger.warning(
                "Crew API conversation %s lists response %s, which ran in another",
                conversation_id,
                response_id,
            )
            raise Refusal(500, "internal_error", "the conversation's turns cannot be read")
        if kept["response"]["status"] != "completed":
            continue
        for item in kept["input"]:
            messages.append({"role": _ROLES[item["role"]], "content": item["content"][0]["text"]})
        for item in kept["response"]["output"]:
            messages.append({"role": "assistant", "content": item["content"][0]["text"]})
    messages.extend({"role": _ROLES[role], "content": text} for role, text in parsed.items)
    prompt = _with_files(
        parsed.files, _flatten_messages(_replies_after_the_next_question(messages))
    )
    if len(prompt.encode("utf-8")) > _MAX_PROMPT_BYTES:
        raise Refusal(
            413,
            "payload_too_large",
            "the conversation's turns and this input are too large together; "
            "start a new conversation",
        )
    return prompt, chat


def _turn_ended_events(
    events: EventLog, conversation_id: str, response_id: str, item_ids: list[str], result: str
) -> None:
    """Write what the conversation's stream holds of a turn that ended: one
    ``message.created`` for each of its items the history now lists, then
    ``turn.completed``. Blocks; never raises."""
    for item_id in item_ids:
        events.append(conversation_id, MESSAGE_CREATED, response_id, item_id=item_id)
    events.append(conversation_id, TURN_COMPLETED, response_id, result=result)


class _TurnStream:
    """What one turn writes to its conversation's event stream. Event-loop only.

    Each write is handed to a thread once the write before it has finished, and it
    is handed whether or not the handler that asked for it is cancelled meanwhile.
    Await what a method returns through ``asyncio.shield``. So a turn that was
    announced always gets its end, and never ahead of its start.
    """

    def __init__(self, events: EventLog, conversation_id: str, response_id: str) -> None:
        self._events = events
        self._conversation_id = conversation_id
        self._response_id = response_id
        self._last: asyncio.Future[None] | None = None
        self.ended = False
        #: The ``apr_`` ids of the approvals this turn announced.
        self._announced: set[str] = set()

    def _then(self, write: Callable[[], None]) -> asyncio.Future[None]:
        loop = asyncio.get_running_loop()
        before = self._last
        if before is None or before.done():
            job: asyncio.Future[None] = loop.run_in_executor(None, write)
        else:
            job = loop.create_future()

            def _finished(_written: asyncio.Future[None]) -> None:
                if not job.done():
                    job.set_result(None)

            def _handed(_before: asyncio.Future[None]) -> None:
                loop.run_in_executor(None, write).add_done_callback(_finished)

            before.add_done_callback(_handed)
        self._last = job
        return job

    def _append(self, kind: str, **data: Any) -> asyncio.Future[None]:
        return self._then(
            functools.partial(
                self._events.append, self._conversation_id, kind, self._response_id, **data
            )
        )

    def started(self) -> asyncio.Future[None]:
        return self._append(TURN_STARTED)

    async def approvals_raised(
        self, state: Any, slot_key: str, asked: set[tuple[str, str]]
    ) -> None:
        """Announce each approval named by this turn's permission frames that it has not
        announced: ``approval.requested`` once its record is written, then
        ``approval.decided`` once its ending is written too.

        Records that cannot be read or written announce nothing and leave the stream
        broken, as an event that cannot be written does. Never changes the turn.
        """
        try:
            raised = await record_raised(state, slot_key)
        except Exception as exc:
            logger.warning(
                "Crew API turn %s announced no approval: its record was not written (%s)",
                self._response_id,
                type(exc).__name__,
            )
            lost = functools.partial(self._events.lost, self._conversation_id)
            await asyncio.shield(self._then(lost))
            return
        for record, future in raised:
            if (record["request_id"], record["instance"]) not in asked:
                continue
            if record["id"] in self._announced:
                continue
            self._announced.add(record["id"])
            await asyncio.shield(self._append(APPROVAL_REQUESTED, approval_id=record["id"]))
            # Runs after the record's own watcher and after a route's answer, both of
            # which write the ending into *record*.
            index = gateway_approval_index(state)
            future.add_done_callback(functools.partial(self._decided, index, record))

    def _decided(
        self, index: ApprovalIndex, record: dict[str, Any], _future: Any, asked: bool = True
    ) -> None:
        """Write how the approval *record* names ended, once *index* has stored that
        ending. A done callback of its request.

        Its place in the stream is taken now, so the turn's end still comes after it.
        Nothing is written for one still pending, which the gateway's stop cut and
        the next process reads as ended by the restart, nor after the turn's end.
        *asked* is false for an approval whose ``approval.requested`` is not in the
        stream yet: it is then written first.
        """
        if record["state"] == "pending" or self.ended:
            return
        data = {"approval_id": record["id"], "state": record["state"]}
        if record["expired_reason"] is not None:
            data["expired_reason"] = record["expired_reason"]
        self._last = asyncio.get_running_loop().create_task(
            self._decided_once_stored(index, self._last, data, asked)
        )

    def ended_by_cancel(self, index: ApprovalIndex, record: dict[str, Any]) -> None:
        """Announce the approval *record* names, which the cancel route has just ended.

        Called in the step that refused its request, so no prompt the cancel ends is
        missing from the stream. One the turn had announced is ended by its own done
        callback; one it had not gets ``approval.requested`` and ``approval.decided``
        here, in that order.
        """
        if record["id"] not in self._announced:
            self._announced.add(record["id"])
            self._decided(index, record, None, asked=False)

    def _approval_events(self, data: dict[str, Any], asked: bool) -> None:
        """Write ``approval.decided`` with *data*, after the approval's
        ``approval.requested`` when it was not *asked* yet. Blocks; never raises."""
        if not asked:
            self._events.append(
                self._conversation_id,
                APPROVAL_REQUESTED,
                self._response_id,
                approval_id=data["approval_id"],
            )
        self._events.append(self._conversation_id, APPROVAL_DECIDED, self._response_id, **data)

    async def _decided_once_stored(
        self,
        index: ApprovalIndex,
        before: asyncio.Future[None] | None,
        data: dict[str, Any],
        asked: bool,
    ) -> None:
        """Write ``approval.decided`` with *data* after the write *before*, once *index*
        stored the ending. An ending that cannot be stored is not announced: the stream
        is marked broken in its place."""
        write: Callable[[], None] = functools.partial(self._approval_events, data, asked)
        try:
            await index.store()
        except Exception as exc:
            logger.warning(
                "Crew API approval %s ended; its ending was not stored, so it was not "
                "announced (%s)",
                data["approval_id"],
                type(exc).__name__,
            )
            write = functools.partial(self._events.lost, self._conversation_id)
        if before is not None and not before.done():
            await asyncio.wait((before,))
        try:
            await asyncio.get_running_loop().run_in_executor(None, write)
        except RuntimeError as exc:
            # The gateway is stopping and takes no more writes; the stream's open
            # marker stays, so the next process takes the stream as broken.
            logger.warning(
                "Crew API approval %s ended; its end was not written to the event stream: %s",
                data["approval_id"],
                type(exc).__name__,
            )

    def ended_with(self, item_ids: list[str], result: str) -> asyncio.Future[None]:
        """The turn ended as *result*, and the history now lists *item_ids* of it."""
        self.ended = True
        return self._then(
            functools.partial(
                _turn_ended_events,
                self._events,
                self._conversation_id,
                self._response_id,
                item_ids,
                result,
            )
        )


async def _note_turn(
    conversations: ConversationStore,
    store: ResponseStore,
    conversation_id: str,
    response: dict[str, Any],
    kept: bool,
    caller: Caller,
    *,
    dispatched: bool,
) -> bool:
    """Tell the conversation its turn ended, and keep its turns as long as it is
    kept; whether the conversation's record now holds the turn.

    Never changes the turn's answer.
    """

    def note() -> bool:
        # The conversation is kept from now, and so is every turn it lists: the
        # turns' records first, so none of them goes before the conversation does.
        record = conversations.turn_ended(
            conversation_id,
            caller,
            model=response["model"] if dispatched else None,
            kept=response["id"] if kept else None,
            keep_turns=store.keep_with,
        )
        return record is not None

    try:
        noted = await asyncio.to_thread(note)
    except Exception as exc:
        noted = False
        logger.warning(
            "Crew API conversation %s could not be updated: %s",
            conversation_id,
            type(exc).__name__,
        )
    if not noted:
        logger.warning(
            "Crew API response %s is not listed in its conversation %s",
            response["id"],
            conversation_id,
        )
    return noted


async def _unkeep(store: ResponseStore, response_id: str) -> None:
    """Remove the record of a turn its conversation could not list.

    It is a turn that was not kept, as one whose reply is too large is. A record
    that cannot be removed stays on disk until its time is up and reads as absent
    all the same: its conversation does not list it
    (``ConversationStore.kept_turn``).
    """
    try:
        await asyncio.to_thread(store.discard, response_id)
    except Exception as exc:
        logger.warning(
            "Crew API response %s is not listed in its conversation and its record "
            "could not be removed: %s",
            response_id,
            type(exc).__name__,
        )
    else:
        logger.warning(
            "Crew API response %s was not recorded: its conversation could not list it",
            response_id,
        )


def _file_reader(request: web.Request) -> FileReader | None:
    """Reads the caller's own uploads (``POST /v1/files``) for ``input_file`` parts.

    The caller is the verified app credential's grant, or the machine owner. A file
    another caller uploaded reads as one that does not exist: ``404 not_found``. So
    does an expired or deleted one. A file whose bytes cannot be read right now, or
    are not the UTF-8 text the upload checked, is ``503 instance_unavailable``. A
    file that is not text (an image) is ``422``: no turn takes an image yet.
    """
    files = request.app.get(FILES_STORE_KEY)
    if not isinstance(files, FileStore):
        return None
    credential = request.get(CREDENTIAL_KEY)
    grant = None if credential is None else str(credential.grant_id)

    def read(file_id: str) -> tuple[str, str]:
        try:
            found = files.content(file_id, grant)
        except OSError:
            raise Refusal(503, "instance_unavailable", "the files are unavailable") from None
        if found is None:
            raise Refusal(404, "not_found", "no such file")
        record, data = found
        if not str(record["mime_type"]).startswith(("text/", "application/json")):
            raise _not_served("a file that is not text in an input_file part")
        try:
            return str(record["filename"]), data.decode("utf-8")
        except UnicodeDecodeError:
            raise Refusal(503, "instance_unavailable", "the files are unavailable") from None

    return read


async def _respond(request: web.Request) -> web.StreamResponse:
    try:
        body = await request.json()
    except ValueError:
        raise _invalid("the body must be JSON") from None
    # Off the loop: an input_file part reads a file from disk.
    parsed = await asyncio.to_thread(parse_request, body, _file_reader(request))
    credential = request.get(CREDENTIAL_KEY)
    grant: GrantTurn | None = None
    # Judged for every turn: no turn is allowed by what an earlier one was.
    if credential is not None:
        try:
            # Off the loop: it reads the Bot roster and the grant record.
            grant = await asyncio.to_thread(crew_api_grant_turn.admit, credential, parsed.model)
        except crew_api_grant_turn.TurnRefused as refused:
            raise Refusal(refused.status, refused.code, refused.message) from None
    elif parsed.model not in {row["id"] for row in await usable_models_off_loop()}:
        raise Refusal(404, "model_not_found", "no agent or Bot has that name")
    # After the checks above, so they answer a retry as they answer any request. An
    # app's keys are its grant's (``crew_api_idempotency._caller``).
    return await idempotency.run_once(
        request,
        body,
        lambda: _respond_parsed(request, parsed, grant),
        result=idempotency.TURN,
        replay=replay_turn,
    )


async def _respond_parsed(
    request: web.Request, parsed: ParsedRequest, grant: GrantTurn | None
) -> web.StreamResponse:
    caller = OWNER if grant is None else Caller(grant.grant_id)
    store: ResponseStore = request.app[STORE_KEY]
    conversations: ConversationStore = request.app[CONVERSATIONS_KEY]
    # What the record will keep of the request. A request too large to keep is run
    # and answered all the same; its texts are then not redacted for a record. Off
    # the loop: redacting a megabyte takes long enough to hold every session up.
    items: list[dict[str, Any]] | None = None
    sent = [text for _role, text in parsed.items]
    if request_bytes(sent, parsed.ignored) <= MAX_REQUEST_BYTES:
        items = await asyncio.to_thread(_input_items, parsed)
    if grant is not None and items is None:
        # A turn that is not kept is not among the running turns a revoked grant's
        # are stopped from (``crew_api_response_cancel``), so a grant runs none.
        raise Refusal(413, "payload_too_large", "the input is too large")
    conversation_id = await _named_conversation(parsed, store, conversations, caller)
    if conversation_id is None:
        # A new conversation: ``_run`` makes it once the turn is let in.
        return await _run(request, parsed, parsed.prompt, items, None, caller, grant)
    if items is None:
        # Run and not kept, it would be missing from every later turn.
        raise Refusal(413, "payload_too_large", "the input is too large for a conversation")
    if not conversations.claim(conversation_id):
        try:
            mine = await busy_is_callers(conversations, conversation_id, caller)
        except OSError:
            raise _records_unreadable() from None
        if not mine:
            raise _no_conversation()
        raise Refusal(409, "response_in_progress", "the conversation already has a turn running")
    try:
        try:
            prompt, chat = await asyncio.to_thread(
                _continued, parsed, conversation_id, conversations, store, caller
            )
        except OSError:
            raise _records_unreadable() from None
        return await _run(request, parsed, prompt, items, conversation_id, caller, grant, chat)
    finally:
        # Every way out, a refusal, a failure and a cancelled handler included: a
        # conversation left taken would answer 409 until the gateway restarts.
        conversations.release(conversation_id)


#: What a local grant's prompt row carries: every limit of its first run that
#: ``chat_regenerate`` reads back from a row.
_GRANT_ROW_MARKS: Final = (
    TEXT_INJECTED_META_KEY,
    CARD_ORIGIN_META_KEY,
    COMMANDS_OFF_META_KEY,
    EXPANSIONS_OFF_META_KEY,
)


def _refuse_open_question(slot: Any) -> None:
    """409 while a question card in the chat waits on the owner's answer.

    The chat's next user row is that answer: ``slot.append`` retires every
    nonblocking card on it, so an app's prompt row would retire the owner's card.
    A blocking card or a tool approval is not retired by a row, and its turn still
    runs, which ``slot_for_turn`` refuses already.
    """
    if any(not record.get("blocking") for record in slot._question_pending.values()):
        raise Refusal(
            409, "response_in_progress", "the chat waits on the owner's answer to a question"
        )


async def _run(
    request: web.Request,
    parsed: ParsedRequest,
    prompt: str,
    items: list[dict[str, Any]] | None,
    conversation_id: str | None,
    caller: Caller,
    grant: GrantTurn | None,
    chat: dict[str, Any] | None = None,
) -> web.StreamResponse:
    """Run the one turn of a request on a session of its own, and answer it.

    A turn of a *chat* runs in the chat's session instead, which stays when the turn
    ends (``crew_api_chat_conversations``). Which Bot the chat runs is the live
    session's Bot and the Bot its execution record picks: once a turn ran in it, an
    app's or the owner's, or the owner picked a Bot in it, a turn naming another
    Bot is refused until the owner switches it. A prior owner turn fixes its Bot
    even after History restores the transcript with a reset live turn counter. A
    turn while a question card there waits on the owner's answer is refused too.
    These checks run before the reservation; the retention of the conversation and
    its responses is renewed only after the engine's check lets the turn in. A chat
    the owner closes meanwhile is refused ``chat_closed`` and runs nothing.

    *grant* is what a local grant's turn runs under, ``None`` for the owner's. Its
    session belongs to the grant (``crew_api_app_turn.grant_of``) and runs in the
    memory mode the grant's memory setting names.

    *conversation_id* is the conversation the caller holds for this turn; ``None``
    for a turn that starts one. That one is made here, after the session ceiling,
    the engine's check and the audit row, so a request one of those refuses leaves
    no conversation behind. Fair admission judges the turn later, inside
    ``_run_chat``: a turn it refuses is answered ``failed`` in its conversation.
    """
    state: DashboardState = request.app["state"]
    store: ResponseStore = request.app[STORE_KEY]
    conversations: ConversationStore = request.app[CONVERSATIONS_KEY]
    response_id = "resp_" + uuid.uuid4().hex
    if chat is not None and grant is not None:
        try:
            slot, bound = await work_chats.turn_slot(state, chat, grant.claim)
        except work_chats.ChatRefused as refused:
            raise Refusal(refused.status, refused.code, refused.message) from None
        # From here to the reservation below, no await. A Bot the owner picked
        # fixes the chat's Bot as an earlier turn does: admission runs that pick.
        if (bound and bound != parsed.model) or (
            slot.agent != parsed.model
            and (
                slot._turns_started
                or any(row.get("role") in ("user", "assistant") for row in slot.messages)
            )
        ):
            raise Refusal(409, "chat_bot_fixed", "the chat runs the Bot its earlier turns ran")
        _refuse_open_question(slot)
    elif chat is not None:
        raise _no_conversation()
    elif state.live_slot_count() >= MAX_LIVE_SLOTS:
        raise Refusal(
            429, "concurrency_limit", "too many sessions are live", extra={"limit": "turns"}
        )
    elif grant is None:
        slot = state.get_or_create_slot("resp-" + response_id.removeprefix("resp_"))
    else:
        slot = state.get_or_create_slot(
            GRANT_SLOT_PREFIX + response_id.removeprefix("resp_"),
            app=grant.claim,
            memory_mode=session_memory_mode(grant.memory),
        )
    if chat is None:
        # One request's session, removed when it returns: nobody views its card.
        slot._dashboard_card_exempt = True
    task: asyncio.Task[Any] | None = None
    #: This turn in a chat's session, once its task holds it (``turn_task``).
    turn: int | None = None
    # A chat an app opened is a session the owner can type in too: held from here,
    # with no await since its check, so no other turn starts in it before this one.
    reserved = chat is not None
    if reserved:
        slot._turn_admission_reserved = True
    stop_generation = slot._stop_generation
    started: str | None = None
    #: This turn's writes to its conversation's event stream, once it is announced.
    stream_of_turn: _TurnStream | None = None
    try:
        refusal = await _engine_refusal(request, state, slot)
        if refusal is not None:
            if chat is None:
                _retract_failed_newborn(state, slot)
            raise refusal
        if chat is not None and conversation_id is not None:
            # Once the engine lets the turn in: a refused turn keeps the retention of
            # the conversation and its responses as it was. An expired one refuses.
            try:
                renewed = await asyncio.to_thread(
                    conversations.turn_started, conversation_id, caller, keep_turns=store.keep_with
                )
            except OSError:
                raise _records_unreadable() from None
            if renewed is None:
                raise _no_conversation()
        await _audit(request, response_id, slot.key, parsed.model, grant)
        # A request too large to keep starts no conversation: the conversation would
        # not hold the turn, and a later turn would run without it.
        if conversation_id is None and items is not None:
            new_id = "conv_" + uuid.uuid4().hex
            try:
                # Hold the conversation before its record becomes readable.
                if not conversations.claim(new_id):
                    raise ValueError("the conversation is already claimed")
                started = new_id
                await asyncio.to_thread(conversations.create, {}, caller, conversation_id=new_id)
            except Exception as exc:  # the record must never change the turn's answer
                if started is not None:
                    conversations.release(started)
                    started = None
                logger.warning(
                    "Crew API turn runs in no conversation: none could be recorded (%s)",
                    type(exc).__name__,
                )
            else:
                conversation_id = started
        # The gate, the renewal, the audit write and the conversation's record can
        # yield: the session may have been closed meanwhile. From here to the spawn,
        # no await.
        if not slot_is_live(state, slot):
            if chat is not None:
                raise Refusal(409, "chat_closed", "the owner closed the chat")
            raise Refusal(500, "internal_error", "the turn could not be run")
        # History lists this session once the request returns, and its answer can be
        # regenerated from there. A row that holds the earlier conversation is marked,
        # so that regenerate sends its text as context and reads only the last user
        # message it keeps for skills. The owner's row also keeps the person's
        # authority over session directives the turn below runs with. An app
        # wrote a grant's, so it is always marked injected and a card's (no
        # auto-approval), with commands and mentions off, and never the person's: the
        # row is what a session reopened from History keeps, without the grant's owner.
        if grant is not None:
            meta: dict[str, Any] | None = dict.fromkeys(_GRANT_ROW_MARKS, True)
        elif isinstance(prompt, SegmentedPrompt):
            meta = {TEXT_INJECTED_META_KEY: True, PERSON_REQUEST_META_KEY: True}
            if (last_user := sole_user_segment(prompt)) is not None:
                meta[CARRIED_USER_SEGMENT_META_KEY] = last_user
        else:
            meta = None
        epoch: int | None = None
        if chat is not None:
            # A kept session: what earlier turns left pending is not this turn's, and
            # this turn reads its own epoch.
            epoch = drain_stale_pending(slot)
        reader = slot.pending_consumer() if epoch is None else stream_reader(slot, epoch)
        with reader:
            # The turn is charged to its caller: fair admission judges it inside
            # ``_run_chat``, and an unnamed person's turn would go to a shared budget.
            if not reserved or slot._stop_generation == stop_generation:
                # Stop during admission leaves no prompt or Bot change in the chat.
                if chat is not None:
                    # Again with no await before the append, which would retire it.
                    _refuse_open_question(slot)
                    flush_restored_hold(slot, logger=logger)
                    # The flush broadcasts to the owner's tabs. Its note frames
                    # must not enter the app's turn-scoped response stream.
                    slot.drain()
                slot.agent = parsed.model
                if chat is not None:
                    append_and_surface(
                        state, slot, "user", prompt, "msg msg-u", meta=meta, broadcast_user=True
                    )
                else:
                    slot.append("user", prompt, "msg msg-u", meta=meta, broadcast_user=False)
                with initiated_by(actor_budget(request)):
                    task = spawn_guarded_turn(
                        state,
                        slot,
                        _run_chat(
                            state,
                            slot,
                            prompt,
                            _directive_user_origin=grant is None,
                            # The prompt is composed from the request's items, not typed.
                            _message_is_typed=False,
                        ),
                    )
                slot.task = task
                if chat is not None:
                    # Which turn this is in the chat's session (``turn_task``): read in the
                    # step its task took the session, so it names this turn's own lineage.
                    turn = slot._turn_lineage_generation()
                if reserved:
                    # The task holds the session from here; a reservation kept past its
                    # end would stop the session's own queue from starting the next turn.
                    slot._turn_admission_reserved = reserved = False
            with state.suspend_slots_push():
                state.push_slots_update()
            answering = _Answering(response_id, int(time.time()), parsed, conversation_id)

            async def _keep(response: dict[str, Any], stream: dict[str, Any] | None) -> None:
                kept = False
                if items is None:
                    logger.warning(
                        "Crew API response %s was not recorded: its request is too large",
                        response_id,
                    )
                else:
                    kept = await _record(store, response, items, stream, caller)
                if conversation_id is not None:
                    noted = await _note_turn(
                        conversations,
                        store,
                        conversation_id,
                        response,
                        kept,
                        caller,
                        dispatched=task is not None,
                    )
                    if kept and not noted:
                        await _unkeep(store, response_id)
                    # After the records: an event names only what can be read.
                    listed = [*(items or []), *response["output"]] if kept and noted else []
                    if stream_of_turn is not None:
                        await asyncio.shield(
                            stream_of_turn.ended_with(
                                [item["id"] for item in listed], response["status"]
                            )
                        )

            if items is not None and task is not None:
                # Readable as in_progress until its record is written.
                store.live[response_id] = {
                    "response": answering.response("in_progress"),
                    "input": items,
                    # For the cancel route (``crew_api_response_cancel``): the session
                    # to stop, what is set once this handler has kept the turn, and
                    # the turn's conversation stream once it has one.
                    "slot": slot,
                    "ended": asyncio.get_running_loop().create_future(),
                    "stream": None,
                }
                if turn is not None:
                    # A chat's session runs other turns too (``entry_task``).
                    store.live[response_id]["turn"] = turn
            if items is not None:
                # A retry names this response even when Stop prevented dispatch.
                idempotency.note_result(request, response_id, stream=parsed.stream)
            if conversation_id is not None:
                stream_of_turn = _TurnStream(conversations.events, conversation_id, response_id)
                if response_id in store.live:
                    store.live[response_id]["stream"] = stream_of_turn
                await asyncio.shield(stream_of_turn.started())
            if parsed.stream:
                return await _stream(
                    request, state, slot, task, answering, _keep, stream_of_turn, epoch, turn
                )
            final = await _answer(
                request, state, slot, task, answering, None, stream_of_turn, epoch, turn
            )
            await _keep(final, None)
            return web.json_response(final)
    finally:
        if started is not None:
            # The caller of this function releases a conversation it named.
            conversations.release(started)
        running = store.live.pop(response_id, None)
        if running is not None:
            running["ended"].set_result(None)
        if stream_of_turn is not None and not stream_of_turn.ended:
            # The turn was announced and this handler ends without its answer. Not
            # awaited: a cancelled handler must not wait here, and the write never raises.
            try:
                stream_of_turn.ended_with([], "failed")
            except RuntimeError as exc:
                # The gateway is stopping and takes no more writes. The stream's open
                # marker stays, so the next process takes the stream as broken.
                logger.warning(
                    "Crew API turn %s ended; its end was not written to the event stream: %s",
                    response_id,
                    type(exc).__name__,
                )
        if reserved:
            # Refused before its task started: what the owner queued meanwhile runs now.
            slot._turn_admission_reserved = False
            state.push_slots_update()
            _resume_queue(state, slot)
        if chat is None:
            # A request's own session: whatever task holds it is this request's.
            task = slot.task or task
        elif turn is not None:
            # In a chat's session only this turn's tasks are its own, a recovery's
            # included: the next turn there may already hold slot.task.
            task = turn_task(slot, turn) or task
        if task is not None and not task.done():
            task.cancel()
        if chat is None and state._slots.pop(slot.key, None) is not None:
            _sync_dashboard_slots(state)


def _resume_queue(state: DashboardState, slot: Any) -> None:
    """Start what was queued in a chat's session while a refused turn held it."""
    from kiro_crew.dashboard.chat_runner import _drain_parked_queues

    drain = asyncio.ensure_future(_drain_parked_queues(state, [slot.key]))
    state._background_tasks.add(drain)
    drain.add_done_callback(state._background_tasks.discard)


async def _create_response(request: web.Request) -> web.StreamResponse:
    if request.get(CREDENTIAL_KEY) is None:
        # Not a verified app credential: only the machine owner runs a turn.
        denied = await _host_owner_refusal(request, OPERATION)
        if denied is not None:
            return denied
    try:
        return await _respond(request)
    except Refusal as refusal:
        return contract_error(
            refusal.status,
            refusal.code,
            refusal.message,
            request_id_for(request),
            extra=refusal.extra,
        )


#: POST /v1/responses serves a verified app credential that holds ``responses:write``
#: with a Bot of its grant (``crew_api_grant_turn``). Every other caller passes the
#: owner gate, then the machine-owner check above.
api_responses = owner_route(_create_response, OPERATION, app_route=ROUTE_KEY)
