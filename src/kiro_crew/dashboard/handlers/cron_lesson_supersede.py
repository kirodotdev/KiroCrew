"""Retiring the lessons a newly written rule contradicts.

After a lesson is stored, a background sweep asks the model whether each existing
candidate contradicts the new rule, and supersedes the ones that do.

Served through :mod:`kiro_crew.dashboard.handlers.cron`, which callers and tests import and patch; this module
never imports it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import unicodedata
from typing import Any

from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers._shared import _redact_memory_field
from kiro_crew.dashboard.handlers.cron_shared import _sel
from kiro_crew.dashboard.state import DashboardState, append_and_surface
from kiro_crew.lesson_events import LESSON_SOURCE_USER, lesson_writer_is_automatic
from kiro_crew.llm_helpers import run_bg_oneliner
from kiro_crew.vector_memory_constants import _DEFAULT_IGNORABLE_RE as _INVISIBLE_RE

logger = logging.getLogger("kiro_crew.dashboard.handlers.cron")


def _candidate_sweepable_source(candidate: object) -> bool:
    """Whether a contradiction candidate's writer lets a model verdict retire it.

    Only a row with a known writer other than a person (``user_explicit``) may be
    swept; a missing or non-string source is the protected side.
    """
    return isinstance(candidate, dict) and lesson_writer_is_automatic(candidate.get("source"))


# A verdict deletes a lesson, so the reply must name the one situation both rules
# cover and what each says to do there; anything else keeps it (``_contradiction_verdict``).
_CONTRADICTION_PROMPT = (
    "OLD and NEW are two saved rules an AI agent follows. They contradict only when one "
    "situation falls under both and doing what NEW says there means not doing what OLD "
    "says. Rules about different subjects or different situations do not contradict, even "
    "when they share words, and neither do rules that can both be followed.\n\n"
    "OLD: {old_rule}\n\nNEW: {new_rule}\n\n"
    'If they contradict, answer with only this JSON object, with "situation" set to the one '
    'situation both rules cover, "old" to what OLD says to do there and "new" to what NEW '
    'says to do there: {{"verdict": "CONTRADICTORY", "situation": "", "old": "", "new": ""}}\n'
    "Otherwise answer with the one word KEEP."
)

_CONTRADICTION_MODEL = "auto"  # inherit the governed default; a hardcoded id 400s where unavailable
# Per-candidate cap on the background contradiction verdict. The sweep runs
# fire-and-forget after the lesson is already persisted, so this bounds a hung
# model call rather than gating the write path.
_CONTRADICTION_TIMEOUT = 60.0

# What the sweep deleted, as ``(session key, {"removed", "cause"})``, kept in the
# dashboard state's ``__dict__`` under this key: it ends after its save has answered, so
# that session's next lesson save or list names the delete. In memory and capped: a
# restart loses a notice, never a lesson, and one the cap evicts is still counted for
# its session under ``_CONTRADICTION_NOTICES_DROPPED`` (session key -> count, same cap).
_CONTRADICTION_NOTICES = "_lesson_contradiction_notices"
_CONTRADICTION_NOTICES_DROPPED = "_lesson_contradiction_notices_dropped"
_CONTRADICTION_NOTICE_CAP = 50
#: ``meta.kind`` of the chat row that names a sweep removal. ``TurnBlock.isAlwaysVisible``
#: keeps it out of a collapsed turn's steps.
LESSON_SWEPT_KIND = "lesson_contradiction_removed"


def _record_contradiction_notice(state: DashboardState, sk: str, notice: dict[str, str]) -> None:
    """Keep *notice* for *sk*; a notice the cap evicts is counted for its own session."""
    pending = state.__dict__.setdefault(_CONTRADICTION_NOTICES, [])
    pending.append((sk, notice))
    if len(pending) <= _CONTRADICTION_NOTICE_CAP:
        return
    evicted, _ = pending.pop(0)
    dropped = state.__dict__.setdefault(_CONTRADICTION_NOTICES_DROPPED, {})
    dropped[evicted] = dropped.pop(evicted, 0) + 1
    if len(dropped) > _CONTRADICTION_NOTICE_CAP:
        oldest = next(iter(dropped))
        logger.warning(
            "Dropped %d contradiction-sweep notice(s) owed to session %s: too many sessions "
            "had unread notices",
            dropped.pop(oldest),
            oldest,
        )


def _take_contradiction_notices(request: web.Request, sk: str) -> dict[str, Any]:
    """The ``swept`` field of *sk*'s next lesson response, or nothing when none is pending.

    Taken once, and only by the internal caller: ``learn_add`` / ``learn_list`` are the
    one reader that prints it, so an app or the Memory tab reading with the same key
    leaves it pending. The text is as stored; the response that carries it redacts it.
    ``swept_dropped`` counts the notices the cap evicted before this session read them.
    """
    if request.get("internal_auth") is not True:
        return {}
    shelf = request.app["state"].__dict__
    pending = shelf.get(_CONTRADICTION_NOTICES) or []
    swept = [notice for key, notice in pending if key == sk]
    dropped = (shelf.get(_CONTRADICTION_NOTICES_DROPPED) or {}).pop(sk, 0)
    if not swept and not dropped:
        return {}
    pending[:] = [(key, notice) for key, notice in pending if key != sk]
    return {"swept": swept, **({"swept_dropped": dropped} if dropped else {})}


def _lesson_sweep_notice_shown() -> bool:
    """Whether ``memory.show_lesson_sweep_notice`` is on (default off).

    A wrong-typed value reads as off: the loader warns about it.
    """
    return KiroCrewConfig.load().memory.show_lesson_sweep_notice is True


async def _show_removal_in_saving_chat(
    state: DashboardState, sk: str, removed: str, cause: str
) -> None:
    """Name a sweep removal in the chat that saved *cause*, when it happens. Never raises.

    The notice above waits for that chat's next lesson call, which may never come, so the
    person can be shown the removal here as well, when ``memory.show_lesson_sweep_notice``
    is on (off by default: the agent's own notice is unchanged either way). Called only
    when ``show_in_chat`` is set: the agent's own save (the ``internal_auth`` test
    ``_surface_lesson_saved`` uses) on the default store. A key with no live chat (the Memory tab's own ``dashboard:ui``, a
    sub-agent, a cron turn) draws nothing. A conversation that others read gets the row
    without the removed lesson's text, as its lesson replies do.

    While that chat runs turns the row waits until it stops, so a follow-up already queued
    runs first: a row under a turn's open chunk or tool rows stops ``_flush_segment``'s
    backward walk, and the reply then lands below it.
    """
    if not sk or sk == "dashboard:ui":
        return
    try:
        if not await asyncio.to_thread(_lesson_sweep_notice_shown):
            return
        from kiro_crew.dashboard import chat_cards
        from kiro_crew.dashboard.session_control import caller_slot_key
        from kiro_crew.dashboard.shared_conversation import SHARED_CONVERSATION_TEXT
        from kiro_crew.messaging.dispatch import is_shared_session_key

        slot_key = caller_slot_key(state, sk)
        if not slot_key:
            return
        await chat_cards.load_conversation_window(state, {"slot_key": slot_key})
        slot = state.get_slot(slot_key)
        if slot is None:
            return
        if is_shared_session_key(sk):
            removed = SHARED_CONVERSATION_TEXT
        turn = slot.task
        if turn is not None and not turn.done():

            def _after_turn(_turn: object) -> None:
                task = asyncio.ensure_future(
                    _show_removal_in_saving_chat(state, sk, removed, cause)
                )
                state._background_tasks.add(task)
                task.add_done_callback(state._background_tasks.discard)

            turn.add_done_callback(_after_turn)
            return
        text = _redact_memory_field(
            f'Removed a saved lesson because a new lesson contradicts it. Removed: "{removed}"; '
            f'new: "{cause}"'
        )
        append_and_surface(
            state, slot, "notice", text, "msg msg-warn", meta={"kind": LESSON_SWEPT_KIND}
        )
    except Exception:
        logger.warning("could not show a contradiction-sweep removal in its chat", exc_info=True)


async def _classify_contradiction(state: DashboardState, prompt: str) -> str:
    """Run one contradiction classification on the shared ``_bg`` runtime.

    Mirrors the lightweight background path used by title/suggestion generation
    (``chat_title`` / ``suggestions``): acquire an ephemeral ``_bg`` session
    handle via ``get_bg_session``, best-effort pin it to the cheap model, stream
    to completion while rejecting any tool call (the classification is
    tool-free), then always ``destroy()`` the handle. A fresh handle per call
    keeps each verdict a clean binary classification — no cross-candidate turn
    history — and avoids the unbounded context growth of a single long-lived
    session reused across every ``learn_add``. Bounded by
    ``_CONTRADICTION_TIMEOUT``. Returns the reply's verdict
    (``_contradiction_verdict``).
    """
    text = await run_bg_oneliner(
        state.sessions,
        prompt,
        model=_CONTRADICTION_MODEL,
        sel_source="contradiction_check",
        timeout=_CONTRADICTION_TIMEOUT,
    )
    return _contradiction_verdict(text)


def _unique_key_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A decoded JSON object; a key that appears twice raises ``ValueError``."""
    reply = dict(pairs)
    if len(reply) != len(pairs):
        raise ValueError("repeated key")
    return reply


