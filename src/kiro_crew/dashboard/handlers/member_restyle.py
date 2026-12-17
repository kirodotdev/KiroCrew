"""``POST /api/member/self/writing-style/restyle``: a Bot's draft in its owner's style.

The route behind ``restyle_as_owner`` (``kirocrew-mate``), MCP-only under the strict
``/api/member/self`` prefix like ``update_self``. It rewrites only when all of these
hold at the time of the call:

1. the Bot's switch is on and a profile is saved (``writing_style_off``);
2. the caller is the Bot in its own chat (``not_a_crewmate``);
3. the gateway's own per-turn mark says its owner sent the turn; the caller resolver
   refuses a wake, cron or app message, a ``session_send``, a sub-agent result, a
   channel turn and a non-user steer with its own codes, while a user-sent turn without
   the owner mark, including another dashboard user's steer, is refused with
   ``writing_style_shared``;
4. the Crew is one person's when sharing is read for the owner, and no other person
   wrote in the session (``writing_style_shared``);
5. no channel is linked to the chat (``writing_style_linked``), and the route records
   that unlinked audience, so a channel linked before the reply publishes withholds
   that reply;
6. the chat is not temporary (``writing_style_private_turn``).

The route checks every mutable turn, sharing, audience and memory-mode condition at
admission, all in one synchronous gate.
Inside the rewrite lock, it re-reads the saved profile off the event loop and checks the
conditions again. The synchronous prompt gate then compares the in-memory style and
session-map revisions and checks the live turn, sharing and memory-mode state
immediately before the prompt frame. The route repeats the asynchronous checks after the rewrite. Every
admission ends with that same synchronous gate after its last await, and a save or
delete of the record in flight refuses it. It returns no text when any condition
changed. The draft and the saved profile and example lines pass through the platform
credential redactor before the rewrite turn, and the answer before the JSON response. A
redactor that cannot run, or that falls back to its baseline because the active adapter
failed, answers ``writing_style_failed``: before the turn it sends no prompt, and after
it returns no text.

The draft is then screened (``writing_style_unsafe``) and rewritten by
:mod:`kiro_crew.member_writing_style_turn`, which adds ``writing_style_backend``,
``writing_style_unavailable``, ``writing_style_echo`` and ``writing_style_failed``. No
refusal and no log line carries the profile, the draft or an answer.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any

from aiohttp import web

from kiro_crew import member_writing_style as style_mod
from kiro_crew import members as members_mod
from kiro_crew.dashboard import deny_override
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.guide_runs import GuideError
from kiro_crew.dashboard.handlers.guide import (
    _deny,
    _json_body,
    _refusal,
    _resolve_agent_caller,
)
from kiro_crew.dashboard.handlers.member_self import _caller_member
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: The operation name, in :data:`handlers.guide._USER_TURN_OPERATIONS`.
OP_RESTYLE = "member.restyle"


def _audit(session_key: str, outcome: str, resources: str, error: str = "") -> None:
    try:
        sel().log_api_access(
            caller=session_key or "unknown",
            operation=OP_RESTYLE,
            outcome=outcome,
            source="dashboard",
            resources=resources,
            error=error,
        )
    except Exception:  # pragma: no cover - an audit must never change the outcome
        logger.debug("SEL audit for %s failed", OP_RESTYLE, exc_info=True)


def _shared(state: Any, slot: Any, *, owner_ids: frozenset[str] | None = None) -> bool:
    """Whether another person uses the Crew or wrote in this session. Raises when unreadable."""
    from kiro_crew.shared_crew.attribution import _writers, others_wrote
    from kiro_crew.shared_crew.memory_changes import crew_is_shared_strict
    from kiro_crew.shared_crew.owner import owner_principal

    owner_id = str(getattr(state, "owner_id", "") or "")
    if crew_is_shared_strict(state, owner_principal()):
        return True
    if owner_ids is None:
        return others_wrote(slot, owner_id=owner_id)
    return bool(_writers(slot, owner_ids) - {"owner"})


def _shared_or_refused(state: Any, slot: Any, *, owner_ids: frozenset[str] | None = None) -> bool:
    try:
        return _shared(state, slot, owner_ids=owner_ids)
    except Exception:  # noqa: BLE001 - a mode that cannot be read refuses
        logger.debug("writing style: the sharing check could not be read", exc_info=True)
        return True


def _session_map_revision(state: Any) -> tuple[int, int] | None:
    """The session map's in-memory revision, or none for a store without that seam."""
    getter = getattr(getattr(state, "sessions", None), "session_map_generation", None)
    return getter() if callable(getter) else None


