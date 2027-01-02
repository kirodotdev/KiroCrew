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
   ``writing_style_shared``, as is a turn the end of a workflow run that a channel or
   someone outside started folded into;
4. the Crew is one person's when sharing is read for the owner, and no other person
   wrote in the session (``writing_style_shared``): not in the rows the gateway holds,
   which for a restored chat, or an idle one that released its older rows, are its
   newest 500, and not on the chat's saved participants list, which keeps older
   writers, while a list that cannot be read refuses. One owner test reads both
   (``_someone_else``), so a Tailscale login the config allows is someone else unless
   it is one of the owner's ids; a row a channel server delivered carries no person's
   stamp, so item 5 judges that channel instead;
5. no channel is linked to the chat and no running channel host delivers to it: a
   grant from the Bots page, an entry bound to its session key by hand, or Bot
   Messaging serving the Bot (``writing_style_linked``, one answer:
   ``delivered_chats.delivers_to``), and the route records that unlinked audience when
   it returns a rewrite, so a channel linked before the reply publishes withholds that
   reply;
6. the chat is not temporary (``writing_style_private_turn``).

The route checks every mutable turn, sharing, audience and memory-mode condition at
admission, all in one synchronous gate. Each admission reads the owner's principal and
ids off the event loop, so the gate labels no one.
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
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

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

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.shared_crew.contracts import Principal

logger = logging.getLogger(__name__)

#: The operation name, in :data:`handlers.guide._USER_TURN_OPERATIONS`.
OP_RESTYLE = "member.restyle"


def _audit_write(session_key: str, outcome: str, resources: str, error: str) -> Callable[[], None]:
    def write() -> None:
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

    return write


async def _audit(session_key: str, outcome: str, resources: str, error: str = "") -> None:
    from kiro_crew.sel import sel_is_warm

    write = _audit_write(session_key, outcome, resources, error)
    # A warm log only enqueues. A cold one retries its start, with file reads, on the
    # first write, so that write goes through a thread, off the event loop.
    if sel_is_warm():
        write()
    else:
        await asyncio.to_thread(write)


async def _start_audit_log() -> None:
    """Start a cold audit log off the event loop, so :func:`_audit_answer` only enqueues."""
    from kiro_crew.sel import sel_is_warm

    if not sel_is_warm():
        try:
            await asyncio.to_thread(sel)
        except Exception:  # noqa: BLE001 - an audit must never change the outcome
            logger.debug("the audit log for %s could not start", OP_RESTYLE, exc_info=True)


def _audit_answer(session_key: str, resources: str) -> None:
    """The ``ok`` row, written with no await after the final admission.

    A log :func:`_start_audit_log` started only enqueues it. A log that could not start
    gets it through a thread the route does not wait for, so its retried start reads no
    file on the event loop.
    """
    from kiro_crew.sel import sel_is_warm

    write = _audit_write(session_key, "ok", resources, "")
    if sel_is_warm():
        write()
    else:
        asyncio.get_running_loop().run_in_executor(None, write)


@dataclasses.dataclass(frozen=True)
class _Owner:
    """The owner as the sharing check compares them, read off the event loop at admission.

    Building the owner's principal labels it (``owner.owner_name``), and the label can
    wait on a lock another thread holds across a disk write (``access_set``). No id
    depends on the label, so the synchronous prompt gate compares these instead.
    """

    principal: Principal
    #: ``owner.owner_principal_ids``: every id the owner writes under.
    principal_ids: frozenset[str]
    #: ``crew_mode.operator_ids`` of *principal*: the ids that name the operator.
    operator_ids: frozenset[str]


def _read_owner(owner_id: str) -> _Owner:
    """The owner's principal and ids. Blocking: it labels the owner."""
    from kiro_crew.shared_crew.crew_mode import operator_ids
    from kiro_crew.shared_crew.owner import owner_principal, owner_principal_ids

    principal = owner_principal()
    return _Owner(principal, owner_principal_ids(owner_id), operator_ids(principal, owner_id))


def _someone_else(ids: Iterable[object], owner: _Owner) -> bool:
    """Whether *ids* name anyone but the owner: the one owner test of :func:`_shared`.

    Only ``owner.principal_ids`` are the owner. ``turn_sender.may_hold_teammates`` also
    takes a Tailscale login that ``dashboard.tailscale.allowed_logins`` names for the
    owner while the Shared Crew preview is off, which the held rows do not, so neither
    path asks it.
    """
    return any(person_id not in owner.principal_ids for person_id in ids)


