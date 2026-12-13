"""Bounded inline media from approved tools, scoped to the next model round only.

Legacy image-named carriers are retained for compatibility. MCP dispatch can
admit bounded inline image and WAV/FLAC audio; other native media are accepted
solely from the bounded native read path.

No file/URI dereference, new permission path, persistent media cache or
synthetic user messages. Crew's existing tool approval remains authoritative.
"""
from __future__ import annotations

import base64
import binascii
from typing import Any

from ..cardinal.media_contracts import (MAX_INLINE_CHARS, MAX_INLINE_IMAGES, INLINE_IMAGE_MIMES,
    IMAGE_TOKEN_ALLOWANCE, NON_IMAGE_TOKEN_ALLOWANCE, Image, NATIVE_MEDIA_TYPES, media_token_allowance)


def native_media_payload(mime: str, raw: bytes) -> tuple[Image, ...]:
    """Only called after native read's workspace and format checks."""
    if mime not in NATIVE_MEDIA_TYPES or not raw or len(raw) > MAX_INLINE_CHARS // 4 * 3:
        return ()
    encoded = base64.b64encode(raw).decode("ascii")
    if mime in INLINE_IMAGE_MIMES:
        return inline_images({"content": [{"type": "image", "mimeType": mime, "data": encoded}]})
    return ((mime, encoded),)


def inline_images(result: Any) -> tuple[Image, ...]:
    """Compatibility image-only projection."""
    return inline_media(result, allow_audio=False)


def inline_media(result: Any, *, allow_audio: bool = True) -> tuple[Image, ...]:
    """Bounded MCP media only; never dereference a URI or infer a MIME."""
    if not isinstance(result, dict) or result.get("isError") is True:
        return ()
    content = result.get("content")
    if not isinstance(content, list):
        return ()
    images: list[Image] = []
    remaining = MAX_INLINE_CHARS
    for block in content:
        if len(images) >= MAX_INLINE_IMAGES:
            break
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        mime, data = block.get("mimeType"), block.get("data")
        if not isinstance(mime, str) or not isinstance(data, str):
            continue
        if not (kind == "image" and mime in INLINE_IMAGE_MIMES
                or allow_audio and kind == "audio" and mime in {"audio/wav", "audio/flac"}):
            continue
        if not data or len(data) > remaining or len(data) % 4:
            continue
        # Validate without allocating another complete image. Only the final
        # chunk can contain padding; reject malformed internal padding.
        try:
            head = base64.b64decode(data[:32], validate=True)
            valid_magic = ((mime == "image/png" and head.startswith(b"\x89PNG\r\n\x1a\n"))
                           or (mime == "image/jpeg" and head.startswith(b"\xff\xd8\xff"))
                           or (mime == "image/webp" and head[:4] == b"RIFF" and head[8:12] == b"WEBP")
                           or (mime == "audio/wav" and head[:4] == b"RIFF" and head[8:12] == b"WAVE")
                           or (mime == "audio/flac" and head.startswith(b"fLaC")))
            if not valid_magic:
                continue
            for offset in range(0, len(data), 65536):
                chunk = data[offset:offset + 65536]
                if offset + len(chunk) < len(data) and "=" in chunk:
                    raise ValueError("premature padding")
                base64.b64decode(chunk, validate=True)
        except (ValueError, binascii.Error):
            continue
        images.append((mime, data))
        remaining -= len(data)
    return tuple(images)


class InlineResult(str):
    """Transient carrier from approved dispatch to batch; never persisted."""
    def __new__(cls, text: str, images: tuple[Image, ...]):
        value = super().__new__(cls, text)
        value.images = images
        return value


