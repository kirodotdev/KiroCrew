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
import importlib as _importlib
import json
import logging
import sys as _sys
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from aiohttp import WSMsgType, web

from kiro_crew import _facade_mirror, aws_consent, stt
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.origin import check_origin, mark_audit_claimed
from kiro_crew.dashboard.stt_adapted_stream import (
    _run_registered_session,
    run_codex_session,
    run_openai_compatible_session,
)
from kiro_crew.dashboard.stt_stream_endpointer import SpeechEndpointer, _build_endpointer
from kiro_crew.dashboard.stt_stream_local import _run_local_session
from kiro_crew.dashboard.stt_stream_transcribe_args import (
    _client_identifies_languages,
    _transcribe_language_kwargs,
    _vocabulary_rejected,
)
from kiro_crew.dashboard.stt_stream_wire import (
    _AWS_ACCESS_DENIED_ERROR,
    _CAP_READER_GRACE_SECS,
    _CODE_AWS_ACCESS_DENIED,
    _CODE_CONSENT_REQUIRED,
    _CODE_MAX_DURATION,
    _CODE_SDK_OUTDATED,
    _CODE_SESSION_FAILED,
    _CODE_STREAMING_DISABLED,
    _CODE_VOCABULARY_REJECTED,
    _MAX_STREAM_DURATION_SECS,
    _MAX_TEXT_FRAME_BYTES,
    _MAX_WS_MSG_SIZE,
    _STREAMING_PROVIDERS,
    PROVIDER_LOCAL,
    RELAYED_SESSION_ERROR_CODES,
    STREAM_SAMPLE_RATE_HZ,
    _audited_setup,
    _close_and_end_audit,
    _emit_end_audit,
    _emit_guard_audit,
    _max_duration_ms,
    _receive_until,
    _redacted,
    _send_error,
    streaming_providers,
)
from kiro_crew.dashboard.ws_heartbeat import LagTolerantWebSocketResponse
from kiro_crew.extras import install_hint
from kiro_crew.metrics import voice as voice_metrics
from kiro_crew.provider_checks import one_line
from kiro_crew.sel import sel
from kiro_crew.stt.openai_compat import PROVIDER as STT_PROVIDER_OPENAI
from kiro_crew.transcribe import (
    CODE_PROVIDER_UNAVAILABLE,
    _ProfileCredentialResolver,
    availability_detail,
)

# Streaming-path dep. Declared in Config + setup.cfg, but keep the module
# importable without it so a stale-env gateway still starts and cli_doctor
# can diagnose. api_ws_stt() re-checks and returns a friendly WS error.
try:
    from amazon_transcribe.client import TranscribeStreamingClient
    from amazon_transcribe.exceptions import UnknownServiceException as _TranscribeUnknownService
except ImportError:  # pragma: no cover — exercised by test_import_error_*
    TranscribeStreamingClient = None  # type: ignore[assignment,misc]
    _TranscribeUnknownService = None  # type: ignore[assignment,misc]

logger = logging.getLogger("kiro_crew.dashboard.stt_stream")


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


