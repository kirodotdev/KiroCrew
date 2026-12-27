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
* ``background: true`` (:func:`_background`): the turn is started as any turn is and
  answered ``queued`` at once; it runs on without the request. ``GET
  /v1/responses/{id}`` reads it while it runs and after, ``POST .../cancel`` stops it,
  and its end is one ``response.<status>`` event on its caller's instance stream
  (``crew_api_instance_events``). With ``stream: true`` it is ``422``.
* Tools and the other phase 2 fields answer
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
import importlib as _importlib
import json
import logging
import re
import sys as _sys
import time
import uuid
from collections.abc import Awaitable, Callable  # noqa: F401
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final

from aiohttp import web

# An import marked F401 is read by an owner, not by the route's own code: the facade
# binds it, so a patch through this module reaches the owner that reads it.
from kiro_crew import _facade_mirror, remote_turn, session_mounts
from kiro_crew.agent_sdk import TURN_STOP_REASON_CANCELLED  # noqa: F401
from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCEL_UNACKED  # noqa: F401
from kiro_crew.chat_names import ClearedName
from kiro_crew.context_assembly.markers import _apply_marker_spans, _marker_spans
from kiro_crew.dashboard import crew_api_chat_stream, crew_api_grant_turn
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard import crew_api_owner_remote
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard import crew_api_structured_output as structured
from kiro_crew.dashboard import crew_api_turn_withdrawal as withdrawal
from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY
from kiro_crew.dashboard.chat_handlers import (  # noqa: F401
    _retract_failed_newborn,
    stop_slot_turn,
    write_sse_or_abort,
)
from kiro_crew.dashboard.chat_regenerate import PERSON_REQUEST_META_KEY
from kiro_crew.dashboard.chat_runner import _run_chat
from kiro_crew.dashboard.chat_utils import (
    CARRIED_USER_SEGMENT_META_KEY,
    TEXT_INJECTED_META_KEY,
    _sync_dashboard_slots,
    session_key_for,
)
from kiro_crew.dashboard.crew_api_app_turn import GRANT_SLOT_PREFIX, session_memory_mode
from kiro_crew.dashboard.crew_api_approvals import (
    ApprovalIndex,
    gateway_approval_index,
    record_raised,
)
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_conversations import (
    CONVERSATIONS_KEY,
    WORKSPACE_FIELD,
    Caller,
    ConversationStore,
    busy_is_callers,
    caller_of,
    metadata_refusal,
    still_granted,
    workspace_roots,
)
from kiro_crew.dashboard.crew_api_errors import (  # noqa: F401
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
from kiro_crew.dashboard.crew_api_response_answer import (  # noqa: F401
    Refusal,
    _answer,
    _answer_turn,
    _Answering,
    _ResultRun,
    _stream,
)
from kiro_crew.dashboard.crew_api_response_feed import Feed, Part, feed_events  # noqa: F401
from kiro_crew.dashboard.crew_api_response_reads import replay_turn
from kiro_crew.dashboard.crew_api_response_records import (
    MAX_REQUEST_BYTES,
    NAMESPACE,
    SCHEDULE_FIELD,
    STOP_ASKED,
    STORE_KEY,
    RecordNotDurable,
    ResponseStore,
    belongs_to,
    is_conversation_id,
    is_response_id,
    request_bytes,
)
from kiro_crew.dashboard.crew_api_response_stream import (  # noqa: F401
    ASK,
    CALL,
    RESULT,
    Events,
    encode,
)
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.crew_api_stream_pool import StreamBusy, stream_ask, stream_write
from kiro_crew.dashboard.kiro_readiness import (
    KAS_TURN_REFUSED_CODE,
    reject_if_kiro_unverified,
    rerun_signs_in_via_kiro_cli,
    turn_gate_target,
)
from kiro_crew.dashboard.openai_compat import (  # noqa: F401
    _FENCE_NEUTRALIZED,
    _MAX_MESSAGES,
    _MAX_PROMPT_BYTES,
    _flatten_messages,
    _neutralize_structural_markers,
    _redact,
    _scrub_caller_fences,
    _TurnOutcome,
)
from kiro_crew.dashboard.state import (  # noqa: F401
    MAX_LIVE_SLOTS,
    DashboardState,
    is_stop_event_row,
    live_slot_cap,
    parse_cls_meta,
)
from kiro_crew.dashboard.turn_dispatch import (  # noqa: F401
    TurnTimeoutError,
    native_cancel_ack_timeout_secs,
    spawn_guarded_turn,
)
from kiro_crew.executors import submit_crew_stream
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
    #: ``background: true``: answered ``queued`` at once; the turn runs on without the
    #: request (:func:`_background`).
    background: bool = False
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
    #: The ``json_schema`` format the answer is to be in; ``None`` for a text answer.
    output_format: structured.ResultFormat | None = None


def _flag(body: dict[str, Any], name: str) -> bool:
    value = body.get(name)
    if value is None or value is False:
        return False
    if value is not True:
        raise _invalid(f"{name} must be a boolean")
    return True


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


def _output_format(body: dict[str, Any]) -> structured.ResultFormat | None:
    """The ``json_schema`` format the request asks its answer in; ``None`` for text."""
    text = body.get("text")
    if text is None:
        return None
    output_format = text.get("format") if isinstance(text, dict) else "invalid"
    kind = output_format.get("type") if isinstance(output_format, dict) else output_format
    if kind == "json_schema" and isinstance(output_format, dict):
        try:
            return structured.parse_format(output_format)
        except structured.FormatRefused as refused:
            raise _invalid(str(refused)) from None
    if kind not in (None, "text"):
        raise _invalid("text.format.type must be text or json_schema")
    return None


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
    if "crew" in body:
        # Never accepted and ignored: a turn that asked for a working directory and ran
        # elsewhere would not run where its caller meant.
        raise Refusal(
            400,
            "unsupported_parameter",
            "a turn takes no crew: an app sets it on POST /v1/conversations, and a turn "
            "runs in its conversation's",
        )
    for name in ("conversation", "previous_response_id"):
        if body.get(name) is not None and not isinstance(body[name], str):
            raise _invalid(f"{name} must be a string")
    stream = _flag(body, "stream")
    background = _flag(body, "background")
    if stream and background:
        raise _not_served("stream: true with background: true")
    _tools(body)
    output_format = _output_format(body)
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
        background=background,
        items=items,
        files=file_context,
        instructions=instructions or "",
        conversation=body.get("conversation"),
        previous_response_id=body.get("previous_response_id"),
        output_format=output_format,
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
    *,
    scheduled: bool = False,
) -> bool:
    """Keep the turn that ended as *response*, so it can be read back; whether a
    read finds it.

    *stream* is what a stream's events are made from again
    (``crew_api_response_stream.rebuilt``), ``None`` for a turn answered as JSON.
    *scheduled* marks the turn of a Crew API schedule's run.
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
    if scheduled:
        record[SCHEDULE_FIELD] = True
    try:
        await stream_write(store.save, record)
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
    # One answer for an id that never existed, one of another shape and one whose time is up.
    return Refusal(404, "not_found", "no such conversation, or it is no longer kept")


def _records_unreadable() -> Refusal:
    return Refusal(503, "instance_unavailable", "the records cannot be read right now")


async def _conversation_of(
    request: web.Request,
    store: ResponseStore,
    conversations: ConversationStore,
    response_id: str,
    caller: Caller,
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
        kept = await stream_ask(request, conversations.kept_turn, store, response_id, caller)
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
    request: web.Request,
    parsed: ParsedRequest,
    store: ResponseStore,
    conversations: ConversationStore,
    caller: Caller,
) -> str | None:
    """The id of the conversation the request asks to continue; ``None`` when it
    names none. The id has this gateway's shape and is not known to exist yet."""
    named = parsed.conversation
    if named is not None and not is_conversation_id(named):
        raise _no_conversation()
    if parsed.previous_response_id is None:
        return named
    previous = parsed.previous_response_id
    via = await _conversation_of(request, store, conversations, previous, caller)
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
) -> list[dict[str, str]]:
    """The messages of a turn that continues *conversation_id*: its earlier turns as
    context, then the request's own input. :func:`_continued_prompt` makes the prompt of
    them, outside the lock this runs under. Blocks: it reads the records.

    Only the turns the conversation's own record lists are read, and each one's
    record must name this conversation, so no turn of another conversation is ever
    given. A turn's record is kept as long as its conversation, so a listed turn
    whose record is gone is a damaged or removed file: the turn is refused, never
    run with part of what came before.
    """
    record = conversations.turn_started(conversation_id, caller, keep_turns=store.keep_with)
    if record is None:
        raise _no_conversation()
    messages: list[dict[str, str]] = []
    if parsed.instructions:
        messages.append({"role": "system", "content": parsed.instructions})
    for response_id in record["turns"]:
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
    return messages


