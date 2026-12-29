"""What a dashboard turn writes as its reply: the partial reply a dying turn persists, the
abnormal end's usage row, the text and thinking stream flushes, the segment cut at a tool call or
an approval prompt and the run it holds across it, the steer's segment cut, the error rows the
stream watchdogs post, and the whole reply read back from its rows (``_turn_full_reply_text``)."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote

from kiro_crew.constants import reflow_and_label_glued_option_marker, strip_control_comments
from kiro_crew.dashboard.chat_utils import (
    TRANSIENT_RETRY_KIND,
    chunk_generation,
    open_construct_at_end,
    slot_history_key,
)
from kiro_crew.dashboard.live_thinking import flush_live_thinking, note_live_thinking
from kiro_crew.dashboard.slot_persistence.message_entries import text_as_written
from kiro_crew.dashboard.state import row_mid
from kiro_crew.dashboard.turn_dispatch import turn_limit_fired
from kiro_crew.messaging.steer_ack import strip_steering_acks
from kiro_crew.notifications.bus import NotificationValidationError, payload_from_legacy
from kiro_crew.security import redact
from kiro_crew.security.text_redaction import ends_plain_sentence as _ends_plain_sentence

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        STOP_REASON_CANCELLED,
        TurnUsage,
        crew_log_emit,
        logger,
        mcp_apps_render,
        provider_last_turn_usage,
        read_turn_model,
        run_to_completion,
        save_slot_off_loop,
        session_directive,
    )
    from kiro_crew.dashboard.chat_turn.file_changes import _note_reply_row
    from kiro_crew.dashboard.chat_turn.segment_flush import (
        _flush_segment,
        _give_back_run,
        _hold_segment_tail,
        _lift_rows_held_below,
        _open_segment_with,
        _redact_segment,
        _reset_segment_text,
        _segment_row_meta,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_marker import _gateway_shutdown_requested
    from kiro_crew.dashboard.chat_turn.turn_stats import (
        _broadcast_turn_stats,
        _last_reply_row,
        _note_turn_billed,
        _persist_abnormal_turn_usage,
        _session_selected_auto,
        _turn_effort,
        turn_stats_meta,
    )


async def _persist_partial_reply(turn, reason: str = "") -> None:
    """Persist the partial reply of a turn that is ending abnormally.

    ONE helper for every recovery path, so the log copy cannot be forgotten by
    the next path added -- the same reason redaction lives at the emitter's
    boundary rather than at its call sites. Four handlers had this block
    inline and none of them reached the crew log, so a turn that streamed text
    the user watched got a closer saying it ended and nothing saying what it
    had produced.

    ``_flush_segment`` is deliberately not reused: these paths purge the chunk
    rows first and must not broadcast a segment, and the turn is not
    continuing. What they share with it is the obligation to record the body.
    ``interrupted`` is what makes the entry honest -- this text is what the
    turn had produced when it died, not a reply it finished.

    The usage row is the same obligation at the same seam: a turn ending here
    usually reached neither ``EVENT_COMPLETE`` (the dashboard's one
    ``persist_token_record_async`` call) nor its ``_attach_turn_stats``, so
    its credits go unrecorded however much it billed. It is written whether or
    not the turn produced partial text -- a turn cut after 91 tool calls bills
    credits with no final assistant segment -- so it sits outside the
    ``assistant_text`` guard, and the client is still live here because the
    ``finally`` that drops ``slot._acp_client`` runs only after this returns.
    The text is saved BEFORE the usage write: the text save is synchronous
    but the usage write awaits a cancellable provider call, and a shutdown
    that interrupts that await must not also drop the body the user watched
    stream. The row is the recoverable loss (a continuation re-reads provider
    stats; the streamed text does not re-materialise), so it goes last.

    Every recovery seam records the row, including the post-token transient
    seam: a transient attempt's spend lives only in the live session's
    ``last_prompt_stats``, which the next prompt ``carry_over()``-zeroes, so
    no continuation can carry it forward and the seam is the only place that
    can bill it. The once-per-turn ``_turn_usage_persisted`` guard keeps a
    second seam on the same turn from double-billing, and the recovery
    continuation is a separate turn with its own fresh stats and guard.

    The reply also gets the completed-turn footer here, ahead of the shutdown
    save, so a restart keeps it. A cancel delivered on that save is swallowed,
    as ``_persist_abnormal_turn_usage`` swallows one on the usage write in the
    same teardown: re-raised, it would skip the usage row and cost the arm
    that called this its card, its recovery and the ``finally``'s completion.
    """
    slot = turn.slot
    state = turn.state
    # Save the interrupted text FIRST, then write the usage row. The text
    # save is synchronous (append + crew-log emit); the usage write awaits a
    # provider call that can be cancelled by a shutdown mid-await. Doing the
    # text save first means a shutdown that interrupts the usage write cannot
    # also drop the body the user watched stream. The usage row is the
    # recoverable loss (a continuation re-reads provider stats; the text does
    # not re-materialise), so it goes last.
    #
    # ``_reply_flushed``: the end-of-turn flush already saved this text and
    # leaves it in ``assistant_text``, so a cancel landing after it (a late
    # Stop, the turn ceiling's task cancel) must not save it a second time.
    #
    # A run the live stream held at the turn's last display boundary is
    # settled first: back on its row, or into this text when it is part of it.
    rows_changed = _drop_wire_tail(
        turn, keep_for_stream=bool(turn.assistant_text) and not turn._reply_flushed
    )
    if turn.assistant_text and not turn._reply_flushed:
        # A steer held while a construct was open lands below the reply here
        # too, as it does at a normal segment flush.
        held_below = _lift_rows_held_below(slot)
        slot.purge_chunks()
        # Same glued-marker repair and whole-text redaction as
        # _flush_segment (both inside _redact_segment): the interrupted body
        # is the same accumulated text, rendered by the same grammar.
        # Records come out of the same pass for the reason _redact_segment
        # gives: after this line only the placeholder exists, so an
        # interrupted reply would otherwise lose what it explains for good.
        _redacted, _redactions = _redact_segment(slot, turn.assistant_text)
        _note_reply_row(
            slot,
            slot.append(
                "assistant",
                _redacted,
                "msg msg-a",
                meta=_segment_row_meta(slot, _redactions, text=_redacted),
            ),
        )
        if held_below:
            slot.messages.extend(held_below)
            slot._dirty = True
        # Saved once per turn: a recovery arm saves it here, and a cancel
        # landing on the usage write below re-enters this helper.
        turn._reply_flushed = True
        crew_log_emit.on_message_sent(
            turn._crew_log_sid,
            turn._crew_log_turn_no,
            step=turn._crew_log_step,
            text=_redacted,
            interrupted=True,
        )
        rows_changed = True
    # The footer goes on before the shutdown save below, so a restart shows
    # it too. It takes the turn's one billing read, which the usage row at
    # the end reuses; the read is synchronous, so the order "text first,
    # usage write last" still holds. Guarded because it runs ahead of that
    # save: a raise in the billing read costs the footer and the row, and must
    # not also cost the text its save at shutdown.
    try:
        _stamped, _billing = _stamp_abnormal_turn_footer(turn)
    except Exception:
        logger.debug("Stamping the reply footer failed for slot %s", slot.key, exc_info=True)
        _stamped, _billing = False, None
    if (rows_changed or _stamped) and _gateway_shutdown_requested(state):
        # The graceful save ran before these rows changed (this text's row, its
        # footer, or a row the held run just went back on, which can happen with
        # no text after the last tool call or approval prompt), and the turn's
        # teardown skips its own save while the process is going away, so
        # without this the change dies with the process. Saved with the
        # in-flight marker still set: the next start shows this text with its
        # interruption row and the Resume button. Before the usage write and
        # the recovery rows below, so the restart reconciles exactly the text
        # the user watched stream.
        try:
            await run_to_completion(
                save_slot_off_loop(
                    state,
                    slot,
                    force=True,
                    expected_history_key=slot_history_key(slot),
                    expected_slot_name=slot.key,
                )
            )
        except (Exception, asyncio.CancelledError):
            # A cancel delivered on this await is swallowed for the reason
            # _persist_abnormal_turn_usage swallows one: re-raised, it skips
            # the usage row below and the calling arm's card and recovery.
            # ``run_to_completion`` ensures the executor thread finishes the
            # transcript rename before the cancel re-raises here; without it
            # the thread could still hold the jsonl open via ``os.replace``
            # when the turn's reset reads the file back (Windows: sharing
            # violation → PermissionError on the read).
            logger.debug("Saving the partial reply at shutdown failed", exc_info=True)
    # The usage row is written whether or not the turn produced partial text
    # -- a turn cut after many tool calls bills credits with no final
    # assistant segment -- so it sits outside the ``assistant_text`` guard.
    await _record_abnormal_turn_usage(turn, reason, _billing)


async def _record_abnormal_turn_usage(
    turn, reason: str, billing: tuple[TurnUsage, int] | None
) -> None:
    """Write this turn's usage row once, when EVENT_COMPLETE did not.

    ``billing`` is the turn's one billing read and its elapsed time, taken by
    ``_stamp_abnormal_turn_footer``, which also feeds the footer from it when
    it puts one on, so the row and the footer share one value; ``None`` when
    no row is owed.

    Idempotent across the seam's callers via ``_turn_usage_persisted``: more
    than one recovery handler can fire in a turn's teardown, and the row must
    be written once. ``reason`` is the recovery arm's own classification --
    an ``error:``-shaped reason for a process-died / auth-required / terminal
    AcpError end, and ``cancelled`` only for a genuine Stop press -- so
    ``turn_outcome`` sorts dying runtimes into the fault bucket and keeps
    ``cancelled`` reserved for the one end the operator causes deliberately.
    An involuntary cancel that is not a Stop (tab close, idle-slot sweep,
    shutdown, or the turn ceiling) is labelled the neutral
    ``error: cancelled`` by its arm: telling the ceiling apart from the other
    involuntary cancels is a separate concern no row consumer here needs, so
    there is deliberately no distinct ``timeout:`` ceiling label. A caller
    that cannot name a cause (the plain CancelledError arm reached without a
    Stop press) falls back to the turn's own provider stop reason, then
    ``cancelled``.

    The usage row is attributed from the OUTER provider wrapper (``client``),
    not the inner ``AcpClient`` handle: ``provider_seam`` and the
    context-window read live on the wrapper, so the inner handle alone would
    stamp every row ``provider="acp"`` with a ``(0, 0)`` window.
    """
    session_key = turn.session_key
    slot = turn.slot
    if billing is None or turn._turn_usage_persisted:
        return
    _usage, _elapsed_ms = billing
    # Before the write, which can fail or be cancelled.
    _note_turn_billed(turn, _usage)
    if await _persist_abnormal_turn_usage(
        slot,
        turn.client,
        session_key,
        elapsed_ms=_elapsed_ms,
        stop_reason=reason or turn._stop_reason or STOP_REASON_CANCELLED,
        since=turn._turn_stats0,
        usage=_usage,
        delivered=turn._saw_text_chunk,
        reasoning_effort=_turn_effort(turn),
    ):
        turn._turn_usage_persisted = True


def _stamp_abnormal_turn_footer(turn) -> tuple[bool, tuple[TurnUsage, int] | None]:
    """Give an abnormally ended turn's reply its footer, and take its billing read.

    Returns whether this call put a footer on, and the billing the usage row
    is still owed: ``None`` once the row is written, or when the client is
    gone. The inner handle (``slot._acp_client``) is read only to gate on
    liveness -- it is the ref ``_turn_release_handles`` drops, so a non-None read
    means the credits are still reachable. Synchronous, so the caller can run it
    ahead of the shutdown save.
    """
    _ttft_visible = turn._ttft_visible
    slot = turn.slot
    if turn._turn_usage_persisted:
        # Only the figures EVENT_COMPLETE captured are attached here, once
        # (``_turn_footer_attached``, which a stamp from the seam's own live
        # read also sets), and only to this turn's rows: a turn without a
        # boundary has no rows of its own to stamp.
        if not (
            turn._turn_stats_captured and turn._turn_boundary_set and not turn._turn_footer_attached
        ):
            return False, None
        # EVENT_COMPLETE billed this turn and was then cut off before its own
        # end-of-turn attach: the ceiling's native stop was acknowledged, so
        # the turn completed as ``cancelled``, and the task cancel that
        # follows landed on an await in between; or a recovery arm returns
        # before reaching it. The row is written, so the seam must not read or
        # bill again; the reply still gets its footer, from the figures that
        # row was billed with.
        stamped = _attach_abnormal_turn_stats(
            turn,
            TurnUsage(credits=turn._turn_credits, cost_usd=turn._turn_cost_usd),
            turn._turn_elapsed_ms,
            model=turn._turn_model,
            ttft_ms=_ttft_visible.ms,
            first_event_ms=turn._first_event.ms,
            first_visible_ms=_ttft_visible.visible_ms,
            cache_rewrite=turn._turn_cache_rewrite,
            cache_likely=turn._turn_cache_likely,
        )
        return stamped, None
    if slot._acp_client is None:
        return False, None
    _elapsed_ms = int((time.monotonic() - turn._turn_t0) * 1000)
    # Read the turn's billing ONCE: ``provider_last_turn_usage`` consumes the
    # accumulated multi-attempt total, so a second read for the footer would
    # see only the last attempt. The row and the footer share this value.
    _usage = provider_last_turn_usage(turn.client, since=turn._turn_stats0)
    if not turn._turn_boundary_set or turn._turn_footer_attached:
        # A turn that ends before dispatch has no boundary yet, and attaching
        # then would overwrite the previous turn's footer, so it writes only
        # the row; a reply that already has its footer keeps it.
        return False, (_usage, _elapsed_ms)
    # However the turn ended -- a Stop press, an error, a transient retry such
    # as a model at capacity, a stall recovery, an involuntary cancel -- the
    # reply it leaves is one the user read: give it the same footer a
    # completed turn gets, so the model that served it and what it cost are
    # visible where the turn ended, and a recovery or a later turn drawn below
    # it does not take the reply's footer away.
    return _attach_abnormal_turn_stats(turn, _usage, _elapsed_ms), (_usage, _elapsed_ms)


def _attach_abnormal_turn_stats(
    turn,
    usage: TurnUsage,
    elapsed_ms: int,
    *,
    model: str | None = None,
    ttft_ms: int = 0,
    first_event_ms: int = 0,
    first_visible_ms: int = 0,
    cache_rewrite: bool = False,
    cache_likely: bool = False,
) -> bool:
    """Put ``meta.turn_stats`` on the last reply row of a turn that ended abnormally.

    Same shape as a completed turn (``turn_stats_meta``), so the footer
    renders exactly what it renders for a finished turn: elapsed always,
    credits or cost only when the provider reported a non-zero figure. The
    row is the last one the user reads as this turn's reply
    (``_last_reply_row``), which is not always the last assistant-role row: a
    failed compaction appends its notice after the text, and another writer
    can inject an envelope mid-turn. Scoped to this turn's rows by
    ``_turn_start_mid`` and ``_turn_msg_boundary``, which the caller only
    trusts once dispatch has set it; a turn that ended before it wrote any
    reply row gets no footer, because there is no row to carry one. ``model``,
    ``ttft_ms`` and ``cache_rewrite`` are the served model, the first-output
    latency and the prompt-cache rewrite flag EVENT_COMPLETE already read, when
    it did: a cut after the completion keeps the footer the completion would
    have written, all three included, with ``first_event_ms`` and
    ``first_visible_ms`` beside ``ttft_ms``. A turn the seam bills itself reads the
    model here and, as before, records no ``ttft_ms``; it was never judged
    against the previous turn's cache, so it carries no rewrite flag either.
    ``cache_likely``, the estimated flag, is carried the same way as ``cache_rewrite``.
    Returns whether a row received the footer.

    The row is mutated in place, so this marks the slot dirty itself, as every
    in-place row edit must: the periodic flush writes only a dirty slot, and
    one that ran after the reply was saved would otherwise leave the footer
    off disk. It reaches open clients at once (``_broadcast_turn_stats``)
    rather than at the end of a recovery the slot may hand off to next.
    Best-effort: a failure never disturbs the turn's teardown or the usage
    row.
    """
    slot = turn.slot
    state = turn.state
    turn._turn_footer_attached = True
    try:
        stats = turn_stats_meta(
            elapsed_ms,
            float(usage.credits or 0.0),
            float(usage.cost_usd or 0.0),
            (
                (read_turn_model(turn.client) or _session_selected_auto(slot))
                if model is None
                else model
            )
            or "",
            cache_rewrite=cache_rewrite,
            cache_likely=cache_likely,
            model_source=turn.client,
            # None until _on_complete captures it: a cut after completion keeps
            # the captured level even when the seam reads the model itself.
            reasoning_effort=getattr(turn, "_turn_reasoning_effort", None),
        )
        row = _last_reply_row(slot, turn._turn_msg_boundary, turn._turn_start_mid)
        if stats is None or row is None:
            return False
        if ttft_ms > 0:
            stats["ttft_ms"] = int(ttft_ms)
        if first_event_ms > 0:
            stats["first_event_ms"] = int(first_event_ms)
        if first_visible_ms > 0:
            stats["first_visible_ms"] = int(first_visible_ms)
        row.setdefault("meta", {})["turn_stats"] = stats
        # Imported here: this body runs on the chat runner module's globals.
        from kiro_crew.dashboard.engine_subagent_record import attach_engine_record

        # The turn's engine sub-agents, recorded on the row its footer went on.
        attach_engine_record(slot, row)
        slot._dirty = True
    except Exception:
        logger.debug(
            "Failed to attach abnormal-end turn stats for slot %s", slot.key, exc_info=True
        )
        return False
    _broadcast_turn_stats(state, slot, row, stats)
    return True


def _flush_text_stream(turn) -> None:
    """Emit the redactor's withheld tail as a final chat_chunk before a
    segment is finalized, so WS/SSE viewers see the complete (redacted) text
    and never a truncated stream. No-op when the buffer is empty."""
    _wsred = turn._wsred
    continued = _held_continued(turn)
    _emit_wire(turn, _settle_held(turn, _wsred.flush(), continued=continued))


def _emit_wire(turn, wire: str) -> None:
    """Broadcast *wire*, redacted stream output, as one chat_chunk; no-op when empty."""
    _ttft_visible = turn._ttft_visible
    slot = turn.slot
    state = turn.state
    if not wire:
        return
    _ttft_visible.mark(wire)
    turn.chunk_seq += 1
    slot._chunk_seq = turn.chunk_seq
    # The window row carries the same seq (and process generation) as the
    # wire frame so a slot snapshot taken mid-stream can tell the client how
    # far the stream it already contains has advanced (see
    # chat_utils._collapse_wire_rows / chunk_generation).
    row = slot.append("chunk", wire, "chunk")
    row["seq"] = turn.chunk_seq
    row["gen"] = chunk_generation()
    # Imported here: this function runs on chat_runner's globals.
    from kiro_crew.dashboard import crew_api_chat_stream as _live_stream

    _live_stream.note_text(state, slot.key, wire)
    state.broadcast_ws(
        "chat_chunk",
        {"slot": slot.key, "content": wire, "seq": turn.chunk_seq, "gen": chunk_generation()},
    )


# A tool call or an approval prompt is a display boundary INSIDE the reply, not
# its end: the text after it can finish a credential the text before it began,
# and two redaction windows cut there emit and save both halves unmatched. So
# the cut there (_cut_segment) leaves the run _wsred still withholds in the
# redactor, where the next text joins it, and off the row it was cut from. The
# first output that holds the run settles it (_settle_held), judged on the raw
# text: a run that redacts together with the raw text after it exactly as the
# two redact apart is a word of its own and goes back on its row; otherwise it
# opens the segment it continued into and is saved with it, redacted as one
# text. One entry per cut crossed before that output (``turn._held_runs``) --
# the row, the raw run cut off it, the variant the row showed then and the
# crew-log model call the row's text came from -- so a run held over several
# cuts goes back piece by piece. The Slack stream carries its held run across a
# `wait` the same way (slack/handler_runtime/stream.py: move_back, _give_back).


def _held_continued(turn) -> bool:
    """Whether text reached _wsred after the run it holds for a boundary."""
    _wsred = turn._wsred
    held = "".join(run for _, run, _, _ in turn._held_runs)
    return bool(held) and (_wsred.discarding or _wsred.held != held)


def _stands_alone(run: str, after: str) -> bool:
    """Whether raw *run* redacts together with *after*, the raw text that
    followed it, exactly as *run* unchanged followed by *after* redacted alone:
    then no value starts in one and ends in the other."""
    return redact(run + after) == run + redact(after)


def _settle_held(turn, wire: str, *, continued: bool) -> str:
    """Settle the run held at a boundary against *wire*, the redactor's next
    output, and return what is left of *wire* for the current segment.
    *continued* says whether text after the boundary reached the redactor too;
    that text is the slot's raw segment copy, which the cut began afresh."""
    slot = turn.slot
    state = turn.state
    if not turn._held_runs:
        return wire
    held = list(turn._held_runs)
    turn._held_runs.clear()
    run = "".join(piece for _, piece, _, _ in held)
    after = slot.segment_raw_text if continued else ""
    if after is not None and wire.startswith(run) and _stands_alone(run, after):
        for row, piece, variant_idx, step in held:
            _give_back_run(state, slot, row, piece, variant_idx)
            _log_given_back(turn, piece, step)
        return wire[len(run) :]
    if not continued:
        # Nothing followed the run, so what it redacts to is its own row's.
        row, _, variant_idx, step = held[0]
        _give_back_run(state, slot, row, wire, variant_idx)
        _log_given_back(turn, wire, step)
        return ""
    pending = turn.assistant_text
    turn.assistant_text = _open_segment_with(slot, pending, run)
    if turn._deferred_cut_text:
        # The run stands in front of the pending text, so it stands in front of
        # the deferred segment's record too: a compaction terminal keeps the
        # pending text only while it starts with that record.
        head = turn.assistant_text[: len(turn.assistant_text) - len(pending)]
        turn._deferred_cut_text = head + turn._deferred_cut_text
    return wire


