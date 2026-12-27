"""File-change snapshots for kiro-cli's v3 write tools, whose arguments name no ``command``.

``_snapshot_write_target`` hands such a call here: ``fs_write`` / ``fs_append`` send
``{path, text}`` and ``str_replace`` sends ``{path, oldStr, newStr, replace_all}``,
and the diff content block names the file as a ``file://`` URI.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import _share_as_drive, validate_file_path
    from kiro_crew.dashboard.chat_turn.file_changes import (
        _MAX_RECONSTRUCT_BYTES,
        _MAX_SNAPSHOT_PATH_CHARS,
        _classify_str_replace_read,
        _disk_digest,
        _lf_newlines,
        _truncate_snapshot,
    )

# The argument keys of kiro-cli v3's write tools, which name no ``command``:
# ``fs_write`` / ``fs_append`` send ``{path, text}`` and ``str_replace`` sends
# ``{path, oldStr, newStr, replace_all}``.
_COMMANDLESS_WRITE_KEYS = frozenset({"path", "text", "oldStr", "newStr", "replace_all"})

# A Windows drive whose colon kiro-cli percent-encoded (``file:///d%3A/...``).
# ``url2pathname`` finds a drive only by a literal colon, so it read this one as
# a rootless ``\d:\...`` that no tool path ever equals.
_ENCODED_DRIVE = re.compile(r"^/([A-Za-z])%3[Aa](?=/|$)")


def _content_block_path(diff_path: str) -> str:
    """The local path a diff content block names, or ``""``.

    kiro-cli's v3 engine names the file as a ``file://`` URI; older shapes use a
    plain path. A URI for another host, or any other scheme, names no local file.
    """
    if not diff_path.startswith("file:"):
        return diff_path
    parsed = urlparse(diff_path)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        return ""
    encoded = _ENCODED_DRIVE.sub(r"/\1:", parsed.path)
    if os.name == "posix" and encoded.startswith("//"):
        # Python 3.12's POSIX ``url2pathname`` only unquotes. From 3.14 it refuses
        # ``//<host>/...``, or drops the host when it is this machine's own name.
        return unquote(encoded)
    return url2pathname(encoded)


def _same_spelling(path: str) -> str:
    """One spelling of a local path for comparing a call's path with its block's.

    Case-folded where the filesystem is (``normcase``): on Windows the block names
    the drive ``d:`` while the call's path says ``D:``.
    """
    return os.path.normcase(os.path.normpath(os.path.expanduser(path)))


def _snapshot_commandless_write(
    raw_params: dict, diff_old_text: str | None, diff_path: str
) -> dict | None:
    """Snapshot a kiro-cli v3 write, whose arguments carry no ``command``.

    The v3 write tools send ``fs_write`` / ``fs_append`` as ``{path, text}``
    and ``str_replace`` as ``{path, oldStr, newStr, replace_all}``. The
    arguments alone cannot tell a whole-file write from an append, and the
    first frame lands while the write may already be running, so a disk read
    here could record the file after the write. The before is taken from the
    frame whose diff content block names this same file: its ``oldText`` is
    the whole file as the call found it, for all three tools, built before the
    write, so it also carries ``pre_call_digest`` (``_settle_failed_write``).
    A successful str_replace of a large file sends no such block, so its other
    frames take the strReplace reconstruction instead, marked ``args_before``
    for its own block to replace (``_record_turn_snapshot``); a text write's
    other frames return None. The first before per file is kept, so a later
    write in the turn cannot replace it.

    Any other argument shape (another harness's write tool) returns None, as
    it did before this shape was read.
    """
    path = raw_params.get("path")
    if not isinstance(path, str) or not path or len(path) > _MAX_SNAPSHOT_PATH_CHARS:
        return None
    if not set(raw_params) <= _COMMANDLESS_WRITE_KEYS:
        return None
    block_path = _content_block_path(diff_path) if isinstance(diff_path, str) else ""
    if (
        not isinstance(diff_old_text, str)
        or not block_path
        or _same_spelling(block_path) != _same_spelling(path)
    ):
        return _snapshot_blockless_replace(raw_params, path)
    canonical = validate_file_path(_share_as_drive(path))
    if canonical is None:
        return None
    # The turn-end after is read from disk with newlines folded to LF
    # (``_safe_read_file_text``), so the before is folded the same way: a CRLF
    # file would otherwise count every line as changed.
    old_text = _lf_newlines(diff_old_text)
    before = _truncate_snapshot(old_text)
    snapshot: dict[str, Any] = {
        "path": path,
        "canonical_path": canonical,
        "content": before.content,
        "truncated": before.truncated,
    }
    if len(old_text) <= _MAX_RECONSTRUCT_BYTES:
        snapshot["full_content"] = old_text
        snapshot["pre_call_digest"] = _disk_digest(old_text)
    return snapshot


def _snapshot_blockless_replace(raw_params: dict, path: str) -> dict | None:
    """A v3 str_replace frame with no block for its file: the strReplace reconstruction, or None.

    A read proven pre-write is the file as the call found it, so it carries
    ``pre_call_digest`` and a failed call that left it alone is dropped.

    shortcut: a reverse substitution assumes the read holds this call's write
    alone. A later write landing before the dashboard reads this call's frame
    (parallel calls, a lagging loop) passes its guard and gives a before that
    already holds the later edit. The v2 strReplace path has the same exposure;
    upgrade when the backend sends a pre-write block for every call. A read
    the classifier cannot decide (``oldStr`` inside ``newStr``, read after the
    write) records nothing, so that edit stays off the card.
    """
    if (
        not isinstance(raw_params.get("oldStr"), str)
        or (canonical := validate_file_path(_share_as_drive(path))) is None
    ):
        return None
    replace = {"oldStr": raw_params["oldStr"], "newStr": raw_params.get("newStr")}
    before, _, pre_write = _classify_str_replace_read(
        path, {**replace, "replaceAll": raw_params.get("replace_all")}
    )
    if before is None:
        return None
    cut = _truncate_snapshot(before)
    snapshot: dict[str, Any] = {
        "path": path,
        "canonical_path": canonical,
        "content": cut.content,
        "truncated": cut.truncated,
        "full_content": before,
        "args_before": True,
    }
    if pre_write:
        snapshot["pre_call_digest"] = _disk_digest(before)
    return snapshot