def _continued_prompt(parsed: ParsedRequest, messages: list[dict[str, str]]) -> str:
    """The prompt of :func:`_continued`'s *messages*. Off the event loop: they may be large."""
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
    return prompt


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
            job: asyncio.Future[None] = asyncio.wrap_future(submit_crew_stream(write))
        else:
            job = loop.create_future()

            def _finished(_written: asyncio.Future[None]) -> None:
                if not job.done():
                    job.set_result(None)

            def _handed(_before: asyncio.Future[None]) -> None:
                handed = asyncio.wrap_future(submit_crew_stream(write))
                handed.add_done_callback(_finished)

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

    async def approvals_raised(self, state: Any, slot_key: str) -> None:
        """Announce each approval waiting on the turn's session that it has not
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
            await stream_write(write)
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
            model=response["model"],
            kept=response["id"] if kept else None,
            keep_turns=store.keep_with,
        )
        return record is not None

    try:
        noted = await stream_write(note)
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
        await stream_write(store.discard, response_id)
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
    file that is not text (an image) is ``422``: no turn takes an image yet. An
    ``owner_remote`` credential that may not upload has every such part ``422``.
    """
    files = request.app.get(FILES_STORE_KEY)
    if not isinstance(files, FileStore):
        return None
    remote = crew_api_owner_remote.admitted(request)
    if remote is not None and crew_api_owner_remote.refusal_for(
        ("POST", "/v1/files"), remote.scopes
    ):
        return None
    grant = caller_of(request).grant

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
    # Before an earlier answer is given again and before a conversation is kept longer.
    if await crew_api_owner_remote.stopped_meanwhile(request):
        raise Refusal(401, "token_revoked", "the credential no longer works")
    credential = request.get(CREDENTIAL_KEY)
    grant: GrantTurn | None = None
    # Judged for every turn: no turn is allowed by what an earlier one was.
    if credential is not None:
        try:
            grant = await withdrawal.admitted(request, credential, parsed.model)
        except crew_api_grant_turn.TurnRefused as refused:
            raise Refusal(refused.status, refused.code, refused.message) from None
    elif parsed.model not in {row["id"] for row in await usable_models_off_loop()}:
        raise Refusal(404, "model_not_found", "no agent or Bot has that name")
    # After the checks above, so they answer a retry as they answer any request. An
    # app's keys are its grant's (``crew_api_idempotency._caller``).
    answer = await idempotency.run_once(
        request,
        body,
        lambda: (_background if parsed.background else _respond_parsed)(request, parsed, grant),
        result=idempotency.TURN,
        replay=replay_turn,
    )
    return answer if parsed.background else await withdrawal.judged(request, answer)


