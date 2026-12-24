"""Generate intent-level session summaries after a turn completes.

The pass runs on the shared background session, off the turn's critical path,
and is best-effort throughout: every failure path leaves the previous cached
summary in place rather than replacing it with something worse. Nothing here
raises into the caller.

The prompt carries an explicit trap list. Each entry is a transcript shape that
produced a confidently wrong summary when this was prototyped against real
sessions -- not a hypothetical. The mechanically detectable ones (automation
posting under the user role, verbatim resends) are already labelled by
:mod:`kiro_crew.session_summary` before the model sees them; the rest are
judgement calls the prompt has to name.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.acp.types import STOP_REASON_END_TURN
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import ui_language_tag
from kiro_crew.dashboard.chat_utils import (
    apply_pending_slot_memory_mode,
    effective_session_key,
    slot_history_key,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.history import (
    TranscriptBusy,
    TranscriptWithheld,
    is_incognito_transcript,
    transcript_lock_stems,
    transcript_withholds_derivation,
)
from kiro_crew.history_summaries import intent_archive_term, read_intent_summary_strict
from kiro_crew.llm_helpers import _extract_json_of_type, run_bg_oneliner
from kiro_crew.session_summary import (
    TranscriptTurn,
    count_user_turns,
    count_user_turns_in_records,
    extract_turns,
    last_activity_ts,
    normalize_payload,
    render_bounded_input,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

# Role used to pick the model. Summarization is unattended background work, so
# it must not ride the interactive chat flagship on every turn.
_SUMMARY_ROLE = "background"
#: Bound on one summary call. Longer than the 30 s of the title and link-label
#: calls because the prompt carries the bounded transcript; the same 60 s as the
#: suggestions and cron contradiction one-liners.
_SUMMARY_TIMEOUT_SECS = 60.0

_PROMPT = """\
Summarize this chat session by INTENT, for a panel whose only job is to make \
returning to the session cheap.

An INTENT is a goal the person was pursuing. It can span many turns. It is NOT \
one message, and it is NOT a topic label. A session with a pivot has several \
intents. Turn numbers below refer to the USER turn numbers shown in the \
transcript.

Return ONLY a JSON object, no prose around it, in exactly this shape:

{
  "intents": [
    {
      "title": "short goal, in the person's terms",
      "ranges": [[first_user_turn, last_user_turn]],
      "status": "active" | "completed" | "abandoned",
      "verified": true | false | null,
      "origin_turn": <user turn that triggered this intent, or null>,
      "initial_intent": "why the work started, stated as the person would",
      "progress": ["what is actually true now", "..."],
      "next_steps": [
        {"what": "the action", "why": "why it matters", "expect": "what happens if they do it"}
      ]
    }
  ],
  "constraints": ["how this project has to be run -- recurring operational facts"]
}

FIELD RULES

- "ranges" is a LIST. Use several when an intent went dormant and resumed. \
Ranges may overlap another intent's: an intent pursued inside a longer one is \
real, and forcing them apart would misdescribe the session.
- "status" is about the WORK: active if it is still being pursued, completed if \
it was carried to an end, abandoned if it was dropped.
- "verified" is about the RESULT, and is independent of status. false means the \
outcome was never actually confirmed -- shipped but never looked at, diagnosed \
but never fixed, merged but never run. null means confirmation does not apply. \
This distinction is the single most useful thing in the summary: work whose \
discussion ended while the goal was never reached is exactly what a person \
forgets.
- "progress" is a RUNBOOK, not a history. Say what is true now and what is \
known to work, not a turn-by-turn replay. Length is inversely proportional to \
value here; a long progress list is a worse summary.
- "next_steps" are YOUR inferences, and will be shown as such. Only include \
steps that are genuinely open. An intent that needs nothing gets an empty list.
- "constraints" are session-scoped operational facts about this project -- the \
things the person would otherwise re-learn the hard way (a required flag, a \
step that has to happen after a change, a name they corrected you on). Not \
general preferences. At most a handful, or leave it empty.

