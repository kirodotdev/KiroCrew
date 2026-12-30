"""Take the images out of a Claude Code transcript too big to send in one request.

Claude Code re-sends the whole history every turn, so once the images in it push a
request past the provider's size limit, every later turn is refused. Replacing each
image block with a short note keeps the rest of the conversation word for word.

The file is rewritten in place: a temporary file beside it is renamed over it, so no
second copy is left behind. Run it only while the session's process is down, because
Claude Code appends to the file.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.agent_sdk.claude_transcripts import claude_config_dirs
from kiro_crew.atomic_write import replace_with_retry_checked

IMAGE_REMOVED_NOTE = (
    "[this image was removed because the conversation grew too big to send. "
    "Read it again, smaller and one at a time, if its contents are needed]"
)

_IMAGE_MARK = '"image"'
_BOUNDARY_MARK = '"compact_boundary"'


def transcript_path(session_id: str) -> Path | None:
    """The transcript of *session_id*, or None when there is not exactly one.

    Searched in every Claude config directory (:func:`claude_config_dirs`), so a
    harness profile's transcript is found too.
    """
    try:
        if str(uuid.UUID(session_id)) != session_id:
            return None
    except ValueError:
        return None
    found = [
        path
        for root in claude_config_dirs()
        for path in (root / "projects").glob(f"*/{session_id}.jsonl")
    ]
    return found[0] if len(found) == 1 and not found[0].is_symlink() else None


def _is_image(block: Any) -> bool:
    """Whether *block* is an image the next request would send."""
    return (
        isinstance(block, dict)
        and block.get("type") == "image"
        and isinstance(block.get("source"), dict)
    )


def _strip_blocks(blocks: list[Any]) -> tuple[list[Any], int]:
    """*blocks* with each image replaced by a note, and how many were."""
    out: list[Any] = []
    count = 0
    for block in blocks:
        if _is_image(block):
            out.append({"type": "text", "text": IMAGE_REMOVED_NOTE})
            count += 1
            continue
        if (
            isinstance(block, dict)
            and block.get("type") == "tool_result"
            and isinstance(block.get("content"), list)
        ):
            inner, n = _strip_blocks(block["content"])
            if n:
                block = {**block, "content": inner}
                count += n
        out.append(block)
    return out, count


def _strip_row(row: Any) -> int:
    """Replace, in place, the images *row* carries; returns how many were.

    Only the shapes Claude Code sends to the model are touched: the message's own
    content blocks, the content of a tool result among them, and the Read tool's
    image record. A tool call's arguments are left as they were recorded.
    """
    if not isinstance(row, dict):
        return 0
    count = 0
    message = row.get("message")
    if isinstance(message, dict) and isinstance(message.get("content"), list):
        message["content"], n = _strip_blocks(message["content"])
        count += n
    result = row.get("toolUseResult")
    if (
        isinstance(result, dict)
        and result.get("type") == "image"
        and isinstance(result.get("file"), dict)
    ):
        row["toolUseResult"] = {"type": "text", "text": IMAGE_REMOVED_NOTE}
        count += 1
    elif isinstance(result, list):
        row["toolUseResult"], n = _strip_blocks(result)
        count += n
    return count


def _stripped_line(line: str) -> tuple[str, int]:
    if _IMAGE_MARK not in line:
        return line, 0
    try:
        row = json.loads(line)
    except ValueError:
        return line, 0
    count = _strip_row(row)
    if not count:
        return line, 0
    return json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n", count


def _is_boundary(line: str) -> bool:
    if _BOUNDARY_MARK not in line:
        return False
    try:
        row = json.loads(line)
    except ValueError:
        return False
    return (
        isinstance(row, dict)
        and row.get("type") == "system"
        and row.get("subtype") == "compact_boundary"
    )


def _resumed_from(path: Path) -> int:
    """The line a resume starts from: just after the last compaction, else 0.

    A resume sends only what follows the last compaction, so images before it
    neither grow the request nor are worth taking out.
    """
    start = 0
    with path.open(encoding="utf-8", newline="") as source:
        for number, line in enumerate(source):
            if _is_boundary(line):
                start = number + 1
    return start


def has_images(path: Path) -> bool:
    """Whether the history a resume sends carries at least one image."""
    start = _resumed_from(path)
    with path.open(encoding="utf-8", newline="") as source:
        return any(_stripped_line(line)[1] for number, line in enumerate(source) if number >= start)


def strip_images(path: Path) -> int:
    """Replace the images a resume would send; returns how many were replaced.

    Lines before the last compaction are copied as they are. The file is left
    untouched when it carries none, or when it changed while it was being read.
    """
    before = path.stat()
    start = _resumed_from(path)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    temp = Path(name)
    try:
        total = 0
        with (
            path.open(encoding="utf-8", newline="") as source,
            os.fdopen(handle, "w", encoding="utf-8", newline="") as target,
        ):
            for number, line in enumerate(source):
                if number >= start:
                    line, count = _stripped_line(line)
                    total += count
                target.write(line)
        if not total:
            return 0

        def _unchanged() -> None:
            after = path.stat()
            if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise OSError("the transcript changed while it was being rewritten")

        platform_compat.chmod_safe(temp, before.st_mode & 0o777)
        replace_with_retry_checked(temp, path, _unchanged)
        return total
    finally:
        temp.unlink(missing_ok=True)
