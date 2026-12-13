"""Opt-in, bounded image generation through OpenAI-compatible image endpoints.

Not an image-edit/video adapter. Only explicitly configured image-generation
models can use this tool, with the same Crew approval and workspace sandbox as
other native tools. A returned URL is NEVER fetched (no credential leakage/SSRF).
"""
from __future__ import annotations

import base64
import binascii
import json
import urllib.request
from typing import Any, Callable

from ...resource_contracts import ModelSpec, ProviderSpec
from ...config import KiroByoConfig
from ...providers.http_sse import standard_json_headers
from ...providers.base import ProviderError
from ...sandbox import WorkspaceSandboxBackend
from ...specialized_transport import specialist_endpoint, read_json_response
from ...specialist_router import specialist_candidates, choose_task_specialist
from ...runtime.workspace_artifacts import WorkspaceArtifactError, media_output_scope, save_generated_artifact


class ImageGenerationError(RuntimeError):
    pass


# Do not assume all providers' image endpoints follow the OpenAI wire format.
_IMAGE_ADAPTERS = frozenset({"openai-compatible", "openai-chat-completions"})
_IMAGE_SIZES = frozenset({"auto", "512x512", "1024x1024", "1024x1536", "1536x1024"})
_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_MAX_RESPONSE_BYTES = 12 * 1024 * 1024


def image_models(config: KiroByoConfig) -> list[tuple[ProviderSpec, ModelSpec]]:
    """Only candidates backed by an implemented image_generation wire protocol."""
    return specialist_candidates(config, "image_generation")


def has_image_models(config: KiroByoConfig) -> bool:
    return bool(image_models(config))


def _image_endpoint(provider: ProviderSpec) -> str:
    try:
        return specialist_endpoint(provider, "images/generations")
    except ProviderError as exc:
        raise ImageGenerationError("invalid configured specialist endpoint") from exc


def _image_bytes(data: dict[str, Any]) -> tuple[bytes, str]:
    images = data.get("data")
    if not isinstance(images, list) or len(images) != 1 or not isinstance(images[0], dict):
        raise ImageGenerationError("image response must contain exactly one image")
    encoded = images[0].get("b64_json")
    if not isinstance(encoded, str) or len(encoded) > ((_MAX_IMAGE_BYTES + 2) // 3) * 4 + 16:
        raise ImageGenerationError("image response missing bounded b64_json (URL outputs not supported)")
    try:
        binary = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ImageGenerationError("invalid image base64") from exc
    if not binary or len(binary) > _MAX_IMAGE_BYTES:
        raise ImageGenerationError("image exceeds 8 MiB or is empty")
    if binary.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif binary.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif binary.startswith(b"RIFF") and binary[8:12] == b"WEBP":
        ext = "webp"
    else:
        raise ImageGenerationError("unsupported image format (expected PNG/JPEG/WebP)")
    return binary, ext


def generate_image(config: KiroByoConfig, sandbox: WorkspaceSandboxBackend, prompt: str, *,
                   model: str = "", size: str = "1024x1024", pack: str = "", policy: str = "",
                   opener: Callable[..., Any] | None = None) -> dict[str, Any]:
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
        raise ImageGenerationError("prompt must contain 1-4000 characters")
    if not isinstance(size, str) or size not in _IMAGE_SIZES:
        raise ImageGenerationError("unsupported image size")
    options = image_models(config)
    if not options:
        raise ImageGenerationError("no eligible configured image generation model")
    try:
        provider, spec, choice = choose_task_specialist(config, "image_generation", model=model, pack=pack, policy=policy)
    except (ValueError, RuntimeError) as exc:
        raise ImageGenerationError("no eligible configured image generation model or policy") from exc
    # Fail closed before any billable API operation when the workspace cannot
    # be written under native policy.
    try:
        media_output_scope(sandbox)
    except WorkspaceArtifactError as exc:
        raise ImageGenerationError(str(exc)) from exc
    headers = standard_json_headers(provider)
    headers["Accept"] = "application/json"
    request = urllib.request.Request(
        _image_endpoint(provider),
        json.dumps({"model": spec.wire_model_id, "prompt": prompt,
                    "size": size, "n": 1}, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST",
    )
    payload = read_json_response(
        request, timeout=min(120.0, max(2.0, provider.timeout_seconds)),
        max_bytes=_MAX_RESPONSE_BYTES, label="image", error_type=ImageGenerationError, opener=opener, health_provider=provider,
    )
    data, extension = _image_bytes(payload)
    del payload  # release encoded media before disk commit
    # Shared generated-artifact policy; provider names/URLs never become filenames.
    try:
        destination, digest = save_generated_artifact(
            sandbox, "image", extension, data, max_bytes=_MAX_IMAGE_BYTES,
        )
    except WorkspaceArtifactError as exc:
        raise ImageGenerationError(str(exc)) from exc
    return {"model": spec.key, "path": str(destination),
            "format": extension, "bytes": len(data), "sha256": digest,
            "integrity_check": "sha256_verified", "images": 1, **choice}