async def _respond_parsed(
    request: web.Request, parsed: ParsedRequest, grant: GrantTurn | None
) -> web.StreamResponse:
    # The credential's grant, an ``owner_remote`` one included, else the machine owner.
    caller = caller_of(request)
    store: ResponseStore = request.app[STORE_KEY]
    conversations: ConversationStore = request.app[CONVERSATIONS_KEY]
    # What the record will keep of the request. A request too large to keep is run
    # and answered all the same; its texts are then not redacted for a record. Off
    # the loop: redacting a megabyte takes long enough to hold every session up.
    items: list[dict[str, Any]] | None = None
    sent = [text for _role, text in parsed.items]
    if request_bytes(sent, parsed.ignored) <= MAX_REQUEST_BYTES:
        items = await asyncio.to_thread(_input_items, parsed)
    if parsed.background and items is None:
        # Not kept, it could not be read back, and nobody waits on its answer.
        raise Refusal(413, "payload_too_large", "the input is too large for a background turn")
    if caller.grant is not None and items is None:
        # A turn that is not kept is not among the running turns a revoked grant's
        # are stopped from (``crew_api_response_cancel``), so a grant runs none.
        raise Refusal(413, "payload_too_large", "the input is too large")
    conversation_id = await _named_conversation(request, parsed, store, conversations, caller)
    if conversation_id is None:
        # A new conversation: ``_run`` makes it once the turn is let in.
        return await _run(request, parsed, parsed.prompt, items, None, caller, grant)
    if items is None:
        # Run and not kept, it would be missing from every later turn.
        raise Refusal(413, "payload_too_large", "the input is too large for a conversation")
    if not conversations.claim(conversation_id):
        try:
            mine = await busy_is_callers(request, conversations, conversation_id, caller)
        except OSError:
            raise _records_unreadable() from None
        if not mine:
            raise _no_conversation()
        raise Refusal(409, "response_in_progress", "the conversation already has a turn running")
    try:
        try:
            # Judged before the continuation renews the conversation's retention: a
            # turn refused here keeps nothing alive.
            record = await stream_ask(request, conversations.load, conversation_id, caller)
            workspace = await asyncio.to_thread(_workspace_of, request, record, grant)
            if grant is not None:
                grant = withdrawal.judged_as(request, replace(grant, workspace=workspace))
            messages = await stream_ask(
                request, _continued, parsed, conversation_id, conversations, store, caller
            )
            prompt = await asyncio.to_thread(_continued_prompt, parsed, messages)
        except OSError:
            raise _records_unreadable() from None
        return await _run(request, parsed, prompt, items, conversation_id, caller, grant, workspace)
    finally:
        # Every way out, a refusal, a failure and a cancelled handler included: a
        # conversation left taken would answer 409 until the gateway restarts.
        conversations.release(conversation_id)


