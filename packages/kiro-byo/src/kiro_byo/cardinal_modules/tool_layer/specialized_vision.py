"""Workspace image understanding through the existing Chat Transport Registry.

No new protocol, image model or OCR runtime. Only configured vision-chat
models with a known image wire shape are eligible. This is a separately Crew-
authorized, potentially paid call; returned text is not accuracy-certified.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Callable

from ...resource_contracts import ModelSpec, ProviderSpec
from ...config import KiroByoConfig
from ...cardinal.cardinal_capability import iter_chat_specialists
from ...providers.base import ProviderInterrupted
from ...sandbox import SandboxError, WorkspaceSandboxBackend
from ...specialist_router import choose_specialist
from ...specialized_media_reference import _dimensions, MediaReferenceError


class VisionError(ValueError):
    pass


_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_MAX_IMAGE = 8 * 1024 * 1024
_MAX_RESPONSE = 16000


def vision_candidates(config: KiroByoConfig) -> list[tuple[ProviderSpec, ModelSpec]]:
    return list(iter_chat_specialists(config, 'vision'))


def image_input(sandbox: WorkspaceSandboxBackend, source: str, *, inspect_only: bool = False) -> tuple[str, bytes, str, str]:
    """Read one workspace image; reject escapes, redirects and oversized files."""
    if not isinstance(source, str) or not source or len(source) > 2048:
        raise VisionError("image path must be a nonempty workspace path")
    try:
        literal = Path(source).expanduser()
        if not literal.is_absolute():
            literal = sandbox.root / literal
        if literal.is_symlink() or (hasattr(literal, "is_junction") and literal.is_junction()):
            raise VisionError("linked image paths are not allowed")
        path = sandbox.resolve_read_path(source)
        path.relative_to(sandbox.root)
        mime = _MIME.get(path.suffix.lower())
        if not mime:
            raise VisionError("only PNG, JPEG and WebP image files are supported")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_IMAGE:
                raise VisionError("image must be a regular file of at most 8 MiB")
            if inspect_only:
                return sandbox.relative_display(path), b"", mime, ""
            data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise VisionError("image size changed during read")
        ext = "jpg" if path.suffix.lower() == ".jpeg" else path.suffix.lower()[1:]
        width, height = _dimensions(data, ext)
        if min(width, height) < 1 or max(width, height) > 16384:
            raise VisionError("image dimensions are outside supported bounds")
        return sandbox.relative_display(path), data, mime, hashlib.sha256(data).hexdigest()
    except (SandboxError, OSError, MediaReferenceError) as exc:
        raise VisionError("image could not be safely read from the workspace") from exc
    except ValueError as exc:
        if isinstance(exc, VisionError):
            raise
        raise VisionError("image must be inside the workspace") from exc


def analyze_image(config: KiroByoConfig, sandbox: WorkspaceSandboxBackend, file_path: str, *,
                  prompt: str = "Describe the image.", mode: str = "describe", model: str = "",
                  expected_sha256: str = "", pack: str = "", policy: str = "",
                  should_interrupt: Callable[[], bool] | None = None) -> dict:
    """One paid, non-streamed image analysis; no implicit fallback or retries."""
    if mode not in {"describe", "ocr"} or not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 4000:
        raise VisionError("invalid image analysis mode or prompt")
    if not isinstance(model, str) or len(model) > 200:
        raise VisionError("invalid image analysis model")
    if not isinstance(expected_sha256, str) or (expected_sha256 and not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)):
        raise VisionError("invalid expected image SHA-256")
    options = vision_candidates(config)
    if not options:
        raise VisionError("no configured vision-chat model with installed image input encoding")
    try:
        provider, chosen, selection = choose_specialist(config, options, model=model, pack=pack, policy=policy,
            preferred_task="ocr_document_understanding" if mode == "ocr" else "multimodal_understanding")
    except (ValueError, RuntimeError) as exc:
        raise VisionError("no eligible vision model or routing policy") from exc
    if should_interrupt is not None and should_interrupt():
        raise ProviderInterrupted("")
    path, data, mime, digest = image_input(sandbox, file_path)
    if expected_sha256 and digest != expected_sha256:
        raise VisionError("image SHA-256 mismatch; no request submitted")
    instruction = ("Transcribe visible text carefully. Mark uncertain characters instead of guessing. "
                   if mode == "ocr" else "Analyze the provided image. ") + prompt.strip()
    message = {"role": "user", "content": [
        {"type": "text", "text": instruction},
        {"type": "image_url", "image_url": {"url": "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")}},
    ]}
    del data  # message now owns the encoded input
    from ...providers.registry import chat_completion_turn
    from ...cardinal.cardinal_reasoning import specialist_controls
    turn = chat_completion_turn(provider, chosen.model_id, [message], lambda _: None,
                                model_spec=chosen, tools=None, should_interrupt=should_interrupt,
                                tool_free=True, tool_scope=True, **specialist_controls(chosen))
    if turn.tool_calls or not turn.text.strip() or len(turn.text) > _MAX_RESPONSE:
        raise VisionError("vision model did not return bounded text")
    return {"task": "ocr_document_understanding" if mode == "ocr" else "multimodal_understanding",
            "text": turn.text, "model": config.public_model_id(chosen),
            "source": "crew_authorized_separate_model_call", "status": "text_reported_not_accuracy_verified",
            "image_sha256": digest, "file": path,
            "selection_source": selection["selection_source"]}