def _contradiction_verdict(text: str) -> str:
    """``CONTRADICTORY`` only for one filled-in verdict object, else ``KEEP``.

    The reply, bare or alone in one plain or ``json`` fence, has exactly the keys ``verdict``,
    ``situation``, ``old`` and ``new``, once each: ``verdict`` is exactly ``CONTRADICTORY``
    and the other three are non-blank strings.
    """
    body = text.strip()
    if body.startswith("```"):
        tag, newline, rest = body[3:].partition("\n")
        if not newline or tag.strip().lower() not in ("", "json") or not rest.endswith("```"):
            return "KEEP"
        body = rest[:-3]
    try:
        reply = json.loads(body, object_pairs_hook=_unique_key_object)
    except ValueError:
        return "KEEP"
    if (
        isinstance(reply, dict)
        and set(reply) == {"verdict", "situation", "old", "new"}
        and reply["verdict"] == "CONTRADICTORY"
        and all(
            isinstance(reply[name], str) and _verdict_words(reply[name])
            for name in ("situation", "old", "new")
        )
        # The two rules saying the same thing there is no contradiction.
        and _verdict_words(reply["old"]) != _verdict_words(reply["new"])
    ):
        return "CONTRADICTORY"
    return "KEEP"


def _verdict_words(value: str) -> str:
    """*value* as the words it shows: split at whitespace first (a line break or tab
    separates words), then control, format and other invisible characters dropped from
    each word, and case folded: two rules that differ only in case do not contradict,
    and keeping a lesson is the safe answer. A value of only invisible characters reads
    as blank."""
    words = (
        _INVISIBLE_RE.sub("", "".join(ch for ch in word if unicodedata.category(ch)[0] != "C"))
        for word in value.split()
    )
    return unicodedata.normalize("NFC", " ".join(word for word in words if word).casefold())