#: Where a background turn's handler is told the turn started: the request key of the
#: future :func:`_run` sets to its ``queued`` answer.
_STARTED: Final = "crew_api_background_started"


async def _background(
    request: web.Request, parsed: ParsedRequest, grant: GrantTurn | None
) -> web.StreamResponse:
    """Answer a ``background: true`` request ``queued`` once its turn started.

    The turn runs in a task of its own, the whole of :func:`_respond_parsed`: the
    conversation it holds is let go when the turn ends, not when this request does.
    A refusal before the turn starts is this request's answer, as for any turn. The
    task is not the handler's, so a caller that hangs up does not stop the turn: it
    stops by its own end, ``POST /v1/responses/{id}/cancel``, a revoke or pause of
    its grant, which stops every running turn of the grant, or its grant's lease
    (``crew_api_response_background.hold_lease``).
    """
    stream = await backgrounds.prepare_stream(request, request.app["state"], caller_of(request))
    started: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    request[_STARTED] = started
    task = asyncio.ensure_future(_respond_parsed(request, parsed, grant))
    backgrounds.hold_turn(task, stream)
    waits: set[asyncio.Future[Any]] = {started, task}
    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    if started.done():
        return web.json_response(started.result())
    # It ended before it started: a refusal, raised here as the request's answer.
    return task.result()


#: What a local grant's prompt row carries: every limit of its first run that
#: ``chat_regenerate`` reads back from a row.
_GRANT_ROW_MARKS: Final = (
    TEXT_INJECTED_META_KEY,
    CARD_ORIGIN_META_KEY,
    COMMANDS_OFF_META_KEY,
    EXPANSIONS_OFF_META_KEY,
)
#: The same for a turn of the owner's ``owner_remote`` grant. A program wrote it, so it
#: runs no command and expands no mention; it is no card, so the owner can regenerate it.
_REMOTE_ROW_MARKS: Final = (
    TEXT_INJECTED_META_KEY,
    COMMANDS_OFF_META_KEY,
    EXPANSIONS_OFF_META_KEY,
)

#: The stops of turns whose ``owner_remote`` grant ran out, held so the loop keeps them.
_EXPIRING: set["asyncio.Task[int]"] = set()
#: How often a running turn reads its grant's end again: a renewal may bring it nearer.
_END_READ_SECS: Final = 60.0


