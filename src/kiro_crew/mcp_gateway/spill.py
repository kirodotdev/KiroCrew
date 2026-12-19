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

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.atomic_write import _write_all
from kiro_crew.config.paths import config_dir
from kiro_crew.json_line import parse_json_object_line

logger = logging.getLogger(__name__)

# Truncation prefix size — first 16 KiB of the original text content kept
# inline so the agent has enough context to decide whether to read the file.
_INLINE_PREFIX_BYTES = 16 * 1024

# Spill directory (created mode 0700 on first use).
_SPILL_DIR_NAME = "mcp_spill"

# Max age (seconds) for spill files — older ones are cleaned on startup.
_SPILL_MAX_AGE_SECS = 24 * 60 * 60  # 24 hours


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
    """
    spill_dir = _spill_dir()
    if platform_compat.is_link_or_junction(spill_dir) or not spill_dir.is_dir():
        return 0
    now = time.time()
    deleted = 0
    try:
        for entry in spill_dir.iterdir():
            try:
                st = entry.lstat()  # never follows — a symlink reports itself
                if not stat_mod.S_ISREG(st.st_mode):
                    continue  # skip symlinks / dirs / anything non-regular
                if (now - st.st_mtime) > _SPILL_MAX_AGE_SECS:
                    entry.unlink()
                    deleted += 1
            except OSError:
                continue
    except OSError:
        pass
    if deleted:
        logger.info("spill cleanup: removed %d files older than 24h", deleted)
    return deleted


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
        timestamp = int(time.time())
        safe_server = _sanitize_server_name(server_name)
        # Plain text, one text item after another, so the agent pages through it
        # with its file read tool by line range. The JSON-RPC line was a single
        # line, which only a shell can slice, and on Windows each of those shell
        # reads asked for approval.
        filename = f"{safe_server}-{request_id}-{timestamp}.txt"
        full_text = "\n\n".join(
            item["text"]
            for item in content_list
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        )
        spilled = full_text.encode("utf-8", "surrogatepass")

        spill_dir = _spill_dir()
        # Never operate through a linked spill dir (agent-swappable): an
        # attacker-planted link would redirect the write outside the data home.
        # ``is_link_or_junction``, not ``Path.is_symlink()``: a Windows directory
        # JUNCTION is a reparse point ``is_symlink()`` answers False for, and it
        # is the only directory link an unprivileged Windows writer can plant.
        if platform_compat.is_link_or_junction(spill_dir):
            logger.warning("spill dir is a link — refusing to spill")
            return line
        # Not a bare mkdir(mode=0o700): that is umask-masked, is ignored for
        # an already-existing directory, and is inert on Windows -- yet this
        # directory holds spilled tool responses, which are exactly the
        # payloads that may carry secrets.
        platform_compat.make_owner_only_dir(spill_dir)
        spill_path = spill_dir / filename

        # Exclusive, no-follow write: O_EXCL refuses ANY pre-existing entry
        # at the path (including a pre-planted symlink, so nothing can make
        # this write land on another file), and O_NOFOLLOW backstops it.
        # O_BINARY: in Windows text mode every "\n" is written as "\r\n".
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        if hasattr(os, "O_NOFOLLOW"):
            open_flags |= os.O_NOFOLLOW
        fd = os.open(str(spill_path), open_flags, 0o600)
        made: os.stat_result | None = None
        try:
            try:
                made = os.fstat(fd)
                _write_all(fd, spilled, spill_path)
            finally:
                os.close(fd)
        except BaseException:
            # A file holding part of the result must not stay where the agent may
            # read it as the whole one; the original response goes instead. The name is
            # removed only while it still holds the file this call made.
            if made is not None:
                with contextlib.suppress(OSError):
                    pinned_fs.unlink_verified_by_name(
                        spill_dir, filename, (made.st_dev, made.st_ino)
                    )
            raise
        abs_path = str(spill_path.resolve())

        # Truncate each text item's content to first 16 KiB + marker
        total_bytes = len(spilled)
        rewritten_content = []
        for item in content_list:
            if isinstance(item, dict) and item.get("type") == "text" and "text" in item:
                text = item["text"]
                if len(text.encode("utf-8")) > _INLINE_PREFIX_BYTES:
                    truncated = text.encode("utf-8")[:_INLINE_PREFIX_BYTES].decode("utf-8", errors="ignore")
                    marker = (
                        f"\n\n[KiroCrew: response truncated -- full {total_bytes} bytes "
                        f"at {abs_path}, as plain text. Read a range of lines with "
                        "your file read tool; do not load it whole.]"
                    )
                    rewritten_content.append({**item, "text": truncated + marker})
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