BOUNDARY SIGNALS, most reliable first

- A commit, merge, or PR being opened punctuates a session more reliably than \
any phrasing.
- Timestamps separate a routine that is re-run daily from a request that failed \
and was retried. A message repeated across days is a routine.
- A correction from the person ("no", "revert that", "that broke it") is the \
highest-value signal per character in the whole transcript. Weight it heavily \
and never summarize away a correction.

TRAPS -- each of these has produced a wrong summary before

1. A row labelled "[automation, not the user]" is not the person. Never treat \
it as intent, and never create an intent for it.
2. A row labelled as a resend is not insistence and not evidence that the \
request was ignored. The first attempt usually succeeded.
3. A later message can RETRACT an earlier one ("I was wrong", "revert this -- \
it broke my notes"). The retraction is the truth. Never report a feature that \
was withdrawn, or a bug that was walked back, as current.
4. Lines offering the person choices are options they were given, and mostly \
DECLINED. Never read an offer as something the person asked for.
5. Work being merged is not work being verified. If the transcript shows \
something shipped without being run or seen, that intent is completed with \
"verified": false.
6. A question is not a work order. "How hard would it be to..." or "do not \
change anything yet" is not an intent -- if a question caused the next goal, \
record it as that intent's "origin_turn" instead.
7. Facts go stale inside one session: a version, size, path or count stated \
early may have changed by the end. Prefer the latest statement.
8. A context reset or compaction mid-session is not a topic boundary.
9. The session's own title covers only its beginning and is often wrong about \
the whole. Do not anchor on it.

{language}TRANSCRIPT