async def _stop_when_expired(
    state: Any, store: ResponseStore, turn: dict[str, Any], remote: Any
) -> None:
    """Stop *turn* when *remote*'s grant runs out, as a revoke stops it. A grant renewed
    meanwhile is waited for to its new end; one that cannot be read, to the end last read."""
    # Deferred: that module reads this one's records.
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.crew_api_response_cancel import _stop_turns_of_grant

    end = remote.expires_at
    while (left := end - time.time()) > 0:
        await asyncio.sleep(min(left, _END_READ_SECS))
        try:
            # One call in the thread: making the store reads files too.
            end = await asyncio.to_thread(
                lambda: la.gateway_local_authorization().ends_at(remote.grant_id)
            )
        except Exception:  # noqa: BLE001 - the end last read still stops the turn
            logger.warning("could not read when a grant ends", exc_info=True)
    # A task of its own: the turn's end cancels this wait and must not cancel the stop.
    task = asyncio.ensure_future(
        _stop_turns_of_grant(state, store, remote.grant_id, entries=[turn])
    )
    _EXPIRING.add(task)
    task.add_done_callback(_EXPIRING.discard)


def _with_instruction(prompt: str, instruction: str) -> SegmentedPrompt:
    """*prompt* with *instruction* after it, as injected context: never the caller's words."""
    return SegmentedPrompt([*segments_of(prompt), (SOURCE_INJECTED, "\n\n" + instruction)])


def _start_nudge(
    request: web.Request, state: DashboardState, slot: Any, grant: GrantTurn | None
) -> "asyncio.Task[Any]":
    """Start the one more turn of a turn that ended without its result, on its session.

    Its prompt is the gateway's (``crew_api_structured_output.NUDGE``), marked as
    injected text, and the turn is charged to the caller as the first one was. Called
    while the request's handler still holds the session's turns.
    """
    nudge = SegmentedPrompt([(SOURCE_INJECTED, structured.NUDGE)])
    remote = crew_api_owner_remote.admitted(request) is not None
    marks: tuple[str, ...] = (TEXT_INJECTED_META_KEY,)
    if grant is not None:
        marks = _GRANT_ROW_MARKS
    elif remote:
        marks = _REMOTE_ROW_MARKS
    slot.append("user", nudge, "msg msg-u", meta=dict.fromkeys(marks, True))
    with initiated_by(actor_budget(request)):
        task = spawn_guarded_turn(
            state,
            slot,
            _run_chat(
                state,
                slot,
                nudge,
                _directive_user_origin=grant is None and not remote,
                _directive_owner_origin=grant is None and not remote,
                _message_is_typed=False,
                _commands_off=remote,
                _expansions_off=remote,
            ),
        )
    slot.task = task
    return task


#: The releases in flight, held so the loop does not drop them.
_RELEASING: set["asyncio.Future[None]"] = set()


async def _release_workspace(state: Any, session_key: str, task: Any) -> None:
    """Close *session_key*'s session once its turn has ended, then forget its workspace.

    The binding outlives every process of the session: while a process is still alive
    after the turn, the gateway's own writes for it stay inside its working directory
    (``session_mounts.gateway_may_write``). A close that fails keeps the binding, which
    only refuses more.
    """
    if task is not None and not task.done():
        await asyncio.wait({task})
    try:
        await state.sessions.destroy(session_key)
    except Exception as exc:  # noqa: BLE001 - kept bound: the fail-closed direction
        logger.warning(
            "Crew API session %s was not closed (%s); its workspace stays bound",
            session_key,
            type(exc).__name__,
        )
        return
    session_mounts.unbind(session_key)


def _workspace_of(
    request: web.Request, record: dict[str, Any] | None, grant: GrantTurn | None
) -> session_mounts.SessionWorkspace | None:
    """The workspace the turns of the conversation *record* run in, judged again against
    the caller's grant as it is now; ``None`` for a conversation with none. Blocking.

    Raises :class:`Refusal` when the grant does not give its folder now or the working
    directory changed.
    """
    if record is None or WORKSPACE_FIELD not in record:
        return None
    workspace = session_mounts.from_record(record[WORKSPACE_FIELD])
    if grant is not None:  # What is wrong with the folder is told only while it is given.
        withdrawal.judged_as(request, replace(grant, workspace=workspace))
    try:
        credential = request.get(CREDENTIAL_KEY)
        return still_granted(
            session_mounts.recheck(workspace, workspace_roots(credential)), credential
        )
    except session_mounts.WorkspaceRefused as refused:
        if refused.code in ("workspace_not_granted", "mount_outside_grant", "mount_forbidden"):
            status = 403
        else:
            status = 409
        raise Refusal(status, refused.code, refused.message) from None


