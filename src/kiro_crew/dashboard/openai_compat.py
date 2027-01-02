"""OpenAI-compatible /v1/chat/completions endpoint.

Translates OpenAI API format into KiroCrew's slot-based chat system,
allowing any OpenAI SDK client to talk to KiroCrew agents by setting
`model` to the agent name (e.g. "router", "lite").

Limitations:
- ``usage`` fields are hardcoded to zero; KiroCrew does not track token
  counts at the slot layer. Clients relying on usage for billing/rate-
  limiting should use their own tokenizer on the response content.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from typing import Any

from aiohttp import web

from kiro_crew import chat_names
from kiro_crew import members as members_mod
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import _neutralize_structural_markers
from kiro_crew.context_assembly.markers import _apply_marker_spans, _marker_spans
from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed
from kiro_crew.dashboard import tab_waits
from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
from kiro_crew.dashboard.chat_handlers import _retract_failed_newborn, write_sse_or_abort
from kiro_crew.dashboard.chat_regenerate import PERSON_REQUEST_META_KEY
from kiro_crew.dashboard.chat_runner import TURN_FAILED_META, _run_chat
from kiro_crew.dashboard.chat_utils import (
    CARRIED_USER_SEGMENT_META_KEY,
    TEXT_INJECTED_META_KEY,
    TRANSIENT_RETRY_KIND,
    _sync_dashboard_slots,
)
from kiro_crew.dashboard.handlers.prompts_authoring import _utf8_or_none
from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
from kiro_crew.dashboard.kiro_readiness import (
    KAS_TURN_REFUSED_CODE,
    reject_if_kiro_unverified,
    rerun_signs_in_via_kiro_cli,
    turn_gate_target,
)
from kiro_crew.dashboard.outside_text import sender_is_outside
from kiro_crew.dashboard.relay_archive import (
    CRON_RUN_READ_ONLY_CODE,
    CRON_RUN_READ_ONLY_ERROR,
    RELAY_ARCHIVE_CODE,
    RELAY_ARCHIVE_ERROR,
    is_cron_run_read_only,
    is_relay_archive,
)
from kiro_crew.dashboard.slot_buffers import (
    drain_stale_pending,
    flush_restored_hold,
    stream_frames,
    stream_reader,
    stream_wait,
)
from kiro_crew.dashboard.slot_ownership import (
    app_names_bot,
    app_owns_slot,
    app_owns_slot_session,
)
from kiro_crew.dashboard.state import (
    DashboardState,
    _normalize_slot_key,
    append_and_surface,
    load_window_off_loop,
)
from kiro_crew.dashboard.turn_dispatch import chat_turn_timeout_secs
from kiro_crew.prompt_segments import (
    SOURCE_INJECTED,
    SOURCE_USER,
    SegmentedPrompt,
    sole_user_segment,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel
from kiro_crew.shared_crew.turn_sender import sender_of
from kiro_crew.tracing import inbound as trace_inbound
from kiro_crew.validation import _AGENT_NAME_RE, is_registered_agent_name

logger = logging.getLogger(__name__)

_OPENAI_OBJECT_CHAT = "chat.completion"
_OPENAI_OBJECT_CHUNK = "chat.completion.chunk"
_MAX_MESSAGES = 200
_MAX_PROMPT_BYTES = 100 * 1024
_REDACT_MARGIN = 256  # hold back chars >= max redactable pattern length
_UNSUPPORTED_ROLES = frozenset(("tool", "function"))


def _make_id() -> str:
    return f"chatcmpl-{uuid.uuid4().hex[:24]}"


# The dashed fences this module emits to separate context from the current turn.
# Scrubbed from CALLER content only, and deliberately NOT added to
# ``context._STRUCTURAL_MARKER_RES``: ``ContextBuilder.build_message`` neutralizes
# the whole turn with that global set, so a global entry would strip the fences
# added below and collapse the separation it is meant to create. Matched on the raw
# text, then on the markers module's normalized view, which folds the characters
# ``build_message`` later turns into hyphens, so a look-alike cannot become a
# genuine fence there.
#
# A match starts only at the first dash of a run (``(?<!-)``). Any match that
# starts inside a run is the tail of the one that starts at the run's first
# dash, which the left-to-right scan takes first, so the scrubbed text is the same;
# without the guard every start inside a long run rescans the rest of it.
_CALLER_FENCE_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<!-)[-]{3,}\s*CONTEXT\s*ENTRY\s*(?:BEGIN|END)\s*[-]{3,}", re.IGNORECASE),
    re.compile(r"(?<!-)[-]{3,}\s*USER\s*MESSAGE\s*(?:BEGIN|END)\s*[-]{3,}", re.IGNORECASE),
)
# The role labels below are this module's frames too: a ``[SYSTEM]`` line inside a
# replayed reply would read as the caller's instructions. Kept out of the global set
# for the fence reason above, and matched on the markers module's normalized view,
# so spacing, case, full-width and zero-width variants are caught.
_CALLER_ROLE_LABEL_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[\s*SYSTEM\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*PREVIOUS\s*USER\s*MESSAGE\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*PREVIOUS\s*ASSISTANT\s*RESPONSE\s*\]", re.IGNORECASE),
)
_FENCE_NEUTRALIZED = "[marker-removed]"


def _scrub_caller_fences(text: str) -> str:
    """Remove this module's own framing fences and role labels from caller content."""
    for pattern in _CALLER_FENCE_RES:
        text = pattern.sub(_FENCE_NEUTRALIZED, text)
    for pattern in _CALLER_FENCE_RES:
        spans = _marker_spans(text, (pattern,), drop_controls=True)
        text = _apply_marker_spans(text, spans, _FENCE_NEUTRALIZED)
    spans = _marker_spans(text, _CALLER_ROLE_LABEL_RES, drop_controls=True)
    return _apply_marker_spans(text, spans, _FENCE_NEUTRALIZED)


