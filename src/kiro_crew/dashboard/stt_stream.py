"""Streaming STT WebSocket endpoint.

Forwards 16 kHz Int16 PCM audio chunks from the browser to a recogniser and
relays partial + final transcripts back to the client. Three providers stream
behind this one socket and the client cannot tell them apart: ``local`` (a
resident whisper.cpp recogniser in this process, the default), ``apple``
(on-device SpeechAnalyzer, macOS 26+) and ``transcribe`` (paid AWS). Requires
``stt.streaming == true``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any, AsyncIterator, Awaitable, Callable, Iterator

from aiohttp import WSMessage, WSMsgType, web

# Streaming-path dep. Declared in Config + setup.cfg, but keep the module
# importable without it so a stale-env gateway still starts and cli_doctor
# can diagnose. api_ws_stt() re-checks and returns a friendly WS error.
try:
    from amazon_transcribe.client import TranscribeStreamingClient
    from amazon_transcribe.exceptions import UnknownServiceException as _TranscribeUnknownService
except ImportError:  # pragma: no cover — exercised by test_import_error_*
    TranscribeStreamingClient = None  # type: ignore[assignment,misc]
    _TranscribeUnknownService = None  # type: ignore[assignment,misc]

from kiro_crew import aws_consent, stt
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.origin import check_origin, mark_audit_claimed
from kiro_crew.dashboard.stt_adapted_stream import _run_registered_session, run_codex_session
from kiro_crew.dashboard.stt_stream_transcribe_args import (
    _client_identifies_languages,
    _transcribe_language_kwargs,
    _vocabulary_rejected,
)
from kiro_crew.dashboard.ws_heartbeat import LagTolerantWebSocketResponse
from kiro_crew.extras import install_hint
from kiro_crew.llm_helpers import run_bg_oneliner
from kiro_crew.metrics import voice as voice_metrics
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel
from kiro_crew.start_priority import StartPriority
from kiro_crew.stt.limits import DECODE_ABORT_GRACE_SECS
from kiro_crew.transcribe import _ProfileCredentialResolver, _whisper_language, availability_detail

logger = logging.getLogger(__name__)

# Browser AudioWorklet downsamples to 16 kHz Int16 PCM mono.
STREAM_SAMPLE_RATE_HZ = 16000
#: The on-device whisper.cpp provider, and the default. Named because more than one
#: module has to ask "is this the resident-model path", and the ones that decide
#: whether to download 148 MB of weights must not do it on a bare string literal.
PROVIDER_LOCAL = "local"
# Providers with a live streaming implementation behind this endpoint. `local`
# re-decodes a rolling window on a resident whisper.cpp model in this process,
# `apple` streams on-device via SpeechAnalyzer (macOS 26+), and `transcribe`
# streams from AWS. The default is first.
_STREAMING_PROVIDERS = (PROVIDER_LOCAL, "apple", "transcribe", "codex")


def streaming_providers() -> tuple[str, ...]:
    """Who may open ``/api/ws/stt``; see ``speech_providers.streaming_stt_names``."""
    from kiro_crew import speech_providers

    return speech_providers.streaming_stt_names(_STREAMING_PROVIDERS)


# Cap per-WebSocket-frame size (128 KiB) — small enough to reject obvious
# abuse, large enough for any reasonable 16 kHz PCM chunk cadence.
_MAX_WS_MSG_SIZE = 128 * 1024
# Cap total session duration (seconds). What an abandoned or malicious socket
# left open costs differs by provider and is unbounded in every case: on
# `transcribe` it bills per audio-second ($0.024/min), on `apple` it holds a
# helper process and an OS recognition session, on `local` it accumulates
# buffered audio and keeps queueing decodes onto the one shared model. 5 min
# covers realistic dictation; longer sessions require explicit reconnect.
_MAX_STREAM_DURATION_SECS = 300


def _max_duration_ms() -> int:
    """The connection cap, as the ``ready`` frame advertises it.

    Read at call time rather than bound at import, so a test that shortens the
    cap sees the shortened advertisement, and so a client's rotation plan always
    reflects the cap this process enforces. A client that outlives one connection
    (the Meetings app) rotates to a fresh socket before this many milliseconds
    instead of discovering the cap by being ended.
    """
    return int(_MAX_STREAM_DURATION_SECS * 1000)


async def _receive_until(
    ws: web.WebSocketResponse, stop: asyncio.Event
) -> AsyncIterator[WSMessage]:
    """Yield the socket's messages until it ends or *stop* is set.

    The same iteration ``async for msg in ws`` gives (it ends on CLOSE, CLOSING
    and CLOSED and yields everything else, ERROR included), plus one exit: a
    *stop* raised by the duration cap. Stopping is observed only BETWEEN
    messages, never inside the body that forwards one. Cancelling the reader
    task instead could interrupt ``session.feed`` or ``send_audio_event``
    half-way and leave the recogniser's input stream with a truncated frame; the
    only await this cancels is the pending ``receive()``, which is what a
    ``break`` out of ``async for`` leaves behind too.
    """
    # Driven through the socket's own async-iteration protocol rather than
    # `receive()`, so it ends where `async for` ends (aiohttp raises
    # StopAsyncIteration on CLOSE, CLOSING and CLOSED) and so a test double that
    # implements only `__aiter__` is read the same way.
    messages = ws.__aiter__()
    stop_task = asyncio.ensure_future(stop.wait())
    nxt: asyncio.Task[WSMessage] | None = None
    try:
        while not stop.is_set():
            nxt = asyncio.ensure_future(messages.__anext__())
            done, _ = await asyncio.wait({nxt, stop_task}, return_when=asyncio.FIRST_COMPLETED)
            if nxt not in done:
                nxt.cancel()
                await asyncio.gather(nxt, return_exceptions=True)
                return
            try:
                msg = nxt.result()
            except StopAsyncIteration:
                return
            finally:
                nxt = None
            yield msg
    finally:
        # An outer cancellation (client gone, server shutdown) lands in the
        # `wait` above and must take the pending read down with it, or that read
        # sits in `receive()` until the close and ends unretrieved.
        stop_task.cancel()
        pending = [stop_task] + ([nxt] if nxt is not None and not nxt.done() else [])
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


# Cap text-frame size — the only valid text frame is `{"type":"stop"}`
# (15 bytes). Reject obvious abuse without the 128 KiB binary cap.
_MAX_TEXT_FRAME_BYTES = 256
#: Keep receiving while CPU inference runs, with bounded memory and no dropped
#: speech. The browser can flush 60 seconds of pre-ready audio at once; keep
#: headroom for live frames arriving during that catch-up. A backlog is drained
#: without cosmetic decodes, and overflow fails clearly.
_MAX_LOCAL_BUFFER_BYTES = STREAM_SAMPLE_RATE_HZ * 2 * 90
_MAX_LOCAL_BUFFER_FRAMES = 1024
#: Native abort cleanup precedes socket teardown; allow its final coded frame
#: to reach the browser before the browser's own fallback closes the socket.
_LOCAL_FINAL_WIRE_GRACE_SECS = 15
#: After the cap, how long a reader may stay inside the frame it is forwarding
#: before it is cancelled after all: a helper that stopped reading its stdin
#: would otherwise hold the session, and its slot, until a gateway restart.
_CAP_READER_GRACE_SECS = 5.0
# Cap concurrent streaming sessions per-process, for all three providers. Only
# `transcribe` carries a cost reason (each open socket is a billable session and
# counts against the account's concurrent-stream quota); the free on-device
# providers are capped for capacity, not money — every `local` session buffers
# its whole utterance and serialises its decodes onto the single resident model,
# so past a few simultaneous speakers partials fall behind the talker instead of
# multiplying threads. Not widened for the free providers: the number that would
# justify a higher cap is a measured one, and nothing here has measured it.
# Safe as a plain int on the single-threaded asyncio loop.
_MAX_CONCURRENT_SESSIONS = 3
_active_sessions = 0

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

# Machine-readable reasons on every `error` frame this endpoint emits, on all
# three providers. The browser renders localised text, so the English `message` is
# advisory and the code is the contract: an uncoded frame is untranslatable
# English in a 12-language UI. Codes the stt package already owns
# (`stt_extra_missing`, `stt_model_missing`, …) and the availability codes
# `transcribe.availability_detail` returns travel through unchanged rather than
# being remapped, so one vocabulary covers the settings panel and the socket.
_CODE_MAX_DURATION = "stt_max_duration_exceeded"
_CODE_SESSION_FAILED = "stt_session_failed"
#: The codes an edition session's ``error`` event may carry through to the
#: client. Any other code, or none, is relayed as ``_CODE_SESSION_FAILED``, so a
#: provider can name a condition the dashboard already renders but cannot
#: invent one it has no text for. ``_CODE_MAX_DURATION`` is how a provider that
#: owns its session limit reports reaching it.
RELAYED_SESSION_ERROR_CODES = frozenset({_CODE_MAX_DURATION})
# When the gateway's streaming gate refuses the WebSocket before the upgrade,
# the client only sees a 503 — no error frame, no code. Sending an error frame
# through the upgraded socket lets `STT_ERROR_KEY` map it to the right message.
_CODE_STREAMING_DISABLED = "stt_streaming_disabled"
# The one condition no existing code names: streaming Transcribe bills per audio
# second, so the socket refuses without a recorded operator grant for this exact
# profile+region. Distinct from `_CODE_SESSION_FAILED` because the fix is an
# operator action in Settings rather than a retry.
_CODE_CONSENT_REQUIRED = "stt_consent_required"
# Amazon Transcribe refused to open a stream with the operator's custom vocabulary
# (deleted, still processing, or in another region). Distinct from
# `_CODE_SESSION_FAILED` because retrying cannot help: the fix is choosing another
# vocabulary, or none, in Settings.
_CODE_VOCABULARY_REJECTED = "stt_transcribe_vocabulary_rejected"
# AWS refused to start the stream because the configured credentials are not
# allowed to. Distinct from `_CODE_SESSION_FAILED` because every retry is refused
# the same way: the fix is the profile's credentials or permissions.
_CODE_AWS_ACCESS_DENIED = "stt_aws_access_denied"
# The error type AWS returns for an authorization refusal.
_AWS_ACCESS_DENIED_ERROR = "AccessDeniedException"
# Mixed-language detection is configured, but the installed amazon-transcribe SDK
# predates the parameters it needs. Distinct from `_CODE_SESSION_FAILED` because no
# retry can help: the fix is upgrading the voice packages, or picking one language.
_CODE_SDK_OUTDATED = "stt_transcribe_sdk_outdated"

# ── Semantic endpointing (stt.endpointing, default off) ──
# On each stable Transcribe `final`, a fast background model judges whether the
# user has finished a complete request; a COMPLETE verdict emits an `endpoint`
# frame so the frontend can auto-submit. "auto" inherits the session's governed
# default (run_bg_oneliner skips the override for auto) — a hardcoded model id
# 400s on accounts/partitions that do not serve it.
# Debounced so mid-utterance finals don't each fire a model call, and
# single-flight so at most one bg call runs at once.
# The timeout bounds the background turn's drive (model pick plus the reply), not
# just the model's answer, and a turn on the default backend does not fit in 5 s:
# a shorter budget times out every judgment, so auto-submit never fires. 12 s is
# the budget the stt polish one-liner gives the same kind of turn.
_ENDPOINT_MODEL = "auto"
_ENDPOINT_DEBOUNCE_SECS = 0.35
_ENDPOINT_TIMEOUT_SECS = 12.0
_ENDPOINT_PROMPT = (
    "You decide whether a person has FINISHED speaking a complete request or "
    "thought, from a live speech-to-text transcript that may cut off mid-word.\n"
    "Reply with EXACTLY one word and nothing else:\n"
    "COMPLETE — the utterance is a finished, actionable request or statement.\n"
    "INCOMPLETE — the speaker is mid-sentence, trailing off, or clearly about "
    "to continue.\n\nTranscript:\n{transcript}"
)


def _redacted(text: str) -> str:
    """Apply both transcript redactions, in the one order every provider uses.

    Partials go through this as well as finals: a partial flashed into the browser
    DOM is an external surface even though the next partial replaces it and
    nothing is persisted. Both redactors return ``(text, warnings)``, so the
    unpacking is what this exists to keep identical across the three branches —
    indexing the tuple instead takes the first CHARACTER.
    """
    out, _ = redact_exfiltration_urls(text)
    out, _ = redact_credentials(out)
    return out


def _drop_task_result(task: "asyncio.Task[Any]") -> None:
    """Consume an abandoned task's outcome so asyncio does not warn about it.

    For a task deliberately left running past the handler that started it: with
    nobody awaiting it, an exception it raises is reported at collection time as
    "Task exception was never retrieved".
    """
    if task.cancelled():
        return
    task.exception()


async def _send_error(ws: web.WebSocketResponse, message: str, code: str) -> None:
    """Emit one ``error`` frame, tolerating a peer that has already gone away.

    Best-effort by design, and that is what makes it safe on an early-return path:
    every such path sends this frame and then emits ``stt_stream_end``, so a raise
    from the send would skip the audit and leave an unmatched ``stt_stream_start``
    in the trail for a client that merely closed its tab.

    ``code`` is not optional. The dashboard renders ``message`` verbatim into a
    12-language UI, so a frame without one can only ever be shown in English.
    """
    voice_metrics.observe_stt_frame({"type": "error", "code": code})
    if ws.closed:
        return
    try:
        await ws.send_json({"type": "error", "message": message, "code": code})
    except Exception:
        logger.debug("STT error frame could not be delivered", exc_info=True)


def _emit_end_audit(caller: str, *, outcome: str) -> None:
    """Log ``stt_stream_end`` defensively.

    EVERY exit path emits this exactly once: a setup refusal, a provider that could
    not be constructed, a model fetch that outran its ceiling, a cap, a normal
    ``finally``. One that skips it leaves an unmatched ``stt_stream_start``, which in
    the trail is indistinguishable from a voice session still in progress; one that
    emits it twice invents a session that never happened. Never raise: a failing SEL
    call must not short-circuit the caller's ``return ws``.
    """
    voice_metrics.stt_session_end(outcome)
    try:
        sel().log_api_access(
            caller=caller,
            operation="stt_stream_end",
            outcome=outcome,
            resources="/api/ws/stt",
        )
    except Exception:
        logger.exception("Failed to emit stt_stream_end SEL audit")


async def _close_and_end_audit(ws: web.WebSocketResponse, caller: str, *, outcome: str) -> None:
    """Emit ``stt_stream_end``, then close *ws*, on an early-return path.

    Order matters, and it is audit-first on purpose.
    ``WebSocketResponse.close()`` awaits the peer's close acknowledgement under
    its own timeout (10s by default), so a client that has already gone away —
    an abrupt disconnect, a closed tab, or a test client that read the error
    frame and left — parks the handler inside ``close()``. With the audit after
    the close, ``stt_stream_end`` is withheld for as long as that takes, leaving
    a start with no end in the trail for up to the full timeout. Emitting first
    makes the audit independent of the peer, which is the property the balanced
    trail actually needs; the close still runs (and is still awaited) right
    after, so nothing leaks.

    ``_emit_end_audit`` never raises, so the close is always reached.
    """

    _emit_end_audit(caller, outcome=outcome)
    try:
        await ws.close()
    except Exception:
        # A broken transport must not turn an already-audited early return into
        # a 500 — the balanced trail is the invariant, the close is best-effort.
        logger.exception("Failed to close STT WebSocket on early return")


@contextlib.contextmanager
def _audited_setup(caller: str) -> Iterator[None]:
    """Keep the audit trail balanced when a provider session cannot be constructed.

    ``stt_stream_start`` has already emitted by the time a provider branch runs,
    and the teardown that emits the matching end does not exist until the session
    object does. So a raise while building it leaves an unmatched start, and this is
    reachable rather than theoretical: constructing the default ``local`` session is
    what first imports the recogniser package, so a broken optional dependency
    surfaces exactly here. Nothing has been created at that point, which is why the
    end audit is the whole of the cleanup.
    """
    try:
        yield
    except BaseException:
        _emit_end_audit(caller, outcome="error")
        raise


def _emit_guard_audit(caller: str, *, outcome: str) -> None:
    """Log ``stt_stream_rejected`` defensively on guard-path rejections.

    If ``sel()`` or ``log_api_access`` raises (e.g. SEL not initialized),
    the exception must not propagate — otherwise the intended
    ``HTTPForbidden``/``HTTPServiceUnavailable`` is replaced by a 500.
    """
    try:
        sel().log_api_access(
            caller=caller,
            operation="stt_stream_rejected",
            outcome=outcome,
            resources="/api/ws/stt",
        )
    except Exception:
        logger.exception("Failed to emit stt_stream_rejected SEL audit")


class _Endpointer:
    """Debounced, single-flight semantic end-of-utterance detector.

    On each Transcribe ``final`` the accumulated transcript is scheduled for a
    Haiku-class COMPLETE/INCOMPLETE judgment. A monotonic generation counter
    gives the debounce (a scheduled task aborts if a newer ``final`` arrived
    during its wait) and staleness guard (a verdict is discarded if the user
    kept speaking while it was classifying). An ``_inflight`` flag caps cost at
    one background model call at a time. A COMPLETE verdict emits
    ``{"type":"endpoint","complete":true}`` so the frontend can auto-submit.

    ``sessions`` is duck-typed (anything exposing ``get_bg_session()`` — the
    ``SessionManager``) so this stays free of a dashboard->session import cycle.
    Best-effort throughout: a failure never disrupts the live transcript
    stream. A failed classification logs at info; other failures log at debug.
    """

    def __init__(
        self,
        ws: web.WebSocketResponse,
        sessions: object,
        *,
        model: str = _ENDPOINT_MODEL,
        debounce: float = _ENDPOINT_DEBOUNCE_SECS,
        timeout: float = _ENDPOINT_TIMEOUT_SECS,
        can_submit: Callable[[], bool] | None = None,
    ) -> None:
        self._ws = ws
        self._sessions = sessions
        self._model = model
        self._debounce = debounce
        self._timeout = timeout
        self._can_submit = can_submit or (lambda: True)
        self._speech_pending = False
        self._finals: list[str] = []
        self._gen = 0
        self._inflight = False
        # Latched (gen, transcript) for the LATEST final that arrived while a
        # classification was already running — re-run once it finishes rather
        # than silently dropped (that drop stranded the terminal final so
        # auto-submit never fired).
        self._pending: "tuple[int, str] | None" = None
        self._tasks: "set[asyncio.Task]" = set()  # type: ignore[type-arg]

    def note_partial(self, text: str) -> None:
        """A live partial means the user is STILL speaking, so invalidate any
        pending/in-flight verdict — it was computed for an earlier, now-
        superseded transcript — WITHOUT scheduling a new classification (only
        stable finals are worth a model call). Advancing the generation makes
        both the debounce wait and the post-classify staleness check discard the
        stale verdict, so a COMPLETE for "deploy the service" can't auto-submit
        after the user has gone on to say "to production"."""
        if text:
            self.note_speech()

    def note_speech(self) -> None:
        """Invalidate before inference, even when no display partial is decoded."""
        self._gen += 1
        self._speech_pending = True

    def note_audio_final(self, text: str) -> None:
        """Acknowledge resolved local speech, including a retracted hypothesis.

        An empty result can resume a judgment invalidated by VAD, but only after
        all newer speech is resolved. It never revives the old model verdict.
        """
        if self._can_submit():
            if self._speech_pending and not text and self._finals:
                self._gen += 1
                self._schedule(self._gen, " ".join(self._finals).strip())
            self._speech_pending = False
        self.note_final(text)

    def note_final(self, text: str) -> None:
        """Record a stable transcript segment and schedule a debounced judgment.

        An empty final is ignored ENTIRELY (before touching ``_gen``): it adds
        nothing to classify, and bumping the generation would invalidate a good
        pending verdict while scheduling no successor — stranding auto-submit."""
        if not text:
            return
        self._finals.append(text)
        self._gen += 1
        gen = self._gen
        transcript = " ".join(self._finals).strip()
        if not transcript:
            return
        self._schedule(gen, transcript)

    def _schedule(self, gen: int, transcript: str) -> None:
        task = asyncio.create_task(self._classify(gen, transcript))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _classify(self, gen: int, transcript: str) -> None:
        try:
            await asyncio.sleep(self._debounce)
        except asyncio.CancelledError:
            return
        if gen != self._gen or not self._can_submit():
            return  # a newer partial/final superseded this one (debounce coalesce)
        if self._inflight:
            # Another classification is in flight. Latch this (the current) gen
            # so it re-runs after that one completes instead of being dropped —
            # otherwise the last final of a continuous utterance is lost and
            # auto-submit never fires.
            self._pending = (gen, transcript)
            return
        self._inflight = True
        verdict = ""
        try:
            verdict = await run_bg_oneliner(
                self._sessions,
                _ENDPOINT_PROMPT.format(transcript=transcript),
                model=self._model,
                sel_source="stt_endpointing",
                timeout=self._timeout,
                # The person is mid-dictation; the verdict drives auto-submit.
                start_priority=StartPriority.FOREGROUND,
            )
        except Exception as exc:
            # INFO, not DEBUG: a judgment that always fails silently disables
            # auto-submit, and nothing else tells the operator why.
            logger.info("stt endpointing classification failed: %s", type(exc).__name__)
            logger.debug("stt endpointing classification failure detail", exc_info=True)
        finally:
            self._inflight = False
        # Re-run a superseded final that collided with this in-flight call, if it
        # is still the current generation and the socket is open.
        pending = self._pending
        self._pending = None
        if pending is not None and pending[0] == self._gen and not self._ws.closed:
            self._schedule(pending[0], pending[1])
        if gen != self._gen or not self._can_submit():
            return  # user kept speaking while classifying — verdict is stale
        if verdict.strip().upper().startswith("COMPLETE") and not self._ws.closed:
            try:
                await self._ws.send_json({"type": "endpoint", "complete": True})
            except Exception:
                logger.debug("stt endpoint frame send failed", exc_info=True)

    async def aclose(self) -> None:
        """Cancel any in-flight judgment tasks on stream teardown.

        ``gather(return_exceptions=True)`` collects each task's own
        ``CancelledError``/exception WITHOUT re-raising, so a cancellation of the
        enclosing ``api_ws_stt`` task (e.g. gateway shutdown) awaiting here is
        NOT swallowed — it propagates as it should."""
        tasks = list(self._tasks)
        if not tasks:
            return
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _make_handler(ws: web.WebSocketResponse, endpointer: "_Endpointer | None" = None):  # type: ignore[no-untyped-def]
    """Build a TranscriptResultStreamHandler that forwards events to ``ws``.

    Both partials and finals pass through :func:`_redacted` before they leave the
    process — a partial flashed in the browser counts as an external surface even
    though it is replaced by the next partial and never persisted.
    """
    from amazon_transcribe.handlers import TranscriptResultStreamHandler
    from amazon_transcribe.model import TranscriptEvent

    class Handler(TranscriptResultStreamHandler):
        async def handle_transcript_event(self, event: TranscriptEvent) -> None:
            if ws.closed:
                return
            for result in event.transcript.results:
                if not result.alternatives:
                    continue
                redacted = _redacted(result.alternatives[0].transcript)
                try:
                    if result.is_partial:
                        # Invalidate any pending end-of-utterance verdict BEFORE
                        # the awaited send: a live partial means the user is
                        # still speaking, and doing it after `await send_json`
                        # leaves a window where that await yields and a stale
                        # COMPLETE emits, auto-submitting a truncated request.
                        if endpointer is not None:
                            endpointer.note_partial(redacted)
                        voice_metrics.observe_stt_frame({"type": "partial", "text": redacted})
                        await ws.send_json({"type": "partial", "text": redacted})
                    else:
                        # Feed the stable segment to the endpointer BEFORE the
                        # awaited send (same yield-window reason as above). Uses
                        # the SAME redacted text sent to the client, so the model
                        # never sees an unredacted credential the wire didn't.
                        if endpointer is not None:
                            endpointer.note_final(redacted)
                        voice_metrics.observe_stt_frame({"type": "final", "text": redacted})
                        await ws.send_json({"type": "final", "text": redacted})
                except Exception:
                    # Client disconnected mid-send. Stop processing rather
                    # than flooding the log with per-event tracebacks.
                    return

    return Handler


def _build_endpointer(
    ws: web.WebSocketResponse,
    cfg: "KiroCrewConfig",
    request: web.Request,
    *,
    can_submit: Callable[[], bool] | None = None,
) -> "_Endpointer | None":
    """The semantic end-of-utterance judge, or None when it is not available.

    Gated on ``stt.endpointing`` plus a reachable ``SessionManager`` (the judge is
    a background model call). ``None`` means no ``endpoint`` frame is ever emitted,
    which is the default: that frame means "the request looks complete, you may
    auto-submit", so it is a separate decision from a recogniser deciding an
    utterance is over.
    """
    if not cfg.stt.endpointing:
        return None
    state = request.app.get("state")
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return None
    return _Endpointer(ws, sessions, can_submit=can_submit)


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
                    endpointer.note_audio_final(text)
            if not text:
                # An empty final retracts the live hypothesis (for example after
                # hallucination filtering). Silence here would leave that partial
                # available for the browser's disconnect-recovery fallback.
                if event.kind == stt.KIND_FINAL:
                    if not await _send({"type": stt.KIND_FINAL, "text": ""}):
                        return False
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
        nonlocal capture_vad, received_samples, latest_speech_audio_end
        if capture_vad is None or endpointer is None:
            return
        pcm = pcm_from_int16(raw)
        while pcm.size:
            had_speech = capture_vad.speech_frames_seen
            update = capture_vad.push(pcm)
            consumed = pcm.size - update.pending.size if update.ended else pcm.size
            received_samples += consumed
            if capture_vad.speech_frames_seen:
                latest_speech_audio_end = received_samples
                if not had_speech:
                    endpointer.note_speech()
            if not update.ended:
                break
            capture_vad = AudioEndpointer(silence_ms=cfg.stt.silence_ms)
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


def _apple_start_failure_code(cfg: "KiroCrewConfig") -> str:
    """Machine-readable reason for an apple session that would not start.

    ``StreamingSession.start`` answers in prose, and the two conditions worth
    telling apart are exactly the ones the availability probe already names: a host
    that cannot run SpeechAnalyzer at all, versus one that could once the Swift
    toolchain is installed (the second has a one-line fix, and the dashboard
    already carries localised text for both). Re-asking the probe rather than
    parsing the prose keeps that mapping in one place, and is cheap by that
    function's own contract: platform reads and two stats, no subprocess.

    A capable host that still failed to start is a session failure, not an
    availability one, so it falls back to the generic code.
    """
    return availability_detail(cfg.stt).code or _CODE_SESSION_FAILED


def _transcribe_start_failure(exc: Exception) -> tuple[str, str]:
    """The ``(message, code)`` for a Transcribe stream that would not start.

    Only AWS's authorization refusal gets its own code. AWS authorizes the call
    when the stream opens, and the consent gate's ``sts:GetCallerIdentity`` probe
    needs no permission, so credentials that may not stream pass every earlier
    check and are refused again on every retry. An authentication failure is not
    that case: an expired or invalid token fails the probe on the next attempt with
    AWS's own reason, and one IAM has not propagated yet is accepted seconds later,
    so "record again" stays the right advice for it.

    The message stays fixed text because AWS's own carries the caller's ARN.
    """
    if isinstance(exc, _TranscribeUnknownService) and exc.error_code == _AWS_ACCESS_DENIED_ERROR:
        return "AWS denied access to transcribe:StartStreamTranscription", _CODE_AWS_ACCESS_DENIED
    return "failed to start transcription", _CODE_SESSION_FAILED


async def _run_apple_session(
    ws: web.WebSocketResponse,
    cfg: "KiroCrewConfig",
    request: web.Request,
    caller: str,
) -> None:
    """Drive a live on-device dictation session over an already-prepared WebSocket.

    Emits exactly the same event shapes as the AWS path — ``ready`` / ``partial`` /
    ``final`` — so the frontend needs no branch. Redaction is applied to partials as
    well as finals: a partial is flashed into the browser DOM, which makes it an
    external surface even though the next partial replaces it.

    No billing deadline here (nothing is metered) but the duration cap still applies:
    an abandoned session holds a helper process and a recognition session open.
    """
    with _audited_setup(caller):
        from kiro_crew import apple_speech

        endpointer = _build_endpointer(ws, cfg, request)
        session = apple_speech.StreamingSession(
            locale=cfg.stt.effective_language_code,
            sample_rate=STREAM_SAMPLE_RATE_HZ,
        )
    await _drive_helper_session(
        ws,
        caller,
        session,
        endpointer,
        start_failure_code=lambda: _apple_start_failure_code(cfg),
        label="apple",
    )


async def _drive_helper_session(
    ws: web.WebSocketResponse,
    caller: str,
    session: Any,
    endpointer: "_Endpointer | None",
    *,
    start_failure_code: Callable[[], str],
    label: str,
    capped: bool = True,
    relayed_codes: frozenset[str] | None = None,
) -> None:
    """Run one started-on-demand helper session to its end; see :func:`_run_apple_session`.

    *session* has the ``SttStreamSession`` shape. *label* names it in the log.
    *capped* False is a provider whose backend owns the session limit
    (``speech_providers.owns_session_limit``): core then arms no deadline and
    advertises no ``max_duration_ms``, and the session ends when the backend
    ends it.
    *relayed_codes* are the ``error`` event codes sent to the client as they
    are, read from ``RELAYED_SESSION_ERROR_CODES`` at call time when omitted;
    any other code, or none, is sent as ``stt_session_failed``.
    """
    try:
        problem = await session.start()
    except BaseException:
        # A cancelled start() has no owner on this side yet: the teardown
        # `finally` below only exists once start() has returned. close() is
        # idempotent, so running it on top of start()'s own cancellation
        # cleanup is safe, and the endpointer holds no tasks this early so
        # its aclose() is a free symmetry with the failure branch below. The
        # end audit keeps the trail balanced — the stt_stream_start already
        # emitted would otherwise have no matching end, since the raise
        # bypasses every later emitter.
        await session.close()
        if endpointer is not None:
            await endpointer.aclose()
        _emit_end_audit(caller, outcome="error")
        raise
    if problem:
        # Logged as well as sent: the audit trail records only `outcome=error`, and
        # an operator reading gateway.log for a silent microphone needs the reason.
        logger.warning("%s streaming session did not start: %s", label, problem)
        await _send_error(ws, problem, start_failure_code())
        await _close_and_end_audit(ws, caller, outcome="error")
        if endpointer is not None:
            await endpointer.aclose()
        return

    async def relay() -> None:
        """Forward helper events to the client until the helper's stream ends."""
        async for event in session.events():
            kind = event.get("type")
            if kind == "error":
                # A fatal helper error must NOT be swallowed: the helper stops
                # producing after one, so dropping it leaves the client watching a
                # live socket that will never transcribe again, with no signal and
                # no way to tell that from a quiet microphone.
                #
                # Claim the cause BEFORE any awaiting work — the same discipline as
                # the deadline task below — so the `finally` audits this as `error`
                # instead of a clean stop, and so a deadline firing concurrently
                # cannot overwrite the true first cause. Closing is what ends the
                # read loop; the close in `_close_and_end_audit` is idempotent, so
                # the single audit still comes from the one owner, the `finally`.
                msg_text = str(event.get("message", "speech helper failed"))
                code = event.get("code")
                allowed = RELAYED_SESSION_ERROR_CODES if relayed_codes is None else relayed_codes
                relayed = code if code in allowed else _CODE_SESSION_FAILED
                # A provider that owns its session limit ends the session at it:
                # that is the cap reached, audited the way core's own cap is.
                _claim_fatal("timeout" if relayed == _CODE_MAX_DURATION else "error")
                if not ws.closed:
                    await _send_error(ws, msg_text, relayed)
                    try:
                        await ws.close()
                    except Exception:
                        # A close on a broken transport can raise; the session is over either way.
                        pass
                return
            if kind not in ("partial", "final"):
                continue
            redacted = _redacted(str(event.get("text", "")))
            # Strip edge whitespace: Apple's finals carry a leading space (" Then
            # tell me..."), and the frontend re-joins accumulated finals with a
            # space of its own, so passing it through yields double spaces.
            redacted = redacted.strip()
            if not redacted:
                continue
            if endpointer is not None:
                # Note BEFORE the awaited send, matching the AWS handler: a live
                # partial means the user is still speaking, and doing this after
                # `await send_json` would let a slow send delay invalidation.
                if kind == "partial":
                    endpointer.note_partial(redacted)
                else:
                    endpointer.note_final(redacted)
            voice_metrics.observe_stt_frame({"type": kind, "text": redacted})
            try:
                await ws.send_json({"type": kind, "text": redacted})
            except Exception:
                return

    relay_task = asyncio.create_task(relay())

    # Enforce the duration cap with a dedicated task, NOT an in-loop check. The
    # AWS path below documents the same reason: `async for msg in ws` only yields
    # on client data, and aiohttp answers heartbeat ping/pong internally — so a
    # client that stops sending audio while the socket stays alive (a throttled
    # background tab, a muted input, a client bug) would never evaluate a
    # message-driven deadline. It would hold the StreamTranscribe helper, an OS
    # speech-recognition session, and one of `_MAX_CONCURRENT_SESSIONS` slots
    # indefinitely; three such sockets make dictation 503 until a gateway restart.
    # The FIRST fatal cause wins. Both teardown paths (the duration cap, which
    # stops the reader between frames, and a fatal helper error, which closes the
    # socket) end the read loop — so without a single claim the second one to run would relabel
    # the first one's outcome in the audit trail. Claimed before any awaiting work,
    # so it cannot be missed; `None` means the session ended normally.
    fatal_outcome: str | None = None

    def _claim_fatal(kind: str) -> None:
        nonlocal fatal_outcome
        if fatal_outcome is None:
            fatal_outcome = kind

    read_task: asyncio.Task[None] | None = None
    cap_fired = asyncio.Event()
    # Set right before the cap's grace cancels the reader, so the owner swallows
    # exactly that cancellation and no other.
    reader_cancelled_by_cap = False

    async def _enforce_deadline() -> None:
        nonlocal reader_cancelled_by_cap
        if not capped:
            return
        await asyncio.sleep(_MAX_STREAM_DURATION_SECS)
        # Only the first claimant acts: otherwise the cap and a concurrent helper
        # error each emit a frame in the window before the other's close lands, and
        # the client sees two contradictory errors for one failure. A reader that
        # already returned means a client `stop` owns the teardown.
        if fatal_outcome is not None or (read_task is not None and read_task.done()):
            return
        _claim_fatal("timeout")
        # A server-initiated stop: end the read loop between frames and let the
        # teardown finish the helper and relay its trailing final to the OPEN
        # socket, then send the cap's frame and close. Closing here left that
        # final with no recipient.
        cap_fired.set()
        # The reader stops at its next receive. One stuck INSIDE a feed — a
        # helper that stopped reading its stdin — would hold the session, and
        # its slot, until a gateway restart, so it gets a bounded grace to
        # finish the frame in flight and is then cancelled after all.
        if read_task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(read_task), timeout=_CAP_READER_GRACE_SECS)
            except asyncio.TimeoutError:
                reader_cancelled_by_cap = True
                read_task.cancel()
            except Exception:
                pass  # the owner awaits the reader and reports its failure

    async def _read_audio() -> None:
        async for msg in _receive_until(ws, cap_fired):
            if msg.type == WSMsgType.BINARY:
                if not await session.feed(msg.data):
                    # The helper died mid-dictation. Returning alone would audit this
                    # as a clean stop and leave the client believing it is still
                    # recording, with everything it says from here silently dropped —
                    # the same failure mode as swallowing an `error` event, reached
                    # through the write side instead of the read side.
                    logger.warning("%s streaming helper stopped accepting audio", label)
                    _claim_fatal("error")
                    await _send_error(ws, "speech helper stopped", _CODE_SESSION_FAILED)
                    return
            elif msg.type == WSMsgType.TEXT:
                if len(msg.data) > _MAX_TEXT_FRAME_BYTES:
                    logger.warning(
                        "Oversized text frame (%d bytes) on /api/ws/stt — closing",
                        len(msg.data),
                    )
                    return
                try:
                    ctrl = json.loads(msg.data)
                except ValueError:
                    continue
                if isinstance(ctrl, dict) and ctrl.get("type") == "stop":
                    return
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                return

    deadline_task = asyncio.create_task(_enforce_deadline())
    outcome = "ok"
    try:
        # No figure when the backend owns the limit: core does not know it, and
        # advertising core's cap would tell a rotating client to cut a session the
        # backend would have kept.
        await ws.send_json(
            {"type": "ready", "max_duration_ms": _max_duration_ms()}
            if capped
            else {"type": "ready"}
        )
        read_task = asyncio.create_task(_read_audio())
        try:
            await read_task
        except asyncio.CancelledError:
            # Only the cap's reader grace is swallowed; an outer cancellation
            # (client gone, server shutdown) must still unwind.
            if not reader_cancelled_by_cap:
                raise
    except Exception:
        logger.exception("%s streaming STT session failed", label)
        outcome = "error"
    finally:
        # An EXPLICIT claim, not `deadline_task.done()`. Inferring from task state
        # is racy here: the cap ends the read loop between frames, and this
        # `finally` runs while the deadline task may still be unwinding, so its
        # `done()` can read False — the teardown would be audited as a clean stop.
        # The claim is made before any awaiting work, so it cannot be missed.
        timed_out = fatal_outcome == "timeout"
        # Cancel first among the cleanup steps: it is the one thing that can still
        # touch the socket, and leaving it live past cleanup would close a socket
        # the next request may already own.
        deadline_task.cancel()
        if timed_out and capped:
            logger.info(
                "%s streaming STT session hit the %ds cap", label, _MAX_STREAM_DURATION_SECS
            )
        elif timed_out:
            # Core armed no cap: the provider ended the session at its own limit.
            logger.info("%s streaming STT session reached the provider's session limit", label)
        # Closing stdin is the helper's cue to finalize, so the trailing finals
        # arrive AFTER this — hence finish() before waiting on the relay.
        try:
            await session.finish()
        except Exception:
            logger.warning("%s streaming helper did not finish cleanly", label, exc_info=True)
        try:
            await asyncio.wait_for(asyncio.shield(relay_task), timeout=3)
        except (asyncio.TimeoutError, Exception):
            relay_task.cancel()
        # The cap's own frame goes out AFTER the trailing final the relay just
        # delivered, and before the close in `_close_and_end_audit`.
        if timed_out and not ws.closed:
            await _send_error(ws, "max stream duration exceeded", _CODE_MAX_DURATION)
        await session.close()
        if endpointer is not None:
            await endpointer.aclose()
        # A claimed fatal cause outranks the local `outcome`: the read loop can exit
        # cleanly (the cap ended it, or the relay closed the socket under it) and
        # would otherwise be recorded as "ok" for a session that in fact died.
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