async def _resolve_contradictions(
    state: DashboardState, new_rule: str, candidates: list[dict]
) -> list[tuple[str, str | None]]:
    """Use an LLM to identify which candidate lessons contradict the new rule.

    Each candidate is classified independently on a fresh ``_bg`` runtime
    session (see ``_classify_contradiction``). A per-candidate failure/timeout
    is swallowed so one bad verdict never aborts the sweep — the lesson is
    already persisted, and a missed verdict self-heals on the next ``learn_add``
    touching the topic.

    Each entry is ``(key, value_json)``: the key alone is not enough to delete
    safely, because the body under it can be replaced while this loop waits on a
    verdict. The caller hands the body back as ``expect_value_json``.
    """
    to_delete: list[tuple[str, str | None]] = []
    for candidate in candidates:
        prompt = _CONTRADICTION_PROMPT.format(old_rule=candidate["rule"], new_rule=new_rule)
        try:
            verdict = await _classify_contradiction(state, prompt)
        except Exception:
            logger.debug("Contradiction check failed for %r", candidate["key"], exc_info=True)
            continue
        if verdict == "CONTRADICTORY":
            logger.info(
                "Contradiction: new %r supersedes %r (sim=%.2f)",
                new_rule[:60],
                candidate["rule"][:60],
                candidate["similarity"],
            )
            # ``None`` when the candidate carried no body: an unguarded delete is
            # the pre-existing behaviour, so a caller shaping its own candidates
            # keeps working rather than silently never deleting.
            body = candidate.get("value_json")
            to_delete.append((candidate["key"], body if isinstance(body, str) else None))
    return to_delete