def _make_handler(ws: web.WebSocketResponse, endpointer: "SpeechEndpointer | None" = None):  # type: ignore[no-untyped-def]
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
    endpointer: "SpeechEndpointer | None",
    *,
    start_failure_code: Callable[[], str],
    label: str,
    capped: bool = True,
    relayed_codes: frozenset[str] | None = None,
    refusal: Callable[[], Awaitable[tuple[str, str] | None]] | None = None,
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
    ``stt_provider_unavailable`` among them takes the event's ``message`` and
    ``account`` as the provider's reason and what to sign in to, each one short line.
    *refusal* asks an edition's provider for those two when its session does not start
    or takes no more audio. None, when it can run, leaves the general failure.
    """
    error_sent = False

    async def send_failure(general: str, code: str) -> None:
        """Say why the provider cannot run now, or *general* when it does not say."""
        nonlocal error_sent
        why = await refusal() if refusal is not None else None
        if error_sent:
            return  # the session's own error went out while the provider was asked
        error_sent = True
        if why is None:
            await _send_error(ws, general, code)
        else:
            await _send_error(ws, why[0], CODE_PROVIDER_UNAVAILABLE, account=why[1])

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
        try:
            await send_failure(problem, start_failure_code())
        finally:  # a request cancelled while the provider is asked is audited too
            await _close_and_end_audit(ws, caller, outcome="error")
            if endpointer is not None:
                await endpointer.aclose()
        return

    async def relay() -> None:
        """Forward helper events to the client until the helper's stream ends."""
        nonlocal error_sent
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
                if not ws.closed and not error_sent:
                    error_sent = True
                    account = ""
                    if relayed == CODE_PROVIDER_UNAVAILABLE:
                        msg_text = one_line(event.get("message"), 200) or ""
                        account = one_line(event.get("account"), 80) or ""
                    await _send_error(ws, msg_text, relayed, account=account)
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
            # Words of a session that failed are incomplete: nothing judges them.
            if endpointer is not None and fatal_outcome != "error":
                # Note BEFORE the awaited send, matching the AWS handler: a live
                # partial means the user is still speaking, and doing this after
                # `await send_json` would let a slow send delay invalidation.
                if kind == "partial":
                    endpointer.note_partial(redacted)
                else:
                    endpointer.note_final(redacted)
            # An empty final is sent like a nonempty one: it settles the partial
            # it retracts here and on the client. An empty partial says nothing.
            if not redacted and kind == "partial":
                continue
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
                if endpointer is not None:
                    endpointer.note_audio(msg.data)
                if not await session.feed(msg.data):
                    # The helper died mid-dictation. Returning alone would audit this
                    # as a clean stop and leave the client believing it is still
                    # recording, with everything it says from here silently dropped —
                    # the same failure mode as swallowing an `error` event, reached
                    # through the write side instead of the read side.
                    logger.warning("%s streaming helper stopped accepting audio", label)
                    _claim_fatal("error")
                    if endpointer is not None:
                        endpointer.note_speech()  # no verdict goes out while it asks
                    await send_failure("speech helper stopped", _CODE_SESSION_FAILED)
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

        if cfg.stt.provider == STT_PROVIDER_OPENAI:
            await run_openai_compatible_session(ws, cfg, request, caller)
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

        # Built once, before the reader that hands it the audio and before the
        # try, so it is always bound in the finally (a raise before assignment
        # would otherwise NameError there).
        endpointer = _build_endpointer(ws, cfg, request)

        async def _read_audio() -> None:
            async for msg in _receive_until(ws, cap_fired):
                if msg.type == WSMsgType.BINARY:
                    if endpointer is not None:
                        endpointer.note_audio(msg.data)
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


if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.dashboard.stt_stream_endpointer import (  # noqa: F401
        _ENDPOINT_DEBOUNCE_SECS,
        _ENDPOINT_MODEL,
        _ENDPOINT_PROMPT,
        _ENDPOINT_TIMEOUT_SECS,
        ENDPOINT_QUERY,
        ENDPOINT_VAD,
        _Endpointer,
        _VadEndpointer,
        _wants_vad,
    )
    from kiro_crew.dashboard.stt_stream_local import (  # noqa: F401
        _LOCAL_FINAL_WIRE_GRACE_SECS,
        _MAX_LOCAL_BUFFER_BYTES,
        _MAX_LOCAL_BUFFER_FRAMES,
        _MAX_MODEL_PREPARE_SECS,
        _MODEL_FETCH_TASKS,
        _MODEL_PROGRESS_INTERVAL_SECS,
        _prepare_timeout_ms,
        _relay_download_progress,
        _spawn_model_fetch,
        _status_int,
    )
    from kiro_crew.dashboard.stt_stream_wire import _drop_task_result  # noqa: F401

if TYPE_CHECKING:  # names it serves from outside the family, from their homes
    from kiro_crew.llm_helpers import run_bg_oneliner  # noqa: F401
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls  # noqa: F401
    from kiro_crew.start_priority import StartPriority  # noqa: F401
    from kiro_crew.stt.limits import DECODE_ABORT_GRACE_SECS  # noqa: F401
    from kiro_crew.transcribe import _whisper_language  # noqa: F401

# This module is the facade of the streaming STT socket: every name is reached through it
# as ``kiro_crew.dashboard.stt_stream.<name>``. A read is served by the owner that binds
# the name, and a write -- ``monkeypatch.setattr``, ``mock.patch`` -- reaches every owner
# holding it (:mod:`kiro_crew._facade_mirror`). Owners never import this module. The
# route, its session cap, the Transcribe path and the helper-process sessions stay here.
# New work goes to the owner of its responsibility:
#
#   ``stt_stream_wire`` -- the limits, error codes, redaction and audits every session shares
#   ``stt_stream_endpointer`` -- the end-of-utterance judges, semantic and model-free
#   ``stt_stream_local`` -- the resident whisper.cpp session and its model fetch
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.dashboard.stt_stream_wire",
    "kiro_crew.dashboard.stt_stream_endpointer",
    "kiro_crew.dashboard.stt_stream_local",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