def _log_given_back(turn, text: str, step: int) -> None:
    """Record *text*, given back to a row after its cut, in the crew log.

    The row's ``message/sent`` went out at the cut, ahead of the tool call or
    approval prompt, without the run held then. This entry carries the run under
    the same turn and the same model call (*step*), so a model call's text is
    its ``message/sent`` entries joined in order."""
    crew_log_emit.on_message_sent(turn._crew_log_sid, turn._crew_log_turn_no, step=step, text=text)


def _cut_segment(turn, *, broadcast: bool = True) -> None:
    """Finalize the accumulated text as a segment at a display boundary inside
    the reply, holding back the run _wsred still withholds (see _held_runs).

    Held only while the whole segment saves that run as it was written: a run
    the segment already redacts ends a value it holds whole, so the window
    ends here as it does at the reply's end. Nor is a run held when it is one
    plain word ending a sentence (_ends_plain_sentence) and no earlier cut
    holds a run for it to join: no later text can make it part of a credential,
    and holding it hid the row's last word until the model wrote again."""
    _wsred = turn._wsred
    slot = turn.slot
    state = turn.state
    # The detectors' fixed tail hold ends here: what only it held goes out now,
    # redacted, so the row's last words show at the cut as they do with the
    # detectors off. A run the passes or an undecided unit hold stays held, and
    # an empty release leaves the runs earlier cuts hold where they are.
    released = _wsred.release_at_boundary()
    if released:
        _emit_wire(turn, _settle_held(turn, released, continued=True))
    run = "" if _wsred.discarding else _wsred.held
    before = "".join(piece for _, piece, _, _ in turn._held_runs)
    own = run[len(before) :] if run.startswith(before) else ""
    raw = slot.segment_raw_text
    if raw:
        raw = mcp_apps_render.strip_quoted_markers(raw)
    kept = None
    if (
        own
        and (before or not _ends_plain_sentence(own))
        and raw is not None
        and redact(
            session_directive.strip_quoted_markers(reflow_and_label_glued_option_marker(raw)[0])
        ).endswith(own)
    ):
        kept = _hold_segment_tail(slot, turn.assistant_text, own)
    if kept is None:
        if not _wsred.discarding:
            _flush_text_stream(turn)
        _flush_segment(state, slot, turn.assistant_text, broadcast=broadcast)
    else:
        row = _flush_segment(state, slot, kept, broadcast=broadcast)
        turn._held_runs.append((row, own, row.get("variant_idx"), turn._crew_log_step))
    # This cut saved the segment an earlier cut was deferred over, so the
    # deferral ends here: a compaction terminal finalizes the pending text only
    # when it starts with the deferred segment (_on_compaction_status).
    _reset_segment_text(turn)