"""

# Filled into the ``{language}`` slot of ``_PROMPT`` when the workspace has an
# explicit UI language. The panel's headings and labels are rendered in that
# language, so the summary text beside them follows the configured tag and not the
# language of the transcript (``chat_title_prompt._TITLE_LANGUAGE_TEMPLATE``). The prompt
# carries literal JSON braces and is joined to the transcript, so the slot is
# filled with ``str.replace`` on the constant alone: a transcript that quotes
# ``{language}`` is appended afterwards and cannot restate it. The JSON keys and the
# ``status`` values are what ``normalize_payload`` reads, so they are never
# translated.
_LANGUAGE_TEMPLATE = (
    'LANGUAGE: Write every free-text value ("title", "initial_intent", "progress", the '
    '"what", "why" and "expect" of each next step, and "constraints") in the language '
    "of BCP-47 tag {lang}. That is the language the panel around the summary is "
    "rendered in, so the text must be in it even when the transcript is in another "
    'language. The JSON keys and the "status" values stay exactly as written above. '
    "Keep code, identifiers, paths and product names verbatim.\n\n"
)


def _build_prompt(transcript: str, ui_language: str) -> str:
    """Render the summary prompt for ``transcript`` in ``ui_language``.

    ``ui_language`` is a validated tag from ``context.ui_language_tag``; ``""``
    omits the language line, leaving the prompt byte-identical to the unset case.
    """
    language = _LANGUAGE_TEMPLATE.format(lang=ui_language) if ui_language else ""
    return _PROMPT.replace("{language}", language) + transcript


def _should_summarize(
    cfg: KiroCrewConfig,
    slot: Any,
    user_turns: int | None,
    *,
    force: bool = False,
    holding_guard: bool = False,
) -> str:
    """Return "" when a summary should be generated, else the reason to skip.

    Returning a reason rather than a bool keeps the decision auditable in logs:
    a feature that silently declines to run is indistinguishable from one that
    is broken.

    Pass ``user_turns=None`` to run only the cheap slot-level gates -- the
    generator does that before reading the transcript from disk, so the common
    skip cases (disabled, unclean stop) cost no IO.

    ``force`` is for a pass the PERSON asked for. It lifts exactly the two gates
    that exist to bound spending nobody requested -- the clean-stop requirement
    and the regeneration cadence -- because an explicit click already carries the
    consent they stand in for. It lifts none of the others: ``disabled`` is the
    feature's off switch, ``in_flight`` prevents two passes racing the same
    sidecar, ``memory_mode`` keeps a derived artifact off a conversation that
    learns nothing from itself,
    ``running`` keeps a turn that is still streaming from being cached as if it    had finished, and ``too_few_turns`` still holds because a two-message session
    has no intent structure to find and spending a model call to discover that is
    the waste this gate exists to prevent.
    """
    if not cfg.session_summary.enabled:
        return "disabled"
    if getattr(slot, "_summary_in_flight", False) and not holding_guard:
        return "in_flight"
    # An incognito/temporary session keeps its transcript for the user's own
    # History but derives nothing from it: a persisted summary is exactly the
    # kind of model-produced artifact of the conversation the mode withholds.
    if is_incognito_transcript(getattr(slot, "memory_mode", "")):
        return "memory_mode"
    # A turn IN FLIGHT has no boundary worth summarizing, and `force` cannot tell
    # that from stop reason alone: the marker is cleared at turn start, so
    # `_last_stop_reason` is empty BOTH for the idle restored session an
    # on-demand pass exists to serve AND for a turn streaming right now. Liveness
    # is the signal that separates them, so it is consulted directly and holds
    # under force -- otherwise a click mid-turn would cache a partial transcript
    # as the whole session, and the cache's mtime signature would serve it as
    # current until the next append.
    if getattr(slot, "running", False):
        return "running"
    # Require EXACTLY a clean end_turn. The marker is cleared at turn start,
    # so an empty value means the turn never reached EVENT_COMPLETE (ACP
    # failure, transport drop) -- summarizing that transcript would cache an
    # incomplete turn as if it finished. An on-demand pass skips this: an idle
    # session restored in a later process carries no stop reason at all, which
    # is the ordinary state of every session a person opens to catch up on.
    if not force:
        stop = getattr(slot, "_last_stop_reason", "") or ""
        if stop != STOP_REASON_END_TURN:
            return f"stop_reason:{stop or 'missing'}"
    if user_turns is None:
        return ""
    if user_turns < cfg.session_summary.min_user_turns:
        return "too_few_turns"
    if not force:
        mark = getattr(slot, "_summary_turn_mark", 0) or 0
        if mark and user_turns - mark < cfg.session_summary.regenerate_after_turns:
            return "cadence"
    return ""


def _summary_shaped(value: object) -> bool:
    """Prefer predicate: a dict that carries the summary payload's ``intents`` list.

    Disambiguates the payload from stray braced JSON in surrounding prose (a
    ``{placeholder}`` aside, an inline worked example) — those parse as dicts
    but never carry the payload shape ``normalize_payload`` consumes."""
    return isinstance(value, dict) and isinstance(value.get("intents"), list)


def _parse_reply(text: str) -> object:
    """Pull a JSON object out of a model reply, tolerating fences and prose.

    Delegates to the shared ``llm_helpers._extract_json_of_type`` scanner
    (fence markers are just prose to it), so a stray brace in the prose does not
    corrupt the extracted span the way an outermost
    ``find('{') .. rfind('}')`` slice would. Returns None when nothing parses —
    the caller then keeps the previous cached summary — or when two DIFFERENT
    payload-shaped dicts make the choice ambiguous (the shared contract
    refuses to guess)."""
    raw = (text or "").strip()
    if not raw:
        return None
    data = _extract_json_of_type(raw, dict, prefer=_summary_shaped)
    if data is None:
        logger.debug("Session summary: reply carried no usable JSON object")
    return data


async def generate_session_summary(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    cfg: KiroCrewConfig | None = None,
    force: bool = False,
    still_current: Callable[[], bool] | None = None,
) -> bool:
    """Generate and cache an intent summary for *slot*. Never raises.

    Returns True when a new summary was stored. The in-flight guard is taken
    before the first await so a fast follow-up turn cannot start a second pass
    over the same transcript. App-triggered passes supply ``still_current`` to
    retain their slot identity through the read, model and publication awaits;
    background and dashboard passes leave it unset.

    ``force`` marks a pass the person explicitly asked for; see
    :func:`_should_summarize` for exactly which gates that lifts. A forced pass
    is still free when the cached summary is current -- the cache check below is
    deliberately NOT skipped, so a second click cannot buy an identical answer.
    """
    log = state.conversation_log
    if log is None:
        return False
    # Off-loop: KiroCrewConfig.load() stats and reads config files, and this
    # coroutine runs on the gateway's single event loop. Tests pass cfg in
    # directly to keep the decision path free of file IO.
    if cfg is None:
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
    # The TRANSCRIPT key, not the slot key. They differ for a channel-born slot
    # the dashboard could not bind, and keying the sidecar on the slot key would
    # stat a file no read path addresses -- the summary would be written to a
    # phantom transcript and the panel would never find it.
    key = slot_history_key(slot)

    # Cheap slot-level gates BEFORE touching the transcript: the common cases
    # (feature disabled, unclean stop) must cost no disk IO.
    skip = _should_summarize(cfg, slot, None, force=force)
    if skip:
        if skip == "in_flight" and not force:
            # The running pass read the transcript before this turn landed, so it
            # cannot cover it; it runs this turn's pass when it ends.
            slot._summary_pass_owed = True
        logger.debug("Session summary skipped for %s: %s", key, skip)
        return False
    # A dispatched worker nobody has opened waits until a person does
    # (``quiet_workers``); the open runs this pass then.
    if runtime_fabric_on() and not force:
        from kiro_crew.dashboard import quiet_workers  # noqa: PLC0415 -- on only

        if await quiet_workers.unopened_worker(state, slot):
            logger.debug("Session summary skipped for %s: unopened worker", key)
            return False
        if slot._summary_in_flight:  # another pass started during that read
            return False

    # Take the in-flight guard HERE -- immediately after the gate that reads it,
    # and before every remaining await. On-demand generation is a concurrent,
    # user-driven entry point: setting the marker any later lets two clicks from
    # two clients (or a click racing a turn-end pass) both await the
    # flush/mtime/read, both pass the `in_flight` gate and both spend a model
    # call. The signature guard makes that safe but not free -- it prevents only
    # the second write, after the tokens are already gone.
    slot._summary_in_flight = True
    try:
        stored = await _generate_locked(
            state, slot, cfg, key, log, force=force, still_current=still_current
        )
    except Exception:
        # A summary is a convenience. Losing one must never surface as a failed
        # turn, and the previous cached summary stays valid.
        logger.warning("Session summary generation failed for %s", key, exc_info=True)
        stored = False
    finally:
        slot._summary_in_flight = False
    if getattr(slot, "_summary_pass_owed", False):
        # The turn-end pass skipped above as `in_flight`, run with its own
        # arguments: a fresh config read and every gate.
        slot._summary_pass_owed = False
        return await generate_session_summary(state, slot) or stored
    return stored


async def _generate_locked(
    state: Any,
    slot: Any,
    cfg: KiroCrewConfig,
    key: str,
    log: Any,
    *,
    force: bool,
    still_current: Callable[[], bool] | None = None,
) -> bool:
    """The body of a pass, run with ``slot._summary_in_flight`` already held.

    Split out so the guard can be taken before the first await without wrapping
    the whole function in one long ``try`` -- the caller owns setting and clearing
    it, and this stays a straight-line read of what a pass does.
    """

    # Land this slot's pending transcript write BEFORE capturing the signature.
    # ``_ChatSlot.append`` only marks the slot dirty; the bytes reach disk on the
    # 5s ``_flush_loop``. This pass is dispatched from ``_finish_queue_cycle`` in
    # the same synchronous block that just appended the turn's final assistant
    # message, so the flush is always still pending here: the signature would be
    # captured from a transcript that is about to change, and the write guard
    # would refuse EVERY summary, on every turn. Not advancing the turn mark does
    # not recover it either -- the next turn reproduces the same ordering.
    #
    # Slot-scoped rather than flushing every dirty slot: a summary has no
    # business writing other sessions' transcripts. ``flush_slot_now`` carries
    # the flush loop's dirty-bit bookkeeping, which matters here — a write that
    # left the slot dirty would just be re-saved by the loop moments later,
    # moving the mtime again and refusing the payload regardless.
    def _flush_if_current() -> None:
        if still_current is None or still_current():
            state.flush_slot_now(slot)

    await asyncio.to_thread(_flush_if_current)
    if still_current is not None and not still_current():
        return False
    # The flush may have folded the line's mode stricter than the slot's own;
    # let the slot follow before the row read so the live gates agree with it.
    apply_pending_slot_memory_mode(state, slot)

    # Capture the cache signature BEFORE reading the transcript. The signature
    # must be at least as old as the snapshot it stamps: any append landing
    # after this point advances the mtime, so the write guard in
    # ``set_cached_intent_summary`` refuses the then-stale payload. Captured
    # the other way around, an append between the read and the capture would
    # pair old records with the new mtime and store an incomplete summary that
    # the cache then serves as fresh.
    sig = await asyncio.to_thread(log.session_mtime, key)
    # Captured WITH the signature, not at write time. A rewind / regenerate
    # / rotation landing while the model call is in flight PRESERVES the
    # mtime, so `sig` alone cannot see it; the content-identity generation
    # can, and the write guard refuses the payload once it has moved.
    generation = await asyncio.to_thread(log.rotation_generation, key)
    # And the transcript identity: a chat recreated under the same key starts
    # at generation 0 and can share the mtime tick, so only this tells it apart
    # ("" for a transcript with none, so its replacement is refused too).
    transcript = await asyncio.to_thread(log.thread_transcript_identity, key) or ""
    if sig is None:
        # No transcript on disk yet means nothing to key a cache entry on.
        return False

    # Read the FULL chained transcript from disk, not ``slot.messages``: a
    # restored slot keeps only the most recent 500 messages in memory
    # (chat_persistence caps the restore), so summarizing the in-memory tail of
    # a long session would regenerate from a truncated view and overwrite the
    # sidecar -- earlier intents would silently vanish from the panel. Disk is
    # the same source the history endpoint serves. render_bounded_input caps
    # the total and keeps the first user turns that fit, then the newest ones.
    # Each chain member's size-rotated archive head comes first: past the
    # rotation size the live file keeps only its newest lines, and reading it
    # alone would drop the first turns the same way. The turns are extracted
    # off the loop too, as that work grows with the whole archive.
    #
    # Through the DERIVATION seam, not the plain read: the rows come from disk,
    # so the file's own privacy contract gates them, not only the live slot's
    # mode the first pass checked -- another writer (a second gateway on this
    # data home, a same-key hand-over, a subagent or cron appending) may have
    # tightened the line while this slot still reads persistent in memory. The
    # seam validates the line and reads the rows under one lock hold and raises
    # instead of yielding rows a restricted (or unreadable) line governs.
    #
    # The archive term is listed before the rows for the reason `sig` is: a sweep
    # removing a segment moves neither the mtime nor the generation.
    def _read_turns() -> tuple[list[TranscriptTurn], list[str]]:
        archive = intent_archive_term(log, key)
        records, _chain = log.derive_messages_chained_full_with_keys(key)
        excerpt_chars = cfg.session_summary.assistant_excerpt_chars
        return extract_turns(records, assistant_excerpt_chars=excerpt_chars), archive

    def _live_user_turns() -> int:
        return count_user_turns_in_records(log.derive_messages_chained(key))

    def _summarized_from_the_archive_in_this_generation() -> bool:
        # A summary cut while the live rows held no user turn leaves a mark of 0, so
        # when they hold fewer user turns than the cadence asks for, fewer than that
        # were added since any summary cut in this generation.
        data, _stale = log.read_intent_summary(key)
        return bool(data and data.get("archive") and data.get("gen", 0) == generation)

    # The mark counts the live rows' user turns. A rewind, edit, Regenerate or
    # rotation moves the generation and can leave the count at or below the mark, so
    # a mark from another generation is dropped before the cadence check.
    if getattr(slot, "_summary_turn_generation", 0) != generation:
        slot._summary_turn_mark = 0
    try:
        # The cadence is decided here, on the live rows, so a pass after a turn that
        # added no user turn (an automation wake) ends before the archive is read.
        # The whole transcript's count below is at least the live one, so the
        # gates' own cadence check cannot skip a pass this one let through.
        live_turns = await asyncio.to_thread(_live_user_turns)
        mark = getattr(slot, "_summary_turn_mark", 0) or 0
        if not force and live_turns - mark < cfg.session_summary.regenerate_after_turns:
            # A pass that summarized archived turns while the live rows held none
            # leaves a mark of 0 too, which reads as no mark; its sidecar tells them
            # apart, so a pass after an automation wake reads no archive and calls
            # no model.
            if mark or await asyncio.to_thread(_summarized_from_the_archive_in_this_generation):
                logger.debug("Session summary skipped for %s: cadence", key)
                return False
        turns, archive = await asyncio.to_thread(_read_turns)
    except TranscriptWithheld:
        logger.debug("Session summary skipped for %s: memory_mode (on-disk line)", key)
        return False
    user_turns = count_user_turns(turns)

    # Re-run the gates now that the turn count is known. This second pass is not
    # redundant: the awaits above (flush, mtime, transcript read) are suspension
    # points, so a turn can have STARTED since the first gate -- `running` catches
    # that. `holding_guard` excludes only the in-flight marker, which this pass set
    # itself and which would otherwise make every pass refuse itself.
    skip = _should_summarize(cfg, slot, user_turns, force=force, holding_guard=True)
    if skip:
        logger.debug("Session summary skipped for %s: %s", key, skip)
        return False

    cached = await asyncio.to_thread(log.get_cached_intent_summary, key)
    if still_current is not None and not still_current():
        return False
    if cached is not None:
        # The transcript has not changed since the last pass, so the stored
        # summary is still exactly right and the pass would cost tokens for
        # an identical result.
        slot._summary_turn_mark = live_turns
        slot._summary_turn_generation = generation
        return False

    prompt = _build_prompt(render_bounded_input(turns), ui_language_tag(cfg))
    model = cfg.agent.resolve_model(_SUMMARY_ROLE)
    text = await run_bg_oneliner(
        state.sessions,
        prompt,
        model=model,
        sel_source="session_summary",
        timeout=_SUMMARY_TIMEOUT_SECS,
        # Charged to the session being summarized, not to the shared background
        # session that ran the call. ``effective_session_key`` rather than the
        # transcript key above: this addresses the SESSION, and a channel-born
        # slot's session lives under the channel's own key.
        crew_log_kind="summary",
        crew_log_session_key=effective_session_key(slot),
    )
    if still_current is not None and not still_current():
        return False
    payload = normalize_payload(
        _parse_reply(text),
        max_intents=cfg.session_summary.max_intents,
        max_constraints=cfg.session_summary.max_constraints,
    )
    if payload is None:
        logger.info("Session summary: no usable intents for %s", key)
        return False

    # Re-validate the slot's IN-MEMORY state before publishing. The mtime guard
    # inside ``set_cached_intent_summary`` only sees the DISK: a turn that started
    # during the model call and has not reached the 5s flush yet leaves the mtime
    # untouched, so the write would be accepted and broadcast a summary that omits
    # that turn -- as CURRENT, not stale, until the flush finally moves the mtime.
    # ``running`` catches a turn that has begun but not yet appended; ``_dirty``
    # catches an append still only in memory. Together with the mtime comparison
    # they cover both sides of the same question: is the transcript I summarized
    # still the whole session?
    #
    # This narrows the window rather than closing it absolutely -- the check and
    # the locked write are not one atomic step -- but it shrinks it from the
    # duration of a model call (tens of seconds) to a few synchronous statements,
    # and the disk side stays covered by the signature under the lock.
    if getattr(slot, "running", False) or getattr(slot, "_dirty", False):
        logger.info("Session summary discarded for %s: session moved on during generation", key)
        return False

    payload["generated_at"] = time.time()
    payload["user_turns"] = user_turns
    payload["last_activity"] = last_activity_ts(turns)

    def _publish_if_derivation_is_allowed() -> bool:
        # The model call has already returned: never hold a transcript lock
        # across model latency. The publication seam keeps the privacy line
        # stable through the guarded sidecar write.
        with log.publication_hold(key):
            if still_current is not None and not still_current():
                return False
            return log.set_cached_intent_summary(
                key, payload, sig, generation, expected_created_at=transcript, archive=archive
            )

    try:
        stored = await asyncio.to_thread(_publish_if_derivation_is_allowed)
    except TranscriptBusy:
        logger.debug(
            "Discarding session summary for %s: the transcript was busy during " "summarisation",
            key,
        )
        return False
    except TranscriptWithheld:
        logger.debug(
            "Discarding session summary for %s: the transcript became restricted "
            "during summarisation",
            key,
        )
        return False
    if not stored:
        # The transcript was deleted or changed while the model call was in
        # flight; the write was refused so a permanent delete stays deleted.
        # Don't push a WS update for a summary that was never stored, and
        # don't advance the turn mark -- the next turn should retry.
        logger.info("Session summary discarded for %s: transcript gone or moved", key)
        return False
    if still_current is not None and not still_current():
        return False
    slot._summary_turn_mark = live_turns
    slot._summary_turn_generation = generation
    logger.info(
        "Session summary stored for %s (%d intents, %d user turns)",
        key,
        len(payload["intents"]),
        user_turns,
    )
    # Notify with the SLOT key, not the transcript key used for storage.
    # Two identifiers for two purposes: the sidecar is keyed to the
    # transcript file, while a UI notification has to carry the identifier
    # the dashboard addresses slots by (the same one push_slot_title uses).
    # Sending the transcript key here would broadcast an id no client has a
    # cache entry for, so the panel would silently never refresh.
    state.push_session_summary(slot.key)
    return True


async def read_cached_intent_summary(log: "ConversationLog", slot: Any) -> tuple[dict | None, bool]:
    """Read *slot*'s ``.intents`` sidecar only if its transcript may be derived from.

    The one read every summary reader uses (the panel's GET and POST routes and
    the ``session_summary`` MCP tool): the sidecar is itself derived from
    the transcript, so it is served under the same two gates as the transcript
    -- the live slot's mode, and the on-disk line validated while holding the
    same physical lock as metadata writers. A ``.intents`` file can outlive the
    persistent life that wrote it (the key is recreated restricted; the sidecar
    stays, by design, for a later persistent holder), and
    ``read_intent_summary`` reports its signature mismatch as ``stale`` rather
    than dropping it, so a bare read would hand a restricted session its
    predecessor's summary. Unreadable fails closed; a lock timeout is the same
    empty result.
    """
    try:
        return await read_intent_summary_or_busy(log, slot)
    except (TranscriptBusy, OSError, ValueError):
        return None, False


async def read_intent_summary_or_busy(
    log: "ConversationLog", slot: Any
) -> tuple[dict | None, bool]:
    """:func:`read_cached_intent_summary` for a caller that says what it could not read:
    raises ``TranscriptBusy`` while another writer holds the transcript, and ``OSError`` or
    ``ValueError`` for a saved summary that is there and cannot be read."""
    if is_incognito_transcript(getattr(slot, "memory_mode", "")):
        return None, False
    history_key = slot_history_key(slot)

    def _read() -> tuple[dict | None, bool]:
        with log.derivation_hold(transcript_lock_stems(history_key)):
            if transcript_withholds_derivation(log, history_key):
                return None, False
            return read_intent_summary_strict(log, history_key)

    return await asyncio.to_thread(_read)
