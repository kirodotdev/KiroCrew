"""The gateway's half of a card's reading: the script files, and keeping the result.

A file is read only when its path is literal in the command, it is a regular file
opened without following a link, its resolved path is not protected (checked before
opening), and it is under :data:`MAX_SCRIPT_BYTES`. The command and every script are
redacted before they are read into a card. Nothing is run to learn about a command.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import os
import secrets
import shutil
import stat
from typing import Any, TypedDict

from kiro_crew.hooks import (
    FileTooLargeError,
    ToolCall,
    is_unc_shape,
    safe_read_file_bytes_nolink,
    screen_windows_linked_ancestors,
)
from kiro_crew.security import (
    is_sensitive_path,
    redact_credentials,
    redact_exfiltration_urls,
    soft_confirm,
)

from .analyzer import MAX_COMMAND, Script, analyze, files_run

logger = logging.getLogger(__name__)

#: A larger script is not shown: the card carries its whole text to the browser.
MAX_SCRIPT_BYTES = 256 * 1024
#: Scripts read for one command, so one line cannot make the gateway read a tree.
MAX_SCRIPTS = 4
#: Readings kept in memory. A card past it is drawn as the plain card.
MAX_KEPT = 200
#: How long raising a card waits for its reading (a slow disk must not hold it).
TIMEOUT_SECS = 3.0
#: The folder of a command that runs on another machine: this host's files are not its.
REMOTE_CWD = "\0remote"

_kept: "collections.OrderedDict[str, asyncio.Task[dict[str, Any] | None]]" = (
    collections.OrderedDict()
)


def _redact(text: str) -> str:
    return redact_credentials(redact_exfiltration_urls(text)[0])[0]


def read_script(path: str, cwd: str) -> Script:
    """The redacted text of the script *path* (from *cwd*), or why it is not shown."""
    if cwd == REMOTE_CWD:
        return Script(None, "unresolved")
    expanded = os.path.expanduser(path)
    if not os.path.isabs(expanded):
        if not os.path.isabs(cwd):
            return Script(None, "unresolved")
        expanded = os.path.join(cwd, expanded)
    # A network share is refused before any call that would contact its host.
    if is_unc_shape(expanded):
        return Script(None, "not_regular")
    if os.name == "nt":
        screened = screen_windows_linked_ancestors(expanded)
        if screened is None:
            return Script(None, "not_regular")
        expanded = str(screened)
    # A linked leaf may point at a share: refuse it before anything follows it.
    try:
        leaf = os.lstat(expanded)
    except OSError:
        pass
    else:
        reparse = getattr(leaf, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
        )
        if stat.S_ISLNK(leaf.st_mode) or reparse:
            return Script(None, "not_regular")
    real = os.path.realpath(expanded)
    if is_sensitive_path(expanded) or is_sensitive_path(real):
        return Script(None, "protected")
    if not os.path.exists(real):
        return Script(None, "missing")
    # The check that counts is made on the opened file, so a swap after the ones
    # above reads nothing.
    try:
        data = safe_read_file_bytes_nolink(real, max_bytes=MAX_SCRIPT_BYTES)
    except FileTooLargeError:
        return Script(None, "too_large")
    if data is None:
        return Script(None, "not_regular")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return Script(None, "not_regular")
    # A shell takes a carriage return as part of a word; splitting lines on it would
    # show other code than what runs.
    if "\r" in text:
        return Script(None, "unresolved")
    return Script(_redact(text))


def build(command: str, cwd: str) -> dict[str, Any]:
    """The reading of *command* run from *cwd*. Blocking: call off the event loop."""
    command = _redact(command)
    if len(command) > MAX_COMMAND:
        return {"v": 1, "ok": False, "raw": command}
    files: dict[str, Script] = {}
    for index, path in enumerate(files_run(command)):
        files[path] = read_script(path, cwd) if index < MAX_SCRIPTS else Script(None, "too_many")
    reading = analyze(command, files, shutil.which)
    # A teammate's copy: made from the command alone, with nothing looked up on this host.
    reading["shared"] = analyze(command)
    return reading


def keep_reading(command: str, *, cwd: str = "", why: str = "") -> str:
    """Start reading *command* for its card; the reading's id, or "" for no command.

    Returns at once: a card registers with no wait in front of it, so that a yes, a
    Trust or a YOLO switch arriving right then finds it. Call on the event loop.
    """
    if not command or len(command) > MAX_COMMAND:
        return ""
    ident = secrets.token_urlsafe(12)
    _kept[ident] = asyncio.ensure_future(_read(command, cwd, why or "unknown"))
    while len(_kept) > MAX_KEPT:
        _kept.popitem(last=False)
    return ident


async def _read(command: str, cwd: str, why: str) -> dict[str, Any] | None:
    """The reading, or ``None``. Never raises: a card never depends on its reading."""
    try:
        reading = await asyncio.wait_for(asyncio.to_thread(build, command, cwd), TIMEOUT_SECS)
    except Exception:  # noqa: BLE001 -- a reading aid never stands in the way of a card
        logger.warning("approval reading: a command could not be read", exc_info=True)
        return None
    reading["why"] = why
    return reading


class ReadingArgs(TypedDict, total=False):
    shell_command: str
    shell_cwd: str


def reading_args(event: Any) -> ReadingArgs:
    """``request_approval``'s reading arguments for a command *event*, else none."""
    try:
        if getattr(event, "is_shell", False) is not True:
            # Some harnesses send their shell tool under another kind. A call that
            # names a file is a file tool whose ``command`` is not shell text.
            params = ToolCall.from_event(event).raw_params
            if isinstance(params, dict) and ("path" in params or "file_path" in params):
                return {}
        command = soft_confirm.event_command(event)
    except Exception:  # noqa: BLE001 -- a reading aid never stands in the way of a card
        logger.warning("approval reading: no command in the request", exc_info=True)
        return {}
    if not isinstance(command, str) or not command:
        return {}
    cwd = getattr(event, "session_cwd", "")
    if getattr(event, "remote_workspace_server", None):
        cwd = REMOTE_CWD
    return {"shell_command": command, "shell_cwd": cwd if isinstance(cwd, str) else ""}


async def kept_reading(ident: str) -> dict[str, Any] | None:
    """The reading kept as *ident*, waited for while it is still being made."""
    task = _kept.get(ident)
    if task is None:
        return None
    # One reader going away leaves the reading for the others.
    return await asyncio.shield(task)
