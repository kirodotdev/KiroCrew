"""What a sub-agent completion says: its report, its card facts and the wave digest.

Composing a report is pure apart from redacting what it quotes. The wave digest
is synchronous: from reading the wave's record to the hold-or-flush decision
nothing yields, so a sibling cannot close the wave between a member writing its
line and deciding how that line is delivered.

Orchestrator fields read: ``_batch_progress``, ``dashboard_state``, ``subagent_mgr``.
Orchestrator fields written: none.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import time

    from kiro_crew.slack.gateway import (
        DIGEST_HOLD_SECS,
        LEAKED_TOOL_CALL_NOTE,
        NEVER_STARTED_LANE_SHARE_PREFIX,
        NEVER_STARTED_MEMORY_PREFIX,
        NO_TOOL_CALLS_NOTE,
        OUTCOME_FAILED,
        OUTCOME_OK,
        OUTCOME_STOPPED,
        SUBAGENT_BATCH_COMPLETION_PREFIX,
        SUBAGENT_COMPLETION_PREFIX,
        UNVERIFIED_MODEL_NOTE,
        Any,
        GatewayOrchestrator,
        SubagentDelivery,
        SubagentInfo,
        emit_credits,
        format_subagent_usage,
        kept_answer,
        logger,
        redact_credentials,
        redact_exfiltration_urls,
        redact_for_display,
        redact_via_context,
        single_completion_meta,
        summarize_result,
        wave_chunk_meta,
        wave_final_meta,
    )


# Chunked wave-digest size: every multi-task wave delivers its completed
# results to the parent in digest CHUNKS of this many members (queue-style —
# each chunk is one injection turn), with a final partial chunk when the wave
# closes. A 60-agent wave = 6 digest turns spread across the wave's runtime
# instead of 60 per-agent turns (the parent-context flood at scale) or one
# straggler-gated mega-digest at the very end. Single-task spawns have no
# batch identity and keep the plain per-agent injection.
# Tunable via KIROCREW_SUBAGENT_DIGEST_CHUNK_SIZE. Guarded parse: a malformed
# value must never crash gateway import — fall back to the default and clamp
# to a sane positive range.
def _digest_chunk_size() -> int:
    try:
        return max(1, min(int(os.environ.get("KIROCREW_SUBAGENT_DIGEST_CHUNK_SIZE", "10")), 1000))
    except (TypeError, ValueError):
        return 10


SUBAGENT_DIGEST_CHUNK_SIZE = _digest_chunk_size()


class _SubagentReport(NamedTuple):
    """What a completion says; see ``_compose_subagent_completion``."""

    status: str
    title: str
    result_path: str
    detail: str
    task_text: str
    usage: str
    body: str
    no_tools_note: str
    announce: str
    sub_meta: dict[str, Any]


class _WaveDigest(NamedTuple):
    """The announce and card facts a completion routes; see ``_subagent_wave_digest``.

    ``carried`` names every member whose result the announce delivers: the
    completion itself, or each member of a digest chunk. A route may skip the
    announce only when every one of them already reached the parent inline.
    """

    announce: str
    sub_meta: dict[str, Any]
    carried: tuple[str, ...]
    body: str


def _compose_subagent_completion(info: SubagentInfo, *, _flush_only: bool) -> _SubagentReport:
    """What one completion says: its status, detail, announce and card facts.

    Pure apart from the redaction of what it quotes. A wave member's announce and
    card facts may be replaced by ``_subagent_wave_digest``.
    """
    # Three-way outcome: a user stop is neutral — neither a success nor
    # a failure. The record contract keeps ``error`` unset for stops, so
    # the status comes from the record's ending, never from an empty error.
    # A deadline reap is named as one, so the parent can tell it from the
    # run's own failure. Imported here: these functions run with the
    # gateway's module globals.
    from kiro_crew.preview_text import clip_preview
    from kiro_crew.subagent_ending import (
        START_REJECTED_NOTE,
        STOPPED_AS_IT_FINISHED,
        STOPPED_BEFORE_COMPLETING,
        SubagentEnding,
    )

    ending = info.ending
    if ending is SubagentEnding.INTERRUPTED_BY_PARENT:
        # The stop's own origin when the record carries one (a
        # parent-end verb), so the announce does not
        # credit the user with a stop they never pressed.
        status, word, single_outcome = (
            getattr(info, "_stop_origin", "") or "stopped by user",
            "stopped",
            OUTCOME_STOPPED,
        )
    elif ending is SubagentEnding.REAPED:
        # A deadline or the reaper ended the run, not the run's own error. The
        # error text names which one (some never started), so the status stays
        # neutral about it.
        status, word, single_outcome = "reaped", "failed", OUTCOME_FAILED
    elif ending is SubagentEnding.FAILED:
        status, word, single_outcome = "failed", "failed", OUTCOME_FAILED
    else:
        status, word, single_outcome = "completed", "completed", OUTCOME_OK
    # The header leads with the outcome word the card reads (completed, failed,
    # stopped); a status that does not already start with it follows a colon.
    if status == word or status.startswith(f"{word} "):
        header_status = status
    else:
        header_status = f"{word}: {status}"
    title = f"Subagent `{info.id}` {word}"

    # Chat mode: inline info.result (subagent.py already trimmed it to
    # agent.completion_keep + completion_keep_chars) when it fits. When the
    # completion copy dropped content (result_truncated), emit a summary +
    # result_path pointer so the parent reads the full
    # transcript on demand (read / grep / spawn_status) instead of re-running
    # the subagent. An incognito or temporary run writes no result.txt, so it
    # names none: its kept answer is all the parent can receive.
    result_path = info.result_path or ""
    _kept_result = (
        info.result
        if result_path
        else kept_answer(info.result or "", truncated=info.result_truncated)
    )
    # A whole answer a reap got to first: the reap owns the ending and the
    # report, so the stop's outcome stands, but the parent still receives the
    # answer, cut and pointed at result.txt like any other truncated result.
    # A run that claimed its completed ending (``_ending_claimed``) and then
    # failed only because its teardown could not confirm the process stop
    # (the kill undecided or cancelled) carries its answer the same way: the
    # record reads failed so the survivor stays in orphan reconciliation, and
    # the parent still receives the finished work instead of only that error.
    _ending_claimed = bool(getattr(info, "_ending_claimed", False))
    _finished_answer = ""
    if (
        (getattr(info, "_answer_finished", False) or _ending_claimed)
        and info.result
        and not info.partial
    ):
        _finished_answer = (
            summarize_result(info.result, result_path)
            if result_path and info.result_truncated
            else _kept_result
        )
    if getattr(info, "start_rejected", False) is True:
        detail = START_REJECTED_NOTE
    elif info.user_stopped:
        _partial = info.result or ""
        # Same origin as the status line above: a parent end or a row
        # chat Autopilot queued must not read as the user's own Stop in
        # the digest text.
        _origin = getattr(info, "_stop_origin", "") or "stopped by user"
        _who = "Stopped by the user" if _origin == "stopped by user" else f"Stopped ({_origin})"
        # A stop keeps ``error`` unset unless the stop itself fell short (its
        # kill failed or never decided): that text is what the stop could not
        # do (``classify_ending``), and the process may still run, so the
        # parent reads it as spawn_status does.
        _stop_error = f"\n\nError: {info.error}" if info.error else ""
        if _finished_answer:
            detail = (
                f"{_who} {STOPPED_AS_IT_FINISHED}{_stop_error}"
                f"\n\nIts answer:\n{_finished_answer}"
            )
        else:
            detail = f"{_who} {STOPPED_BEFORE_COMPLETING}{_stop_error}" + (
                f"\n\nPartial output:\n{_partial}" if _partial else ""
            )
    elif info.error:
        detail = f"Error: {info.error}"
        if _finished_answer and _ending_claimed:
            # Ahead of the error text, so a digest line's cut never drops it.
            detail = (
                "The run's answer is complete; only stopping its process was not "
                f"confirmed. Do NOT re-run it.\n\n{detail}\n\nIts answer:"
                f"\n{_finished_answer}"
            )
        elif _finished_answer:
            detail += (
                "\n\nThe run finished its answer before the stop took effect:"
                f"\n{_finished_answer}"
            )
        # A run that ended on a stall / cancel / transport death keeps
        # what it streamed as a flagged PARTIAL (``info.partial``, set by
        # the stop-reason classifier in subagent_manager/run_turn.py); deliver
        # it so the parent continues from it instead of re-submitting the
        # whole task.
        if info.partial and info.result:
            detail += (
                "\n\nPartial output (the run did NOT finish — do not treat "
                f"this as a completed result):\n{info.result}"
            )
    elif result_path and info.result_truncated:
        detail = summarize_result(info.result, result_path)
    else:
        detail = _kept_result or "_No response._"
    detail, _ = redact_exfiltration_urls(detail)
    detail, _ = redact_credentials(detail)
    task_text, _ = redact_exfiltration_urls(info.task)
    task_text, _ = redact_credentials(task_text)
    task_text = clip_preview(task_text, 100)
    usage = format_subagent_usage(info.credits, info.elapsed)
    body = f"{task_text}\n\nUsage: {usage}\n\n{detail}"
    title, _ = redact_exfiltration_urls(title)
    title, _ = redact_credentials(title)

    # A completed run that made no tool call cannot have touched the disk,
    # so it carries the claim note in the event the parent reads its
    # narration from. A lone run or a single wave gets no synthesis turn,
    # so this event is the only place the parent can be told before it
    # reports the work to the user. Stops and failures say nothing: their
    # prose already tells the parent not to treat the output as finished.
    no_tools_note = ""
    if single_outcome == OUTCOME_OK and not _flush_only and info.made_no_tool_calls:
        no_tools_note = f"Warning: Agent `{info.id}` {NO_TOOL_CALLS_NOTE}"
    # A completed run whose final segment wrote a tool call as text instead of
    # running it (``SubagentInfo.leaked_tool_call``) reads as a success while
    # that call never executed. Same channel as the note above, so a lone run
    # and a wave digest line both carry it; the outcome stays completed.
    if single_outcome == OUTCOME_OK and not _flush_only and info.leaked_tool_call:
        _leak_note = f"Warning: Agent `{info.id}` {LEAKED_TOOL_CALL_NOTE}"
        no_tools_note = f"{no_tools_note}\n{_leak_note}" if no_tools_note else _leak_note
    if not _flush_only and info.stale_turn_end_note:
        _stale_note = f"Warning: Agent `{info.id}` {info.stale_turn_end_note}"
        no_tools_note = f"{no_tools_note}\n{_stale_note}" if no_tools_note else _stale_note
    if single_outcome == OUTCOME_OK and not _flush_only and info.served_model_unverified:
        _model_note = f"Warning: Agent `{info.id}` {UNVERIFIED_MODEL_NOTE}"
        no_tools_note = f"{no_tools_note}\n{_model_note}" if no_tools_note else _model_note
    # An isolated run (``spawn_run`` ``isolate``) names its worktree and commits,
    # whatever its outcome: a failed run may have committed too.
    _worktree_note = "" if _flush_only else str(getattr(info, "worktree_note", "") or "")
    if _worktree_note:
        no_tools_note = f"{no_tools_note}\n{_worktree_note}" if no_tools_note else _worktree_note
    # The line saying its backend ran it without guards of its agent's own file, when
    # no tab of its origin could show it (``subagent_backend_guards.say_once``).
    _guard_note = "" if _flush_only else str(getattr(info, "guard_note", "") or "")
    if _guard_note:
        body = f"{_guard_note}\n\n{body}"
        no_tools_note = f"{no_tools_note}\n{_guard_note}" if no_tools_note else _guard_note
    # A run whose session got none of Crew's tools, because a settings file in its
    # folder withheld them, says so and why on any outcome: the parent and the
    # person reading its chat otherwise see only a worker that had no tools.
    _withheld = "" if _flush_only else getattr(info, "crew_tools_withheld_note", "")
    if isinstance(_withheld, str) and _withheld:
        _withheld_note = f"Warning: Agent `{info.id}` {_withheld}"
        no_tools_note = f"{no_tools_note}\n{_withheld_note}" if no_tools_note else _withheld_note
    # A wave member's digest line names the served and requested models itself,
    # so only a lone completion carries this note.
    announce_notes = no_tools_note
    _downgrade = "" if _flush_only or single_outcome != OUTCOME_OK else info.served_model_downgrade
    if isinstance(_downgrade, str) and _downgrade:
        # The requested id comes from the caller: redact before it is broadcast.
        _downgrade, _ = redact_for_display(_downgrade, redact_via_context)
        _downgrade_note = f"Warning: Agent `{info.id}` ran on {_downgrade}."
        announce_notes = (
            f"{announce_notes}\n{_downgrade_note}" if announce_notes else _downgrade_note
        )
    announce = (
        f"{SUBAGENT_COMPLETION_PREFIX}\n"
        f"Agent `{info.id}`"
        f"{f' ({info.agent})' if info.agent else ''}"
        f" {header_status}\n"
        f"Task: {task_text}\n\n"
        f"Usage: {usage}\n\n"
        f"{detail}" + (f"\n\n{announce_notes}" if announce_notes else "")
    )
    _picked = info.picked_model
    if isinstance(_picked, str) and _picked:
        # The pick can hold a custom id someone typed: redact before it is broadcast.
        _picked, _ = redact_for_display(_picked, redact_via_context)
    # Structured header facts for the dashboard card, stamped on the row
    # so a reword of the prose above cannot silently break rendering.
    # The card reads this; the frontend regexes are a fallback.
    # Reassigned for the wave-digest shapes below when this member's
    # completion is folded into a batch chunk instead of injected alone.
    sub_meta = single_completion_meta(
        agent_id=info.id,
        outcome=single_outcome,
        partial=ending is SubagentEnding.PARTIAL,
        agent_name=info.agent or "",
        task=task_text,
        requested_model=info.requested_model or info.model or "",
        resolved_model=info.resolved_model or "",
        picked_model=_picked,
        backend=info.harness_backend,
        # Unrounded; the builder omits a key whose value is unknown.
        credits=info.credits,
        elapsed=info.elapsed,
        cost_usd=info.cost_usd,
        input_tokens=info.input_tokens,
        output_tokens=info.output_tokens,
        cached_read_tokens=info.cache_read_tokens,
        cached_write_tokens=info.cache_creation_tokens,
        start_rejected=getattr(info, "start_rejected", False) is True,
    )

    if _flush_only:
        # The synthetic record has no result of its own. Its title/body
        # are only used by the "parent slot gone → notification only"
        # fallback, so make them describe the WAVE, not a phantom agent.
        title = "Wave results (partial)"
        body = task_text
    return _SubagentReport(
        status=status,
        title=title,
        result_path=result_path,
        detail=detail,
        task_text=task_text,
        usage=usage,
        body=body,
        no_tools_note=no_tools_note,
        announce=announce,
        sub_meta=sub_meta,
    )


def _subagent_wave_digest(
    self: GatewayOrchestrator,
    info: SubagentInfo,
    *,
    report: _SubagentReport,
    _flush_only: bool,
    _batch_id: str,
    _batch_total: int,
    _no_batch_pending: bool,
    _injection_slot_name: str,
    _nested_live: bool = False,
) -> _WaveDigest | None:
    """Account one completion in its wave and decide how the wave delivers it.

    Synchronous on purpose: from reading ``_batch_progress`` to the hold-or-flush
    decision nothing may yield, so a sibling cannot close the wave between this
    member writing its line and deciding how that line is delivered. ``None`` means
    the completion is settled here (held for a later chunk, or nothing to release);
    otherwise the announce and card facts to route, a digest chunk's when one fires.
    """
    # Imported here: this function runs with the gateway's module globals.
    from kiro_crew.preview_text import clip_preview

    status, detail = report.status, report.detail
    usage, result_path = report.usage, report.result_path
    # A digest line quotes less of the task than a lone completion does.
    task_text = clip_preview(report.task_text, 80)
    no_tools_note = report.no_tools_note
    announce, sub_meta = report.announce, report.sub_meta
    # A single completion carries itself; a digest chunk replaces this below.
    body = report.body
    carried = [info.id]
    if _batch_id:
        if _flush_only:
            # Nothing to release (wave already closed / already flushed
            # by a completion that raced this sweep) → no-op.
            _bp = self._batch_progress.get(_batch_id)
            if _bp is None or _bp["done"] <= _bp["flushed"]:
                return None
            bp = _bp
            # A forced flush never closes the wave: the sweep only fires
            # while members are still outstanding, so the wave-close
            # digest (counts + release guidance) is still to come.
            _last = False
            _oc = ""
        else:
            bp = self._batch_progress.setdefault(
                _batch_id,
                {
                    "total": _batch_total,
                    "done": 0,
                    "ok": 0,
                    "err": 0,
                    "stopped": 0,
                    # Failed members a memory wait ended before they
                    # started: dropped work the parent may resubmit. A
                    # refusal is not counted; resubmitting it would only
                    # be refused again.
                    "not_run": 0,
                    # Completed members that ended PARTIAL (no closing reply):
                    # in "ok" for the tally sentence, apart on the card.
                    "partial": 0,
                    "fail_lines": [],
                    "ok_lines": [],
                    "held_ok_deliveries": [],
                    # Members whose delivery is currently held, so the
                    # hold-deadline sweep's timestamps can be cleared
                    # when their chunk finally fires.
                    "held_infos": [],
                    # Chunked delivery bookkeeping: "flushed" = members whose
                    # results have already been delivered in a prior chunk;
                    # "chunks" = digest chunks emitted so far.
                    "flushed": 0,
                    "chunks": 0,
                    # Credits of the members the current chunk delivers; a
                    # mid-wave flush resets it.
                    "chunk_credits": 0.0,
                },
            )
    if _batch_id and not _flush_only:
        # This member's report has been consumed: its contribution is
        # about to land in the wave's done-count, so it stops holding
        # the wave-close fallback open (batch_reports_in_flight).
        # Release in the same synchronous block as the
        # increment so the hold and the count can never be observed
        # apart. The release goes to the manager-level registry -- NOT
        # an agent-record flag -- so an operator clear (DELETE
        # /api/spawn) popping this member from ``_agents`` mid-flight
        # cannot have dropped the hold before this line lands it.
        if self.subagent_mgr is not None:
            self.subagent_mgr.consume_report_hold(_batch_id, info.id)
        bp["done"] += 1
        # The current chunk delivers this member, so its credits join that
        # chunk's sum; an unreported figure adds nothing.
        _member_credits = emit_credits(info.credits)
        if _member_credits is not None:
            bp["chunk_credits"] = bp.get("chunk_credits", 0.0) + _member_credits
        # Imported here: these functions run with the gateway's module globals.
        from kiro_crew.subagent_ending import SubagentEnding

        _oc = info.outcome
        _partial = info.ending is SubagentEnding.PARTIAL
        if _oc == "stopped":
            bp["stopped"] += 1
            if getattr(info, "start_rejected", False) is True:
                bp["start_rejected"] = bp.get("start_rejected", 0) + 1
        elif _oc == "failed":
            bp["err"] += 1
            if (info.error or "").startswith(NEVER_STARTED_MEMORY_PREFIX):
                bp["not_run"] += 1
            elif (info.error or "").startswith(NEVER_STARTED_LANE_SHARE_PREFIX):
                # The per-lane share held it, not memory: its way out is a
                # running agent finishing, so it gets its own line.
                bp["not_run_turn"] = bp.get("not_run_turn", 0) + 1
        else:
            bp["ok"] += 1
            if _partial:
                bp["partial"] = bp.get("partial", 0) + 1
        # Per-member model provenance in the PARENT-READ digest text: the
        # announce body the parent LLM consumes is built from
        # ok_lines/fail_lines, so surface each member's served
        # model inline there — rather than in a structured meta field
        # with no consumer.
        #
        # The served id, with the requested one beside it only when
        # ``served_model_downgrade`` finds them different models: the card's
        # ``isModelDowngrade`` rule, so an ``auto`` member or an alias of its
        # pin never reads as a downgrade. Nothing when no model served. The
        # ids are caller-influenceable (spawn_run.model), so both pass through
        # the display redaction before they enter text broadcast to the
        # dashboard and channels.
        _downgrade = info.served_model_downgrade
        if isinstance(_downgrade, str) and _downgrade:
            _downgrade, _ = redact_for_display(_downgrade, redact_via_context)
        else:
            _downgrade = ""
        _res_model = info.resolved_model or ""
        if _res_model:
            _res_model, _ = redact_for_display(_res_model, redact_via_context)
        if _downgrade:
            _model_tag = f" · {_downgrade}"
        else:
            _model_tag = f" · model {_res_model}" if _res_model else ""
        # Exception-first digest content: failures/stops carry detail,
        # successes are one pointer line (full output stays on disk).
        if _oc == "completed":
            # A completed run is partial for one of two causes, and the
            # digest names which: it kept its streamed output after a
            # generate failure, or it called tools and then closed with no
            # reply. The second case always ends with
            # EMPTY_TURN_NOTICE_AFTER_WORK, which run_turn appends after the
            # keep cap. Imported here: these functions run with the
            # gateway's module globals, which do not carry the notice.
            from kiro_crew.messaging.empty_turn_copy import EMPTY_TURN_NOTICE_AFTER_WORK

            if (info.result or "").endswith(EMPTY_TURN_NOTICE_AFTER_WORK):
                _kept = " (partial: ended without a closing reply after tool calls)"
            else:
                _kept = " (partial: backend failed to generate the final response)"
            _member_line = (
                f"— `{info.id}` completed{_kept if _partial else ''} · {task_text}"
                f"{_model_tag} · {usage}" + (f"\n  → {result_path}" if result_path else "")
                # An incognito or temporary run keeps no result.txt to point at,
                # so its kept answer (bounded by the completion keep) is the line.
                + (f"\n  {detail}" if info.memory_mode != "persistent" else "")
                + (f"\n  {no_tools_note}" if no_tools_note else "")
            )
            bp["ok_lines"].append(_member_line)
        else:
            _finished = getattr(info, "_answer_finished", False) or getattr(
                info, "_ending_claimed", False
            )
            # A finished answer the stop owned is cut at 400 here, so its
            # transcript is named outside the slice, as an ok line's is. A run
            # with no result.txt keeps its whole kept answer in the line instead.
            _kept_whole = _finished and info.memory_mode != "persistent"
            _member_line = (
                f"— `{info.id}` {status} · {task_text}{_model_tag}\n"
                f"  Usage: {usage}\n"
                + (
                    f"  {detail}"
                    if _kept_whole
                    else f"  {detail[:400]}{'…' if len(detail) > 400 else ''}"
                )
                + (f"\n  → {result_path}" if result_path and _finished else "")
                + (f"\n  {no_tools_note}" if no_tools_note else "")
            )
            bp["fail_lines"].append(_member_line)
        _last = bp["total"] > 0 and bp["done"] >= bp["total"]
        if not _last:
            # Robustness: a wave member that failed AT SPAWN never
            # reaches this consumer, so done can never hit total.
            # Completion is decided by THIS batch's outstanding
            # members only (running OR still queued behind the
            # stagger gate) — an unrelated agent under the same
            # parent must neither hold the digest hostage nor
            # release it early.
            #
            # A member whose ``done`` flag has flipped but whose
            # terminal report has not reached this consumer yet is
            # OUTSTANDING too: ``batch_members_pending`` does not
            # count it while its contribution to bp["done"] is still
            # in flight, so without the reports-in-flight check a
            # sibling landing in that window finalizes the wave early
            # and the in-flight report then finalizes it again.
            #
            # The membership lookup ran before this block (see
            # ``_no_batch_pending``); the in-flight read is synchronous
            # and runs after this member released its own hold above.
            try:
                _last = bool(
                    self.subagent_mgr
                    and _no_batch_pending
                    and not self.subagent_mgr.batch_reports_in_flight(_batch_id)
                )
            except Exception:
                _last = False
        if _last:
            self._batch_progress.pop(_batch_id, None)
            # Prune per-wave bookkeeping for ALL wave sizes (bounds
            # _seen_batches / _batch_submitted growth).
            try:
                if self.subagent_mgr:
                    self.subagent_mgr.finalize_batch(_batch_id)
            except Exception:
                logger.debug("finalize_batch failed", exc_info=True)
            try:
                if self.dashboard_state:
                    self.dashboard_state.broadcast_ws(
                        "batch_finished",
                        {
                            "batch_id": _batch_id,
                            "slot": _injection_slot_name,
                            "total": bp["total"],
                            "ok": bp["ok"],
                            "err": bp["err"],
                            "stopped": bp["stopped"],
                        },
                    )
            except Exception:
                logger.debug("batch_finished broadcast failed", exc_info=True)
    if _batch_id:
        if _flush_only and bp["total"] <= 1:
            # Single-member wave: nothing is ever held, and falling
            # through would route the phantom per-agent announce.
            return None
        if bp["total"] > 1:
            # ── Chunked wave delivery ── completed results feed the
            # parent queue-style: every SUBAGENT_DIGEST_CHUNK_SIZE
            # completions, or 60KB of buffered text, flush ONE digest
            # chunk (an injection turn); the final member flushes the
            # remaining partial chunk. The text trigger keeps every member
            # line whole, so its triggering line may carry a chunk past 60KB.
            # This bounds each digest by member count or approximate text size
            # AND gives the parent incremental signal — one straggler does not
            # withhold every sibling's result for its entire runtime.
            #
            # The count trigger alone cannot deliver that incremental
            # signal for a wave smaller than the chunk size: _pending can
            # never reach it, so wave close is the only flush.
            # _flush_only is the LATENCY trigger the count
            # lacks — the reaper's hold-deadline sweep forces the
            # pending chunk out once results have been held too long.
            _pending = bp["done"] - bp["flushed"]
            _pending_text = "\n".join(bp["fail_lines"] + bp["ok_lines"])
            _flush = (
                _last
                or _flush_only
                or _pending >= SUBAGENT_DIGEST_CHUNK_SIZE
                or len(_pending_text) >= 60_000
            )
            if not _flush:
                # Held for the next chunk — the terminal WS event,
                # tracker accounting, and stats above already ran;
                # only the per-agent injection turn is suppressed.
                # Restart safety: flag the member so the run loop SKIPS
                # mark_delivered — its result is not in the parent's
                # context yet, and a "delivered" tombstone would hide it
                # from orphan reconciliation. If the gateway restarts
                # mid-chunk, the orphan path finds these undelivered
                # results and delivers a recovery digest; in normal
                # operation they are marked delivered when their chunk
                # flushes.
                info._digest_held = True
                # Hold clock for the reaper's hold-deadline sweep. Kept
                # separate from _digest_held (the restart-safety flag the
                # run loop reads) so the sweep never mutates that
                # contract; cleared when this member's chunk fires.
                # Monotonic, as the sweep's ``now`` is: a wall-clock step
                # must not force a partial digest out, or hold one past
                # its deadline.
                info._digest_held_at = time.monotonic()
                bp.setdefault("held_infos", []).append(info)
                if self.subagent_mgr:
                    self.subagent_mgr.arm_digest_hold_deadline(info)
                if _oc == "completed":
                    bp["held_ok_deliveries"].append(
                        SubagentDelivery(
                            info.id,
                            info.elapsed,
                            info.credits,
                            leaked_process=getattr(info, "_leaked_process", False) is True,
                            notice_line=_member_line,
                        )
                    )
                elif getattr(info, "_report_owed", False) is True:
                    # A memory-wait expiry the store owes a report until
                    # it reaches the parent: the debt rides with this
                    # chunk, and the settle that delivers the chunk
                    # clears it. Held only here, a restart before the
                    # flush leaves it owed for the next start.
                    bp["held_ok_deliveries"].append(
                        SubagentDelivery(
                            info.id,
                            info.elapsed,
                            info.credits,
                            report_owed=True,
                            notice_line=_member_line,
                        )
                    )
                else:
                    # A stopped or failed member keeps its own tombstone, so it
                    # owes no delivery mark. Its line rides with the chunk only
                    # so a give-up notice can still name it.
                    bp["held_ok_deliveries"].append(
                        SubagentDelivery(
                            info.id,
                            info.elapsed,
                            info.credits,
                            notice_only=True,
                            notice_line=_member_line,
                        )
                    )
                logger.info(
                    "Subagent %s: completion held for digest chunk (%d/%d done)",
                    info.id,
                    bp["done"],
                    bp["total"],
                )
                return None
            # Chunk fires now. Do NOT settle the held members'
            # delivery tombstones here — composition precedes routing,
            # and marking "delivered" before the chunk is handed off
            # would re-open the restart-loss window.
            # Stash the ids on the flushing member: the run loop
            # settles them only after _on_done (which includes the
            # routing below) returns without raising.
            info._digest_settle_deliveries = list(bp.get("held_ok_deliveries", []))
            # These members are released: stop the hold clock so
            # the reaper's deadline sweep does not force a second flush
            # for results this chunk already carries.
            carried = [_held.id for _held in bp.get("held_infos", [])]
            if not _flush_only:
                carried.append(info.id)
            for _held in bp.get("held_infos", []):
                _held._digest_held_at = 0.0
            held_notes = [m.guard_note for m in bp.get("held_infos", []) if m.guard_note]
            body = "\n\n".join([*held_notes, body])
            bp["held_infos"] = []
            _failures = bp["fail_lines"]
            _oks = bp["ok_lines"]
            _digest_body = "\n".join(_failures + _oks)
            bp["chunks"] += 1
            bp["flushed"] = bp["done"]
            _chunk_k = bp["chunks"]
            # Total chunks: full chunks + one final partial. Completion
            # order fills chunks to exactly CHUNK_SIZE, so this is
            # ceil(total / chunk_size) — but a NON-final chunk always
            # has at least the wave-close chunk still to come, so it can
            # never honestly label itself k/k. Without the +1 a
            # deadline-forced flush on a small wave would announce
            # "1/1 — 1 still running", telling the parent the wave is
            # fully delivered while a member is outstanding.
            _chunk_j = max(
                _chunk_k if _last else _chunk_k + 1,
                -(-bp["total"] // SUBAGENT_DIGEST_CHUNK_SIZE),
            )
            _footer = (
                "Failures are listed first. Full outputs are on disk — "
                "read the result paths on demand; do NOT re-run "
                "completed agents."
            )
            if _last:
                # Final chunk: release the spawn-discipline gate.
                #
                # The tally counts this wave's DIRECT members only.
                # ``wave_has_live_nested_spawns`` reports whether a
                # member of this wave has itself spawned work that is
                # still running (its own independent batch, so not in
                # this total). When it is, the completion wording is
                # scoped to the direct members and states that their
                # nested work reports on its own; the unconditional
                # "This run is complete / All results delivered" claim
                # is reserved for a wave with no live nested work. The
                # check is read-only and never withholds the digest.
                # ``_nested_live`` arrives True when the caller's off-loop
                # read found a member's child queued only in the task store.
                if not _nested_live:
                    try:
                        _nested_live = bool(
                            self.subagent_mgr
                            and self.subagent_mgr.wave_has_live_nested_spawns(_batch_id)
                        )
                    except Exception:
                        _nested_live = False
                # Members a memory wait ended are dropped work, not
                # done work. After the tally sentence, which the card
                # regexes anchor on. "Once memory eases": a member the
                # spent episode ended at once is counted too, and a
                # resubmit while that episode lasts is ended at once.
                _not_run_line = (
                    f"{bp['not_run']} of the failed runs never started, so their "
                    f"work was not done: resubmit them once memory "
                    f"eases if it is still needed. "
                    if bp.get("not_run")
                    else ""
                ) + (
                    f"{bp['not_run_turn']} of the failed runs never started because "
                    f"subagents in another lane held their turn, so their work was "
                    f"not done: resubmit them once a running agent finishes if it "
                    f"is still needed. "
                    if bp.get("not_run_turn")
                    else ""
                )
                # Completed members that ended partial stay in the tally's
                # "completed" (the card regexes read it) and are named here.
                _partial_line = (
                    f"{bp['partial']} of the completed runs ended without a final "
                    f"reply: their results may be incomplete. "
                    if bp.get("partial")
                    else ""
                )
                if _nested_live:
                    _completion_line = (
                        f"These {bp['total']} sub-agents finished: "
                        f"{bp['ok']} completed · {bp['err']} failed · "
                        f"{bp['stopped']} stopped. {_not_run_line}{_partial_line}"
                        f"Their results are below. "
                        f"NOTE: a sub-agent in this wave spawned further "
                        f"work that is still running; that nested work "
                        f"is tracked as its own wave and reports "
                        f"separately when it finishes — this digest does "
                        f"NOT cover it.\n"
                        f"Finish processing these results before "
                        f"spawning any follow-up sub-agents.\n"
                    )
                else:
                    _completion_line = (
                        f"wave finished: "
                        f"{bp['ok']} completed · {bp['err']} failed · "
                        f"{bp['stopped']} stopped of {bp['total']} agents. "
                        f"{_not_run_line}{_partial_line}"
                        f"All results delivered.\n"
                        f"This run is complete. Finish processing all "
                        f"results before spawning any follow-up "
                        f"sub-agents.\n"
                    )
                announce = (
                    f"{SUBAGENT_BATCH_COMPLETION_PREFIX}\n"
                    f"Batch results {_chunk_k}/{_chunk_j} — "
                    f"{_completion_line}"
                    f"{_footer}\n\n{_digest_body}"
                )
                # This member's completion is delivered as the wave-close
                # digest, not a per-agent row — stamp the digest's facts
                # (tallies + chunk index) in place of the single-agent
                # meta built above.
                sub_meta = wave_final_meta(
                    chunk=_chunk_k,
                    chunks=_chunk_j,
                    ok=bp["ok"] - bp.get("partial", 0),
                    partial=bp.get("partial", 0),
                    failed=bp["err"],
                    stopped=bp["stopped"],
                    start_rejected=bp.get("start_rejected", 0),
                    total=bp["total"],
                    # This chunk's members only, not the whole wave.
                    credits=bp.get("chunk_credits", 0.0),
                )
            else:
                # Non-final chunk: spawn-discipline guidance — the
                # parent wakes mid-wave, so it must not start new
                # spawns that would interleave with the batches still
                # arriving from this run.
                _remaining = max(0, bp["total"] - bp["done"])
                # A deadline-forced flush is a STRAGGLER release, not a
                # full chunk: say so, or the parent reads "still
                # running" as normal progress and keeps waiting rather
                # than deciding whether the remainder is worth waiting
                # for.
                _why = (
                    f"The results below were finished and held for "
                    f"{int(DIGEST_HOLD_SECS)}s+ while the remaining "
                    f"agent(s) ran, so they are being delivered early "
                    f"as a PARTIAL result set. Synthesize what you can "
                    f"now; if a remaining agent never reports, work "
                    f"with what you have or tell the user.\n"
                    if _flush_only
                    else ""
                )
                # The text can wait in the parent's queue while the
                # remaining members finish, so the counts are dated, in a
                # sentence of their own: a channel row carries no meta and
                # is parsed by its header line.
                announce = (
                    f"{SUBAGENT_BATCH_COMPLETION_PREFIX}\n"
                    f"Batch results {_chunk_k}/{_chunk_j} — "
                    f"{bp['done']} of {bp['total']} delivered, "
                    f"{_remaining} still running.\n"
                    f"These counts were taken when this digest was composed; "
                    f"a running agent may have finished since.\n"
                    f"{_why}"
                    f"Process these results now, but do NOT spawn new "
                    f"sub-agents yet — more result batches from this "
                    f"run are still arriving, and spawning now will "
                    f"interleave with them.\n"
                    f"{_footer}\n\n{_digest_body}"
                )
                # Mid-wave chunk: progress facts (delivered/running), no
                # tallies — mirrors the CHUNK regex the frontend demotes.
                sub_meta = wave_chunk_meta(
                    chunk=_chunk_k,
                    chunks=_chunk_j,
                    delivered=bp["done"],
                    total=bp["total"],
                    running=_remaining,
                    credits=bp.get("chunk_credits", 0.0),
                )
                # Reset per-chunk buffers for the next chunk. (On the
                # final chunk bp was already popped from
                # _batch_progress above — nothing to reset.)
                bp["fail_lines"] = []
                bp["ok_lines"] = []
                bp["held_ok_deliveries"] = []
                bp["chunk_credits"] = 0.0
    return _WaveDigest(announce, sub_meta, tuple(carried), body)
