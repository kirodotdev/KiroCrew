"""The ``local`` provider's ``/api/ws/stt`` session.

A resident whisper.cpp recogniser in this process re-decodes a rolling window
of the person's audio, and a first-ever session fetches its model first, with
progress frames. Served through :mod:`kiro_crew.dashboard.stt_stream`, which
stays the import path.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable

from aiohttp import WSMsgType, web

from kiro_crew import stt
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.stt_stream_endpointer import _build_endpointer
from kiro_crew.dashboard.stt_stream_wire import (
    _CODE_MAX_DURATION,
    _CODE_SESSION_FAILED,
    _MAX_STREAM_DURATION_SECS,
    _MAX_TEXT_FRAME_BYTES,
    STREAM_SAMPLE_RATE_HZ,
    _audited_setup,
    _close_and_end_audit,
    _drop_task_result,
    _emit_end_audit,
    _max_duration_ms,
    _redacted,
)
from kiro_crew.metrics import voice as voice_metrics
from kiro_crew.stt.limits import DECODE_ABORT_GRACE_SECS
from kiro_crew.transcribe import _whisper_language

logger = logging.getLogger("kiro_crew.dashboard.stt_stream")


#: Keep receiving while CPU inference runs, with bounded memory and no dropped
#: speech. The browser can flush 60 seconds of pre-ready audio at once; keep
#: headroom for live frames arriving during that catch-up. A backlog is drained
#: without cosmetic decodes, and overflow fails clearly.
_MAX_LOCAL_BUFFER_BYTES = STREAM_SAMPLE_RATE_HZ * 2 * 90
_MAX_LOCAL_BUFFER_FRAMES = 1024
#: A backlog this long asks the client to stop capturing, so that what was said is
#: transcribed. The audio still on its way then fits below the limits above.
_STOP_LOCAL_BUFFER_BYTES = STREAM_SAMPLE_RATE_HZ * 2 * 80
#: Native abort cleanup precedes socket teardown; allow its final coded frame
#: to reach the browser before the browser's own fallback closes the socket.
_LOCAL_FINAL_WIRE_GRACE_SECS = 15

# Ceiling on the one-time model fetch that precedes a first-ever `local` session.
# Separate from the session cap because it is a transfer of up to 1.6 GB rather than
# a dictation. This bounds the WHOLE transfer, which the downloader's own
# `_NETWORK_STALL_TIMEOUT_SECS` does not: that one bounds each socket read, so a
# mirror trickling one byte per timeout window makes progress forever without ever
# stalling. Generous enough for the largest model on a slow link, since the
# alternative to waiting is a first run that cannot succeed.
_MAX_MODEL_PREPARE_SECS = 1800


def _prepare_timeout_ms() -> int:
    """Milliseconds a client should allow for preparation, per THIS server's ceiling.

    Announced on the `status` frames that say preparation is under way, for the
    same reason `ready` announces `final_timeout_ms`: the deadline belongs to the
    side that owns the wait. A client picking its own number picks one this side
    does not honour, and the only interesting case is the number being SHORTER --
    the client then abandons a load this server is still working on, discarding
    audio the next frame would have transcribed.

    Deliberately longer than the server's own ceiling by the wire grace, so the
    timeout is reached HERE first. This side knows why preparation failed and
    says so in a coded `error`; the client's timer is a backstop for a socket
    that dies without one, and a backstop that fires first would replace every
    real diagnosis with a guess about the connection.
    """
    return (_MAX_MODEL_PREPARE_SECS + _LOCAL_FINAL_WIRE_GRACE_SECS) * 1000


# How often a download in progress republishes its byte count. This is NOT
# cosmetic: `useMeetingTranscription` arms a 20s stall watchdog on the last frame
# it received and RECONNECTS when it fires, so a single status frame at the start
# of a 148MB fetch would have the client tear the socket down and restart the
# transfer in a loop. Anything comfortably under that watchdog works; this also
# happens to make the progress bar move smoothly.
_MODEL_PROGRESS_INTERVAL_SECS = 2.0


async def _run_local_session(
    ws: web.WebSocketResponse,
    cfg: "KiroCrewConfig",
    request: web.Request,
    caller: str,
) -> None:
    """Drive the resident whisper.cpp recogniser over an already-prepared WebSocket.

    Emits the same ``ready`` / ``partial`` / ``final`` frames as the other two
    providers, plus a ``status`` frame around the one-time model download so a
    first-ever session is not indistinguishable from a hang. Every frame this
    branch produces on failure also carries a machine-readable ``code``.

    The recogniser's own endpointing FINALISES an utterance: when the detector
    reports the speaker stopped, the final is sent and the session listens for the
    next utterance. It does NOT close, because a session spans many utterances here
    exactly as it does on the other two providers, and both clients accumulate
    finals. That is also deliberately not the ``endpoint`` frame, which authorises
    the frontend to auto-submit and stays governed by ``stt.endpointing``.

    Nothing here is metered, but the duration cap still applies: an abandoned
    session accumulates buffered audio and holds one of
    ``_MAX_CONCURRENT_SESSIONS`` slots.
    """
    acknowledged_audio_end = 0
    latest_speech_audio_end = 0
    received_samples = 0
    utterance_start = 0  # where in the stream the utterance `capture_vad` reads begins
    with _audited_setup(caller):
        # Imported here, not at module scope: both modules import numpy, and this
        # module is on the import path of every ``kirocrew mcp-dashboard`` server.
        # Inside the audited block so a numpy that fails to load still emits the
        # end audit matching the already-logged ``stt_stream_start``.
        from kiro_crew.stt.engine import pcm_from_int16
        from kiro_crew.stt.vad import Endpointer as AudioEndpointer

        endpointer = _build_endpointer(
            ws, cfg, request, can_submit=lambda: acknowledged_audio_end >= latest_speech_audio_end
        )
        capture_vad = AudioEndpointer(silence_ms=cfg.stt.silence_ms) if endpointer else None
        session = stt.LocalSession(
            model_name=cfg.stt.model,
            language=_whisper_language(cfg.stt.language_code),
            silence_ms=cfg.stt.silence_ms,
            partial_interval_ms=cfg.stt.partial_interval_ms,
            idle_evict_secs=cfg.stt.idle_evict_secs,
            timeout_secs=cfg.stt.timeout_secs,
            threads=cfg.stt.threads,
        )

    # The FIRST fatal cause wins. Both the duration cap and a failed send can end
    # the session, and the cap ends the read loop by cancelling the reader — so
    # without a single claim the second one to run would relabel the first one's
    # audit outcome. Claimed before any awaiting work. `None` means a normal end.
    fatal_outcome: str | None = None
    # Set once the client stops accepting frames, so teardown skips a full-buffer
    # decode whose transcript has nowhere to go.
    client_gone = False
    # The CAP fired, as distinct from the drain deadline, which also claims
    # `timeout` but already sends its own frame.
    capped = False
    # A drain that FAILED under the cap. Its frame replaces the cap's, because the
    # cap frame alone is the promise that nothing accepted was lost.
    drain_failure: dict[str, object] | None = None

    def _claim_fatal(kind: str) -> None:
        nonlocal fatal_outcome
        if fatal_outcome is None:
            fatal_outcome = kind

    async def _send(frame: dict[str, object]) -> bool:
        """Send one JSON frame. False once the client stopped accepting them."""
        nonlocal client_gone
        voice_metrics.observe_stt_frame(frame)
        if client_gone or ws.closed:
            return False
        try:
            await ws.send_json(frame)
            return True
        except Exception:
            # Client disconnected mid-send. Stop relaying rather than logging a
            # traceback per event for the rest of the session.
            client_gone = True
            return False

    async def _relay(events: list["stt.SttEvent"]) -> bool:
        """Forward session events to the client. False means stop the session."""
        nonlocal acknowledged_audio_end, drain_failure
        for event in events:
            if event.kind == stt.KIND_ERROR:
                if fatal_outcome is None:
                    _claim_fatal("error")
                    await _send({"type": "error", "message": event.text, "code": event.code})
                elif capped and drain_failure is None:
                    # The cap's drain failed: the client must learn THAT, not
                    # read the cap frame as "nothing was lost".
                    drain_failure = {"type": "error", "message": event.text, "code": event.code}
                return False
            if event.kind == stt.KIND_STATUS:
                if not await _send(
                    {
                        "type": "status",
                        "stage": event.stage,
                        "downloaded_bytes": event.downloaded_bytes,
                        "total_bytes": event.total_bytes,
                        "code": event.code,
                    }
                ):
                    return False
                continue
            text = _redacted(event.text).strip()
            if event.kind == stt.KIND_FINAL:
                acknowledged_audio_end = max(acknowledged_audio_end, event.audio_end_sample)
                if endpointer is not None:
                    start = event.audio_start_sample
                    began_at_ms = None if start is None else start * 1000 // STREAM_SAMPLE_RATE_HZ
                    endpointer.note_audio_final(text, cut=event.cut, began_at_ms=began_at_ms)
            if not text:
                # An empty final retracts the live hypothesis (for example after
                # hallucination filtering). Silence here would leave that partial
                # available for the browser's disconnect-recovery fallback.
                if event.kind == stt.KIND_FINAL:
                    if not await _send({"type": stt.KIND_FINAL, "text": ""}):
                        return False
                    if endpointer is not None:
                        await endpointer.after_audio_final()
                continue
            if endpointer is not None:
                # Note BEFORE the awaited send, matching the other two branches: a
                # live partial means the user is still speaking, and doing it after
                # `await send_json` leaves a window where that await yields and a
                # stale COMPLETE emits, auto-submitting a truncated request.
                if event.kind == stt.KIND_PARTIAL:
                    endpointer.note_partial(text)
            if not await _send({"type": event.kind, "text": text}):
                return False
            if event.kind == stt.KIND_FINAL and endpointer is not None:
                # A final's own frame, if it owes one, goes before the next
                # event: the client ends the utterance where the recogniser did.
                await endpointer.after_audio_final()
        return True

    async def _give_up(outcome: str) -> None:
        """Abandon the session before the read loop, keeping the audit balanced."""
        session.cancel()
        await _close_and_end_audit(ws, caller, outcome=outcome)
        if endpointer is not None:
            await endpointer.aclose()

    # Asked BEFORE prepare(), which can only answer once the transfer it waits on
    # has finished. A silent 148 MB fetch is indistinguishable from a hang, so the
    # notice has to go out first; live byte progress is served by
    # GET /api/stt/status, which the panel polls once it has seen this.
    # A first run has to fetch the model, and that takes longer than a browser will
    # hold a hot microphone: the client caps its pre-`ready` buffer at a few seconds
    # and releases the mic when `ready` does not arrive, so anything the user said
    # while waiting was captured and then thrown away.
    #
    # So refuse the session instead of accepting speech that cannot survive it. The
    # transfer is still STARTED here, in the background, because the point is that
    # the next attempt works: the panel shows byte progress from
    # GET /api/stt/status, and the download also begins on the mic prewarm that
    # fires when the user first reaches for the button. Streaming stays available on
    # the local provider, which is the whole feature; what is refused is the one
    # first-run window where it could only lose words.
    # Off the loop: `pending_download` resolves the model, and resolving the CUSTOM
    # selection reads and validates `config.json` synchronously (see
    # `models.resolve`). This runs on the websocket handler's task, so doing it
    # inline stalled the gateway on the setting this feature adds.
    pending = await asyncio.to_thread(session.pending_download)
    if pending is not None:
        await _send(
            {
                "type": "status",
                "stage": stt.STAGE_DOWNLOADING,
                "downloaded_bytes": 0,
                "total_bytes": pending.size_bytes,
                "code": stt.CODE_MODEL_MISSING,
            }
        )
        _spawn_model_fetch(session)
        _claim_fatal("error")
        await _send(
            {
                "type": "error",
                "message": "speech model is still downloading",
                "code": stt.CODE_MODEL_MISSING,
            }
        )
        await _give_up("error")
        return

    # The model is on disk but may not be resident yet, and loading it is silent:
    # `pending_download` is None on this path so no `status` goes out, and nothing
    # else does until `ready` after the load. On a slow host that load outruns the
    # client's pre-`ready` buffer (~60s), the mic releases, and the socket has sent
    # nothing either way — the "connects, zero messages, no logs" report. So say the
    # load is under way BEFORE it starts: a `preparing` status frame the client can
    # show and DevTools records, plus a log line, turn a silent cold load into a
    # visible one. Best-effort like every other pre-`ready` send. `pending_load` is
    # advisory (a concurrent session may change residency between the check and the
    # load), so this only ever adds or omits one announce — `prepare` still loads.
    #
    # Off the loop for the same reason as `pending_download` above, and it is the
    # same reason twice because it is the same call underneath: `pending_load`
    # resolves the model too, and resolving the CUSTOM selection reads and validates
    # `config.json` synchronously. `pending_download` returning None is exactly the
    # path that reaches here, so leaving this one inline would have kept the stall
    # this feature introduced on the cold-engine custom session.
    announced_load = await asyncio.to_thread(session.pending_load)
    if announced_load:
        logger.info("Loading local speech model %s before first transcript", cfg.stt.model)
        await _send(
            {
                "type": "status",
                "stage": stt.STAGE_PREPARING,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "code": "",
                "prepare_timeout_ms": _prepare_timeout_ms(),
            }
        )

    # Off the loop like the two checks above: resolving the CUSTOM selection reads config.
    own_model = (await asyncio.to_thread(stt.resolve_model, cfg.stt.model)).name
    prepare_task = asyncio.create_task(session.prepare())
    try:
        events = await asyncio.wait_for(
            asyncio.shield(
                _relay_download_progress(
                    prepare_task,
                    _send,
                    session.pending_load,
                    announced_load,
                    model_name=own_model,
                )
            ),
            timeout=_MAX_MODEL_PREPARE_SECS,
        )
    except asyncio.TimeoutError:
        # Shielded, so the transfer is LEFT RUNNING rather than cancelled:
        # cancelling it releases the model store's transfer lock while its worker
        # thread is still writing the staging file, and the next session would
        # then start a second write to that same path. Only this socket gives up;
        # the bytes land on disk for the next attempt.
        prepare_task.add_done_callback(_drop_task_result)
        _claim_fatal("error")
        logger.warning("Local speech model was not ready within %ds", _MAX_MODEL_PREPARE_SECS)
        await _send(
            {
                "type": "error",
                "message": "speech model is still downloading",
                "code": stt.CODE_MODEL_MISSING,
            }
        )
        await _give_up("error")
        return
    except BaseException:
        # A cancelled prepare has no owner on this side yet: the teardown below
        # only exists once the read loop has been entered. The end audit keeps the
        # trail balanced, since the raise bypasses every later emitter.
        session.cancel()
        if endpointer is not None:
            await endpointer.aclose()
        _emit_end_audit(caller, outcome="error")
        raise

    if not await _relay(events):
        await _give_up(fatal_outcome or "error")
        return
    if pending is not None:
        # Only meaningful when a transfer actually ran: it tells the panel to stop
        # polling for byte progress and drop the download notice.
        if not await _send({"type": "status", "stage": stt.STAGE_READY}):
            await _give_up(fatal_outcome or "error")
            return

    # Enforce the duration cap with a dedicated task, NOT an in-loop check, for the
    # reason the other two branches document: `async for msg in ws` only yields on
    # client data and aiohttp answers heartbeat ping/pong internally, so a client
    # that stops sending audio while the socket stays alive (a throttled background
    # tab, a muted input, a client bug) would never evaluate a message-driven
    # deadline and would hold one of `_MAX_CONCURRENT_SESSIONS` slots indefinitely.
    inbox: asyncio.Queue[bytes | None] = asyncio.Queue()
    buffered_bytes = 0
    input_finished = False
    drain_timed_out = False
    drain_error_needed = False
    drain_task: asyncio.Task[None] | None = None
    receive_task: asyncio.Task[None] | None = None
    owner_task = asyncio.current_task()

    async def _enforce_deadline() -> None:
        nonlocal drain_task, capped
        await asyncio.sleep(_MAX_STREAM_DURATION_SECS)
        # Only the first claimant acts: otherwise the cap and a concurrent
        # failure each emit a frame in the window before the other's close lands,
        # and the client sees two contradictory errors for one failure. A reader
        # that already finished means a client `stop` owns the teardown.
        if fatal_outcome is not None or input_finished:
            return
        _claim_fatal("timeout")
        capped = True
        # A server-initiated stop. Stop READING, let the owner drain what it
        # already accepted and relay the trailing final, then send the cap's
        # frame and close (the `finally` below). Closing here discarded the
        # utterance in flight: up to the utterance backstop of accepted speech
        # per cap, every five minutes of a continuous meeting.
        if drain_task is None:
            drain_task = asyncio.create_task(_enforce_final_deadline())
        # Cancelling this reader is safe, unlike the apple and transcribe ones:
        # its body only queues frames (`put_nowait`), it never awaits a write to
        # the recogniser, so no frame can be cut half-way. Its `finally` ends the
        # inbox the way a client `stop` does.
        if receive_task is not None and not receive_task.done():
            receive_task.cancel()
        else:
            inbox.put_nowait(None)

    async def _enforce_final_deadline() -> None:
        nonlocal drain_timed_out, drain_error_needed
        # Starts at receipt of stop, including the active partial, queued PCM,
        # shared-engine contention, and every final decode still needed.
        await asyncio.sleep(cfg.stt.timeout_secs)
        drain_timed_out = True
        session.cancel()
        if fatal_outcome is None:
            _claim_fatal("timeout")
            drain_error_needed = True
        if owner_task is not None:
            owner_task.cancel()

    async def _receive_audio() -> None:
        nonlocal input_finished
        try:
            await _read_audio()
        finally:
            input_finished = True
            session.stop_partials()
            inbox.put_nowait(None)

    async def _read_audio() -> None:
        nonlocal buffered_bytes, client_gone, drain_task
        asked_to_stop = False
        async for msg in ws:
            if fatal_outcome is not None:
                break
            if msg.type == WSMsgType.BINARY:
                if not msg.data:
                    continue
                if (
                    buffered_bytes + len(msg.data) > _MAX_LOCAL_BUFFER_BYTES
                    or inbox.qsize() >= _MAX_LOCAL_BUFFER_FRAMES
                ):
                    _claim_fatal("error")
                    await _send(
                        {
                            "type": "error",
                            "message": "speech recognition cannot keep up with incoming audio",
                            "code": _CODE_SESSION_FAILED,
                        }
                    )
                    break
                _note_received_speech(msg.data)
                buffered_bytes += len(msg.data)
                inbox.put_nowait(msg.data)
                if buffered_bytes > _STOP_LOCAL_BUFFER_BYTES and not asked_to_stop:
                    asked_to_stop = True
                    await _send({"type": "stop", "code": _CODE_MAX_DURATION})
            elif msg.type == WSMsgType.TEXT:
                if len(msg.data) > _MAX_TEXT_FRAME_BYTES:
                    logger.warning(
                        "Oversized text frame (%d bytes) on /api/ws/stt — closing",
                        len(msg.data),
                    )
                    break
                try:
                    ctrl = json.loads(msg.data)
                except ValueError:
                    continue
                if isinstance(ctrl, dict) and ctrl.get("type") == "stop":
                    drain_task = asyncio.create_task(_enforce_final_deadline())
                    break
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                client_gone = True
                break

    def _note_received_speech(raw: bytes) -> None:
        """Run cheap VAD ahead of every await on queued Whisper inference.

        A final acknowledges its audio position, not a count of transcript
        events: a coalesced feed may also contain a still-live next utterance.
        Quiet input after an endpoint does not make a completed request stale.
        Keep this VAD and LocalSession on the same ordered PCM samples and
        silence_ms. Both reset at the same audio endpoint; final audio_end_sample
        acknowledges that shared position. Transcript-event counts cannot replace
        it because receipt may already be ahead of the decoder.
        """
        nonlocal capture_vad, utterance_start, received_samples, latest_speech_audio_end
        if capture_vad is None or endpointer is None:
            return
        # The judge's own read of whether the audio holds speech, across the
        # recogniser's length ceiling: what a final that ceiling forced waits on.
        endpointer.note_audio(raw)
        pcm = pcm_from_int16(raw)
        while pcm.size:
            had_speech = capture_vad.speech_frames_seen
            update = capture_vad.push(pcm)
            consumed = pcm.size - update.pending.size if update.ended else pcm.size
            received_samples += consumed
            speech_end = capture_vad.speech_end_sample
            if speech_end is not None:
                latest_speech_audio_end = received_samples
                session.note_speech(utterance_start, utterance_start + speech_end)
                if not had_speech:
                    endpointer.note_speech()
            if not update.ended:
                break
            session.note_end(received_samples)
            capture_vad = AudioEndpointer(silence_ms=cfg.stt.silence_ms)
            utterance_start = received_samples
            pcm = update.pending

    deadline_task = asyncio.create_task(_enforce_deadline())
    outcome = "ok"
    try:
        final_timeout_ms = int(
            (cfg.stt.timeout_secs + DECODE_ABORT_GRACE_SECS + _LOCAL_FINAL_WIRE_GRACE_SECS) * 1000
        )
        if await _send(
            {
                "type": "ready",
                "final_timeout_ms": final_timeout_ms,
                "max_duration_ms": _max_duration_ms(),
            }
        ):
            receive_task = asyncio.create_task(_receive_audio())
            while True:
                raw = await inbox.get()
                # The cap is a stop, not a failure: queued audio is still drained
                # to finals, exactly as after a client `stop`.
                if (
                    raw is None
                    or client_gone
                    or ws.closed
                    or (fatal_outcome is not None and not capped)
                ):
                    break
                buffered_bytes -= len(raw)
                # The next queued frame makes this frame's partial obsolete.
                # Stopping has the same effect: drain all audio directly to finals.
                events = await session.feed(
                    raw, allow_partial=not input_finished and not capped and inbox.empty()
                )
                if not await _relay(events) or session.ended:
                    break
            # Our own cancellation (the cap) is not an outcome to re-raise.
            if receive_task.done() and not receive_task.cancelled():
                await receive_task
        if (
            (fatal_outcome is None or capped)
            and not client_gone
            and not ws.closed
            and not session.ended
            and session.has_pending_audio
        ):
            await _relay([await session.finish()])
        else:
            session.cancel()
    except asyncio.CancelledError:
        # A cancelled transport has no recipient for a final. Do not start another
        # full-buffer decode while unwinding its interrupted cosmetic inference.
        session.cancel()
        if drain_timed_out:
            timed_out_frame: dict[str, object] = {
                "type": "error",
                "message": "final speech transcription timed out",
                "code": stt.CODE_DECODE_FAILED,
            }
            if drain_error_needed:
                await _send(timed_out_frame)
            elif capped and drain_failure is None:
                drain_failure = timed_out_frame
        else:
            _claim_fatal("error")
            raise
    except Exception:
        logger.exception("local streaming STT session failed")
        outcome = "error"
        # Only the FIRST fatal claimant sends a frame, the same rule `_relay`
        # applies. A cap that already claimed sends its frame in the `finally`;
        # a raise that interrupted ITS drain is recorded there instead, because
        # the cap frame alone would read as "nothing was lost".
        failed_frame: dict[str, object] = {
            "type": "error",
            "message": "transcription failed",
            "code": _CODE_SESSION_FAILED,
        }
        if fatal_outcome is None:
            _claim_fatal("error")
            await _send(failed_frame)
        elif capped and drain_failure is None:
            drain_failure = failed_frame
    finally:
        # An EXPLICIT claim, not `deadline_task.done()`: the cap ends the read
        # loop by cancelling the reader and may still be unwinding when this
        # `finally` runs, so its `done()` can read False.
        timed_out = fatal_outcome == "timeout"
        # Cancel first among the cleanup steps: it is the one thing that can still
        # touch the socket, and leaving it live past cleanup would close a socket
        # the next request may already own.
        deadline_task.cancel()
        if receive_task is not None and not receive_task.done():
            receive_task.cancel()
        if drain_task is not None and not drain_task.done():
            drain_task.cancel()
        if timed_out:
            logger.info("local streaming STT session hit the %ds cap", _MAX_STREAM_DURATION_SECS)
        if not session.ended:
            session.cancel()
        # After the final, for the reason the AWS path documents: the final is what
        # the endpointer needs to see, and cancelling its tasks first would drop
        # the judgment on the one segment that matters.
        if endpointer is not None:
            await endpointer.aclose()
        await asyncio.gather(
            deadline_task,
            *([receive_task] if receive_task is not None else []),
            *([drain_task] if drain_task is not None else []),
            return_exceptions=True,
        )
        # The cap's own frame goes out AFTER the trailing final it let through,
        # and before the close that `_close_and_end_audit` performs. Keyed on the
        # cap itself: a drain that timed out also reads `timeout`, but it has
        # already sent its own frame. A drain that FAILED under the cap sends its
        # failure instead: the cap frame is the promise that nothing was lost.
        if capped and not client_gone and not ws.closed:
            await _send(
                drain_failure
                or {
                    "type": "error",
                    "message": "max stream duration exceeded",
                    "code": _CODE_MAX_DURATION,
                }
            )
        # A claimed fatal cause outranks the local `outcome`: the read loop can
        # exit cleanly (the cap ended it under the owner) and would otherwise be
        # recorded as "ok" for a session that in fact died.
        await _close_and_end_audit(ws, caller, outcome=fatal_outcome or outcome)


#: Detached model fetches, held so the event loop cannot collect one mid-transfer.
#: A set rather than a single task because two sockets can open before either
#: finishes; the store itself serialises the actual download behind one lock.
_MODEL_FETCH_TASKS: set["asyncio.Task[list[stt.SttEvent]]"] = set()


def _spawn_model_fetch(session: "stt.LocalSession") -> None:
    """Start the model transfer in the background and stop caring about it.

    Deliberately detached from this socket: the socket is about to close, and the
    transfer must outlive it so the user's next attempt finds the weights on disk.
    Exceptions are swallowed by design, because the store records its own failure
    in the status the panel polls, and nothing here is left to report it to.
    """
    task = asyncio.create_task(session.prepare())
    _MODEL_FETCH_TASKS.add(task)
    task.add_done_callback(_MODEL_FETCH_TASKS.discard)
    task.add_done_callback(_drop_task_result)


def _status_int(value: object) -> int:
    """Read a byte count out of the model store's untyped status dict.

    The dict is served straight to the browser as JSON, so it is deliberately
    ``dict[str, object]`` rather than a typed record. A non-numeric value can only
    mean the store has not populated that field yet, which reads as zero.
    """
    return value if isinstance(value, int) else 0


async def _relay_download_progress(
    prepare_task: "asyncio.Task[list[stt.SttEvent]]",
    send: Callable[[dict], Awaitable[bool]],
    pending_load: Callable[[], bool] = lambda: False,
    announced: bool = True,
    model_name: str = "",
) -> list[stt.SttEvent]:
    """Await *prepare_task*, republishing the model store's byte count while it runs.

    A client watchdog treats a quiet socket as a stall and reconnects, which during a
    transfer would abandon it and restart from zero, forever — so a `prepare` that
    ends up downloading has to keep talking.

    That is NOT the first-run path any more: `pending_download()` is asked before
    this, and a session whose model is absent is refused outright rather than made to
    wait (a browser releases the microphone long before a 148 MB fetch finishes, so
    waiting captured speech it then discarded). What reaches here is the narrow race
    where the weights were present at that check and gone by the time `prepare` looked
    — an operator clearing the model directory, or a concurrent eviction — plus the
    `_MAX_MODEL_PREPARE_SECS` ceiling this wait is what applies. Kept for that, not
    for the case its progress frames were originally written for.

    *announced* says whether a `preparing` frame has already gone out, and
    *pending_load* re-asks whether one is owed. Both default to announcing nothing,
    so a caller that does not pass them gets the behaviour this function had before
    the deferred announce existed. *model_name* is the session's own model: a
    transfer of another one holds the store's shown status and is never relayed as
    this session's download. Empty reads the shown status unfiltered.

    Sending is best-effort on purpose: a failed send means the peer is gone, and
    the transfer must still be allowed to finish so the bytes are on disk for the
    next attempt. So a send failure stops the reporting, never the download.
    """
    while True:
        done, _ = await asyncio.wait({prepare_task}, timeout=_MODEL_PROGRESS_INTERVAL_SECS)
        if done:
            return await prepare_task
        status = stt.model_store().status
        # Another model's transfer (a picker fetch, or one left running after the
        # selection changed) is not this session's: it loads its own model or queues
        # its fetch behind that one, so each poll sends `preparing` in place of the bytes.
        foreign = status.get("step") == stt.STAGE_DOWNLOADING and bool(
            model_name and status.get("model") not in (model_name, None, "")
        )
        if foreign or status.get("step") != stt.STAGE_DOWNLOADING:
            # No transfer of this model, so this is the load half of the wait. The
            # caller asked `pending_load()` once BEFORE starting `prepare`, and
            # that read is advisory: a model resident at that instant can be
            # evicted before the load looks for it, and then the load happens with
            # nothing announced. The client's budget for an un-announced wait is
            # the short one, so the utterance it is holding is discarded at sixty
            # seconds while this side is still building the context.
            #
            # Asked again HERE because the answer can only have become true: a load
            # already under way cannot un-need announcing. Gated on `pending_load`
            # rather than on reaching this branch, so a socket where nothing loads and
            # no other transfer runs announces nothing and keeps the short budget --
            # which is the whole reason the two waits are told apart.
            #
            # Off the loop, for the reason the caller offloaded its own pre-check
            # (see the announce site): `pending_load` resolves the model, and
            # resolving the CUSTOM selection reads and validates `config.json`
            # synchronously. Guarded by `not announced` so the blocking read is
            # paid at most once per relay, never on the announced steady state.
            late = not (announced or foreign) and await asyncio.to_thread(pending_load)
            if late:
                logger.info("Local speech model load began after the pre-check saw it resident")
            if late or foreign:
                announced = True
                if not await send(
                    {
                        "type": "status",
                        "stage": stt.STAGE_PREPARING,
                        "downloaded_bytes": 0,
                        "total_bytes": 0,
                        "code": "",
                        "prepare_timeout_ms": _prepare_timeout_ms(),
                    }
                ):
                    return await prepare_task
            continue
        delivered = await send(
            {
                "type": "status",
                "stage": stt.STAGE_DOWNLOADING,
                "downloaded_bytes": _status_int(status.get("downloaded_bytes")),
                "total_bytes": _status_int(status.get("total_bytes")),
                "code": stt.CODE_MODEL_MISSING,
                "prepare_timeout_ms": _prepare_timeout_ms(),
            }
        )
        if not delivered:
            return await prepare_task
        # The load after this transfer is announced again, or the line stays on its bytes.
        announced = False