def _drop_wire_tail(turn, *, keep_for_stream: bool = False) -> bool:
    """Discard what _wsred withholds without broadcasting it, settling a run it
    holds for a boundary first. Call it BEFORE the segment it drops is
    cleared, so a run that belongs to that segment is dropped with it.

    ``keep_for_stream`` gives the redacted remainder only to the Crew API stream
    when the segment is kept. Settling already feeds any run given back to its row.

    True when it settled such a run: back on its row, which changes a row
    already in the window, or into the current segment's text."""
    _wsred = turn._wsred
    settled = bool(turn._held_runs)
    if settled or keep_for_stream:
        continued = _held_continued(turn)
        wire = _settle_held(turn, _wsred.flush(), continued=continued)
        if keep_for_stream:
            # Imported here: this function runs on chat_runner's globals.
            from kiro_crew.dashboard import crew_api_chat_stream as _live_stream

            _live_stream.note_text(turn.state, turn.slot.key, wire)
    _wsred.reset()
    return settled


def _flush_thinking_stream(turn) -> None:
    """Emit the thinking redactor's withheld tail when the thinking phase
    ends (any non-thinking event) or the turn completes. No-op when empty."""
    _thinkred = turn._thinkred
    _ttft_visible = turn._ttft_visible
    slot = turn.slot
    state = turn.state
    wire = _thinkred.flush()
    if wire:
        _ttft_visible.mark(wire)
        state.broadcast_ws("chat_thinking", {"slot": slot.key, "content": wire})
        note_live_thinking(slot, wire)
    flush_live_thinking(slot)


