"""Lazy per-session detail: first message, real turn count, image count.

Called once when a row expands in the storage inventory UI.  Reads files one
capped record at a time so neither a multi-GB session nor a single crafted
newline-free line loads into memory.  Degrades to empty/zero on any malformed,
over-cap, or unreadable file rather than raising.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

from kiro_crew.config.paths import data_home, kiro_sessions_dir
from kiro_crew.history import SESSIONS_DIR_NAME
from kiro_crew.history_archive_text import rotated_segment_paths
from kiro_crew.jsonl_util import RECORD_CAP, bounded_records

logger = logging.getLogger(__name__)

# The shared reader's cap (see :data:`kiro_crew.jsonl_util.RECORD_CAP`, which
# derives it from the largest legitimate transcript record -- the shape this
# module reads, so that derivation is this module's own). Named here and passed
# explicitly because both trees read here are agent-writable, so
# `for line in handle` would hand one crafted newline-free line a single
# allocation the size of the whole file.
_RECORD_CAP = RECORD_CAP


@dataclass(frozen=True)
class SessionDigest:
    """Lazy detail for one session row."""

    first_message: str
    turns: int
    images: int


def digest(uid: str, stems: tuple[str, ...], sid: str) -> SessionDigest:
    """Compute the lazy detail for a single session.

    *uid* is the opaque session identifier (for logging only).
    *stems* are the transcript filename stems (canonical + any legacy).
    *sid* is the kiro-cli session id (UUID).

    Reads the Kiro Crew transcript(s) for first_message and turns, then
    the kiro-cli event log for images (and supplemental turns if the
    transcript is absent).

    Never raises on I/O or parse errors: degrades to ""/0 and logs at debug.
    """
    first_message = ""
    turns = 0
    images = 0

    # --- Kiro Crew transcripts: first_message + turns ---
    sessions_dir = data_home() / SESSIONS_DIR_NAME

    # A rotation between the listing and the live file's read moves rows into a
    # segment the listing does not name. It replaces the live file, so redo then;
    # asking that file costs less than listing the archive again.
    live = [sessions_dir / f"{stem}.jsonl" for stem in stems]
    for _attempt in range(3):
        before = [_replaced_by(path) for path in live]
        first_message, turns = "", 0
        for path, segments in _transcript_files(uid, sessions_dir, stems):
            if segments is None:
                fm, tc = _scan_transcript(path, segment=True)
            else:
                fm, tc = _scan_transcript(path, segments=segments)
            if not first_message and fm:
                first_message = fm
            turns += tc
        if [_replaced_by(path) for path in live] == before:
            break

    # --- kiro-cli event log: images (and fallback turns) ---
    cli_dir = kiro_sessions_dir()
    cli_jsonl = cli_dir / f"{sid}.jsonl"
    if cli_jsonl.is_file():
        cli_turns, cli_images = _scan_cli_log(cli_jsonl)
        images = cli_images
        # If transcripts were empty/missing, fall back to cli turn count
        if turns == 0:
            turns = cli_turns
        # If no first_message from transcript, try cli log
        if not first_message:
            first_message = _first_message_from_cli(cli_jsonl)

    return SessionDigest(
        first_message=first_message,
        turns=turns,
        images=images,
    )


def _replaced_by(path: Path) -> tuple[int, int] | None:
    """What changes when *path* is replaced or grows; None when it cannot be asked."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_size


def _transcript_files(
    uid: str, sessions_dir: Path, stems: tuple[str, ...]
) -> list[tuple[Path, tuple[Path, ...] | None]]:
    """The session's transcript files, oldest first.

    A segment comes with None; a live file comes with its own stem's segments.
    """
    found: list[tuple[Path, tuple[Path, ...] | None]] = []
    for stem in stems:
        # Listed and ordered as History lists them: the whole stem, then the
        # stamp. _scan_transcript reads only the size-rotated ones.
        segments: tuple[Path, ...] = ()
        try:
            segments = tuple(rotated_segment_paths(sessions_dir, stem))
        except OSError:
            logger.debug("digest: cannot list archive dir for %s", uid)
        found.extend((p, None) for p in segments)

        # Live transcript
        live = sessions_dir / f"{stem}.jsonl"
        if live.is_file():
            found.append((live, segments))
    return found


def _is_rotation(head: str) -> bool:
    """Whether a segment's first record *head* names a size rotation."""
    try:
        header = json.loads(head) if head.strip() else None
    except (ValueError, RecursionError):
        return False
    return isinstance(header, dict) and header.get("reason") == "rotate"


def _message(line: str, path: Path) -> dict | None:
    """*line* as a message record; None for blanks, malformed lines and headers."""
    line = line.strip()
    if not line:
        return None
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        # Malformed line: skip, don't lose the rest. RecursionError too: a
        # line nested past the interpreter's limit raises it from json.loads,
        # and it is not a ValueError.
        logger.debug("digest: skipping malformed line in %r", path)
        return None
    if not isinstance(record, dict) or record.get("_type") in ("metadata", "archive"):
        return None
    return record


def _row_id(record: dict) -> object:
    """What two copies of one message *record* share: its ``meta.mid``, else all of it."""
    meta = record.get("meta")
    return (meta.get("mid") if isinstance(meta, dict) else None) or record


