"""Adapt external speech sessions to the existing audited speech-session driver."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig


async def run_codex_session(
    ws: web.WebSocketResponse,
    cfg: KiroCrewConfig,
    request: web.Request,
    caller: str,
) -> None:
    """Keep the normal caps, redaction, endpointing, and audit trail for Codex."""
    from kiro_crew.dashboard import stt_stream
    from kiro_crew.stt.codex import CODE_UNAVAILABLE, SESSION_ERROR_CODES, StreamingSession

    with stt_stream._audited_setup(caller):
        session = StreamingSession()
        endpointer = stt_stream._build_endpointer(ws, cfg, request)
    await stt_stream._drive_helper_session(
        ws,
        caller,
        session,
        endpointer,
        start_failure_code=lambda: session.failure.code if session.failure else CODE_UNAVAILABLE,
        label="codex",
        relayed_codes=stt_stream.RELAYED_SESSION_ERROR_CODES | SESSION_ERROR_CODES,
    )


async def run_openai_compatible_session(
    ws: web.WebSocketResponse,
    cfg: KiroCrewConfig,
    request: web.Request,
    caller: str,
) -> None:
    """Drive an OpenAI-compatible Realtime socket with core's caps, redaction and audit."""
    from kiro_crew.dashboard import stt_stream
    from kiro_crew.stt.openai_compat import CODE_FAILED, SESSION_ERROR_CODES, StreamingSession

    with stt_stream._audited_setup(caller):
        session = StreamingSession(cfg.stt)
        endpointer = stt_stream._build_endpointer(ws, cfg, request)
    await stt_stream._drive_helper_session(
        ws,
        caller,
        session,
        endpointer,
        start_failure_code=lambda: session.failure_code or CODE_FAILED,
        label="openai_compatible",
        relayed_codes=stt_stream.RELAYED_SESSION_ERROR_CODES | SESSION_ERROR_CODES,
    )


async def _run_registered_session(
    ws: web.WebSocketResponse,
    cfg: KiroCrewConfig,
    request: web.Request,
    caller: str,
) -> None:
    """Drive an edition provider with the same redaction, caps, endpointing and audit."""
    from kiro_crew import speech_providers
    from kiro_crew.dashboard import stt_stream
    from kiro_crew.transcribe import CODE_PROVIDER_UNAVAILABLE

    with stt_stream._audited_setup(caller):
        provider = speech_providers.stt_provider(cfg.stt.provider)
        if provider is None or not speech_providers.streams(provider):
            raise RuntimeError(f"STT provider {cfg.stt.provider!r} cannot stream")
        endpointer = stt_stream._build_endpointer(ws, cfg, request)
        session = provider.open_stream(cfg.stt)

    async def refusal() -> tuple[str, str] | None:
        """Why the provider cannot run now and the account it asks for, each ``""`` when
        it names none. None when it can run, or when its check failed: only an answered
        one is a prerequisite."""
        status = await speech_providers.check_status(provider, cfg.stt)
        if status.available or status.error:
            return None
        return status.reason or "", status.action.label if status.action is not None else ""

    await stt_stream._drive_helper_session(
        ws,
        caller,
        session,
        endpointer,
        start_failure_code=lambda: stt_stream._CODE_SESSION_FAILED,
        label=f"STT provider {cfg.stt.provider!r}",
        capped=not speech_providers.owns_session_limit(provider),
        relayed_codes=stt_stream.RELAYED_SESSION_ERROR_CODES | {CODE_PROVIDER_UNAVAILABLE},
        refusal=refusal,
    )