def _text_of_part(part: dict[str, Any]) -> str:
    """The text of one ``text`` content part, coerced like a scalar ``content``."""
    text = part.get("text", "")
    if isinstance(text, str):
        return text
    return "" if text is None else str(text)


def _flatten_messages(messages: list[dict[str, Any]]) -> str:
    """Flatten OpenAI messages array into a single prompt string.

    Preserves the last user message as primary. System and prior messages
    are prepended as context block. With that block the prompt is a
    :class:`~kiro_crew.prompt_segments.SegmentedPrompt` whose one user segment
    is the last user message: the rest is context the request carried, so a
    picture an earlier message names reaches the model as its path.

    Every caller-supplied ``content`` is scrubbed of the bracket boundary markers
    (via :func:`_neutralize_structural_markers`) and of this module's own dashed
    fences (via :func:`_scrub_caller_fences`). Collapsing distinct role channels
    into one string means the role labels and the fences below become the only
    signal of where caller content starts and stops, so content that replicates
    one could otherwise close its own region and forge a ``[SYSTEM]`` block the
    agent treats as authoritative.
    """
    if not messages:
        return ""
    last_user = ""
    system_parts: list[str] = []
    context_parts: list[str] = []
    request_at = max(
        (i for i, msg in enumerate(messages) if msg.get("role", "user") == "user"), default=-1
    )
    for index, msg in enumerate(messages):
        role = msg.get("role", "user")
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = " ".join(
                _text_of_part(p) for p in content if isinstance(p, dict) and p.get("type") == "text"
            )
        elif not isinstance(content, str):
            # A scalar (or null) content is off-spec but must not 500: coerce
            # before the scrubbers, which are string-only.
            content = "" if content is None else str(content)
        # The request keeps the code it holds, as ``build_message`` leaves it.
        content = _neutralize_structural_markers(content, typed=index == request_at)
        content = _scrub_caller_fences(content)
        if role == "user":
            if last_user:
                context_parts.append(f"[Previous user message] {last_user}")
            last_user = content
        elif role == "system":
            system_parts.append(f"[SYSTEM] {content}")
        elif role == "assistant":
            context_parts.append(f"[Previous assistant response] {content}")
    context_parts = system_parts + context_parts

    if not last_user:
        return ""

    if context_parts and len(messages) > 1:
        ctx = "\n".join(context_parts)
        return SegmentedPrompt(
            [
                (
                    SOURCE_INJECTED,
                    f"--- CONTEXT ENTRY BEGIN ---\n{ctx}\n--- CONTEXT ENTRY END ---\n\n"
                    "--- USER MESSAGE BEGIN ---\n",
                ),
                (SOURCE_USER, last_user),
                (SOURCE_INJECTED, "\n--- USER MESSAGE END ---"),
            ]
        )
    return last_user


def _redact(text: str) -> str:
    """Apply defense-in-depth redaction to LLM output."""
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


def _audit_app_unscoped(app: str, key: str) -> None:
    sel().log_api_access(
        caller=app,
        operation="openai_compat.chat",
        outcome="denied",
        source="app_isolation",
        resources=f"slot={key}",
        error="app cannot access unscoped slots",
    )


def _app_unscoped() -> web.Response:
    return web.json_response(
        {"error": {"message": "app cannot reach unscoped slots", "type": "forbidden"}}, status=403
    )


def _name_refused(app: str) -> web.Response:
    """The answer for a name that holds a credential and is no open chat of the caller's."""
    refusal = chat_names.refuse("openai_compat.chat", app, openai=True)
    return _app_unscoped() if app else refusal


def _still_loading_response() -> web.Response:
    """The caller named a tab of its own that the startup restore has yet to bring."""
    error = {
        "message": "Session is still loading",
        "type": "invalid_request_error",
        "code": "session_loading",
    }
    return web.json_response(
        {"error": error, "code": "session_loading"}, status=409, headers=tab_waits.ASK_AGAIN
    )


def _stopped_response(stopped: owed_tabs.StoppedBeforeStart) -> web.Response:
    """The tab was stopped while the prompt waited for it."""
    code = "stopped_before_start"
    error = {"message": str(stopped), "type": "invalid_request_error", "code": code}
    return web.json_response({"error": error, "code": code}, status=409)


def _foreign_slot_response() -> web.Response:
    """The one 403 for a slot the app may not drive.

    Another app's slot and the app's own slot linked to a conversation it has no
    claim on answer with this same body, so the reply does not tell an app which
    of its slots carry a link.
    """
    return web.json_response(
        {
            "error": {
                "message": "slot owned by another app",
                "type": "forbidden",
                "code": "slot_owned_by_another_app",
            },
            "code": "slot_owned_by_another_app",
        },
        status=403,
    )


def _slot_busy_response(request: web.Request, slot_id: str) -> web.Response:
    """The 409 for a slot whose turn is already running."""
    sel().log_api_access(
        caller=request.remote or "",
        operation="openai_compat.chat",
        outcome="denied",
        source="openai_compat",
        resources=f"slot={slot_id}",
        error="slot busy",
    )
    return web.json_response(
        {
            "error": {
                "message": f"slot {slot_id!r} is busy",
                "type": "slot_busy",
                "code": "slot_busy",
            },
            "code": "slot_busy",
        },
        status=409,
    )


def _session_required_response() -> web.Response:
    """The 403 for a sandboxed internal caller naming no attested session."""
    return web.json_response(
        {
            "error": {
                "message": "this call must name the session it acts for",
                "type": "forbidden",
                "code": "session_required",
            },
            "code": "session_required",
        },
        status=403,
    )