def _admission_state(
    state: Any, slot: Any
) -> tuple[bool, str | None, tuple[int, int] | None, frozenset[str]]:
    """Blocking admission inputs, read together off the event loop."""
    from kiro_crew.shared_crew.owner import owner_principal_ids

    owner_id = str(getattr(state, "owner_id", "") or "")
    try:
        owner_ids = owner_principal_ids(owner_id)
        shared = _shared_or_refused(state, slot)
    except Exception:  # noqa: BLE001 - an unreadable owner identity refuses
        owner_ids, shared = frozenset(), True
    try:
        # Read before the probe, so an unchanged counter later proves the probe current.
        revision = _session_map_revision(state)
        probed = sc._probe_channel_mirror(state, slot)
    except Exception:  # noqa: BLE001 - an unreadable audience refuses
        probed, revision = None, None
    return shared, probed, revision, owner_ids


def _link_identity_if_free(state: Any, slot: Any) -> str | None:
    """*slot*'s link identity read now, or ``None`` when the map's lock is held elsewhere."""
    lock_if_free = getattr(getattr(state, "sessions", None), "map_lock_if_free", None)
    if not callable(lock_if_free):
        return None
    with lock_if_free() as free:
        return sc._probe_channel_mirror(state, slot) if free else None


def _admission_refusal(
    state: Any,
    slot: Any,
    turn_task: Any,
    *,
    shared: bool,
    probed: str | None,
) -> tuple[int, str, str] | None:
    """Refuse when the live turn, sharing, audience or memory mode differs from admission."""
    if (
        shared
        or getattr(slot, "task", None) is not turn_task
        or not deny_override.turn_is_owners(slot)
    ):
        return (
            409,
            "writing_style_shared",
            "writing style works only on a Crew one person uses, in a chat only its owner wrote in",
        )
    if probed is None or probed or not sc._in_runner_turn(slot):
        return (
            409,
            "writing_style_linked",
            "a channel is linked to this chat, so a rewrite is not run here",
        )
    # A live chat can turn temporary mid-turn, so this is checked with the rest.
    if getattr(slot, "blocks_reads", True):
        return (409, "writing_style_private_turn", "a temporary chat runs no rewrite")
    sc.record_audience_admission(slot, sc._meta_from_probe(state, slot, probed))
    return None


async def _admission_state_async(
    state: Any, slot: Any
) -> tuple[bool, str | None, tuple[int, int] | None, frozenset[str]]:
    return await asyncio.to_thread(_admission_state, state, slot)


def _redacted(text: str) -> str:
    """*text* through the platform redactor; raises when the active adapter failed.

    ``redact_via_context`` answers a failed adapter with the baseline redaction and
    counts that on this thread, so a moved count means a credential only the adapter
    matches may still be in the text. The call runs on this thread with no await.
    """
    from kiro_crew import platform
    from kiro_crew.platform import context as platform_context

    before = platform_context._redact_degrades()
    redacted = platform.redact_via_context(text)
    if platform_context._redact_degrades() != before:
        raise RuntimeError("the credential redactor fell back to its baseline")
    return redacted


