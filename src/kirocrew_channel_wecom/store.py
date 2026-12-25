"""The WeCom server's own store of the files people sent, fetched as each message arrives.

WeCom's download link lives about 5 minutes and a Bot is often busy for longer, so
the server fetches an allowed sender's file at once and keeps the decrypted copy
here, in its state folder, which no Bot can write. ``download_file`` hands out
the stored copy. Each file is capped (*per_file*), the store as a whole too
(*total*), and a file is deleted *keep_s* after it arrived.

Each file is two entries named by a hash of its id, so an id WeCom chose never
names a path: ``<hash>.bin`` (the bytes) and ``<hash>.json`` (its chat, name, type,
size and arrival time). Both are written under a staged name and moved into place,
so a reader sees a whole file or none. One lock holds every write, sweep and
read, so two files arriving together never undo each other or overrun the total.
The server sweeps at start and every hour (``SWEEP_S``), so an idle store keeps
nothing past *keep_s*.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: How long a stored file is kept after its message arrived.
KEEP_S = 24 * 3600
#: How often the server sweeps the store while it runs.
SWEEP_S = 3600
#: The most the store holds at once.
TOTAL_MAX_BYTES = 500_000_000


def _now() -> float:
    """The store's clock; a test moves it on."""
    return time.time()


class StoreError(Exception):
    """A file the store did not take; the message says why, in plain words."""


def _key(file_id: str) -> str:
    return hashlib.sha256(file_id.encode("utf-8")).hexdigest()[:40]


class MediaStore:
    def __init__(
        self,
        folder: Path,
        per_file: int,
        total: int = TOTAL_MAX_BYTES,
        keep_s: float = KEEP_S,
        now: Callable[[], float] | None = None,
    ):
        self.folder, self.per_file, self.total, self.keep_s = folder, per_file, total, keep_s
        self.now = now or (lambda: _now())
        self._lock = threading.Lock()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _write(self, name: str, data: bytes) -> None:
        part = self.folder / f"{name}.{secrets.token_hex(8)}.part"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            with os.fdopen(os.open(part, flags, 0o600), "wb") as fh:
                fh.write(data)
            os.replace(part, self.folder / name)
        finally:
            part.unlink(missing_ok=True)

    def _metas(self) -> list[tuple[Path, dict[str, Any]]]:
        out = []
        for path in self.folder.glob("*.json"):
            try:
                meta = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(meta, dict):
                out.append((path, meta))
        return out

    def sweep(self) -> None:
        """Delete every file older than *keep_s*, and any half left by a crash."""
        with self._lock:
            self._sweep()

    def expire(self) -> None:
        """Delete only the files past *keep_s*, with their records: safe on a folder
        another process may be writing, since nothing it is staging is touched."""
        with self._lock:
            cutoff = self.now() - self.keep_s
            for path, meta in self._metas():
                if float(meta.get("at") or 0) < cutoff:
                    self._drop(path.stem)

    def _sweep(self) -> None:
        cutoff = self.now() - self.keep_s
        recorded = set()
        for path, meta in self._metas():
            if float(meta.get("at") or 0) < cutoff:
                self._drop(path.stem)
            else:
                recorded.add(path.stem)
        # Under the lock no write is under way, so a staged file is a crash's, and a
        # payload with no record is one a crash stopped before its record.
        for part in self.folder.glob("*.part"):
            part.unlink(missing_ok=True)
        for payload in self.folder.glob("*.bin"):
            if payload.stem not in recorded:
                payload.unlink(missing_ok=True)

    def _drop(self, key: str) -> None:
        (self.folder / f"{key}.bin").unlink(missing_ok=True)
        (self.folder / f"{key}.json").unlink(missing_ok=True)

    def used(self) -> int:
        return sum(int(meta.get("size") or 0) for _, meta in self._metas())

    def put(self, file_id: str, data: bytes, meta: dict[str, Any]) -> None:
        """Keep *data* for *file_id*; :class:`StoreError` says why it did not."""
        if len(data) > self.per_file:
            raise StoreError(f"it is larger than {self.per_file} bytes")
        with self._lock:
            self._sweep()
            if self.used() + len(data) > self.total:
                raise StoreError("the channel's file store is full")
            key = _key(file_id)
            self._write(f"{key}.bin", data)
            record = {**meta, "file_id": file_id, "size": len(data), "at": self.now()}
            self._write(f"{key}.json", json.dumps(record).encode("utf-8"))

    def get(self, file_id: str) -> tuple[dict[str, Any], bytes] | None:
        """The stored file and its record, or None when it is not here (or expired)."""
        key = _key(file_id)
        with self._lock:
            try:
                meta = json.loads((self.folder / f"{key}.json").read_text(encoding="utf-8"))
                data = (self.folder / f"{key}.bin").read_bytes()
            except (OSError, ValueError):
                return None
            if not isinstance(meta, dict) or meta.get("file_id") != file_id:
                return None
            if float(meta.get("at") or 0) < self.now() - self.keep_s:
                self._drop(key)
                return None
            return meta, data
