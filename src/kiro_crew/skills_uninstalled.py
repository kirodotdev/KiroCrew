"""The user's record of shipped skills they uninstalled.

A shipped skill (``builtin_skills/`` or the deploy layer's ``deploy/skills/``)
is re-copied into the skills dir by every gateway start whenever its directory
is missing. Deleting one from the dashboard therefore has to leave a durable
record, or the next start reinstalls it and the delete was a no-op.

The record is ``<skills dir>/.uninstalled-builtins.json``: a sorted JSON list of
skill keys. It is dot-prefixed so skill discovery never treats it as a skill,
and it lives beside the skills it governs, so an isolated home (pod, test,
``KIROCREW_HOME``) carries its own record.

Only keys the package actually ships are ever recorded; a user-authored skill
is simply gone when deleted and needs no record. A recorded name the package
does not ship is harmless: nothing would reinstall it anyway.

The record is read leniently (an unreadable or malformed file reads as empty,
so a damaged record can only fail OPEN to the shipped default, never block
startup) and written atomically. A person may re-save it from an editor that
leaves a UTF-8 byte-order mark, so one leading mark is dropped on read
(``user_json``); the writer emits plain JSON.

A delete rebuilds the record from that read. Before it writes, an unreadable
record is renamed to ``.uninstalled-builtins.json.corrupt-<utc>`` beside it, so
its names can be recovered by hand; the next start still reinstalls them.
"""

from __future__ import annotations

import contextlib
import json
import logging
import stat
import threading
from pathlib import Path

from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

UNINSTALLED_RECORD = ".uninstalled-builtins.json"

# Serializes read-modify-write of the record within one process. The dashboard
# runs delete/restore in worker threads, so two concurrent requests would
# otherwise lose one of the two updates.
_lock = threading.Lock()


class UninstallNotRecorded(Exception):
    """A shipped skill's directory was removed but its uninstalled record was not written.

    The delete is half done: the skill is gone now and comes back on the next start.
    Raised instead of reporting success, so the caller can tell the user.
    """

    def __init__(self, name: str, cause: OSError) -> None:
        self.name = name
        super().__init__(
            f"skill '{name}' was removed, but the deletion could not be saved ({cause}); "
            "the next start reinstalls it"
        )


def _record_path(skills_dir: Path) -> Path:
    return skills_dir / UNINSTALLED_RECORD


def _read(path: Path) -> frozenset[str] | None:
    """The recorded keys, or ``None`` when a record is there and is not a readable list."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return frozenset()
    except (OSError, UnicodeDecodeError):
        logger.warning("Could not read %s; treating no shipped skill as uninstalled", path)
        return None
    try:
        data = loads_user_json(raw)
    except ValueError:
        logger.warning("Malformed %s; treating no shipped skill as uninstalled", path)
        return None
    if not isinstance(data, list):
        logger.warning("Unexpected shape in %s; treating no shipped skill as uninstalled", path)
        return None
    return frozenset(item for item in data if isinstance(item, str) and item)


def read_uninstalled(skills_dir: Path) -> frozenset[str]:
    """Keys of shipped skills the user uninstalled, or empty on any failure."""
    return _read(_record_path(skills_dir)) or frozenset()


def _set_aside_unreadable(path: Path) -> None:
    """Rename an unreadable record to a new ``.corrupt-<utc>`` name beside it.

    A rename, not a copy: no byte is read, no link is followed, the mode stays, and
    the reserved name replaces nothing. Only a regular file that holds bytes is
    moved; a link, a directory or an empty file is left for the write.
    """
    from kiro_crew.sqlite_quarantine import reserve_quarantine_name  # rare path only

    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        return
    target = reserve_quarantine_name(path)
    try:
        replace_with_retry(path, target)
    except BaseException as exc:
        # A rename can report failure after it happened, so only a file that is
        # still empty is the reservation; one that holds bytes is the record.
        with contextlib.suppress(OSError):
            if not target.lstat().st_size:
                target.unlink()
        if isinstance(exc, FileNotFoundError):
            return  # the record left its name: another process moved it, or this one
        raise
    logger.warning("Kept the unreadable %s as %s before writing a new record", path, target)


def _write(skills_dir: Path, names: frozenset[str]) -> None:
    skills_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(_record_path(skills_dir), json.dumps(sorted(names), indent=2) + "\n")


def mark_uninstalled(skills_dir: Path, name: str) -> None:
    """Record *name* so builtin sync stops reinstalling it."""
    with _lock:
        path = _record_path(skills_dir)
        current = _read(path)
        if current is None:
            _set_aside_unreadable(path)
            current = frozenset()
        if name in current:
            return
        _write(skills_dir, current | {name})
    logger.info("Recorded shipped skill %s as uninstalled", name)


def unmark_uninstalled(skills_dir: Path, name: str) -> bool:
    """Drop *name* from the record. Returns whether it was recorded."""
    with _lock:
        current = read_uninstalled(skills_dir)
        if name not in current:
            return False
        _write(skills_dir, current - {name})
    logger.info("Cleared uninstalled record for shipped skill %s", name)
    return True