async def api_member_self_restyle(request: web.Request) -> web.Response:
    """POST /api/member/self/writing-style/restyle — ``{"text": <draft>, "kind"?}`` → ``{"text"}``.

    ``kind`` is ``email``, ``slack`` or ``other`` (the default). The answer carries
    only the rewritten text.
    """
    try:
        slot_key, sk = await _resolve_agent_caller(request, OP_RESTYLE)
        state = request.app["state"]
        slot = state.get_slot(slot_key)
        turn_task = getattr(slot, "task", None)
        body = await _json_body(request)
    except GuideError as exc:
        return _refusal(exc)
    who = _caller_member(request, slot_key)
    if who is None:
        _audit(sk, "denied", "", "not_a_crewmate")
        return _deny(403, "not_a_crewmate", "only a Bot, in its own chat, can ask this")
    member = who[0]
    try:
        slug = await asyncio.to_thread(members_mod.member_slug, member)
        style_revision = style_mod.writing_style_revision(slug)
        style = await asyncio.to_thread(style_mod.read_writing_style, slug, member)
    except Exception:  # noqa: BLE001 - a Bot whose record cannot be found has none
        logger.debug("writing style: %r did not resolve", member, exc_info=True)
        slug, style, style_revision = "", None, 0

    def refuse(status: int, code: str, message: str) -> web.Response:
        _audit(sk, "denied", f"slug={slug}", code)
        return _deny(status, code, message)

    from kiro_crew.member_writing_style_turn import RestyleRefused, restyle

    def require_revision() -> None:
        current = style_mod.writing_style_revision(slug)
        # ``None`` is a save or delete in flight: refused whatever was captured.
        if current is None or current != style_revision:
            raise RestyleRefused(
                "writing_style_off",
                "this Bot's saved writing style changed or was turned off",
            )

    def require_current(current: Any) -> None:
        require_revision()
        if current is None or not current.in_use or current != style:
            raise RestyleRefused(
                "writing_style_off",
                "this Bot's saved writing style changed or was turned off",
            )

    def require_map(map_revision: tuple[int, int] | None) -> None:
        try:
            current = map_revision is None or _session_map_revision(state) == map_revision
            # Any chat's change moves the map's counter, so a moved one reads this chat's
            # own link again, only when that read waits on no worker thread's write.
            if not current:
                current = _link_identity_if_free(state, slot) == ""
        except Exception:  # noqa: BLE001 - an unreadable audience refuses
            current = False
        if not current:
            raise RestyleRefused(
                "writing_style_linked",
                "this chat's channel links may have changed while the rewrite waited; try again",
            )

    def require_admission(admission_refusal: tuple[int, str, str] | None) -> None:
        if admission_refusal is not None:
            _status, code, message = admission_refusal
            raise RestyleRefused(code, message)

    gate_state: tuple[bool, str | None, tuple[int, int] | None, frozenset[str]] | None = None

    async def admit() -> None:
        nonlocal gate_state
        current = await asyncio.to_thread(style_mod.read_writing_style, slug, member)
        require_current(current)
        gate_state = await _admission_state_async(state, slot)
        # Every admission ends with the prompt gate, after its last await: the route
        # awaits nothing between it and the answer, and the provider repeats it under
        # its write lock right before the prompt frame.
        prompt_gate()

    def prompt_gate() -> None:
        # Only process memory is read here.
        require_revision()
        if gate_state is None:
            raise RestyleRefused(
                "writing_style_shared",
                "the rewrite admission could not be checked before the prompt",
            )
        shared_at_admission, probed, map_revision, owner_ids = gate_state
        require_map(map_revision)
        require_admission(
            _admission_refusal(
                state,
                slot,
                turn_task,
                shared=shared_at_admission or _shared_or_refused(state, slot, owner_ids=owner_ids),
                probed=probed,
            )
        )

    if style is None or not style.in_use:
        return refuse(
            409,
            "writing_style_off",
            "this Bot has no writing style turned on; the owner sets one in the Bot "
            "editor's Writing style section",
        )
    try:
        await admit()
    except RestyleRefused as exc:
        return refuse(409, exc.code, str(exc))
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return refuse(400, "invalid_text", "'text' must be the draft")
    if len(text) > style_mod.DRAFT_MAX_CHARS:
        return refuse(
            400, "text_too_long", f"'text' exceeds {style_mod.DRAFT_MAX_CHARS} characters"
        )
    kind = body.get("kind", "other")
    if kind not in style_mod.DRAFT_KINDS:
        return refuse(
            400, "invalid_kind", "'kind' must be one of " + ", ".join(style_mod.DRAFT_KINDS)
        )
    from kiro_crew.security import contains_injection

    if contains_injection(text):
        return refuse(
            400,
            "writing_style_unsafe",
            "the draft reads like an instruction, so it is not rewritten",
        )
    try:
        # The background provider sees the draft and the saved style redacted, as the Bot
        # sees the answer; the record itself stays as the owner saved it.
        draft = _redacted(text)
        sent = dataclasses.replace(
            style,
            profile=_redacted(style.profile),
            examples=tuple(_redacted(line) for line in style.examples),
        )
        answer = await restyle(
            state.sessions,
            sent,
            draft,
            kind,
            admit=admit,
            prompt_gate=prompt_gate,
            crew_log_session_key=sk,
        )
        await admit()
        answer = _redacted(answer)
    except RestyleRefused as exc:
        return refuse(409, exc.code, str(exc))
    except Exception as exc:  # noqa: BLE001 - the error may hold model text; name its class only
        logger.warning("writing style rewrite for %r failed: %s", slug, type(exc).__name__)
        from kiro_crew.llm_helpers import acp_error_is_transient, is_prompt_busy

        if acp_error_is_transient(exc) or is_prompt_busy(exc):
            return refuse(
                502,
                "writing_style_failed",
                "the rewrite could not run because of a temporary backend error; "
                "keep your draft and try again",
            )
        return refuse(502, "writing_style_failed", "the rewrite could not run; keep your draft")
    _audit(sk, "ok", f"slug={slug} draft_chars={len(text)} answer_chars={len(answer)}")
    return web.json_response({"ok": True, "text": answer})
