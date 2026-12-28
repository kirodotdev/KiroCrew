"""The gateway's half of a card's reading: the script files, and keeping the result.

A file is read only when its path is literal in the command, it is a regular file
opened without following a link, its resolved path is not protected (checked before
opening), and it is under :data:`MAX_SCRIPT_BYTES`. The command and every script are
redacted before they are read into a card. Nothing is run to learn about a command.
"""

from __future__ import annotations

import asyncio
import collections
import errno
import logging
import os
import secrets
import shutil
from typing import Any, TypedDict

from kiro_crew.jsonl_util import open_regular_nofollow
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

_kept: "collections.OrderedDict[str, dict[str, Any]]" = collections.OrderedDict()


def _redact(text: str) -> str:
    return redact_credentials(redact_exfiltration_urls(text)[0])[0]


def read_script(path: str, cwd: str) -> Script:
    """The redacted text of the script *path* (from *cwd*), or why it is not shown."""
    expanded = os.path.expanduser(path)
    if not os.path.isabs(expanded):
        if not os.path.isabs(cwd):
            return Script(None, "unresolved")
        expanded = os.path.join(cwd, expanded)
    real = os.path.realpath(expanded)
    if is_sensitive_path(expanded) or is_sensitive_path(real):
        return Script(None, "protected")
    if os.path.islink(expanded):
        return Script(None, "not_regular")
    try:
        with open_regular_nofollow(real, max_bytes=MAX_SCRIPT_BYTES) as handle:
            data = handle.read()
        text = data.decode("utf-8")
    except FileNotFoundError:
        return Script(None, "missing")
    except OSError as exc:
        return Script(None, "too_large" if exc.errno == errno.EFBIG else "not_regular")
    except (UnicodeDecodeError, ValueError):
        return Script(None, "not_regular")
    return Script(_redact(text))


def build(command: str, cwd: str) -> dict[str, Any]:
    """The reading of *command* run from *cwd*. Blocking: call off the event loop."""
    command = _redact(command)
    if len(command) > MAX_COMMAND:
        return {"v": 1, "ok": False, "raw": command}
    files: dict[str, Script] = {}
    for index, path in enumerate(files_run(command)):
        files[path] = read_script(path, cwd) if index < MAX_SCRIPTS else Script(None, "too_many")
    return analyze(command, files, shutil.which)


async def keep_reading(command: str, *, cwd: str = "", why: str = "") -> str:
    """Read *command* and keep the reading for its card; its id, or "" when there is
    none. Never raises: the card is raised whether or not it can be read."""
    if not command:
        return ""
    try:
        reading = await asyncio.wait_for(asyncio.to_thread(build, command, cwd), TIMEOUT_SECS)
    except Exception:  # noqa: BLE001 -- a reading aid never stands in the way of a card
        logger.warning("approval reading: a command could not be read", exc_info=True)
        return ""
    reading["why"] = why or "unknown"
    ident = secrets.token_urlsafe(12)
    _kept[ident] = reading
    while len(_kept) > MAX_KEPT:
        _kept.popitem(last=False)
    return ident


class ReadingArgs(TypedDict, total=False):
    shell_command: str
    shell_cwd: str


def reading_args(event: Any) -> ReadingArgs:
    """``request_approval``'s reading arguments for a shell *event*, else none."""
    if getattr(event, "is_shell", False) is not True:
        return {}
    command = soft_confirm.event_command(event)
    if not isinstance(command, str) or not command:
        return {}
    cwd = getattr(event, "session_cwd", "")
    return {"shell_command": command, "shell_cwd": cwd if isinstance(cwd, str) else ""}


def kept_reading(ident: str) -> dict[str, Any] | None:
    return _kept.get(ident)
