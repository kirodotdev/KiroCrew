"""Read the local metric shards' gzip records, one complete member at a time.

The local exporter (``local_exporter.py``) appends each export cycle to
``metrics-<day>-<pid>.jsonl.gz`` as its own gzip member. The dashboard's
telemetry reader is the one caller, so this lives apart from ``jsonl_util``,
which every MCP server loads at start-up and which must not carry it.
"""

from __future__ import annotations

import logging
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import IO

from kiro_crew.jsonl_util import RECORD_CAP

logger = logging.getLogger(__name__)

# Bytes per read from the file.
_READ_CHUNK = 1 << 20
# A gzip member's first three bytes: magic and the deflate method.
_GZIP_MEMBER_START = b"\x1f\x8b\x08"
# Compressed bytes handed to zlib in a member's first call, doubling per call up
# to _GZIP_FEED. Small first: zlib copies what a call leaves into unused_data,
# so a fixed 64 KiB slice would copy that much for every short member.
_GZIP_FIRST_FEED = 256
_GZIP_FEED = 1 << 16
# Most bytes one zlib call may inflate. zlib raises at a bad check with none of
# that call's output returned, so the read charges the whole slice then. Kept
# under the input lead: a member torn mid-file lets zlib read on into the members
# after it, which then earn no new credit, and a larger charge would leave them
# no budget.
_GZIP_OUT_SLICE = 1 << 14
# How far a member's compressed bytes may run ahead of its output. zlib's deflate
# stores a block it cannot shrink, so its output trails its input by the gzip
# header and a few bytes per 64 KiB block at most. A member that keeps reading
# without writing (an endless header field, empty blocks) is not one a writer
# made, and it is dropped after this much.
_GZIP_INPUT_LEAD = 1 << 16
# How many times the compressed bytes it has consumed one read may inflate, past
# one input lead. Every attempt's output counts, kept or skipped, and a byte fed
# twice (a retry after a skip) is credited once. One busy gateway's export cycles
# inflated 8.5 times (median) and 13.1 at most; a member that takes the read past
# this is a planted one, skipped before it costs its full output. That bounds one
# read's decode work to this many times the file's size, plus one lead.
_GZIP_MAX_RATIO = 64
# Members skipped before the read gives up on the rest of a shard. A writer's
# shard has at most a short last member and the odd torn one; a file of false
# headers would otherwise cost one decode attempt per header.
_GZIP_MAX_SKIPS = 16


