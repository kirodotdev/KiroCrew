"""One consolidation pass end to end, and the billed LLM turn it runs on.

:meth:`_consolidate` snapshots a session's unconsolidated span, renders the prompt from
it and the current memory, runs one extraction turn through :meth:`_call_llm`, applies
the answer (history, preferences, projects, lessons, semantic and episodic memory, or one
atomic publication for a private member store), and then runs auto-skill detection. A
failed billed turn is charged through ``_note_failed_attempt``, and a finished span moves
the durable marker to the end of the PROMPTED prefix through ``_advance_history_marker``
(both stay on the class). Every
write is gated by ``memory.persistence_enabled`` and ``memory.writes_enabled``
(``_persistence_disabled``), checked before the pass is billed and again inside the
publication hold of the run's first commit. A pass claims the session's cross-process
consolidation lease (``history_consolidation_lease``) before its snapshot, keeps its
heartbeat while it runs, fences every durable write on the token and releases it in
``finally``; a busy session returns ``_CONSOLIDATION_BUSY``, a lost lease
``_CONSOLIDATION_REFUSED``. ``_facade_stream_and_collect_json`` reads ``kiro_crew.history`` at call
time, so a patch of ``kiro_crew.history.stream_and_collect_json`` reaches the turn.

Each function here whose first parameter is ``self`` is a ``HistoryConsolidator`` method:
the class binds it under the same name (``history_consolidation.py``), so it reads and
writes the consolidator's own fields and calls its siblings through ``self``.

Instance fields read: ``_archive_after_days``, ``_auto_skills_enabled``,
``_last_lifecycle``, ``_lesson_store``, ``_log``, ``_max_auto_skills``, ``_memory``,
``_migrated``, ``_running``, ``_seeded_keys``, ``_sessions``, ``_skills_loader``,
``_stale_after_days``, ``_vector_store``, ``on_abandoned``.

Instance fields written: ``_event_loop``, ``_last_lifecycle``, ``_running``.

Part of the ``kiro_crew.history_consolidation`` family: that module is the import path and
the patch surface; this owner imports only ``history_consolidation_span`` and
``history_consolidation_memory``.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import time as _time
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any

from kiro_crew.executors import run_in_embed_pool  # noqa: F401 - facade re-export
from kiro_crew.history_consolidation_memory import (
    _audit_oversized_semantic,
    _is_plausible_memory_file,
    _refuse_oversized_semantic,
    _refused_semantic_note,
    _refused_semantic_notice,
    _reroute_lesson_semantic_keys,
    _semantic_snapshot,
    _session_facets,
    _update_refused_semantic_note,
    _withhold_unseen_deletes,
)
from kiro_crew.history_consolidation_selection import _record_rotation, _select_semantic_block
from kiro_crew.history_consolidation_span import (
    _CONSOLIDATION_BUSY,
    _CONSOLIDATION_DEFERRED,
    _CONSOLIDATION_EMPTY,
    _CONSOLIDATION_MAX_HEAD_SLICES,
    _CONSOLIDATION_REFUSED,
    _CONSOLIDATION_STALE,
    AttemptedSpan,
    PrefsWindow,
    _consolidation_chunk,
    _consolidation_head_content,
    _ConsolidationNotDispatched,
    _ConsolidationRefusedSentinel,
    _ConsolidationReplyUnusable,
    _fmt_message,
    _head_exceeds_budget,
    _head_slice_ceiling_reached,
    _LeaseLostMidRun,
    _lesson_extraction_disabled,
    _persistence_disabled,
    _PersistenceDisabledMidRun,
    _prompt_rows,
    _RunCommitState,
    _slice_head_for_budget,
)
from kiro_crew.lesson_validation import LESSON_APPLIES_INSTRUCTION
from kiro_crew.llm_helpers import ToolApprovalPolicy, background_turn
from kiro_crew.vector_memory_constants import (
    _MAX_CONSOLIDATION_SEMANTIC_VALUE_CHARS,
    _MAX_EPISODIC_PER_CONSOLIDATION,
    _MAX_LESSONS_PER_CONSOLIDATION,
    _MAX_SEMANTIC_PER_CONSOLIDATION,
)

if TYPE_CHECKING:
    from kiro_crew.history_consolidation import HistoryConsolidator


def _facade_stream_and_collect_json(*args: Any, **kwargs: Any) -> Awaitable[dict | None]:
    from kiro_crew import history as history_facade

    return history_facade.stream_and_collect_json(*args, **kwargs)


async def _consolidate(
    self: HistoryConsolidator,
    key: str,
    include_history: bool = True,
    *,
    prefs_window: PrefsWindow | None = None,
    defer_unattended: bool = False,
) -> _ConsolidationRefusedSentinel | None:
    """Run LLM consolidation for a session.

    Returns :data:`_CONSOLIDATION_REFUSED` when the retry-eligibility gate
    refuses the span, its transcript changes during extraction, or the
    pass loses its consolidation lease to a peer, and
    :data:`_CONSOLIDATION_BUSY` when another process already holds that
    lease, and :data:`_CONSOLIDATION_EMPTY` when a preference-only pass
    (*include_history* False) got no usable answer; every other completion
    returns ``None``. Callers distinguish
    any of them from a completed pass with :func:`_no_pass_ran`, never
    against one instance. A changed source remains pending rather than consuming
    the failure/abandon budget of a different span.

    *prefs_window* is the preference-only caller's window: the pass
    prompts from its ``start`` and records the absolute count it covered in its
    ``end`` (see :class:`PrefsWindow`). Ignored by a history pass.

    *defer_unattended* is set by the automatic entry points only: with
    ``memory.defer_unattended_consolidation`` on, a span no person sent a row of
    returns :data:`_CONSOLIDATION_DEFERRED` before anything is prompted
    (:mod:`kiro_crew.consolidation_defer`).
    """
    # Every store pass below runs on the background memory pool (mc-membg), so a
    # backlog of consolidations never holds an mc-embed worker a turn needs.
    from kiro_crew.consolidation_gate import consolidation_pass_gate as _consolidation_pass_gate
    from kiro_crew.executors import run_in_memory_background_pool as _run_in_memory_background_pool

    # Capture the gateway loop so the thread-offloaded _process_auto_skills
    # can schedule the async dedupe judge back onto it.
    self._event_loop = asyncio.get_running_loop()
    # Flipped once the prompt actually reaches the provider, which is what
    # makes a failure expensive: everything before that point is free to
    # retry, everything after costs a turn that produced nothing durable.
    billed = False
    total = 0
    generation_at_snapshot = 0
    # Held from the acquisition below to the finally block. Declared out here
    # so the release is reachable from paths that return before it is taken.
    lease: str | None = None
    lease_heartbeat: asyncio.Future | None = None
    lease_lost = False
    gate: asyncio.Semaphore | None = None
    owner = asyncio.current_task()

    def _abort_lost_lease() -> None:
        nonlocal lease_lost
        lease_lost = True
        if owner is not None:
            owner.cancel()

    # The span identity any failure charge is stamped with. Rebuilt from the
    # snapshot below; the zero value only ever reaches a charge if the snapshot
    # itself raised, and that path is not billed.
    # circular import: kiro_crew.history re-exports this module
    from kiro_crew.history import (
        TranscriptWithheld,
        is_incognito_transcript,
        transcript_lock_stems,
    )

    attempted = AttemptedSpan(0, 0, 0, 0)
    commit_state = _RunCommitState()
    # The output being published, named in the warning when a later hold is
    # refused after an earlier output committed (see the Withheld arm below).
    stage = "publication"
    # The pass's member model calls (extraction, kind labels, lesson quotes) share
    # one engine process, retired in the finally below. Function-local: a
    # module-level name here would join the facade's served surface.
    from kiro_crew.llm_helpers import (
        begin_member_consolidation_pass,
        end_member_consolidation_pass,
    )

    member_pass = begin_member_consolidation_pass()
    try:
        # Persistence global switch, checked here as well as in the automatic
        # entry points so the manual triggers (POST /api/memory/consolidate,
        # ``kirocrew consolidate``) are covered too. The REFUSED sentinel
        # gives the entry-point done-callbacks the right semantics for free:
        # no pass ran, so offsets must not advance and throttles must not be
        # set.
        #
        # INSIDE the try, so the finally below clears self._running. The
        # entry points add the key before scheduling this task and their
        # done-callbacks never discard it, so returning ahead of the try
        # would strand the key and refuse every later consolidation for that
        # session — reachable when the switch is flipped off in the gap
        # between create_task and the task's first line.
        if await asyncio.to_thread(_persistence_disabled):
            self._logger.info("consolidation skipped for %s: automatic memory writes are off", key)
            return _CONSOLIDATION_REFUSED

        from kiro_crew.execution_context import read_session_execution

        execution = await asyncio.to_thread(read_session_execution, key)
        if execution is not None and execution.memory_mode != "persistent":
            return _CONSOLIDATION_REFUSED

        metadata = await asyncio.to_thread(self._log.get_metadata, key)
        if isinstance(metadata, dict) and is_incognito_transcript(metadata.get("memory_mode")):
            return _CONSOLIDATION_REFUSED
        # One pass at a time in this process. Queued before the lease, so a
        # waiting pass holds no cross-process claim and its key stays in
        # _running, which keeps duplicate triggers for it a no-op.
        waiting = _consolidation_pass_gate()
        await waiting.acquire()
        gate = waiting
        # Acquire before reading the authoritative span: a peer may have
        # completed it since scheduling, and busy callers need no snapshot.
        acquisition = asyncio.create_task(asyncio.to_thread(self._acquire_consolidation_lease, key))
        try:
            lease = await asyncio.shield(acquisition)
        except asyncio.CancelledError:
            # A worker cannot be cancelled mid-CAS. Recover its token so
            # finally releases a claim written during cancellation.
            lease = await acquisition
            raise
        if lease is None:
            self._logger.info("_consolidate skipped for %s: consolidation already in flight", key)
            return _CONSOLIDATION_BUSY
        # Every durable write from here on is fenced on this token: a peer
        # that takes the lease over while this pass runs (its renewals having
        # failed past the ceiling) refuses the remaining outputs instead of
        # publishing the span a second time.
        commit_state.lease_token = lease
        # Keep proving the holder is working for as long as the pass runs.
        # The ceiling measures silence, and everything after this line —
        # the prompt, the provider turn, the memory writes — is one stretch
        # of it with no natural place to stamp liveness.
        lease_heartbeat = asyncio.ensure_future(
            self._heartbeat_consolidation_lease(key, lease, _abort_lost_lease)
        )

        # Atomically snapshot the unconsolidated tail, the total message
        # count (the absolute offset handed to mark_consolidated below), and
        # the rotation generation under ONE lock hold. Reading them as
        # separate calls let an append trigger a rotation between them,
        # pairing a pre-rotation offset with a post-rotation generation —
        # mark_consolidated would then see matching generations and apply
        # the stale offset (retained-count fallback misses it too), silently
        # dropping messages from extraction. Offloaded to a worker thread:
        # _consolidate runs on the gateway event loop and _locked/file IO is
        # blocking (same rationale as the mark_consolidated offload below).
        # ``withhold_restricted``: the two privacy checks above read the line
        # BEFORE this snapshot, and a writer can tighten it in between (a
        # same-key hand-over landing a restricted tab's rows under a line
        # that was persistent a moment ago). The snapshot re-reads the line
        # under the same lock as the rows and refuses them together, so no
        # rows a restricted line governs ever reach the prompt below.
        # The lease is re-checked under the same lock hold, so the span
        # read here is one this pass still owns.
        #
        # Only the rows this pass can use are decoded. A pass prompts one
        # budget-sized chunk (``_consolidation_chunk``), so the read stops a few
        # rows past the first row that does not fit; a prefs-only pass starts
        # at its own window. A long unconsolidated tail (a channel member's
        # transcript can carry 70 000+ rows) is then never held whole. The one
        # rule that reads the whole span, the unattended-deferral check, only
        # applies to a span shorter than ``DEFER_MAX_ROWS``, so that span is
        # read whole.
        from kiro_crew.consolidation_defer import DEFER_MAX_ROWS
        from kiro_crew.consolidation_defer import configured as _defer_configured

        def _window_complete(rows: list[dict]) -> bool:
            # More than a few rows past the chunk: the chunk cannot change.
            return len(rows) - len(_consolidation_chunk(rows)) > 32

        def _plan(offset: int, total: int, generation: int):
            start = offset
            if (
                not include_history
                and prefs_window is not None
                and prefs_window.generation in (None, generation)
            ):
                start = offset + min(max(0, prefs_window.start - offset), total - offset)
            if defer_unattended and total - start < DEFER_MAX_ROWS and _defer_configured():
                return start, None
            return start, _window_complete

        def leased_snapshot():
            with self._log.locked_stems(transcript_lock_stems(key)):
                if lease is None or not self._lease_is_current(key, lease):
                    raise _LeaseLostMidRun(key)
                return self._log.snapshot_for_consolidation(
                    key, withhold_restricted=True, plan=_plan
                )

        try:
            (
                unconsolidated,
                total,
                generation_at_snapshot,
                sub_offset_at_snapshot,
            ) = await asyncio.to_thread(leased_snapshot)
        except TranscriptWithheld:
            return _CONSOLIDATION_REFUSED
        # A bounded read says where its rows sit; a plain list (an unbounded
        # reader) is the whole tail from the marker.
        # Function-local: a module-level name here would join the facade's surface.
        from kiro_crew.history_marker import ConsolidationRows

        if isinstance(unconsolidated, ConsolidationRows):
            window_start = unconsolidated.start
            offset = unconsolidated.offset
        else:
            window_start = offset = total - len(unconsolidated)
            if (
                not include_history
                and prefs_window is not None
                and prefs_window.generation in (None, generation_at_snapshot)
            ):
                skip = min(max(0, prefs_window.start - offset), len(unconsolidated))
                unconsolidated = unconsolidated[skip:]
                window_start = offset + skip
        # ``unconsolidated`` holds rows ``[window_start, window_start + n)``;
        # ``window_start`` is the marker except for a prefs-only pass.
        # Transcript caches may share nested message dictionaries with an
        # editor. Freeze the submitted evidence before awaiting the model.
        unconsolidated = copy.deepcopy(list(unconsolidated))
        reached_total = window_start + len(unconsolidated) >= total
        if not include_history and prefs_window is not None:
            # Covered unless the span below is narrower. Every None return
            # before it has nothing left to prompt.
            prefs_window.end = total
            prefs_window.snapshot_generation = generation_at_snapshot
        if offset >= total:
            if key in self._seeded_keys:  # a finished seed stops being re-read
                self._forget_key(key)
            return None
        # Display-only rows (``notice``) are text drawn for the person
        # reading the transcript, not conversation: the Slack thread-parent
        # row is untrusted text whose only route to a model is a fenced block.
        # They never reach the prompt below, but they stay in
        # ``unconsolidated`` and ``total``, so a history pass can move
        # its offset past them. A span of nothing else has nothing to
        # learn from, so no model call is made; a history pass also marks
        # it consolidated, and a skill-detection pass leaves the offset
        # to that pass as every other early return here does.
        if not _prompt_rows(unconsolidated):
            if include_history:
                await asyncio.to_thread(
                    self._mark_consolidated_fenced, key, total, generation_at_snapshot, lease
                )
            return None
        # Retry-eligibility choke point: every entry point funnels through
        # this function, so a span inside its durable backoff is refused
        # here — before anything that can bill a provider turn — even if a
        # caller has no pre-check of its own (a future entry point, or one that
        # raced the backoff being recorded). The callers' pre-checks are
        # scheduling short-circuits and UX (the dashboard trigger's 429). The
        # count comes from the atomic snapshot above, and retry_eligible costs
        # one metadata-line read, in a worker thread. The refusal returns a
        # sentinel rather than raising: the finally block still releases
        # self._running and the callers' done-callbacks run normally (so the key
        # is never stranded), while the sentinel lets those callbacks tell a
        # refusal from a completed pass and leave their bookkeeping untouched.
        if not await asyncio.to_thread(self.retry_eligible, key, message_count=total):
            self._logger.info("_consolidate refused for %s: consolidation retry backoff", key)
            return _CONSOLIDATION_REFUSED
        # Freeze the whole span identity from that one snapshot. The offset is
        # derived rather than returned because the snapshot slices at it
        # (``messages[offset:]``), so the subtraction is exact and comes from
        # the same lock hold — no second read that a concurrent rotation could
        # land between. A failure charge stamped with these values describes
        # what the turn attempted even if the file changed underneath it.
        # Bound what this pass prompts, and mark exactly that. History
        # consolidation owns a durable marker, so a bounded prompt is only
        # safe if the marker follows the prompt rather than the snapshot:
        # advancing to `total` after prompting a prefix is the same silent
        # loss the bound exists to prevent, just moved.
        #
        # A prefs-only pass is bounded the same way, against its own window:
        # it does not move the history marker, only the threshold caller's
        # own offset, so it starts there (``prefs_window.start``), prompts the
        # OLDEST budget-sized chunk, and reports the count it covered back
        # through ``prefs_window.end``. The caller advances to that count,
        # never to the snapshot total, so the rest of the window is prompted
        # by later passes rather than skipped. The oldest chunk, not the
        # newest: a newest-only prompt would leave everything between the
        # offset and that chunk to the history pass alone. Unbounded, one
        # 64 MB chat sent a 12.5M-character prompt whose reply was truncated,
        # and the pass failed and retried forever.
        prefs_skip = 0
        if include_history:
            chunk = _consolidation_chunk(unconsolidated)
        else:
            # A window counted under another generation counts rows a rotation
            # or rewrite replaced: skipping by it would drop the new rows.
            if prefs_window is not None and prefs_window.generation in (
                None,
                generation_at_snapshot,
            ):
                prefs_skip = window_start - offset
            prefs_rows = unconsolidated
            if not _prompt_rows(prefs_rows):
                # The window holds display-only rows at most: nothing to learn,
                # and the window is covered (``end`` is already ``total``).
                return None
            chunk = _consolidation_chunk(prefs_rows)
        # Every refusal above comes first; nothing before this line can bill a
        # turn. The rows read are all this pass would prompt (the whole durable
        # span, or the prefs window), not only the first budget-sized chunk.
        if defer_unattended:
            # Function-local: a module-level name here would join the facade's surface.
            from kiro_crew.consolidation_defer import defer_unattended_span

            # A window that stops short of the total is a span of at least
            # ``DEFER_MAX_ROWS`` rows (or deferral is off): never deferred.
            span_rows = unconsolidated
            if reached_total and await asyncio.to_thread(defer_unattended_span, key, span_rows):
                self._logger.info(
                    "consolidation deferred for %s: %d row(s), none sent by a person",
                    key,
                    len(span_rows),
                )
                return _CONSOLIDATION_DEFERRED
        # A prefs-only chunk that is one message larger than the budget is
        # prompted as that message's first budget-sized slice. Whole, it
        # breaks the bound; refused, it wedges the window behind it. The
        # window still moves past the whole message, and the history pass
        # reads all of it slice by slice under its durable sub-offset.
        prefs_head_cut = False
        if not include_history:
            prefs_prompted = _prompt_rows(chunk)
            if len(prefs_prompted) == 1 and _head_exceeds_budget(prefs_prompted[0]):
                prefs_head = prefs_prompted[0]
                prefs_slice = _slice_head_for_budget(prefs_head, 0)[0]
                chunk = [prefs_slice if m is prefs_head else m for m in chunk]
                prefs_head_cut = True
        # Sub-message chunking. When history consolidation's bounded chunk is
        # a single message that alone exceeds the budget (the
        # returned-it-anyway case in _consolidation_chunk), prompting it whole
        # is rejected by any provider with a context ceiling, so the span
        # would only ever reach the abandon path and lose the whole message.
        # Instead slice a budget-sized, stable-boundary window of its content
        # from the durable sub-offset and prompt only that. The message
        # marker stays put until the LAST slice succeeds; a non-final slice
        # advances the durable sub-offset instead, so the next pass resumes
        # where this one stopped and the attempt cap can abandon at most one
        # slice rather than the message.
        #
        # Only history passes own the durable marker and sub-offset; a
        # prefs-only pass cuts an oversized head once (above) and never
        # resumes inside it.
        sub_offset_prompted = 0
        sub_slice_is_last = False
        is_sub_slice = False
        # The chunk is message-aligned and may carry display-only rows (a
        # ``notice`` such as an AutoNudge) alongside the one rendered head —
        # ``_consolidation_chunk`` keeps those rows inside the prefix even
        # though no prompt renders them. The slicing decision is about the
        # PROMPTED rows, so test ``_prompt_rows(chunk)``: a sole rendered head
        # that alone exceeds the budget is sliced regardless of how many
        # display-only rows sit beside it. Guarding on ``len(chunk) == 1``
        # instead let a notice next to an oversized head make the chunk two
        # rows long, skip slicing, prompt the whole head, and abandon the
        # entire message at the attempt cap without extraction — the exact
        # data loss this path exists to prevent.
        prompt_rows = _prompt_rows(chunk) if include_history else chunk
        if include_history and len(prompt_rows) == 1 and _head_exceeds_budget(prompt_rows[0]):
            # Per-head slice ceiling. Each pass slices one budget-sized piece
            # of an over-budget head and the next pass resumes at the durable
            # sub-offset, so a head near the transcript cap would slice into
            # ~160 sequential consolidation LLM calls, each holding up every
            # message behind it — the per-head cost would scale with the
            # message's size unbounded. Once the sub-offset has reached
            # ``_CONSOLIDATION_MAX_HEAD_SLICES`` whole spans into the head AND
            # more than one slice of content still remains, retire the
            # remainder the same bounded, FAIL-SAFE way the attempt cap
            # retires an unprocessable span: advance the marker past the
            # whole chunk, log the reason, and fire the user-facing abandon
            # notice — never silently (silently marking unread content
            # consolidated loses it for good). A head whose
            # remainder fits one more slice is NOT retired; it drains in full,
            # so no span that would fit a single extra slice is dropped
            # unread. The already-sliced prefix keeps whatever it extracted;
            # the tail behind the head consolidates on the next pass with its
            # own fresh budget.
            if _head_slice_ceiling_reached(prompt_rows[0], sub_offset_at_snapshot):
                stripped = _consolidation_head_content(prompt_rows[0])
                resume = (
                    sub_offset_at_snapshot if 0 <= sub_offset_at_snapshot < len(stripped) else 0
                )
                remainder = max(0, len(stripped) - resume)
                reason = (
                    f"per-head slice ceiling reached "
                    f"(~{_CONSOLIDATION_MAX_HEAD_SLICES} budget spans consolidated)"
                )
                self._logger.warning(
                    "Retiring consolidation head for %s after ~%d budget "
                    "spans (%s): the message's remaining %d characters are "
                    "marked consolidated WITHOUT a memory pass to bound the "
                    "per-head cost; the tail behind it consolidates next pass",
                    key,
                    _CONSOLIDATION_MAX_HEAD_SLICES,
                    reason,
                    remainder,
                )
                try:
                    await asyncio.to_thread(
                        self._mark_consolidated_fenced,
                        key,
                        offset + len(chunk),
                        generation_at_snapshot,
                        lease,
                    )
                except _LeaseLostMidRun:
                    raise
                except Exception:
                    self._logger.warning(
                        "Could not retire consolidation head for %s", key, exc_info=True
                    )
                    return _CONSOLIDATION_REFUSED
                callback = self.on_abandoned
                if callback is not None:
                    try:
                        callback(
                            key,
                            len(chunk),
                            reason,
                            char_count=remainder,
                            last_slice=True,
                            retired=True,
                        )
                    except Exception:
                        self._logger.debug(
                            "Abandoned-consolidation callback failed for %s",
                            key,
                            exc_info=True,
                        )
                return None
            is_sub_slice = True
            (
                sliced_head,
                sub_slice_start,
                sub_offset_prompted,
                sub_slice_is_last,
            ) = _slice_head_for_budget(prompt_rows[0], sub_offset_at_snapshot)
            # Keep the unrendered rows in the span's prompted extent: the
            # marker must advance past them with the head on the final slice,
            # or they would be re-counted into the next chunk forever. Every
            # row beside the head is one ``_prompt_rows`` leaves out (a
            # display-only row or a warm task brief row), so rebuild the chunk
            # as all of them in their original order with the single rendered
            # head replaced by its slice. Dropping a brief row here would land
            # the final slice's marker on the head and slice it all again.
            chunk = [sliced_head if m is prompt_rows[0] else m for m in chunk]
            # The message marker advances past the WHOLE chunk prefix (head
            # plus the unrendered rows carried with it) ONLY on the final
            # slice; a non-final slice leaves it at ``offset`` and records
            # progress through the sub-offset. ``sub_prompted`` carries the
            # char offset this slice reached so the retry accounting can tell
            # one slice of the head from the next and keep its cap through
            # message growth behind the head. ``sub_offset`` is the clamped
            # start the slice actually used, not the raw snapshot value.
            attempted = AttemptedSpan(
                total=total,
                generation=generation_at_snapshot,
                offset=offset,
                prompted=offset + (len(chunk) if sub_slice_is_last else 0),
                sub_offset=sub_slice_start,
                sub_prompted=sub_offset_prompted,
            )
        else:
            attempted = AttemptedSpan(
                total=total,
                generation=generation_at_snapshot,
                offset=offset + prefs_skip,
                prompted=offset + prefs_skip + len(chunk),
            )
        if not include_history and prefs_window is not None:
            prefs_window.end = attempted.prompted

        # Resolve the owning execution once. V2 learning requires its exact
        # database; only V1 retains Markdown and JSONL learning handles.
        from kiro_crew.context import store_of_session
        from kiro_crew.memory_stores import memory_store_version

        # Resolve through the same strict metadata reader as interactive
        # turns before any consolidation provider or memory write starts.
        def _resolve_memory_identity() -> tuple[str, bool]:
            store_name = (
                execution.store.legacy_name
                if execution is not None
                else store_of_session(self._log, key)
            )
            return store_name, bool(store_name and memory_store_version(store_name) == 2)

        store_name, member_memory = await asyncio.to_thread(_resolve_memory_identity)

        # A pending model result cannot authorize writes from a deleted or edited
        # transcript, or outrank a newer user turn; both write paths ask this at
        # their write boundary (Crew's own stores below, a provider's above).
        async def _transcript_moved() -> _ConsolidationRefusedSentinel | None:
            try:
                (
                    latest,
                    latest_total,
                    latest_generation,
                    latest_sub_offset,
                ) = await asyncio.to_thread(
                    lambda: self._log.snapshot_for_consolidation(
                        key,
                        withhold_restricted=True,
                        recheck=(window_start, len(unconsolidated), total),
                    )
                )
            except TranscriptWithheld:
                self._logger.info(
                    "Discarding consolidation result for %s: the transcript became restricted "
                    "during extraction",
                    key,
                )
                return _CONSOLIDATION_REFUSED
            latest_window: list[dict] | None
            if isinstance(latest, ConsolidationRows) and latest.appended is not None:
                latest_offset = latest.offset
                latest_window = list(latest)
                latest_appended = latest.appended
            else:
                # A plain list is the whole tail from the marker.
                latest_offset = latest_total - len(latest)
                lo = window_start - latest_offset
                latest_window = latest[lo : lo + len(unconsolidated)] if lo >= 0 else None
                latest_appended = latest[max(0, total - latest_offset) :]
            if (
                latest_generation != generation_at_snapshot
                or latest_total < total
                or latest_offset != offset
                or latest_window != unconsolidated
                or any(row.get("role") == "user" for row in latest_appended)
                # A sub-slice this run read started at ``sub_offset_at_snapshot``.
                # If the durable sub-offset moved while the model was thinking
                # (another process extracted an earlier slice of the same head),
                # this result describes a slice other than the one now at the
                # offset, so it must not advance anything. The generation check
                # above misses this: a sub-offset advance does not bump the
                # generation.
                or (is_sub_slice and latest_sub_offset != sub_offset_at_snapshot)
            ):
                self._logger.info(
                    "Discarding consolidation result for %s: conversation changed during extraction",
                    key,
                )
                return _CONSOLIDATION_STALE
            return None

        # A provider that replaces Crew's memory takes the span here, before any
        # of Crew's own stores is opened (``memory_provider/consolidation.py``).
        from kiro_crew.memory_provider.chokepoints import session_route

        memory_route = await asyncio.to_thread(session_route, store_name, key)
        if memory_route.replaces:
            from kiro_crew.memory_provider import consolidation as _provider_pass

            assert lease is not None
            return await _provider_pass.publish(
                self,
                key,
                memory_route,
                store_name=store_name,
                execution=execution,
                chunk=chunk,
                attempted=attempted,
                lease=lease,
                include_history=include_history,
                commit_state=commit_state,
                transcript_moved=_transcript_moved,
                refused=_CONSOLIDATION_REFUSED,
                prestripped=is_sub_slice or prefs_head_cut,
            )
        # V2 anchors are owner-managed essentials. Extract proposed facts
        # through the revision-aware structured path; never let a legacy
        # whole-file rewrite remove their rules or age out project guides.
        allow_markdown_updates = not self._migrated and not member_memory
        meta = metadata
        facets = _session_facets(meta, key)
        ws_name = meta.get("workspace")
        lessons_store = self._lesson_store
        if store_name:
            from kiro_crew.context import ContextBuilder

            vector_store = await ContextBuilder.ensure_store(store_name)
            memory = await asyncio.to_thread(ContextBuilder.get_memory_for, memory_store=store_name)
            lessons_store = (
                None
                if member_memory
                else await asyncio.to_thread(
                    ContextBuilder.get_lessons_for, memory_store=store_name
                )
            )
            # May be None when the store could not be stood up; the writes
            # below then skip the vector tier rather than falling back to the
            # global store. Losing a semantic row is recoverable, writing it
            # into another crew's memory is not.
        elif ws_name:
            from kiro_crew.context import ContextBuilder

            memory = await asyncio.to_thread(ContextBuilder.get_memory_for, ws_name)
            vector_store = self._vector_store
        else:
            memory = self._memory
            vector_store = self._vector_store

        source_id = ""
        if member_memory:
            if vector_store is None:
                raise RuntimeError("Member memory database is unavailable")
            # The receipt identity. For an ordinary message-aligned span this
            # is the pre-existing 5-element key, left byte-for-byte unchanged
            # so already-written receipts still match. A sub-slice of an
            # over-budget head shares (key, generation, offset) with every
            # OTHER slice of the same head, so without the sub-offset two
            # distinct slices would collide on one receipt — a slice-2 run
            # would replay slice-1's receipt and advance the wrong state.
            # Appending the sub-offset only when sub-slicing keeps the two
            # cases apart without churning the common case.
            source_id_parts: list = [
                key,
                generation_at_snapshot,
                attempted.offset,
                include_history,
                # The prefs-only span's end. A tail that fits the budget ends
                # at ``total``, so its receipt id is unchanged.
                None if include_history else attempted.prompted,
            ]
            if is_sub_slice:
                source_id_parts.append(attempted.sub_offset)
            source_id = hashlib.sha256(json.dumps(source_id_parts).encode("utf-8")).hexdigest()
            committed = await asyncio.to_thread(vector_store.consolidation_receipt, source_id)
            if committed is not None:
                from kiro_crew.vector_memory import consolidation_source_digest

                count = committed["source_count"]
                # The committed run hashed exactly what it put in front of the
                # model: for a sub-slice that is the PROMPTED rows of the
                # chunk (``_prompt_rows`` drops the display-only ``notice``
                # rows ``_consolidation_chunk`` carries beside the sliced
                # head), for an ordinary span the plain prefix. Compare
                # against the SAME shape here, or a sub-slice receipt — whose
                # stored digest is over the prompted rows — could never be
                # recognised (``unconsolidated[:count]`` is the WHOLE head).
                # Hashing the prompted rows rather than the raw chunk also
                # keeps the receipt replayable when a one-time orphan
                # transcript migration later drops an older display-only
                # notice in at the marker: a row the prompt never rendered
                # must not change the fingerprint, or every replay raises
                # below and the head wedges in environment-failure backoff.
                # A prefs-only receipt hashed its chunk, which starts at the
                # window and may carry a cut head: compare that same chunk.
                if is_sub_slice:
                    replay_source = _prompt_rows(chunk)
                elif include_history:
                    replay_source = unconsolidated
                else:
                    replay_source = chunk
                if (
                    len(replay_source) < count
                    or await asyncio.to_thread(consolidation_source_digest, replay_source[:count])
                    != committed["source_digest"]
                ):
                    raise ValueError(
                        "Committed consolidation source changed before acknowledgement"
                    )
                if include_history:
                    if is_sub_slice:
                        # A sub-slice receipt. ``source_id`` folds the
                        # sub-offset in and the digest matched the same
                        # ``source_count``, so this replay's ``attempted``
                        # describes the SAME slice the committed run did.
                        # Re-apply its durable advance (the sub-offset for a
                        # non-final slice, the message marker for the final
                        # one) rather than a bare ``source_total``, which for
                        # a non-final slice is the unmoved message offset and
                        # would wrongly drop the sub-offset.
                        await self._advance_history_marker(key, attempted, lease)
                    else:
                        # The ordinary message-aligned receipt: advance to the
                        # EXACT prefix the committed run extracted
                        # (``source_total``), never this replay's possibly-
                        # larger snapshot — appended messages must stay unread.
                        await asyncio.to_thread(
                            self._mark_consolidated_fenced,
                            key,
                            committed["source_total"],
                            generation_at_snapshot,
                            lease,
                        )
                return None

        # The sub-slice chunk carries a head already image-ref-stripped over
        # the WHOLE head (:func:`_consolidation_head_content`); render it with
        # ``prestripped=True`` so ``_fmt_message`` does not strip a second
        # time. A re-strip of a slice that begins mid-fence misreads the
        # fenced block as prose and would replace a preserved path. A plain
        # message-aligned prefix (``is_sub_slice`` False) is a whole message
        # and is stripped once in ``_fmt_message`` as before.
        conversation = "\n".join(
            _fmt_message(m, prestripped=is_sub_slice or prefs_head_cut) for m in _prompt_rows(chunk)
        )

        current_prefs, current_projects = await asyncio.to_thread(
            lambda: (memory.read_preferences(), memory.read_projects())
        )

        # Build prompt keys dynamically based on consolidation type
        keys: list[str] = []
        if include_history:
            keys.append(
                '"history_entry": A concise paragraph (2-5 sentences) summarizing '
                "what happened. Use local time [YYYY-MM-DD HH:MM]. Focus on "
                "decisions, outcomes, facts. "
                "If nothing worth remembering happened (no decision, outcome or "
                'fact), return an empty string "" and never a placeholder such as '
                '"No substantive conversation occurred". A scheduled or automated '
                "run that did real work still gets an entry."
            )

        # Structured memory extraction (when vector store is available).
        # Reads the RESOLVED store, never ``self._vector_store``: the rows
        # fetched here go into the prompt, and the prompt instructs the model
        # to update and delete them. Fetching globally would show crew B the
        # operator's semantic table and let its consolidation turn delete it.
        has_vector = vector_store is not None
        refused_note: list[dict] = []
        pref_mode = "off"
        rotation_after: str | None = None
        rotation_last: str | None = None
        if has_vector and vector_store is not None:
            private_policy = getattr(vector_store, "algorithm_version", "v1") == "v2"
            # Offload: each page of the fetch serializes on the store's _db_lock,
            # and this coroutine runs on the gateway event loop — a worker
            # holding the lock (backfill's FAISS rebuild, reconcile's bulk
            # UPDATEs) would otherwise block the whole loop here.
            selection, fetched_in, current_semantic, semantic_entries = await _semantic_snapshot(
                self._logger,
                vector_store,
                private_policy=private_policy,
                run_pool=_run_in_memory_background_pool,
            )
            # The PROMPT's copy of the table is bounded. The keys the bounded
            # copy shows travel with it: a row the model never read is not its
            # to delete.
            (semantic_json, _, semantic_visible, rotation_last), rotation_after = (
                await _select_semantic_block(
                    self._logger,
                    key,
                    vector_store,
                    current_semantic,
                    semantic_entries,
                    selection=selection,
                    chunk=chunk,
                    is_sub_slice=is_sub_slice,
                    fetched_in=fetched_in,
                    run_pool=_run_in_memory_background_pool,
                )
            )
            # Values an earlier pass of this session refused for size; dropped below
            # once this pass has written its answer.
            refused_note = await asyncio.to_thread(_refused_semantic_note, vector_store, key)
            semantic_json += _refused_semantic_notice(refused_note)
            # The writers read every key as it was before the model call, but
            # only these fields of it: a correction is verified against all
            # three, and the V1 writer retires the old ``value_json``. The page
            # rows and the entry list the block was cut from go here, so the
            # model turn does not hold them.
            semantic_snapshot = {
                row["key"]: {
                    field: row[field]
                    for field in ("value_json", "updated_at", "record_revision")
                    if field in row
                }
                for row in current_semantic
            }
            del current_semantic, semantic_entries
            semantic_fields = (
                '"delete": false, "metadata": {"category": "contact", "subject": "user", '
                '"predicate": "work_email", "scope": "", "source_ref": "brief evidence", '
                '"valid_from": "ISO date only if stated", "valid_until": "ISO date only if stated"}}. '
                "Metadata is optional: omit unknown dates/identity; do not guess them. "
                "For an explicit user replacement, add correction_quote containing an exact user quote "
                "with both old and new values and replacement language. Never fabricate a quote. "
                "Keep one atomic fact per key. The subject/predicate/scope tuple is exact identity, "
                "so retain it for updates and do not reuse it for a different person or project. "
                if private_policy
                else '"delete": false}. '
            )
            from kiro_crew import memory_pref_kind_routing as _pref_kinds
            from kiro_crew.memory_kind_routing import configured_kind_routing_mode

            # The prompt asks for no kind under any mode: enforce labels the items
            # in one separate call.
            routing_mode = await asyncio.to_thread(configured_kind_routing_mode)
            # Read once, so the prompt and the routing agree; only enforce adds a line.
            pref_mode = await asyncio.to_thread(_pref_kinds.configured_mode)
            deletion_policy = (
                'To propose removal of a stale/invalidated key, set "delete": true. '
                "Changes to existing values and deletions require owner review; confidence does not authorize overwrites. "
                if private_policy
                else 'To DELETE a stale/invalidated key, set "delete": true (e.g. pet died → delete '
                "user.pet.name; project cancelled → delete project.x.status). "
            )
            keys.append(
                '"semantic": Array of structured facts to remember long-term. '
                'Each: {"key": "<dotted.key>", "value": <json_value>, "confidence": 0.0-1.0, '
                + semantic_fields
                + "Rules: keys must start with pref.*, project.*, or user.* "
                "(e.g. pref.color, user.favorite_language, project.name). "
                + _pref_kinds.prompt_rule_for(pref_mode)
                + "confidence 1.0 = user stated, 0.8-0.9 = clearly implied, <0.8 = uncertain (rejected). "
                "value must be a JSON primitive (string, number, boolean) — NOT objects or arrays. "
                f"Each value is at most {_MAX_CONSOLIDATION_SEMANTIC_VALUE_CHARS} characters: "
                "a longer one is refused whole, never shortened, so split a long fact into "
                "separate keys yourself, one fact per key. "
                "IMPORTANT: Check existing semantic memory above. If a key already covers "
                "the same topic, UPDATE that key instead of creating a new one. "
                "Do NOT create near-duplicate keys (e.g. project.x.approach AND project.x.refined). "
                + deletion_policy
                + f"Max {_MAX_SEMANTIC_PER_CONSOLIDATION} items."
            )
            keys.append(
                '"episodic": Array of conversation fragments worth remembering. '
                'Each: {"text": "...", "tags": ["tag1"], "importance": 0.0-1.0}. '
                "Rules: text 10-2000 chars, factual. importance 0.9+ = critical, "
                "0.7-0.9 = useful, 0.5-0.7 = minor. Skip greetings/small talk. "
                f"Max {_MAX_EPISODIC_PER_CONSOLIDATION} items. "
                "IMPORTANT: Do NOT write simple key-value facts here that belong in semantic "
                "(e.g. 'Favorite color: blue'). Episodic is for events, decisions, and context "
                "— not for duplicating semantic facts."
            )

        # Markdown memory (backward compat when not migrated)
        if allow_markdown_updates:
            keys.append(
                '"preferences_update": The COMPLETE updated preferences file, '
                "included ONLY if the file needs changes. Merge duplicates, keep "
                "only newest if contradicted, remove stale one-off observations. "
                "Keep '# User Preferences' header. If nothing changed, OMIT this "
                "key entirely — never echo the file back and never answer with a "
                "placeholder word like 'unchanged': the value overwrites the file, "
                "so when present it must be the full file body."
            )
            keys.append(
                '"projects_update": The COMPLETE updated projects file, included '
                "ONLY if the file needs changes. Only active projects, remove "
                "stale entries, update facts. Keep '# Active Projects' header. "
                "If nothing changed, OMIT this key entirely — never echo the file "
                "back and never answer with a placeholder word like 'unchanged': "
                "the value overwrites the file, so when present it must be the "
                "full file body."
            )

        # The lesson tier policy's mode, read once so the prompt and the policy
        # agree. Only enforce changes the prompt; off and shadow ask today's text.
        from kiro_crew import memory_tier_policy as _tier_policy

        # Local, so the facade serves no constant its owners do not define.
        from kiro_crew.constants import MAX_SHORT_STRING

        tier_mode = _tier_policy.MODE_OFF
        if include_history:
            tier_mode = await asyncio.to_thread(_tier_policy.configured_mode)
        if include_history:
            keys.append(
                '"lessons": Array of corrections the user taught '
                '(e.g. "no, do X", "always Y", "never Z"). '
                'Each: {"rule": "...", "negative": "...", "category": "tool|preference|knowledge", '
                '"repo_scope": "...", "applies": "always|on_topic"}. '
                # The same instruction learn_add's schema carries, from one
                # constant, so both writers ask the model the same question.
                f'"applies": {LESSON_APPLIES_INSTRUCTION} '
                + _tier_policy.prompt_rule_for(tier_mode)
                + '"repo_scope" is OPTIONAL: include it ONLY when the correction is '
                "genuinely specific to one codebase worked on in the chat. Give a "
                "RELATIVE directory path inside that repository that is distinctive "
                'of it (e.g. "src/kiro_crew") -- never an absolute path, no leading '
                'slash or drive letter, no "." or ".." segments; a malformed scope '
                "drops the whole lesson. OMIT it when unsure and for anything that "
                "applies everywhere -- a scoped lesson is withheld outside its "
                "repository. "
                f'"rule" and "negative" are each at most {MAX_SHORT_STRING} characters: '
                "a longer lesson is refused whole, never shortened, so state it briefly. "
                "Empty [] if no corrections. Skip general preferences. "
                f"Max {_MAX_LESSONS_PER_CONSOLIDATION} items. "
                "IMPORTANT: Only extract lessons that the user did NOT explicitly ask "
                "to remember (those are already saved via learn_add). Only extract "
                "implicit corrections the user made without saying 'remember'."
            )

        # ── Auto skill detection ──
        # Skill detection runs as its OWN pass (below, after the memory
        # writes) over a wider last-N window of the full session — not the
        # incremental history tail — so a reusable procedure that spans the
        # whole session is judged as a unit. It is therefore intentionally
        # absent from this consolidation prompt's keys.

        from kiro_crew.consolidation_person_facts import PERSON_FACTS_RULE, drop_unwritten_names
        from kiro_crew.consolidation_semantic_shape import value_from_value_json
        from kiro_crew.memory_extraction_guidance import configured_guidance_block

        numbered = "\n\n".join(f"{i + 1}. {k}" for i, k in enumerate(keys))
        prompt_parts = [
            "You are a memory consolidation agent. Process this conversation "
            f"and return a JSON object with these keys:\n\n{numbered}",
            f"\n\n## The Person\n{PERSON_FACTS_RULE}",
        ]
        if has_vector:
            prompt_parts.append(f"\n\n## Current Semantic Memory\n{semantic_json}")
        if allow_markdown_updates or member_memory:
            if member_memory:
                prompt_parts.append(
                    "\n\nThe following member anchors are read-only. Do not return "
                    "preferences_update or projects_update; preserve the owner's core "
                    "guides. Extract new facts or proposed corrections into semantic "
                    "memory with their evidence instead."
                )
            prompt_parts.append(f"\n\n## Current Preferences\n{current_prefs or '(empty)'}")
            prompt_parts.append(f"\n\n## Current Projects\n{current_projects or '(empty)'}")
        prompt_parts.append(await asyncio.to_thread(configured_guidance_block))
        if has_vector:
            # A Crew several people use: say who wrote the span, so a `user.*`
            # fact names its person. Empty on a Crew one person uses.
            from kiro_crew.shared_crew.speaker import extraction_block

            prompt_parts.append(extraction_block(_prompt_rows(chunk)))
        prompt_parts.append(f"\n\n## Conversation to Process\n{conversation}")
        prompt_parts.append("\n\nRespond with ONLY valid JSON, no markdown fences.")
        prompt = "".join(prompt_parts)

        failure = "LLM turn failed"
        try:
            result = (
                await self._call_llm(prompt, memory_store=store_name, session_key=key)
                if member_memory
                else await self._call_llm(prompt, session_key=key)
            )
        except _ConsolidationNotDispatched as exc:
            # Nothing was billed: the prompt never went out, or the provider
            # sent nothing back. Charging this to the attempt cap would let a
            # handful of environment failures or throttled turns abandon the
            # span — writing the durable marker over messages no LLM has
            # ever read, which is the exact false-abandonment this accounting
            # exists to prevent. Arm the backoff only, so a broken host retries
            # on a widening interval instead of on every 60s tick.
            if include_history:
                await self._note_environment_failure(key, str(exc))
                return None
            # The preference-only window has no durable backoff; the caller
            # keeps the window pending and arms its in-memory one.
            return _CONSOLIDATION_EMPTY
        except _ConsolidationReplyUnusable as exc:
            result = None
            failure = str(exc)
            # The provider answered (unusable text, or an empty reply it billed or
            # could not show as unbilled), so the host can run turns again.
            self._release_environment_backoff()
        else:
            # ``None`` here is also what a turn that raised inside the stream
            # returns, which proves nothing about the host; only an answer does.
            if result is not None:
                self._release_environment_backoff()
        billed = True
        if not result:
            # The turn reached the provider and produced nothing usable, so it
            # was spent while the marker below stays unwritten. Returning
            # silently would look like success to the done-callbacks, setting
            # the in-memory throttle while the durable count still says
            # unconsolidated: the span re-bills a full turn every idle window,
            # and immediately after every restart. Charge the attempt.
            if not include_history:
                # A parsed ``{}`` is a valid answer here: the prefs-only prompt
                # tells the model to omit every key that did not change, so the
                # pass completed with nothing to write.
                if isinstance(result, dict):
                    return None
                # The attempt cap writes the history span's abandon marker, so
                # it is not charged here. The preference-only caller keeps the
                # window pending and arms its in-memory backoff instead.
                return _CONSOLIDATION_EMPTY
            if isinstance(result, dict):
                failure = "empty JSON answer"
            if not await self._note_failed_attempt(key, attempted, failure, lease):
                # The lease went to a peer: nothing was charged, and this
                # is not a completed pass.
                return _CONSOLIDATION_REFUSED
            return None

        # Once on the shared result, before it branches to the V1 and V2 (apply_consolidation)
        # write paths: a fact sent as ``value_json`` is read as its ``value``; a misfiled
        # ``lesson.*`` item moves to ``lessons`` for that path's dedup instead of a duplicate
        # semantic row; a new name fact no user turn of the span holds is dropped.
        result = value_from_value_json(result, self._logger)
        result = _reroute_lesson_semantic_keys(result, self._logger)
        held = frozenset(semantic_snapshot) if has_vector else frozenset()
        result = drop_unwritten_names(result, _prompt_rows(chunk), self._logger, held)

        # Kind routing's enforce labels: one label call on the fenced items,
        # before the writes and before the write-boundary check below, so a
        # transcript that moved during the call still discards the whole pass.
        # Preference kind routing labels the pref.* / user.* items in its own call:
        # under enforce here, beside kind routing's; under shadow after the writes.
        from kiro_crew import memory_kind_routing as _kinds
        from kiro_crew import memory_pref_kind_routing as _pref_kinds

        label_kw = {"memory_store": store_name} if member_memory else {}
        pref_routing = _pref_kinds.PrefRouting(result, pref_mode)
        if vector_store is not None and (
            routing_mode == _kinds.MODE_ENFORCE or pref_mode == _pref_kinds.MODE_ENFORCE
        ):
            unsent: list[_ConsolidationNotDispatched] = []

            async def _label_call(prompt: str) -> object:
                try:
                    return await self._call_llm(prompt, session_key=key, **label_kw)
                except _ConsolidationNotDispatched as exc:
                    unsent.append(exc)
                    raise

            kinds_labelled = routing_mode != _kinds.MODE_ENFORCE
            try:
                fenced = _withhold_unseen_deletes(result, semantic_visible, None)[0]
                if not kinds_labelled:
                    result = await _kinds.label_enforce_kinds(result, fenced, _label_call)
                    kinds_labelled = True
                if pref_mode == _pref_kinds.MODE_ENFORCE:
                    pref_routing = await _pref_kinds.label_pref_kinds(
                        result, fenced, _label_call, pref_mode
                    )
                    result = pref_routing.result
            except _kinds.KindLabelUnavailable as exc:
                # Writing unlabelled items would store every status as a fact.
                if (
                    include_history
                    and not unsent
                    and await self._next_charge_abandons(key, attempted)
                ):
                    # That charge would abandon the span and every other item with it.
                    self._logger.warning(
                        "Consolidation for %s writes the span without its routed items: %s",
                        key,
                        exc,
                    )
                    if not kinds_labelled:
                        result = _kinds.without_routed(result, fenced)
                    if pref_mode == _pref_kinds.MODE_ENFORCE:
                        result = _pref_kinds.without_routed(result, fenced)
                else:
                    self._logger.warning("Consolidation for %s wrote nothing: %s", key, exc)
                    if not include_history:
                        return _CONSOLIDATION_EMPTY
                    if unsent:
                        # Nothing was billed: back off as the main call does, uncharged.
                        await self._note_environment_failure(key, str(unsent[0]))
                        return None
                    if not await self._note_failed_attempt(key, attempted, str(exc), lease):
                        return _CONSOLIDATION_REFUSED
                    return None

        # The lesson quotes: under the tier policy's enforce the answer's quotes are
        # checked and scored here, before the write-boundary check below, as the
        # kind labels are; under shadow they come from the quote call after the
        # writes.
        lesson_rows = _prompt_rows(chunk)
        embed = vector_store.embed_lesson if vector_store is not None else None
        quote_run = None
        if include_history and _tier_policy.quotes_in_answer(tier_mode):
            quote_run = await _tier_policy.gather_quotes(
                result,
                lesson_rows,
                ask=None,
                embed=embed,
                offload=_run_in_memory_background_pool,
            )

        # A pending model result cannot authorize writes from a deleted or
        # edited transcript, or outrank a newer user turn. Appended assistant
        # replies may remain unconsolidated without invalidating the original
        # span. Recheck at the write boundary, before history or fact changes.
        # Same gate at the write boundary: a line tightened while the model
        # was thinking makes this result one derived from a restricted
        # transcript, so it is discarded -- nothing reaches history or memory.
        moved = await _transcript_moved()
        if moved is not None:
            return moved

        # The lesson origin gate, once on the shared result before it branches to
        # the V1 and V2 write paths, over the rows the model read.
        from kiro_crew.memory_origin_gate import configured_mode as _origin_mode
        from kiro_crew.memory_origin_gate import gate_consolidation_lessons, gate_shared_span

        # First: a span a Slack shared person wrote in gives no lesson or person fact.
        result = await asyncio.to_thread(gate_shared_span, result, lesson_rows)
        origin_mode = await asyncio.to_thread(_origin_mode)
        origin = gate_consolidation_lessons(result, lesson_rows, origin_mode, session_key=key)
        result = origin.result
        # The fact origin gate: pref.* / user.* facts and the preferences file, over
        # the same rows, on the same shared result.
        from kiro_crew import memory_fact_origin_gate as _fact_gate

        fact_mode = await asyncio.to_thread(_fact_gate.configured_mode)
        fact_origin = _fact_gate.gate_consolidation_facts(
            result, _prompt_rows(chunk), fact_mode, session_key=key
        )
        result = fact_origin.result
        # The lesson tier policy, on the answer the origin gate returned, over the
        # same rows. Shadow's re-run below reads this same answer.
        tier_input = result
        tier = _tier_policy.apply_tier_policy(
            tier_input, lesson_rows, tier_mode, session_key=key, quotes=quote_run
        )
        result = tier.result

        if member_memory:
            stage = "member memory"
            if vector_store is None:
                raise RuntimeError("Member memory database is unavailable")
            # The receipt must describe the span the model READ, not the
            # snapshot: the replay path above marks consolidated up to
            # ``committed["source_total"]`` once it recognises the digest,
            # so a receipt covering the whole tail advances the durable
            # marker past messages no model has seen.
            # Bound here because a nested def does not inherit the enclosing
            # scope's narrowing: the closure would see the un-narrowed
            # ``VectorMemoryStore | None`` and ``dict | None``.
            store = vector_store
            # The member store arbitrates the model's updates itself (a
            # conflicting one becomes an owner proposal); a delete of a row
            # the model never read is withheld here, the same fence the V1
            # writer applies, so the two paths cannot drift.
            consolidation, _ = _withhold_unseen_deletes(result, semantic_visible, self._logger)
            # The same kind routing the V1 writer applies, on the same fenced answer;
            # the member store writes its log inside the span's transaction.
            from kiro_crew.memory_kind_routing import route_consolidation_by_kind

            kind_routing = await asyncio.to_thread(
                route_consolidation_by_kind, consolidation, self._logger
            )
            consolidation = kind_routing.result
            # The consolidation size bound, on the answer routing returned, as the V1
            # writer applies it: routing reads and logs every item as it would without
            # the bound (_refuse_oversized_semantic).
            consolidation, oversized = _refuse_oversized_semantic(
                consolidation,
                self._logger,
                vector_store=store,
                source=f"consolidation:{key}",
                member=True,
            )
            # memory.lesson_extraction_enabled covers the member store too:
            # its extracted lessons are dropped from the payload, and every
            # other update still applies.
            if await asyncio.to_thread(_lesson_extraction_disabled):
                consolidation = {k: v for k, v in consolidation.items() if k != "lessons"}

            # ``source_total`` is the receipt-identity token and must satisfy
            # ``apply_consolidation``'s ``>= len(messages)`` guard. For an
            # ordinary span that is the prompted message boundary. For a
            # sub-slice the message marker does NOT move (``attempted.prompted``
            # is the unmoved ``offset``), so pass the head's own boundary
            # (``offset + len(chunk)``: the head plus the unrendered rows
            # carried with it) instead: it clears the guard, is reproducible
            # on replay, and is never read as the durable advance — the
            # sub-slice durable advance goes through
            # ``_advance_history_marker``, not ``source_total``.
            member_source_total = (
                attempted.offset + len(chunk) if is_sub_slice else attempted.prompted
            )
            # The receipt's digest must fingerprint exactly what the model
            # read. For a sub-slice that is the PROMPTED rows of the chunk,
            # not the raw chunk: ``_consolidation_chunk`` carries display-only
            # ``notice`` rows beside the sliced head, and no prompt renders
            # them. Hashing the raw chunk would fold those notices into the
            # fingerprint, so a later one-time orphan-transcript migration
            # that drops an older notice in at the marker would make the
            # replay digest diverge and wedge the head in backoff. The
            # message-marker accounting still spans the WHOLE chunk through
            # ``member_source_total`` above (prompted rows plus the
            # display-only rows carried with the head). An ordinary
            # message-aligned span keeps its receipt over ``chunk`` unchanged.
            receipt_messages = _prompt_rows(chunk) if is_sub_slice else chunk
            from kiro_crew.memory_lesson_dedup import configured_mode as _dedup_mode

            lesson_dedup_mode = await asyncio.to_thread(_dedup_mode)

            def _apply_member_consolidation() -> dict:
                with self._publication_hold_checked(key, commit_state) as publication:
                    # One memory_events row per refused value, under this hold and
                    # before apply_consolidation opens its transaction.
                    _audit_oversized_semantic(store, oversized, key)
                    applied = store.apply_consolidation(
                        source_id=source_id,
                        session_key=key,
                        source_total=member_source_total,
                        result=consolidation,
                        snapshot=semantic_snapshot,
                        messages=receipt_messages,
                        facets=facets,
                        kind_routing=kind_routing,
                        lesson_dedup_mode=lesson_dedup_mode,
                    )
                    publication.mark_committed()
                    # Applied, so the model read the slice: rotate past it.
                    _record_rotation(store, rotation_after, rotation_last)
                    return applied

            await _run_in_memory_background_pool(_apply_member_consolidation)

        # An empty or blank entry is the model's answer that nothing in the span
        # is worth a dated history line: write nothing, as the member store's
        # ``apply_consolidation`` does. The marker still advances. An entry that
        # is not UTF-8 encodable (a lone surrogate) is left out the same way:
        # the history file is written as UTF-8, and the raise would fail the pass.
        from kiro_crew.lesson_validation import utf8_encodable

        entry = result.get("history_entry")
        if not member_memory and isinstance(entry, str) and entry.strip() and utf8_encodable(entry):
            stage = "history entry"

            # Offloaded to a worker thread: append_history takes a blocking
            # advisory file lock (cross-process) and does synchronous file
            # IO, and _consolidate runs on the event loop thread (fired via
            # asyncio.create_task). Running it inline would let cross-process
            # lock contention stall the whole gateway loop.
            def _append_history_under_hold() -> None:
                with self._publication_hold_checked(key, commit_state) as publication:
                    memory.append_history(entry)
                    publication.mark_committed()

            await _run_in_memory_background_pool(_append_history_under_hold)
            self._logger.info(
                "Consolidated %d of %d unconsolidated messages for %s",
                len(chunk),
                total - offset,
                key,
            )

        # Structured memory writes (Phase 2/3). Offloaded to a worker thread:
        # _write_structured_memory embeds each item via a blocking urllib call
        # to the in-process embedder, and _consolidate runs on the event loop thread (fired via
        # asyncio.create_task). Running it inline stalls the whole gateway loop
        # if the embedding endpoint is slow/hung (heartbeats, Slack, dashboard).
        if vector_store and not member_memory:
            stage = "structured memory"
            from kiro_crew.consolidation_write_offload import write_structured_memory

            await _run_in_memory_background_pool(
                write_structured_memory,
                self,
                result,
                key,
                vector_store,
                facets=facets,
                snapshot=semantic_snapshot,
                visible_keys=semantic_visible,
                # A prefs-only pass verifies a correction quote against the
                # chunk the model read, not the whole window.
                messages=unconsolidated if include_history else chunk,
                commit_state=commit_state,
            )
            # Its own hold: an answer with no semantic or episodic row took none.
            if rotation_last is not None:
                stage = "rotation cursor"
                rotation_store = vector_store

                def _advance_rotation_under_hold() -> None:
                    with self._publication_hold_checked(key, commit_state):
                        _record_rotation(rotation_store, rotation_after, rotation_last)

                await asyncio.to_thread(_advance_rotation_under_hold)

        # The answer to a prompt that listed refused values is written: drop them, under
        # a hold like any write, so writes turned off before the first commit keep them.
        if refused_note and vector_store is not None:
            stage = "refused semantic note"
            note_store = vector_store

            def _drop_shown_refusals_under_hold() -> None:
                with self._publication_hold_checked(key, commit_state) as publication:
                    if _update_refused_semantic_note(note_store, key, drop=refused_note):
                        publication.mark_committed()

            await _run_in_memory_background_pool(_drop_shown_refusals_under_hold)

        # Legacy V1 Markdown writes (skip if migrated or private V2). Each value
        # replaces the whole file, so a non-file answer (e.g. the literal
        # word "unchanged") must be discarded, not written: once written it
        # re-enters the next prompt as the file's current content and primes
        # every later pass to repeat it (see _is_plausible_memory_file).
        if allow_markdown_updates:
            stage = "preferences"
            if prefs := result.get("preferences_update"):
                if not _is_plausible_memory_file(prefs, "# User Preferences"):
                    self._logger.warning(
                        "Discarding implausible preferences_update from "
                        "consolidation (missing '# User Preferences' header, "
                        "placeholder body or text that is not UTF-8; %d chars)",
                        len(prefs),
                    )
                elif prefs.strip() != current_prefs.strip():
                    # Offloaded like append_history above (blocking file
                    # I/O on the event loop thread). expected_baseline is
                    # the compare-and-swap guard: this whole-file result
                    # was merged from current_prefs, read BEFORE the
                    # minutes-long LLM call — if a dashboard Save landed
                    # in that window, writing would silently revert it,
                    # so the store skips the stale write instead.
                    def _write_preferences() -> bool:
                        with self._publication_hold_checked(key, commit_state) as publication:
                            wrote = memory.write_preferences(prefs, expected_baseline=current_prefs)
                            if wrote:
                                publication.mark_committed()
                            return wrote

                    wrote = await _run_in_memory_background_pool(_write_preferences)
                    if not wrote:
                        self._logger.info(
                            "Consolidated preferences for %s discarded: file "
                            "changed during consolidation",
                            key,
                        )

            if projects := result.get("projects_update"):
                stage = "projects"
                if not _is_plausible_memory_file(projects, "# Active Projects"):
                    self._logger.warning(
                        "Discarding implausible projects_update from "
                        "consolidation (missing '# Active Projects' header, "
                        "placeholder body or text that is not UTF-8; %d chars)",
                        len(projects),
                    )
                elif projects.strip() != current_projects.strip():

                    def _write_projects() -> bool:
                        with self._publication_hold_checked(key, commit_state) as publication:
                            wrote = memory.write_projects(
                                projects, expected_baseline=current_projects
                            )
                            if wrote:
                                publication.mark_committed()
                            return wrote

                    wrote = await _run_in_memory_background_pool(_write_projects)
                    if not wrote:
                        self._logger.info(
                            "Consolidated projects for %s discarded: file "
                            "changed during consolidation",
                            key,
                        )

        # Lesson extraction: _save_lessons calls write_lesson which embeds
        # each rule (+ up to 5 lazy backfills) via blocking urllib to Ollama.
        # Same rationale as _write_structured_memory above — must offload.
        if (
            not member_memory
            and (lessons_store or vector_store)
            and not await asyncio.to_thread(_lesson_extraction_disabled)
            and (raw_lessons := result.get("lessons"))
        ):
            stage = "lessons"
            from kiro_crew.consolidation_write_offload import save_lessons

            await _run_in_memory_background_pool(
                save_lessons,
                self,
                raw_lessons,
                vector_store,
                lessons_store,
                facets=facets,
                key=key,
                commit_state=commit_state,
            )

        # Shadow's quotes: the consolidation prompt asked for none, so once the
        # writes are done one separate quote call asks for them. Its answer only
        # re-reads the lessons for the tier log below; nothing is written from it.
        if (
            quote_run is None
            and include_history
            and tier.loggable
            and tier.mode == _tier_policy.MODE_SHADOW
            and vector_store is not None
            and not await asyncio.to_thread(_lesson_extraction_disabled)
        ):
            quote_kw = {"memory_store": store_name} if member_memory else {}
            quote_run = await _tier_policy.gather_quotes(
                tier_input,
                lesson_rows,
                ask=lambda prompt: self._call_llm(prompt, session_key=key, **quote_kw),
                embed=embed,
                offload=_run_in_memory_background_pool,
            )
            tier = _tier_policy.apply_tier_policy(
                tier_input, lesson_rows, tier.mode, session_key=key, quotes=quote_run
            )

        # The origin gate's log, once the lessons it read reached a writer, under
        # the same hold as every other write of this pass.
        if (
            origin.loggable
            and vector_store is not None
            and not await asyncio.to_thread(_lesson_extraction_disabled)
        ):
            from kiro_crew.memory_origin_gate import record_origin_gate

            origin_store = vector_store

            def _record_origin() -> None:
                with self._publication_hold_checked(key, commit_state) as publication:
                    if record_origin_gate(origin_store, origin):
                        publication.mark_committed()

            await _run_in_memory_background_pool(_record_origin)

        if fact_origin.loggable and vector_store is not None:
            fact_store = vector_store

            def _record_fact_origin() -> None:
                with self._publication_hold_checked(key, commit_state) as publication:
                    if _fact_gate.record_fact_origin_gate(fact_store, fact_origin):
                        publication.mark_committed()

            await _run_in_memory_background_pool(_record_fact_origin)

        # Preference kind routing's shadow labels: the writes are done, so one
        # separate label call only feeds the log below; a failed call logs nothing.
        # It reads the answer the writers were handed, after every gate above, so an
        # item another gate held back is neither labelled nor logged.
        if vector_store is not None and pref_mode == _pref_kinds.MODE_SHADOW:
            try:
                pref_routing = await _pref_kinds.label_pref_kinds(
                    result,
                    _withhold_unseen_deletes(result, semantic_visible, None)[0],
                    lambda prompt: self._call_llm(prompt, session_key=key, **label_kw),
                    pref_mode,
                )
            except _kinds.KindLabelUnavailable as exc:
                self._logger.info("Preference kind routing logged nothing for %s: %s", key, exc)
        if pref_routing.loggable and vector_store is not None:
            pref_store = vector_store
            pref_log = pref_routing

            def _record_pref_kinds() -> None:
                with self._publication_hold_checked(key, commit_state) as publication:
                    if _pref_kinds.record_pref_kind_routing(pref_store, pref_log, session_key=key):
                        publication.mark_committed()

            await _run_in_memory_background_pool(_record_pref_kinds)

        if (
            tier.loggable
            and vector_store is not None
            and not await asyncio.to_thread(_lesson_extraction_disabled)
        ):
            tier_store = vector_store

            def _record_tier() -> None:
                with self._publication_hold_checked(key, commit_state) as publication:
                    if _tier_policy.record_tier_policy(tier_store, tier, session_key=key):
                        publication.mark_committed()

            await _run_in_memory_background_pool(_record_tier)

        # Auto skill detection — a SEPARATE LLM pass over the full-session
        # window (see _run_skill_detection), not the incremental tail. Runs
        # only on history consolidation, guarded by flag + loader; failures
        # are logged, never fatal.
        # Auto-skills are shared install-wide. Private member experience
        # must not be published or contribute to another member's skills.
        if (
            not member_memory
            and include_history
            and self._auto_skills_enabled
            and self._skills_loader is not None
        ):
            try:
                await self._run_skill_detection(key, commit_state)
            except (_PersistenceDisabledMidRun, _LeaseLostMidRun):
                raise
            except Exception:
                self._logger.warning("Auto-skill detection failed for %s", key, exc_info=True)

        # Autonomous lifecycle: age-based archival must run even when this
        # pass created/approved no skill, otherwise skills never age out on
        # their own (create/approve were the only triggers). Consolidation is
        # the existing idle/periodic path; throttle to at most once/hour
        # across all sessions so frequent consolidations don't rescan the set.
        if (
            not member_memory
            and self._skills_loader is not None
            and (_time.time() - self._last_lifecycle) > 3600
        ):
            self._last_lifecycle = _time.time()
            try:
                await asyncio.to_thread(
                    self._skills_loader.run_skill_lifecycle,
                    max_auto_skills=self._max_auto_skills,
                    stale_after_days=self._stale_after_days,
                    archive_after_days=self._archive_after_days,
                )
            except Exception:
                self._logger.debug("Periodic skill lifecycle pass failed", exc_info=True)
            # The pending queue's TTL needs the same autonomous step, or an expired
            # candidate leaves only when someone opens the review list. The TTL is
            # read from config at call time, on the worker thread with the prune.
            from kiro_crew.config.loader import KiroCrewConfig

            loader = self._skills_loader
            try:
                await asyncio.to_thread(
                    lambda: loader.prune_pending(KiroCrewConfig.load().skills.pending_ttl_days)
                )
            except Exception:
                self._logger.debug("Periodic pending-skill prune failed", exc_info=True)

        # Only advance the consolidated offset for history consolidation.
        # Prefs-only consolidation uses a separate offset (``prefs_consolidated``).
        #
        # The marker lands at the end of the PROMPTED prefix, not at the
        # snapshot total: when the budget split the tail, everything past
        # the prefix is still unread and the next pass starts there. A
        # session whose tail outgrew one prompt therefore drains over
        # successive passes instead of losing the remainder in one write.
        #
        # mark_consolidated does a synchronous, fsync-backed rewrite of the
        # whole transcript (up to a couple of MB) behind the per-file lock.
        # _consolidate runs on the gateway event loop (fired via
        # asyncio.create_task), so offload the blocking rewrite to a worker
        # thread — otherwise a slow filesystem freezes the loop (heartbeats,
        # Slack, dashboard). Same rationale as the offloads above.
        #
        # _advance_history_marker routes a non-final sub-slice to the durable
        # sub-offset (the head is only partly extracted) and everything else
        # to the whole-message marker.
        if include_history:
            await self._advance_history_marker(key, attempted, lease)

    except TranscriptWithheld as exc:
        if not commit_state.committed:
            self._logger.info(
                "Discarding consolidation result for %s: the transcript became restricted "
                "during publication",
                key,
            )
            return _CONSOLIDATION_REFUSED
        # A durable output already landed under an earlier hold, so the
        # run's contract is the committed one (same latch as the persistence
        # flip above). Refusing here would leave the span pending, and the
        # idle sweep's re-run appends the history entry a second time:
        # append_history carries no receipt to recognise its own earlier
        # row. The outputs after the first are best-effort memory; a
        # restricted line must not be learned from and a lock that could
        # not be taken cannot be vouched for, so publication stops at this
        # stage and the span is marked so it is not re-run. A transcript
        # restricted mid-run is refused by the derivation seam on every
        # later run, so marking it loses nothing.
        self._logger.warning(
            "Consolidation for %s stopped at the %s stage after an earlier output "
            "committed (%s); the remaining outputs are skipped and the span is "
            "marked consolidated so the idle sweep does not repeat it",
            key,
            stage,
            exc,
        )
        if include_history:
            try:
                # The prompted prefix, not the snapshot: the messages past
                # it were never read, and the next pass prompts them. For a
                # non-final sub-slice this advances the durable sub-offset
                # rather than the message marker.
                await self._advance_history_marker(key, attempted, lease)
            except _LeaseLostMidRun:
                # Both fences failed: the line became restricted AND the lease
                # went to a peer. Nothing this pass still holds may be written,
                # and the span belongs to the new holder.
                self._logger.warning(
                    "Consolidation for %s lost its lease as the transcript became "
                    "restricted; the span is left to the new holder",
                    key,
                )
                return _CONSOLIDATION_REFUSED
            except Exception:
                # Same accounting as the arm below: an output committed, so
                # the turn was billed, and the unwritten marker must back
                # off rather than re-bill on the next tick.
                self._logger.exception("Consolidation failed for %s", key)
                await self._note_failed_attempt(
                    key, attempted, "exception after the LLM call", lease
                )
                raise
        return None
    except _PersistenceDisabledMidRun:
        self._logger.info(
            "Consolidation refused for %s: automatic memory writes turned off " "during the run",
            key,
        )
        return _CONSOLIDATION_REFUSED
    except _LeaseLostMidRun:
        # A peer claimed the lease while this pass was still running — its
        # renewals failed past the ceiling, and every write after that point
        # was refused at the fence. The span is the new holder's, so this is
        # a refusal: no attempt is charged here and no marker is advanced.
        self._logger.warning(
            "Consolidation for %s lost its lease to another process; the remaining "
            "outputs are not published",
            key,
        )
        return _CONSOLIDATION_REFUSED
    except asyncio.CancelledError:
        if lease_lost:
            return _CONSOLIDATION_REFUSED
        raise
    except Exception:
        self._logger.exception("Consolidation failed for %s", key)
        # Anything raised between the LLM call and mark_consolidated (memory
        # writes, lesson writes, the marker write itself) re-raises, so the
        # idle sweep's done-callback never sets its throttle and all of its
        # skip conditions are false again on the next 60s tick. Charging the
        # attempt here is what converts that tight loop into backoff.
        if billed and include_history:
            await self._note_failed_attempt(key, attempted, "exception after the LLM call", lease)
        elif include_history and attempted.total > 0:
            # Setup has a durable retry budget too, but consumes no model
            # attempt and must never abandon a span the model did not read.
            await self._note_environment_failure(key, "memory setup failed before the LLM call")
        raise
    finally:
        # First, so a cancellation landing in the awaits below cannot strand
        # the gate and stop every later pass in this process.
        if gate is not None:
            gate.release()
        try:
            if lease_heartbeat is not None:
                # The heartbeat stops before the release, so a renewal cannot
                # land after the lease is cleared and race a peer's fresh
                # acquisition into looking older than it is.
                lease_heartbeat.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await lease_heartbeat
            if lease is not None:
                # Best effort, and deliberately still attempted while the task is
                # unwinding under cancellation: an unreleased lease excludes this
                # session's peers until the ceiling expires, which is the one
                # outcome worse than a slow release. asyncio.shield keeps the
                # to_thread call from being cancelled out from under us; if the
                # loop is already gone the lease is left to the liveness test,
                # which frees it as soon as this process is.
                try:
                    await asyncio.shield(
                        asyncio.to_thread(self._release_consolidation_lease, key, lease)
                    )
                except Exception:
                    self._logger.debug(
                        "Consolidation lease release did not complete for %s", key, exc_info=True
                    )
            await end_member_consolidation_pass(self._sessions, member_pass)
        finally:
            # Last, in its own finally so a cancellation cannot strand it: the
            # caller advances ``_prefs_offset`` only after the return, so a key
            # dropped earlier lets a turn in the gap prompt the same window again.
            self._running.discard(key)
    return None


async def _call_llm(
    self: HistoryConsolidator, prompt: str, *, memory_store: str = "", session_key: str = ""
) -> dict | None:
    """Call LLM for extraction via a dedicated, idle-expirable session.

    Returns the parsed JSON dict, or ``None`` when the turn raised after the
    prompt was sent.

    Raises :class:`_ConsolidationNotDispatched` when the turn spent nothing: the
    prompt never reached the provider at all — no session manager, or the
    background session could not be acquired because kiro-cli is missing, not
    logged in, or failing to start — or the provider sent back no text and
    billed nothing, as a throttled provider does once its own retries run out,
    or the turn failed with ``AcpAuthRequired`` because the login lapsed, or
    the provider refused it for a spent allowance or a rate limit (the error's
    ``usage_limit`` or ``throttle`` tag) before any text streamed.
    Billing that reads zero counts as nothing only on a provider whose
    ``reports_turn_usage`` is True; elsewhere an empty reply is charged.
    That case is signalled separately rather than folded into ``None``
    because the two cost different things: a spent turn costs money and must
    consume the caller's retry budget, while a turn that spent nothing must
    not, or a broken host or a throttled provider would abandon spans no model
    read. An exception (rather than a flag beside the result) is used so a
    caller cannot silently drop the distinction.

    Raises :class:`_ConsolidationReplyUnusable` when the provider answered
    without a usable JSON object; the caller charges it like ``None``.

    Once ``stream_and_collect_json`` is entered the prompt counts as sent: a
    failure inside it may still have been billed, so it returns ``None`` and is
    charged rather than risk an unbounded retry loop over real spend. The
    exceptions are ``AcpAuthRequired`` and an error tagged ``connection_failure``
    raised before any text streamed, on a backend that reports usage and shows
    none billed: a signed-out kiro-cli, or a host with no network path to the
    provider, ran no model.
    """
    if not self._sessions:
        self._logger.warning("LLM consolidation skipped — no session manager")
        raise _ConsolidationNotDispatched("no session manager")
    from kiro_crew import usage_limit_pause as _ulp  # lazy: not a facade name

    _ulp.refuse_while_held(_ConsolidationNotDispatched)  # nothing goes out before a reset

    # Timing instrumentation measures both dedicated-session acquisition and
    # the LLM turn. Logged at DEBUG:
    # silent in normal operation, surfaced only when log_level is raised
    # to investigate a consolidation stall.
    # A refused start of the shared session is host-wide, so it starts one wait for
    # the whole process instead of one attempt per waiting session. A member
    # store's pass runs on its own session: it neither starts the wait nor waits.
    shared = not memory_store
    gate: Any = contextlib.nullcontext()
    if shared:
        gate = getattr(self, "_shared_session_lock", None) or contextlib.nullcontext()
    t_start = _time.monotonic()
    async with contextlib.AsyncExitStack() as stack:
        from kiro_crew.consolidation_gate import consolidation_lane

        # One of the gate's lanes: passes run side by side, each turn on a fresh
        # conversation of its own lane's session. Taken before the shared session's
        # start lock, which then serializes only the starts.
        lane = await stack.enter_async_context(consolidation_lane())
        async with gate:
            if shared and _time.monotonic() < getattr(self, "_shared_session_wait_until", 0.0):
                self._logger.debug(
                    "Consolidation skipped its dedicated session: a start was refused "
                    "less than one backoff window ago"
                )
                raise _ConsolidationNotDispatched("background session unavailable")
            try:
                client = await stack.enter_async_context(
                    background_turn(
                        self._sessions,
                        task="consolidation",
                        agent="kirocrew-lite",
                        session_key=lane,
                        # Every job starts on an empty conversation of the same warm
                        # runtime, so no job's request carries an earlier job's text.
                        fresh_conversation=True,
                        # This turn is spent on ONE session's transcript, so its
                        # cost belongs in that session's log even though the user
                        # never asked for it. Callers that pass no key -- skill
                        # detection, the dedupe and merge judges -- are not charged
                        # to a single session and record nothing.
                        crew_log_kind="memory_consolidation",
                        crew_log_session_key=session_key,
                        **({"memory_store": memory_store} if memory_store else {}),
                    )
                )
            except Exception as exc:
                if shared:
                    self._shared_session_wait_until = _time.monotonic() + getattr(
                        self, "_shared_session_wait_secs", 0.0
                    )
                self._logger.warning(
                    "Consolidation could not acquire its dedicated session "
                    "after %.1fs — nothing was sent",
                    _time.monotonic() - t_start,
                    exc_info=True,
                )
                raise _ConsolidationNotDispatched("background session unavailable") from exc
        t_acquired = _time.monotonic()
        wait_s = t_acquired - t_start
        # Function-local: a module-level name here would join the facade's served surface.
        from kiro_crew.llm_helpers import (
            _billing_stats,
            provider_last_turn_usage,
            usage_has_billing,
        )

        stats_before = _billing_stats(client)
        reply: list[str] = []
        # Reject all tools: this is a text/JSON-only generation turn. kiro
        # scopes the kirocrew-lite session to tools:[] via set_mode, but the
        # Claude Code backend skips set_mode and injects the full
        # kirocrew-core/cron toolset — without REJECT_ALL a background
        # consolidation turn could fire side-effecting tools (send_message,
        # learn_add, spawn_run). REJECT_ALL keeps both providers tool-free.
        try:
            result = await _facade_stream_and_collect_json(
                client,
                prompt,
                approval_policy=ToolApprovalPolicy.REJECT_ALL,
                on_chunk=reply.append,
                model_fallback=True,
                # History ABOUT a session: a path in it is quoted, never an
                # attachment, so no readable file may become an image block.
                allow_image=False,
            )
        except Exception as exc:
            # A signed-out kiro-cli runs no model and clears on the next login, so
            # an overnight lapse must not spend the attempt cap. Only when nothing
            # streamed and a usage-reporting backend shows no billing on any
            # attempt: absent metering proves nothing, so that turn is charged.
            # Matched by class name: the ACP exception type lives behind the
            # agent-SDK import boundary, which application code may not cross
            # (the same handle as ``_is_auth_required`` in dashboard/chat_threads.py).
            # A dropped network path is the same: a Mac's DarkWake runs the timers
            # with no usable network, so a night of sleep would otherwise spend
            # every attempt on turns that never reached the provider. Only the
            # ``connection_failure`` tag counts, set from the raw frame; a 5xx
            # the provider answered with is still charged.
            signed_out = type(exc).__name__ == "AcpAuthRequired"
            unreachable = getattr(exc, "connection_failure", None) is True
            # A spent allowance (an overage or usage limit) or a rate limit is the
            # provider refusing the request, not the span failing: the same span
            # succeeds once the limit lifts. Backed off without charging the
            # attempt cap, so a long quota outage abandons no span. Read from the
            # tags ``acp.transport_errors._raise_acp_error`` sets from the frame.
            refused_for_quota = (
                getattr(exc, "usage_limit", None) is True or getattr(exc, "throttle", None) is True
            )
            if refused_for_quota and not reply:
                _ulp.record_hold(exc)
                self._logger.warning(
                    "LLM consolidation turn refused by the provider's quota or rate "
                    "limit after %.1fs",
                    _time.monotonic() - t_start,
                )
                raise _ConsolidationNotDispatched("provider quota or rate limit") from exc
            if (
                (signed_out or unreachable)
                and not reply
                and getattr(client, "reports_turn_usage", False) is True
                and not usage_has_billing(
                    provider_last_turn_usage(client, since=stats_before, consume=False)
                )
            ):
                if signed_out:
                    self._logger.warning(
                        "LLM consolidation turn needs a kiro-cli login after %.1fs",
                        _time.monotonic() - t_start,
                    )
                    raise _ConsolidationNotDispatched("kiro-cli not logged in") from exc
                self._logger.warning(
                    "LLM consolidation turn could not reach the model backend after %.1fs",
                    _time.monotonic() - t_start,
                )
                raise _ConsolidationNotDispatched("model backend unreachable") from exc
            # The model and the prompt size are the two facts a context-window
            # overflow or a 429 is diagnosed from.
            self._logger.warning(
                "LLM consolidation turn failed after %.1fs (model=%s prompt_chars=%d)",
                _time.monotonic() - t_start,
                str(getattr(client, "served_model", "") or "") or "unknown",
                len(prompt),
                exc_info=True,
            )
            return None
        if shared:
            # The shared session ran a turn to its end, so it can start: end its wait.
            # A member's turn proves nothing about it and leaves the wait alone.
            self._shared_session_wait_until = 0.0
        turn_s = _time.monotonic() - t_acquired
        self._logger.debug(
            "Consolidation LLM turn: wait=%.1fs turn=%.1fs total=%.1fs ok=%s",
            wait_s,
            turn_s,
            _time.monotonic() - t_start,
            result is not None,
        )
        # A parsed ``{}`` is an answer, not a missing one: the prefs-only prompt
        # tells the model to omit every unchanged key, so the caller decides it.
        if result is not None:
            return result
        text = "".join(reply)
        if not text.strip():
            # background_turn records this total after the turn, so it is read uncleared.
            turn_usage = provider_last_turn_usage(client, since=stats_before, consume=False)
            # Zero usage proves nothing billed only on a backend that reports usage at all.
            reports_usage = getattr(client, "reports_turn_usage", False) is True
            if reports_usage and not usage_has_billing(turn_usage):
                raise _ConsolidationNotDispatched("provider returned no output")
            raise _ConsolidationReplyUnusable("empty reply")
        closing = "" if text.rstrip().endswith("}") else ", no closing brace"
        reason = f"unparsable reply ({len(text)} chars{closing})"
        # The reply may quote the user's chat, credentials included, so none of it is logged.
        self._logger.warning(
            "LLM consolidation reply held no usable JSON object (model=%s prompt_chars=%d): %s",
            str(getattr(client, "served_model", "") or "") or "unknown",
            len(prompt),
            reason,
        )
        raise _ConsolidationReplyUnusable(reason)
    # Reached only if the exit stack suppresses an exception. The prompt was
    # already sent by then, so the turn may have been billed: report it as a
    # spent-but-unusable result rather than a non-dispatch, which would hand
    # the caller a free retry it has not earned.
    return None
