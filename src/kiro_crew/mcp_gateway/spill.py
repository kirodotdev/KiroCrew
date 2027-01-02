"""Spill-to-file for oversized MCP tool responses.

When a tool/call result exceeds ``response_spill_threshold_bytes``, the full
text payload is written to a sidecar file under ``<config_dir>/mcp_spill/`` and
the in-band response is truncated to the first 16 KiB plus a marker telling
the agent where to find the full content. Non-tool-result frames, errors, and
small responses pass through untouched.

Any failure in the spill path (disk full, permission denied, parse error) is
swallowed and the original unmodified response forwarded — the happy path is
never broken.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import stat as stat_mod
import time
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.config.paths import config_dir
from kiro_crew.json_line import parse_json_object_line

logger = logging.getLogger(__name__)

# Truncation prefix size — first 16 KiB of the original text content kept
# inline so the agent has enough context to decide whether to read the file.
_INLINE_PREFIX_BYTES = 16 * 1024

# Spill directory (created mode 0700 on first use).
_SPILL_DIR_NAME = "mcp_spill"

# Max age (seconds) for spill files — older ones are cleaned on gatewayd
# startup and hourly while it runs.
_SPILL_MAX_AGE_SECS = 24 * 60 * 60


def _spill_dir() -> Path:
    """Return the spill directory path (does NOT create it)."""
    return config_dir() / _SPILL_DIR_NAME


def _sanitize_server_name(name: str) -> str:
    """Remove characters unsafe for filenames."""
    return re.sub(r"[^a-zA-Z0-9_\-]", "_", name)[:64]


def cleanup_old_spill_files() -> int:
    """Delete spill files older than 24h. Returns count deleted. Best-effort.

    Link-hardened: ``is_dir()``/``is_file()``/``stat()`` all FOLLOW
    symlinks, so an agent that swapped the spill dir (or planted a link
    inside it) could otherwise aim this sweep at an arbitrary directory and
    have the gateway delete 24h-old files there (confused deputy). The dir
    itself and every entry are checked with lstat semantics; links are
    skipped, never followed.

    ``is_link_or_junction``, not ``Path.is_symlink()``: a Windows directory
    JUNCTION is a reparse point ``is_symlink()`` answers False for while
    ``is_dir()`` answers True, and it is the only directory link an
    unprivileged Windows writer can plant. An ``is_symlink()`` guard let a
    junction at the spill dir name through, so the sweep followed it and
    deleted 24h-old files under the junction's target.

    Every delete goes through a handle of the folder (``pinned_directory``), so
    one swapped for a link after the check loses nothing in the link's target.
    A folder that cannot be opened that way is left alone.
    """
    spill_dir = _spill_dir()
    if platform_compat.is_link_or_junction(spill_dir) or not spill_dir.is_dir():
        return 0
    now = time.time()
    deleted = 0
    with contextlib.suppress(OSError):
        with platform_compat.pinned_directory(spill_dir, links_only=True) as held:
            for name in held.names():
                st = held._lstat(name)  # never follows — a symlink reports itself
                if st is None or not stat_mod.S_ISREG(st.st_mode):
                    continue  # skip symlinks / dirs / anything non-regular
                if (now - st.st_mtime) > _SPILL_MAX_AGE_SECS:
                    with contextlib.suppress(OSError):
                        held.unlink(name)
                        deleted += 1
    if deleted:
        logger.info("spill cleanup: removed %d files older than 24h", deleted)
    return deleted


def save_text(text: str, server_name: str, name: str) -> tuple[str, int]:
    """Write *text* to its own owner-only file in the spill folder: its path and size.

    The folder is agent-swappable, so it is opened once without following a link and the
    file is created in what was opened (``temp_result_copy``, the folder's other writer).
    O_EXCL refuses any entry already at the name. Raises, and leaves no file, when the folder
    is a link, was replaced meanwhile, or the text cannot be written.
    """
    from kiro_crew.mcp_gateway import temp_result_copy

    filename = f"{_sanitize_server_name(server_name)}-{name}-{int(time.time())}.txt"
    data = text.encode("utf-8", "surrogatepass")
    folder = temp_result_copy._open_spill_dir()
    try:
        fd = folder.create(filename)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
                path = _spill_dir().resolve() / filename
                # On Windows the open folder and those above it cannot be renamed.
                if not platform_compat.IS_WINDOWS and not os.path.samestat(
                    os.fstat(out.fileno()), os.lstat(path)
                ):
                    raise OSError("the spill folder was replaced")
        except BaseException:
            folder.unlink(filename)
            raise
    finally:
        folder.close()
    return str(path), len(data)


def shortened(
    text: str, path: str, size: int, room: int, *, tail: int = 0, encoding: str = "utf-8"
) -> str:
    """The first *room* of *text*, the marker naming *path*, and the last *tail* of it.

    Both are counted in units of *encoding*: bytes, or UTF-16 units for ``utf-16-le``. No
    character is split.
    """
    width = 2 if encoding == "utf-16-le" else 1
    data = text.encode(encoding, "surrogatepass")
    head = data[: room * width].decode(encoding, "ignore")
    end = data[-tail * width :].decode(encoding, "ignore") if tail else ""
    return f"{head}{_marker(path, size)}" + (f"\n\n{end}" if end else "")


def _marker(path: str, size: int) -> str:
    return (
        f"\n\n[Kiro Crew: response truncated -- full {size} bytes "
        f"at {path}, as plain text. Read a range of lines with "
        "your file read tool; do not load it whole.]"
    )


def maybe_spill_response(
    line: bytes,
    server_name: str,
    threshold_bytes: int,
) -> bytes:
    """If ``line`` is an oversized tool/call result, spill and truncate.

    Returns the (possibly rewritten) line to forward. On any failure
    returns the original ``line`` unmodified.
    """
    if len(line) <= threshold_bytes:
        return line

    msg = parse_json_object_line(line)
    if msg is None:
        return line  # not a JSON object — pass through

    # Only spill tool/call results (has result.content list with text items)
    result = msg.get("result")
    if not isinstance(result, dict):
        return line
    content_list = result.get("content")
    if not isinstance(content_list, list):
        return line

    # Only a tools/call result with a text item the cut below shortens: the sidecar
    # holds what the cut leaves out, so a result whose bulk is an image beside short
    # text (a browser screenshot asked inline) is forwarded whole and leaves no copy.
    has_long_text = any(
        isinstance(item, dict)
        and item.get("type") == "text"
        and isinstance(item.get("text"), str)
        and len(item["text"].encode("utf-8", "surrogatepass")) > _INLINE_PREFIX_BYTES
        for item in content_list
    )
    if not has_long_text:
        return line

    # Spill the full text to file
    try:
        msg_id = msg.get("id", "unknown")
        request_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(msg_id))[:64]
        # Plain text, one text item after another, so the agent pages through it
        # with its file read tool by line range. The JSON-RPC line was a single
        # line, which only a shell can slice, and on Windows each of those shell
        # reads asked for approval.
        full_text = "\n\n".join(
            item["text"]
            for item in content_list
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        )
        abs_path, total_bytes = save_text(full_text, server_name, request_id)

        # Truncate each text item's content to first 16 KiB + marker
        rewritten_content = []
        for item in content_list:
            if isinstance(item, dict) and item.get("type") == "text" and "text" in item:
                text = item["text"]
                if len(text.encode("utf-8")) > _INLINE_PREFIX_BYTES:
                    cut = shortened(text, abs_path, total_bytes, _INLINE_PREFIX_BYTES)
                    rewritten_content.append({**item, "text": cut})
                else:
                    rewritten_content.append(item)
            else:
                rewritten_content.append(item)

        # Rebuild the response with truncated content
        rewritten_msg = dict(msg)
        rewritten_msg["result"] = {**result, "content": rewritten_content}
        rewritten_line = json.dumps(rewritten_msg, separators=(",", ":")).encode("utf-8") + b"\n"

        logger.info(
            "spill: %s response %s spilled to %s (%d bytes -> %d inline)",
            server_name, msg_id, abs_path, total_bytes, len(rewritten_line),
        )
        return rewritten_line

    except Exception:
        # Any failure in spill path -> forward original unmodified
        logger.warning(
            "spill: failed to write oversized response for %s; forwarding original",
            server_name, exc_info=True,
        )
        return line
