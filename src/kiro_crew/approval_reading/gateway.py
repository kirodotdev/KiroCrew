"""The gateway's half of a card's reading: the script files, and keeping the result.

A file is read only when its path is literal in the command, it is a regular file
opened without following a link, its resolved path is not protected (checked before
opening), and it is under :data:`MAX_SCRIPT_BYTES`. The command and every script are
redacted before they are read into a card. Nothing is run to learn about a command.
"""

from __future__ import annotations

import asyncio
import collections
import hashlib
import logging
import os
import secrets
import shutil
import stat
from typing import Any, NamedTuple, TypedDict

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
from .paths import place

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
_watches: "dict[str, Watch]" = {}


def _redact(text: str) -> str:
    return redact_credentials(redact_exfiltration_urls(text)[0])[0]


def read_script(path: str, cwd: str, marks: dict[str, str | None] | None = None) -> Script:
    """The redacted text of the script *path* (from *cwd*), or why it is not shown.

    *marks* records the file's bytes under *path* when its text is returned, and
    ``None`` when it is not, for the second read on Allow.
    """
    if marks is not None:
        marks[path] = None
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
    # A lone carriage return is never split on. CRLF is flagged: a shell takes its
    # CR as part of a word, so only a Python script is shown with it.
    lines = text.replace("\r\n", "\n")
    if "\r" in lines:
        return Script(None, "unresolved")
    if marks is not None:
        marks[path] = hashlib.sha256(data).hexdigest()
    return Script(_redact(lines), "", lines != text)


def build(
    command: str, cwd: str, run_cwd: str = "", marks: dict[str, str | None] | None = None
) -> dict[str, Any]:
    """The reading of *command* in a session at *cwd*. Blocking: call off the event loop.

    *run_cwd* is the folder the request itself says the call runs in, when it does.
    """
    command = _redact(command)
    if len(command) > MAX_COMMAND:
        return {"v": 1, "ok": False, "raw": command}
    files: dict[str, Script] = {}
    for index, path in enumerate(files_run(command, run_cwd)):
        files[path] = (
            read_script(path, cwd, marks) if index < MAX_SCRIPTS else Script(None, "too_many")
        )
    reading = analyze(command, files, shutil.which, run_cwd)
    # A teammate's copy: made from the command alone, with nothing looked up on this host.
    place(reading, cwd)
    reading["shared"] = analyze(command)
    place(reading["shared"], "")
    _warn_teammate(reading, reading["shared"])
    return reading


def _warn_teammate(owner: dict[str, Any], shared: dict[str, Any]) -> None:
    """Put on a teammate's copy what the owner's scripts lose, without their text.

    A teammate answers the same call, so their card names the same loss: each red
    line of a script, on the step that runs it, and the same totals for the button.
    """
    if not (owner.get("ok") and shared.get("ok")):
        return
    for full, plain in zip(owner["steps"], shared["steps"]):
        lines = [
            message
            for script in full.get("scripts", ())
            for block in script.get("blocks", ())
            if block.get("bad")
            for message in (
                block["title"],
                *(note for note in block.get("notes", ()) if note.get("tone") == "bad"),
            )
        ]
        if lines:
            plain["warnings"] = lines
            plain["bad"] = True
    shared["losses"] = owner["losses"]
    shared["unchecked"] = shared["unchecked"] or owner["unchecked"]


class Watch(NamedTuple):
    """What one card read of its script files, to read them again on Allow."""

    reading: "asyncio.Task[dict[str, Any] | None]"
    cwd: str
    marks: dict[str, str | None]

    async def changed(self) -> list[dict[str, str]]:
        """Each script file that differs from what the card read: ``path`` and
        ``how``: "changed", "gone" when a file the card showed cannot be read now,
        or "unread" when the second read failed on a file the card could not show."""
        # A card with no reading listed no script.
        if await asyncio.shield(self.reading) is None or not self.marks:
            return []
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._reread), TIMEOUT_SECS)
        except Exception:  # noqa: BLE001 -- what cannot be read again does not run
            logger.warning("approval reading: a script could not be read again", exc_info=True)
            return [{"path": p, "how": "gone" if m else "unread"} for p, m in self.marks.items()]

    def unchanged(self) -> bool:
        """Whether every script file still reads as the card read it. Reads files."""
        return not self._reread()

    def _reread(self) -> list[dict[str, str]]:
        found = []
        for path, before in self.marks.items():
            now: dict[str, str | None] = {}
            read_script(path, self.cwd, now)
            if now[path] != before:
                found.append({"path": path, "how": "changed" if now[path] else "gone"})
        return found


def watched(ident: str) -> Watch | None:
    """The watch on the reading *ident*: take it as the card is raised, and it
    holds however many readings come after."""
    return _watches.get(ident)


def keep_reading(
    command: str,
    *,
    cwd: str = "",
    why: str = "",
    run_cwd: str = "",
    changed: list[dict[str, str]] | None = None,
) -> str:
    """Start reading *command* for its card; the reading's id, or "" for no command.

    Returns at once: a card registers with no wait in front of it, so that a yes, a
    Trust or a YOLO switch arriving right then finds it. Call on the event loop.
    """
    if not command or len(command) > MAX_COMMAND:
        return ""
    ident = secrets.token_urlsafe(12)
    marks: dict[str, str | None] = {}
    _kept[ident] = asyncio.ensure_future(
        _read(command, cwd, why or "unknown", run_cwd, marks, changed or [])
    )
    _watches[ident] = Watch(_kept[ident], cwd, marks)
    while len(_kept) > MAX_KEPT:
        _watches.pop(_kept.popitem(last=False)[0], None)
    return ident


async def _read(
    command: str,
    cwd: str,
    why: str,
    run_cwd: str,
    marks: dict[str, str | None],
    changed: list[dict[str, str]],
) -> dict[str, Any] | None:
    """The reading, or ``None``. Never raises: a card never depends on its reading."""
    try:
        reading = await asyncio.wait_for(
            asyncio.to_thread(build, command, cwd, run_cwd, marks), TIMEOUT_SECS
        )
    except Exception:  # noqa: BLE001 -- a reading aid never stands in the way of a card
        logger.warning("approval reading: a command could not be read", exc_info=True)
        return None
    reading["why"] = why
    if changed:
        reading["changed"] = changed
        # A teammate's card asks again too, so it gives the same reason: paths only.
        if "shared" in reading:
            reading["shared"]["changed"] = changed
    return reading


class ReadingArgs(TypedDict, total=False):
    shell_command: str
    shell_cwd: str
    shell_run_cwd: str


def _call_folder(event: Any) -> str:
    """The absolute folder this shell request says it runs in, or ""."""
    if getattr(event, "shell_names_folder", False) is not True:
        return ""
    params = ToolCall.from_event(event).raw_params
    value = params.get("cwd") if isinstance(params, dict) else None
    return value if isinstance(value, str) and os.path.isabs(value) else ""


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
    run_cwd = _call_folder(event)
    if getattr(event, "remote_workspace_server", None):
        cwd, run_cwd = REMOTE_CWD, ""
    return {
        "shell_command": command,
        "shell_cwd": cwd if isinstance(cwd, str) else "",
        "shell_run_cwd": run_cwd,
    }


async def kept_reading(ident: str) -> dict[str, Any] | None:
    """The reading kept as *ident*, waited for while it is still being made."""
    task = _kept.get(ident)
    if task is None:
        return None
    # One reader going away leaves the reading for the others.
    return await asyncio.shield(task)
