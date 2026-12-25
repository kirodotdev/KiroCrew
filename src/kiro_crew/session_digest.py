"""Lazy per-session detail: first message, real turn count, image count.

Called once when a row expands in the storage inventory UI.  Reads files one
capped record at a time so neither a multi-GB session nor a single crafted
newline-free line loads into memory.  Degrades to empty/zero on any malformed,
over-cap, or unreadable file rather than raising.
"""

from __future__ import annotations

import json
import logging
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

    # Collect all transcript files for this session, ordered oldest first:
    # archive segments, then the live file, each with whether it is a segment.
    transcript_files: list[tuple[Path, bool]] = []

    for stem in stems:
        # Listed and ordered as History lists them: the whole stem, then the
        # stamp. _scan_transcript reads only the size-rotated ones.
        try:
            transcript_files.extend((p, True) for p in rotated_segment_paths(sessions_dir, stem))
        except OSError:
            logger.debug("digest: cannot list archive dir for %s", uid)

        # Live transcript
        live = sessions_dir / f"{stem}.jsonl"
        if live.is_file():
            transcript_files.append((live, False))

    for path, segment in transcript_files:
        fm, tc = _scan_transcript(path, segment=segment)
        if not first_message and fm:
            first_message = fm
        turns += tc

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


def _scan_transcript(path: Path, *, segment: bool = False) -> tuple[str, int]:
    """Stream a transcript file and extract (first_user_message, user_turn_count).

    Skips metadata/archive header lines, and any record over ``_RECORD_CAP``
    bytes (see :func:`kiro_crew.jsonl_util.bounded_records`, which also owns
    the decode). An archive *segment* yields nothing unless its header names a
    size rotation, the rule History and search read segments by: any other
    reason holds rows the product discarded (a rewind, a regenerate) or copies
    of rows the live file keeps, and a damaged header proves neither. Never
    raises.
    """
    first_msg = ""
    turn_count = 0

    try:
        with open(path, "rb") as f:
            records = bounded_records(f, path, cap=_RECORD_CAP, label="digest")
            if segment:
                head = next(records, "")
                try:
                    header = json.loads(head) if head.strip() else None
                except (ValueError, RecursionError):
                    header = None
                if not isinstance(header, dict) or header.get("reason") != "rotate":
                    return "", 0
            for line in records:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    # Malformed line: skip, don't lose the rest. RecursionError
                    # too: a line nested past the interpreter's limit raises it
                    # from json.loads, and it is not a ValueError.
                    logger.debug("digest: skipping malformed line in %r", path)
                    continue

                if not isinstance(record, dict):
                    continue

                # Skip metadata and archive header lines
                if record.get("_type") in ("metadata", "archive"):
                    continue

                if record.get("role") == "user":
                    content = record.get("content")
                    if isinstance(content, str):
                        turn_count += 1
                        if not first_msg and content.strip():
                            first_msg = _collapse_whitespace(content, 280)
    except OSError:
        logger.debug("digest: cannot read transcript %r", path)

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