def _shared(state: Any, slot: Any, owner: _Owner) -> bool:
    """Whether another person uses the Crew or wrote in this session. Raises when unreadable.

    Who wrote is read from the authors stamped on the rows held here and from the chat's
    saved participants list, which survives a restart, keeps people whose rows are older
    than the ones held and counts the ones its cap dropped. Reads process memory only:
    *owner* was read off the event loop (:func:`_read_owner`).
    """
    from kiro_crew.shared_crew.attribution import _writers
    from kiro_crew.shared_crew.memory_changes import crew_is_shared_strict
    from kiro_crew.shared_crew.participants import _dropped, ordered

    if crew_is_shared_strict(state, owner.principal, known_operator_ids=owner.operator_ids):
        return True
    # An empty owner set labels no one, so this is every held writer's id.
    if _someone_else(_writers(slot, frozenset()), owner):
        return True
    dropped_ids, dropped_more = _dropped(slot)
    return bool(dropped_ids or dropped_more) or _someone_else(
        (person.get("id") for person in ordered(slot)), owner
    )


def _shared_or_refused(state: Any, slot: Any, owner: _Owner | None) -> bool:
    """:func:`_shared`, answering shared when *owner* could not be read or the mode raises."""
    if owner is None:
        return True
    try:
        return _shared(state, slot, owner)
    except Exception:  # noqa: BLE001 - a mode that cannot be read refuses
        logger.debug("writing style: the sharing check could not be read", exc_info=True)
        return True


def _session_map_revision(state: Any) -> tuple[int, int] | None:
    """The session map's in-memory revision, or none for a store without that seam."""
    getter = getattr(getattr(state, "sessions", None), "session_map_generation", None)
    return getter() if callable(getter) else None


def _admission_state(
    state: Any, slot: Any
) -> tuple[bool, str | None, tuple[int, int] | None, _Owner | None]:
    """Blocking admission inputs, read together off the event loop."""
    owner: _Owner | None
    try:
        owner = _read_owner(str(getattr(state, "owner_id", "") or ""))
    except Exception:  # noqa: BLE001 - an unreadable owner identity refuses
        logger.debug("writing style: the owner's identity could not be read", exc_info=True)
        owner = None
    # The prompt gate gets this as ``shared_at_admission``.
    shared = _shared_or_refused(state, slot, owner)
    try:
        # Read before the probe, so an unchanged counter, read later under the map's lock,
        # proves the probe current.
        revision = _session_map_revision(state)
        probed = sc._probe_channel_mirror(state, slot)
    except Exception:  # noqa: BLE001 - an unreadable audience refuses
        probed, revision = None, None
    return shared, probed, revision, owner


def _still_unlinked(state: Any, slot: Any, map_revision: tuple[int, int] | None) -> bool:
    """Whether *slot*'s chat is still unlinked, read under the map's lock, taken only when free.

    A mutation moves the map's counter after it lands, inside one hold of that lock, so a
    counter read without it can predate a link that is being written. A lock held by
    another thread answers no.
    """
    lock_if_free = getattr(getattr(state, "sessions", None), "map_lock_if_free", None)
    if not callable(lock_if_free):
        return False
    with lock_if_free() as free:
        if not free:
            return False
        if map_revision is not None and _session_map_revision(state) == map_revision:
            return True
        # Any chat's change moves the counter, so a moved one reads this chat's own link.
        return sc._probe_channel_mirror(state, slot) == ""


def _channel_served(slot: Any, slug: str) -> bool:
    """Whether a bot of a running channel host delivers to *slot*'s chat, the chat of the
    Bot whose slug is *slug*, now.

    Such a bot, the Bot's own Slack app from the Bots page, an entry bound to this
    chat's session key by hand, or Bot Messaging's bot for the Bot, which takes its home
    channel's posts, starts a turn here for a person's message, and it writes no link
    :func:`sc._probe_channel_mirror` reads. ``delivered_chats.delivers_to`` is the one
    answer, for every running host, from process memory; one that cannot be read
    answers yes.
    """
    from kiro_crew.channel_host import delivered_chats

    try:
        return delivered_chats.delivers_to(slot.key, slug)
    except Exception:  # noqa: BLE001 - an unreadable answer refuses
        logger.debug(
            "writing style: the channel host's deliveries could not be read", exc_info=True
        )
        return True


