"""One bounded media tool, independent of vendor/model names.

A connection must explicitly implement the selected protocol. The BYO relay
contract is a synchronous interoperability seam, not a claim about any vendor.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import urllib.request
import uuid
from typing import Any, Callable

from ...config import KiroByoConfig
from ...providers.base import ProviderError
from ...providers.http_sse import standard_json_headers
from ...sandbox import SandboxError, WorkspaceSandboxBackend
from ...specialist_contracts import MEDIA_GATEWAY, MEDIA_TASKS, MEDIA_JSON
from ...specialist_router import choose_task_specialist
from ...specialized_images import _image_bytes, ImageGenerationError
from ...specialized_vision import image_input, VisionError
from ...specialized_media_reference import _dimensions, MediaReferenceError
from ...specialized_transport import specialist_endpoint, declared_media_endpoint, read_binary_response, read_json_response
from ...runtime.workspace_artifacts import media_output_scope, save_generated_artifact, WorkspaceArtifactError


class MediaSpecialistError(RuntimeError):
    pass


_EDITS = frozenset({"image_edit", "video_edit"})
# Conservative synchronous bounds. Large and asynchronous jobs use separate
# durable job protocols; the relay must not return a URL or remote job ID.
_MAX_VIDEO_INPUT = 16 * 1024 * 1024
# JSON/base64 temporarily holds several copies of the media. Keep this opt-in
# path smaller than binary streaming / durable jobs.
_MAX_DECLARED_JSON_MEDIA = 8 * 1024 * 1024
_LIMITS = {"png": 8 * 1024 * 1024, "wav": 16 * 1024 * 1024,
           "mp4": 32 * 1024 * 1024, "glb": 32 * 1024 * 1024}
_KINDS = {"png": "image", "jpg": "image", "webp": "image",
          "wav": "audio", "mp4": "video", "glb": "world"}
_MIMES = {"png": "image/png", "wav": "audio/wav", "mp4": "video/mp4", "glb": "model/gltf-binary"}


def validate_media_arguments(task: str, prompt: str, model: str = "", file_path: str = "",
                             expected_sha256: str = "") -> dict[str, str]:
    if not isinstance(task, str) or task not in MEDIA_TASKS:
        raise MediaSpecialistError("unknown media task")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
        raise MediaSpecialistError("media prompt must contain 1-4000 characters")
    if not isinstance(model, str) or len(model) > 200:
        raise MediaSpecialistError("invalid media model ID")
    if not isinstance(file_path, str) or len(file_path) > 2048:
        raise MediaSpecialistError("invalid media file path")
    if not isinstance(expected_sha256, str) or (expected_sha256 and not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)):
        raise MediaSpecialistError("invalid expected media SHA-256")
    if task in _EDITS:
        if not file_path.strip():
            raise MediaSpecialistError("media editing requires a workspace file")
    elif file_path or expected_sha256:
        raise MediaSpecialistError("media generation does not accept a source file")
    return dict(task=task, prompt=prompt, model=model, file_path=file_path, expected_sha256=expected_sha256)


def _mp4_header(data: bytes) -> bool:
    return len(data) >= 16 and data[4:8] == b"ftyp" and 16 <= int.from_bytes(data[:4], "big") <= len(data)


def _video_input(sandbox: WorkspaceSandboxBackend, source: str, inspect_only: bool) -> tuple[str, bytes, str, str]:
    try:
        literal = Path(source).expanduser()
        if not literal.is_absolute():
            literal = sandbox.root / literal
        if literal.is_symlink() or (hasattr(literal, "is_junction") and literal.is_junction()):
            raise MediaSpecialistError("linked video paths are forbidden")
        path = sandbox.resolve_read_path(source)
        path.relative_to(sandbox.root)
        if path.suffix.lower() != ".mp4":
            raise MediaSpecialistError("only workspace MP4 inputs are supported")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 16 <= info.st_size <= _MAX_VIDEO_INPUT:
                raise MediaSpecialistError("video input must be a regular MP4 of at most 16 MiB")
            if inspect_only:
                return sandbox.relative_display(path), b"", "video/mp4", ""
            data = stream.read(info.st_size + 1)
        if len(data) != info.st_size or not _mp4_header(data):
            raise MediaSpecialistError("invalid or changed MP4 input")
        return sandbox.relative_display(path), data, "video/mp4", hashlib.sha256(data).hexdigest()
    except (SandboxError, OSError, ValueError) as exc:
        raise MediaSpecialistError("video must be a readable file inside the workspace") from exc


def _read_input(sandbox: WorkspaceSandboxBackend, task: str, source: str, inspect_only: bool):
    if task == "video_edit":
        return _video_input(sandbox, source, inspect_only)
    try:
        return image_input(sandbox, source, inspect_only=inspect_only)
    except VisionError as exc:
        raise MediaSpecialistError(str(exc)) from exc


def preflight_media(sandbox: WorkspaceSandboxBackend, **args: Any) -> tuple[str, ...]:
    args = validate_media_arguments(**args)
    try:
        media_output_scope(sandbox)
    except WorkspaceArtifactError as exc:
        raise MediaSpecialistError(str(exc)) from exc
    if args["task"] in _EDITS:
        path, _, _, _ = _read_input(sandbox, args["task"], args["file_path"], True)
        return (path, "media:workspace-output")
    return ("media:workspace-output",)


def _validate_glb(data: bytes) -> bool:
    # GLB v2 framing only; reject external resources and malformed JSON. It
    # does not establish geometry quality or safety of a third-party renderer.
    if len(data) < 20 or data[:4] != b"glTF" or struct.unpack_from("<II", data, 4) != (2, len(data)):
        return False
    size, kind = struct.unpack_from("<I4s", data, 12)
    if kind != b"JSON" or not 0 < size <= 2 * 1024 * 1024 or size % 4 or 20 + size > len(data):
        return False
    try:
        doc = json.loads(data[20:20+size])
        if not isinstance(doc, dict) or not isinstance(doc.get("asset"), dict) or doc["asset"].get("version") != "2.0":
            return False
        # Traverse JSON, including extension fields, without following URIs.
        pending = [doc]
        while pending:
            item = pending.pop()
            if isinstance(item, dict):
                if "uri" in item:
                    return False
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
        offset = 20 + size
        if offset == len(data):
            return True
        if offset + 8 > len(data):
            return False
        bin_size, bin_kind = struct.unpack_from("<I4s", data, offset)
        return bin_kind == b"BIN\x00" and bin_size % 4 == 0 and offset + 8 + bin_size == len(data)
    except (ValueError, RecursionError, UnicodeError, struct.error):
        return False


def _validate_output(data: bytes, ext: str) -> None:
    try:
        if ext in {"png", "jpg", "webp"}:
            width, height = _dimensions(data, ext)
            valid = 1 <= min(width, height) <= max(width, height) <= 16384
        elif ext == "wav":
            valid = (len(data) >= 44 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"
                     and int.from_bytes(data[4:8], "little") + 8 == len(data))
        elif ext == "mp4":
            valid = _mp4_header(data)
        else:
            valid = ext == "glb" and _validate_glb(data)
    except (MediaReferenceError, ValueError, IndexError):
        valid = False
    if not valid:
        raise MediaSpecialistError("provider did not return the required bounded media format")


def _image_edit_body(model_id: str, prompt: str, data: bytes, mime: str) -> tuple[bytes, str]:
    boundary = "byo-" + uuid.uuid4().hex
    suffix = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[mime]
    def field(name: str, value: str) -> bytes:
        return (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n').encode()
    parts = [field("model", model_id), field("prompt", prompt), field("n", "1"),
             (f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="source.{suffix}"\r\n'
              f'Content-Type: {mime}\r\n\r\n').encode(), data, f"\r\n--{boundary}--\r\n".encode()]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def execute_media(config: KiroByoConfig, sandbox: WorkspaceSandboxBackend, task: str, prompt: str, *,
                  model: str = "", file_path: str = "", expected_sha256: str = "",
                  pack: str = "", policy: str = "", opener: Callable[..., Any] | None = None) -> dict[str, Any]:
    args = validate_media_arguments(task, prompt, model, file_path, expected_sha256)
    preflight_media(sandbox, **args)
    try:
        provider, spec, choice = choose_task_specialist(config, task, model=model, pack=pack, policy=policy)
    except (ValueError, RuntimeError) as exc:
        raise MediaSpecialistError("no eligible configured media model or policy") from exc
    data, mime, input_digest = b"", "", ""
    if task in _EDITS:
        _, data, mime, input_digest = _read_input(sandbox, task, file_path, False)
        if expected_sha256 and input_digest != expected_sha256:
            raise MediaSpecialistError("source media SHA-256 changed before upload")
    wire = choice["execution_protocol"]
    ext = MEDIA_TASKS[task][2]
    timeout = min(120.0, max(2.0, provider.timeout_seconds))
    headers = standard_json_headers(provider)
    try:
        if wire == "openai_images_edits" and task == "image_edit":
            body, content_type = _image_edit_body(spec.wire_model_id, prompt, data, mime)
            del data
            request = urllib.request.Request(specialist_endpoint(provider, "images/edits"), body,
                headers={**headers, "Content-Type": content_type, "Accept": "application/json"}, method="POST")
            payload = read_json_response(request, timeout=timeout, max_bytes=12*1024*1024, label="image edit",
                error_type=MediaSpecialistError, opener=opener, health_provider=provider)
            binary, ext = _image_bytes(payload)
            del payload
            max_bytes = _LIMITS["png"]
        elif wire == MEDIA_GATEWAY:
            payload = {"protocol": MEDIA_GATEWAY, "task": task, "model": spec.wire_model_id,
                       "prompt": prompt, "output_format": ext}
            if task in _EDITS:
                payload["source"] = {"mime_type": mime, "base64": base64.b64encode(data).decode("ascii"), "sha256": input_digest}
            del data
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
            del payload
            request = urllib.request.Request(specialist_endpoint(provider, "byo/media"), body,
                headers={**headers, "Accept": _MIMES[ext]}, method="POST")
            max_bytes = _LIMITS[ext]
            binary = read_binary_response(request, timeout=timeout, max_bytes=max_bytes, label="shared media",
                error_type=MediaSpecialistError, opener=opener, health_provider=provider)
        elif wire == MEDIA_JSON:
            route = dict(provider.media_json_routes)[task]
            if len(data) > _MAX_DECLARED_JSON_MEDIA:
                raise MediaSpecialistError("declared JSON input exceeds 8 MiB")
            values = {"model": spec.wire_model_id, "prompt": prompt, "output_format": ext,
                      "source_mime": mime, "source_sha256": input_digest}
            if task in _EDITS:
                values["source_base64"] = base64.b64encode(data).decode("ascii")
            del data
            body = json.dumps({target: values[key] for key, target in route.fields},
                              ensure_ascii=False, separators=(",", ":")).encode()
            del values
            max_bytes = _LIMITS[ext]
            request = urllib.request.Request(declared_media_endpoint(provider, route.resource), body,
                headers={**headers, "Content-Type": "application/json",
                         "Accept": _MIMES[ext] if route.response == "binary" else "application/json"}, method="POST")
            if route.response == "binary":
                binary = read_binary_response(request, timeout=timeout, max_bytes=max_bytes, label="declared media",
                    error_type=MediaSpecialistError, opener=opener, health_provider=provider)
            else:
                max_bytes = min(max_bytes, _MAX_DECLARED_JSON_MEDIA)
                payload = read_json_response(request, timeout=timeout, max_bytes=4*((max_bytes+2)//3)+65536,
                    label="declared media", error_type=MediaSpecialistError, opener=opener, health_provider=provider)
                try:
                    value = payload
                    for key in route.response:
                        if not isinstance(value, list if type(key) is int else dict):
                            raise ValueError("response path type mismatch")
                        value = value[key]
                    if not isinstance(value, str) or len(value) > 4*((max_bytes+2)//3):
                        raise ValueError("invalid encoded media length")
                    binary = base64.b64decode(value, validate=True)
                    if len(binary) > max_bytes:
                        raise ValueError("decoded media exceeds bound")
                except (ValueError, TypeError, KeyError, IndexError) as exc:
                    raise MediaSpecialistError("invalid declared media response") from exc
                del payload, value
        else:
            raise MediaSpecialistError("unsupported media protocol")
        _validate_output(binary, ext)
        destination, digest = save_generated_artifact(sandbox, _KINDS[ext], ext, binary, max_bytes=max_bytes)
    except (WorkspaceArtifactError, ImageGenerationError, ProviderError) as exc:
        raise MediaSpecialistError("media execution or artifact validation failed; no automatic retry") from exc
    return {"model": spec.key, "path": str(destination), "format": ext, "bytes": len(binary),
            "sha256": digest, "integrity_check": "sha256_verified", **choice,
            **({"input_sha256": input_digest} if input_digest else {})}