def _app_not_found_response() -> web.Response:
    """The one 404 an app gets for a Bot it may not reach, by thread id or by name."""
    return web.json_response(
        {
            "error": {"message": "not found", "type": "invalid_request_error"},
            "code": "not_found",
        },
        status=404,
    )


async def api_completions(request: web.Request) -> web.StreamResponse:
    """POST /v1/chat/completions — OpenAI-compatible chat endpoint."""
    state: DashboardState = request.app["state"]

    try:
        body = await request.json()
    except Exception:
        return web.json_response(
            {
                "error": {
                    "message": "invalid JSON",
                    "type": "invalid_request_error",
                    "code": "invalid_json",
                },
                "code": "invalid_json",
            },
            status=400,
        )
    from kiro_crew.dashboard.handlers._shared import body_not_object_error

    if body_not_object_error(body) is not None:
        # This route speaks the OpenAI error shape its clients parse, so the
        # refusal keeps that shape. The shared code rides inside it, where an
        # OpenAI client reads it, and at the top level, where every dashboard
        # error carries its machine-readable code.
        return web.json_response(
            {
                "error": {
                    "message": "body must be a JSON object",
                    "type": "invalid_request_error",
                    "code": "body_not_object",
                },
                "code": "body_not_object",
            },
            status=400,
        )

    model = body.get("model")
    messages = body.get("messages", [])
    stream = body.get("stream", False)

    # --- Input validation ---
    # model is required and must be a non-empty string (OpenAI contract)
    if not isinstance(model, str) or not model:
        return web.json_response(
            {
                "error": {
                    "message": "model must be a non-empty string",
                    "type": "invalid_request_error",
                }
            },
            status=400,
        )

    if not isinstance(messages, list) or not messages:
        return web.json_response(
            {
                "error": {
                    "message": "messages must be a non-empty array",
                    "type": "invalid_request_error",
                }
            },
            status=400,
        )
    if len(messages) > _MAX_MESSAGES:
        return web.json_response(
            {
                "error": {
                    "message": f"too many messages (max {_MAX_MESSAGES})",
                    "type": "invalid_request_error",
                }
            },
            status=400,
        )
    for msg in messages:
        if not isinstance(msg, dict):
            return web.json_response(
                {
                    "error": {
                        "message": "each message must be an object",
                        "type": "invalid_request_error",
                    }
                },
                status=400,
            )
        # Reject unsupported roles loudly (tool/function). A list or object role
        # is unsupported too; it cannot be looked up in the set below.
        role = msg.get("role", "user")
        if isinstance(role, (list, dict)) or role in _UNSUPPORTED_ROLES:
            shown = role if isinstance(role, str) else f"<{type(role).__name__}>"
            return web.json_response(
                {
                    "error": {
                        "message": f"role {shown!r} not supported",
                        "type": "invalid_request_error",
                    }
                },
                status=400,
            )
        # Reject non-text multimodal content
        content = msg.get("content")
        if isinstance(content, list):
            non_text = [p for p in content if isinstance(p, dict) and p.get("type") != "text"]
            if non_text:
                return web.json_response(
                    {
                        "error": {
                            "message": "multimodal content not supported",
                            "type": "invalid_request_error",
                        }
                    },
                    status=400,
                )

    agent = model

    prompt = _flatten_messages(messages)
    if not prompt:
        return web.json_response(
            {"error": {"message": "no user message found", "type": "invalid_request_error"}},
            status=400,
        )
    encoded = _utf8_or_none(prompt)
    if encoded is None:
        return web.json_response(
            {
                "error": {
                    "message": "prompt must be valid Unicode text",
                    "type": "invalid_request_error",
                    "code": "content_not_encodable",
                },
                "code": "content_not_encodable",
            },
            status=400,
        )
    if len(encoded) > _MAX_PROMPT_BYTES:
        return web.json_response(
            {"error": {"message": "prompt too large", "type": "invalid_request_error"}},
            status=413,
        )

    # id field targets an existing slot/conversation; omit for ephemeral
    slot_id = body.get("id", "")
    if slot_id and not isinstance(slot_id, str):
        return web.json_response(
            {"error": {"message": "id must be a string", "type": "invalid_request_error"}},
            status=400,
        )
    # The secret alone does not make a sandboxed process the person: it runs as an
    # agent, and naming no attested session it is refused, as on `POST /api/chat`.
    # Before any slot is created, so a refusal leaves nothing behind.
    sandboxed = await _sandboxed.is_sandboxed_internal_caller(request)
    if sandboxed and await _sandboxed.chat_send_refusal(request) is not None:
        return _session_required_response()
    if slot_id:
        app = request.get("app", "")
        try:
            slot_id = await chat_names.usable(state, slot_id, app, own=True)
        except owed_tabs.ChatStillLoading:
            return _still_loading_response()
        except owed_tabs.StoppedBeforeStart as stopped:
            return _stopped_response(stopped)
        if not slot_id:
            return _name_refused(app)
    # What such an agent sends is no more the owner's crew's than the turn it runs in.
    outside = sandboxed and sender_is_outside(state, await _sandboxed.attested_session(request))
    normalized_slot_id = _normalize_slot_key(slot_id) if slot_id else ""
    if request.get("app", "") and normalized_slot_id.casefold().startswith(
        members_mod.DM_SLOT_KEY_PREFIX
    ):
        sel().log_api_access(
            caller=request.get("app", ""),
            operation="openai_compat.chat",
            outcome="denied",
            source="app_isolation",
            resources=f"slot={normalized_slot_id}",
            error="app cannot access member slots",
        )
        return _app_not_found_response()
    # Before anything reads the slot: a saved tab the startup restore still owes is waited
    # for, or its caller is told that it is still loading. An app waits only for a chat whose
    # own line names it. It can never mint a slot here (the fresh slot has no app), so every
    # other name, saved or not, is refused below alike.
    if slot_id and normalized_slot_id not in state._slots:
        outcome = await tab_waits.wait_for_chat(
            state,
            normalized_slot_id,
            owed_tabs.SEND_WAIT_SECONDS,
            app=request.get("app", ""),
            act="message",
        )
        if outcome == owed_tabs.LOADING:
            return _still_loading_response()
        if outcome == owed_tabs.STOPPED:
            return _stopped_response(owed_tabs.StoppedBeforeStart())
    existing_member_slot = None
    if slot_id:
        existing = state._slots.get(normalized_slot_id)
        if existing and existing.mode == members_mod.DM_SLOT_MODE:
            existing_member_slot = existing
    if existing_member_slot is not None and not members_mod.is_dispatchable_member_name(
        existing_member_slot.agent
    ):
        sel().log_api_access(
            caller=request.remote or "",
            operation="openai_compat.chat",
            outcome="denied",
            source="member_pin",
            resources=f"slot={existing_member_slot.key}",
            error="stored member pin is not dispatchable",
        )
        return web.json_response(
            {
                "error": {
                    "message": "this thread's crew name cannot be dispatched",
                    "type": "invalid_request_error",
                    "code": "member_pin_mismatch",
                },
                "code": "member_pin_mismatch",
            },
            status=409,
        )
    if slot_id and not _AGENT_NAME_RE.fullmatch(slot_id) and existing_member_slot is None:
        return web.json_response(
            {"error": {"message": "invalid id (slot name)", "type": "invalid_request_error"}},
            status=400,
        )
    member_pin_match = members_mod.member_pin_matches(
        getattr(existing_member_slot, "mode", None),
        getattr(existing_member_slot, "agent", None),
        agent,
    )
    if (
        not is_registered_agent_name(agent)
        and not member_pin_match
        # A configured free-form member name is a valid ``model``; an off-grammar
        # string that is not a member is refused before any slot is created.
        and not await asyncio.to_thread(members_mod.is_configured_dispatchable_member, agent)
    ):
        return web.json_response(
            {"error": {"message": "invalid model/agent name", "type": "invalid_request_error"}},
            status=400,
        )
    # Owning a session is not being given a Bot: for an app, ``model`` names an
    # agent of the app's own. The same 404 as a Bot's thread id above, answered
    # before any slot is read or made. The namespace is the one the app's own
    # slot is stamped in, so a template that shares a Bot's name still runs.
    caller_app = request.get("app", "") or ""
    own_slot = state._slots.get(normalized_slot_id) if caller_app and slot_id else None
    owned = app_owns_slot(caller_app, own_slot)
    if await app_names_bot(
        caller_app,
        agent,
        getattr(own_slot, "agent_kind", "") if owned else "",
        "openai_compat.chat",
        normalized_slot_id,
        stamped_agent=getattr(own_slot, "agent", "") if owned else "",
    ):
        return _app_not_found_response()
    completion_id = _make_id()

    if slot_id:
        # A thread restored as a sidebar row loads its window here, with the
        # read off the loop, before the turn below appends to it; the slot is
        # looked up again after the await.
        if (_pending := state._slots.get(_normalize_slot_key(slot_id))) is not None:
            await load_window_off_loop(_pending)
        # Membership must be checked on the canonical (filename-charset) key —
        # get_or_create_slot folds unsafe chars, so a raw slot_id may map to an
        # existing slot even when the raw string is absent from _slots.
        freshly_created = _normalize_slot_key(slot_id) not in state._slots
        if freshly_created and slot_id.reuse_only:  # its chat closed meanwhile
            return _name_refused(request.get("app", ""))
        try:
            slot = state.get_or_create_slot(slot_id)
        except ValueError as exc:
            request_app = request.get("app", "")
            live = state._slots.get(normalized_slot_id)
            if request_app and not app_owns_slot(request_app, live):
                # A slot made here would be no app's, so the app gets the answer it gets for
                # any name it holds no chat under: which names are saved chats still coming
                # back after a restart is not its to know. For its own chat, still being
                # built, it is told to ask again.
                _audit_app_unscoped(request_app, normalized_slot_id)
                return _app_unscoped()
            # The constructor's refusals (member-* key reservation,
            # memory-mode mismatch) map to a 409 in the OpenAI error shape —
            # the same translation the send and slot-create paths perform.
            return web.json_response(
                {
                    "error": {
                        "message": str(exc),
                        "type": "invalid_request_error",
                        "code": "member_slot_reserved",
                    },
                    # The OpenAI wire shape nests code inside `error`; the
                    # top-level duplicate is the dashboard/i18n contract
                    # (test_error_code_contract reads the top-level dict).
                    "code": "member_slot_reserved",
                },
                status=409,
            )
        # Busy check — prevent concurrent writes to the same slot.
        if slot.running is True:
            return _slot_busy_response(request, slot_id)
        # Member DM threads are pinned to their crew — the specific refusal
        # (with its machine-readable code) must fire BEFORE the generic
        # mismatch below, or a member mismatch surfaces as an ordinary
        # conflict and the pin is invisible to the caller.
        if slot.mode == "member" and agent and agent != slot.agent:
            sel().log_api_access(
                caller=request.remote or "",
                operation="openai_compat.chat",
                outcome="denied",
                source="member_pin",
                resources=f"slot={slot_id} agent={agent}",
                error=f"member thread pinned to {slot.agent}",
            )
            return web.json_response(
                {
                    "error": {
                        "message": "member thread agent is pinned",
                        "type": "invalid_request_error",
                        "code": "member_thread_agent_pinned",
                    },
                    # Top-level duplicate: the dashboard/i18n error-code
                    # contract reads the top-level dict; OpenAI clients read
                    # error.code.
                    "code": "member_thread_agent_pinned",
                },
                status=409,
            )
        if slot.mode == "member":
            _member_cfg = await asyncio.to_thread(KiroCrewConfig.load)
            if slot.agent not in _member_cfg.agents:
                sel().log_api_access(
                    caller=request.remote or "",
                    operation="openai_compat.chat",
                    outcome="denied",
                    source="member_pin",
                    resources=f"slot={slot_id}",
                    error=f"registry no longer names {slot.agent}",
                )
                return web.json_response(
                    {
                        "error": {
                            "message": "this thread's crew no longer exists",
                            "type": "invalid_request_error",
                            "code": "member_pin_mismatch",
                        },
                        "code": "member_pin_mismatch",
                    },
                    status=409,
                )
            if slot.key.startswith(members_mod.DM_SLOT_KEY_PREFIX):
                _send_binding = await asyncio.to_thread(
                    members_mod.read_dm_binding_for_slot, slot.key
                )
                if _send_binding is None or _send_binding.get("member", "") != slot.agent:
                    sel().log_api_access(
                        caller=request.remote or "",
                        operation="openai_compat.chat",
                        outcome="denied",
                        source="member_pin",
                        resources=f"slot={slot_id}",
                        error="member binding missing or mismatched",
                    )
                    return web.json_response(
                        {
                            "error": {
                                "message": "this thread's binding is missing or no longer matches",
                                "type": "invalid_request_error",
                                "code": "member_binding_missing",
                            },
                            "code": "member_binding_missing",
                        },
                        status=409,
                    )
        # Agent mismatch — deny when slot has an agent and caller supplies a different one
        if slot.agent and slot.agent != agent:
            sel().log_api_access(
                caller=request.remote or "",
                operation="openai_compat.chat",
                outcome="denied",
                source="openai_compat",
                resources=f"slot={slot_id} agent={agent}",
                error=f"slot agent mismatch (slot has {slot.agent})",
            )
            return web.json_response(
                {"error": {"message": "slot agent mismatch", "type": "conflict"}},
                status=409,
            )
    else:
        # App-scoped callers cannot create ephemeral slots (they'd always be
        # unscoped, triggering the 403 below). Reject early to avoid leaking
        # a slot that will immediately be discarded.
        request_app = request.get("app", "")
        if request_app:
            sel().log_api_access(
                caller=request_app,
                operation="openai_compat.chat",
                outcome="denied",
                source="app_isolation",
                resources="ephemeral",
                error="app cannot create ephemeral unscoped slots",
            )
            return _app_unscoped()
        slot_name = chat_names.ClearedName(f"oai-{completion_id}")
        freshly_created = True
        # A person's new chat runs in its Bot's workspace. A caller that is not signed in
        # as one (the internal secret, whatever holds it) keeps the default one.
        place = "default" if request.get("internal_auth") is True else None
        slot = state.get_or_create_slot(slot_name, workspace=place)
        # One request's slot, popped when it returns: nobody views its card.
        slot._dashboard_card_exempt = True

    # App-Kit ownership enforcement — mirror chat_handlers.api_chat
    # Non-app callers (dashboard, CLI) have no app identity and skip this check,
    # as on /api/chat. mixed_internal_paths admits an X-Internal-Secret caller and
    # a dashboard session alike; the per-slot checkpoint decides the session
    # first (slot_ownership.PERSON_CHECKPOINT_ROUTES): only the owner or an
    # admitted teammate reaches this handler.
    # Note: app_middleware only runs for app-scoped paths; for mixed_internal_paths
    # callers (dashboard, CLI, curl), request["app"] is "" or unset — treat as non-app.
    request_app = request.get("app", "") or ""
    is_dashboard_caller = request_app == ""
    if not is_dashboard_caller:
        if not slot._app:
            _audit_app_unscoped(request_app, slot.key)
            if slot_id and freshly_created:
                state._slots.pop(slot.key, None)
            return _app_unscoped()
        if request_app != slot._app:
            sel().log_api_access(
                caller=request_app,
                operation="openai_compat.chat",
                outcome="denied",
                source="app_isolation",
                resources=f"slot={slot.key}",
                error="app does not own this slot",
            )
            if slot_id and freshly_created:
                state._slots.pop(slot.key, None)
            return _foreign_slot_response()
        # Owning the slot is not owning the conversation it runs on: a slot linked
        # to a channel thread, or an unbound channel-origin slot, would take this
        # turn into a session and transcript the app has no claim on. Same test as
        # the per-slot checkpoint, and the same body as another app's slot, so the
        # answer does not tell the app which of its slots carry a link.
        if not app_owns_slot_session(request_app, slot):
            sel().log_api_access(
                caller=request_app,
                operation="openai_compat.chat",
                outcome="denied",
                source="app_isolation",
                resources=f"slot={slot.key}",
                error="app does not own the session or transcript this slot uses",
            )
            return _foreign_slot_response()

    # A relay archive is read-only. Reaching the local dispatch chokepoint
    # (`_run_chat`) would append the prompt and emit a WS-only `chat_done`,
    # leaving this HTTP caller waiting on a turn that never runs. A cron run's
    # transcript the History resume marked read-only ends at the same
    # chokepoint, so it is refused here too, with its own code. Refused BEFORE
    # any mutation, and AFTER the app-ownership checks above so a foreign app
    # cannot tell a read-only slot apart from one it cannot reach via the 409.
    # A slot this request created, the ephemeral one included, is never
    # read-only, so this only rejects an existing one.
    cron_run = is_cron_run_read_only(slot)
    if cron_run or is_relay_archive(slot):
        code, message = (
            (CRON_RUN_READ_ONLY_CODE, CRON_RUN_READ_ONLY_ERROR)
            if cron_run
            else (RELAY_ARCHIVE_CODE, RELAY_ARCHIVE_ERROR)
        )
        sel().log_api_access(
            caller=request.remote or "",
            operation="openai_compat.chat",
            outcome="denied",
            source="openai_compat",
            resources=f"slot={slot_id}",
            error=(
                "cron run transcript is read-only" if cron_run else "relay archive is read-only"
            ),
        )
        return web.json_response(
            {
                "error": {
                    "message": message,
                    "type": "invalid_request_error",
                    "code": code,
                },
                "code": code,
            },
            status=409,
        )

    # Unlike the dashboard, this endpoint has no transcript the caller reads. A
    # turn that ends on its `error` card answers the generic `turn_failed`
    # (`_TurnOutcome`). When the turn runs on a harness that signs in through
    # kiro-cli, a missing kiro-cli sign-in is refused here first, so the caller
    # gets the code that names its fix. Any other harness is its own sign-in
    # authority, as for a send. Asked only after the caller is authorized for
    # the slot, so the answer says nothing about a slot it cannot reach.
    if await rerun_signs_in_via_kiro_cli(state.sessions, slot, reuses_live=True):
        # The session this turn runs on names its harness; the KAS engine bundle
        # and a Crew-owned relay are served by Crew's own sign-in, not kiro-cli's.
        harness_turn, turn_session = turn_gate_target(state, slot.key)
        blocked = await reject_if_kiro_unverified(
            request,
            harness_turn=harness_turn,
            session_key=turn_session,
            rewrites_history=False,
        )
        if blocked is not None:
            if freshly_created:
                # The probe awaited: a slot another request took up stays.
                _retract_failed_newborn(state, slot)
            message = "Kiro CLI setup or sign-in is required before starting a session."
            code = "kiro_prerequisite_required"
            gate_body = json.loads(blocked.text or "{}")
            if gate_body.get("code") == KAS_TURN_REFUSED_CODE:
                # Crew's own sign-in refused this KAS turn: kiro-cli cannot clear it,
                # so the caller gets the gate's own remedy, not kiro-cli's.
                message, code = gate_body["error"], KAS_TURN_REFUSED_CODE
            return web.json_response(
                {"error": {"message": message, "type": "service_unavailable_error", "code": code}},
                status=503,
            )
    # The checks above can yield: the slot may have been closed, replaced, or
    # taken by another turn meanwhile. Nothing below awaits before dispatch.
    if state._slots.get(slot.key) is not slot or slot.is_closing:
        return web.json_response(
            {
                "error": {"message": "not found", "type": "invalid_request_error"},
                "code": "not_found",
            },
            status=404,
        )
    if slot.running is True:
        return _slot_busy_response(request, slot_id or slot.key)

    # Drain what prior turns left pending; a still-attached reader keeps its end.
    stream_epoch = drain_stale_pending(slot)

    if agent:
        if slot.mode == "member" and agent != slot.agent:
            # Member DM threads are pinned to their crew. Only an EXISTING slot
            # can be in member mode (a slot this request just created carries
            # the caller's own mode), so no freshly_created cleanup applies.
            sel().log_api_access(
                caller=request.remote or "",
                operation="openai_compat.chat",
                outcome="denied",
                source="member_pin",
                resources=f"slot={slot.key} agent={agent}",
                error=f"member thread pinned to {slot.agent}",
            )
            return web.json_response(
                {
                    "error": {
                        "message": "member thread agent is pinned",
                        "type": "invalid_request_error",
                        "code": "member_thread_agent_pinned",
                    },
                    # Top-level duplicate: the dashboard/i18n error-code
                    # contract reads the top-level dict; OpenAI clients read
                    # error.code.
                    "code": "member_thread_agent_pinned",
                },
                status=409,
            )
        if getattr(slot, "_slack_linked", False) and getattr(slot, "_slack_channel", ""):
            from kiro_crew.slack.handler import channel_agent_mismatch

            if (
                channel_agent_mismatch(
                    slot._slack_channel, str(agent), str(getattr(slot, "agent_kind", "") or "")
                )
                is not None
            ):
                sel().log_api_access(
                    caller=request.remote or "",
                    operation="openai_compat.chat",
                    outcome="denied",
                    source="channel_agent_pinned",
                    resources=f"slot={slot.key}",
                    error="slot is linked to a Slack channel served by another agent",
                )
                return web.json_response(
                    {
                        "error": {
                            "message": "this session is linked to a Slack channel served by"
                            " another agent",
                            "type": "invalid_request_error",
                            "code": "channel_agent_pinned",
                        },
                        "code": "channel_agent_pinned",
                    },
                    status=409,
                )
        slot.agent = agent
    # A hold a restart restored into this idle slot is owed to this turn.
    flush_restored_hold(slot, logger=logger)
    # A row that holds the request's history is marked, so a regenerate of its
    # answer sends that text as context, not as the person's own words. When a
    # person sent the request, that regenerate keeps the authority over session
    # directives its first run has; a sandboxed agent's request never had it. The
    # row keeps the request's last user message too, which that regenerate reads
    # for skills, as the first run does.
    persons_request = is_dashboard_caller and not sandboxed
    row_meta: dict[str, bool | str] | None = None
    if isinstance(prompt, SegmentedPrompt):
        row_meta = {TEXT_INJECTED_META_KEY: True}
        if (last_user := sole_user_segment(prompt)) is not None:
            row_meta[CARRIED_USER_SEGMENT_META_KEY] = last_user
        if persons_request:
            row_meta[PERSON_REQUEST_META_KEY] = True
    if sandboxed:
        # The agent is named on its row whatever the request's shape, as on
        # `POST /api/chat`, so a regenerate of a one-message request keeps the
        # agent's limits too.
        row_meta = {**(row_meta or {}), TURN_ACTOR_META_KEY: "crew"}
    if freshly_created:
        # A slot of this request alone: no chat shows it, so the row goes nowhere live.
        slot.append("user", prompt, "msg msg-u", meta=row_meta)
    else:
        # A named chat may be open, and the caller is a program, not its composer: the
        # row is sent now, with the display redaction (it can repeat model output).
        append_and_surface(
            state,
            slot,
            "user",
            prompt,
            "msg msg-u",
            meta=row_meta,
            broadcast_user=True,
            display_redacted=True,
        )

    # SEL audit for tool invocation visibility
    sel().log_api_access(
        caller=request.remote or "",
        operation="openai_compat.chat",
        outcome="allowed",
        source="openai_compat",
        resources=f"slot={slot.key} agent={agent}",
    )

    # Both response shapes below consume `slot._pending` as their delivery
    # queue, and neither sets `_has_reader` (that flag also suppresses the
    # global message broadcast, which an app-owned slot still wants). Claim the
    # queue BEFORE the turn is dispatched: the first `await` inside the response
    # helpers lets the turn run, so a scope opened there would leave a window in
    # which a turn-end release could discard tokens this reader owes its client.
    with stream_reader(slot, stream_epoch):
        # The caller is authorized and the turn is about to start: join its trace
        # when asked to (tracing/inbound.py). "" when off, invalid or tracing is off.
        traceparent = trace_inbound.begin(request.headers)
        # Launch the chat, bounded by the standard chat-turn ceiling. A fixed
        # 300s cap here would race COMPACT_WAIT_TIMEOUT_SECS: a /compact prompt
        # phase plus the full compaction wait always exceeds it, so the outer
        # cancel would surface as an HTTP 500 instead of the graceful
        # compaction-timeout result.
        task = asyncio.create_task(
            asyncio.wait_for(
                _run_chat(
                    state,
                    slot,
                    prompt,
                    _directive_user_origin=is_dashboard_caller and not sandboxed,
                    # The owner's own request, never a teammate's or a bare secret's: the
                    # chat's Trust or YOLO answers no other person's turn.
                    _directive_owner_origin=(
                        persons_request and is_host_owner_dashboard_request(request)
                    ),
                    # A teammate's request carries its own mark: the turn's entry holds
                    # the owner's turn rights for it only in a session.
                    _directive_teammate_origin=sender_of(request) if persons_request else (),
                    _outside_text=outside,
                    # The prompt is the flattened conversation, not one typed
                    # message: it never starts a KAS MCP sign-in.
                    _message_is_typed=False,
                    # Named for the same reason ``api_chat`` names it: the actor
                    # resolver's fallback is ``user``, so a dispatch that OBSERVED
                    # an app and stayed silent records a person who never typed
                    # anything -- and every consumer that asks "is a human
                    # watching this turn" then gets the wrong answer. ``""`` is the
                    # parameter's own default and reads as "not named", so a
                    # dashboard caller is unchanged.
                    _turn_actor="app" if request_app else ("crew" if sandboxed else ""),
                ),
                timeout=chat_turn_timeout_secs(),
            )
        )
        slot.task = task
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
        # The slot reads running now; push it, as the dashboard send does.
        # The suspend block logs a failing flush, so it cannot fail the request.
        with state.suspend_slots_push():
            state.push_slots_update()

        created = int(time.time())
        ephemeral = not slot_id

        if stream:
            return await _stream_response(
                request,
                state,
                slot,
                completion_id,
                model,
                created,
                ephemeral,
                traceparent,
                epoch=stream_epoch,
            )
        else:
            blocking = await _blocking_response(
                state, slot, completion_id, model, created, ephemeral, epoch=stream_epoch
            )
            if traceparent:
                blocking.headers["traceparent"] = traceparent
            return blocking