def _admission_refusal(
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
        # The end of a workflow run a channel or someone outside started folds into the
        # turn with these marks and leaves its owner mark (``kas_workflows``).
        or any(
            getattr(slot, name, False) is True
            for name in ("_turn_run_from_channel", "_turn_foreign_steered")
        )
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
            "a channel is linked to this chat, so no rewrite is returned here",
        )
    # A live chat can turn temporary mid-turn, so this is checked with the rest.
    if getattr(slot, "blocks_reads", True):
        return (409, "writing_style_private_turn", "a temporary chat gets no rewrite")
    return None


async def _admission_state_async(
    state: Any, slot: Any
) -> tuple[bool, str | None, tuple[int, int] | None, _Owner | None]:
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
        await _audit(sk, "denied", "", "not_a_crewmate")
        return _deny(403, "not_a_crewmate", "only a Bot, in its own chat, can ask this")
    member, thread_store = who
    try:
        slug = await asyncio.to_thread(_thread_member_slug, member, thread_store)
    except members_mod.SelfUpdateError as exc:
        await _audit(sk, "denied", "", exc.code)
        return _deny(403, exc.code, str(exc))
    except Exception:  # noqa: BLE001 - a Bot whose record cannot be found has none
        logger.debug("writing style: %r did not resolve", member, exc_info=True)
        slug = ""
    # The rewrite compares the revision it captures until it answers.
    with style_mod.writing_style_observed(slug):
        return await _restyle_observed(state, slot, turn_task, body, sk, member, slug, thread_store)


async def _refresh_desk_line(state: Any, slug: str) -> None:
    """Flag the Bot's own chat to re-inject its member section. Best-effort.

    As the owner routes flag it after a change (``members_writing_style._refresh_desk_line``):
    the binding read is file and config IO, and the flag's session-map copy waits on the
    map's lock, which a worker can hold across a whole-map write, so both run off the loop.
    """
    try:
        binding = await asyncio.to_thread(members_mod.read_dm_binding, slug)
        if binding is None:
            return
        await asyncio.to_thread(
            state.sessions.mark_needs_reinjection,
            members_mod.member_thread_session_alias(slug, binding.get("memory_store", "")),
        )
    except Exception:  # noqa: BLE001 - the refusal stands either way
        logger.debug("writing style: the desk line was not refreshed", exc_info=True)


def _thread_roster(member: str, thread_store: str) -> KiroCrewConfig:
    """A fresh roster load, refused unless *member*'s row runs on *thread_store*. Blocking file IO.

    The check self-update makes (``members._require_thread_store``): a Bot deleted and
    created again under this name while its thread still ran has another store, so that
    thread does not reach the new Bot's record.
    """
    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

    _invalidate_config_cache()
    cfg = KiroCrewConfig.load()
    members_mod._require_thread_store(cfg.agents.get(member), thread_store)
    return cfg


def _thread_member_slug(member: str, thread_store: str) -> str:
    """*member*'s slug from the roster load :func:`_thread_roster` checks. Blocking file IO."""
    return members_mod.member_slug(member, _thread_roster(member, thread_store))