def gzip_member_records(
    handle: IO[bytes], path: Path, *, cap: int = RECORD_CAP, label: str = "read"
) -> Iterator[str]:
    """Yield each COMPLETE gzip member in *handle*, in order, as one decoded record.

    The reader for a file a writer appends one record at a time, each as its own
    gzip member with a trailing newline (the local metric shards). The newline is
    dropped and *cap* applies to the record, as in ``jsonl_util.bounded_records``;
    a member holding several lines is still one record, which its caller's parse
    rejects. The skip posture of ``bounded_records``, per member:

    - A short last member costs only itself. A writer mid-append, or a process
      killed mid-write, leaves one; every complete member ahead of it is still
      yielded.
    - A corrupt member is skipped, and so is one that breaks a bound
      (:func:`_gzip_member_bound`): a record past *cap*, input that runs
      :data:`_GZIP_INPUT_LEAD` bytes ahead of its output, or output that takes
      the read past :data:`_GZIP_MAX_RATIO` times the bytes it has consumed
      (one budget per read, so small members and retries count together). zlib
      is never asked for more than the cap and the budget allow, so a bound is
      found before its member is decoded. The read resumes at the next
      member header after its start. A false header inside deflate data must
      still decode and pass the member's CRC-32 and length check, so resuming
      at one costs a retry. After :data:`_GZIP_MAX_SKIPS` skips the rest of the
      file is not read.
    - Every skip except a short last member is counted and logged once per
      read, as a warning naming the shard. The short last member is the normal
      state of a live shard, so it is logged at debug.

    Memory is bounded by about twice *cap* plus one read (a member's compressed
    bytes are kept until it completes, at most one lead ahead of its output),
    and the decode work by :data:`_GZIP_MAX_RATIO` times the file's size plus
    one lead.
    ``gzip.open`` cannot serve here: it raises at a short last member, and its
    buffered reads lose the members decoded in that same read.
    """
    buf, pos, base = bytearray(), 0, 0  # buf[pos:] is the next member; buf[0] is at offset base
    skips: dict[str, int] = {}  # why -> members skipped
    seen = spent = 0  # furthest file offset zlib consumed; bytes every attempt inflated
    while True:
        if pos == len(buf):
            base += len(buf)
            buf, pos = bytearray(handle.read(_READ_CHUNK)), 0
            if not buf:
                break
        member = zlib.decompressobj(31)  # 31: one gzip member, header and trailer checked
        out, at, why, size = bytearray(), pos, "", _GZIP_FIRST_FEED
        while not member.eof:
            if at == len(buf):
                more = handle.read(_READ_CHUNK)
                if not more:
                    why = "short last member"  # in progress or torn
                    break
                del buf[:pos]  # keep only this member's bytes, so appends stay linear
                buf += more
                base, at, pos = base + pos, at - pos, 0
            feed = buf[at : at + size]
            size = min(2 * size, _GZIP_FEED)
            # Ask zlib for no more than the record (and its newline) and the read's
            # budget hold, plus 1 byte to see a bound broken. Never 0: no limit.
            budget = seen * _GZIP_MAX_RATIO + _GZIP_INPUT_LEAD - spent
            room = min(cap + 1, budget) - len(out)
            asked = max(1, min(room + 1, _GZIP_OUT_SLICE))
            try:
                out += member.decompress(feed, asked)
            except zlib.error:
                # zlib inflated up to `asked` bytes before it raised (a bad CRC is
                # found at the trailer) and returned none: charge them all.
                spent += asked
                why = "damaged"
                break
            # At eof zlib can leave a stale unconsumed_tail beside unused_data
            # (both name the bytes after the member), so read one or the other.
            left = member.unused_data if member.eof else member.unconsumed_tail
            at += len(feed) - len(left)
            seen = max(seen, base + at)
            why = _gzip_member_bound(len(out), at - pos, cap, spent, seen)
            if why:
                break
        spent += len(out)
        if not why:
            if out.endswith(b"\n"):
                del out[-1:]  # the writer's terminator: the cap is on the record
            why = "over the record cap" if len(out) > cap else ""
        if not why:
            if out:
                # As jsonl_util's readers decode: an undecodable byte becomes U+FFFD.
                yield out.decode("utf-8", errors="replace")
            pos = at
            continue
        skips[why] = skips.get(why, 0) + 1
        if sum(skips.values()) > _GZIP_MAX_SKIPS:
            break  # before searching on: the rest of the file is not read
        buf, dropped = _after_next_member_start(handle, buf, pos)
        base, pos = base + dropped, 0
    _log_gzip_skips(label, path, skips)


def _gzip_member_bound(written: int, read: int, cap: int, spent: int, seen: int) -> str:
    """The bound a member has broken after *read* input and *written* output bytes, or ``""``.

    The ratio is the whole read's: *spent* is what earlier attempts inflated, kept
    or not, and *seen* the furthest file offset zlib consumed, so the lead is
    granted once per read and a byte fed again after a skip earns nothing more.
    """
    if written > cap + 1:  # the record and its newline
        return "over the record cap"
    if read > written + _GZIP_INPUT_LEAD:
        return "input without output"
    if spent + written > seen * _GZIP_MAX_RATIO + _GZIP_INPUT_LEAD:
        return "over the inflate ratio"
    return ""


def _log_gzip_skips(label: str, path: Path, skips: "dict[str, int]") -> None:
    """Log one read's skipped members once: a warning unless only the live tail was short."""
    damage = {why: n for why, n in skips.items() if why != "short last member"}
    # %r as in jsonl_util's readers: a name may embed a newline.
    if damage:
        stopped = "; the rest was not read" if sum(skips.values()) > _GZIP_MAX_SKIPS else ""
        logger.warning(
            "%s: skipped %d gzip member(s) of %r (%s)%s",
            label,
            sum(damage.values()),
            path.name,
            ", ".join(f"{n} {why}" for why, n in sorted(damage.items())),
            stopped,
        )
    elif skips:
        logger.debug("%s: %r ends in a short gzip member", label, path.name)


def _after_next_member_start(
    handle: IO[bytes], buf: bytearray, pos: int
) -> "tuple[bytearray, int]":
    """*buf* cut to the next member header after ``buf[pos]``, and how many bytes were cut.

    Holds at most one read plus a header's first bytes while it searches, and
    returns an empty buffer when the file holds no further header.
    """
    start, dropped = pos + 1, 0
    while True:
        at = buf.find(_GZIP_MEMBER_START, start)
        if at >= 0:
            del buf[:at]
            return buf, dropped + at
        more = handle.read(_READ_CHUNK)
        if not more:
            return bytearray(), dropped + len(buf)
        # Keep the bytes a header may straddle the read with, never buf[pos].
        cut = max(start, len(buf) - len(_GZIP_MEMBER_START) + 1)
        del buf[:cut]
        buf += more
        dropped, start = dropped + cut, 0