def _rotated_rows(segments: tuple[Path, ...]) -> Generator[dict]:
    """The message records of the newest segment in *segments* that a rotation wrote.

    Segments of any other reason after it (a rewind, a compact) are passed over:
    they leave the rows that rotation moved where they were. One record at a
    time; empty when there is no such segment or it cannot be read.
    """
    for seg in reversed(segments):
        try:
            with open(seg, "rb") as f:
                records = bounded_records(f, seg, cap=_RECORD_CAP, label="digest")
                if not _is_rotation(next(records, "")):
                    continue
                for line in records:
                    record = _message(line, seg)
                    if record is not None:
                        yield record
        except OSError:
            logger.debug("digest: cannot read transcript %r", seg)
        return


def _scan_transcript(
    path: Path, *, segment: bool = False, segments: tuple[Path, ...] = ()
) -> tuple[str, int]:
    """Stream a transcript file and extract (first_user_message, user_turn_count).

    Skips metadata/archive header lines, and any record over ``_RECORD_CAP``
    bytes (see :func:`kiro_crew.jsonl_util.bounded_records`, which also owns
    the decode). An archive *segment* yields nothing unless its header names a
    size rotation, the rule History and search read segments by: any other
    reason holds rows the product discarded (a rewind, a regenerate) or copies
    of rows the live file keeps, and a damaged header proves neither. Never
    raises.

    A live file's *segments* are its stem's archive segments. A rotation
    publishes its segment before it replaces the live file, so a read between
    finds the moved rows at the head of both. The live file's leading records
    are skipped while they are the newest rotated segment's records in order (by
    id where they have one: a rotation moves a tool's result to its own row);
    the first difference ends the skip, which after a finished rotation is the
    first record. Rows repeated within one file still count.
    """
    first_msg = ""
    turn_count = 0
    moved = _rotated_rows(segments)

    try:
        with open(path, "rb") as f:
            records = bounded_records(f, path, cap=_RECORD_CAP, label="digest")
            if segment and not _is_rotation(next(records, "")):
                return "", 0
            pending = None if segment else next(moved, None)
            for line in records:
                record = _message(line, path)
                if record is None:
                    continue
                if pending is not None:
                    if _row_id(record) == _row_id(pending):
                        # Also in the newest segment: the rotation is half done.
                        pending = next(moved, None)
                        continue
                    pending = None
                    moved.close()

                if record.get("role") == "user":
                    content = record.get("content")
                    if isinstance(content, str):
                        turn_count += 1
                        if not first_msg and content.strip():
                            first_msg = _collapse_whitespace(content, 280)
    except OSError:
        logger.debug("digest: cannot read transcript %r", path)
    finally:
        moved.close()

    return first_msg, turn_count


def _scan_cli_log(path: Path) -> tuple[int, int]:
    """Stream a kiro-cli event log and count (user_turns, images).

    User turns are lines with ``kind == "Prompt"``.
    Images are the image blocks in any record's ``data.content``, those a tool
    returned included (see :func:`_content_images`).
    Records over ``_RECORD_CAP`` bytes are skipped (see
    :func:`kiro_crew.jsonl_util.bounded_records`).
    Never raises.
    """
    turns = 0
    images = 0

    try:
        with open(path, "rb") as f:
            for line in bounded_records(f, path, cap=_RECORD_CAP, label="digest"):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    continue

                if not isinstance(record, dict):
                    continue

                kind = record.get("kind")
                if kind == "Prompt":
                    turns += 1

                # Count images in any record's content array
                data = record.get("data")
                if isinstance(data, dict):
                    images += _content_images(data.get("content"))
    except OSError:
        logger.debug("digest: cannot read cli log %r", path)

    return turns, images


def _content_images(content: object) -> int:
    """The image blocks in one record's ``data.content``, those a tool returned included.

    A ``ToolResults`` record puts a tool's blocks one level down, in a
    ``toolResult`` block's own ``data.content`` (the shapes
    :func:`kiro_crew.session_image_repair._iter_image_blocks` lists from its
    survey of real logs). That one level is all this reads, where the repair walk
    recurses per container: the log is agent-writable, and a line nested past
    the recursion limit still parses. A ``Compaction`` snapshot is not read, since
    it repeats images already counted.
    """
    if not isinstance(content, list):
        return 0
    images = 0
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("kind") == "image":
            images += 1
        elif block.get("kind") == "toolResult":
            inner = block.get("data")
            if isinstance(inner, dict) and isinstance(inner.get("content"), list):
                images += sum(
                    1
                    for item in inner["content"]
                    if isinstance(item, dict) and item.get("kind") == "image"
                )
    return images


def _first_message_from_cli(path: Path) -> str:
    """Extract the first user message text from a kiro-cli event log.

    Returns the text of the first Prompt record's first text content item.
    Records over ``_RECORD_CAP`` bytes are skipped (see
    :func:`kiro_crew.jsonl_util.bounded_records`).
    Never raises.
    """
    try:
        with open(path, "rb") as f:
            for line in bounded_records(f, path, cap=_RECORD_CAP, label="digest"):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    continue

                if not isinstance(record, dict):
                    continue

                if record.get("kind") != "Prompt":
                    continue

                data = record.get("data")
                if not isinstance(data, dict):
                    continue

                content = data.get("content")
                if not isinstance(content, list):
                    continue

                for item in content:
                    if isinstance(item, dict) and item.get("kind") == "text":
                        text = item.get("data")
                        if isinstance(text, str) and text.strip():
                            return _collapse_whitespace(text, 280)
                # Prompt found but no text content
                return ""
    except OSError:
        logger.debug("digest: cannot read cli log %r for first_message", path)

    return ""


def _collapse_whitespace(text: str, max_len: int) -> str:
    """Collapse all whitespace runs to single spaces and truncate."""
    collapsed = " ".join(text.split())
    if len(collapsed) > max_len:
        return collapsed[:max_len]
    return collapsed
