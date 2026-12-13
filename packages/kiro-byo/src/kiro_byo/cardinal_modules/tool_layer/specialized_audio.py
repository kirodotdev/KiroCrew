"""Opt-in, workspace-scoped speech-to-text via compatible multipart ASR endpoints.

No realtime transport, TTS, implicit audio upload, or automatic API probing.
The caller must pass Crew tool approval before executing this paid upload.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
import urllib.request
from pathlib import Path
from typing import Any, Callable

from ...resource_contracts import ModelSpec, ProviderSpec
from ...config import KiroByoConfig
from ...providers.http_sse import standard_json_headers
from ...providers.base import ProviderError
from ...sandbox import WorkspaceSandboxBackend, SandboxError
from ...specialized_transport import specialist_endpoint, read_json_response
from ...specialist_router import specialist_candidates, choose_task_specialist


class TranscriptionError(RuntimeError):
    pass


_AUDIO_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac",
                ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".ogg": "audio/ogg",
                ".webm": "audio/webm"}
_MAX_AUDIO = 12 * 1024 * 1024
_MAX_REPLY = 128 * 1024


def transcription_models(config: KiroByoConfig) -> list[tuple[ProviderSpec, ModelSpec]]:
    """Only candidates backed by an implemented transcription wire protocol."""
    return specialist_candidates(config, "transcription")


def has_transcription_models(config: KiroByoConfig) -> bool:
    return bool(transcription_models(config))


def audio_input(sandbox: WorkspaceSandboxBackend, file_path: str, *,
                inspect_only: bool = False) -> tuple[Path, bytes]:
    """Inspect an audio file; read its content only for the approved execution."""
    if not isinstance(file_path, str) or not file_path.strip():
        raise TranscriptionError("audio file path is required")
    try:
        path = sandbox.resolve_read_path(file_path)
        path.relative_to(sandbox.root)  # no implicit access to other allowed roots
        if path.suffix.lower() not in _AUDIO_TYPES:
            raise TranscriptionError("unsupported audio file extension")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_AUDIO:
                raise TranscriptionError("audio must be a regular file of at most 12 MiB")
            if inspect_only:
                return path, b""
            data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise TranscriptionError("audio size changed during read")
        return path, data
    except (SandboxError, ValueError, OSError) as exc:
        raise TranscriptionError("audio must be an accessible file inside the workspace") from exc


def _endpoint(provider: ProviderSpec) -> str:
    try:
        return specialist_endpoint(provider, "audio/transcriptions")
    except ProviderError as exc:
        raise TranscriptionError("invalid configured specialist endpoint") from exc


def _multipart_audio_body(boundary: str, model_id: str, suffix: str, language: str, data: bytes) -> bytes:
    def field(name: str, value: str) -> bytes:
        return (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n').encode()
    # Fixed upload filename: do not disclose the user's local path to the provider.
    file_part = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio{suffix}"\r\n'
                 f'Content-Type: {_AUDIO_TYPES[suffix]}\r\n\r\n').encode()
    parts = [field("model", model_id), field("response_format", "json")]
    if language:
        parts.append(field("language", language.lower()))
    parts.extend((file_part, data, f"\r\n--{boundary}--\r\n".encode()))
    return b"".join(parts)


def transcribe_audio(config: KiroByoConfig, sandbox: WorkspaceSandboxBackend, file_path: str, *,
                     model: str = "", language: str = "", expected_sha256: str = "",
                     pack: str = "", policy: str = "", opener: Callable[..., Any] | None = None) -> dict[str, Any]:
    if not isinstance(language, str) or (language and not re.fullmatch(r"[a-zA-Z]{2,3}", language)):
        raise TranscriptionError("language must be a 2-3 letter code")
    if not isinstance(expected_sha256, str) or (expected_sha256 and
            not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)):
        raise TranscriptionError("expected_sha256 must be a lowercase SHA-256 digest")
    options = transcription_models(config)
    if not options:
        raise TranscriptionError("no eligible configured audio transcription model")
    try:
        provider, spec, choice = choose_task_specialist(config, "transcription", model=model, pack=pack, policy=policy)
    except (ValueError, RuntimeError) as exc:
        raise TranscriptionError("no eligible configured audio transcription model or policy") from exc
    path, data = audio_input(sandbox, file_path)
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 and digest != expected_sha256:
        raise TranscriptionError("audio content SHA-256 mismatch; no transcription request sent")
    boundary = "byo" + secrets.token_hex(16)
    body = _multipart_audio_body(boundary, spec.wire_model_id, path.suffix.lower(), language, data)
    del data  # no need to retain the raw audio during the provider request
    headers = standard_json_headers(provider)
    headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    headers["Accept"] = "application/json"
    request = urllib.request.Request(_endpoint(provider), body, headers=headers, method="POST")
    payload = read_json_response(
        request, timeout=min(120.0, max(2.0, provider.timeout_seconds)),
        max_bytes=_MAX_REPLY, label="transcription", error_type=TranscriptionError, opener=opener, health_provider=provider,
    )
    transcript = payload.get("text") if isinstance(payload, dict) and "error" not in payload else None
    if not isinstance(transcript, str) or not transcript.strip() or len(transcript) > 16000:
        raise TranscriptionError("transcription response missing bounded text")
    return {"model": spec.key, "file": sandbox.relative_display(path), "text": transcript,
            "audio_sha256": digest, "integrity_check": "sha256_verified" if expected_sha256 else "read_unpinned",
            **choice}