def _steer_segment_cut(turn, *, interrupted: bool = True, steer: bool = False) -> bool:
    """Finalize the accumulated text as a segment at a mid-turn steer.

    Returns True when the cut is held instead of made (``steer=True`` below).

    ``interrupted=False`` is the crewmate send that waits behind this turn
    (``responsive_chat.accept``): the segment is cut so the person's row
    lands where they sent it, but the reply goes on, so it is not marked
    cut off.

    Published on the slot (next to ``_acp_client``) so the dashboard steer
    handler can cut the segment right BEFORE it persists the steer user
    message. Without the cut, kiro-cli keeps the segment open across the
    steer, so ``_flush_segment`` at end-of-segment appends the WHOLE text
    (pre-steer + post-steer) BELOW the steer bubble — the reply the user
    watched stream above their steer jumps to the bottom when the chat_done
    refresh rebuilds from server history — and the pre-steer ``chunk``
    entries are stranded above the bubble forever (the trailing-run walk in
    ``_flush_segment`` stops at the first non-chunk message).

    ``broadcast=False``: a steer's tabs freeze their streaming message at the
    ``steer_push`` echo after this cut unless it says ``held``; a crewmate
    send's tab froze it at its bubble.

    Sync on purpose — the handler and this turn share the event loop, so
    the flush cannot interleave with chunk processing.

    ``steer=True`` (the person's own steer) inside a construct that renders
    only whole (``open_construct_at_end``) does not cut: the halves would
    persist as two rows and neither would parse. The cut is held
    (``_hold_steer_cut``) and paid by ``_pay_held_steer_cut`` once the
    construct closes, or by the turn-end flush. The steer's row lands now and
    that flush moves it below the reply; ``steer_push`` carries ``held`` so
    the clients keep the open message live above the bubble. Other callers
    cut at once: a responsive cancel reads the cut text into its recovery
    rows next.

    Does nothing once the end-of-turn flush saved the reply (``_reply_flushed``):
    the handle outlives that flush while the turn is saved and its Stop hooks
    run, and ``assistant_text`` keeps the saved text for them.
    """
    if turn._reply_flushed:
        return False
    slot = turn.slot
    state = turn.state
    if steer and open_construct_at_end(turn.assistant_text):
        _hold_steer_cut(turn)
        return True
    # Drop the wire redactor's withheld tail instead of emitting it: a
    # chat_chunk broadcast here would arrive AFTER the clients froze their
    # streaming message at the steer boundary, opening a phantom streaming
    # bubble below the steer card. No text is lost — assistant_text
    # accumulates the full segment independently of the wire buffer, and
    # _flush_segment persists (and re-redacts) the full text. A run held at
    # an earlier tool call is settled into its row or into this segment.
    # The Crew API stream has no turn-end refresh, so it alone gets the tail.
    _drop_wire_tail(turn, keep_for_stream=True)
    if turn.assistant_text.strip():
        # The persisted row may hold text the redactor never broadcast (a
        # fully withheld first chunk). It is published quietly, so it is
        # timed at the turn-end refresh, not here.
        turn._ttft_quiet_text = True
        # quiet_persist: the clients already hold this text in their
        # frozen (pre-steer) message; the append's chat_message broadcast
        # would render a duplicate copy below the steer bubble.
        #
        # `interrupted`: this text was CUT OFF, and this site is the one that
        # knows it -- it is cutting the segment precisely because a steer
        # arrived. Without the mark the log cannot tell a reply the user
        # interrupted from one the model finished. It needs no coordination
        # with the echo that proves consumption, which is why this fact is
        # recordable where a steer entry of its own is not.
        _flush_segment(
            state,
            slot,
            turn.assistant_text,
            broadcast=False,
            quiet_persist=True,
            interrupted=interrupted,
        )
        # The flushed segment IS visible output. Every other mid-turn site
        # that resets assistant_text (compaction, clear, agent switch,
        # /compact) sets this flag too; without it, a turn that streamed
        # text, got steered, and then ended with no further text would hit
        # the empty-response branch and requeue the ORIGINAL prompt —
        # re-running its side effects.
        turn._produced_visible_output = True
    # The flush consumes the raw copy; a blank segment does not. This cut saved
    # the segment an earlier cut was deferred over, so the deferral ends here too.
    _reset_segment_text(turn)
    return False