async def _resolve_and_supersede(
    state: DashboardState,
    sk: str,
    rule: str,
    candidates: list[dict],
    vs: Any,
    *,
    announce: bool = False,
    show_in_chat: bool = False,
) -> None:
    """Resolve V1 contradictions and delete superseded lessons in background.

    Split out of ``api_lessons_create`` so the slow per-candidate LLM verdict
    does not block the HTTP response. Deletes are emitted with the same SEL
    audit event as the inline path. Exceptions are swallowed (logged) —
    a failed background sweep must never crash the event loop, and the lesson
    itself is already persisted.
    """
    # V2 keeps distinct rules for explicit owner review. A model's guessed
    # contradiction is not authority to remove an existing private memory.
    if getattr(vs, "algorithm_version", "v1") == "v2":
        return
    try:
        contradicted = await _resolve_contradictions(state, rule, candidates)
    except Exception:
        # Outer guard: this runs as a fire-and-forget background task, so an
        # unhandled raise would surface only as a noisy "Task exception was never
        # retrieved" — and the lesson is already persisted (not data loss). warning,
        # not debug: a persistent sweep failure means contradicted lessons accumulate
        # uncleaned, and running in the background means no request timeout surfaces
        # the failure — operators need the visibility.
        logger.warning("Background contradiction sweep failed", exc_info=True)
        return
    rules = {candidate["key"]: candidate["rule"] for candidate in candidates}
    for key, expect_body in contradicted:
        try:
            # Audit the supersede DECISION *before* the destructive delete: a
            # lesson must never be deleted without a SEL record, so if the audit
            # call itself raises (audit-service blip) we skip the delete for this
            # key rather than deleting unaudited.
            _sel().log_api_access(
                caller=sk,
                operation="lesson.contradiction_superseded",
                outcome="allowed",
                source="dashboard",
                resources=key,
            )
            # COMPARE-AND-DELETE on the body read at write time. The candidates are
            # a write-time snapshot and this runs after a per-candidate LLM verdict,
            # so the row under this key can have been replaced in between --
            # ``_lesson_key`` keys on rule text plus scope alone, and re-tiering a
            # rule is a delete plus a re-add under that same key. An unconditional
            # delete here tombstones the replacement, which defeats the tier filter
            # in ``api_lessons_create``: the replacement can be the `always` row the
            # filter refuses to let a finding retire. Same guard the inline dedup
            # pass applies to its own deferred supersedes, for the same reason.
            #
            # delete_semantic is a sync FAISS op; off-load so this background
            # sweep doesn't block concurrent dashboard/Slack requests on the loop.
            deleted = await asyncio.to_thread(
                vs.delete_semantic,
                key,
                "contradiction_superseded",
                expect_value_json=expect_body,
                # The write-time source filter is a snapshot too: a person's
                # same-body re-save while the verdict ran makes the row theirs.
                refuse_source=LESSON_SOURCE_USER,
            )
            if not deleted:
                # Not an error: the row changed or went while the verdict was
                # pending, so what this decided to retire is already gone.
                # A contradiction against whatever replaced it is re-nominated by
                # the next write touching the topic.
                logger.info("Contradicted lesson %s changed while its verdict ran; kept", key)
                continue
            _record_contradiction_notice(state, sk, {"removed": rules[key], "cause": rule})
            logger.info("Deleted contradicted lesson: %s", key)
            # The open Memory tab re-reads its lessons on this frame, like the
            # sibling lesson routes; ``lessons.changed`` alone does not refresh it.
            state.push_refresh("lessons")
            if announce:
                # The delete lands after learn_add returned, so the write's own
                # ``lessons.changed`` frame never covered it.
                from kiro_crew.lesson_events import LESSON_REMOVED, emit_lessons_changed

                emit_lessons_changed(LESSON_REMOVED, LESSON_SOURCE_USER)
            if show_in_chat:
                await _show_removal_in_saving_chat(state, sk, rules[key], rule)
        except Exception:
            # per-key so one bad/already-deleted key doesn't abort the batch (a
            # concurrent sweep may have deleted it — candidates are a write-time snapshot).
            logger.warning("Failed to supersede contradicted lesson %s", key, exc_info=True)
            continue