async def _restyle_observed(
    state: Any,
    slot: Any,
    turn_task: Any,
    body: dict[str, Any],
    sk: str,
    member: str,
    slug: str,
    thread_store: str,
) -> web.Response:
    """:func:`api_member_self_restyle` for *member*, whose record is at *slug* (or ``""``),
    asked from a thread on *thread_store*."""
    style: style_mod.WritingStyle | None = None
    style_revision: int | None = 0
    if slug:
        try:
            style_revision = style_mod.writing_style_revision(slug)
            style = await asyncio.to_thread(style_mod.read_writing_style, slug, member)
        except Exception:  # noqa: BLE001 - a Bot whose record cannot be found has none
            logger.debug("writing style: %r did not resolve", member, exc_info=True)
            slug, style, style_revision = "", None, 0

    async def refuse(status: int, code: str, message: str) -> web.Response:
        await _audit(sk, "denied", f"slug={slug}", code)
        if code == "writing_style_shared" and slug:
            # The desk line that names the tool needs an unshared Crew, so the Bot's
            # next turn reads its member section again, and a Crew that became shared
            # costs one refused call.
            await _refresh_desk_line(state, slug)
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
            current = _still_unlinked(state, slot, map_revision)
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

    gate_state: tuple[bool, str | None, tuple[int, int] | None, _Owner | None] | None = None

    def read_for_admission() -> style_mod.WritingStyle | None:
        current = style_mod.read_writing_style(slug, member)
        # After the last record read, as at the route's start: a Bot made again under this
        # name meanwhile runs on another store.
        try:
            _thread_roster(member, thread_store)
        except members_mod.SelfUpdateError as exc:
            raise RestyleRefused(exc.code, str(exc)) from exc
        return current

    async def admit() -> None:
        nonlocal gate_state
        current = await asyncio.to_thread(read_for_admission)
        require_current(current)
        gate_state = await _admission_state_async(state, slot)
        # Every admission ends with the prompt gate, after its last await, and the
        # provider repeats it under its write lock right before the prompt frame. After
        # the last one the route awaits nothing: the audit log started before it
        # (``_start_audit_log``).
        prompt_gate()

    def prompt_gate() -> None:
        # Only process memory is read here.
        require_revision()
        if gate_state is None:
            raise RestyleRefused(
                "writing_style_shared",
                "the rewrite admission could not be checked before the prompt",
            )
        shared_at_admission, probed, map_revision, owner = gate_state
        require_map(map_revision)
        # Here, so admission, the prompt frame and the check after the answer all ask it.
        if _channel_served(slot, slug):
            raise RestyleRefused(
                "writing_style_linked",
                "a channel server brings other people's messages into this chat, "
                "so no rewrite is returned here",
            )
        require_admission(
            _admission_refusal(
                slot,
                turn_task,
                shared=shared_at_admission or _shared_or_refused(state, slot, owner),
                probed=probed,
            )
        )

    if style is None or not style.in_use:
        return await refuse(
            409,
            "writing_style_off",
            "this Bot has no writing style turned on; the owner sets one in the Bot "
            "editor's Writing style section",
        )
    try:
        await admit()
    except RestyleRefused as exc:
        return await refuse(409, exc.code, str(exc))
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return await refuse(400, "invalid_text", "'text' must be the draft")
    if len(text) > style_mod.DRAFT_MAX_CHARS:
        return await refuse(
            400, "text_too_long", f"'text' exceeds {style_mod.DRAFT_MAX_CHARS} characters"
        )
    kind = body.get("kind", "other")
    if kind not in style_mod.DRAFT_KINDS:
        return await refuse(
            400, "invalid_kind", "'kind' must be one of " + ", ".join(style_mod.DRAFT_KINDS)
        )
    from kiro_crew.security import contains_injection

    if contains_injection(text):
        return await refuse(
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
        # Before the final admission, so nothing after it awaits the audit log.
        await _start_audit_log()
        await admit()
        answer = _redacted(answer)
    except RestyleRefused as exc:
        return await refuse(409, exc.code, str(exc))
    except Exception as exc:  # noqa: BLE001 - the error may hold model text; name its class only
        logger.warning("writing style rewrite for %r failed: %s", slug, type(exc).__name__)
        from kiro_crew.llm_helpers import acp_error_is_transient, is_prompt_busy

        if acp_error_is_transient(exc) or is_prompt_busy(exc):
            # A transient error can end the stream after the prompt was sent, so the text
            # says what came back, not that no rewrite ran.
            return await refuse(
                502,
                "writing_style_failed",
                "no rewritten text came back because of a temporary backend error; "
                "keep your draft and try again",
            )
        return await refuse(
            502, "writing_style_failed", "no rewritten text could be returned; keep your draft"
        )
    # Only an answer records the audience: the unlinked one the final admission judged,
    # with no await since, so a channel linked before the reply publishes withholds it.
    # A refused rewrite returns no text and records none.
    assert gate_state is not None  # a passing admission set it
    sc.record_audience_admission(slot, sc._meta_from_probe(state, slot, gate_state[1]))
    _audit_answer(sk, f"slug={slug} draft_chars={len(text)} answer_chars={len(answer)}")
    return web.json_response({"ok": True, "text": answer})
