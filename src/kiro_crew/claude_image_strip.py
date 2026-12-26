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
from kiro_crew.acp.claude_settings_sources import claude_config_dir
from kiro_crew.atomic_write import replace_with_retry_checked

IMAGE_REMOVED_NOTE = (
    "[this image loaded and was seen, then was removed because the conversation "
    "grew too big to send. Read it again smaller, one at a time, if still needed]"
)

_IMAGE_MARK = '"image"'


def transcript_path(session_id: str) -> Path | None:
    """The transcript of *session_id*, or None when there is not exactly one."""
    try:
        if str(uuid.UUID(session_id)) != session_id:
            return None
    except ValueError:
        return None
    config = claude_config_dir()
    if config is None:
        return None
    found = list((config / "projects").glob(f"*/{session_id}.jsonl"))
    return found[0] if len(found) == 1 and not found[0].is_symlink() else None


def _strip(value: Any) -> tuple[Any, int]:
    """*value* with every image block replaced by a text note, and how many were."""
    if isinstance(value, list):
        pairs = [_strip(item) for item in value]
        return [item for item, _ in pairs], sum(n for _, n in pairs)
    if not isinstance(value, dict):
        return value, 0
    if value.get("type") == "image":
        # ``source`` is a content block; ``file`` is the Read tool's own result record.
        if isinstance(value.get("source"), dict) or isinstance(value.get("file"), dict):
            return {"type": "text", "text": IMAGE_REMOVED_NOTE}, 1
    out: dict[str, Any] = {}
    count = 0
    for key, item in value.items():
        out[key], n = _strip(item)
        count += n
    return out, count


def _stripped_line(line: str) -> tuple[str, int]:
    if _IMAGE_MARK not in line:
        return line, 0
    try:
        row = json.loads(line)
    except ValueError:
        return line, 0
    row, count = _strip(row)
    if not count:
        return line, 0
    return json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n", count


def has_images(path: Path) -> bool:
    """Whether the transcript carries at least one image block."""
    with path.open(encoding="utf-8", newline="") as source:
        return any(_stripped_line(line)[1] for line in source)


def strip_images(path: Path) -> int:
    """Replace every image block in *path*; returns how many were replaced.

    The file is left untouched when it carries none, or when it changed while it
    was being read.
    """
    before = path.stat()
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    temp = Path(name)
    try:
        total = 0
        with (
            path.open(encoding="utf-8", newline="") as source,
            os.fdopen(handle, "w", encoding="utf-8", newline="") as target,
        ):
            for line in source:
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