async def api_ws_stt(request: web.Request) -> web.StreamResponse:
    """GET /api/ws/stt — streaming speech-to-text.

    Client sends binary PCM frames and text control messages
    (``{"type":"stop"}``). Server emits JSON events
    ``{"type":"ready"|"partial"|"final"|"endpoint"|"error"|"status", ...}``.
    ``status`` reports the ``local`` provider's one-time model download and is the
    one frame a client may not see at all on the other two providers.
    """
    if not check_origin(request, require=True):
        voice_metrics.record_stt_unavailable("forbidden_origin")
        _emit_guard_audit(request.remote or "unknown", outcome="forbidden")
        # That record is the specific one; claim the request so the deny-audit
        # boundary does not add a second, generic entry for the same refusal.
        mark_audit_claimed(request)
        raise web.HTTPForbidden(text="WebSocket origin not allowed")

    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    # Dictation runs the owner's recogniser, and on Transcribe it bills the owner's
    # AWS profile, so it serves the owner and teammates as the batch routes do.
    owner_denied = await require_owner_for_dashboard_caller(request, "stt.stream")
    if owner_denied is not None:
        return owner_denied

    cfg = KiroCrewConfig.load()
    if (
        not cfg.stt.enabled
        or cfg.stt.provider not in streaming_providers()
        or not cfg.stt.streaming
    ):
        # Complete the WebSocket upgrade so the client receives a typed error frame
        # rather than a bare 503 it can only report as a generic 'connection' error.
        # The guard audit records the refusal; no stt_stream_start is emitted, so
        # no stt_stream_end is needed.
        voice_metrics.record_stt_unavailable(voice_metrics.guard_reason(cfg.stt))
        _emit_guard_audit(request.remote or "unknown", outcome="unavailable")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await _send_error(ws, "streaming STT is not enabled", _CODE_STREAMING_DISABLED)
        await ws.close()
        return ws

    global _active_sessions
    if _active_sessions >= _MAX_CONCURRENT_SESSIONS:
        voice_metrics.record_stt_unavailable("busy")
        _emit_guard_audit(request.remote or "unknown", outcome="unavailable")
        raise web.HTTPServiceUnavailable(text="too many concurrent STT sessions")
    _active_sessions += 1
    try:
        # A loop stall must not end dictation whose client answered the PING in time.
        ws = LagTolerantWebSocketResponse(heartbeat=30, max_msg_size=_MAX_WS_MSG_SIZE)
        await ws.prepare(request)

        caller = request.remote or "dashboard"
        try:
            sel().log_api_access(
                caller=caller,
                operation="stt_stream_start",
                outcome="ok",
                resources="/api/ws/stt",
            )
            # After the start audit: the end audit counts `ended`, so they pair.
            voice_metrics.stt_session_begin(cfg.stt.provider)
        except Exception:
            # Mirror the ImportError / client-construction paths: if the
            # mandatory start audit fails, close the already-prepare()d WS
            # and emit the matching end audit so the trail stays balanced.
            logger.exception("Failed to emit stt_stream_start SEL audit")
            await _send_error(ws, "audit subsystem unavailable", _CODE_SESSION_FAILED)
            await _close_and_end_audit(ws, caller, outcome="error")
            return ws

        if cfg.stt.provider == PROVIDER_LOCAL:
            # The default. Same client protocol (binary PCM in, partial/final JSON
            # out) as the other two, so the frontend cannot tell them apart, and
            # kept as its own function for the same reason the apple branch is: the
            # Transcribe setup below is entirely AWS-specific.
            await _run_local_session(ws, cfg, request, caller)
            return ws

        if cfg.stt.provider == "apple":
            # On-device path: same client protocol (binary PCM in, partial/final JSON
            # out) and the same endpointer, so the frontend cannot tell them apart.
            # Kept as its own function rather than threaded through the Transcribe
            # setup below, which is entirely AWS-specific (credentials, region,
            # billing deadline).
            await _run_apple_session(ws, cfg, request, caller)
            return ws

        if cfg.stt.provider == "codex":
            await run_codex_session(ws, cfg, request, caller)
            return ws

        if cfg.stt.provider not in _STREAMING_PROVIDERS:
            # An edition provider that declared ``streaming`` (the gate above
            # admits no other non-built-in). Same client protocol and the same
            # helper-session loop as ``apple``.
            await _run_registered_session(ws, cfg, request, caller)
            return ws

        if TranscribeStreamingClient is None:
            # amazon-transcribe not installed at gateway startup. Module-top
            # import fell back to None so the gateway could boot; surface a
            # friendly error here and keep the audit trail balanced. The code is
            # the one the settings panel already renders for a missing extra, so
            # the socket and the panel agree on what is wrong.
            await _send_error(ws, "amazon-transcribe not installed", stt.CODE_EXTRA_MISSING)
            await _close_and_end_audit(ws, caller, outcome="error")
            return ws

        # Streaming Transcribe bills per second of audio, so the socket does not
        # start without a recorded operator consent for this exact
        # profile+region. Refused before the client is constructed and before
        # any audio is read, and reported over the same error channel as the
        # other setup failures so the audit trail stays balanced.
        granted, reason = await aws_consent.authorize(
            aws_consent.SERVICE_TRANSCRIBE,
            profile=cfg.stt.transcribe_profile,
            region=cfg.stt.transcribe_region,
        )
        if not granted:
            logger.warning("AWS request refused: %s", reason)
            await _send_error(ws, reason, _CODE_CONSENT_REQUIRED)
            await _close_and_end_audit(ws, caller, outcome="refused")
            return ws

        try:
            profile = cfg.stt.transcribe_profile or None
            # Off the loop, as the batch path does: its Session is the first boto3 use (~200 ms).
            resolver = (
                await asyncio.to_thread(_ProfileCredentialResolver, profile) if profile else None
            )
            client = TranscribeStreamingClient(
                region=cfg.stt.transcribe_region,
                credential_resolver=resolver,
            )
            from kiro_crew.transcribe import _use_configured_proxy

            await _use_configured_proxy(client, cfg.stt.transcribe_region)
        except Exception:
            # Invalid profile, bad region, or constructor error. Without
            # this guard the already-prepare()d WS never closes and no
            # stt_stream_end audit emits — audit trail then shows an
            # unmatched stt_stream_start. Mirrors the start_stream path.
            logger.exception("Failed to create Transcribe client")
            await _send_error(ws, "failed to create transcription client", _CODE_SESSION_FAILED)
            await _close_and_end_audit(ws, caller, outcome="error")
            return ws

        vocabulary = cfg.stt.transcribe_vocabulary
        if cfg.stt.transcribe_language_identification and not _client_identifies_languages(client):
            # Mixed-language detection is configured but the installed SDK predates
            # it. Refused before any audio is read, with the command that upgrades
            # it in the log: the extra's pin installs a version that has it.
            logger.warning(
                "Mixed-language detection needs amazon-transcribe 0.6.3 or newer; %s",
                install_hint("voice-aws"),
            )
            await _send_error(
                ws, "amazon-transcribe is too old for mixed-language detection", _CODE_SDK_OUTDATED
            )
            await _close_and_end_audit(ws, caller, outcome="error")
            return ws
        stream = None
        try:
            stream = await client.start_stream_transcription(
                # One language, or the candidates Amazon Transcribe identifies
                # between, with the custom vocabulary in the matching parameter.
                **_transcribe_language_kwargs(cfg.stt),
                media_sample_rate_hz=STREAM_SAMPLE_RATE_HZ,
                media_encoding="pcm",
                # Stabilization=high tells Transcribe to commit each word
                # sooner, at the cost of slightly more downstream corrections.
                # For interactive dictation this trades accuracy on the last
                # 1-2 words for noticeably faster per-word rendering — the
                # right tradeoff for the dashboard input box.
                enable_partial_results_stabilization=True,
                partial_results_stability="high",
            )
        except Exception as exc:
            if _vocabulary_rejected(exc, vocabulary):
                logger.warning(
                    "Amazon Transcribe refused custom vocabulary %r: %s",
                    vocabulary,
                    getattr(exc, "message", ""),
                )
                await _send_error(
                    ws, "custom vocabulary rejected by Amazon Transcribe", _CODE_VOCABULARY_REJECTED
                )
            else:
                logger.exception("Failed to start Transcribe stream")
                message, code = _transcribe_start_failure(exc)
                await _send_error(ws, message, code)
            await _close_and_end_audit(ws, caller, outcome="error")
            return ws

        # An EXPLICIT claim, the same discipline as the other two branches, and NOT
        # a task's `done()`. Inferring from task state is racy here: the cap ends the
        # read loop between frames and the result-stream watcher by closing the
        # socket, and either may still be unwinding when the `finally` runs, so its
        # `done()` can read False. A capped session would then be audited as a clean
        # stop, which on the one metered provider is the distinction an operator
        # most needs. Claimed before any awaiting work, so it cannot be missed, and
        # only the first claimant acts.
        fatal_outcome: str | None = None

        # Enforce the bill-cap with a dedicated task, not an in-loop check.
        # `async for msg in ws` only yields on client data; aiohttp handles
        # heartbeat ping/pong internally, so an idle-but-alive client would
        # never trip a message-driven deadline.
        cap_fired = asyncio.Event()
        # Set right before the cap's grace cancels the reader, so the owner
        # swallows exactly that cancellation and no other.
        reader_cancelled_by_cap = False

        async def _enforce_deadline() -> None:
            nonlocal fatal_outcome, reader_cancelled_by_cap
            await asyncio.sleep(_MAX_STREAM_DURATION_SECS)
            # A reader that already returned means a client `stop` owns the
            # teardown: a clean stop must not be re-labelled as the cap.
            if (
                fatal_outcome is not None
                or ws.closed
                or (read_task is not None and read_task.done())
            ):
                return
            fatal_outcome = "timeout"
            # A server-initiated stop: end the read loop between frames so the
            # teardown ends the input stream and drains the trailing final to the
            # OPEN socket, then sends the cap's frame and closes. Closing here
            # billed that final and threw it away.
            cap_fired.set()
            # The reader stops at its next receive. One stuck INSIDE a send — a
            # credential lookup or an event-stream write that never returns —
            # would hold the session, its slot and the billing, so it gets a
            # bounded grace to finish the event in flight and is then cancelled.
            if read_task is not None:
                try:
                    await asyncio.wait_for(
                        asyncio.shield(read_task), timeout=_CAP_READER_GRACE_SECS
                    )
                except asyncio.TimeoutError:
                    reader_cancelled_by_cap = True
                    read_task.cancel()
                except Exception:
                    pass  # the owner awaits the reader and reports its failure

        async def _read_audio() -> None:
            async for msg in _receive_until(ws, cap_fired):
                if msg.type == WSMsgType.BINARY:
                    try:
                        await stream.input_stream.send_audio_event(audio_chunk=msg.data)
                    except Exception:
                        logger.exception("Transcribe send_audio_event failed")
                        return
                elif msg.type == WSMsgType.TEXT:
                    if len(msg.data) > _MAX_TEXT_FRAME_BYTES:
                        logger.warning(
                            "Oversized text frame (%d bytes) on /api/ws/stt — closing",
                            len(msg.data),
                        )
                        return
                    try:
                        ctrl = json.loads(msg.data)
                    except ValueError:
                        continue  # ignore non-JSON text frames
                    if isinstance(ctrl, dict) and ctrl.get("type") == "stop":
                        return
                    # Unknown control frames are ignored (forward-compat).
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                    return

        # Transcribe ends the result stream on its own when it refuses an audio
        # event (a signature mismatch, 15 s without audio). The read loop would keep
        # forwarding audio to it with the client still showing it is listening, so
        # the session ends here. An exception's cause is logged by the drain below.
        async def _watch_results(task: "asyncio.Task[Any]") -> None:
            nonlocal fatal_outcome
            try:
                await asyncio.shield(task)
            except Exception:
                pass
            if fatal_outcome is not None or ws.closed:
                return
            fatal_outcome = "error"
            logger.warning("Amazon Transcribe ended the stream before the client stopped")
            await _send_error(ws, "transcription stream ended", _CODE_SESSION_FAILED)
            # Closing ends the read loop. Tolerated for the same reason `_send_error`
            # tolerates a failed send: ws.close() can raise on a broken transport,
            # and an unhandled exception here would surface as "Task exception was
            # never retrieved".
            try:
                await ws.close()
            except Exception:
                pass

        # Wrap `send_json(ready)` + task creation in the cleanup `try`.
        # If any of these lines raises (most plausibly a client disconnect
        # during Transcribe cold-start), the finally must still run
        # `end_stream()` to release the Transcribe session — otherwise it
        # silently bills and counts against the concurrent-stream quota.
        handler_task = None
        deadline_task = None
        watch_task = None
        read_task: asyncio.Task[None] | None = None
        # Build the endpointer once, before the try, so it is always bound in the
        # finally (a raise before assignment would otherwise NameError there).
        endpointer = _build_endpointer(ws, cfg, request)
        try:
            await ws.send_json({"type": "ready", "max_duration_ms": _max_duration_ms()})

            handler = _make_handler(ws, endpointer)(stream.output_stream)
            handler_task = asyncio.create_task(handler.handle_events())
            deadline_task = asyncio.create_task(_enforce_deadline())
            watch_task = asyncio.create_task(_watch_results(handler_task))

            read_task = asyncio.create_task(_read_audio())
            try:
                await read_task
            except asyncio.CancelledError:
                # Only the cap's reader grace is swallowed; an outer cancellation
                # (client gone, server shutdown) must still unwind.
                if not reader_cancelled_by_cap:
                    raise
        finally:
            # Cancel first among the cleanup steps: they are the only things that can
            # still touch the socket, and leaving them live past cleanup would close a
            # socket the next request may already own. The watcher also goes before
            # `end_stream()`, whose normal completion of the result stream is not an
            # early end. Whether either FIRED is `fatal_outcome`, claimed by the task.
            if deadline_task is not None:
                deadline_task.cancel()
            if watch_task is not None:
                watch_task.cancel()
            try:
                await stream.input_stream.end_stream()
            except Exception:
                # Log at WARNING — a leaked Transcribe session counts against
                # the account concurrent-stream limit and silently bills.
                logger.warning("Failed to end Transcribe stream cleanly", exc_info=True)
            if handler_task is not None:
                # 3s is generous for Transcribe's trailing finals after
                # end_stream() — the library normally flushes within
                # ~150ms. A longer wait trades user-visible UI lag for
                # tail-event completeness; given lastPartial-fallback on
                # the frontend, we err on the side of snappy close.
                try:
                    await asyncio.wait_for(asyncio.shield(handler_task), timeout=3)
                except asyncio.TimeoutError:
                    handler_task.cancel()
                    # Swallow the post-cancel InvalidStateError the
                    # amazon-transcribe awscrt pump raises when its
                    # response Future is cancelled mid-write. The session
                    # is already closing; surfacing it adds noise.
                    try:
                        await handler_task
                    except (asyncio.CancelledError, Exception):
                        pass
                except Exception:
                    # Surface mid-stream Transcribe errors (connection drop, credential
                    # expiry) so operators can see why transcription stopped instead of
                    # silently cancelling the task.
                    logger.exception("Transcribe handler task failed")
            # Cancel pending endpointing judgments AFTER the handler drain: a
            # trailing Transcribe final delivered during the drain calls
            # note_final(), which can schedule a fresh task — cancelling before
            # the drain would let that task escape teardown (leak a background
            # session / try to send on a closing ws). The handler task is
            # done/cancelled by here, so no further note_final can fire.
            if endpointer is not None:
                await endpointer.aclose()
            # The cap's own frame goes out AFTER the trailing final the handler
            # drain just delivered, and before the audit and the close.
            if fatal_outcome == "timeout" and not ws.closed:
                await _send_error(ws, "max stream duration exceeded", _CODE_MAX_DURATION)
            # Audit BEFORE the close, for the reason documented on
            # _close_and_end_audit: ws.close() awaits the peer's close ack under
            # its own timeout, so a client that already went away would otherwise
            # hold stt_stream_end back for up to that long. The close is still
            # awaited right after, and still tolerates a broken transport.
            _emit_end_audit(caller, outcome=fatal_outcome or "ok")
            if not ws.closed:
                try:
                    await ws.close()
                except Exception:
                    logger.exception("Failed to close STT WebSocket during cleanup")

        return ws
    finally:
        _active_sessions -= 1