_SERVER_ERROR = {"error": {"message": "internal error", "type": "server_error"}}


#: The ``code`` of a completion whose turn ended on its own error row.
_TURN_FAILED_CODE = "turn_failed"


class _TurnOutcome:
    """Whether the rows read so far end the turn on an error, and which one.

    A turn that cannot run still ends its cycle with a ``done`` row, which on
    its own reads as an empty successful reply. Its failure is the ``error``
    row the turn appended (the card the dashboard shows), so the readers below
    feed every row through :meth:`observe` and answer the failure at ``done``.

    An error row ends the turn unless reply text follows it: a retry notice
    (``meta.kind == TRANSIENT_RETRY_KIND``) is not a failure, and an error the
    turn recovered from is followed by the reply it went on to give. A row
    from a turn that failed before it started (``meta.turn_failed``) holds,
    whatever the queue behind it answers.
    """

    __slots__ = ("reason", "_pinned")

    def __init__(self) -> None:
        self.reason: str | None = None
        self._pinned = False

    def observe(self, msg: dict[str, Any]) -> None:
        role = msg.get("role")
        meta = msg.get("meta")
        meta = meta if isinstance(meta, dict) else {}
        if role == "error":
            if meta.get("kind") == TRANSIENT_RETRY_KIND:
                return
            self.reason = _redact(str(msg.get("content") or "")).strip() or "the turn failed"
            self._pinned = self._pinned or bool(meta.get(TURN_FAILED_META))
        elif role in ("assistant", "chunk") and msg.get("content") and not self._pinned:
            self.reason = None