def _hold_steer_cut(turn) -> None:
    """Hold a steer's segment cut while the reply is inside an open construct.

    Records the last row in the window before the steer's own row is
    appended, so the flush that ends this segment can tell the rows written
    since (the steer, and any other durable row) from the segment's own
    chunk and tool rows, and land them below the finished reply. A second
    steer into the same open construct keeps the first mark: every row after
    it belongs below.
    """
    slot = turn.slot
    turn._steer_cut_pending = True
    if getattr(slot, "_steer_hold_after", None) is None:
        slot._steer_hold_after = (slot.messages[-1] if slot.messages else None,)
    logger.debug("steer segment cut held on %s while a construct is open", slot.key)


def _held_cut_close_offset(turn, text: str) -> int | None:
    """Where in *text* the construct a held steer cut waits on closes.

    The offset just past the first line end at which the accumulated text plus
    that much of *text* ends outside every open construct, or None when
    no cut is held, the construct stays open, or it closes only at the end of
    *text* (the end-of-chunk payment already lands there).
    """
    if not text or not getattr(turn, "_steer_cut_pending", False):
        return None
    if getattr(turn.slot, "_steer_hold_after", None) is None:
        return None
    head = turn.assistant_text
    at = text.find("\n")
    while 0 <= at < len(text) - 1:
        if not open_construct_at_end(head + text[: at + 1]):
            return at + 1
        at = text.find("\n", at + 1)
    return None


