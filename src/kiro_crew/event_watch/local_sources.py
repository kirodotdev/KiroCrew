"""A command the owner typed, and a file, as watch sources.

Each has one item whose version is a count of changes, not a hash: with a hash, a file
that goes from A to B and back to A would look like something already seen. The cursor
holds the count and the last state.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

from kiro_crew.event_watch.executor import run_blocking
from kiro_crew.event_watch.sources import (
    SESSION_KEY,
    PollResult,
    WatchError,
    WatchField,
    WatchItem,
    required_text,
)

COMMAND_TIMEOUT_SECONDS = 60
#: The event name a policy's ``script_hooks`` events list knows a watch's command by.
COMMAND_EVENT = "EventWatch"
#: A larger file is compared by its size and time instead of its content.
HASH_MAX_BYTES = 10 * 1024 * 1024


def _counted(cursor: str, state: str) -> tuple[int, str]:
    """The change count for *state*, one up when it differs from *cursor*'s, and the cursor."""
    count, last = 0, None
    if cursor:
        try:
            saved = json.loads(cursor)
            count, last = int(saved["n"]), saved["state"]
        except (ValueError, KeyError, TypeError):
            raise WatchError("invalid", "the watch's saved position is damaged") from None
    if state != last:
        count += 1
    return count, json.dumps({"n": count, "state": state})


class CommandSource:
    """Runs a command and compares what it prints.

    It runs the way a script hook does (``hooks.run_script_hook``): the same policy scope,
    denied-command rules, sandbox, clean environment, time limit and redaction.
    """

    kind = "command"
    label = "Command"
    min_interval_seconds = 60
    fields = (
        WatchField(
            "command",
            "Command",
            help="It runs on this computer. The agent wakes when what it prints changes.",
        ),
        WatchField("folder", "Folder", required=False, help="Where it runs. Home when empty."),
    )

    def validate(self, params: dict[str, str]) -> dict[str, str]:
        clean = required_text(params, self.fields)
        if "\0" in clean["command"]:
            raise WatchError("invalid", "The command has a character it cannot have")
        if folder := clean.get("folder"):
            path = _absolute(folder)
            if not path.is_dir():
                raise WatchError("invalid", "That folder does not exist")
            clean["folder"] = str(path)
        return clean

    async def poll(self, params: dict[str, str], cursor: str) -> PollResult:
        from kiro_crew.hooks import _HOOK_TRUNCATION_MARKER, ScriptHook, run_script_hook

        folder = params.get("folder") or str(Path.home())
        hook = ScriptHook(
            id="event-watch",
            name="event-watch",
            event=COMMAND_EVENT,
            command=params["command"],
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
        # The key a policy's profile for unattended runs is found by.
        event = {"hook_event_name": COMMAND_EVENT, "cwd": folder, "session_key": SESSION_KEY}
        result = await run_script_hook(hook, hook_event=event, cwd=folder)
        if result.refused:
            raise WatchError("auth", result.error or "a rule refused the command")
        if result.exit_code != 0:
            detail = " ".join((result.error or result.stderr or "").split())[:200]
            ended = f"the command ended with code {result.exit_code}"
            raise WatchError("unavailable", f"{ended}: {detail}" if detail else ended)
        output = result.stdout.strip()
        if output.endswith(_HOOK_TRUNCATION_MARKER.strip()):
            # A change past the cut would look like none.
            raise WatchError("invalid", "it prints more than 64 KB; print less, such as a count")
        digest = hashlib.sha256(output.encode("utf-8", "surrogatepass")).hexdigest()
        count, position = _counted(cursor, digest)
        first_line = output.partition("\n")[0].strip()
        title = f"The command now prints: {first_line}" if first_line else "It prints nothing"
        return PollResult((WatchItem("output", str(count), title, status="changed"),), position)


def _absolute(text: str) -> Path:
    try:
        path = Path(text).expanduser()
    except RuntimeError:
        raise WatchError("invalid", "There is no such user; write the full path") from None
    if "\0" in text or not path.is_absolute():
        raise WatchError("invalid", "Use a full path, such as ~/notes/todo.txt")
    return path


def _refuse_protected(path: Path, code: str) -> None:
    """Refuse a file no Kiro Crew surface reads, such as one that holds a credential."""
    from kiro_crew.security import is_sensitive_path

    if is_sensitive_path(str(path)):
        raise WatchError(code, "That file is protected, so a watch cannot read it")


def _file_state(path: Path) -> str:
    """What *path* is now, as text that differs when the file does; ``""`` when absent."""
    from kiro_crew.hooks import safe_read_prefix

    _refuse_protected(path, "auth")
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except PermissionError:
        raise WatchError("auth", "this account may not read the file") from None
    if not stat.S_ISREG(info.st_mode):
        raise WatchError("invalid", "that path is not a file")
    if info.st_size > HASH_MAX_BYTES:
        return f"{info.st_size}:{info.st_mtime_ns}"
    if not os.access(path, os.R_OK):
        raise WatchError("auth", "this account may not read the file")
    # Reads through the sensitive-path gate, and never waits on a pipe put in its place.
    data = safe_read_prefix(str(path), HASH_MAX_BYTES + 1)
    if data is None:
        raise WatchError("unavailable", "the file could not be read")
    return hashlib.sha256(data).hexdigest()


class FileSource:
    """Compares one file's content. The message names the file and never quotes it."""

    kind = "file"
    label = "File"
    min_interval_seconds = 15
    fields = (WatchField("path", "File", help="A full path. It does not have to exist yet."),)

    def validate(self, params: dict[str, str]) -> dict[str, str]:
        clean = required_text(params, self.fields)
        path = _absolute(clean["path"])
        if path.is_dir():
            raise WatchError("invalid", "That is a folder. Name one file in it")
        _refuse_protected(path, "invalid")
        return {"path": str(path)}

    async def poll(self, params: dict[str, str], cursor: str) -> PollResult:
        try:
            return await run_blocking(self._poll, params["path"], cursor)
        except OSError as exc:
            raise WatchError("unavailable", exc.strerror or "the file could not be read") from exc

    @staticmethod
    def _poll(path: str, cursor: str) -> PollResult:
        state = _file_state(Path(path))
        count, position = _counted(cursor, state)
        status = "changed" if state else "missing"
        title = f"File changed: {path}" if state else f"File is gone: {path}"
        return PollResult((WatchItem(path, str(count), title, status=status),), position)