def _turn_failed_body(reason: str) -> dict[str, Any]:
    """The OpenAI-shaped error for a turn that ended on its error row *reason*."""
    return {
        "error": {"message": reason, "type": "server_error", "code": _TURN_FAILED_CODE},
        "code": _TURN_FAILED_CODE,
    }


async def _stream_server_error(
    request: web.Request, resp: web.StreamResponse, body: dict[str, Any] = _SERVER_ERROR
) -> web.StreamResponse:
    """End an SSE completion with an error frame (*body*) and ``[DONE]``."""
    await write_sse_or_abort(request, resp, f"data: {json.dumps(body)}\n\n".encode())
    await write_sse_or_abort(request, resp, b"data: [DONE]\n\n")
    return resp


async def _stream_response(
    request: web.Request,
    state: DashboardState,
    slot: Any,
    completion_id: str,
    model: str,
    created: int,
    ephemeral: bool,
    traceparent: str = "",
    *,
    epoch: int | None = None,
) -> web.StreamResponse:
    """Stream SSE in OpenAI format; *epoch* is the stream's (``drain_stale_pending``)."""
    epoch = slot._stream_epoch if epoch is None else epoch
    resp = web.StreamResponse()
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    if traceparent:
        resp.headers["traceparent"] = traceparent
    await resp.prepare(request)

    try:
        _redact_buffer = ""
        _last_emitted_len = 0
        outcome = _TurnOutcome()
        while True:
            pending = stream_frames(slot, epoch)
            for msg in pending:
                outcome.observe(msg)
                if msg.get("cls") == "done":
                    # Flush remaining buffer
                    if _redact_buffer:
                        final = _redact(_redact_buffer)
                        remainder = final[_last_emitted_len:]
                        if remainder:
                            chunk = {
                                "id": completion_id,
                                "object": _OPENAI_OBJECT_CHUNK,
                                "created": created,
                                "model": model,
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {"role": "assistant", "content": remainder},
                                        "finish_reason": None,
                                    }
                                ],
                            }
                            await write_sse_or_abort(
                                request, resp, f"data: {json.dumps(chunk)}\n\n".encode()
                            )
                    if outcome.reason is not None:
                        # No ``finish_reason: stop``: the turn did not finish.
                        return await _stream_server_error(
                            request, resp, _turn_failed_body(outcome.reason)
                        )
                    chunk = {
                        "id": completion_id,
                        "object": _OPENAI_OBJECT_CHUNK,
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    }
                    await write_sse_or_abort(
                        request, resp, f"data: {json.dumps(chunk)}\n\n".encode()
                    )
                    await write_sse_or_abort(request, resp, b"data: [DONE]\n\n")
                    return resp

                # Stream assistant and chunk roles (token-level streaming)
                if msg.get("role") not in ("assistant", "chunk"):
                    continue
                content = msg.get("content") or ""
                if not content:
                    continue

                # Buffered redaction: accumulate, redact full buffer, emit safe prefix
                _redact_buffer += content
                redacted = _redact(_redact_buffer)
                safe_end = max(_last_emitted_len, len(redacted) - _REDACT_MARGIN)
                delta = redacted[_last_emitted_len:safe_end]
                _last_emitted_len = safe_end
                if not delta:
                    continue

                chunk = {
                    "id": completion_id,
                    "object": _OPENAI_OBJECT_CHUNK,
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": delta},
                            "finish_reason": None,
                        }
                    ],
                }
                await write_sse_or_abort(request, resp, f"data: {json.dumps(chunk)}\n\n".encode())

            # Detect task failure — prevents infinite loop
            if slot.task and slot.task.done():
                try:
                    slot.task.result()
                except BaseException as exc:
                    logger.warning("chat task failed: %s", exc)
                    return await _stream_server_error(request, resp)

            try:
                await asyncio.wait_for(stream_wait(slot, epoch), timeout=30)
            except asyncio.TimeoutError:
                await write_sse_or_abort(request, resp, b": keepalive\n\n")
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        if ephemeral:
            state._slots.pop(slot.key, None)
            # Publishes the smaller set, so tabs re-read Older Sessions for the transcript.
            _sync_dashboard_slots(state)
            if slot.task and not slot.task.done():
                slot.task.cancel()
    return resp


