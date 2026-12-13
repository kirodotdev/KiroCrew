"""Approval-gated configured speech protocols; no guessed vendor wire formats.

Uses the same task-specific, Type-weighted specialist selection as images/ASR.
A partial/failed paid response is never silently retried or replayed. No URL
fetches, filesystem reads, streaming playback or background jobs.
"""
from __future__ import annotations

from contextlib import closing
import base64
import binascii
import json
import re
import urllib.request
from typing import Any, Callable

from ...resource_contracts import ModelSpec, ProviderSpec
from ...config import KiroByoConfig
from ...providers.base import ProviderError
from ...providers.http_sse import standard_json_headers
from ...sandbox import WorkspaceSandboxBackend
from ...specialist_router import specialist_candidates, choose_task_specialist
from ...specialized_transport import specialist_endpoint, iter_binary_response, read_json_response
from ...runtime.workspace_artifacts import WorkspaceArtifactError, media_output_scope, save_generated_artifact_chunks


class SpeechSynthesisError(RuntimeError):
    pass


_FORMATS = {"mp3": "audio/mpeg", "wav": "audio/wav"}
_MAX_BYTES = 8 * 1024 * 1024
_MAX_CHAT_REPLY = ((_MAX_BYTES + 2) // 3) * 4 + 65536


def speech_models(config: KiroByoConfig) -> list[tuple[ProviderSpec, ModelSpec]]:
    """Require a declared TTS task and an implemented per-model wire protocol."""
    return specialist_candidates(config, "speech_synthesis")


def has_speech_models(config: KiroByoConfig) -> bool:
    return bool(speech_models(config))



def _chat_assistant_audio(provider: ProviderSpec, spec: ModelSpec, text: str,
                          voice: str, format: str, *, opener: Callable[..., Any] | None) -> bytes:
    """Non-streaming Chat Completions TTS with assistant text + audio object.

    Unlike multimodal LLM audio generation, this protocol synthesizes the
    assistant message as spoken text. Only explicitly bound models may use it.
    """
    # The shared endpoint builder validates the configured URL, API prefix,
    # credentials in URL and scheme. Keep its original resource allowlist.
    endpoint = specialist_endpoint(provider, "audio/speech")
    endpoint = endpoint[:-len("audio/speech")] + "chat/completions"
    payload = {"model": spec.wire_model_id, "stream": False,
               "messages": [{"role": "assistant", "content": text}],
               "audio": {"format": format, **({"voice": voice} if voice else {})}}
    request = urllib.request.Request(
        endpoint, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={**standard_json_headers(provider), "Accept": "application/json"}, method="POST",
    )
    result = read_json_response(
        request, timeout=min(120.0, max(2.0, provider.timeout_seconds)),
        max_bytes=_MAX_CHAT_REPLY, label="chat speech", error_type=SpeechSynthesisError, opener=opener, health_provider=provider,
    )
    choices = result.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise SpeechSynthesisError("chat speech response must contain exactly one choice")
    row = choices[0]
    message = row.get("message")
    if (row.get("finish_reason") != "stop" or not isinstance(message, dict)
            or message.get("role") != "assistant" or not isinstance(message.get("audio"), dict)):
        raise SpeechSynthesisError("chat speech response did not finish with assistant audio")
    encoded = message["audio"].get("data")
    if not isinstance(encoded, str) or len(encoded) > ((_MAX_BYTES + 2) // 3) * 4 + 16:
        raise SpeechSynthesisError("chat speech response has missing or oversized audio data")
    try:
        return base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise SpeechSynthesisError("chat speech response contains invalid audio base64") from exc


def synthesize_speech(config: KiroByoConfig, sandbox: WorkspaceSandboxBackend, text: str, *,
                      model: str = "", voice: str = "", format: str = "mp3",
                      pack: str = "", policy: str = "",
                      opener: Callable[..., Any] | None = None) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        raise SpeechSynthesisError("text must contain 1-2000 characters")
    if not isinstance(voice, str) or (voice and not re.fullmatch(r"[\w-]{1,64}", voice)):
        raise SpeechSynthesisError("invalid TTS voice identifier")
    if format not in _FORMATS:
        raise SpeechSynthesisError("unsupported TTS output format")
    try:
        provider, spec, choice = choose_task_specialist(config, "speech_synthesis",
                                                         model=model, pack=pack, policy=policy,
                                                         required_protocol="" if voice else "chat_assistant_audio")
    except (ValueError, RuntimeError) as exc:
        if not voice:
            raise SpeechSynthesisError("no eligible speech model with server-default voice; provide a supported voice ID") from exc
        raise SpeechSynthesisError("no eligible configured speech model or policy") from exc
    if not voice and choice["execution_protocol"] != "chat_assistant_audio":
        raise SpeechSynthesisError("selected speech protocol requires a configured voice ID; provide one supported by the deployment")
    try:
        media_output_scope(sandbox)
        endpoint = specialist_endpoint(provider, "audio/speech")
    except (WorkspaceArtifactError, ProviderError) as exc:
        raise SpeechSynthesisError("invalid TTS workspace or endpoint") from exc
    def validate_audio(prefix: bytes, size: int) -> None:
        if format == "wav":
            valid = size >= 44 and prefix.startswith(b"RIFF") and prefix[8:12] == b"WAVE"
        else:
            valid = size >= 32 and (prefix.startswith(b"ID3") or (prefix[0] == 0xff and prefix[1] & 0xe0 == 0xe0))
        if not valid:
            raise SpeechSynthesisError("speech endpoint did not return expected audio bytes")

    try:
        if choice["execution_protocol"] == "chat_assistant_audio":
            audio = _chat_assistant_audio(provider, spec, text, voice, format, opener=opener)
            destination, digest, size = save_generated_artifact_chunks(
                sandbox, "speech", format, (audio,), max_bytes=_MAX_BYTES, validate_prefix=validate_audio)
        else:
            request = urllib.request.Request(
                endpoint,
                json.dumps({"model": spec.wire_model_id, "input": text, "voice": voice,
                            "response_format": format}, ensure_ascii=False).encode("utf-8"),
                headers={**standard_json_headers(provider), "Accept": _FORMATS[format]}, method="POST",
            )
            with closing(iter_binary_response(request, timeout=min(120.0, max(2.0, provider.timeout_seconds)),
                         max_bytes=_MAX_BYTES, label="speech", error_type=SpeechSynthesisError,
                         opener=opener, health_provider=provider)) as chunks:
                destination, digest, size = save_generated_artifact_chunks(
                    sandbox, "speech", format, chunks, max_bytes=_MAX_BYTES, validate_prefix=validate_audio)
    except WorkspaceArtifactError as exc:
        raise SpeechSynthesisError(str(exc)) from exc
    return {"model": spec.key, "path": str(destination), "format": format,
            "bytes": size, "sha256": digest, "integrity_check": "sha256_verified",
            "voice": voice, **choice}
