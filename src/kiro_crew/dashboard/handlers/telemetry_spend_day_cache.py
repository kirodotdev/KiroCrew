"""The derived per-day cache of the Telemetry spend breakdown.

``usage_cost.cost_breakdown`` sums a window of daily token shards
(``<data home>/usage/tokens/YYYY-MM-DD.jsonl``). A shard of a day that is over never grows
again, so its rows are reduced once to tables of the values the breakdown adds
(:mod:`telemetry_spend_day_table`) and kept here, one file per shard in
``<data home>/usage/tokens-derived/``: the next open adds a file's columns up instead of
parsing the rows again.

A file is a fixed-size header and then frames, one per table of at most ``CHUNK_ROWS`` rows,
each a length and a compressed JSON document. The reader holds one frame at a time and the
writer appends one, so neither holds a day. The header records the file's version and build,
the shard's size and modification time, the frame count, the body's length and its CRC-32.

The files are derived data and never the source of a number. A file answers only while all
of these hold, and is otherwise ignored and rebuilt from that one shard:

* its header parses and carries this module's :data:`SCHEMA_VERSION`;
* it was built by the same build (:func:`build_id`: the release, the constants the sums
  depend on, and the zone naive stamps are read in), so an upgrade rebuilds;
* the shard still has the size and modification time the header recorded;
* the file has the length and CRC-32 the header recorded.

A frame that then fails to decode, is over :data:`MAX_FRAME_BYTES` decoded, or does not validate
raises :class:`CacheFault` naming the shard; the caller drops the file and reads the window
again, so a damaged file costs one more pass, never a wrong or missing answer. Writing never
raises: a cache that cannot be written leaves the breakdown as slow as it was. Deleting the
directory is always safe.
"""

from __future__ import annotations

import json
import logging
import os
import struct
import tempfile
import time
import zlib
from collections.abc import Generator
from pathlib import Path
from typing import IO, Any

from kiro_crew import __version__
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger(__name__)

#: Bump when a file's layout, the tables in it, or what a row contributes to one changes.
SCHEMA_VERSION = 2

#: The header's fixed length: a JSON object padded with spaces, so it can be written last.
HEADER_BYTES = 512

#: Most a frame may decode to. A table of ``CHUNK_ROWS`` rows is a few megabytes; a frame
#: that decodes to more than this is refused, so a damaged file cannot grow memory.
MAX_FRAME_BYTES = 64 * 1024 * 1024

#: Most a file's frames may add up to. Past it the day is parsed on every open and no file is
#: kept: the file holds about 30 bytes a row, so this is a day of over thirty million rows.
MAX_BODY_BYTES = 1024 * 1024 * 1024

_LENGTH = struct.Struct(">I")
_READ_BLOCK = 1024 * 1024


class CacheFault(Exception):
    """A day's file passed its checks but holds a frame that cannot be used."""

    def __init__(self, shard: Path) -> None:
        super().__init__(str(shard))
        self.shard = shard


def build_id(*constants: object) -> str:
    """What the sums of a build depend on beyond the shard's bytes.

    The release covers the classification code (channels, categories, model names), the
    *constants* the caller passes cover values it reads from elsewhere, and the process
    zone covers a stamp with no offset, which is read in local time.
    """
    return "|".join((__version__, *map(str, constants), *map(str, time.tzname), str(time.timezone)))


def derived_dir(shard: Path) -> Path:
    """The cache directory beside *shard*'s own, so a moved store moves its cache."""
    return shard.parent.with_name(shard.parent.name + "-derived")


def _cache_path(shard: Path) -> Path:
    return derived_dir(shard) / f"{shard.stem}.bin"


def discard(shard: Path) -> None:
    """Drop *shard*'s file, so the next read rebuilds it."""
    try:
        _cache_path(shard).unlink()
    except OSError:
        logger.debug("spend day cache: could not drop the file of %s", shard, exc_info=True)


def _header(fh: IO[bytes], shard: Path, build: str) -> dict[str, Any] | None:
    """The file's header if it is this build's for the shard as it is now, else ``None``."""
    raw = fh.read(HEADER_BYTES)
    if len(raw) != HEADER_BYTES:
        return None
    try:
        head = json.loads(raw)
        st = shard.stat()
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(head, dict):
        return None
    if (
        head.get("v") != SCHEMA_VERSION
        or head.get("build") != build
        or head.get("size") != st.st_size
        or head.get("mtime_ns") != st.st_mtime_ns
    ):
        return None
    frames, length, crc = head.get("frames"), head.get("body_bytes"), head.get("crc")
    if not (type(frames) is int and type(length) is int and type(crc) is int):
        return None
    if min(frames, length, crc) < 0:
        return None
    if length > MAX_BODY_BYTES or os.fstat(fh.fileno()).st_size != HEADER_BYTES + length:
        return None
    return head