def _scope(provider: Any, model: Any, role: str, mime: str) -> tuple[str, str] | None:
    kind = NATIVE_MEDIA_TYPES.get(mime)
    modalities = getattr(model, "input_modalities", None) or ()
    if not kind or ("file" if kind == "document" else kind) not in modalities or getattr(model, "tool_use", None) is False:
        return None
    from ..providers.transport_binding import _effective_provider
    from ..models.deployment_binding import continuation_binding
    try:
        transport = _effective_provider(provider, model).type
        binding = continuation_binding(provider, model, transport)
    except (AttributeError, ValueError, RuntimeError):
        return None
    if transport in {"gemini-interactions", "gemini-generate-content"}:
        # Documented native multimodal function-result support starts at Gemini 3.
        # Do not guess support for unrelated or unknown deployments.
        import re
        if not re.match(r"gemini-[34](?:[.\-]|$)", str(getattr(model, "wire_model_id", "")).removeprefix("models/")):
            return None
    elif kind != "image" or transport not in {"openai-responses", "anthropic-messages"}:
        return None
    return (role, binding)


def stage_images(session: Any, call_id: str, result: str, provider: Any, model: Any, role: str) -> str:
    if not isinstance(result, InlineResult):
        return result
    text = str(result)
    pending = getattr(session, "pending_mcp_images", None)
    if pending is None or not getattr(session, "active_turn_id", ""):
        return text + "\nInline media not forwarded: no active turn."
    used = sum(len(data) for _, _, images in pending.values() for _, data in images)
    count = sum(len(images) for _, _, images in pending.values())
    kept = []
    scope = None
    unsupported = False
    omitted_budget = False
    for mime, data in result.images:
        candidate = _scope(provider, model, role, mime)
        if candidate is None:
            unsupported = True
            continue
        if count >= MAX_INLINE_IMAGES or used + len(data) > MAX_INLINE_CHARS:
            omitted_budget = True
            continue
        scope = candidate
        kept.append((mime, data)); used += len(data); count += 1
    if kept:
        pending[call_id] = (session.active_turn_id, scope, tuple(kept))
    if unsupported:
        text += "\nInline media not forwarded in whole or part: model/transport has no enabled native path for this MIME."
    if omitted_budget:
        text += "\nSome inline media omitted by the per-round media budget."
    return text + ("\nInline media is available only to the next matching model round." if kept else "")


def consume_images(session: Any, messages: list[dict[str, Any]], provider: Any, model: Any, role: str, tools: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    pending = getattr(session, "pending_mcp_images", None)
    if not pending:
        return messages
    staged = dict(pending)
    pending.clear()  # single use even on fallback, errors, or a missing result
    if session.cancel_event.is_set() or session.steer_event.is_set():
        return messages
    # Only attach to the current trailing tool batch, never an old call id.
    start = len(messages)
    while start and messages[start - 1].get("role") == "tool":
        start -= 1
    if start == len(messages):
        return messages
    from ..cardinal.cardinal_context import configured_context_limit, effective_context_window
    from ..cardinal.context_budget import context_input_budget, _token_estimate
    window = effective_context_window(getattr(model, "context_window", None), configured_context_limit())
    remaining = MAX_INLINE_IMAGES
    tokens = None
    if window:
        budget = context_input_budget(window, getattr(model, "max_output_tokens", None))
        used = 16 + _token_estimate(tools or []) + sum(8 + _token_estimate(row) for row in messages)
        tokens = max(0, budget - used - 64)
    out = list(messages)
    for index in range(start, len(out)):
        row = out[index]
        entry = staged.get(row.get("tool_call_id"))
        if not entry or entry[0] != session.active_turn_id:
            continue
        images = []
        omitted_budget = False
        omitted_scope = False
        for mime, data in entry[2]:
            if _scope(provider, model, role, mime) != entry[1]:
                omitted_scope = True
                continue
            charge = media_token_allowance(mime)
            # Unknown context window cannot admit new non-image modalities.
            if not remaining or (tokens is None and mime not in INLINE_IMAGE_MIMES) or (tokens is not None and tokens < charge):
                omitted_budget = True
                continue
            images.append((mime, data)); remaining -= 1
            if tokens is not None:
                tokens -= charge
        if images:
            out[index] = {**row, "_kiro_inline_mcp_images": tuple(images)}
        if omitted_scope:
            out[index] = {**out[index], "content": str(row.get("content") or "") + "\nInline media not forwarded in whole or part: model/transport binding changed."}
        if omitted_budget:
            out[index] = {**out[index], "content": str(out[index].get("content") or "") + "\nInline media omitted in whole or part due to the model context budget."}
    return out
