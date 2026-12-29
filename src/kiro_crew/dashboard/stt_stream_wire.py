"""What every provider's ``/api/ws/stt`` session shares.

The frame, text and duration limits, the coded ``error`` frames, transcript
redaction, and the start, end and guard audit records. Served through
:mod:`kiro_crew.dashboard.stt_stream`, which stays the import path.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, AsyncIterator, Iterator

from aiohttp import WSMessage, web

from kiro_crew.metrics import voice as voice_metrics
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel
from kiro_crew.stt.openai_compat import PROVIDER as STT_PROVIDER_OPENAI

logger = logging.getLogger("kiro_crew.dashboard.stt_stream")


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
_STREAMING_PROVIDERS = (PROVIDER_LOCAL, "apple", "transcribe", "codex", STT_PROVIDER_OPENAI)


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
#: After the cap, how long a reader may stay inside the frame it is forwarding
#: before it is cancelled after all: a helper that stopped reading its stdin
#: would otherwise hold the session, and its slot, until a gateway restart.
_CAP_READER_GRACE_SECS = 5.0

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


async def _send_error(
    ws: web.WebSocketResponse, message: str, code: str, *, account: str = ""
) -> None:
    """Emit one ``error`` frame, tolerating a peer that has already gone away.

    Best-effort by design, and that is what makes it safe on an early-return path:
    every such path sends this frame and then emits ``stt_stream_end``, so a raise
    from the send would skip the audit and leave an unmatched ``stt_stream_start``
    in the trail for a client that merely closed its tab.

    ``code`` is not optional. The dashboard renders ``message`` verbatim into a
    12-language UI, so a frame without one can only ever be shown in English.
    ``account`` names what the person can sign in to when that is the way out; the
    dashboard says so in its own language.
    """
    voice_metrics.observe_stt_frame({"type": "error", "code": code})
    if ws.closed:
        return
    try:
        extra = {"account": account} if account else {}
        await ws.send_json({"type": "error", "message": message, "code": code, **extra})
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
