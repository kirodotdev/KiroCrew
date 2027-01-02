"""The dashboard turn's stream of text and thinking chunks: each chunk's live redaction (the
live-stream and thinking-stream sinks' redactors) and the segment a text chunk extends
(``_on_text_chunk``, ``_on_thinking_chunk``, ``_release_held_text``), the text the stream reads
in one loop turn, fed to the live-stream redactor once and sent as one frame
(``_send_queued_text``), the stream phases an event ends before its arm (``_end_stream_phases``),
the hold that keeps the backend's alternation placeholder out of the reply
(``_settle_echo_hold``), and what the stream still holds, settled before each event's arm
(``_settle_held_before``)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace as _event_with_text
from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_utils import open_construct_at_end
from kiro_crew.dashboard.live_thinking import note_live_thinking
from kiro_crew.messaging.alternation_echo import (
    could_be_echo,
    echo_prefix_len,
    is_echo,
    past_echo,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        EVENT_COMPACTION_STATUS,
        EVENT_COMPLETE,
        EVENT_STEER_CONSUMED,
        EVENT_TEXT_CHUNK,
        EVENT_THINKING_CHUNK,
        EVENT_TODO_UPDATE,
        EVENT_TOOL_CALL,
        crew_log_emit,
        logger,
    )
    from kiro_crew.dashboard.chat_turn.regenerate_swap import note_regenerate_notice
    from kiro_crew.dashboard.chat_turn.segment_flush import _accumulate_segment_raw, _redact_delta
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _report_consumed
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import (
        _cut_segment,
        _emit_wire,
        _flush_thinking_stream,
        _notice_segment_cut,
        _settle_held,
    )


async def _on_text_chunk(
    turn: _ChatTurn,
    event,
    *,
    released: bool = False,
    echo_checked: bool = False,
    queued: bool = False,
) -> None:
    """A chunk of the reply's text: its live redaction and the segment it extends.

    ``released``: a chunk ``_release_held_text`` replays, past the post-terminal drop.
    ``echo_checked``: a chunk ``_settle_echo_hold`` replays, past the placeholder hold.
    ``queued``: a chunk the stream loop read, whose wire text waits for the rest of its
    loop turn (``_send_queued_text``).
    """
    if turn._notices_held and not event.notice_proven:
        # Text after the held notices: a reply the adapter replays from a turn's
        # result is the last text of its turn, so they are the adapter's own.
        await _settle_held_notices(turn)
    _activity_after_terminal = turn._activity_after_terminal
    _compaction_notice_chunks = turn._compaction_notice_chunks
    _compaction_text_offset = turn._compaction_text_offset
    _crew_log_sid = turn._crew_log_sid
    _crew_log_step = turn._crew_log_step
    _crew_log_step_t0 = turn._crew_log_step_t0
    _crew_log_turn_no = turn._crew_log_turn_no
    _person_steered_turn = turn._person_steered_turn
    in_tool_group = turn.in_tool_group
    slot = turn.slot
    state = turn.state
    # If we just exited a tool group, finalize the streaming
    # message so post-tool text starts a fresh message. The wire
    # redactor is NOT flushed: what it still holds from before the
    # tools is joined to this text (see _cut_segment).
    if in_tool_group:
        _open_construct = open_construct_at_end(turn.assistant_text)
        if turn.assistant_text and _open_construct:
            turn._deferred_cut_text = turn.assistant_text
            logger.debug(
                "segment cut deferred on %s — %s still open",
                slot.key,
                _open_construct,
            )
        elif turn.assistant_text:
            _cut_segment(turn)
            _turn_flushed_visible_text = True
            turn._turn_flushed_visible_text = _turn_flushed_visible_text
        else:
            # No accumulated text, but still tell frontend to
            # finalize any streaming message before tools.
            state.broadcast_ws("chat_segment", {"slot": slot.key})
        # Fallback: text after tools means all preceding tools
        # are complete — mark any that weren't already marked
        # (e.g. tools with no output).
        for m in reversed(slot.messages):
            if m.get("role") == "tool" and not m.get("meta", {}).get("done"):
                m.setdefault("meta", {})["done"] = True
                tcid = m.get("meta", {}).get("tool_call_id", "")
                if tcid:
                    state.broadcast_ws(
                        "tool_result",
                        {
                            "slot": slot.key,
                            "tool_call_id": tcid,
                            "output": "",
                            "final": True,
                        },
                    )
            # A `card` row is a change card / guide offer the
            # tool group's own call put into the conversation, so
            # the scan reads past it like the tool rows around it.
            elif m.get("role") not in ("tool", "permission", "chunk", "card"):
                break
        # The same inference for the log. A tool that produced no
        # output sent no result frame, so its call is still open here;
        # without this it stays open for the life of the file.
        #
        # `completed` is passed EXPLICITLY, and only here: the model
        # went on to produce this text, so the tools it was waiting on
        # did finish. The turn-end closers cannot say that and take the
        # emitter's `unknown` default instead.
        crew_log_emit.close_open_tool_calls(_crew_log_sid, _crew_log_turn_no, status="completed")
        # Text after a tool group means the model was called AGAIN:
        # close the call that issued those tools and open the next.
        # This transition is the only per-model-call boundary the
        # stream exposes -- its terminal event is the turn's, not a
        # call's -- so the step is derived here rather than reported.
        crew_log_emit.on_step_completed(
            _crew_log_sid,
            _crew_log_turn_no,
            _crew_log_step,
            ms=int((time.monotonic() - _crew_log_step_t0) * 1000),
        )
        _crew_log_step = crew_log_emit.on_step_started(_crew_log_sid, _crew_log_turn_no)
        turn._crew_log_step = _crew_log_step
        _crew_log_step_t0 = time.monotonic()
        turn._crew_log_step_t0 = _crew_log_step_t0
    in_tool_group = False
    turn.in_tool_group = in_tool_group
    if turn._terminal_directive_applied and not _person_steered_turn and not released:
        if turn._held_after_job_notice is not None and not event.control_notice:
            turn._held_after_job_notice.append(event)
            await _answer_job_notice(turn)
            return None
        # Turn-end contract: the applied terminal directive is the
        # turn's LAST act, so text after it is never the turn's
        # output. It is not accumulated, streamed or persisted: a
        # quiet end renders no assistant bubble, whatever the model
        # goes on to say. The only record is the count reported at
        # turn end. The common source is not the model's own words
        # at all: a quiet end leaves the backend's history on a
        # tool result, the backend's alternation repair fabricates a
        # self-describing assistant placeholder to fill that gap on
        # the next request, and the model reads it back as its own
        # prior reply and repeats it after each later quiet end.
        # Dropping on the structured signal, not the placeholder's
        # wording, covers that and every other late text alike.
        _activity_after_terminal += 1
        turn._activity_after_terminal = _activity_after_terminal
        if getattr(slot, "_pending_steers", None):
            # May answer a pending steer: _release_held_text streams it.
            turn._held_after_terminal.append(event)
        return None
    _live = not (released or echo_checked or event.control_notice)
    if _live and turn._steer_break_owed is not None:
        # The first text after the turn took a steer in: what the segment holds
        # answers the message before the steer, so it becomes a row of its own.
        # Held text goes out first (its own part of the answer makes the cut),
        # unless this text continues the placeholder: then the cut stays owed.
        _joined = "".join(e.text or "" for e, _ in turn._echo_held) + (event.text or "")
        if not turn._echo_held or not (could_be_echo(_joined) or echo_prefix_len(_joined)):
            await _settle_echo_hold(turn)
            _old = turn.assistant_text if turn._steer_break_owed is not None else ""
            turn._steer_break_owed = None
            if _old.strip() and not open_construct_at_end(_old):
                _notice_segment_cut(turn)
            turn._answer_before_notice = False
    if not echo_checked and not event.control_notice and not turn.has_assistant_text:
        # A segment that opens like the backend's alternation placeholder
        # (``alternation_echo``) is held off the wire and the window until it
        # either is that text, and is dropped, or stops matching it.
        _echo_held = turn._echo_held
        _echo_text = "".join(e.text or "" for e, _ in _echo_held) + (event.text or "")
        if could_be_echo(_echo_text):
            _echo_held.append((event, released))
            return None
        _echo_replay = [*_echo_held, (event, released)]
        _echo_held.clear()
        _echo_end = echo_prefix_len(_echo_text)
        if _echo_end:
            # The placeholder, then the rest of the segment. The rest can open with
            # the placeholder too (a filler held for a person's steer, then the reply
            # to that steer): every whole one goes, and what is left goes through
            # this hold again, as it can still open like one.
            await _drop_echo(turn)
            _echo_rest = _echo_text[_echo_end:].lstrip()
            while _echo_end := echo_prefix_len(_echo_rest):
                _echo_rest = _echo_rest[_echo_end:].lstrip()
            if _echo_rest:
                await _on_text_chunk(
                    turn,
                    _event_with_text(event, text=_echo_rest),
                    released=released,
                    queued=queued,
                )
            return None
        # The held chunks go out with this one, so they wait as it does.
        for _echo_ev, _echo_rel in _echo_replay:
            await _on_text_chunk(
                turn, _echo_ev, released=_echo_rel, echo_checked=True, queued=queued
            )
        return None
    if event.notice_proven:
        # The claude adapter's own compaction notice, proven by its frame and
        # not guessed from its words (``AcpEvent.notice_proven``). The card
        # ``_on_compaction_status`` draws stands for it, as it does for a native
        # ``compaction_update``, which sends no text at all. It is held until it
        # is shown to be the adapter's: dropped at its compaction's end or at
        # the model's output after it, and shown by ``_settle_held_notices``
        # only where it could still be a reply the adapter replays from a
        # turn's result, which names no message id either, or where the turn
        # ends with no compaction end. The turn counts it as any notice chunk;
        # the tool group it ends was closed above.
        _saw_text_chunk = True
        turn._saw_text_chunk = _saw_text_chunk
        _turn_emitted = True
        turn._turn_emitted = _turn_emitted
        if not event.control_notice:
            # Claude Code's copy of a failure's reason, which comes after that
            # failure's end: left out beside its card, but counted as text the
            # turn wrote, as every other consumer counts it.
            slot._turn_wrote_text = True
            turn._refused_segment = None
            await _report_consumed(turn, irreversible=True)
        # The hold keeps two: the first, which a settle shows where no card stands
        # for the notices, and the latest, which may be a reply the adapter replays.
        if not turn._compaction_end_seen:
            turn._notices_held[1:] = [event]
        return None
    # The streamed delta is NOT written to the ledger. Redacting each
    # delta on its own cannot see a credential split across two of
    # them, and token-by-token streaming makes that split the common
    # case -- so the pieces would land in an append-only file that a
    # reader can concatenate. The redacted whole body on
    # ``message/sent`` carries the same content, redacted once over
    # text where the credential is intact and therefore matchable.
    #
    # Pass 4 (`?token=` values) is DEFERRED to that whole-segment run
    # while a companion prefix set is installed: a delta cut inside an
    # approval link shows the pass a `token=` with no prefix before it,
    # so the value is redacted here and the exemption `_redact_segment`
    # would have granted can never apply. Every other pass still runs
    # per delta; the live wire goes through `_wsred`, which never
    # exempts; with the empty default prefix set nothing changes.
    safe_chunk, _removed = _redact_delta(event.text)
    if event.message_id:
        slot.segment_message_id = event.message_id
    _accumulate_segment_raw(slot, event.text, safe_chunk, _removed)
    if not turn.has_assistant_text:
        _compaction_text_offset = 0
        turn._compaction_text_offset = _compaction_text_offset
    if not event.control_notice and safe_chunk.strip():
        slot._turn_wrote_text = True
        turn._model_text_streamed = True
        # A model answered after a refusal hop: its dropped text is not put back.
        turn._refused_segment = None
    turn.append_assistant_text(safe_chunk)
    if event.control_notice:
        # A backend control notice that arrived as assistant text
        # (the claude adapter's "Compacting..."). It accumulates,
        # streams and persists exactly like any other chunk — the
        # text path is deliberately untouched, because every attempt
        # to special-case it there was swallowed by a later layer.
        # Record it instead, so the post-compaction gate can tell
        # the turn's own ANSWER from a control frame: a notice
        # counted as an answer would shadow the continuation branch
        # and leave the request unanswered.
        _compaction_notice_chunks.append(safe_chunk)
        # A Regenerate tells its reply from a control frame the same way: a
        # notice-only row must not replace the previous reply.
        note_regenerate_notice(slot, safe_chunk)
    # Set BEFORE the `_turn_emitted` flip: the consumption report
    # below must stay adjacent to that flip
    # (test_subagent_delivery_ttl_anchor pins that consumption is reported at the
    # first text or tool event), so a diagnostic flag goes
    # above it rather than between the two.
    _saw_text_chunk = True
    turn._saw_text_chunk = _saw_text_chunk
    _turn_emitted = True  # tokens delivered — transient retry now unsafe
    turn._turn_emitted = _turn_emitted
    if not event.control_notice:
        # A backend's own notice ("Compacting...") is not the model reading the prompt.
        await _report_consumed(turn, irreversible=True)
    # Stream to the wire through the rolling buffer (_send_queued_text). The
    # stream loop's own chunk waits for the rest of its loop turn, so chunks read
    # with no wait between them are fed once and go out as one frame; any other
    # chunk is a replay the caller's own frame follows, so it goes out now. The
    # queue keeps the turn's context: a steer or notice cut sends it from another
    # task, and the redaction scope that applies is the turn's.
    if not turn._wire_queue:
        # Imported here: this function runs on chat_runner's globals.
        from contextvars import copy_context

        turn._wire_context = copy_context()
    turn._wire_queue.append(event.text)
    if not queued:
        _send_queued_text(turn)
    elif turn._wire_send is None:
        turn._wire_send = asyncio.get_running_loop().call_soon(_send_queued_text_soon, turn)


def _send_queued_text(turn: _ChatTurn) -> None:
    """Feed the text the stream queued to the live-stream redactor once and send what it
    releases as one ``chat_chunk`` frame; nothing when nothing is queued.

    Called before anything reads ``_wsred`` or sends a frame after that text, so the wire
    keeps the model's order. The redactor reads the same characters in the same order as
    one chunk at a time: only the confirmed-safe prefix goes out, and the trailing run
    that may start a credential is withheld until more text or the segment flush. A run
    left withheld that is one plain word ending a sentence goes out at once: nothing
    after it can make it part of a credential. ``assistant_text`` still gets every chunk
    for the authoritative final redaction. The first output after a tool call or approval
    prompt also settles the run held there (see _cut_segment). The feed runs in the context
    the turn had when it queued the text, so a cut made from another task redacts that
    text as the turn would."""
    handle = turn._wire_send
    if handle is not None:
        turn._wire_send = None
        handle.cancel()
    parts = turn._wire_queue
    if not parts:
        return
    text = "".join(parts)
    parts.clear()
    context = turn._wire_context
    turn._wire_context = None
    assert context is not None  # set with the queue's first part (_on_text_chunk)

    def _feed_and_emit() -> None:
        _wsred = turn._wsred
        wire = _wsred.feed(text) + _wsred.release_sentence_end()
        if wire:
            wire = _settle_held(turn, wire, continued=True)
        _emit_wire(turn, wire)

    context.run(_feed_and_emit)


def _send_queued_text_soon(turn: _ChatTurn) -> None:
    """Send the queued text once the turn yields: the loop callback ``_on_text_chunk`` sets.

    It runs outside the turn, so a raise is logged here; what the redactor then holds goes
    out with the turn's next feed or flush. A turn whose reply is saved sends nothing
    more, as a frame after its end would open a new message on the clients."""
    turn._wire_send = None
    if turn._reply_flushed:
        turn._wire_queue.clear()
        return
    try:
        _send_queued_text(turn)
    except Exception as exc:  # noqa: BLE001 - a loop callback must not raise
        logger.warning(
            "Queued reply text not sent on slot %s: %s", turn.slot.key, type(exc).__name__
        )


def _end_stream_phases(turn: _ChatTurn, event) -> None:
    """End the stream phases *event* ends, before its arm runs.

    Any event but a text chunk sends the text queued before it, so its own frames follow
    that text. Any event but a thinking chunk ends the thinking phase: the thinking
    redactor's withheld tail goes out, so a credential split across thinking chunks can't
    cross the wire raw."""
    if event.kind != EVENT_TEXT_CHUNK:
        _send_queued_text(turn)
    if event.kind != EVENT_THINKING_CHUNK:
        _flush_thinking_stream(turn)


async def _release_held_text(turn: _ChatTurn, *, before_tool: bool = False) -> None:
    """Stream the text held after a quiet end once ``_on_steer_consumed`` lifted the drop.

    ``before_tool``: a tool call is about to render, so the text held so far goes out
    first and the transcript keeps the model's order. Text the model writes before a
    tool call is its work, not the backend's placeholder, so it is kept even if the
    steer is never echoed; only text with no tool call after it stays held.
    """
    _activity_after_terminal = turn._activity_after_terminal
    _held_after_terminal = turn._held_after_terminal
    _person_steered_turn = turn._person_steered_turn
    in_tool_group = turn.in_tool_group
    if not (_held_after_terminal and (_person_steered_turn or before_tool)):
        return None
    # The reply to the steer, not a late chunk: it leaves the turn-end count.
    _activity_after_terminal -= len(_held_after_terminal)
    turn._activity_after_terminal = _activity_after_terminal
    # It arrived before any tool group open now, so replaying it closes none.
    _open_tool_group = in_tool_group
    in_tool_group = False
    turn.in_tool_group = in_tool_group
    _held_events = list(_held_after_terminal)
    _held_after_terminal.clear()
    for _held_event in _held_events:
        await _on_text_chunk(turn, _held_event, released=True)
    in_tool_group = _open_tool_group
    turn.in_tool_group = in_tool_group
    return None


async def _drop_echo(turn: _ChatTurn) -> None:
    """Drop the held alternation placeholder: no chunk, no row, one log line.

    The turn is then judged as if the placeholder never came: one with no other
    text takes the usual empty-reply handling.
    """
    # The model did read the prompt and answer it, with the placeholder.
    await _report_consumed(turn, irreversible=True)
    logger.info("dropped the backend's alternation placeholder echoed on %s", turn.slot.key)


async def _answer_job_notice(turn: _ChatTurn, *, settle: bool = False) -> None:
    """Take the quiet end back once the text held since a job's notice is a reply.

    Blank text and the placeholder leave the quiet end in place. ``settle``: no more
    text comes, so text that only opens like the placeholder is a reply too.
    """
    held = turn._held_after_job_notice
    if not held:
        return None
    reply = past_echo("".join(e.text or "" for e in held))
    if not reply.strip() or (not settle and could_be_echo(reply)):
        return None
    turn.leave_quiet_end()
    # Text still held for a person's steer came first, so it goes out first.
    await _release_held_text(turn, before_tool=True)
    await _on_text_chunk(turn, _event_with_text(held[-1], text=reply))
    return None


async def _settle_held_notices(turn: _ChatTurn, *, keep: int = 0, next_start: bool = False) -> None:
    """End the hold on proven compaction notices: show the first *keep*, drop the rest.

    A shown one goes through ``_on_text_chunk`` as an ordinary notice chunk, as
    every notice chunk did before notices could be proven. A caller keeps one
    where no card will stand for them: a turn that ends with no compaction end
    leaves its one line, and the next compaction's start leaves the line of the one
    before it. At a synthesized end with no model text since the prompt or its last
    steer, the latest held one stays, as it may be a reply the adapter replayed from
    its turn's result (``_settle_held_before``). The first one that the model's
    output after it dropped stays on the turn until a compaction's end
    (``session_events._on_compaction_status``), so such a caller that holds no
    notice shows that one, where it is called. ``next_start``: that caller is the
    next compaction's start, whose own notice ends any tool group open now, so the
    line goes where that notice goes.
    """
    held, turn._notices_held = turn._notices_held, []
    if not keep:
        if held and turn._notice_dropped is None:
            turn._notice_dropped = held[0]
        return None
    dropped, turn._notice_dropped = turn._notice_dropped, None
    for event in held[:keep]:
        await _on_text_chunk(turn, _event_with_text(event, notice_proven=False))
    if dropped is None or held:
        return None
    if next_start:
        await _on_text_chunk(turn, _event_with_text(dropped, notice_proven=False))
        return None
    # It came before any tool group open now, so showing it closes none.
    _open_tool_group = turn.in_tool_group
    in_tool_group = False
    turn.in_tool_group = in_tool_group
    await _on_text_chunk(turn, _event_with_text(dropped, notice_proven=False))
    in_tool_group = _open_tool_group
    turn.in_tool_group = in_tool_group
    return None


async def _settle_echo_hold(turn: _ChatTurn, *, turn_end: bool = False) -> None:
    """End the placeholder hold at a segment's end (a tool call, a steer's cut, the turn's end).

    A held segment that is the whole placeholder is dropped; any other is replayed
    in order, so the transcript keeps the model's own words. Proven compaction
    notices still held are settled first (``_settle_held_notices``): the output
    after them shows they are the adapter's own, and the turn's end keeps one.
    The text the stream queued goes out before any of it: a stream that ends with
    no terminal event reaches the turn's end here.
    """
    _send_queued_text(turn)
    await _settle_held_notices(turn, keep=1 if turn_end else 0)
    await _answer_job_notice(turn, settle=True)
    _echo_held = turn._echo_held
    if not _echo_held:
        return None
    _echo_replay = list(_echo_held)
    _echo_held.clear()
    if is_echo("".join(e.text or "" for e, _ in _echo_replay)):
        await _drop_echo(turn)
        return None
    # Text from after a steer is new text: it goes through the cut still owed.
    _owed = turn._steer_break_owed
    for _i, (_echo_ev, _echo_rel) in enumerate(_echo_replay):
        _is_old = _owed is None or _i < _owed
        await _on_text_chunk(turn, _echo_ev, released=_echo_rel, echo_checked=_is_old)
    return None


async def _settle_adapter_turn_end(turn: _ChatTurn) -> None:
    """Settle held notices where an adapter turn ends: the prompt's end or a steer.

    The adapter replays a turn's result as text when that turn delivered none, after
    all of its output. So with no model text since the last such end, the latest held
    notice may be that reply and stays, as it came; otherwise they are the adapter's.
    """
    replay = bool(turn._notices_held) and not turn._model_text_streamed
    if replay:
        del turn._notices_held[:-1]
    await _settle_held_notices(turn, keep=1 if replay else 0)
    turn._model_text_streamed = False


async def _settle_held_before(turn: _ChatTurn, event) -> None:
    """Settle what the stream still holds before ``_run_chat`` runs *event*'s own arm.

    A tool call ends the segment, and so does the turn's end, which keeps one notice
    (``_settle_echo_hold``). Thinking, a plan update or a compaction's status settles
    held compaction notices (``_settle_held_notices``): its phase is await-free, so the
    settle cannot run inside it.
    """
    if event.kind == EVENT_TOOL_CALL:
        await _settle_echo_hold(turn)
    elif event.kind == EVENT_COMPLETE:
        await _settle_echo_hold(turn, turn_end=True)
    elif event.kind in (EVENT_THINKING_CHUNK, EVENT_TODO_UPDATE):
        await _settle_held_notices(turn)
    elif event.kind == EVENT_COMPACTION_STATUS and event.synthesized:
        # The card drawn next stands for the held notices, but for a possible reply.
        await _settle_adapter_turn_end(turn)
    elif event.kind == EVENT_STEER_CONSUMED and event.text and not event.runtime_global:
        # A steer the turn takes in starts the adapter's next turn, so the one
        # before it has ended, and its output after this cannot show what it was.
        await _settle_adapter_turn_end(turn)
    elif event.kind == EVENT_COMPACTION_STATUS and event.text == "started":
        # The turn's end settles only its last compaction: one before
        # this with no end keeps its line, as no card stands for it.
        await _settle_held_notices(turn, keep=1, next_start=True)
    return None


async def _on_thinking_chunk(turn: _ChatTurn, event) -> None:
    """A chunk of the model's thinking: its live redaction."""
    _thinkred = turn._thinkred
    _ttft_visible = turn._ttft_visible
    slot = turn.slot
    state = turn.state
    # Thinking content is not included in the main response text.
    # Broadcast as a separate WS event for frontend rendering.
    # Streamed through StreamRedactor so a credential split across
    # thinking chunks can't cross the wire unredacted;
    # the withheld tail is flushed by _flush_thinking_stream when the
    # thinking phase ends or the turn completes.
    wire = _thinkred.feed(event.text)
    if wire:
        _ttft_visible.mark(wire)
        state.broadcast_ws(
            "chat_thinking",
            {"slot": slot.key, "content": wire},
        )
        note_live_thinking(slot, wire)
    # Deliberately NOT a turn-emit: do not flip _turn_emitted here.
    # Thinking is ephemeral, kept only for this turn (never persisted to
    # slot.messages and never an irreversible side effect), so a
    # thinking-only turn that then hits a transient backend 5xx is
    # still safe — and worth — retrying. The only cost of a retry is
    # a cosmetic re-stream of reasoning the user already saw; no
    # answer text is doubled and no tool re-runs. If thinking ever
    # starts being persisted, this must become a
    # turn-emit (set _turn_emitted = True) to avoid a double-emit —
    # pinned by TestRunChatTransientRetry.test_transient_after_thinking_only_retries.
    # It IS model activity though: the backend demonstrably serves
    # this conversation, so it must break the poisoned-discard
    # streak (a mid-generation death is not the pre-stream
    # rejection signature).
    _turn_thought = True
    turn._turn_thought = _turn_thought