def _pay_held_steer_cut(turn) -> None:
    """End the segment a held steer cut waits on, once its construct has closed.

    The clients kept this text streaming above the steer bubble, so it is
    finalized out loud: the wire tail goes out, and the flush broadcasts the
    row and the ``chat_segment`` that freezes the streaming message, which
    the next chunk then reopens below the bubble.
    """
    if not turn._steer_cut_pending:
        return
    # Another flush (a tool cut, a compaction reset) already ended the held
    # segment and spent its mark; paying again would cut a later reply.
    if getattr(turn.slot, "_steer_hold_after", None) is None:
        turn._steer_cut_pending = False
        return
    if open_construct_at_end(turn.assistant_text):
        return
    turn._steer_cut_pending = False
    if not turn.assistant_text.strip():
        return
    _flush_text_stream(turn)
    _flush_segment(turn.state, turn.slot, turn.assistant_text, interrupted=True)
    turn._produced_visible_output = True
    _reset_segment_text(turn)


def _notice_segment_cut(turn) -> None:
    """Finalize the accumulated text as a segment before a notice row lands
    while the reply goes on (``session_events._cut_streamed_segment``).

    A display boundary inside the reply, like a tool call: the run the wire
    redactor still withholds waits for the text after the notice
    (_cut_segment), so a value split across the notice is redacted whole.
    A reply the end-of-turn flush saved is left alone, as at the steer cut.
    """
    if turn._reply_flushed:
        return
    if turn.assistant_text:
        _cut_segment(turn)
        _turn_flushed_visible_text = True
        turn._turn_flushed_visible_text = _turn_flushed_visible_text
        # Visible output, as at the steer cut: a reply that ends right after the
        # notice with no more text answered already and is not an empty response.
        turn._produced_visible_output = True
    else:
        turn.state.broadcast_ws("chat_segment", {"slot": turn.slot.key})


def _emit_stale(
    turn, msg: str, *, will_retry: bool = False, notice: str = "", **args: str | int
) -> None:
    # *notice* is the row's gateway notice token, *args* its interpolation values.
    from kiro_crew.dashboard.gateway_notice import gateway_notice_meta

    slot = turn.slot
    meta: dict = {"kind": TRANSIENT_RETRY_KIND} if will_retry else {}
    if notice:
        meta.update(gateway_notice_meta(notice, **args))
    slot.append("error", msg, "msg msg-err", meta=meta or None)
    # No explicit chat_message: slot.append already emits ONE, and it
    # carries `meta` -- a second frame here would arrive untagged.


def _emit_stall(
    turn, msg: str, *, will_retry: bool = False, notice: str = "", **args: str | int
) -> None:
    # *notice* is the row's gateway notice token, *args* its interpolation values.
    from kiro_crew.dashboard.gateway_notice import gateway_notice_meta

    slot = turn.slot
    meta: dict = {"kind": TRANSIENT_RETRY_KIND} if will_retry else {}
    if notice:
        meta.update(gateway_notice_meta(notice, **args))
    slot.append("error", msg, "msg msg-err", meta=meta or None)
    # No explicit chat_message: slot.append already emits ONE, and it
    # carries `meta` -- a second frame here would arrive untagged.


def _emit_error(
    turn, msg: str, *, will_retry: bool = False, notice: str = "", **args: str | int
) -> None:
    # *notice* is the row's gateway notice token, *args* its interpolation values.
    from kiro_crew.dashboard.gateway_notice import gateway_notice_meta

    slot = turn.slot
    meta: dict = {"kind": TRANSIENT_RETRY_KIND} if will_retry else {}
    if notice:
        meta.update(gateway_notice_meta(notice, **args))
    slot.append("error", msg, "msg msg-err", meta=meta or None)
    # No explicit chat_message: slot.append already emits ONE, and it
    # carries `meta` -- a second frame here would arrive untagged.


def _turn_full_reply_text(turn: "_ChatTurn") -> tuple[str, str]:
    """The turn's COMPLETE answer and its FINAL segment, as the transcript shows.

    Returns ``(full_body, final_segment)``. ``full_body`` is everything to
    mirror; ``final_segment`` is the newest reply row's text, the one an OPTIONS
    control must be built from (and only from).

    ``turn.assistant_text`` holds only the segment since the last tool call: a
    tool boundary flushes the text so far to a finalized assistant row and
    resets the accumulator (``_on_tool_call``), so a turn that answers and then
    calls one more tool leaves only the trailing fragment -- or nothing -- in
    it. Mirroring that fragment would publish a truncated reply, or none, on a
    turn whose answer precedes its last tool call, while the dashboard keeps the
    whole thing from the transcript. Reading the final segment from the newest
    row rather than from ``turn.assistant_text`` also keeps a final OPTIONS ask
    whose row was flushed before a text-less last tool call, which empties
    ``turn.assistant_text`` -- the dashboard shows those choices from the same
    row, so the mirror must too.

    The body and the final segment both come from THIS turn's own reply rows
    (filled by ``_note_reply_row`` at every segment flush including the
    end-of-turn one), in window order. Identity, not position: a workflow or
    sub-agent result is appended into the same window by another writer while
    the turn runs and must not be folded into this reply. The rows are already
    redacted and OPTIONS-reflow-repaired by ``_flush_segment``, which is what the
    transcript renders too.

    The ids come from ``turn._reply_mids_snapshot`` when it is set:
    ``_flush_file_changes`` clears the live ``slot._turn_reply_mids`` on exit and
    runs BEFORE this leg, so a turn that wrote a file would otherwise find the
    live list already empty. The snapshot is taken just before that flush. When
    no snapshot was taken (the flush did not run this turn) the live list is
    read. Falls back to ``turn.assistant_text`` for both values when neither
    names a row -- a slot double in a test with no id list, or a turn whose
    single segment has not been flushed into the window.
    """
    trailing = turn.assistant_text
    segments = _turn_reply_segments(turn)
    if not segments:
        return trailing, trailing
    return "\n\n".join(s for s in segments if s), segments[-1]


def _turn_reply_segments(turn: "_ChatTurn") -> list[str]:
    """THIS turn's reply rows that had text, in window order; ``[]`` when none is named.

    Each row is read through :func:`_mirror_row_text`, so a row that held only a
    tag is an empty segment. It stays in the list: it is still the turn's newest
    row, and an earlier row's ``[OPTIONS:]`` ask must not become the final segment.

    The row ids and why they come from the snapshot: :func:`_turn_full_reply_text`.
    """
    return [_mirror_row_text(p) for _, p in _turn_reply_rows(turn) if p]


