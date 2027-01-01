"""Pre-write file snapshots for the write tools of harnesses other than kiro-cli.

``_snapshot_write_target`` reads kiro-cli's argument shapes (``command`` plus
``path``/``text``/``oldStr``/``newStr``). The other harnesses name their files
under other keys, so their edits recorded no snapshot and their replies carried
no file-change chip. The shapes read here are the live ones:

* opencode ``write`` ``{filePath, content}`` and ``edit``
  ``{filePath, oldString, newString, replaceAll}``;
* pi ``write`` ``{path, content}`` and ``edit`` ``{path, edits}``;
* claude ``Write`` ``{file_path, content}``, ``Edit``
  ``{file_path, old_string, new_string, replace_all}`` and ``MultiEdit``
  ``{file_path, edits}``; deepseek's ``write`` sends claude's ``Write`` shape;
* claude ``NotebookEdit`` ``{notebook_path, cell_id, new_source, cell_type, edit_mode}``
  and MiMo Code ``notebook_edit`` ``{notebook_path, cell_id, new_source}``;
* Antigravity ``edit_file`` ``{TargetFile, TargetContent, ReplacementContent,
  StartLine, EndLine, AllowMultiple, Instruction, Description}``, its edit of an
  existing file (its ``create_file`` asks under one id and writes under another,
  ``acp/antigravity_new_file_ask.py``, so it is not read here);
* Copilot CLI ``apply_patch``, whose ``rawInput`` is the patch text itself;
* opencode ``apply_patch`` ``{patchText}`` and MiMo Code's ``{patch_text}``, the
  same patch text as the call's only argument.

Each of these frames arrives before the call's permission request, so the write
has not run and the before is read from disk (``_disk_before_snapshot``). A path
the call spells relative to the session's working directory is joined to it;
without an absolute working directory such a path names no file Crew can pin and
is skipped. ``validate_file_path`` refuses sensitive paths exactly as it does for
kiro-cli's writes.
"""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, Any

from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import _share_as_drive, validate_file_path
    from kiro_crew.dashboard.chat_turn.file_change_blobs import _snapshot_before_blob
    from kiro_crew.dashboard.chat_turn.file_changes import (
        _MAX_SNAPSHOT_PATH_CHARS,
        _WRITE_COMMANDS,
        _disk_before_snapshot,
        _snapshot_write_target,
    )

#: (path key, every key the tool sends). A frame is read as one of these writes
#: when its keys, reserved ``__`` arguments (the tool purpose) aside, are a subset of one shape
#: and include a key beyond the path: a path alone is also how a read starts
#: (claude streams ``{file_path}`` first for both its Read and its Edit).
_HARNESS_WRITE_SHAPES: tuple[tuple[str, frozenset[str]], ...] = (
    ("filePath", frozenset({"filePath", "content"})),
    ("filePath", frozenset({"filePath", "oldString", "newString", "replaceAll"})),
    ("path", frozenset({"path", "content"})),
    ("path", frozenset({"path", "edits"})),
    ("file_path", frozenset({"file_path", "content"})),
    ("file_path", frozenset({"file_path", "old_string", "new_string", "replace_all"})),
    ("file_path", frozenset({"file_path", "edits"})),
    (
        "notebook_path",
        frozenset({"notebook_path", "cell_id", "new_source", "cell_type", "edit_mode"}),
    ),
    (
        "TargetFile",
        frozenset(
            {
                "TargetFile",
                "TargetContent",
                "ReplacementContent",
                "StartLine",
                "EndLine",
                "AllowMultiple",
                "Instruction",
                "Description",
            }
        ),
    ),
)

_PATCH_FILE_HEADERS = ("*** Add File: ", "*** Update File: ", "*** Delete File: ", "*** Move to: ")

#: The argument an ``apply_patch`` call sends its patch text in, when that text
#: is the call's only argument (opencode's spelling, then MiMo Code's).
_PATCH_PARAM_KEYS = frozenset({"patchText", "patch_text"})


def _argument_keys(raw_params: dict) -> set[Any]:
    """*raw_params*' keys, the reserved ``__`` arguments (the tool purpose) aside."""
    return {key for key in raw_params if not (isinstance(key, str) and key.startswith("__"))}


def _harness_write_path(raw_params: dict) -> str | None:
    """The file a non-kiro write tool's arguments name, or None for any other shape."""
    keys = _argument_keys(raw_params)
    for path_key, shape in _HARNESS_WRITE_SHAPES:
        if path_key in keys and len(keys) > 1 and keys <= shape:
            path = raw_params[path_key]
            return path if isinstance(path, str) else None
    return None


def _patch_file_paths(patch: str) -> list[str]:
    """The files an apply_patch envelope adds, updates, deletes or moves to, in order."""
    if not patch.startswith("*** Begin Patch"):
        return []
    paths: list[str] = []
    for line in patch.split("\n"):
        line = line.removesuffix("\r")
        header = next((h for h in _PATCH_FILE_HEADERS if line.startswith(h)), None)
        if header is None:
            continue
        path = line[len(header) :].strip()
        if path and path not in paths:
            paths.append(path)
    return paths


def _patch_param_paths(raw_params: dict) -> list[str]:
    """The files an ``apply_patch`` call whose only argument is its patch text names."""
    keys = _argument_keys(raw_params)
    if len(keys) != 1 or not keys <= _PATCH_PARAM_KEYS:
        return []
    patch = raw_params[keys.pop()]
    return _patch_file_paths(patch) if isinstance(patch, str) else []


