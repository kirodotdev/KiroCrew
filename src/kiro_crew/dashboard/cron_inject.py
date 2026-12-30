"""Cron result injection into dashboard chat slots.

Extracted from handlers/cron.py to break the circular import between
gateway.py and dashboard.handlers.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.chat_attachments import same_text_modulo_images
from kiro_crew.dashboard import owed_tabs, restored_rows
from kiro_crew.dashboard.chat_persistence import (
    _restore_dismissed_source_links,
    _validate_turn_timeout_secs,
)
from kiro_crew.dashboard.chat_utils import CRON_NOTIFICATION_KIND, redact_display_content
from kiro_crew.dashboard.chat_utils_slots import (
    cron_tab_name,
    effective_session_key,
    slot_history_key,
)
from kiro_crew.dashboard.display_floor import DISPLAY_FLOOR_KEY, clip_to_floor, read_display_floor
from kiro_crew.dashboard.slot_ownership import app_holds_gateway_key, gateway_key_holder
from kiro_crew.dashboard.slot_persistence.message_entries import _attach_variants
from kiro_crew.dashboard.slot_persistence.metadata_values import (
    _mark_source_links_off_unread,
    _rebase_rehydrated_refresh_mark,
    _rehydrate_slot_title,
    _restore_source_links_off,
)
from kiro_crew.dashboard.state import (
    DashboardState,
    SlotOrigin,
    durable_row_count,
    note_crew_log_class,
    row_mid,
)
from kiro_crew.dashboard.tab_marks import SNOOZE_MARK_READERS, seed_tab_marks
from kiro_crew.dashboard.transcript_binding import seed_project_line
from kiro_crew.history import append_rows_if_absent_off_loop, latest_transcript_ts
from kiro_crew.history_files import transcript_stem
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel

# Prefetched dismissed-source-link value that says "the metadata read was
# skipped or came back UNREADABLE" — distinct from a readable transcript that
# simply records no dismissals (an empty list). On the unreadable case the bind
# CLEARS the reused slot's in-memory set (so a colliding local transcript's
# tombstones cannot fold into this cron transcript on the next union-save) and
# marks it dismissed-unhydrated, while the durable value is PRESERVED on disk
# and carried forward by that save until a readable restore replaces it. So this
# sentinel routes _bind_cron_slot away from the restore call.
_DISMISSED_UNREAD: object = object()

if TYPE_CHECKING:
    from kiro_crew.cron import CronJob
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: The rows a tab is hydrated with, and how many on-disk rows (all, durable)
#: its display floor hides before them.
CronTabRows = tuple[list[dict[str, Any]], tuple[int, int]]

#: How many of the newest transcript rows a tab minted again is hydrated with.
CRON_TAB_HYDRATE_ROWS = 50


def context_meter_reading(client: object) -> dict[str, Any] | None:
    """Best-effort context-meter reading from a live provider, or ``None``.

    The cron executor resets its agent session the moment the run finishes, so
    by the time the user opens the injected ``cron-{id}`` slot there is no
    resident provider for the slot-detail open path to read and no snapshot
    either — ``broadcast_context_usage`` (the meter's single writer) is only
    reached by dashboard-driven turns. The bar therefore rendered 0% for a
    session with a full transcript. This helper captures the reading while the
    provider is still alive; :func:`inject_cron_result_to_dashboard` routes it
    through the single writer so the open path serves it like any other
    cold-session snapshot.

    Mirrors ``chat_runner._context_usage_payload``'s accessor discipline: the
    provider's PUBLIC accessors only (``last_prompt_stats`` lives on the inner
    AcpClient and would always miss on the pooled provider), and token counts
    ship only when both are measured — ``used == 0`` means "not measured", and
    asserting a false "0 / W tokens" is worse than omitting the pair.

    Returns ``None`` when nothing was measured (``pct <= 0``): a provider that
    just ran a turn always occupies context (the prompt itself), so a
    zero/absent pct here means "not reported", never "measured empty" — the
    same contract as ``_context_reading`` on the read side. Skipping the write
    also deliberately preserves an earlier run's real snapshot rather than
    overwriting it with an unmeasured zero (which would recreate the 0%-bar
    symptom this helper exists to fix); the genuine post-compaction 0% reset
    frame is emitted by the session manager's compact callback for live
    sessions, not by this capture path. Never raises — this feeds best-effort
    display state and must not fail the cron delivery that calls it.
    """
    try:
        # Deferred: dashboard.handlers.__init__ imports this module, so a
        # top-level import of handlers.usage would close a circular import.
        from kiro_crew.dashboard.handlers.usage import read_context_tokens

        pct_fn = getattr(client, "context_usage_pct", None)
        pct = float(pct_fn()) if callable(pct_fn) else 0.0
        if not math.isfinite(pct) or pct <= 0:
            return None
        used, window = read_context_tokens(client)
        reading: dict[str, Any] = {"pct": round(pct, 1)}
        if used > 0 and window > 0:
            reading["used_tokens"] = used
            reading["window_tokens"] = window
        return reading
    except Exception:
        return None


def run_stamp(job: "CronJob") -> str:
    """The header suffix identifying WHICH run a row belongs to, or ``""``.

    A persistent cron reuses one session and one ``cron-{id}`` tab for its whole
    life, so every run appended a row headed only by the job's name. N days of
    runs therefore read as one undated pile -- in the tab, and in the
    ``build_session_replay`` reconstruction a follow-up turn opens with, which
    is how a reply meant for the newest run lands against an older one.

    Read straight off ``job.last_result_stamp``, which ``CronJob.set_run_result``
    rendered when the result was recorded. This function deliberately does no
    formatting and no timezone lookup: the stamp is part of the row's dedup key,
    so a re-render under an edited ``timezone`` would spell an existing row
    differently and append a duplicate instead of collapsing onto it.

    ``""`` when the job carries no stamp (a store written by an older build, or
    a job that has never run): the header keeps its pre-stamp spelling, so a row
    already on disk still matches and is not re-appended beside a stamped twin.
    """
    stamp = getattr(job, "last_result_stamp", "")
    return stamp if isinstance(stamp, str) else ""


def run_marker(job: "CronJob") -> str:
    """The row's IDENTITY as an invisible marker, or ``""``.

    A row is recognised as already-written by its exact text: both dedup layers
    compare content (``_reflect``'s window scan and
    ``ConversationLog.append_if_absent``). Leaving identity to the DISPLAYED
    stamp made resolution load-bearing -- at minutes, two runs in one minute with
    identical output collapsed; at seconds, two runs in one second still did. The
    bound moves but never closes, because a stamp is written for a person to read
    and a person does not need microseconds.

    So identity stops riding on the display string. This marker carries the run's
    own ``last_result_ts`` at full precision, and the stamp is free to stay
    human-readable. An HTML comment because it must not render: the tab shows the
    stamp, while the replay a follow-up turn reads gets an explicit, unambiguous
    run boundary.

    Built only from ``job.id`` and the timestamp -- both internal, neither
    user-supplied -- so it carries nothing the redactors would need to touch.

    Emitted BEFORE the body, not after it. A prompt or result is untrusted text
    that can end inside an unclosed ``` fence, and everything following such a
    fence renders as code -- which would print this comment verbatim in the tab
    instead of hiding it. Position does not affect identity, since the dedup
    compares the row's whole content either way.

    ``""`` when the job has no timestamp, matching :func:`run_stamp`: a legacy
    row already on disk keeps its historical spelling and still dedups.
    """
    ts = getattr(job, "last_result_ts", 0.0)
    if not isinstance(ts, (int, float)) or not ts:
        return ""
    return _marker_at(job.id, ts)


def _marker_at(job_id: str, ts: float) -> str:
    """:func:`run_marker`'s text for the run of *job_id* identified by *ts*."""
    # Fixed 6dp rather than repr(): it round-trips through the JSON store
    # unchanged, so the marker a reloaded job renders is byte-identical to the
    # one the executor wrote.
    return f"\n\n{_MARKER_PREFIX}{job_id}:{ts:.6f} -->"


#: Header prefix of a PROMPT row. Distinct from the result row's
#: ``"# Cron Job Result:"``, which does not share this prefix, so a scan for one
#: never matches the other.
_PROMPT_ROW_PREFIX = "# Cron Run:"

#: Opening of the invisible identity marker :func:`run_marker` emits, and the
#: token :func:`_prompt_row_body` finds a row's header by. Declared once and used
#: by both: a marker written with a spelling the parser does not recognise turns
#: every body read into the header text, and the repeat suppression into a no-op.
_MARKER_PREFIX = "<!-- cron-run:"

#: Body written in place of a repeated instruction. Points at a row in the
#: TRANSCRIPT -- a historical record of what a run was actually given -- and
#: deliberately not at ``job.message``, which is live configuration: a reader
#: resolving that would get whatever the instruction is NOW, which is the same
#: misattribution that makes ``/to-chat`` pass ``include_prompt=False``.
#:
#: "the nearest row above that carries one" rather than "the row above", because
#: in the steady state the row directly above is another reference. What the
#: sentence promises is exactly what :func:`_prompt_already_recorded` enforces: a
#: verbatim copy within :data:`_PROMPT_LOOKBACK_ROWS` rows, so following the
#: pointer terminates.
_UNCHANGED_PROMPT_BODY = (
    "_Same instruction as the previous run — its full text is in the nearest "
    '"# Cron Run" row above that carries one._'
)

#: Invisible token that marks a prompt row as a REFERENCE rather than a verbatim
#: instruction. It rides in the header's protected marker block -- immediately
#: after the run marker, ahead of the body separator -- so it can never be
#: confused with body text, exactly as the run marker cannot (see
#: :func:`_parse_prompt_row`).
#:
#: Reference-ness MUST be a structural fact of how the row was written, never an
#: inference from what the body renders as. The body of a reference is the human
#: prose :data:`_UNCHANGED_PROMPT_BODY`, and a real instruction can equal that
#: prose (a job whose ``message`` literally is that sentence) or quote this token
#: in its own text. Deciding "is this a reference?" from the body would then read
#: a genuine instruction row as a pointer, skip it as the latest antecedent, and
#: attribute a later identical run to the row above it -- the run-attribution
#: corruption this whole path exists to prevent. Keyed off the marker instead,
#: the two are independent: a verbatim row is compared on its real bytes however
#: they read, and a reference is recognised however its prose reads.
_REFERENCE_MARKER = "<!-- cron-ref -->"

#: Shortest instruction worth referencing instead of storing again.
#:
#: A reference is not free: the row keeps its header, stamp and marker either way,
#: so replacing the text costs ``len(_UNCHANGED_PROMPT_BODY)`` and saves
#: ``len(prompt)``. Below break-even the transcript gets BIGGER *and* loses the
#: instruction -- the worst of both -- and most crons in the wild carry a one-line
#: message ("check pipeline health"), so the common case must be left alone. The
#: threshold sits well above break-even rather than at it: a 100-char message
#: repeated across a full 200-row window costs ~20KB against a 10MB rotation
#: budget, which is not worth trading the text for. The saving only becomes worth
#: the indirection at the kilobyte-prompt scale.
_MIN_PROMPT_CHARS_TO_REFERENCE = 500

#: How far back a reference may reach for its antecedent, in ROWS of the tab.
#: A run writes two rows, so this is ~20 runs.
#:
#: The bound is what makes a reference RESOLVABLE rather than merely true. Three
#: windows disagree about what "still here" means: the live slot keeps 10,000 rows
#: (``state._MAX_SLOT_MESSAGES``), the durable transcript keeps ~200 lines
#: (``history._SESSION_KEEP_LINES``, tail), and the replay a follow-up turn reads
#: is character-budgeted and tail-heavy (``context._REPLAY_BUDGET_CHARS``). An
#: unbounded scan reads the largest of the three, so a copy that rotation has
#: already dropped from disk keeps satisfying it -- the instruction would be stored
#: once and referenced forever, with the text nowhere a reader can reach. Bounding
#: the look-back re-anchors a verbatim copy every ~20 runs instead, which is inside
#: the two ROW-counted windows (the 10,000-row slot and the ~200-line transcript
#: tail) and cannot be defeated by a long-lived gateway.
#:
#: It does NOT promise resolvability inside the replay: that window is counted in
#: CHARACTERS, so ~20 runs whose RESULTS are long can exhaust the budget before it
#: reaches the antecedent, leaving a reference whose text is on disk but outside
#: what one replay shows. No write-time row count can close that -- the budget is
#: scaled at REPLAY time by the active model's context window, which the writing
#: run cannot know and which can change between the write and the read. Closing it
#: belongs on the READING side (have the replay builder resolve a marker it can
#: see); a row count is the conservative invariant available here, and it errs
#: toward re-anchoring too often rather than too rarely.
_PROMPT_LOOKBACK_ROWS = 40


def _prompt_row_body(content: str) -> str | None:
    """The instruction text stored in a prompt row, or ``None`` if unreadable.

    ``None`` is the FAIL-SAFE answer, and the direction matters: the caller reads
    it as "this row does not record the instruction", so an unparseable row makes
    the run store its prompt verbatim. An extra copy costs bytes; suppressing
    against a row whose text was never confirmed would attribute a run to an
    instruction it never had.
    """
    return _parse_prompt_row(content)[1]


def _parse_prompt_row(content: str) -> tuple[bool, str | None]:
    """Split a prompt row into ``(is_reference, instruction_body)``.

    ``is_reference`` is read from :data:`_REFERENCE_MARKER` in the header's
    protected marker block, NOT from what the body renders as -- see that
    constant for why the distinction cannot ride on the body. ``instruction_body``
    is the verbatim text a run was given, or ``None`` on an unreadable row (the
    fail-safe :func:`_prompt_row_body` documents). A reference row reports
    ``(True, _UNCHANGED_PROMPT_BODY)``: it is not instruction-bearing, and its
    body is the pointer prose.

    The marker, when present, is its own block DIRECTLY after the header, and is
    recognised only there rather than wherever it first appears in the row. An
    instruction is untrusted text that may quote this very format -- a prompt
    asking the agent about ``<!-- cron-run:`` spellings is the obvious case -- and
    a row-wide search would cut such a body at its own quoted marker, then compare
    the remainder as though it were the whole instruction. The reference marker
    sits in that same protected block, so a body that merely quotes it is read as
    part of the instruction, not as a structural flag.
    """
    text = content.lstrip()
    if not text.startswith(_PROMPT_ROW_PREFIX):
        return (False, None)
    _header, sep, rest = text.partition("\n\n")
    if not sep:
        return (False, None)
    if rest.startswith(_MARKER_PREFIX):
        close = rest.find("-->")
        if close == -1:
            return (False, None)
        after = rest[close + 3 :]
        is_reference = after.startswith(_REFERENCE_MARKER)
        if is_reference:
            after = after[len(_REFERENCE_MARKER) :]
        return (is_reference, _after_separator(after))
    # No run marker means the row was never written as a reference (a reference is
    # only ever emitted for a run that carries one), so its whole body is verbatim.
    return (False, rest)


def _after_separator(tail: str) -> str:
    """Drop the ``\\n\\n`` the row builder puts between header and body.

    Exactly one separator, not every leading newline: an instruction may itself
    START with a blank line, and a greedy strip would read that row's body back
    as a value the run was never given. It would never equal the prompt being
    compared, so suppression would silently never fire for such a job -- the
    defect this whole path exists to fix, invisible because the fallback is the
    old behaviour.
    """
    return tail[2:] if tail.startswith("\n\n") else tail.lstrip("\n")


def _prompt_already_recorded(slot: Any, prompt_body: str, own_marker: str) -> bool:
    """Whether the run just before this one was given this exact instruction.

    The question is asked of the TRANSCRIPT, never of a flag on the job, and that
    is the whole point. A flag saying "the instruction changed" is set where the
    result is recorded, while the row that must act on it is written by a
    different component that may not run at all: ``hide_in_chat`` and
    ``persistent_session=False`` both skip this injection entirely, so a hidden
    run of an edited message would spend the signal, and the next visible run
    would reference a surviving row still holding the OLD instruction -- a
    transcript that attributes a result to something the run was never asked.
    Reading the rows cannot desync from them.

    It is deliberately the LATEST instruction-bearing prompt row that is compared,
    not any row in reach. An edit that is later reverted (A, then B, then A again)
    would satisfy an ``any()`` scan against the old A row while the run above
    actually carries B -- so the placeholder would assert "same as the previous
    run" about a different instruction, which is the exact misattribution this
    design exists to avoid. Comparing the latest one makes the sentence true by
    construction, and reverts write A again.

    Equality, not containment: a substring test would find a newly shortened
    "do X" inside a stored "do X and Y" and suppress a genuine change.

    Bounded by :data:`_PROMPT_LOOKBACK_ROWS`, which is what keeps a reference
    resolvable rather than merely accurate -- see that constant for the three
    disagreeing windows and why an unbounded scan strands the instruction off
    disk. Reaching the end of the look-back without an instruction-bearing row is
    the ordinary re-anchor path, not an error: the run writes the text again.

    Skipped entirely for a prompt shorter than
    :data:`_MIN_PROMPT_CHARS_TO_REFERENCE`, where a reference would cost more
    bytes than it saves.

    Reads ``slot.messages``, the live window: freshly hydrated from the transcript
    on a first bind, and carrying this process's appended rows afterwards. The
    ``history`` parameter is NOT usable here -- :func:`prefetch_cron_history`
    returns ``None`` once the slot is linked, which is every run of a persistent
    cron after the first, so a scan of it would see nothing exactly when the
    answer matters. Only ``user`` rows are considered, because only a run's prompt
    row is evidence of what a run was given; a row a person typed in the tab is
    not, however it is headed.

    ``own_marker`` -- this run's own :func:`run_marker` -- excludes the run asking
    the question. Injecting one run twice must render the SAME bytes, or the two
    rows dedup to neither and the tab grows: a scan counting this run's own
    earlier row as precedent would make the second call write a reference where
    the first wrote the instruction. No production caller injects one run twice
    with ``include_prompt=True`` today (``/to-chat`` re-surfaces the result alone),
    so this is an invariant the dedup layers rely on rather than a live path --
    which is why it is pinned by tests rather than left to be rediscovered.

    A run with no marker gets no suppression at all (``own_marker`` empty, which
    :func:`run_marker` returns for a job carrying no timestamp). Without a run
    identity there is nothing to tell "the row I just wrote" from "a row a
    previous run wrote", so the safe answer is the one that keeps the legacy
    spelling: write the instruction, and let content dedup collapse the repeat.
    """
    if not own_marker or len(prompt_body) < _MIN_PROMPT_CHARS_TO_REFERENCE:
        return False
    messages = getattr(slot, "messages", None) or []
    for msg in reversed(list(messages)[-_PROMPT_LOOKBACK_ROWS:]):
        if msg.get("role") != "user":
            continue
        content = str(msg.get("content", "") or "")
        if own_marker in content:
            continue
        is_reference, body = _parse_prompt_row(content)
        # A REFERENCE row holds no instruction -- it points at the verbatim copy
        # above it -- so skip past it to that copy. Reference-ness is the
        # structural marker, never ``body == _UNCHANGED_PROMPT_BODY``: a verbatim
        # instruction whose text equals that prose is a real antecedent and must
        # be compared here, or a later run given it references the row above and
        # its result is attributed to a different instruction.
        if is_reference or body is None:
            continue
        return body == prompt_body
    return False


def _safe_job_name(job: "CronJob") -> str:
    """The display form of ``job.name``: URL pass first, credential pass over
    its output — the ORDER is part of the contract (the sibling test module
    mirrors it byte-for-byte), so it lives in one place for the slot title and
    the run headers alike."""
    safe_name, _ = redact_exfiltration_urls(job.name)
    safe_name, _ = redact_credentials(safe_name)
    return safe_name


def chat_folder_exists(state: DashboardState, folder_id: str) -> bool:
    """Whether *folder_id* names a folder in the chat sidebar's tree right now.

    Read off the loaded store rather than through the folder API: this runs on
    the event loop inside the delivery window, and the question is a membership
    test on a list the same loop owns.
    """
    if not folder_id:
        return False
    return any(str(f.get("id")) == folder_id for f in getattr(state, "_folders", None) or ())


def chat_folder_refuses_store(state: DashboardState, folder_id: str, memory_store: str) -> bool:
    """Whether a tab on *memory_store* may NOT be filed in *folder_id*.

    A job's tab runs on the job's memory store, and a mate's home (and every
    folder inside it) holds only that mate's sessions: a tab on any other store,
    the person's included, is kept out. The save routes refuse such a folder
    and the placement below re-checks it at run time.
    """
    from kiro_crew.dashboard.mate_folders import mate_principal, refuses_write_into

    folders = getattr(state, "_folders", None) or []
    return refuses_write_into(folders, folder_id, mate_principal(memory_store))


def chat_folder_move_refuses_store(
    state: DashboardState, current_folder_id: str, new_folder_id: str, memory_store: str
) -> bool:
    """Whether a tab on *memory_store* may NOT move from *current_folder_id* to *new_folder_id*.

    :func:`chat_folder_refuses_store` for both ends of a move: a tab in a
    mate's home leaves it only when the tab runs on that mate's store.
    """
    from kiro_crew.dashboard.mate_folders import mate_principal, refuses_refile

    folders = getattr(state, "_folders", None) or []
    return refuses_refile(folders, current_folder_id, new_folder_id, mate_principal(memory_store))


def chat_folder_for_minted_tab(state: DashboardState, job: "CronJob") -> str:
    """The chat folder a JUST-MINTED ``cron-{id}`` tab belongs in, or ``""``.

    A decision, not a placement: the injection publishes the slot table
    synchronously right after the mint, so a folder assigned here would be
    broadcast before any write. The assignment belongs to
    :func:`_commit_cron_tab_placement`.

    Asked only when the tab is minted, never for one that already exists. An
    existing tab with no folder may be one the reader dragged out to the root
    -- indistinguishable from never-filed -- and filing on "unfiled" would drag
    it back on every run. A tab minted for the first time has no placement
    history, so filing it cannot undo anyone's; one minted again after a close
    gets its stored folder back first (:func:`_bind_cron_slot`), and the job's
    folder replaces it. Later transitions belong to the save
    (:func:`move_cron_job_tab`).

    A folder the reader deleted while the job still names it leaves the tab
    unfiled and the run otherwise untouched: the run has already delivered, the
    placement is the whole cost, and the skip is recorded once so "why is this
    run not in my folder?" has an answer without a repro. A rename needs no
    branch: the job stores the folder's id.
    """
    target = job.chat_folder_id
    if not target:
        return ""
    if not chat_folder_exists(state, target):
        logger.info("Cron '%s': chat folder %s is gone; tab lands unfiled", job.name, target)
        try:
            sel().log_tool_invocation(
                session_key=f"cron:{job.id}",
                tool_name="cron_chat_folder_missing",
                outcome="skipped",
                downstream_service="none",
            )
        except Exception:
            logger.debug("SEL logging failed for a missing cron chat folder", exc_info=True)
        return ""
    return target


async def _commit_cron_tab_placement(
    state: DashboardState, job: "CronJob", slot: Any, *, placed: str, restore_to: str
) -> bool:
    """Assign ``slot.folder_id``, commit it to disk, or roll it back; then publish.

    The one path every placement of a cron tab takes -- the filing of a minted
    tab and the move of an existing one -- so "publish only what is on disk" is
    a property of this function. The assignment precedes the write it feeds
    (``save_slot_off_loop`` serializes the folder off the slot); the broadcast
    waits for the write's VERDICT, since a save can refuse without raising, and
    ``best_effort=False`` asks for a confirmed write. Both pins are passed so a
    tab the reader closes and archives -- or a same-name recreate -- while the
    write is in flight refuses rather than overwriting the closed session's
    metadata. A write that did not commit restores *restore_to*, unless the
    reader moved the tab meanwhile: their placement stands. Exception-contained,
    because a placement must never fail the run or the save that asked for it.

    The whole span -- the assignment, the write, the rollback and the broadcast
    -- is held under the state-wide slot-metadata transaction lock, the same
    lock the sidebar's folder endpoint takes. That lock is what makes the cron
    writer and that endpoint take turns: neither one's rollback can undo the
    other's write, and a save from this side cannot land over a newer manual
    move a person made while it was in flight.
    """
    from kiro_crew.dashboard.chat_folders import _slot_meta_txn_lock
    from kiro_crew.dashboard.chat_utils import slot_history_key

    # A mate's home holds only that mate's sessions: a job's tab runs on the
    # job's store, so it is filed there only when that store is the mate's.
    if chat_folder_refuses_store(state, placed, str(getattr(slot, "memory_store", "") or "")):
        logger.info("Cron '%s': chat folder %s is a Bot's; tab not moved", job.name, placed)
        try:
            sel().log_api_access(
                caller=f"cron:{job.id}",
                operation="cron.chat_folder_placement",
                outcome="denied",
                source="cron",
                resources=f"job={job.id},slot={slot.key},chat_folder_id={placed}",
                error="mate_home_locked",
            )
        except Exception:
            logger.debug("SEL logging failed for a refused cron tab placement", exc_info=True)
        return False

    async with _slot_meta_txn_lock(state):
        slot.folder_id = placed
        authorized_history_key = slot_history_key(slot)
        committed = False
        try:
            from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

            committed = bool(
                await save_slot_off_loop(
                    state,
                    slot,
                    force=True,
                    best_effort=False,
                    expected_history_key=authorized_history_key,
                    expected_slot_name=slot.key,
                )
            )
        except Exception:
            logger.warning(
                "Cron '%s': persisting %s's folder failed", job.name, slot.key, exc_info=True
            )
        if not committed:
            if getattr(slot, "folder_id", "") == placed:
                # `restore_to` can be deleted while the save awaits: never back into it.
                slot.folder_id = restore_to if chat_folder_exists(state, restore_to) else ""
            logger.warning("Cron '%s': folder placement of %s did not commit", job.name, slot.key)
        state.push_slots_update()
        return committed


def persist_cron_chat_folder(state: DashboardState, job: "CronJob", slot: Any) -> None:
    """Schedule the filing of a just-minted tab into the job's chat folder.

    Synchronous, with the placement on a tracked background task: awaiting the
    write inside the delivery sequence would put a suspension point between the
    run's result and its notification, and a cancellation landing there escapes
    ``except Exception`` -- a torn-down run would lose its bell and Slack post.
    """
    target = chat_folder_for_minted_tab(state, job)
    if not target:
        return
    task = asyncio.create_task(
        _commit_cron_tab_placement(
            state, job, slot, placed=target, restore_to=getattr(slot, "folder_id", "")
        )
    )
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def move_cron_job_tab(
    state: DashboardState, job: "CronJob", previous_folder_id: str, new_folder_id: str
) -> None:
    """Apply a SAVED change of ``chat_folder_id`` to the job's existing tab.

    Called on a real transition only -- the store reports the prior value, ``""``
    included, and only when the update changed the field -- because the form
    submits the field on every save. The prior value is then checked AGAINST THE
    TAB: it moves only when it sits where the setting last left it. A reader who
    dragged it elsewhere has said where they want it, and their placement
    outranks a setting they are editing.
    """
    if previous_folder_id == new_folder_id:
        return
    slot = state.get_slot(f"cron-{job.id}")
    if slot is None or getattr(slot, "folder_id", "") != previous_folder_id:
        return
    # The save route refuses a move out of a mate's home; re-checked here
    # because the tree can change between that check and this move.
    if chat_folder_refuses_store(
        state, previous_folder_id, str(getattr(slot, "memory_store", "") or "")
    ):
        logger.info("Cron '%s': tab sits in a Bot's folder; not moved out", job.name)
        return
    await _commit_cron_tab_placement(
        state, job, slot, placed=new_folder_id, restore_to=previous_folder_id
    )


def cron_tab_workspace(job: "CronJob") -> str:
    """The workspace the job's agent is bound to, which its tab belongs in; ``""`` if unknown.

    A run executes in its agent's workspace (``cron_fire._resolve_cron_agent``),
    and ``session_create`` admits a child only in the caller tab's workspace,
    checked against the agent that would answer. A tab in any other workspace
    makes every child of the run refuse with ``agent_workspace_mismatch``.
    Resolved the way that check resolves it (``resolve_agent_bindings``, then
    ``_workspace_name_for_dir``), on the config the gateway has applied; a
    member job names its member by the captured id. Reads ``config.json`` only
    when no applied config is published (the CLI, a test).
    """
    from kiro_crew.config import live
    from kiro_crew.config.loader import (
        KiroCrewConfig,
        _workspace_name_for_dir,
        resolve_agent_bindings,
    )

    member = job.member_id if isinstance(job.member_id, str) else ""
    try:
        cfg = live.snapshot() or KiroCrewConfig.load()
        bindings = resolve_agent_bindings(
            cfg,
            member or job.agent_id or None,
            validate_memory_files=False,
            selection_kind="member" if member else "",
        )
        return _workspace_name_for_dir(cfg, bindings.workspace_dir)
    except Exception:
        logger.warning("Cron '%s': agent workspace unresolved; tab left as is", job.id)
        return ""


def _place_cron_tab(slot: Any, workspace: str) -> None:
    """Put the job's tab in *workspace*; an unknown one (``""``) leaves it where it is.

    A found tab is moved too: one minted in ``default`` or restored there, and one
    whose agent was rebound to another workspace, follows its agent on the next
    bind. Marked dirty so the move reaches the metadata line.
    """
    if workspace and slot.workspace != workspace:
        slot.workspace = workspace
        slot._dirty = True


def _place_job_store_and_workspace(slot: Any, job: "CronJob", workspace: str | None) -> None:
    """Give the job's tab the job's memory store, when it names one, and its workspace."""
    if job.memory_store:
        slot.memory_store = job.memory_store
    _place_cron_tab(slot, cron_tab_workspace(job) if workspace is None else workspace)


def _bind_cron_slot(
    state: DashboardState,
    job: "CronJob",
    history: list[dict[str, Any]] | CronTabRows | None,
    dismissed: object = _DISMISSED_UNREAD,
    *,
    session_key: str = "",
    workspace: str | None = None,
    stored_line: Mapping[str, Any] | None = None,
) -> Any | None:
    """Create-or-find the job's dashboard slot, bind its identity, publish it.

    The single shared core for BOTH creator paths — the result injection below
    and the run-start pre-create (:func:`ensure_cron_slot`) — so the two can
    never diverge on the link/hydration invariant: ``linked_session_key`` and
    the hydration from the ``cron:{id}`` transcript move TOGETHER. A slot
    linked without hydration hands a follow-up turn no memory of prior runs; a
    hydration without the link would re-run on every bind. Keeping both under
    the one unlink guard makes every caller after the first an idempotent
    no-op, which is what lets the injection run unchanged after a pre-create.

    ``session_key`` names one run's own session (``new_chat_per_run``): the tab
    is then that run's, ``cron-<id>-<run>``, linked to ``cron:<id>:<run>`` and
    titled with the run's stamp. Empty means the job's one ``cron:{id}`` tab.

    ``workspace`` is the job agent's workspace (:func:`cron_tab_workspace`) when
    the caller resolved it off the loop; ``None`` resolves it here.

    ``stored_line`` is the transcript's readable metadata line
    (:func:`stored_cron_line`), read off the loop by the caller. A tab minted
    again after a close is filed back in its folder and takes its pin, tags,
    colour and project directory, so its first save does not write the tab
    unfiled, unmarked or without its directory over the person's choices; the
    job's own folder still wins.
    """
    link_key = session_key or f"cron:{job.id}"
    name = cron_tab_name(link_key)
    # A slot an app owns or a script cron opened under the job's key is never
    # adopted: linking it would hand that holder the job's transcript. Nothing is
    # bound or surfaced instead.
    if app_holds_gateway_key(state, name, "cron.bind_slot"):
        return None
    if owed_tabs.refuses_create(state, name):
        # The job's saved tab did not come back in time, and a new one here would be
        # saved over it. The result still reaches the bell and the run's history.
        logger.warning("Cron '%s': its saved tab is still loading; result not shown there", job.id)
        return None
    # Whether this call MINTS the tab decides whether it is filed into the job's
    # chat folder (see the end): a tab found in the table -- filed, unfiled or
    # dragged somewhere by the reader -- is left exactly where it is.
    minted = state.get_slot(name) is None
    slot = state.get_or_create_slot(
        name=name,
        agent=job.member_id or job.agent_id or "",
        # A cron result is the job's output, not something the person typed.
        # A USER label would expose it to any app holding `slots:user`.
        origin=SlotOrigin.CRON,
    )
    slot.title = f"Cron: {_safe_job_name(job)}{run_stamp(job) if session_key else ''}"
    # Pinned, as a reload restores it, so the auto-titler never renames the tab
    # after its first user row: this run's header with its hidden marker.
    slot._titled = True
    slot._title_origin = "user"
    # A provider-template alias on a legacy V1 job cannot authorize a private
    # member. Private cron dispatch publishes its protected session binding;
    # follow-up turns must use that binding instead of minting one from agent_id.
    slot._memory_assignment_from_history = True
    if not minted:
        _place_job_store_and_workspace(slot, job, workspace)
    if not slot.linked_session_key:
        # Bind + hydrate ALWAYS, so injected results and follow-up turns route to
        # the same ``cron:{id}`` transcript (splitting the binding on a transient
        # read failure would corrupt conversation continuity). The dismissed set,
        # however, is only trustworthy when it was read READABLY off-loop: on the
        # UNREADABLE sentinel mark the slot ``_dismissed_hydrated = False`` so its
        # full save CARRIES the on-disk dismissed line forward rather than
        # serializing its empty in-memory set and erasing the real tombstones. A
        # later readable restore clears the flag. Link + hydration move together.
        slot.linked_session_key = link_key
        # ``stored_line`` is the ``cron:{id}`` line, so a run's own tab takes nothing.
        if link_key == f"cron:{job.id}" and minted:
            take_stored_created_at(slot, stored_line)
        elif link_key == f"cron:{job.id}":
            seed_adopted_cron_tab(state, slot, stored_line)
        # A cron link is exempt from the channel class, so this records nothing in
        # practice. It is here so EVERY assignment site reaches the recorder and the
        # derived pin needs no exception for this one.
        note_crew_log_class(state, slot)
        from kiro_crew.dashboard.transcript_binding import (
            bind_transcript,
            mark_turn_timeout_unread,
        )

        bind_transcript(state, slot)
        rows, hidden = history if isinstance(history, tuple) else (history or [], (0, 0))
        hydrate_slot_from_history(slot, rows, hidden)
        # The tab's own turn time limit lives on the transcript's metadata line,
        # which this bind does not read. Until restore_cron_turn_timeout reads
        # it, the slot's saves carry the on-disk value forward rather than
        # writing "follow the global limit" over it; a reused slot's limit from
        # a prior binding is dropped for the same reason.
        mark_turn_timeout_unread(state, slot)
        # The chips-off switch is on that line too: until
        # restore_cron_turn_timeout's read restores it, saves write the stored value back.
        _mark_source_links_off_unread(slot)
        if dismissed is not _DISMISSED_UNREAD:
            _restore_dismissed_source_links(slot, dismissed)
        else:
            # CLEAR the in-memory set first: this slot object may be a REUSED
            # local slot whose ``_dismissed_source_links`` still holds the
            # COLLIDING local transcript's tombstones. Leaving them in place while
            # marking ``_dismissed_hydrated = False`` would let the next full save
            # (which carries the on-disk line forward by UNION) fold those foreign
            # keys into the ``cron:{id}`` transcript and suppress unrelated links
            # there. Emptying the set means the union carries only the cron
            # transcript's own on-disk dismissals; a later readable restore
            # replaces it authoritatively and clears the flag.
            slot._dismissed_source_links = set()
            slot.invalidate_source_links()
            slot._dismissed_hydrated = False
    if minted:
        # After the join: a new tab beside a live tab on the job's transcript would
        # otherwise take that tab's agent unit. The job's agent comes with the
        # namespace and stamp a cron tab holds, as one unit.
        job_agent = job.member_id or job.agent_id or ""
        if job_agent:
            slot.agent, slot.agent_kind, slot.crew_mode_agent = job_agent, "", ""
        _place_job_store_and_workspace(slot, job, workspace)
    # Publish the (possibly just-created) tab to the dashboard-surface registry
    # BEFORE anything routes against it. Every gate that asks "does this session
    # have a tab?" — dashboard_slot_key for sub-agent event routing and
    # completion injection, widget/question/approval delivery — reads that
    # registry, and a created-but-unpublished slot silently fails those gates
    # until some unrelated slot change happens to republish. (Same invariant as
    # channel_slots.reconcile — see the comment there.)
    from kiro_crew.dashboard.chat_utils import _sync_dashboard_slots

    _sync_dashboard_slots(state)
    if minted:
        seed_minted_cron_tab(state, slot, stored_line or {})
        persist_cron_chat_folder(state, job, slot)
    return slot


def queue_cron_notification(slot: Any, wrapped: str, label: str) -> str:
    """Queue *wrapped* behind *slot*'s running turn and draw its card; return the queue id.

    The one writer of the ``queued`` card both cron injectors draw for a
    notification that waits: a cron's ``send_message`` to its origin session
    (``handlers.messaging.api_send_message``) and a script cron's result
    (``GatewayOrchestrator._deliver_script_result``). The card names its entry in
    ``meta.queueId``, the key the dashboard's queue reducers match
    (``website/src/store/chat/queue.ts``: the drain's ``queue_pop``, cancel, edit
    and the slot-detail hydration), so the drain takes the card down when the
    notification starts its turn. The JSON ``cls`` carries ``cronLabel`` for the
    card's label and ``queue_id`` for ``chat_utils._edit_queued_by_id``.
    """
    queue_id = slot.queue_append(wrapped, kind=CRON_NOTIFICATION_KIND)
    slot.append(
        "queued",
        wrapped,
        json.dumps({"cronLabel": label, "queue_id": queue_id}),
        meta={"queueId": queue_id},
    )
    return queue_id


def inject_cron_result_to_dashboard(
    state: DashboardState,
    job: "CronJob",
    result_text: str,
    *,
    include_prompt: bool = True,
    history: list[dict[str, Any]] | CronTabRows | None,
    dismissed: object = _DISMISSED_UNREAD,
    context_reading: dict[str, Any] | None = None,
    turn_stats: dict[str, Any] | None = None,
    session_key: str = "",
    stored_line: Mapping[str, Any] | None = None,
    run_ts: float | None = None,
) -> None:
    """Inject cron result into linked dashboard chat slot (shared by to-chat and auto-inject).

    ``history`` is the ``cron:{id}`` transcript, hydrated into the slot the first
    time this binds one. It is REQUIRED and has no default on purpose: this
    function is synchronous and every caller is async, so a default would let a
    caller silently hand the whole-transcript parse back to the event loop.
    Without a default, forgetting it is a ``TypeError`` at the call, not a stall
    in production. Async callers get the value from
    :func:`prefetch_cron_history`; a sync caller must read it itself and own the
    blocking cost.

    It is :func:`prefetch_cron_history`'s :data:`CronTabRows` or a plain row list,
    which hides nothing. ``None`` is legal and means "the injection will not need
    it" -- the state :func:`prefetch_cron_history` skips its read in. It cannot mean
    a lost hydration, because the only state that consumes ``history`` is an
    unlinked slot, and the only writer of ``linked_session_key`` for a cron slot is
    :func:`_bind_cron_slot` — shared by this function and the run-start pre-create
    (:func:`ensure_cron_slot`), both of which hydrate in the same step that links. A
    slot that is already linked was hydrated when it was linked, whichever path did
    it.

    Writes the run as a PAIR: the job's own prompt as a ``user`` row, then the
    result as an ``assistant`` row, both headed by :func:`run_stamp`. The
    executor streams the prompt straight to the provider and never persists it,
    so without the user row a follow-up turn replays a stack of results with
    nothing saying what any of them was asked -- it cannot tell which run the
    person in front of it is answering. The pair is written only when there is a
    result row to write (for a run that ended without one, the ending text
    :func:`~kiro_crew.dashboard.cron_run_ending.inject_cron_run_ending_to_dashboard`
    hands in), so neither row can appear without its counterpart.

    ``include_prompt`` is False for a caller that is RE-SURFACING an older
    result rather than delivering a fresh one (``/to-chat``). Only the run that
    produced the result knows the prompt that produced it: ``job.message`` is
    live configuration a user can edit afterwards, so a re-surfacing caller
    reading it would pair the stored output with an instruction that never ran.
    Such a caller writes the result row alone -- the pre-existing behaviour --
    and any prompt row the executor already wrote is still in the history it
    hydrates from.

    ``context_reading`` is the run's context-meter reading captured by
    :func:`context_meter_reading` while the cron's provider was still resident.
    When present it is routed through ``broadcast_context_usage`` — the meter's
    single writer — so an open tab updates live and the slot-detail open path
    can serve it after the executor resets the session. ``None`` (the to-chat
    replay path, or a run that measured nothing) records nothing and keeps
    whatever snapshot an earlier run stored.

    ``turn_stats`` is the run's ``meta.turn_stats`` (``chat_runner.turn_stats_meta``),
    stamped on the result row so the chat footer shows the run's usage the same
    way it does for a chat turn. ``None`` (the to-chat replay path) stamps nothing.

    ``session_key`` is a ``new_chat_per_run`` run's own key: the run lands in
    its own tab and transcript (see :func:`_bind_cron_slot`). Empty means the
    job's ``cron:{id}`` tab.

    ``stored_line`` is :func:`_bind_cron_slot`'s: the line a tab minted again
    takes its folder, pin, tags, colour and project directory from.

    ``run_ts`` is the epoch that identifies a run which recorded no result
    (:mod:`kiro_crew.dashboard.cron_run_ending`). The job's
    ``last_result_ts`` and stamp still belong to an earlier run then, so the
    pair is stamped and marked from ``run_ts`` instead. ``None`` uses the
    job's own.
    """
    slot = _bind_cron_slot(
        state, job, history, dismissed, session_key=session_key, stored_line=stored_line
    )
    if slot is None:
        return
    safe_name = _safe_job_name(job)

    # Rows this call owes the durable transcript, in the order they happened.
    # Collected rather than written per row: the pair is flushed once, below,
    # under a single ``atomic_appends`` hold -- see the flush for why.
    durable_rows: list[tuple[str, str, str, str | None]] = []
    durable_meta: list[dict[str, Any] | None] = []
    # Where the transcript these rows go to stores its pictures. Derived from the
    # name alone: this runs on the event loop, so it touches no file.
    sessions_dir = getattr(state.conversation_log, "_dir", None)
    durable_stem = transcript_stem(session_key or f"cron:{job.id}")
    # The transcript rows the caller read. A tab minted from them holds only the
    # newest ``CRON_TAB_HYDRATE_ROWS``, so a row already written can be missing
    # from ``slot.messages``.
    read_rows = history[0] if isinstance(history, tuple) else (history or [])
    # This run's identity, set below once there is a result; "" for a job with
    # no ``last_result_ts``, whose repeat check then stays on the window.
    marker = ""

    def _shown(msg: dict[str, Any], role: str, content: str) -> bool:
        """Whether *msg* already is the row *role*/*content*.

        A saved row's pictures name the transcript's stored copy (the slot save
        writes it back into the live row, and a tab hydrated from disk reads it),
        while a re-surfaced ``job.last_result`` names the path the run wrote. So
        two rows that differ only there are one row
        (:func:`~kiro_crew.chat_attachments.same_text_modulo_images`).
        """
        existing = msg.get("content")
        if existing == content:
            return True
        # A row without this run's ``marker`` is another run's: skip
        # it before the picture-aware compare, which runs here on the event loop.
        if marker and isinstance(existing, str) and marker not in existing:
            return False
        return (
            msg.get("role") == role
            and isinstance(existing, str)
            and isinstance(sessions_dir, Path)
            and same_text_modulo_images(
                existing, content, sessions_dir=sessions_dir, stem=durable_stem
            )
        )

    def _reflect(role: str, content: str, cls: str, meta: dict[str, Any] | None = None) -> None:
        """Put one row in the live slot and queue it for the durable write.

        ``meta`` rides the append itself, so the live broadcast carries it too,
        and the durable copy, so a restart before the slot save keeps it.
        """
        # The transcript newest first: a re-surfaced result is usually its last row.
        on_disk = reversed(read_rows) if marker else ()
        if any(_shown(msg, role, content) for msg in itertools.chain(slot.messages, on_disk)):
            return
        # The durable copy must carry the SAME ``meta.mid`` the window copy is
        # minted (read off the append's return via ``row_mid``): an id-less
        # durable row cannot be matched by the bounded read's identity walk,
        # which then treats the window copy as still owed and re-appends the
        # injection.
        window_mid = row_mid(slot.append(role, content, cls, meta=meta))
        durable_rows.append((role, content, cls, window_mid))
        durable_meta.append(meta)

    def _flush_durable_rows() -> None:
        """Write the queued rows to the canonical log as ONE grouped append.

        Persisted under the linked session key so a dashboard follow-up turn has
        the run as context: the cron execution path (gateway
        stream_and_collect) streams text into job.last_result but never writes
        the dashboard conversation_log, and slot.append only updates the
        in-memory slot. Without this, chat_runner.build_session_replay reads an
        empty cron:{id} log and the follow-up agent opens with no memory of the
        run the user is looking at. Written under the job's ``cron:{id}``, or a
        ``new_chat_per_run`` run's own ``cron:{id}:{run}``.

        ONE grouped write, not one per row: a run writes a prompt row AND a
        result row, and dispatching them separately hands two worker threads two
        independent appends -- they can land out of order, or one can fail
        alone, leaving the replay with a reversed or half-written run that no
        timestamp ordering repairs. ``append_rows_if_absent_off_loop`` holds
        ``atomic_appends`` for the group, which is the contract's stated
        companion for a multi-append caller that offloads.

        Each row keeps ``append_if_absent``'s idempotence, so the duplicate
        check and the write stay one critical section per row: an unlocked
        read_messages() + append would leave a TOCTOU window in which a
        concurrent slot save (or a cron re-fire) lands the identical row between
        the check and the write. Best-effort -- lock/IO errors only skip the
        durable copy, which the slot above already carries.
        """
        if state.conversation_log is None or not durable_rows:
            return
        append_rows_if_absent_off_loop(
            state.conversation_log,
            session_key or f"cron:{job.id}",
            durable_rows,
            agent=job.agent_id or None,
            row_meta=durable_meta,
        )

    if result_text:
        if run_ts is None:
            stamp = run_stamp(job)
            # Identity, separate from the displayed stamp -- see run_marker.
            marker = run_marker(job)
        else:
            stamp = job._render_run_stamp(run_ts)
            marker = _marker_at(job.id, run_ts)
        # Prompt first, so the transcript reads in the order it happened and a
        # replay pairs each result with the instruction that produced it. Gated
        # on the result: a lone prompt row would be a run boundary with nothing
        # behind it, which is what ``/to-chat`` on a job that has never produced
        # one would otherwise write.
        # Stored VERBATIM. ``.strip()`` belongs in the emptiness test, not in
        # the stored value: the executor sends ``job.message`` as written, so
        # persisting a trimmed copy records a prompt the run was never given --
        # and leading indentation is not decoration in a message carrying a
        # fenced block or an indented snippet. The strip still decides whether a
        # prompt EXISTS, so a whitespace-only message writes no row (dropping it
        # entirely would emit a run boundary whose body is blank).
        raw_prompt = job.message or ""
        prompt = raw_prompt if include_prompt and raw_prompt.strip() else ""
        if prompt:
            # A persistent cron carries ONE message for its whole life, so the
            # verbatim text is stored only when the transcript does not already
            # hold it -- see _prompt_already_recorded. The row itself is written
            # every run regardless: it carries the stamp and the marker, so the
            # run boundary and the user/assistant alternation hold whichever body
            # it gets. Redacted BEFORE the comparison, because the redacted form
            # is what a previous run stored.
            safe_prompt, _ = redact_exfiltration_urls(prompt)
            safe_prompt, _ = redact_credentials(safe_prompt)
            if _prompt_already_recorded(slot, safe_prompt, marker):
                # Mark the row a reference STRUCTURALLY: the invisible
                # _REFERENCE_MARKER rides in the header's protected block right
                # after the run marker (which is non-empty here -- suppression
                # only fires for a run that carries one), so the scan above can
                # tell this from a verbatim row whose text merely reads like the
                # placeholder. See _REFERENCE_MARKER.
                header_marker = f"{marker}{_REFERENCE_MARKER}"
                prompt_body = _UNCHANGED_PROMPT_BODY
            else:
                header_marker = marker
                prompt_body = safe_prompt
            # Admission is loaded only on delivery, not on the gateway boot path.
            from kiro_crew.shared_crew.admission_gate import AUTOMATION_PRINCIPAL
            from kiro_crew.shared_crew.attribution import stamp_principal_author

            _reflect(
                "user",
                f"# Cron Run: {safe_name}{stamp}{header_marker}\n\n{prompt_body}",
                "msg msg-u",
                meta=stamp_principal_author({}, AUTOMATION_PRINCIPAL),
            )
        safe_result, _ = redact_exfiltration_urls(result_text)
        safe_result, _ = redact_credentials(safe_result)
        _reflect(
            "assistant",
            f"# Cron Job Result: {safe_name}{stamp}{marker}\n\n{safe_result}",
            "msg msg-a",
            meta={"turn_stats": dict(turn_stats)} if turn_stats else None,
        )
        # After BOTH rows are queued, so the pair lands as one write.
        _flush_durable_rows()
    if context_reading:
        # Same frame shape as chat_runner._context_usage_payload. `reset` when
        # the counts are unknown is load-bearing: the frontend stores pct and
        # token counts in independent slices, and a bare {slot, pct} frame
        # would leave stale counts beside a fresh percentage.
        payload: dict[str, Any] = {"slot": slot.key, "pct": context_reading["pct"]}
        if context_reading.get("window_tokens"):
            payload["used_tokens"] = context_reading.get("used_tokens", 0)
            payload["window_tokens"] = context_reading["window_tokens"]
        else:
            payload["reset"] = True
        state.broadcast_context_usage(slot.key, payload)
    state.push_slots_update()


#: The pending-context source a target-chat result's note is queued under.
CRON_TARGET_NOTE_SOURCE = "cron"

#: Ends a result clipped to fit a held note.
_TARGET_NOTE_CLIPPED = "\n\n[Result shortened; the job's own tab has all of it.]"


async def post_result_to_target_session(
    state: DashboardState, job: "CronJob", result_text: str
) -> bool:
    """Post a run's result into the chat the job was created to target.

    ``job.target_session_key`` is a ``dashboard:<slot>`` key that
    ``POST /api/crons`` accepted. This is a copy, not a move: the job keeps its
    own tab, its ``cron:{id}`` session and its identity, and the chat gets only
    the result, never the prompt row. The result goes through the slot-note
    door (:func:`~kiro_crew.dashboard.chat_handlers.deliver_note`) with
    ``durable=True``: it renders as a note bubble, its context half reaches the
    chat's next turn, and a chat mid-turn gets it when that turn ends, from a
    hold that survives a restart. Delivery rechecks that the chat still belongs
    to the job's captured member.

    A chat that is not loaded is loaded from its transcript first. One the
    person closed stays closed (``adopt_closed`` is left off): a delivery does
    not reopen a chat. Returns whether the note was accepted (written, or held
    durably); a chat that is gone, closed, or now shows another conversation,
    or a note the hold refuses, costs the copy, never the run.
    """
    key = job.target_session_key
    if not isinstance(key, str) or not key.startswith("dashboard:"):
        return False
    slot_name = key.removeprefix("dashboard:")
    if not slot_name or slot_name == cron_tab_name(f"cron:{job.id}"):
        return False
    slot = state.get_slot(slot_name)
    if slot is None:
        # Body-scope: chat_persistence imports this module's neighbours at load.
        from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async

        slot = await rehydrate_slot_from_history_async(state, slot_name)
        if slot is None:
            return False
    if getattr(slot, "window_pending", False) is True:
        from kiro_crew.dashboard.state import load_window_off_loop

        await load_window_off_loop(slot)
    # Body-scope: keeps session-record I/O and the note door off this module's import path.
    from kiro_crew.dashboard.chat_handlers import NoteDelivery, deliver_note
    from kiro_crew.dashboard.slot_buffers import MAX_DEFERRED_NOTE_CHARS
    from kiro_crew.execution_context import read_session_execution

    execution = await asyncio.to_thread(read_session_execution, key)
    if state.get_slot(slot_name) is not slot:
        return False
    session_member = (execution.member_id if execution is not None else None) or ""
    if session_member != (job.member_id or ""):
        return False
    if not shows_own_dashboard_session(slot, key) or _held_by_another(slot):
        return False
    safe_result, _ = redact_exfiltration_urls(result_text)
    safe_result, _ = redact_credentials(safe_result)
    content = (
        f"# Cron Job Result: {_safe_job_name(job)}{run_stamp(job)}{run_marker(job)}\n\n"
        f"{safe_result}"
    )
    if len(content) > MAX_DEFERRED_NOTE_CHARS:
        # shortcut: a held note is capped, so a long result is cut; the job's tab
        # keeps it whole. Raise the cap for cron notes if people miss the tail.
        keep = MAX_DEFERRED_NOTE_CHARS - len(_TARGET_NOTE_CLIPPED)
        content = content[:keep] + _TARGET_NOTE_CLIPPED
    held = getattr(slot, "_deferred_notes", None) or ()
    if any(msg.get("content") == content for msg in slot.messages) or any(
        isinstance(note, dict) and note.get("content") == content for note in held
    ):
        return False
    # Body-scope, as slot_note's route imports it: the session-control facade.
    from kiro_crew.dashboard.session_control import _has_channel_mirror

    # Nothing suspends between the checks above and deliver_note's first write.
    # A chat mirrored to a channel gets the visible note only: its next turn's
    # reply is republished there, so the result must not shape that turn.
    delivery = await deliver_note(
        state,
        slot,
        content=content,
        source=CRON_TARGET_NOTE_SOURCE,
        durable=True,
        context_withheld=_has_channel_mirror(state, slot),
    )
    if not isinstance(delivery, NoteDelivery):
        logger.info(
            "Cron '%s': target chat refused the note (%s)",
            _safe_job_name(job),
            getattr(delivery, "status", "?"),
        )
        return False
    return True


def shows_own_dashboard_session(slot: Any, key: str) -> bool:
    """Whether *slot* runs on and stores to the dashboard session *key* itself.

    Both keys must match: a channel-born slot surfaced unbound has an empty
    ``linked_session_key`` and a ``dashboard:`` session key, yet its transcript
    is the channel's (:func:`slot_history_key`), so a write would land there.
    """
    return effective_session_key(slot) == key and slot_history_key(slot) == key


def _held_by_another(slot: Any) -> bool:
    """Whether an app or a script cron holds *slot*, which the cron binder never adopts."""
    return bool(gateway_key_holder(slot)[0])


#: The ``closed_id`` of the close the person made with the tab's own close button.
PERSON_CLOSE_KEY = "person_close_id"


def note_person_close(log: "ConversationLog", key: str) -> None:
    """Mark the close stamped on *key*'s line as the person's own.

    Only such a close lets :func:`start_fresh_cron_tab` reopen a job tab empty:
    the idle sweep, a bulk archive and an agent's close stamp ``closed`` the same
    way and must not hide the person's history. Keyed by the close's
    ``closed_id``, so a later close nobody marked does not inherit it.
    """
    meta, readable = log.get_metadata_status(key)
    closed_id = meta.get("closed_id") if readable and meta.get("closed") else None
    if isinstance(closed_id, str) and closed_id:
        log.update_metadata_if(
            key,
            {PERSON_CLOSE_KEY: closed_id},
            lambda current: current.get("closed_id") == closed_id,
        )


async def note_cron_tab_closed_by_person(state: DashboardState, slot: Any) -> None:
    """Off-loop :func:`note_person_close` for a cron tab the person just closed."""
    key = getattr(slot, "linked_session_key", "")
    # Every other tab's close returns before the log is touched.
    if not isinstance(key, str) or not key.startswith("cron:") or state.conversation_log is None:
        return
    try:
        await asyncio.to_thread(note_person_close, state.conversation_log, key)
    except Exception:
        logger.warning(
            "Cron tab %s: its close could not be marked as the person's", key, exc_info=True
        )


def start_fresh_cron_tab(log: "ConversationLog", job_id: str) -> bool:
    """Hide a closed job tab's rows from the tab a run is about to reopen; True once hidden.

    The ``on_tab_close="fresh"`` step, run off the loop right before the mint. It
    acts only on a close the person made (:func:`note_person_close`), so an idle
    sweep, a bulk archive, an agent's close or a restart never empties a tab. The
    floor is the newest row's ``ts`` (``display_floor``), written only while that
    close is still the line's latest. The rows stay in the transcript, and the ones
    the floor newly hides are copied to a History chat of their own
    (:func:`_copy_hidden_rows_to_history`), kept only if the floor lands. Both
    writes run under the transcript's lock, so a History resume of the closed tab
    either reopens it first, and nothing is hidden or copied, or waits for them.
    """
    key = f"cron:{job_id}"
    with log._locked(key):
        meta, readable = log.get_metadata_status(key)
        closed_id = meta.get("closed_id") if readable and meta.get("closed") else None
        # A close with no id (an older build's, or a failed resume's restored stamp)
        # cannot be the person's.
        if not isinstance(closed_id, str) or not closed_id:
            return False
        if meta.get(PERSON_CLOSE_KEY) != closed_id:
            return False
        rows = log.read_messages_chained_full(key)
        floor = latest_transcript_ts(*(row.get("ts") for row in rows[-1:]))
        if floor is None:
            return False
        shown_floor = meta.get(DISPLAY_FLOOR_KEY)
        if isinstance(shown_floor, str) and shown_floor:
            rows = clip_to_floor(rows, 0, shown_floor)[0]
        copy_key = _copy_hidden_rows_to_history(log, key, meta, rows)

        def same_close(current: dict[str, Any]) -> bool:
            return bool(current.get("closed")) and current.get("closed_id") == closed_id

        floored = False
        try:
            floored = log.update_metadata_if(key, {DISPLAY_FLOOR_KEY: floor}, same_close)
        finally:
            if copy_key and not floored:
                _drop_history_copy(log, copy_key)
        return floored


#: What a History copy of a job tab's hidden rows keeps from the tab's line: what
#: the conversation is, never the live tab's state. Its identity is bound apart.
_HISTORY_COPY_FIELDS = (
    "title",
    "title_origin",
    "agent",
    "agent_kind",
    "model",
    "workspace",
    "project",
    "origin",
    "folder_id",
)


def _copy_hidden_rows_to_history(
    log: "ConversationLog", key: str, meta: dict[str, Any], rows: list[dict[str, Any]]
) -> str:
    """Copy *rows*, which a fresh reopen of *key*'s tab hides, to a closed History chat.

    Returns the chat's key, or ``""`` when no row is a message. The chat is a
    ``cron:<id>:<8 hex>`` transcript linked to itself and tagged ``cron_run="tab"``,
    like a per-run tab's, so History lists it, ``run_residue`` keeps it and a resume
    opens it as a tab of its own. It takes the rows a fork takes (a run's cron notice
    too), and the job's execution identity through the fork binder, so it runs as
    the job's agent and is no less private than the job's tab. A failure removes
    what was written and raises, so the caller hides nothing.
    """
    if not any(row.get("role") in ("user", "assistant") for row in rows):
        return ""
    from kiro_crew.dashboard.chat_fork import (
        _bind_fork_execution,
        _fork_copies,
        _fork_execution_context,
        _own_stored_pictures,
    )
    from kiro_crew.dashboard.slot_persistence.metadata_line import close_identity

    copied = [_history_copy_row(row) for row in rows if _fork_copies(row)]
    source = (
        key,
        str(meta.get("agent") or ""),
        str(meta.get("memory_store") or ""),
        str(meta.get("memory_mode") or "persistent"),
        str(meta.get("agent_kind") or ""),
    )
    execution = _fork_execution_context(*source)
    copy_key = f"{key}:{uuid.uuid4().hex[:8]}"
    try:
        # The line first, then the identity, then the rows: no row is ever on disk
        # under a line that does not yet carry the tab's memory mode and close.
        log.update_metadata(
            copy_key,
            {
                **{field: meta[field] for field in _HISTORY_COPY_FIELDS if field in meta},
                "memory_mode": execution.memory_mode,
                "linked_session_key": copy_key,
                "cron_run": "tab",
                "closed": True,
                "closed_at": time.time(),
                "closed_id": close_identity(True),
            },
        )
        _bind_fork_execution(source, copy_key, execution)
        # A result's picture sits in the job transcript's folder, which deleting the
        # job's chat purges; the copy outlives that, as a fork outlives its source.
        # A row's variants (the replies Regenerate kept) show pictures there too.
        # Shallow copies, so writing the owned texts back leaves the source rows as they are.
        copied = [dict(row) for row in copied]
        entries: list[dict[str, Any]] = list(copied)
        for row in copied:
            if isinstance(row.get("variants"), list):
                row["variants"] = [dict(v) if isinstance(v, dict) else v for v in row["variants"]]
                entries += [v for v in row["variants"] if isinstance(v, dict)]
        pictured = [
            e for e in entries if isinstance(e.get("content"), str) and "![" in e["content"]
        ]
        if pictured:
            owned = _own_stored_pictures(log, copy_key, key, [e["content"] for e in pictured])
            for entry, content in zip(pictured, owned):
                entry["content"] = content
        log.rewrite_session(copy_key, copied)
    except BaseException:
        _drop_history_copy(log, copy_key)
        raise
    return copy_key


def _history_copy_row(row: dict[str, Any]) -> dict[str, Any]:
    """*row* as a History copy stores it: an agent's text redacted, as a fork redacts it,
    and without the tool results it carries for rows that are not copied."""
    from kiro_crew.history_late_results import without_carried

    if isinstance(row.get("meta"), dict):
        row = {**row, "meta": without_carried(row["meta"])}
    if row.get("role") == "user" or not isinstance(row.get("content"), str):
        return row
    content, _ = redact_exfiltration_urls(row["content"])
    content, _ = redact_credentials(content)
    return {**row, "content": content}


def _drop_history_copy(log: "ConversationLog", copy_key: str) -> None:
    """Remove a History copy whose floor did not land; logged, never raised."""
    from kiro_crew.execution_context import clear_session_execution

    try:
        clear_session_execution(copy_key)
        log.delete_session(copy_key)
    except Exception:
        logger.warning("Cron tab copy %s could not be removed", copy_key, exc_info=True)


def read_cron_tab_rows(log: "ConversationLog", key: str) -> CronTabRows:
    """*key*'s rows for hydrating its tab: without those its display floor hides."""
    rows = restored_rows.read(log, key, chained=False)
    floor = read_display_floor(log, key)
    shown, start, _ = clip_to_floor(rows, 0, floor) if floor else (rows, 0, False)
    hidden = (start, durable_row_count(rows[:start]))
    return restored_rows.RestoredRows(shown, rows.archived, files=rows.files), hidden


async def prefetch_cron_history(
    state: DashboardState, job_id: str, session_key: str = "", *, fresh: bool = False
) -> CronTabRows | None:
    """Off-loop read of the ``cron:{id}`` transcript for the injection above.

    :func:`inject_cron_result_to_dashboard` is synchronous and hydrates a
    newly linked slot from the transcript, which means reading and parsing the
    whole file (100-300 ms on a large store). Its ``history`` parameter is
    required precisely so an async caller cannot leave that read to it; this is
    the helper that produces the value, on a worker thread.

    Returns ``None`` (read skipped, nothing added to the caller's cost) when the
    slot already exists AND is already linked, because that is exactly the state
    in which the injection does not consume ``history`` at all. ``None`` is a
    legal value for the parameter, so the skip needs no special handling at the
    call site. Also skipped when an app or a script cron holds the slot under that key: the binder
    stands down there (``slot_ownership.app_holds_gateway_key``) and consumes
    nothing either. ``session_key`` reads one ``new_chat_per_run`` run's
    transcript instead of the job's.

    ``fresh`` is the job's ``on_tab_close="fresh"``: when it is about to mint the
    job's own tab after the person closed it, :func:`start_fresh_cron_tab` hides
    the old rows and the tab is hydrated with none. Rows an earlier fresh reopen
    hid are never hydrated either; :func:`read_cron_tab_rows` counts them so the
    tab's saves keep them as its frozen prefix.
    """
    if state.conversation_log is None:
        return None
    history_key = session_key or f"cron:{job_id}"
    slot = state.get_slot(cron_tab_name(history_key))
    if slot is not None and (slot.linked_session_key or _held_by_another(slot)):
        return None
    if fresh and not session_key and slot is None:
        try:
            await asyncio.to_thread(start_fresh_cron_tab, state.conversation_log, job_id)
        except Exception:
            logger.warning(
                "Cron %s: its closed tab could not start fresh; it keeps its history",
                job_id,
                exc_info=True,
            )
    return await asyncio.to_thread(read_cron_tab_rows, state.conversation_log, history_key)


async def prefetch_cron_dismissed(state: DashboardState, job_id: str) -> object:
    """Off-loop read of the cron transcript's dismissed source-link identities.

    Companion to :func:`prefetch_cron_history`: the dismissed set is metadata on
    the same ``cron:{id}`` transcript, and :func:`_bind_cron_slot` restores it
    when it first links the slot. Reading it here (on a worker thread) keeps the
    synchronous get_metadata OFF the gateway loop.

    Returns the raw ``dismissed_source_links`` value (a list, possibly empty)
    when the metadata line is READABLE — including an absent transcript, which
    reads back as an empty, readable line (no dismissals). Returns the
    :data:`_DISMISSED_UNREAD` sentinel only when the read genuinely FAILS
    (raised / unreadable). ``_bind_cron_slot`` still binds on the sentinel to
    keep transcript routing intact, and defers only the dismissed WRITE (carries
    the on-disk line forward) so a transient read failure never erases tombstones.
    Already-linked slots retry ONLY while dismissed-unhydrated and still bound
    to this job. A readable retry restores that exact live binding here, before
    returning; callers need no second apply step across another await.
    """
    if state.conversation_log is None:
        return _DISMISSED_UNREAD
    slot_name = f"cron-{job_id}"
    history_key = f"cron:{job_id}"
    slot = state.get_slot(slot_name)
    if _held_by_another(slot):
        # The binder stands down on such a slot; nothing to restore into.
        return _DISMISSED_UNREAD
    binding = slot.linked_session_key if slot is not None else ""
    if slot is not None and binding and (binding != history_key or slot._dismissed_hydrated):
        return _DISMISSED_UNREAD
    try:
        meta, readable = await asyncio.to_thread(
            state.conversation_log.get_metadata_status, history_key
        )
    except Exception:
        # A raising / non-conforming metadata read is treated as UNREADABLE, so
        # the bind CLEARS the reused slot's in-memory set and marks it
        # dismissed-unhydrated while the DURABLE on-disk dismissals are preserved
        # (carried forward by the next save) rather than erased — the same
        # fail-toward-keeping-the-tombstone stance as the ``readable`` guard
        # below.
        return _DISMISSED_UNREAD
    if not readable or state.get_slot(slot_name) is not slot:
        return _DISMISSED_UNREAD
    if slot is not None and slot.linked_session_key != binding:
        return _DISMISSED_UNREAD
    dismissed = meta.get("dismissed_source_links")
    if slot is not None and binding:
        # Another readable restore or unlink may have won while we read. Its
        # live state is newer; never overwrite it with our prefetch snapshot.
        if slot._dismissed_hydrated:
            return _DISMISSED_UNREAD
        _restore_dismissed_source_links(slot, dismissed)
        slot.invalidate_source_links()
    return dismissed


async def stored_cron_line(state: DashboardState, job_id: str) -> dict[str, Any]:
    """Off-loop read of the job's closed tab's metadata line; ``{}`` if unread.

    Read only while the job has no tab or its tab has no link, the two cases
    :func:`_bind_cron_slot` binds the transcript. A minted tab needs the line's
    folder, pin, tags, colour and project directory, and an adopted tab needs its
    snooze pair. A failed or unreadable read answers ``{}``: the tab lands unfiled
    and unmarked.
    """
    log = state.conversation_log
    if log is None:
        return {}
    tab = state.get_slot(f"cron-{job_id}")
    if tab is not None and tab.linked_session_key:
        return {}
    try:
        meta, readable = await asyncio.to_thread(log.get_metadata_status, f"cron:{job_id}")
    except Exception:
        return {}
    return meta if readable and isinstance(meta, dict) else {}


def take_stored_created_at(slot: Any, line: Mapping[str, Any] | None) -> None:
    """Give a tab just linked to the job's transcript that transcript's ``created_at``.

    A tab opened again after a close binds the same transcript, so it shows the
    same creation time, not the moment the tab was built.
    """
    created = (line or {}).get("created_at")
    if isinstance(created, str) and created:
        slot.created_at = created


def seed_adopted_cron_tab(state: DashboardState, slot: Any, line: Mapping[str, Any] | None) -> None:
    """Replace an adopted tab's old snooze pair with *line*'s pair.

    The adopted tab keeps its folder and its own marks, but it still holds its old
    transcript's pair. Clean up and the idle sweep read that copy before the hydrate
    batch reads the line. No readable line clears the old pair and leaves the tab
    unstamped for that later hydrate.
    """
    seed_tab_marks(state, slot, line or {}, SNOOZE_MARK_READERS)


def seed_minted_cron_tab(state: DashboardState, slot: Any, line: Mapping[str, Any]) -> None:
    """File a just-minted cron tab and mark it as the closed tab's *line* left it.

    A folder deleted since, or one this tab's store may not sit in, is dropped:
    the tab lands unfiled, as it does for the job's own folder. The line's
    project directory is seeded as a restore seeds it: a live alias's one wins.
    """
    folder = line.get("folder_id")
    memory_store = str(getattr(slot, "memory_store", "") or "")
    if (
        isinstance(folder, str)
        and chat_folder_exists(state, folder)
        and not chat_folder_refuses_store(state, folder, memory_store)
    ):
        slot.folder_id = folder
    if line:
        seed_tab_marks(state, slot, line)
        seed_project_line(state, slot, dict(line))


def seed_reopened_cron_chat(state: DashboardState, slot: Any, line: Mapping[str, Any]) -> None:
    """Give a script cron's new tab of its closed chat what that chat's saved *line* holds.

    Both routes a script cron reaches a closed chat through call this once the creator
    fence has loaded and authorized *line*: the create route (``ctx.open_session``) and
    the send route (``ctx.send_to_session``). The saved title comes back as a titled
    name, so the automatic titler leaves it and a rename the person made stays; the
    tab's marks and project directory come back through :func:`seed_minted_cron_tab`.
    """
    title = line.get("title")
    if isinstance(title, str) and title:
        _rehydrate_slot_title(slot, title, titled=True, metadata=line)
        _rebase_rehydrated_refresh_mark(slot)
    seed_minted_cron_tab(state, slot, line)


async def stamp_cron_chat(
    state: DashboardState, slot: Any, created_by: str, line: dict[str, Any] | None
) -> None:
    """Stamp a tab a script cron's send just minted as that cron's, then reopen its chat.

    Awaited after the mint, before the turn; up to its one await it runs in the mint's
    synchronous window. *line* is the saved line the creator fence authorized, empty
    for a new chat: the tab takes its model and effort (unless a live tab on the
    conversation holds a chosen model), title and filing. An effort outside the
    built-in set restores as the default; its marker is then read in a worker thread,
    shielded from a cancelled send, and set only if the tab is still the live one for its
    key on the same binding, with neither pick generation moved and no queued effort
    pick, so a close or any pick stands.

    shortcut: a second send during the read, or anything else that changes the tab
    during it, leaves the tab as that left it or on the default effort, as without
    this restore; closing the first needs a slot field the pre-turn window load awaits.
    """
    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard.slot_persistence.metadata_values import _restore_model_fields
    from kiro_crew.dashboard.transcript_binding import live_model_outranks_disk

    slot._created_by = created_by
    if not line:
        return
    restored = not live_model_outranks_disk(state, slot)
    if restored:
        _restore_model_fields(slot, line, cfg=None)
    seed_reopened_cron_chat(state, slot, line)
    effort = line.get("reasoning_effort")
    if not restored or not effort or slot.reasoning_effort:
        return
    binding, gens = slot._binding, (slot._model_pick_gen, slot._effort_pick_gen)

    async def _set_if_marked() -> None:
        if not await asyncio.to_thread(cp._has_validated_effort_marker, effort):
            return
        # The fence a queued pick's effort half yields to (apply_pending_model_pick,
        # _rollback_pick): the same binding, and neither pick generation moved.
        unmoved = slot._binding is binding and (slot._model_pick_gen, slot._effort_pick_gen) == gens
        queued = getattr(slot._pending_model_pick, "reasoning_effort", None) is not None
        if state._slots.get(slot.key) is slot and unmoved and not queued:
            slot.reasoning_effort = cp._validate_reasoning_effort(effort, persisted_marker=True)

    _PENDING_EFFORT_RESTORES.add(task := asyncio.ensure_future(_set_if_marked()))
    task.add_done_callback(_PENDING_EFFORT_RESTORES.discard)
    await asyncio.shield(task)


#: Holds each shielded restore, so one a cancelled send left running is not collected.
_PENDING_EFFORT_RESTORES: set[asyncio.Future[None]] = set()


async def ensure_cron_slot(state: DashboardState, job: "CronJob") -> None:
    """Make an eligible job's tab exist — and carry its identity — at run START.

    :func:`inject_cron_result_to_dashboard` is the other creator site for a
    ``cron-{job.id}`` slot, and it runs only after the turn finishes — too late
    for a brand-new job's FIRST run: session-control caller identity resolves
    through the live slot table (``caller_slot_key`` matches the presented
    ``cron:{job_id}`` against each slot's link), so without this pre-create every
    verb a first run calls refuses with ``caller_unidentified`` — on exactly the
    run a person watches after creating the job. The dashboard-surface registry
    has the same first-run dependency for sub-agent event routing, completion
    injection, and widget/question/approval delivery. From the second run onward
    the previous delivery's slot covers all of it.

    Eligibility lives HERE, not at call sites: only a job that will get this
    tab at delivery anyway (``job.persistent_session and not
    job.hide_in_chat``) is pre-created. For everything else,
    no-tab / no-identity / no-dispatch stays the deliberate fail-closed
    contract — an ineligible job is untouched by this call.

    Cheap on every run after a successful hydration: an existing linked slot
    skips transcript rows, retrying only unreadable dismissal metadata. The first
    bind reads the ``cron:{id}`` history via
    :func:`prefetch_cron_history` (off-loop) BEFORE linking, because the link
    and the hydration must move together — see :func:`_bind_cron_slot`. The
    injection's own unlink guard then no-ops, so delivery behaves identically
    whether or not the tab was pre-created.
    """
    if not (job.persistent_session and not job.hide_in_chat):
        return
    # Resolved before the turn starts, so the turn's own session_create meets a
    # tab in the workspace the turn runs in, an already linked tab included.
    workspace = await asyncio.to_thread(cron_tab_workspace, job)
    # The tab this job had before a restart is the restore's to build.
    await owed_tabs.until_not_owed(state, f"cron-{job.id}", owed_tabs.WORK_WAIT_SECONDS)
    slot = state.get_slot(f"cron-{job.id}")
    if _held_by_another(slot):
        # Never adopted (see _bind_cron_slot). Returned before any transcript
        # read, and with no audit row: the result injection records the one
        # refusal per run.
        return
    if slot is not None and slot.linked_session_key:
        _place_cron_tab(slot, workspace)
        await prefetch_cron_dismissed(state, job.id)
        await restore_cron_turn_timeout(state, job.id)
        return
    history = await prefetch_cron_history(state, job.id, fresh=job.on_tab_close == "fresh")
    dismissed = await prefetch_cron_dismissed(state, job.id)
    line = await stored_cron_line(state, job.id)
    _bind_cron_slot(state, job, history, dismissed, workspace=workspace, stored_line=line)
    await restore_cron_turn_timeout(state, job.id)


def apply_cron_source_links_off(slot: Any, meta: dict[str, Any]) -> bool:
    """Restore a bound cron tab's chips-off switch from a READABLE metadata line.

    Fills only a switch still unread: a toggle committed while the read ran is
    newer than the line in hand, which is then dropped. Returns whether it applied.
    """
    if getattr(slot, "_source_links_off_hydrated", True):
        return False
    _restore_source_links_off(slot, meta)
    return True


def apply_cron_turn_timeout(slot: Any, meta: dict[str, Any]) -> bool:
    """Restore a bound cron tab's own turn time limit from a READABLE metadata line.

    A restore only fills a limit that is still unread. When the tab is already
    hydrated, a user's change or another restore committed while the metadata
    read ran, so the line in hand is older than the slot's own value and is
    dropped. Returns whether the line was applied.
    """
    if getattr(slot, "_turn_timeout_hydrated", True):
        return False
    slot.turn_timeout_secs = _validate_turn_timeout_secs(meta.get("turn_timeout_secs"))
    slot._turn_timeout_hydrated = True
    return True


async def restore_cron_turn_timeout(state: DashboardState, job_id: str) -> None:
    """Off-loop read of a just-bound cron tab's own turn time limit and chips-off switch.

    :func:`_bind_cron_slot` links the tab without reading the transcript's
    metadata line, so the limit and the ``source_links_off`` switch the tab had
    before it closed are still on disk only; the tab's saves carry them forward
    meanwhile. One read brings both back once the tab is bound to this job's
    transcript. A failed or unreadable read, or a tab rebound or already restored
    while the read ran, leaves the slot as it is, still carrying the on-disk
    values, and a later bind or run start retries. A restored switch that is on
    republishes the slots frame, which takes the chips off the card.
    """
    log = state.conversation_log
    if log is None:
        return
    slot = state.get_slot(f"cron-{job_id}")
    history_key = f"cron:{job_id}"
    if slot is None or not _cron_line_unread(slot):
        return
    if slot.linked_session_key != history_key:
        return
    try:
        meta, readable = await asyncio.to_thread(log.get_metadata_status, history_key)
    except Exception:
        return
    if not readable or state.get_slot(f"cron-{job_id}") is not slot:
        return
    if slot.linked_session_key != history_key:
        return
    # Each apply drops the line when its field was set while the read ran.
    apply_cron_turn_timeout(slot, meta)
    if apply_cron_source_links_off(slot, meta) and slot.source_links_off:
        state.push_slots_update()


def _cron_line_unread(slot: Any) -> bool:
    """Whether a bound cron tab still holds a field only its metadata line has."""
    return not getattr(slot, "_turn_timeout_hydrated", True) or not getattr(
        slot, "_source_links_off_hydrated", True
    )


def hydrate_slot_from_history(
    slot: Any, messages: list[dict[str, Any]], hidden: tuple[int, int] = (0, 0)
) -> None:
    """Load the newest ``CRON_TAB_HYDRATE_ROWS`` pre-loaded rows into a new slot.

    *hidden* is :data:`CronTabRows`'s count of the on-disk rows before *messages*
    that a display floor hides. Those and the rows of *messages* the cap leaves out
    are the slot's frozen prefix: a save keeps them, and the positions count them.

    Each row's ``meta`` rides along so a persisted ``meta.mid`` survives the
    round trip (``_ChatSlot.append`` preserves a supplied id and mints one only
    when absent). Dropping it would hand every hydrated row a FRESH id while
    the disk keeps the old ones: with the durable injection copies now
    id-carrying, the on-disk window region reads all-id, the slot-detail
    reconciliation selects the identity walk, no window id matches, and the
    whole hydrated history is served twice until the next flush rewrites it.
    """
    archived = 0
    if isinstance(messages, restored_rows.RestoredRows):
        archived = messages.archived
        restored_rows.note_files(slot, messages.files)
    capped = max(0, len(messages) - CRON_TAB_HYDRATE_ROWS)
    if hidden[0] or ((capped or archived) and not slot.messages):
        slot._disk_older_count = hidden[0] + capped
        restored_rows.set_position_base(
            slot, hidden[1] + durable_row_count(messages[:capped]), archived
        )
    # Only rows a reused slot held BEFORE this replay are skipped. Checking the
    # growing window would drop a replayed row that repeats an earlier one (a
    # second "yes"), and the next save would then write it ahead of the window.
    held = {m.get("content") for m in slot.messages}
    for msg in messages[-CRON_TAB_HYDRATE_ROWS:]:
        role = msg.get("role", "assistant")
        content = msg.get("content", "")
        if not content:
            continue
        content = redact_display_content(content)
        if content in held:
            continue
        ts = msg.get("ts")
        # The row's stored class wins, as _load_rehydrated_window replays it: a
        # Stop card's JSON class is its only record of being one, and the save
        # writes the window's classes back. The fallback stays this replay's own
        # (not default_row_cls), so a row with no stored class reads as before.
        cls = msg.get("cls")
        if not isinstance(cls, str) or not cls:
            cls = f"msg msg-{'a' if role == 'assistant' else 'u'}"
        slot.append(
            role,
            content,
            cls,
            # The row's own time, as _load_rehydrated_window replays it: the save
            # writes the window back, so a missing ts would stamp the reopen's time.
            ts=ts if isinstance(ts, str) else "",
            broadcast=False,
            meta=(msg["meta"] if isinstance(msg.get("meta"), dict) else None),
            mint_mid=False,
        )
        # The replies Regenerate kept: the save writes them back from the window.
        _attach_variants(slot, msg)