def _turn_reply_rows(turn: "_ChatTurn") -> list[tuple[str | None, str]]:
    """``(row id, text as written)`` for each of THIS turn's reply rows, in window order."""
    slot = turn.slot
    snapshot = turn._reply_mids_snapshot
    mids = snapshot if isinstance(snapshot, list) else getattr(slot, "_turn_reply_mids", None)
    if not isinstance(mids, list) or not mids:
        return []
    wanted = set(mids)
    # A saved row names the session's stored copy of each picture. The mirror may
    # send a picture only from where the agent works, so it reads the paths the
    # agent wrote; its gates then judge those.
    return [
        (row_mid(row), text_as_written(row_mid(row), row.get("content", "")))
        for row in slot.messages
        if row_mid(row) in wanted and row.get("role") == "assistant"
    ]


def _turn_transcript_entries(turn: "_ChatTurn") -> list[dict]:
    """THIS turn's reply text and its own tool calls, in order and as written.

    What a Stop hook reads as ``turn_transcript`` before its redaction. The rows
    between two calls are one ``text`` entry, joined as :func:`_turn_full_reply_text`
    joins them; a call comes after the last reply row saved when it finished
    (``turn._stop_hook_calls``), and an ``omitted`` entry after the kept calls
    counts the calls past the list's bound. A turn that names no row has
    ``turn.assistant_text`` as its text, as there.
    """
    rows = _turn_reply_rows(turn)
    ids = [mid for mid, _ in rows]
    entries: list[dict] = []

    def add_text(texts: list[str]) -> None:
        joined = "\n\n".join(t for t in (_mirror_row_text(p) for p in texts if p) if t)
        if joined:
            entries.append({"type": "text", "text": joined})

    start = 0
    for before, call in turn._stop_hook_calls:
        end = max(start, ids.index(before) + 1 if before in ids else 0)
        add_text([p for _, p in rows[start:end]])
        start = end
        entries.append(dict(call))
    if turn._stop_hook_calls_left_out:
        entries.append({"type": "omitted", "tool_calls": turn._stop_hook_calls_left_out})
    add_text([p for _, p in rows[start:]] if rows else [turn.assistant_text])
    return entries


def _mirror_row_text(text: str) -> str:
    """*text* without kiro-cli's steering acks, then without the control tags ending it.

    The strip is tail-anchored, so it runs on each row before the rows are joined:
    after the join a mid-turn row's ``<!-- keep-visible -->`` sits mid-body. The ack
    goes first because kiro-cli writes it after the text it follows, so a tag the
    ack trails ends the row only once the ack is gone.
    """
    return strip_control_comments(strip_steering_acks(text))


#: Channel for the bell entry a dying turn raises (notifications/bus.py).
_TURN_DIED_CHANNEL = "system.turn"
#: Legacy ``kind`` on the note. NOT "turn": the frontend's per-kind sound
#: selector reads ``kind`` (``presetForKind``), and "turn" is the
#: conversation-ready chime category, so a dead-turn alert would play the
#: hand-back sound (or none, if that category is muted) rather than being
#: controlled by its own ``system.turn`` channel. "agent" is the neutral kind
#: ``system.monitor`` and ``system.member`` notes use for the same reason; the
#: mute/priority that actually govern this note travel on the channel.
_TURN_DIED_KIND = "agent"
#: Why a terminal arm says the turn died: the copy id the bell renders the note
#: from in the reader's language (``SYSTEM_NOTE_BODY_KEY`` in ``notifMeta.tsx``).
_TurnDiedNote = Literal[
    "chat_stopped_signed_out",
    "chat_stopped_error",
    "chat_stopped_connection_dropped",
    "chat_stopped_agent_restarting",
    "chat_stopped_unrecovered",
    "chat_stopped_busy",
    "chat_stopped_refused",
    "chat_stopped_stalled",
    "chat_stopped_time_limit",
    "chat_stopped_step_limit",
]
#: Each one's English body, kept on the note for every reader with no catalog.
_TURN_DIED_BODIES: dict[_TurnDiedNote, str] = {
    "chat_stopped_signed_out": (
        "The chat stopped because the agent is signed out. Open the chat to sign in."
    ),
    "chat_stopped_error": "The chat stopped with an error. Open the chat to see what happened.",
    "chat_stopped_connection_dropped": (
        "The connection to the agent kept dropping. Open the chat to start a new one."
    ),
    "chat_stopped_agent_restarting": (
        "The agent process kept restarting and the turn did not finish. Open the chat to retry."
    ),
    "chat_stopped_unrecovered": (
        "The chat stopped and could not recover. Open the chat to start a new one."
    ),
    "chat_stopped_busy": (
        "The chat stayed busy and could not recover. Open the chat to start a new one."
    ),
    "chat_stopped_refused": (
        "The model declined to answer and the chat stopped. Open the chat to see why."
    ),
    "chat_stopped_stalled": (
        "The chat stalled and could not recover. Open the chat to start a new one."
    ),
    "chat_stopped_time_limit": "Time limit hit. Open for details.",
    # Read whether or not a queued message then carries the chat on: the turn did
    # stop at the cap, and the chat shows where.
    "chat_stopped_step_limit": (
        "The agent hit its step limit. Open the chat to see where it stopped."
    ),
}


def _notify_turn_limit(state, slot, turn_exit) -> None:
    """Ring the bell for a turn its time limit stopped, from the turn's tail.

    No arm sets ``died_notice`` for it: the limit cancels a turn as a Stop does. Silent when the
    turn rang or a person stopped it (``bell_settled``), or a close took the chat away."""
    if not turn_limit_fired(turn_exit.runner) or turn_exit.bell_settled:
        return
    if state._slots.get(slot.key) is slot:
        ended = SimpleNamespace(state=state, slot=slot, session_key=turn_exit.session_key)
        _notify_turn_died(ended, "chat_stopped_time_limit")