async def _run(
    request: web.Request,
    parsed: ParsedRequest,
    prompt: str,
    items: list[dict[str, Any]] | None,
    conversation_id: str | None,
    caller: Caller,
    grant: GrantTurn | None,
    workspace: session_mounts.SessionWorkspace | None = None,
) -> web.StreamResponse:
    """Run the one turn of a request on a session of its own, and answer it.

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
    remote = crew_api_owner_remote.admitted(request)
    grants: Any = None
    if remote is not None:
        from kiro_crew.dashboard import local_authorization as la

        # Made off the loop, for the check right before the turn starts: it reads the
        # gateway's signing key. Before the ceiling, which nothing may await after.
        grants = await asyncio.to_thread(la.gateway_local_authorization)

    def _refuse_stopped() -> None:
        # Revoked, paused or ended since token auth read it.
        if remote is not None and crew_api_owner_remote.stopped(remote, grants):
            raise Refusal(401, "token_revoked", "the credential no longer works")

    if state.live_slot_count() >= live_slot_cap(MAX_LIVE_SLOTS):
        raise Refusal(
            429, "concurrency_limit", "too many sessions are live", extra={"limit": "turns"}
        )
    response_id = "resp_" + uuid.uuid4().hex
    owners = "resp-" if remote is None else remote_turn.SLOT_PREFIX
    slot_key = (owners if grant is None else GRANT_SLOT_PREFIX) + response_id.removeprefix("resp_")
    # A remote credential's session is closed at its turn's end too, with all it runs.
    # Bound before the slot exists, so no process of this session can start without
    # the conversation's working directory; unbound once the slot is gone (below).
    bound_key = session_key_for(slot_key, "") if workspace is not None or remote is not None else ""
    if workspace is not None:
        session_mounts.bind(bound_key, workspace)
    try:
        if grant is None:
            slot = state.get_or_create_slot(ClearedName(slot_key))
        else:
            slot = state.get_or_create_slot(
                ClearedName(slot_key),
                app=grant.claim,
                memory_mode=session_memory_mode(grant.memory),
            )
    except BaseException:
        if bound_key:
            session_mounts.unbind(bound_key)
        raise
    if workspace is not None:
        slot.project = workspace.workdir
    # One request's session, removed when it returns: nobody views its card.
    slot._dashboard_card_exempt = True
    # The turn's live record is read by this request (``crew_api_response_feed``).
    crew_api_chat_stream.watch(state, slot.key)
    slot.agent = parsed.model
    task: asyncio.Task[Any] | None = None
    started: str | None = None
    #: This turn's writes to its conversation's event stream, once it is announced.
    stream_of_turn: _TurnStream | None = None
    #: How a background turn that started ended, for its instance event: its kept
    #: record's status, ``None`` while no record can be read (``_keep``).
    ended_as: str | None = None
    #: Whether ``_keep`` ran: a turn's record is settled, and its end written, once.
    kept_once = False
    #: A grant's turn's lease, while it runs.
    lease: asyncio.Task[None] | None = None
    expiry: asyncio.Task[None] | None = None
    try:
        refusal = await _engine_refusal(request, state, slot)
        if refusal is not None:
            _retract_failed_newborn(state, slot)
            raise refusal
        await _audit(request, response_id, slot.key, parsed.model, grant)
        # Before the first record this request writes: its body took as long as it liked.
        _refuse_stopped()
        # A request too large to keep starts no conversation: the conversation would
        # not hold the turn, and a later turn would run without it.
        if conversation_id is None and items is not None:
            new_id = "conv_" + uuid.uuid4().hex
            try:
                # Hold the conversation before its record becomes readable.
                if not conversations.claim(new_id):
                    raise ValueError("the conversation is already claimed")
                started = new_id
                await conversations.create_whole(new_id, caller, request)
            except Exception as exc:  # the record must never change the turn's answer
                if started is not None:
                    conversations.release(started)
                    started = None
                if isinstance(exc, StreamBusy):
                    # Nothing was done yet, so the caller can ask again: better than a
                    # turn no later one can continue.
                    raise _records_unreadable() from None
                logger.warning(
                    "Crew API turn runs in no conversation: none could be recorded (%s)",
                    type(exc).__name__,
                )
            else:
                conversation_id = started
        # The gate, the audit write and the conversation's record can yield: the
        # session may have been closed meanwhile.
        if state._slots.get(slot.key) is not slot or slot.is_closing:
            raise Refusal(500, "internal_error", "the turn could not be run")
        # History lists this session once the request returns, and its answer can be
        # regenerated from there. A row that holds the earlier conversation is marked,
        # so that regenerate sends its text as context and reads only the last user
        # message it keeps for skills. The owner's row also keeps the person's
        # authority over session directives the turn below runs with. An app
        # wrote a grant's, so it is always marked injected and a card's (no
        # auto-approval), with commands and mentions off, and never the person's: the
        # row is what a session reopened from History keeps, without the grant's owner.
        result: _ResultRun | None = None
        if parsed.output_format is not None:
            # The session lists the tool the result is handed in from here on: its
            # servers read its tool policy when the turn starts them.
            prompt = _with_instruction(prompt, structured.instruction(parsed.output_format))
            result = _ResultRun(
                structured.attach(slot, parsed.output_format),
                functools.partial(_start_nudge, request, state, slot, grant),
                lambda: bool((store.live.get(response_id) or {}).get(STOP_ASKED)),
            )
        if grant is not None:
            meta: dict[str, Any] | None = dict.fromkeys(_GRANT_ROW_MARKS, True)
        elif remote is not None:
            meta = dict.fromkeys(_REMOTE_ROW_MARKS, True)
        elif isinstance(prompt, SegmentedPrompt):
            meta = {TEXT_INJECTED_META_KEY: True, PERSON_REQUEST_META_KEY: True}
            if (last_user := sole_user_segment(prompt)) is not None:
                meta[CARRIED_USER_SEGMENT_META_KEY] = last_user
        else:
            meta = None
        # Again: the record's write can yield. Nothing awaits between here and the turn's
        # entry in ``store.live``, where a later revoke finds and stops it.
        _refuse_stopped()
        slot.append("user", prompt, "msg msg-u", meta=meta)
        with slot.pending_consumer():
            # The turn is charged to its caller: fair admission judges it inside
            # ``_run_chat``, and an unnamed person's turn would go to a shared budget.
            with initiated_by(actor_budget(request)):
                task = spawn_guarded_turn(
                    state,
                    slot,
                    _run_chat(
                        state,
                        slot,
                        prompt,
                        _directive_user_origin=grant is None and remote is None,
                        # With neither, only the machine's owner gets this far
                        # (``_host_owner_refusal``).
                        _directive_owner_origin=grant is None and remote is None,
                        # The prompt is composed from the request's items, not typed.
                        _message_is_typed=False,
                        _commands_off=remote is not None,
                        _expansions_off=remote is not None,
                    ),
                )
            slot.task = task
            with state.suspend_slots_push():
                state.push_slots_update()
            answering = _Answering(
                response_id,
                int(time.time()),
                parsed,
                conversation_id,
                app=grant is not None,
                slot=slot,
            )

            async def _keep(response: dict[str, Any], stream: dict[str, Any] | None) -> None:
                nonlocal ended_as, kept_once
                kept_once = True
                kept = False
                if items is None:
                    logger.warning(
                        "Crew API response %s was not recorded: its request is too large",
                        response_id,
                    )
                else:
                    kept = await _record(store, response, items, stream, caller)
                    if not kept and request.get(_STARTED) is not None:
                        # A turn answered ``queued`` reads as ended, never as gone: a
                        # reply that cannot be kept keeps a short failed record instead.
                        response = answering.response("failed", error="the reply was not kept")
                        kept = await _record(store, response, items, None, caller)
                # The end event tells what a read finds; none when nothing can be read.
                ended_as = response["status"] if kept else None
                if conversation_id is not None:
                    noted = await _note_turn(
                        conversations, store, conversation_id, response, kept, caller
                    )
                    if kept and not noted:
                        await _unkeep(store, response_id)
                        ended_as = None
                    # After the records: an event names only what can be read.
                    listed = [*(items or []), *response["output"]] if kept and noted else []
                    if stream_of_turn is not None:
                        await asyncio.shield(
                            stream_of_turn.ended_with(
                                [item["id"] for item in listed], response["status"]
                            )
                        )

            if items is not None:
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
                    backgrounds.LEASED: grant,
                }
                if remote is not None:
                    store.live[response_id]["owner_remote"] = remote.grant_id
                    expiry = asyncio.create_task(
                        _stop_when_expired(state, store, store.live[response_id], remote)
                    )
                # Readable from here, so a retry that finds it running can be told it.
                idempotency.note_result(request, response_id, stream=parsed.stream)
            if conversation_id is not None:
                stream_of_turn = _TurnStream(conversations.events, conversation_id, response_id)
                if items is not None:
                    store.live[response_id]["stream"] = stream_of_turn
                await asyncio.shield(stream_of_turn.started())
            background: asyncio.Future[dict[str, Any]] | None = request.get(_STARTED)
            if background is not None:
                # Readable from here (``store.live``), so its id reads the turn at once.
                background.set_result(answering.response("queued"))
            hold, lease = withdrawal.hold_turn(request, state, store, grant, response_id)
            if parsed.stream:
                return await _stream(
                    request, state, slot, task, answering, _keep, stream_of_turn, result, hold
                )
            final = await _answer_turn(
                # No caller waits on a background turn: there is no reader to lose.
                None if background is not None else request,
                state,
                slot,
                task,
                answering,
                None,
                stream_of_turn,
                result,
            )
            if hold is not None:
                hold.mark(answering.kept, final)
            # The record keeps the reply alone: the tool items are the live answer's.
            await _keep(dict(answering.kept), None)
            return web.json_response(final)
    finally:
        if lease is not None:
            lease.cancel()
        if expiry is not None:
            expiry.cancel()
        structured.detach(slot)
        background_ran = request.get(_STARTED) is not None and request[_STARTED].done()
        if background_ran and not kept_once and items is not None:
            # A turn answered ``queued`` that failed before its record reads as ended,
            # never as gone: it keeps a short failed record, once (``_keep``), while it
            # still holds its conversation, so no continuation or delete runs between.
            try:
                await asyncio.shield(
                    _keep(answering.response("failed", error="the turn did not finish"), None)
                )
            except (Exception, asyncio.CancelledError):  # the shutdown step marks it lost
                logger.warning("Crew API response %s: no failed record kept", response_id)
        cancelled: asyncio.CancelledError | None = None
        if started is not None:
            if task is None:
                # No turn began: the conversation this request made holds nothing, and its
                # caller is never told its id.
                _gone, cancelled = await conversations.discard_unused(started, caller, store)
            # The caller of this function releases a conversation it named.
            conversations.release(started)
        running = store.live.pop(response_id, None)
        if running is not None:
            running["ended"].set_result(None)
            if background_ran and ended_as is None:
                # Nothing a read can find: the caller is told to resync instead.
                backgrounds.lose_end(caller)
            elif background_ran and ended_as is not None:
                # After the record: the event names a turn that can be read.
                backgrounds.announce_end(caller, conversation_id, response_id, ended_as)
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
        task = slot.task or task
        if task is not None and not task.done():
            task.cancel()
        crew_api_chat_stream.unwatch(state, slot.key)
        if state._slots.pop(slot.key, None) is not None:
            _sync_dashboard_slots(state)
        if bound_key:
            # Kept until the session's processes are gone, so the gateway's writes for
            # anything still running in them stay in its working directory.
            released = asyncio.ensure_future(_release_workspace(state, bound_key, task))
            _RELEASING.add(released)
            released.add_done_callback(_RELEASING.discard)
        if cancelled is not None:
            raise cancelled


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


if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.dashboard.crew_api_response_answer import (  # noqa: F401
        _CARD_DECLINED,
        _CARD_NONE,
        _CARD_PRESSED,
        _ENDED_CANCELLED,
        _ENDED_ITSELF,
        _ENDED_SILENT,
        _STOP_DECLINED,
        _STOPPED,
        WAKE_SECS,
        CallerGone,
        _as_data,
        _client_gone,
        _settled,
        _stop_took_effect,
    )

# This module is the facade of ``POST /v1/responses``: every name is reached through it as
# ``kiro_crew.dashboard.crew_api_responses.<name>``. A read is served by the owner that
# binds the name, and a write -- ``monkeypatch.setattr``, ``mock.patch`` -- reaches every
# owner holding it (:mod:`kiro_crew._facade_mirror`). Owners import this module only for
# type checking, and they log under its name. The route, its request parsing, the
# conversation context and the turn's records stay here. New work goes to the owner of
# its responsibility:
#
#   ``crew_api_response_answer`` -- reading a turn to its end, as JSON or a stream
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = ("kiro_crew.dashboard.crew_api_response_answer",)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
