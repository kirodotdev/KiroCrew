"""Only implemented specialist wire IDs; never grants execution or paid calls."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

MAX_INLINE_CHARS = 5 * 1024 * 1024  # encoded ASCII, aligned with Crew inline budget
MAX_INLINE_IMAGES = 2
INLINE_IMAGE_MIMES = frozenset(("image/png", "image/jpeg", "image/webp"))
IMAGE_TOKEN_ALLOWANCE = 4096  # local conservative allowance, not provider accounting
Image = tuple[str, str]
# Native read allowlist; MCP result admission separately allows images and WAV/FLAC.
NATIVE_MEDIA_TYPES = {**dict.fromkeys(INLINE_IMAGE_MIMES, "image"),
                      "application/pdf": "document", "audio/wav": "audio",
                      "audio/flac": "audio", "video/mp4": "video"}
NON_IMAGE_TOKEN_ALLOWANCE = 16384  # local admission estimate, not provider accounting


def media_token_allowance(mime: str) -> int:
    return IMAGE_TOKEN_ALLOWANCE if mime in INLINE_IMAGE_MIMES else NON_IMAGE_TOKEN_ALLOWANCE



# Stable, BYO-owned synchronous relay contract. Not an industry standard and
# never inferred from a model name or ordinary OpenAI-compatible endpoint.
MEDIA_GATEWAY = "byo_media_v1"
MEDIA_JSON = "media_json_v1"
MEDIA_TASKS = {
    "image_edit": (frozenset({"text", "image"}), frozenset({"image"}), "png"),
    "music_generation": (frozenset({"text"}), frozenset({"audio"}), "wav"),
    "audio_generation": (frozenset({"text"}), frozenset({"audio"}), "wav"),
    "video_edit": (frozenset({"text", "video"}), frozenset({"video"}), "mp4"),
    "world_generation": (frozenset({"text"}), frozenset({"spatial", "file"}), "glb"),
}
MEDIA_PROTOCOLS = frozenset({MEDIA_GATEWAY, MEDIA_JSON, "openai_images_edits"})

IMPLEMENTED_TASK_PROTOCOLS: dict[str, frozenset[str]] = {
    "image_generation": frozenset({"openai_images_generations"}),
    "transcription": frozenset({"openai_audio_transcriptions"}),
    "speech_synthesis": frozenset({"openai_audio_speech", "chat_assistant_audio"}),
    "video_generation": frozenset({"openai_videos_async", "openai_videos_async_json", "cmr_videos_async"}),
    "embedding": frozenset({"openai_embeddings"}),
    "rerank": frozenset({"openai_rerank", "cohere_rerank_v2"}),
    **{task: frozenset({MEDIA_GATEWAY, MEDIA_JSON}) for task in MEDIA_TASKS},
    "image_edit": MEDIA_PROTOCOLS,
}
SPECIALIST_TASKS = tuple(IMPLEMENTED_TASK_PROTOCOLS)


# Connection-owned, synchronous JSON POST mapping. No arbitrary URL, headers,
# expressions, constants, polling or remote asset downloads. Immutable after load.
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_RESOURCE = re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+){0,7}")


@dataclass(frozen=True)
class MediaJsonRoute:
    resource: str
    fields: tuple[tuple[str, str], ...]
    response: str | tuple[str | int, ...]


def valid_media_resource(resource: Any) -> bool:
    return isinstance(resource, str) and len(resource) <= 160 and bool(_RESOURCE.fullmatch(resource))


def parse_media_json_routes(raw: Any) -> tuple[tuple[str, MediaJsonRoute], ...]:
    if not isinstance(raw, dict) or len(raw) > len(MEDIA_TASKS):
        raise ValueError("media_json_routes must map supported media tasks to declarations")
    result = []
    for task, route in raw.items():
        if task not in MEDIA_TASKS or not isinstance(route, dict) or set(route) != {"resource", "fields", "response"}:
            raise ValueError("invalid media JSON route declaration")
        resource, fields, response = (route[k] for k in ("resource", "fields", "response"))
        if not valid_media_resource(resource):
            raise ValueError("invalid relative media JSON resource")
        required = {"model", "prompt"}
        if task in {"image_edit", "video_edit"}:
            required.add("source_base64")
        allowed = required | {"output_format"}
        if "source_base64" in required:
            allowed |= {"source_mime", "source_sha256"}
        if (not isinstance(fields, dict) or not required <= fields.keys() <= allowed
                or not all(isinstance(v, str) and _FIELD.fullmatch(v) for v in fields.values())
                or len(set(fields.values())) != len(fields)):
            raise ValueError("invalid media JSON request fields")
        if response != "binary":
            if (not isinstance(response, list) or not 1 <= len(response) <= 6
                    or not all((isinstance(x, str) and _FIELD.fullmatch(x)) or
                               (type(x) is int and 0 <= x <= 31) for x in response)):
                raise ValueError("invalid media JSON response path")
            response = tuple(response)
        result.append((task, MediaJsonRoute(resource, tuple(sorted(fields.items())), response)))
    return tuple(sorted(result))


def bound_media_json_routes(raw: Any, revision: str) -> tuple[tuple[tuple[str, MediaJsonRoute], ...], str]:
    """An invalid or stale optional declaration cannot disable ordinary chat."""
    if raw is None:
        return (), "not_configured"
    if not isinstance(raw, dict) or set(raw) != {"connection_revision", "routes"}:
        return (), "invalid"
    if not re.fullmatch(r"[0-9a-f]{24}", revision) or raw["connection_revision"] != revision:
        return (), "stale"
    try:
        routes = parse_media_json_routes(raw["routes"])
    except ValueError:
        return (), "invalid"
    return routes, "configured" if routes else "not_configured"
