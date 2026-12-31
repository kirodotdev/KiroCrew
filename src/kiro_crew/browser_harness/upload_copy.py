"""One ``upload``'s files, on their way from the chat that sends them to the gateway.

The gateway runs outside the chat's sandbox, so the chat's own side reads the files
(:func:`write`) and the gateway takes that copy (:func:`read_list`, :func:`read_files`).
The copy is one file in ``mcp_spill/``, which every chat can read and write, so it is
sealed (AES-GCM) under a key made from a random token. The token goes with the call and
never touches the disk. The files come first, as one stream that is never whole in memory,
then the list of them, then the list's length.

The list is the chat's word: the gateway bounds it and checks every name before use.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import stat
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Any

from kiro_crew import platform_compat

#: The op argument that carries the token. The route takes it out before anything reads
#: the arguments, so no card, digest or recording holds it.
COPY_ARG = "chat_copy"
#: The largest list: it names up to 10,000 folders and 100 files.
_LIST_MAX = 16 * 1024 * 1024
_NONCE, _TAG, _CHUNK = 12, 16, 1 << 20


def _name(token: str) -> str:
    if not token:
        raise OSError("the call names no copy")  # any chat could make the one it would name
    # The dot keeps every copy out of what a pattern on this folder picks (``upload``'s walk).
    return f".upload-copy-{hashlib.sha256(b'name:' + token.encode()).hexdigest()}"


def _key(token: str) -> bytes:
    return hashlib.sha256(b"key:" + token.encode()).digest()


@contextlib.contextmanager
def _spill() -> Iterator[platform_compat.PinnedDirectory]:
    from kiro_crew.mcp_gateway import spill

    with platform_compat.pinned_directory(spill._spill_dir(), links_only=True) as held:
        yield held


def drop(token: str) -> None:
    """Remove the copy, if there is one."""
    with contextlib.suppress(OSError), _spill() as held:
        held.unlink(_name(token))


def write(token: str, pour: Callable[[Callable[[bytes], object]], dict[str, Any]]) -> None:
    """In the chat: seal what *pour* writes, then the list it returns.

    A list with a ``code`` is a refusal, and goes with none of the bytes.
    """
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from kiro_crew.mcp_gateway import temp_result_copy

    key, nonce = _key(token), os.urandom(_NONCE)
    seal = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    temp_result_copy._open_spill_dir().close()  # makes the folder when it is not there
    try:
        with _spill() as held, os.fdopen(held.create_file(_name(token)), "wb") as out:
            out.write(nonce)
            listed = pour(lambda chunk: out.write(seal.update(chunk)))
            out.write(seal.finalize() + seal.tag)
            if "code" in listed:
                out.seek(0)
                out.truncate()
            plain, nonce = json.dumps(listed).encode(), os.urandom(_NONCE)
            sealed = nonce + AESGCM(key).encrypt(nonce, plain, b"list")
            out.write(sealed + len(sealed).to_bytes(4, "big"))
    except BaseException:
        drop(token)
        raise


@contextlib.contextmanager
def _opened(token: str) -> Iterator[tuple[IO[bytes], int]]:
    """The copy and where its list starts."""
    with _spill() as held, os.fdopen(held._open_file(_name(token)), "rb") as copy:
        info = os.fstat(copy.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise OSError("the copy is not a private regular file")
        copy.seek(max(0, info.st_size - 4))
        size = int.from_bytes(copy.read(4), "big")
        start = info.st_size - 4 - size
        if start < 0 or not _NONCE + _TAG < size <= _LIST_MAX:
            raise ValueError("the copy has no list")
        yield copy, start


def read_list(token: str) -> dict[str, Any]:
    """In the gateway: the list. ``OSError``, ``ValueError`` or ``InvalidTag`` with none."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    with _opened(token) as (copy, start):
        copy.seek(start)
        sealed = copy.read(_LIST_MAX + 4)[:-4]
    listed = json.loads(AESGCM(_key(token)).decrypt(sealed[:_NONCE], sealed[_NONCE:], b"list"))
    if not isinstance(listed, dict):
        raise ValueError("the copy's list is not an object")
    return listed


def read_files(token: str, targets: list[tuple[Path, int]]) -> None:
    """In the gateway: write each file, in the list's order, to its new target.

    The seal is known to hold only at the end, so the caller uses no target unless this
    returns. It raises what :func:`read_list` does.
    """
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    with _opened(token) as (copy, start):
        if start != _NONCE + sum(size for _target, size in targets) + _TAG:
            raise ValueError("the copy does not hold the listed files")
        copy.seek(0)
        opener = Cipher(algorithms.AES(_key(token)), modes.GCM(copy.read(_NONCE))).decryptor()
        for target, left in targets:
            with open(target, "xb") as out:
                while left:
                    chunk = copy.read(min(left, _CHUNK))
                    if not chunk:
                        raise ValueError("the copy ends early")
                    out.write(opener.update(chunk))
                    left -= len(chunk)
        opener.finalize_with_tag(copy.read(_TAG))