def open_frames(shard: Path, build: str) -> Generator[dict[str, Any], None, None] | None:
    """The frames kept for *shard* in order, or ``None`` when there is no file that holds.

    The whole body is checked against its CRC-32 before the first frame is given, so a file
    that is cut or damaged is refused here and nothing of it reaches the caller's sums. A
    frame that is bad after that raises :class:`CacheFault` from the iterator.
    """
    try:
        fh = _cache_path(shard).open("rb")
    except OSError:
        return None
    try:
        head = _header(fh, shard, build)
        if head is None:
            fh.close()
            return None
        crc, left = 0, head["body_bytes"]
        while left:
            block = fh.read(min(_READ_BLOCK, left))
            if not block:
                fh.close()
                return None
            crc = zlib.crc32(block, crc)
            left -= len(block)
        if crc != head["crc"]:
            fh.close()
            return None
        fh.seek(HEADER_BYTES)
    except (OSError, ValueError):
        fh.close()
        return None
    return _frames(fh, shard, head["frames"])


def _frames(fh: IO[bytes], shard: Path, count: int) -> Generator[dict[str, Any], None, None]:
    with fh:
        for _ in range(count):
            try:
                (size,) = _LENGTH.unpack(fh.read(_LENGTH.size))
                packed = fh.read(size)
                inflater = zlib.decompressobj()
                raw = inflater.decompress(packed, MAX_FRAME_BYTES)
                if inflater.unconsumed_tail or not inflater.eof or len(packed) != size:
                    raise ValueError("frame")
                doc = json.loads(raw)
            except (OSError, ValueError, RecursionError, struct.error, zlib.error) as exc:
                raise CacheFault(shard) from exc
            if not isinstance(doc, dict):
                raise CacheFault(shard)
            yield doc
        if fh.read(1):  # a body longer than its frame count says is a damaged header
            raise CacheFault(shard)


class Writer:
    """Writes one shard's file a frame at a time; :meth:`commit` publishes it, :meth:`abort` not."""

    def __init__(
        self, shard: Path, build: str, before: os.stat_result, tmp: IO[bytes], name: str
    ) -> None:
        self._shard, self._build, self._before, self._tmp = shard, build, before, tmp
        self._name = name
        self._frames = self._bytes = self._crc = 0
        self._dead = False
        tmp.write(b" " * HEADER_BYTES)

    def add(self, doc: dict[str, Any]) -> None:
        """Append a frame. A write that fails, or a file past :data:`MAX_BODY_BYTES`, ends the file."""
        if self._dead:
            return
        try:
            raw = json.dumps(doc, separators=(",", ":")).encode("utf-8")
            if len(raw) > MAX_FRAME_BYTES:  # a frame the reader would refuse is never written
                raise ValueError("frame too large")
            packed = zlib.compress(raw, 3)
            piece = _LENGTH.pack(len(packed)) + packed
            self._bytes += len(piece)
            if self._bytes > MAX_BODY_BYTES:
                raise ValueError("past the size limit")
            self._tmp.write(piece)
        except (OSError, ValueError, TypeError):
            self.abort()
            return
        self._crc = zlib.crc32(piece, self._crc)
        self._frames += 1

    def commit(self) -> None:
        """Publish the file, if the shard is still as it was when the writer began."""
        if self._dead:
            return
        try:
            now = self._shard.stat()
            if (now.st_size, now.st_mtime_ns) != (
                self._before.st_size,
                self._before.st_mtime_ns,
            ):
                raise ValueError("the shard changed while it was read")
            head = json.dumps(
                {
                    "v": SCHEMA_VERSION,
                    "build": self._build,
                    "size": now.st_size,
                    "mtime_ns": now.st_mtime_ns,
                    "frames": self._frames,
                    "body_bytes": self._bytes,
                    "crc": self._crc,
                }
            ).encode("utf-8")
            self._tmp.seek(0)
            self._tmp.write(head.ljust(HEADER_BYTES, b" "))
            self._tmp.close()
            replace_with_retry(self._name, _cache_path(self._shard))
        except (OSError, ValueError, TypeError):
            self.abort()
        else:
            self._dead = True

    def abort(self) -> None:
        self._dead = True
        try:
            self._tmp.close()
        except OSError:
            pass  # a flush that fails again must not keep the file from being removed
        try:
            os.unlink(self._name)
        except OSError:
            pass


_SWEPT: set[Path] = set()


def _sweep_parts(directory: Path) -> None:
    """Remove the half-written files a killed process left, once they are a day old.

    Done once per directory per process: a cold window begins a file for every stale day.
    """
    if directory in _SWEPT:
        return
    _SWEPT.add(directory)
    cutoff = time.time() - 86400
    for part in directory.glob("*.part"):
        try:
            if part.stat().st_mtime < cutoff:
                part.unlink()
        except OSError:
            pass


def begin(shard: Path, build: str, before: os.stat_result) -> Writer | None:
    """A writer for *shard*'s file, or ``None`` when the cache directory cannot be written."""
    try:
        directory = derived_dir(shard)
        mkdirs_owner_only(directory)
        _sweep_parts(directory)
        fd, name = tempfile.mkstemp(dir=directory, prefix=f"{shard.stem}.", suffix=".part")
        return Writer(shard, build, before, os.fdopen(fd, "w+b"), name)
    except OSError:
        logger.debug("spend day cache: could not begin a file for %s", shard, exc_info=True)
        return None
