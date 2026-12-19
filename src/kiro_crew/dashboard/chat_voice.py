"""Voice synthesis endpoints — TTS config and streaming synthesis.

TTS synthesis is optional and routed through ``voice_reply`` (which lazily
imports any cloud TTS backend only when invoked). The endpoints below stay
importable on a vanilla machine; synthesis simply errors gracefully if no
backend is configured.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field

from aiohttp import web

from kiro_crew import aws_consent, platform_compat, speech_providers
from kiro_crew.config.loader import (
    ConfigReadError,
    ConfigWriteRefused,
    coerce_dict_section,
    config_path,
    update_config_locked,
)
from kiro_crew.dashboard.chat_utils import run_config_write
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_for_dashboard_caller,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.metrics import voice as voice_metrics
from kiro_crew.sandbox import SandboxUnavailableError, without_python_env
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.slack.handler import _vc
from kiro_crew.speech_languages import COMMON_LANGUAGE_CODES
from kiro_crew.voice_reply import (
    PROVIDER_POLLY,
    PROVIDER_SYSTEM,
    VALID_ENGINES,
    SystemVoiceProbeError,
    VoiceSynthesisError,
    _validate_pitch,
    _validate_rate,
    iter_registered_chunks,
    join_audio,
    list_system_voices,
    registered_voice_config,
    resolve_polly_cli,
    resolve_system_tts_async,
    stitch_mp3s,
    streaming_voice_reply,
    strip_markdown,
    synthesize_speech,
    valid_providers,
    validated_config_bool,
    validated_config_string,
    validated_language_code,
)
from kiro_crew.voice_summary import (
    SPEAK_MODE_SUMMARY,
    summarize_for_speech,
    validated_speak_mode,
)

logger = logging.getLogger(__name__)

_MAX_SYNTHESIS_TEXT_CHARS = 20000
#: Body cap for ``/api/voice/summarize``, above the shared default: a whole turn
#: arrives here as written so the gateway can strip its markup BEFORE it clips
#: the model input (``voice_summary.SUMMARY_MAX_INPUT_CHARS``). A client-side
#: cut of the raw markdown would drop prose the stripped form would have kept.
_MAX_SUMMARY_BODY_BYTES = 512 * 1024
_MAX_ACTIVE_SYNTHESES = 2
_MAX_REQUEST_ID_CHARS = 128
_CANCELLED_REQUEST_TTL = 60.0

#: Failure codes after which the dashboard may speak the reply with its own
#: engine. Both mean the gateway produced no audio for a reason the client's
#: engine does not share, so their error payloads carry ``speakable``.
_CLIENT_FALLBACK_CODES = frozenset({"voice_unavailable", "voice_polly_rejected"})

#: The live ``_vc`` attribute each config PUT field lands on, mapped to the key
#: it is stored under in config.json's ``voice_reply`` block (the names the
#: loader in slack/handler.py reads back).
_VOICE_ATTR_TO_CONFIG_KEY: dict[str, str] = {
    "global_enabled": "enabled",
    "auto_speak": "auto_speak",
    "auto_speak_after_dictation": "auto_speak_after_dictation",
    "speak_mode": "speak_mode",
    "provider": "provider",
    "default_voice": "voice_id",
    "default_engine": "engine",
    "default_rate": "rate",
    "default_pitch": "pitch",
    "aws_profile": "aws_profile",
    "region": "region",
    "system_voice": "system_voice",
    "language_code": "language_code",
}
_MAX_CANCELLED_REQUESTS = 128


@dataclass
class _VoiceRequests:
    tasks: dict[tuple[str, str], asyncio.Task] = field(default_factory=dict)
    cancelled: dict[tuple[str, str], float] = field(default_factory=dict)

    def prune(self) -> None:
        cutoff = time.monotonic() - _CANCELLED_REQUEST_TTL
        self.cancelled = {key: ts for key, ts in self.cancelled.items() if ts > cutoff}


_VOICE_REQUESTS = web.AppKey("voice_requests", _VoiceRequests)


def register_voice_lifecycle(app: web.Application) -> None:
    """Keep synthesis ownership and cancellation bounded to this dashboard."""
    app[_VOICE_REQUESTS] = _VoiceRequests()

    async def shutdown(app: web.Application) -> None:
        tasks = list(app[_VOICE_REQUESTS].tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app.on_shutdown.append(shutdown)


async def api_voice_cancel(request: web.Request) -> web.Response:
    """POST /api/voice/cancel — stop one identified synthesis, including a racing POST."""
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None
    if not isinstance(body.get("slot", ""), str) or not (
        isinstance(body.get("request_id"), str)
        and 0 < len(body["request_id"]) <= _MAX_REQUEST_ID_CHARS
    ):
        return web.json_response(
            {"error": "slot and request_id required", "code": "voice_invalid_request"}, status=400
        )
    jobs = request.app[_VOICE_REQUESTS]
    key = (body.get("slot", ""), body["request_id"])
    jobs.prune()
    if len(jobs.cancelled) >= _MAX_CANCELLED_REQUESTS:
        jobs.cancelled.pop(next(iter(jobs.cancelled)))
    jobs.cancelled[key] = time.monotonic()
    task = jobs.tasks.get(key)
    if task is not None:
        task.cancel()
    return web.json_response({"ok": True, "request_id": key[1]})


# Synthesized audio is read and written WHOLE, and its size scales with the
# length of the reply being spoken — a system-engine clip is uncompressed WAV, so a
# minute of speech is megabytes. AUTOSDE `no-blocking-call-on-event-loop` names
# "large synchronous file IO" as something that must not run on the gateway's
# single loop, where it stalls every other session — and the heartbeat — for the
# duration of the transfer. These two helpers hold the blocking halves; every
# caller reaches them through `asyncio.to_thread`, the same seam this module
# already uses for `resolve_polly_cli`.


def _spill_chunk(mp3_bytes: bytes) -> str:
    """Write one synthesized chunk to a temp file and return its path.

    Blocking by design — call it through ``asyncio.to_thread``. ``os.close`` on
    the ``mkstemp`` descriptor is in here for the same reason the write is: the
    same AUTOSDE rule names it, and splitting the pair would leave a bare
    descriptor owned by neither side.
    """
    fd, chunk_path = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    with open(chunk_path, "wb") as f:
        f.write(mp3_bytes)
    return chunk_path


def _read_audio(path: str) -> bytes:
    """Read a synthesized clip whole. Blocking — call it through ``to_thread``."""
    with open(path, "rb") as f:
        return f.read()


#: How long one sandbox-refusal kind stays reported before it is worth saying
#: again. Auto-speak synthesises per sentence and the remedy never changes, so the
#: first notice is the informative one; a later recurrence still deserves a notice
#: rather than silence, in case an operator fixed the host and it regressed.
_SANDBOX_NOTICE_COOLDOWN_S = 1800.0


def _sandbox_refusal_response(
    state: DashboardState, identity: dict[str, str], exc: SandboxUnavailableError
) -> web.Response:
    """Report a fail-closed sandbox refusal on every surface that can carry it.

    Shared by both synthesis branches so the streaming and non-streaming paths
    cannot drift into reporting the same refusal differently.

    The sandbox layer's OWN prose is relayed rather than composed here: it picks
    the remedy per ``exc.kind``, and only "no_backend" may name the
    allow_unsandboxed_exec opt-in — "transient" is momentary resource pressure
    where advising that opt-in would be actively wrong, and "foreign_sandbox"
    points at a kiro-cli setting instead.

    The ``code`` is what the repo requires of any new ``status >= 400`` JSON body
    (``test_no_new_error_response_without_a_code``), because the dashboard renders
    ``error`` verbatim into a localized UI and an un-coded sentence is
    untranslatable by construction. It is derived from the kind mechanically,
    since the kinds are a closed lower_snake set.

    The notification is the only surface that carries the REMEDY. The dashboard
    does consume ``voice_error``, but its handler keys a generic failure off
    ``code`` and never renders ``error``, and both auto-speak call sites discard
    the rejected request — so the prose reaches a person only through the note.
    That handler also drops any event without a ``request_id``, which is why the
    broadcast carries the whole identity rather than the slot alone. It is
    throttled per KIND rather than per request: the remedy is a host-level
    property, identical for every slot, so the kind is the whole of what
    distinguishes one notice from another.
    """
    msg = f"Voice synthesis was refused by the sandbox. {exc}"
    code = f"sandbox_{exc.kind}"
    state.broadcast_ws("voice_error", {**identity, "error": msg, "code": code})
    now = time.monotonic()
    last = state._voice_sandbox_notified.get(exc.kind)
    if last is None or now - last >= _SANDBOX_NOTICE_COOLDOWN_S:
        state._voice_sandbox_notified[exc.kind] = now
        state.notify(
            "agent",
            "Voice reply skipped",
            msg,
            meta={"slot": identity.get("slot", ""), "kind": exc.kind},
        )
    return web.json_response(
        {"ok": False, "error": msg, "code": code, "request_id": identity.get("request_id", "")},
        status=502,
    )


#: The built-in TTS providers, in the order the picker lists them.
_TTS_BUILTINS: tuple[str, ...] = (PROVIDER_SYSTEM, PROVIDER_POLLY)


async def _voice_provider_rows() -> list[dict]:
    """The voice ``providers`` capability list.

    Built-ins are served as ``{name, builtin}`` with no probe: the dashboard reads
    a row's status only for a registered provider and labels a built-in from its
    own catalog. The edition's providers answer through their own ``check()``,
    each bounded and fail-closed; ``error`` is true only for a check that timed
    out or raised.
    """
    rows: list[dict] = [{"name": name, "builtin": True} for name in _TTS_BUILTINS]
    rows += await speech_providers.registered_entries(
        speech_providers.registered_tts_providers(),
        lambda provider: registered_voice_config(
            provider.name,
            voice_id=_vc.default_voice,
            rate=_vc.default_rate,
            pitch=_vc.default_pitch,
            system_voice=_vc.system_voice,
            language_code=_vc.language_code,
        ),
    )
    return rows


def _tts_language_codes() -> list[str]:
    """The TTS Language picker's codes: none (``""``), the common codes the STT
    picker also offers, then the stored code when they do not already hold it, so
    it stays selectable."""
    codes = ["", *COMMON_LANGUAGE_CODES]
    if _vc.language_code not in codes:
        codes.append(_vc.language_code)
    return codes


async def api_voice_config(request: web.Request) -> web.Response:
    """GET/PUT /api/voice/config — read or update voice settings."""
    # The settings name the host's AWS profile and region, and synthesis spends
    # on them, so only the owner or a teammate reads or writes them.
    denied = await require_owner_for_dashboard_caller(request, "voice.config")
    if denied is not None:
        return denied
    if request.method == "GET":
        return web.json_response(
            {
                "enabled": _vc.global_enabled,
                "provider": _vc.provider,
                "voice": _vc.default_voice,
                "engine": _vc.default_engine,
                "rate": _vc.default_rate,
                "pitch": _vc.default_pitch,
                "autoSpeak": _vc.auto_speak,
                "autoSpeakAfterDictation": _vc.auto_speak_after_dictation,
                # ``full`` or ``summary``: what Auto-speak and Read aloud speak.
                "speakMode": _vc.speak_mode,
                "aws_profile": _vc.aws_profile,
                "region": _vc.region,
                "system_voice": _vc.system_voice,
                # ``""`` is no preference: each provider speaks its default language.
                "language_code": _vc.language_code,
                "language_codes": _tts_language_codes(),
                # One row per selectable provider, built-ins first in today's
                # order, then the edition's: ``{name, label, builtin, available,
                # reason, action}``. ``action`` is a sign-in step or null.
                "providers": await _voice_provider_rows(),
            }
        )

    # PUT — update and persist
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    # An app token reaching this route still may not pick the AWS profile or region.
    from kiro_crew.dashboard.handlers.core import deny_non_owner_speech_fields

    field_denied = deny_non_owner_speech_fields(request, body, "voice.config")
    if field_denied is not None:
        return field_denied

    # Validate the WHOLE patch before touching _vc, then apply it in one pass.
    # Mutating as we walk the fields makes a rejected request a torn write: the
    # caller gets a 400 while an earlier field has already taken effect, so the
    # live provider can change on a request the API said it refused.
    pending: dict[str, object] = {}
    # A provider or engine the server does not know is left unsaved, as it
    # always was, and named here, so the caller can tell its choice did not
    # take instead of reading the 200 as saved.
    warnings: list[dict[str, str]] = []

    # ``in valid_providers()`` would raise TypeError on an unhashable JSON value
    # (list/dict), 500ing the PUT — require a str first. The built-ins plus the
    # edition's registered TTS providers; with the default registry, the built-ins.
    if "provider" in body:
        if isinstance(body["provider"], str) and body["provider"] in valid_providers():
            pending["provider"] = body["provider"]
        else:
            warnings.append(
                {
                    "field": "provider",
                    "code": "voice_provider_unknown",
                    "message": "provider is not a known voice provider, so it was not saved",
                }
            )
    if "voice" in body:
        # A voice NAME, same class as system_voice: a wrong type must be refused
        # rather than stringified, because "{}" is a name no engine can satisfy.
        _voice = validated_config_string(body["voice"])
        if _voice is None:
            return web.json_response(
                {"error": "voice must be a string", "code": "field_not_string"},
                status=400,
            )
        pending["default_voice"] = _voice
    # Same as provider above: ``in VALID_ENGINES`` raises TypeError on an
    # unhashable JSON value (list/dict), 500ing the PUT — require a str first.
    if "engine" in body:
        if isinstance(body["engine"], str) and body["engine"] in VALID_ENGINES:
            pending["default_engine"] = body["engine"]
        else:
            warnings.append(
                {
                    "field": "engine",
                    "code": "voice_engine_unknown",
                    "message": "engine is not a known Polly engine, so it was not saved",
                }
            )
    # rate/pitch differ from the name fields on purpose: their validators own a
    # documented degrade-to-default contract (a numeric "rate": 100 is a mundane
    # typo, not a refusable request), and they are shape-checked against a percent
    # pattern, so a wrong value can never persist as an opaque string.
    if "rate" in body:
        pending["default_rate"] = _validate_rate(body["rate"])
    if "pitch" in body:
        pending["default_pitch"] = _validate_pitch(body["pitch"])
    for _flag, _flag_attr in (
        ("enabled", "global_enabled"),
        ("autoSpeak", "auto_speak"),
        ("autoSpeakAfterDictation", "auto_speak_after_dictation"),
    ):
        if _flag in body:
            _flag_value = validated_config_bool(body[_flag])
            if _flag_value is None:
                return web.json_response(
                    {"error": f"{_flag} must be a boolean", "code": "field_not_boolean"},
                    status=400,
                )
            pending[_flag_attr] = _flag_value
    # Refused, not degraded: the loader reads an unknown stored value as ``full``
    # because it cannot ask, but a PUT caller can fix its request.
    if "speakMode" in body:
        _mode = validated_speak_mode(body["speakMode"])
        if _mode is None:
            return web.json_response(
                {
                    "error": "speakMode must be 'full' or 'summary'",
                    "code": "voice_speak_mode_invalid",
                },
                status=400,
            )
        pending["speak_mode"] = _mode
    # Every string field goes through one validator rather than str(): stringifying
    # persists a dict as the literal "{}" -- a voice name or binary path that no
    # engine can satisfy, so synthesis then returns silence with nothing in the
    # config that looks wrong. Rejecting is right rather than coercing to "",
    # because "" already means something here (the OS default voice).
    for _field, _attr in (
        ("aws_profile", "aws_profile"),
        ("region", "region"),
        ("system_voice", "system_voice"),
    ):
        if _field in body:
            _value = validated_config_string(body[_field])
            if _value is None:
                return web.json_response(
                    {"error": f"{_field} must be a string", "code": "field_not_string"},
                    status=400,
                )
            pending[_attr] = _value
    if "language_code" in body:
        _language = validated_language_code(body["language_code"])
        if _language is None:
            return web.json_response(
                {
                    "error": "language_code must be a language tag such as en-US, or empty",
                    "code": "voice_language_invalid",
                },
                status=400,
            )
        pending["language_code"] = _language
    # Persist FIRST, then apply to the live `_vc`: a write that failed must not
    # leave the gateway running a setting the file does not hold, which the next
    # restart would silently revert. The write is a locked delta RMW of the keys
    # this request named, MERGED into the existing voice_reply block -- the
    # loader (slack/handler.py) also reads auto_reply_to_voice from here, and
    # every other section of config.json is left as it was. A truncate-then-write
    # here would let a concurrent load read a torn file as defaults, so a failed
    # write answers 5xx instead of {"ok": true}.
    if pending:

        def _apply_voice(doc: dict) -> dict:
            vr = coerce_dict_section(doc, "voice_reply")
            for _attr, _new in pending.items():
                vr[_VOICE_ATTR_TO_CONFIG_KEY[_attr]] = _new
            return doc

        try:
            await run_config_write(update_config_locked, config_path(), mutate=_apply_voice)
        except ConfigReadError:
            logger.warning("voice config PUT: config.json is unreadable", exc_info=True)
            return web.json_response(
                {"error": "config.json is corrupt", "code": "config_corrupt"}, status=500
            )
        except ConfigWriteRefused as exc:
            return web.json_response({"error": str(exc), "code": exc.code}, status=400)
        except OSError:
            logger.warning("voice config PUT: config.json write failed", exc_info=True)
            return web.json_response(
                {"error": "failed to write config file", "code": "config_write_failed"},
                status=500,
            )

    for _attr, _new in pending.items():
        setattr(_vc, _attr, _new)

    if warnings:
        logger.warning(
            "voice config PUT: left unsaved: %s", ", ".join(w["field"] for w in warnings)
        )
        return web.json_response({"ok": True, "warnings": warnings})
    return web.json_response({"ok": True})


async def api_voice_synthesize(request: web.Request) -> web.Response:
    """POST /api/voice/synthesize — identified, cancellable provider streaming."""
    denied = await require_owner_for_dashboard_caller(request, "voice.synthesize")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success

    if not isinstance(body.get("text"), str):
        return web.json_response(
            {"error": "text required", "code": "voice_invalid_request"}, status=400
        )
    text = body["text"].strip()
    slot_key = body.get("slot", "")
    request_id = body.get("request_id", uuid.uuid4().hex)
    if (
        not text
        or len(text) > _MAX_SYNTHESIS_TEXT_CHARS
        or not isinstance(slot_key, str)
        or not isinstance(request_id, str)
        or not 0 < len(request_id) <= _MAX_REQUEST_ID_CHARS
        or any(
            key in body and not isinstance(body[key], str)
            for key in ("voice", "engine", "rate", "pitch")
        )
    ):
        return web.json_response(
            {"error": "invalid synthesis request", "code": "voice_invalid_request"}, status=400
        )
    jobs = request.app[_VOICE_REQUESTS]
    jobs.prune()
    key = (slot_key, request_id)
    if key in jobs.cancelled:
        return web.json_response(
            {"ok": False, "code": "voice_cancelled", "request_id": request_id}, status=409
        )
    if key in jobs.tasks or len(jobs.tasks) >= _MAX_ACTIVE_SYNTHESES:
        return web.json_response(
            {"error": "voice synthesis is busy", "code": "voice_busy", "request_id": request_id},
            status=429,
        )
    task = asyncio.current_task()
    assert task is not None
    jobs.tasks[key] = task
    # Counted only for a request that reached synthesis: the 400/409/429 answers
    # above are request-shape and dedupe refusals, not a reply that failed.
    # The provider is read before the await: a settings change mid-synthesis must
    # not move this reply onto the provider that did not speak it.
    provider = _vc.provider
    timing = voice_metrics.tts_request_begin()
    status: object = None
    code: object = None
    try:
        resp = await _synthesize_request(request.app["state"], body, text, slot_key, request_id)
        status = resp.status
        code = _response_code(resp)
        return resp
    except asyncio.CancelledError:
        # A Stop (/api/voice/cancel) or shutdown cancels this task: a cancellation,
        # the same outcome the 409 above reports, never a failure.
        status = 409
        raise
    finally:
        voice_metrics.tts_request_end(provider, status, code, timing)
        jobs.tasks.pop(key, None)


def _response_code(resp: web.Response) -> object:
    """The ``code`` of a JSON error body, for the reply counter; ``None`` otherwise."""
    if resp.status < 400:
        return None
    try:
        body = json.loads(resp.body) if isinstance(resp.body, (bytes, bytearray)) else None
    except (TypeError, ValueError):
        return None
    return body.get("code") if isinstance(body, dict) else None


async def api_voice_summarize(request: web.Request) -> web.Response:
    """POST /api/voice/summarize — the text Auto-speak and Read aloud should speak.

    Answers ``{ok, text, summarized}``: in ``summary`` mode a short spoken summary
    with ``summarized`` true; in ``full`` mode, and whenever the summary step fails
    or returns nothing usable, the original text with ``summarized`` false, so the
    caller always has something to hand to ``/api/voice/synthesize``. ``request_id``
    is echoed for the caller's matching only; the cancel registry never sees it.
    """
    # The summary is a model call on the owner's background session, so it is
    # gated like ``/api/voice/synthesize``: the owner or an admitted teammate.
    denied = await require_owner_for_dashboard_caller(request, "voice.summarize")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request, max_bytes=_MAX_SUMMARY_BODY_BYTES)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    if not isinstance(body.get("text"), str):
        return web.json_response(
            {"error": "text required", "code": "voice_invalid_request"}, status=400
        )
    text = body["text"].strip()
    request_id = body.get("request_id", "")
    if not text or not isinstance(request_id, str) or len(request_id) > _MAX_REQUEST_ID_CHARS:
        return web.json_response(
            {"error": "invalid summary request", "code": "voice_invalid_request"}, status=400
        )
    # No length refusal of its own beyond the body cap above: the summarizer
    # clips its model input (``SUMMARY_MAX_INPUT_CHARS``), because a long turn is
    # the one that most needs a summary, and a refusal here would make the
    # client speak all of it instead.
    passthrough = {"ok": True, "text": text, "summarized": False, "request_id": request_id}
    # The mode is read once per request: a settings change while the summary is
    # in flight must not turn this answer into the other mode's half way through.
    if _vc.speak_mode != SPEAK_MODE_SUMMARY:
        return web.json_response(passthrough)
    state = request.app.get("state")
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return web.json_response(
            {"error": "summary unavailable", "code": "voice_summary_unavailable"}, status=503
        )
    # The length band compares against what the full mode would speak, not the
    # markdown: a reply that is mostly a table is short once stripped.
    summary = await summarize_for_speech(sessions, text, spoken=strip_markdown(text))
    if summary is None:
        return web.json_response(passthrough)
    return web.json_response(
        {"ok": True, "text": summary, "summarized": True, "request_id": request_id}
    )


async def _synthesize_request(
    state: DashboardState,
    body: dict,
    text: str,
    slot_key: str,
    request_id: str,
) -> web.Response:
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    identity = {"slot": slot_key, "request_id": request_id}
    # The speakable form of the reply, for the client-speech fallback a headless
    # gateway triggers (voice_unavailable): the dashboard speaks this on the
    # client with its own engine, and it must match what the gateway path would
    # have voiced — strip_markdown turns code blocks, tables, widget markup,
    # control comments and inline paths into spoken placeholders rather than
    # reading them verbatim. Computed here from the canonical stripper so the
    # client never has to re-implement it (and drift from it). Attached to the
    # voice_unavailable error payloads below; harmless on any other code.
    speakable = strip_markdown(text)
    if not speakable.strip():
        # Every provider strips the same way and has nothing to say (a lone
        # [OPTIONS: ...] line, an emoji): settle it as an audio-less completion.
        state.broadcast_ws("voice_complete", {**identity, "chunks": 0})
        return web.json_response({"ok": True, "chunks": 0, "request_id": request_id})

    # Voice config — use defaults from handler config or body overrides
    voice_id = body.get("voice", _vc.default_voice)
    engine = body.get("engine", _vc.default_engine)
    rate = body.get("rate", _vc.default_rate)
    pitch = body.get("pitch", _vc.default_pitch)

    chunk_paths: list[str] = []
    final_path: str | None = None
    try:
        # Tried only for a name that is not a built-in (``tts_provider`` answers
        # None for every built-in), so the branches around it are unchanged.
        registered = speech_providers.tts_provider(_vc.provider)
        if registered is not None:
            return await _synthesize_registered_stream(
                state, registered, text, identity, voice_id, rate, pitch
            )
        # Only explicitly selected Polly may reach the paid sentence stream.
        # The built-in engine retains its provider-aware single-WAV path.
        if _vc.provider != PROVIDER_POLLY:
            return await _synthesize_nonstreaming(state, text, identity, speakable)
        async for idx, sentence, mp3_bytes in streaming_voice_reply(
            text,
            voice_id=voice_id,
            engine=engine,
            rate=rate,
            pitch=pitch,
            aws_profile=_vc.aws_profile,
            region=_vc.region,
        ):
            # Save chunk for stitching
            chunk_path = await asyncio.to_thread(_spill_chunk, mp3_bytes)
            chunk_paths.append(chunk_path)

            # Broadcast to dashboard for immediate playback
            voice_metrics.note_tts_chunk()
            state.broadcast_ws(
                "voice_chunk",
                {
                    **identity,
                    "index": idx,
                    "sentence": sentence,
                    "audio": base64.b64encode(mp3_bytes).decode(),
                    "audioMime": "audio/mpeg",
                },
            )

        # Stitch all chunks into single MP3
        if chunk_paths:
            final_path = await stitch_mp3s(chunk_paths)
            if final_path:
                final_bytes = await asyncio.to_thread(_read_audio, final_path)
                state.broadcast_ws(
                    "voice_complete",
                    {
                        **identity,
                        "audio": base64.b64encode(final_bytes).decode(),
                        "chunks": len(chunk_paths),
                        "audioMime": "audio/mpeg",
                    },
                )
            else:
                # Every chunk has already been sent, so the request still
                # settles, only without the replay clip.
                logger.warning("Voice stitch failed; completing the request without a replay clip")
                state.broadcast_ws("voice_complete", {**identity, "chunks": len(chunk_paths)})

        if not chunk_paths:
            # Probed like the built-in engine's path: only a host with no AWS CLI
            # is the client's to voice. Any other empty stream (every sentence
            # denied or timed out) gets the generic notice, not browser speech.
            no_cli = await asyncio.to_thread(resolve_polly_cli) is None
            raise VoiceSynthesisError(
                "voice_unavailable" if no_cli else "voice_synthesis_failed",
                "The selected voice provider returned no audio.",
            )
        return web.json_response({"ok": True, "chunks": len(chunk_paths), "request_id": request_id})
    except SandboxUnavailableError as exc:
        # Polly reaches the sandbox through this branch, so without its own clause
        # the refusal would fall to the generic handler below -- a 500 with no
        # notification, leaving the remedy invisible on a Polly host exactly as it
        # was before. Same helper as the non-streaming branch, so both report
        # identically.
        logger.exception("Voice synthesis was refused by the sandbox")
        return _sandbox_refusal_response(state, identity, exc)
    except Exception as exc:
        logger.exception("Voice synthesis failed")
        err_msg, _ = redact_exfiltration_urls(str(exc))
        err_msg, _ = redact_credentials(err_msg)
        code = getattr(exc, "code", "voice_synthesis_failed")
        # Carry the speakable text on the codes the client speaks locally, so
        # the fallback voices placeholders (not raw code/markup) without
        # re-implementing strip_markdown.
        fallback = code in _CLIENT_FALLBACK_CODES
        extra = {"speakable": speakable} if fallback else {}
        state.broadcast_ws(
            "voice_error",
            {**identity, "error": err_msg, "code": code, **extra},
        )
        # The body is a literal dict with a literal `code` on purpose: the
        # error-code ratchet treats a `**spread` body as opaque. `speakable` is
        # only read by the client on a fallback code; None elsewhere is inert.
        return web.json_response(
            {
                "ok": False,
                "error": err_msg,
                "code": code,
                "request_id": request_id,
                "speakable": speakable if fallback else None,
            },
            status=502,
        )
    finally:
        if final_path:
            with contextlib.suppress(OSError):
                os.unlink(final_path)
        for p in chunk_paths:
            with contextlib.suppress(OSError):
                os.unlink(p)


async def _synthesize_registered_stream(
    state: DashboardState,
    provider: object,
    text: str,
    identity: dict[str, str],
    voice_id: str,
    rate: str,
    pitch: str,
) -> web.Response:
    """Play an edition provider's chunks as they arrive, then one replay clip.

    Same frames, identity and errors as the Polly stream, so the
    dashboard plays it with no new branch. The text is already redacted; the
    markdown is stripped here, as for every local provider.
    """
    plain = strip_markdown(text).strip()
    voice_config = registered_voice_config(
        _vc.provider,
        voice_id=voice_id,
        rate=rate,
        pitch=pitch,
        system_voice=_vc.system_voice,
        language_code=_vc.language_code,
    )
    chunks: list[tuple[bytes, str]] = []
    if plain:
        async for chunk in iter_registered_chunks(provider, plain, voice_config):
            audio = bytes(chunk.audio)
            chunks.append((audio, chunk.mime))
            sentence = getattr(chunk, "sentence", "")
            voice_metrics.note_tts_chunk()
            state.broadcast_ws(
                "voice_chunk",
                {
                    **identity,
                    "index": len(chunks) - 1,
                    "sentence": sentence if isinstance(sentence, str) else "",
                    "audio": base64.b64encode(audio).decode("ascii"),
                    "audioMime": chunk.mime,
                },
            )
    if not chunks:
        raise VoiceSynthesisError(
            "voice_unavailable", "The selected voice provider returned no audio."
        )
    joined = await asyncio.to_thread(join_audio, chunks)
    if joined is None:
        raise VoiceSynthesisError(
            "voice_synthesis_failed", "The voice provider returned audio that cannot be joined."
        )
    audio, suffix = joined
    state.broadcast_ws(
        "voice_complete",
        {
            **identity,
            "audio": base64.b64encode(audio).decode("ascii"),
            "chunks": len(chunks),
            "audioMime": "audio/mpeg" if suffix == ".mp3" else "audio/wav",
        },
    )
    return web.json_response(
        {"ok": True, "chunks": len(chunks), "request_id": identity["request_id"]}
    )


async def _synthesize_nonstreaming(
    state: DashboardState, text: str, identity: dict[str, str], speakable: str
) -> web.Response:
    """Keep the built-in engine's single-file synthesis and failure remedies.

    Its chunk, completion, and errors share the request identity used by
    Polly, so interruption and late-frame rejection apply to every provider.
    """
    audio_path: str | None = None
    provider = _vc.provider
    try:
        audio_path = await synthesize_speech(
            text,
            provider=provider,
            rate=_vc.default_rate,
            system_voice=_vc.system_voice,
        )
        if not audio_path:
            # A wrong remedy costs the user the whole debugging session, so
            # this PROBES rather than assumes: synthesis also returns None with
            # an engine present — a stale persisted ``system_voice`` the engine
            # rejects, a timeout, a sandbox refusal — and telling that user to
            # install espeak-ng sends them to fix something that is not broken.
            resolved = await resolve_system_tts_async()
            if resolved is None:
                msg = (
                    "System TTS unavailable — this host has no built-in speech "
                    "engine. Install espeak-ng, or pick another provider in "
                    "Voice settings."
                )
                code = "voice_unavailable"
            else:
                msg = (
                    f"System TTS failed — the host's {resolved[0]} engine is "
                    "installed but produced no audio. Check the voice and "
                    "speed in Voice settings, or see the gateway log."
                )
                code = "voice_synthesis_failed"
            # On voice_unavailable the client speaks locally, so hand it the
            # cleaned (strip_markdown) text rather than letting it read raw
            # markdown/code/widget markup.
            extra = {"speakable": speakable} if code == "voice_unavailable" else {}
            state.broadcast_ws("voice_error", {**identity, "error": msg, "code": code, **extra})
            # Literal body + literal `code` (the error-code ratchet treats a
            # `**spread` body as opaque). `speakable` is read only on
            # voice_unavailable; None otherwise is inert.
            return web.json_response(
                {
                    "ok": False,
                    "error": msg,
                    "code": code,
                    "request_id": identity["request_id"],
                    "speakable": speakable if code == "voice_unavailable" else None,
                },
                status=502,
            )
        audio_bytes = await asyncio.to_thread(_read_audio, audio_path)
        audio_b64 = base64.b64encode(audio_bytes).decode()
        voice_metrics.note_tts_chunk()
        state.broadcast_ws(
            "voice_chunk",
            {
                **identity,
                "index": 0,
                "sentence": text,
                "audio": audio_b64,
                "audioMime": "audio/wav",
            },
        )
        state.broadcast_ws(
            "voice_complete",
            {**identity, "audio": audio_b64, "chunks": 1, "audioMime": "audio/wav"},
        )
        return web.json_response({"ok": True, "chunks": 1, "request_id": identity["request_id"]})
    except SandboxUnavailableError as exc:
        # The default `system` engine reaches the sandbox through here. Reporting
        # lives in the shared helper so this branch and the streaming one cannot
        # diverge.
        logger.exception("Voice synthesis was refused by the sandbox")
        return _sandbox_refusal_response(state, identity, exc)
    except Exception as exc:
        logger.exception("Local voice synthesis failed")
        err_msg, _ = redact_exfiltration_urls(str(exc))
        err_msg, _ = redact_credentials(err_msg)
        code = getattr(exc, "code", "voice_synthesis_failed")
        state.broadcast_ws("voice_error", {**identity, "error": err_msg, "code": code})
        return web.json_response(
            {"ok": False, "error": err_msg, "code": code, "request_id": identity["request_id"]},
            status=502,
        )
    finally:
        if audio_path:
            with contextlib.suppress(OSError):
                os.unlink(audio_path)


# ── Voices list (cached) ──

_voices_cache: list[dict] | None = None
_voices_cache_ts: float = 0.0
#: The ``(aws_profile, region)`` the cached Polly catalogue was read with. A
#: different account or region has a different catalogue, so a cache from
#: another pair is a miss.
_voices_cache_key: tuple[str, str] | None = None
_VOICES_CACHE_TTL_SECS = 3600

_system_voices_cache: list[dict[str, str]] | None = None
_system_voices_cache_ts: float = 0.0


async def api_voice_system_voices(request: web.Request) -> web.Response:
    """GET /api/voice/system-voices — the host engine's voices (cached 1h).

    ``available`` is what the panel needs to distinguish "this host has no
    built-in engine" from "the engine has no selectable voices": the first is a
    Linux box without espeak-ng and needs an install, the second is a working
    engine the user simply cannot pick a voice on.
    """
    global _system_voices_cache, _system_voices_cache_ts

    if await resolve_system_tts_async() is None:
        return web.json_response({"available": False, "voices": []})

    now = time.time()
    if (
        _system_voices_cache is not None
        and (now - _system_voices_cache_ts) < _VOICES_CACHE_TTL_SECS
    ):
        return web.json_response({"available": True, "voices": _system_voices_cache})
    try:
        voices = await list_system_voices()
    except SystemVoiceProbeError:
        # Named rather than swallowed by the broad catch below: this is the one
        # failure the panel can act on, and the code it returns claims exactly
        # that the probe failed.
        logger.warning("System voice enumeration failed")
        return web.json_response(
            {"error": "Failed to retrieve voices", "code": "system_voices_probe_failed"},
            status=502,
        )
    except Exception:
        logger.exception("System voice enumeration raised unexpectedly")
        return web.json_response(
            {"error": "Failed to retrieve voices", "code": "system_voices_probe_failed"},
            status=502,
        )
    # Cached even when empty: the answer is stable for the life of the install,
    # and re-probing on every panel open costs a subprocess per visit.
    _system_voices_cache = voices
    _system_voices_cache_ts = now
    return web.json_response({"available": True, "voices": voices})


async def api_voice_voices(request: web.Request) -> web.Response:
    """GET /api/voice/voices — list available Polly voices (cached 1h)."""
    global _voices_cache, _voices_cache_ts, _voices_cache_key

    # One read of the account and region for the whole request: the consent
    # check, the cache key and the command must all name the same pair, even
    # if a config PUT lands while this handler awaits.
    profile, region = _vc.aws_profile or "", _vc.region or ""

    # The catalogue lives behind a paid provider, so two gates come before the
    # cache and the subprocess: a cached list is still Polly data, served only
    # while Polly is the confirmed provider. Neither may be dropped: without them the only thing stopping
    # this endpoint from calling AWS is the frontend declining to fetch it while
    # another provider is selected, so any other client — or a direct request — reaches
    # `aws polly describe-voices` against whatever the ambient credential chain
    # resolves to.
    #
    # 1. Not the active provider: a system-engine user has no business shipping a
    #    request to Polly at all.
    if _vc.provider != PROVIDER_POLLY:
        return web.json_response({"voices": []})
    # 2. Polly IS selected but unconfirmed. Same empty list: the operator-facing
    #    explanation is the consent card's job (it has its own GET carrying the
    #    reason), so returning a second copy here would be a response field with
    #    no reader. Routed through ``refuse_and_log`` rather than ``authorize``
    #    so the denial reaches the tamper-evident audit log like every other
    #    gated call site -- a denial that only logs is a denial an incident
    #    review cannot see.
    if not await aws_consent.refuse_and_log(
        aws_consent.SERVICE_POLLY, profile=profile, region=region
    ):
        return web.json_response({"voices": []})

    now = time.time()
    cache_key = (profile, region)
    if (
        _voices_cache is not None
        and _voices_cache_key == cache_key
        and (now - _voices_cache_ts) < _VOICES_CACHE_TTL_SECS
    ):
        return web.json_response({"voices": _voices_cache})

    aws_bin = await asyncio.to_thread(resolve_polly_cli)
    if aws_bin is None:
        # Polly voice listing needs the AWS CLI, which is optional (the
        # default system provider works without it). Resolution goes through
        # the deploy engine's shared well-known-dirs resolver, so a gateway
        # running under launchd with a minimal PATH still finds a Homebrew /
        # official-pkg install. When the CLI genuinely is not
        # installed, degrade to an empty list instead of a 500 + traceback.
        # Not cached, so the list recovers as soon as `aws` becomes
        # resolvable. The probe runs in a thread so a wedged network mount
        # on PATH cannot stall the event loop.
        logger.info("aws CLI not resolvable — returning empty voices list")
        return web.json_response({"voices": []})

    cmd = [aws_bin, "polly", "describe-voices", "--output", "json"]
    if profile:
        cmd += ["--profile", profile]
    if region:
        cmd += ["--region", region]

    proc = None
    try:
        # A Python-based `aws` (aws-cli v1) must not import the gateway's own
        # interpreter packages, so the launcher's Python settings stay behind.
        env = without_python_env()
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=15)
        if proc.returncode != 0:
            err = stderr.decode().strip()
            logger.error("describe-voices failed: %s", err)
            return web.json_response({"error": "Failed to retrieve voices"}, status=502)

        data = json.loads(stdout)
        voices = [
            {
                "id": v["Id"],
                "name": v["Name"],
                "language": v["LanguageName"],
                "languageCode": v["LanguageCode"],
                "gender": v["Gender"],
                "engines": v["SupportedEngines"],
            }
            for v in data.get("Voices", [])
        ]
        voices.sort(key=lambda v: (v["languageCode"], v["name"]))
        _voices_cache = voices
        _voices_cache_ts = now
        _voices_cache_key = cache_key
        return web.json_response({"voices": voices})
    except asyncio.CancelledError:
        # A torn-down request must not leave the aws child running with no owner.
        if proc is not None:
            await platform_compat.kill_and_reap(proc)
        raise
    except asyncio.TimeoutError:
        assert proc is not None  # only the wait under wait_for can time out
        # The whole tree: a Windows ``aws.cmd`` launcher's CLI child holds the pipes.
        await platform_compat.kill_and_reap(proc)
        return web.json_response({"error": "timeout"}, status=504)
    except FileNotFoundError:
        # Defense-in-depth behind the which() guard above: exec can still
        # fail with ENOENT — the binary was removed between the check and
        # the spawn, or `aws` is a script whose interpreter is missing.
        # Same graceful degrade as the guard, with the exception logged so
        # the non-PATH causes stay diagnosable.
        logger.info(
            "aws CLI could not be executed — returning empty voices list",
            exc_info=True,
        )
        return web.json_response({"voices": []})
    except Exception:
        logger.exception("describe-voices error")
        return web.json_response({"error": "Failed to retrieve voices"}, status=500)