def _anchored(path: str, cwd: str) -> str | None:
    """*path* as an absolute path, joined to *cwd* when relative, else None."""
    if not path or "\x00" in path:
        return None
    if not os.path.isabs(path):
        if not (cwd and os.path.isabs(cwd)):
            return None
        path = os.path.join(cwd, path)
    return path if len(path) <= _MAX_SNAPSHOT_PATH_CHARS else None


def _named_write_paths(raw_params: dict, cwd: str) -> list[str]:
    """The absolute paths a permission request to write files names, before it has a diff:
    a whole-file write, or the files of a patch."""
    # The harness's own shapes; then Kiro's, which name their text apart from the others.
    path = _harness_write_path(raw_params)
    if path is None and ("text" in raw_params or raw_params.get("command") == "create"):
        path = raw_params.get("path")
    named = [path] if isinstance(path, str) else _patch_param_paths(raw_params)
    paths = (_anchored(os.path.expanduser(name), cwd) for name in named)
    return [anchored for anchored in paths if anchored]


def _in_session(path: Any, cwd: str) -> Any:
    """A kiro-cli call's relative *path* joined to the session's absolute *cwd*.

    kiro-cli resolves a relative path in the session's folder, never the gateway's.
    Anything else (a path that is absolute or ``~``-expands to one, a ``file:`` one, an
    empty or non-string value, or no absolute *cwd*) is returned as it is.
    """
    if not path or not isinstance(path, str) or path.startswith("file:"):
        return path
    if os.path.isabs(os.path.expanduser(path)) or not (cwd and os.path.isabs(cwd)):
        return path
    return os.path.join(cwd, path)


def _client_cwd(client: Any) -> str:
    """The session working directory *client* reports, ``""`` when it names none."""
    cwd = getattr(client, "cwd", "")
    return cwd if isinstance(cwd, str) else ""


def _marked_if_missing(snapshot: dict[str, Any]) -> dict[str, Any]:
    """*snapshot*, with ``before_missing`` set to the probed path when nothing is there.

    The probe is the canonical path the snapshot read, so a ``~`` spelling names the
    same file. A failed call that leaves it empty provably changed nothing, and
    ``_settle_failed_write`` drops its entry instead of showing an unverified write.
    """
    probed = snapshot.get("canonical_path") or snapshot["path"]
    if not os.path.lexists(probed):
        snapshot["before_missing"] = probed
    return snapshot


def _snapshot_tool_writes(event: Any, cwd: str = "") -> list[dict[str, Any]]:
    """Every pre-write snapshot one tool-call event yields, for ``_record_turn_snapshot``.

    Each snapshot whose path holds nothing yet is marked (``_marked_if_missing``).
    kiro-cli's shapes go to ``_snapshot_write_target`` first, a relative path and
    block path joined to the session's folder (``_in_session``), and when it
    takes the event, nothing else is read. Otherwise a
    non-kiro write shape (the module docstring) is snapshotted from disk. An MCP
    call is never read as a builtin write, and a bare patch string whose display
    text was redacted is skipped, because its paths may differ from the ones
    written.
    """
    raw_params = getattr(event, "raw_tool_params", None)
    kiro_params = raw_params
    if isinstance(raw_params, dict) and "path" in raw_params:
        kiro_params = {**raw_params, "path": _in_session(raw_params["path"], cwd)}
    snapshot = _snapshot_write_target(
        kiro_params,
        diff_old_text=getattr(event, "diff_old_text", None),
        diff_path=_in_session(getattr(event, "diff_path", "") or "", cwd),
    )
    if snapshot:
        diff_old_text = getattr(event, "diff_old_text", None)
        return [_marked_if_missing(_snapshot_before_blob(snapshot, raw_params, diff_old_text))]
    if getattr(event, "mcp_server_name", ""):
        return []
    if isinstance(raw_params, dict):
        named = _harness_write_path(raw_params)
        paths = [named] if named else _patch_param_paths(raw_params)
    elif (
        raw_params is None
        and getattr(event, "tool_kind", "") == "edit"
        and not getattr(event, "tool_input_redacted", False)
        and isinstance(getattr(event, "tool_input", None), str)
    ):
        paths = _patch_file_paths(event.tool_input)
    else:
        paths = []
    snapshots: list[dict[str, Any]] = []
    for path in paths:
        anchored = _anchored(path, cwd)
        if anchored is None:
            continue
        canonical = validate_file_path(_share_as_drive(anchored))
        if canonical is not None:
            snapshot = _snapshot_before_blob(_disk_before_snapshot(anchored, canonical), None, None)
            snapshots.append(_marked_if_missing(snapshot))
    return snapshots


def _names_no_write(event: Any) -> bool:
    """Whether *event*'s ``command`` alone says :func:`_snapshot_tool_writes` finds nothing.

    A shell call that names its command line there is such an event. A ``command`` is a
    write only when it is one of kiro-cli's file commands; no other write shape has the
    key, and a patch text is its call's only argument.
    """
    raw_params = getattr(event, "raw_tool_params", None)
    if not isinstance(raw_params, dict) or "command" not in raw_params:
        return False
    command = raw_params["command"]
    return not isinstance(command, str) or command not in _WRITE_COMMANDS


async def _snapshots_before_write(event: Any, cwd: str) -> list[dict[str, Any]]:
    """:func:`_snapshot_tool_writes` off the event loop: it reads the file from disk, and
    a slow or hung filesystem must not stall the loop. A call that names no write has no
    file to read, so it waits for no thread."""
    if _names_no_write(event):
        return []
    if runtime_fabric_on():
        from kiro_crew.dashboard import tool_rows_fabric  # noqa: PLC0415 -- on only

        if tool_rows_fabric.writes_no_file(event):
            return []
    return await asyncio.to_thread(_snapshot_tool_writes, event, cwd)
