"""One bounded workspace-only output sink for already-approved specialist calls.

This is file policy, not a media protocol, artifact registry, uploader, retry
engine or alternative permission system. Callers verify provider media format
before saving and keep their own model/endpoint eligibility checks.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import uuid
from pathlib import Path
from collections.abc import Iterable, Callable

from ..sandbox import SandboxError, WorkspaceSandboxBackend


class WorkspaceArtifactError(RuntimeError):
    pass


_FORMATS = {
    "image": frozenset({"png", "jpg", "webp"}),
    "speech": frozenset({"mp3", "wav"}),
    "video": frozenset({"mp4"}),
    "audio": frozenset({"wav"}),
    "world": frozenset({"glb"}),
}


def media_output_scope(sandbox: WorkspaceSandboxBackend) -> Path:
    """Read-only preflight for a writable, non-redirected media directory.

    Call before sending billable generation requests, not just at file save.
    """
    directory_literal = sandbox.root / "byo-media"
    if directory_literal.is_symlink() or (
        hasattr(directory_literal, "is_junction") and directory_literal.is_junction()
    ):
        raise WorkspaceArtifactError("redirected media directory is forbidden")
    try:
        directory = sandbox.resolve_write_path("byo-media")
    except (SandboxError, OSError) as exc:
        raise WorkspaceArtifactError("media directory is not writable within workspace") from exc
    if directory.exists() and (not directory.is_dir() or directory.is_symlink() or (
        hasattr(directory, "is_junction") and directory.is_junction()
    )):
        raise WorkspaceArtifactError("redirected media directory is forbidden")
    return directory



def verify_workspace_artifact(
    sandbox: WorkspaceSandboxBackend, file_path: str | Path, *,
    size: int, sha256: str, max_bytes: int,
) -> Path:
    """Check committed bytes against a bounded receipt; never fetch or rewrite.

    The SHA is measured from the reopened, sandbox-authorized disk file, not
    derived from the payload that the caller intended to save. This is file
    integrity, NOT an independent assessment of generated media quality.
    """
    if (type(size) is not int or type(max_bytes) is not int
            or not 0 < size <= max_bytes or max_bytes <= 0
            or not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256)):
        raise WorkspaceArtifactError("invalid media integrity receipt")
    try:
        path = sandbox.resolve_read_path(file_path)
        # Windows junction/symlink and Unix final-component redirection must
        # not be used to turn a saved-media receipt into an arbitrary read.
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise WorkspaceArtifactError("redirected media output is forbidden")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                raise WorkspaceArtifactError("generated media integrity check failed (size changed)")
            digest = hashlib.sha256()
            remaining = size
            while remaining:
                block = stream.read(min(1024 * 1024, remaining))
                if not block:
                    raise WorkspaceArtifactError("generated media integrity check failed (truncated)")
                digest.update(block)
                remaining -= len(block)
            if stream.read(1) or digest.hexdigest() != sha256:
                raise WorkspaceArtifactError("generated media integrity check failed (bytes changed)")
    except (SandboxError, OSError) as exc:
        raise WorkspaceArtifactError("could not safely save generated media (integrity check unreadable)") from exc
    return path


def save_generated_artifact(
    sandbox: WorkspaceSandboxBackend, kind: str, extension: str, data: bytes, *, max_bytes: int,
    job_id: str | None = None,
) -> tuple[Path, str]:
    """Persist new bytes and return (workspace path, content SHA-256).

    The caller must already have Crew's permission. No overwriting, remote
    downloads, filesystem-wide discovery, or automatic replay occurs here.
    """
    if kind not in _FORMATS or extension not in _FORMATS[kind]:
        raise WorkspaceArtifactError("unsupported generated media kind or extension")
    if not isinstance(data, bytes) or not 0 < len(data) <= max_bytes or max_bytes <= 0:
        raise WorkspaceArtifactError("generated media is empty or exceeds the size limit")
    dest, digest, _ = save_generated_artifact_chunks(
        sandbox, kind, extension, (data,), max_bytes=max_bytes, job_id=job_id)
    return dest, digest


def save_generated_artifact_chunks(
    sandbox: WorkspaceSandboxBackend, kind: str, extension: str,
    chunks: Iterable[bytes], *, max_bytes: int, job_id: str | None = None,
    validate_prefix: Callable[[bytes, int], None] | None = None,
) -> tuple[Path, str, int]:
    """Same authorized output sink, with bounded incremental writes and rollback."""
    if kind not in _FORMATS or extension not in _FORMATS[kind]:
        raise WorkspaceArtifactError("unsupported generated media kind or extension")
    if max_bytes <= 0:
        raise WorkspaceArtifactError("invalid generated media size limit")
    # Only the already-approved asynchronous video tool may provide a durable
    # local job identity. Never accept user-provided filenames or path parts.
    if job_id is not None and (kind != "video" or not isinstance(job_id, str)
                            or re.fullmatch(r"[0-9a-f]{64}", job_id) is None):
        raise WorkspaceArtifactError("invalid generated video job identity")
    # Hash once. Video outputs can be up to 96 MiB; computing it again after
    # the independent disk check adds work without adding any protection.
    hasher = hashlib.sha256()
    size = 0
    prefix_bytes = bytearray()
    dest: Path | None = None
    created = False
    try:
        directory = media_output_scope(sandbox)
        directory.mkdir(parents=True, exist_ok=True)
        if not directory.is_dir() or directory.is_symlink() or (
            hasattr(directory, "is_junction") and directory.is_junction()
        ):
            raise WorkspaceArtifactError("redirected media directory is forbidden")
        # O_EXCL means that cleanup can remove *only* the fresh file owned by
        # this call. Never remove an existing user artifact on a failed write.
        prefix = f"{kind}-{job_id}" if job_id is not None else kind
        dest = sandbox.resolve_write_path(f"byo-media/{prefix}-{uuid.uuid4().hex}.{extension}")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(dest, flags, 0o600)
        created = True
        with os.fdopen(fd, "wb") as stream:
            for block in chunks:
                if not isinstance(block, bytes) or size + len(block) > max_bytes:
                    raise WorkspaceArtifactError("generated media exceeds the size limit")
                size += len(block)
                if validate_prefix is not None and len(prefix_bytes) < 44:
                    prefix_bytes.extend(block[:44 - len(prefix_bytes)])
                hasher.update(block)
                stream.write(block)
            if not size:
                raise WorkspaceArtifactError("generated media is empty or exceeds the size limit")
            if validate_prefix is not None:
                validate_prefix(bytes(prefix_bytes), size)
            stream.flush()
            os.fsync(stream.fileno())
        # Final bytes, not only the intended in-memory payload, must match.
        # Failure rolls back this call's own new output (never user files).
        digest = hasher.hexdigest()
        verify_workspace_artifact(
            sandbox, dest, size=size, sha256=digest,
            max_bytes=max_bytes,
        )
    except BaseException as exc:
        if created and dest is not None:
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass  # Preserve the original failure; never touch other files.
        if isinstance(exc, (SandboxError, OSError)):
            raise WorkspaceArtifactError("could not safely save generated media in workspace") from exc
        raise
    return dest, digest, size
