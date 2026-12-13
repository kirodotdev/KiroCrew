"""Bounded, workspace-local image handoff for existing specialist protocols.

Only a BYO-generated workspace image may be passed to a second paid model.
No remote URLs, filesystem-wide attachments, cloud uploads, or new Agent runtime.
Metadata inspection is safe for native-tool preflight; image bytes are read only
by the already Crew-authorized specialist invocation.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

from ...sandbox import SandboxError, WorkspaceSandboxBackend


class MediaReferenceError(ValueError):
    pass


_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_GENERATED_IMAGE = re.compile(r"image-[0-9a-f]{32}\.(png|jpg|webp)\Z")


def _generated_path(sandbox: WorkspaceSandboxBackend, source: str) -> Path:
    if not isinstance(source, str) or not source or len(source) > 2048:
        raise MediaReferenceError("reference image path is missing or too long")
    try:
        # Check the literal entry before canonical resolution, otherwise an
        # alias to a generated filename could evade the redirected-path guard.
        original = Path(source).expanduser()
        if not original.is_absolute():
            original = sandbox.root / original
        if (original.is_symlink() or (hasattr(original, "is_junction") and original.is_junction())
                or original.parent.is_symlink()
                or (hasattr(original.parent, "is_junction") and original.parent.is_junction())):
            raise MediaReferenceError("redirected reference image is forbidden")
        path = sandbox.resolve_read_path(source)
        relative = path.relative_to(sandbox.root)
    except (SandboxError, OSError) as exc:
        raise MediaReferenceError("reference image must be inside the current workspace") from exc
    except ValueError as exc:
        if isinstance(exc, MediaReferenceError):
            raise
        raise MediaReferenceError("reference image must be inside the current workspace") from exc
    if len(relative.parts) != 2 or relative.parts[0] != "byo-media" or not _GENERATED_IMAGE.fullmatch(relative.name):
        raise MediaReferenceError("reference image must be a BYO-generated workspace image")
    if (path.is_symlink() or path.parent.is_symlink()
            or (hasattr(path, "is_junction") and path.is_junction())
            or (hasattr(path.parent, "is_junction") and path.parent.is_junction())):
        raise MediaReferenceError("redirected reference image is forbidden")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise MediaReferenceError("reference image cannot be inspected") from exc
    if not 1 <= size <= _MAX_IMAGE_BYTES:
        raise MediaReferenceError("reference image must be 1 byte to 8 MiB")
    return path


def _dimensions(data: bytes, ext: str) -> tuple[int, int]:
    """Parse only dimensions needed by CMR's 300px short-side contract."""
    if ext == "png":
        if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
            raise MediaReferenceError("invalid PNG image header")
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if ext == "jpg":
        if not data.startswith(b"\xff\xd8\xff"):
            raise MediaReferenceError("invalid JPEG image header")
        pos = 2
        sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
        while pos < len(data):
            if data[pos] != 0xFF:
                raise MediaReferenceError("invalid JPEG marker")
            while pos < len(data) and data[pos] == 0xFF:
                pos += 1
            if pos >= len(data):
                break
            marker = data[pos]
            pos += 1
            if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
                continue
            if marker == 0xDA:
                break
            if pos + 2 > len(data):
                break
            segment = int.from_bytes(data[pos:pos+2], "big")
            if segment < 2 or pos + segment > len(data):
                break
            if marker in sof:
                if segment < 7:
                    break
                return (int.from_bytes(data[pos+5:pos+7], "big"),
                        int.from_bytes(data[pos+3:pos+5], "big"))
            pos += segment
        raise MediaReferenceError("JPEG dimensions could not be verified")
    if ext == "webp":
        if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            raise MediaReferenceError("invalid WebP image header")
        kind = data[12:16]
        if kind == b"VP8X":
            return (1 + int.from_bytes(data[24:27], "little"),
                    1 + int.from_bytes(data[27:30], "little"))
        if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            return (int.from_bytes(data[26:28], "little") & 0x3fff,
                    int.from_bytes(data[28:30], "little") & 0x3fff)
        if kind == b"VP8L" and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return (1 + (bits & 0x3fff), 1 + ((bits >> 14) & 0x3fff))
        raise MediaReferenceError("WebP dimensions could not be verified")
    raise MediaReferenceError("unsupported reference image format")


def read_generated_image(sandbox: WorkspaceSandboxBackend, source: str, *,
                         inspect_only: bool = False) -> tuple[bytes, str, str]:
    """Return image bytes, MIME and SHA-256; inspect_only reads metadata only.

    This routine does not verify provenance against a cryptographic producer
    signature. Its guarantee is a narrowly named, sandbox-scoped workspace file.
    """
    path = _generated_path(sandbox, source)
    ext = path.suffix.lower().lstrip(".")
    mime = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}[ext]
    if inspect_only:
        return b"", mime, ""
    try:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_IMAGE_BYTES:
                raise MediaReferenceError("reference image must be a bounded regular file")
            data = stream.read(info.st_size + 1)
            if len(data) != info.st_size:
                raise MediaReferenceError("reference image size changed during read")
    except OSError as exc:
        raise MediaReferenceError("reference image cannot be read") from exc
    if not data or len(data) > _MAX_IMAGE_BYTES:
        raise MediaReferenceError("reference image exceeds 8 MiB or is empty")
    width, height = _dimensions(data, ext)
    if min(width, height) < 300 or max(width, height) > 16384:
        raise MediaReferenceError("reference image dimensions are outside safe CMR bounds")
    return data, mime, hashlib.sha256(data).hexdigest()
