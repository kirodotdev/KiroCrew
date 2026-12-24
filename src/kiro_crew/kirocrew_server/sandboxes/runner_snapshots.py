"""A lease's workspace as an encrypted snapshot, on the runner side.

``pack`` makes a gzip tar of the lease's folder and encrypts it with the
snapshot's own key (AES-256-GCM, :data:`FRAME_BYTES` of plain text per frame);
``unpack`` reverses it into an empty folder. The key comes from the server in
the claimed work item's ``secrets`` and is never written to disk; the server
keeps only the ciphertext, so its disk alone never opens a workspace.

The stream is :data:`MAGIC`, then frames of a 4-byte length, a 1-byte "last"
flag and the sealed frame. Each frame's nonce is its index and its associated
data names the snapshot, the index and the flag, so frames cannot be reordered,
moved between snapshots, or cut off after a frame that was not the last.
Extraction uses :func:`tarfile.data_filter`: no absolute path, no ``..``, no
link out of the folder, no device file.
"""

from __future__ import annotations

import struct
import tarfile
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.owner_only_files import mkdirs_owner_only

MAGIC = b"KCSNAP1\n"
FRAME_BYTES = 1 << 20
KEY_BYTES = 32
_HEADER = struct.Struct(">IB")
_TAG_BYTES = 16


def _aad(snapshot_id: str, index: int, last: bool) -> bytes:
    return f"{snapshot_id}:{index}:{1 if last else 0}".encode("ascii")


def _nonce(index: int) -> bytes:
    return index.to_bytes(12, "big")


def _read_exactly(src: BinaryIO, size: int) -> bytes:
    data = src.read(size)
    if len(data) != size:
        raise SandboxError("the snapshot is cut short")
    return data


def encrypt(src: BinaryIO, dst: BinaryIO, key: bytes, snapshot_id: str) -> None:
    aead = AESGCM(key)
    dst.write(MAGIC)
    index = 0
    chunk = src.read(FRAME_BYTES)
    while True:
        following = src.read(FRAME_BYTES)
        last = not following
        sealed = aead.encrypt(_nonce(index), chunk, _aad(snapshot_id, index, last))
        dst.write(_HEADER.pack(len(sealed), 1 if last else 0))
        dst.write(sealed)
        if last:
            return
        chunk, index = following, index + 1


def decrypt(src: BinaryIO, dst: BinaryIO, key: bytes, snapshot_id: str) -> None:
    aead = AESGCM(key)
    if src.read(len(MAGIC)) != MAGIC:
        raise SandboxError("the snapshot is not one this runner can read")
    index = 0
    while True:
        header = src.read(_HEADER.size)
        if len(header) != _HEADER.size:
            raise SandboxError("the snapshot is cut short")
        size, flag = _HEADER.unpack(header)
        if flag not in (0, 1) or not _TAG_BYTES <= size <= FRAME_BYTES + _TAG_BYTES:
            raise SandboxError("the snapshot is damaged")
        last = flag == 1
        try:
            plain = aead.decrypt(
                _nonce(index), _read_exactly(src, size), _aad(snapshot_id, index, last)
            )
        except InvalidTag:
            raise SandboxError("the snapshot does not open with its key") from None
        dst.write(plain)
        if last:
            if src.read(1):
                raise SandboxError("the snapshot has data past its end")
            return
        index += 1


def pack(folder: Path, out: Path, key: bytes, snapshot_id: str) -> int:
    """Encrypt a gzip tar of ``folder`` into ``out``; its size in bytes."""
    plain = out.with_suffix(".tgz")
    try:
        with tarfile.open(plain, "w:gz") as archive:
            archive.add(folder, arcname=".")
        with open(plain, "rb") as src, open(out, "wb") as dst:
            encrypt(src, dst, key, snapshot_id)
    finally:
        plain.unlink(missing_ok=True)
    return out.stat().st_size


def unpack(sealed: Path, folder: Path, key: bytes, snapshot_id: str) -> None:
    """Decrypt ``sealed`` and extract it into ``folder``, which must be empty."""
    if folder.exists() and any(folder.iterdir()):
        raise SandboxError("the workspace to restore into is not empty")
    mkdirs_owner_only(folder)
    plain = sealed.with_suffix(".tgz")
    try:
        with open(sealed, "rb") as src, open(plain, "wb") as dst:
            decrypt(src, dst, key, snapshot_id)
        with tarfile.open(plain, "r:gz") as archive:
            archive.extractall(folder, filter="data")
    except (tarfile.TarError, OSError) as exc:
        raise SandboxError(f"the snapshot could not be restored: {exc}") from None
    finally:
        plain.unlink(missing_ok=True)


__all__ = ["FRAME_BYTES", "KEY_BYTES", "MAGIC", "decrypt", "encrypt", "pack", "unpack"]