def _turn_chat_is_private(turn) -> bool:
    """Whether the dying turn's chat is Incognito or Temporary, judged from its tab.

    The tab object still answers once a close has taken it out of the registry: its
    own mode (a stricter one still pending included). So do the session the turn ran
    under and the one the tab is linked to, such as a channel tab's thread: the mode
    a channel command set under either key counts (a legacy tab's bare Slack
    timestamp under its ``slack:`` key). A channel tab that is not linked yet does
    not say which channel session it belongs to, so it counts as private.
    """
    from kiro_crew.dashboard.handlers._shared import is_restricted_session_key
    from kiro_crew.dashboard.slot_persistence.metadata_line import pending_slot_memory_mode
    from kiro_crew.messaging import privacy_mode
    from kiro_crew.messaging.link import canonical_key

    slot = turn.slot
    # Its own mode, and a stricter one a background save committed for the tab
    # that the loop has not copied onto it yet.
    if getattr(slot, "is_restricted", False) is True:
        return True
    if pending_slot_memory_mode(slot) not in (None, "persistent"):
        return True
    linked = getattr(slot, "linked_session_key", "")
    linked = linked if isinstance(linked, str) else ""
    keys = {key for key in (turn.session_key, linked) if isinstance(key, str) and key}
    for key in keys | {canonical_key(key) for key in keys}:
        # privacy_mode holds a mode a channel command set under any key, a tab's
        # own ``dashboard:`` key included; the dashboard predicate reads it only for
        # channel keys.
        if privacy_mode.is_restricted(key) or is_restricted_session_key(turn.state, key):
            return True
    return not linked and getattr(slot, "channel_origin", False) is True


def _notify_turn_died(turn, note: _TurnDiedNote) -> None:
    """Raise a notification-bell entry for a turn that DIED and needs the user.

    *note* names why, as a key of :data:`_TURN_DIED_BODIES`. When a turn ends in
    an error the user must act on -- a provider 5xx / throttle, a content-filter refusal, a
    terminal transport death, or the engine's per-turn request cap -- the transcript
    shows the inline error card with its Resume/Continue control, but nothing reaches
    the bell, so an operator working in another session learns work has stopped only
    by opening it. This reuses the one notification-bus publish path (``state.notify``
    -> ``payload_from_legacy`` -> ``NotificationBus.push``, the same path
    ``send_notification`` uses) rather than adding a new surface.

    Called ONLY from the TERMINAL arms (never a ``will_retry`` recovery, which
    needs nothing from the user): the turn is over and the next move is the
    operator's. Minimal by design -- a default-priority bell entry on
    ``system.turn`` with a deep link to the session. "When/how loud" the issue
    left open, so there is no new sound category or settings beyond the channel
    itself; a user who wants it louder (or muted) raises (or mutes) the channel
    in Settings -> Notifications.

    Three scopings keep it from firing where it is not wanted:

    * An APP-owned chat (``slot._app``) is skipped -- an app owns its chat's
      continuation, so a dead turn there is the app's to handle, not an
      operator's to be alerted to.
    * A throwaway API slot (``slot._dashboard_card_exempt``: the session of one
      ``/v1/responses`` or ``/v1/chat/completions`` request, of a Bot wake or of
      a scheduled run) is skipped -- nobody follows it, and it is removed when
      its request returns, so the note's link would open a chat that is gone.
    * ``group_key`` is one entry per session, so a session that dies, is
      resumed, and dies again stacks into a single bell row instead of a pile;
      ``publisher_session`` attributes the note to the session so THAT session's
      own mute applies -- a session the user has muted is silenced, which is the
      honest answer to "only when it is not the session in focus" without the
      backend inventing per-client focus tracking the bell has never had.

    Best-effort: ``state.notify`` already swallows a validation error, and the
    whole call is guarded so a notification failure never disturbs the dying
    turn's teardown, which owns the recoverable work.
    """
    slot = turn.slot
    state = turn.state
    # An app owns its chat's continuation; a human-created session has _app "".
    if getattr(slot, "_app", ""):
        return
    # One request's or one wake's session, removed when it returns: nobody
    # follows it, and the note's link would open a chat that is gone.
    if getattr(slot, "_dashboard_card_exempt", False) is True:
        return
    session_key = turn.session_key
    try:
        # A dashboard-internal path (NotificationBus validates: leading "/",
        # no scheme, no protocol-relative "//"). ``sid`` keys on the slot, the
        # shape the SPA reads (chat_backfill.session_deep_link); quoted because
        # a channel/cron session key is not guaranteed URL-safe.
        url = f"/chat?sid={quote(slot.key, safe='')}" if slot.key else None
        meta: dict[str, str] = {}
        if slot.key:
            # Name the dying slot so the banner gate scopes to it: a banner is
            # suppressed only while the operator is viewing THAT slot
            # (targetsCurrentView's n.slot === activeSlot branch), not whenever
            # they are on any /chat page -- which is the whole "in another
            # session" case this exists for. Same key member_message_notes uses.
            meta["slot"] = slot.key
            # The transcript Resume chat reopens once the tab is archived: the
            # slot name alone names none.
            meta["history_key"] = slot_history_key(slot)
        # A Bot's own DM thread is not a chat-page surface, so `/chat?sid=`
        # would open the chat page on some other session. Its note links the
        # Members page thread, as the Bot's other notes do.
        from kiro_crew.dashboard.mate_thread_wakes import is_crewmate_thread

        if is_crewmate_thread(slot):
            from kiro_crew.dashboard.member_message_notes import thread_url

            url = thread_url(slot.agent)
        # Build the payload and set group_key on it, the way every other legacy
        # producer stacks a note (member_message_notes._publish,
        # terminal_lifecycle, member_goals): group_key is a schema field the bus
        # drops from meta, and threading a second way to pass it through the
        # adapter layers would be a duplicate mechanism.
        payload = payload_from_legacy(
            _TURN_DIED_KIND,
            "⚠️ A chat stopped",
            _TURN_DIED_BODIES[note],
            meta or None,
            url=url,
            channel=_TURN_DIED_CHANNEL,
            # The session's own mute applies to its dead-turn alert. Keyed on
            # slot.key, NOT session_key: session_is_muted resolves the publisher
            # through caller_slot_key, which matches a slot's key / history key /
            # stem -- never an unbound channel-born slot's effective session key
            # (`dashboard:slack_<ts>`), which would read as unmuted. Same key
            # member_message_notes publishes under.
            publisher_session=slot.key or None,
            i18n={"id": note},
            dnd_exempt=True,
        )
        # Judged here, from the tab this turn holds: by delivery a close can have
        # taken the tab out of the registry and resettled its restricted key, and
        # the note names the chat only by the tab.
        try:
            payload.restricted = _turn_chat_is_private(turn)
        except Exception:
            # Unread, the note still rings, and an export leaves it out.
            logger.debug("Dead-turn note privacy unread for slot %s", slot.key, exc_info=True)
            payload.restricted = True
        # One stacked bell row per session, not one per death.
        if session_key:
            payload.group_key = f"turn-died:{session_key}"
        state.notification_bus.push(payload)
    except NotificationValidationError:
        logger.debug("Dead-turn notification dropped for slot %s", slot.key, exc_info=True)
    except Exception:
        logger.debug("Dead-turn notification failed for slot %s", slot.key, exc_info=True)