async def _blocking_response(
    state: DashboardState,
    slot: Any,
    completion_id: str,
    model: str,
    created: int,
    ephemeral: bool,
    *,
    epoch: int | None = None,
) -> web.Response:
    """Wait for full completion and return a single JSON response.

    *epoch* is the reader's, as ``_stream_response`` takes it.

    Note: ``usage`` is hardcoded to zero — KiroCrew does not expose token
    counts at the slot layer.
    """
    epoch = slot._stream_epoch if epoch is None else epoch
    collected: list[str] = []
    outcome = _TurnOutcome()

    try:
        while True:
            pending = stream_frames(slot, epoch)
            for msg in pending:
                outcome.observe(msg)
                if msg.get("cls") == "done" and outcome.reason is not None:
                    return web.json_response(
                        {
                            "error": {
                                "message": outcome.reason,
                                "type": "server_error",
                                "code": _TURN_FAILED_CODE,
                            },
                            "code": _TURN_FAILED_CODE,
                        },
                        status=502,
                    )
                if msg.get("cls") == "done":
                    content = _redact("".join(collected))
                    return web.json_response(
                        {
                            "id": completion_id,
                            "object": _OPENAI_OBJECT_CHAT,
                            "created": created,
                            "model": model,
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": content},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 0,
                                "completion_tokens": 0,
                                "total_tokens": 0,
                            },
                        }
                    )
                if msg.get("role") == "chunk":
                    collected.append(msg.get("content", ""))
                elif msg.get("role") == "assistant" and not collected:
                    collected.append(msg.get("content", ""))

            # Detect task failure — prevents infinite loop
            if slot.task and slot.task.done():
                try:
                    slot.task.result()
                except BaseException as exc:
                    logger.warning("chat task failed: %s", exc)
                    return web.json_response(
                        {
                            "error": {
                                "message": "internal error",
                                "type": "server_error",
                                "code": "server_error",
                            },
                            "code": "server_error",
                        },
                        status=500,
                    )

            try:
                await asyncio.wait_for(stream_wait(slot, epoch), timeout=30)
            except asyncio.TimeoutError:
                pass
    finally:
        if ephemeral:
            state._slots.pop(slot.key, None)
            # Publishes the smaller set, so tabs re-read Older Sessions for the transcript.
            _sync_dashboard_slots(state)
            if slot.task and not slot.task.done():
                slot.task.cancel()
