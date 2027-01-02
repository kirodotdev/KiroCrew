"""Earlier versions of ``config.json``, kept so a wrong save can be put back.

Every write of the file through Kiro Crew's writer (``loosening_provenance.endorsing``)
first keeps the version it replaces, then the one it wrote. The gateway also keeps the
version it loads (``config/live.py``), so an edit made by another program is held before
the next one replaces it. ``kirocrew config restore`` lists the copies and puts one back.

Copies live in ``<data home>/config-history``, one owner-only file per version. A copy
holds whatever secret the file held, so every agent sandbox hides the directory, the
file tools refuse it, and nothing here logs or returns a value from a copy's settings
except to the restore itself.

A copy that cannot be kept never costs the owner a save: the save goes ahead, the failure
is logged as a warning, which a terminal command prints, and the gateway raises one bell
note (``notifications/config_history_note.py``). A restore and
the owner's own writes (``config edit``, the prune of uninstalled Bots, the Apply or Discard
of a held edit) set the file itself aside when no copy of it can be kept: it gets a second
name in the same folder (:func:`set_aside`), where the newest 20 stay. When that fails too, a
restore and a write that drops every Bot are refused; the others go ahead with the warning.
Nothing is ever put beside ``config.json``, where a sandbox could read it.

One rule holds for every step: the names ``config.json`` and its endorsed copy are never
empty. A load that finds no ``config.json`` starts with defaults, and one that finds no
endorsed copy takes an edit nobody approved. So nothing here or in a caller moves or deletes
either file: the only step that takes a file's name is the rename that puts the new content
there.
"""

from __future__ import annotations

import contextlib
import errno
import filecmp
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kiro_crew import sandbox_launch_mark, windows_acl
from kiro_crew.atomic_write import (
    atomic_write,
    on_event_loop,
    rename_with_retry,
    replace_with_retry,
)
from kiro_crew.config.paths import config_dir
from kiro_crew.owner_only_files import OWNER_ONLY_DIR_MODE, mkdirs_owner_only
from kiro_crew.platform_compat import IS_POSIX, effective_uid
from kiro_crew.user_json import strip_utf8_bom

logger = logging.getLogger("kiro_crew.config.loader")

#: The directory, and the name every sandbox and file-tool list hides it under.
HISTORY_DIR_LEAF = "config-history"

#: Every version of the last ``_KEEP_ALL`` stays, up to ``_KEEP_MOST`` files: no rule can tell a
#: good one from a wrong one while saves are quick. The ``_KEEP_FIRST`` newest count as such
#: whatever their age says, so a clock that jumps never costs one of them. Of the older ones,
#: counted apart, stay the newest; the newest that were in effect for ``_SETTLED`` or longer;
#: between each two of those, the one that was in effect longest; and the last of each of the
#: newest days that had a change: at most 37. So at most 237 files, 12.5 MB at 51 KB each. 200
#: files add 9 ms to a save. The numbers are a choice; 7 days is also
#: ``memory.backup_keep``'s default.
#: shortcut: past ``_KEEP_MOST`` files in a day the newer ones go by the same rule; raise it when
#: that costs someone a version.
_KEEP_ALL = timedelta(hours=24)
_KEEP_MOST = 200
_KEEP_FIRST = 20
_KEEP_NEWEST = 10
_KEEP_SETTLED = 10
_KEEP_DAYS = 7
_SETTLED = timedelta(minutes=10)

#: Set-aside files kept. A choice, not a measurement.
_KEEP_SET_ASIDE = 20

_STAMP = "%Y%m%dT%H%M%S%fZ"
#: The microseconds are in the name once the version has been replaced: how long it was in effect
#: cannot be told from its neighbours, which pruning deletes.
_NAME = re.compile(r"(\d{8}T\d{12}Z)(?:-(\d{1,16})us)?-([0-9a-f]{12})\.json")
_SET_ASIDE_NAME = re.compile(r"set-aside-\d{8}T\d{12}Z-[0-9a-f]{4}-config\.json")

#: Why the last attempt to keep a copy failed, until one is written. In memory on purpose:
#: the usual cause is a disk that takes no more writes.
_failure: str | None = None
#: When it failed. A copy written later, by any process, ends the failure.
_failed_at = 0.0
#: Whether this process has written a copy since it started or last failed to.
_writes_land = False
#: When the newest copy was written, by any process, as last seen by a save or load that found
#: its version already there.
_newest_at = 0.0


@dataclass(frozen=True)
class Copy:
    """One kept version: when it took effect, and what it says (all but ``meta``)."""

    path: Path
    since: datetime
    digest: str
    #: How long it was in effect; ``None`` while it still is.
    lasted: timedelta | None = None


@dataclass(frozen=True)
class SetAside:
    """A file kept as it is under another name: no copy of it fits, or it never was in effect."""

    source: Path
    kept_at: Path

    def undo(self, *, replace: bool) -> None:
        """Take the second name back after the write this was for has failed.

        It goes only while the first name holds the same content. When something else has
        that name, *replace* puts this file back over it; otherwise the file stays set
        aside, and the log says where.
        """
        try:
            there = os.path.lexists(self.source)
            if there and self._still_in_place():
                self.kept_at.unlink()
                return
            if replace or not there:
                replace_with_retry(self.kept_at, self.source)
                return
        except OSError:
            logger.debug("could not put back %s", self.source, exc_info=True)
        self.report()

    def _still_in_place(self) -> bool:
        return os.path.samefile(self.source, self.kept_at) or filecmp.cmp(
            self.source, self.kept_at, shallow=False
        )

    def report(self) -> None:
        """Say where the file is, once another file has the first name.

        Only now is it made owner-only: until then both names are one file, and a write that
        fails must leave the mode as it was.
        """
        with contextlib.suppress(OSError):
            if not (self.source.exists() and self.source.samefile(self.kept_at)):
                os.chmod(self.kept_at, 0o600)
        logger.warning(
            "the config.json that was replaced is set aside in %s. To use it, run "
            "`kirocrew config edit` and set the settings you want from it by hand. Do not copy "
            "a key: if the editor's save is refused, set it the way the message says",
            self.kept_at,
        )


def failure() -> str | None:
    """Why the last copy could not be kept, or ``None``."""
    return _failure


def writes_land(after: float) -> bool:
    """Whether this process's last attempt wrote its copy, or any process wrote one past *after*."""
    return _writes_land or _newest_at > after


def history_dir() -> Path:
    return config_dir() / HISTORY_DIR_LEAF


#: ``stat.IO_REPARSE_TAG_MOUNT_POINT``, which :mod:`stat` defines on Windows only: a junction.
_JUNCTION = 0xA0000003


def _own_folder() -> bool:
    """Whether the folder is there. Raises ``OSError`` when it is not this account's own.

    Whoever owns the folder can delete the copies in it, and a link leads to a folder that
    is not the one every sandbox hides. Only this folder is judged, never the ones above it.
    Its mode is put back to owner-only: the owner could not write to it, or others could
    read the names. Windows has no owner id or mode to ask for: there a real folder, no link
    or junction, is this account's own, because it takes the owner-only access list of the
    data home around it.
    """
    try:
        found = history_dir().lstat()
    except FileNotFoundError:
        return False
    real = stat.S_ISDIR(found.st_mode) and getattr(found, "st_reparse_tag", 0) != _JUNCTION
    if not real or (IS_POSIX and found.st_uid != effective_uid()):
        raise PermissionError(
            errno.EPERM, "it is not a folder that this account owns", str(history_dir())
        )
    if IS_POSIX and stat.S_IMODE(found.st_mode) != OWNER_ONLY_DIR_MODE:
        with contextlib.suppress(OSError):
            os.chmod(history_dir(), OWNER_ONLY_DIR_MODE)
    return True


def parse(content: bytes) -> dict | None:
    """*content* as a settings document, or ``None`` when it is not a JSON object."""
    try:
        # Bytes, as the loader hands them over: ``json`` then finds the encoding itself.
        document = json.loads(strip_utf8_bom(content.decode("utf-8")).encode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return document if isinstance(document, dict) else None


def digest(document: dict) -> str:
    """The identity of *document*, without ``meta``: every save changes its time stamp."""
    settings = {key: value for key, value in document.items() if key != "meta"}
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:12]


def copies() -> list[Copy]:
    """Every kept version, newest first. A name this module did not write is not one.

    Raises ``OSError`` for a folder that cannot be read or is not this account's own.
    """
    found: list[Copy] = []
    if not _own_folder():
        return found
    with contextlib.suppress(FileNotFoundError):
        for path in history_dir().iterdir():
            if match := _NAME.fullmatch(path.name):
                with contextlib.suppress(ValueError):
                    since = datetime.strptime(match[1], _STAMP).replace(tzinfo=timezone.utc)
                    lasted = timedelta(microseconds=int(match[2])) if match[2] else None
                    found.append(Copy(path, since, match[3], lasted))
    return sorted(found, key=lambda copy: copy.since, reverse=True)


def keep(content: bytes, since: float | None = None, *, unless_held: bool = False) -> None:
    """Keep *content* as the newest version, unless it says what the newest already does.

    *since* is when it took effect (its file's modification time), now by default. A time
    before the newest copy's is not that (``mv`` and ``cp -p`` keep an old one), and would
    make the newest copy look brief, so it counts as now.
    *unless_held* is for content that may have been replaced since: skipped when any copy
    holds it, else put by *since* before the copies that took its place.
    Content that is not a settings document is never a version to go back to.
    Deletes nothing: that is :func:`prune`, once a write has landed.
    Raises ``OSError`` when the copy cannot be written.
    """
    document = parse(content)
    if document is None:
        return
    held = copies()
    version = digest(document)
    if any(
        copy.digest == version and read(copy) is not None
        for copy in (held if unless_held else held[:1])
    ):
        _note_held(held[0])
        return
    # Its newest copy is damaged: written again under the same name, so the version keeps the
    # time it took effect and does not look brief.
    damaged = held.pop(0) if held and held[0].digest == version else None
    now = datetime.now(timezone.utc)
    start = now if since is None else min(now, datetime.fromtimestamp(since, timezone.utc))
    later = [copy for copy in held if unless_held and since and copy.since >= start]
    if damaged:
        start = damaged.since
    elif later:
        start = min(start, later[-1].since - timedelta(microseconds=1))
    elif held:
        start = start if start > held[0].since else now
        # Names order the versions, whatever the clock or a file's times say.
        start = max(start, held[0].since + timedelta(microseconds=1))
    directory = history_dir()
    mkdirs_owner_only(directory)
    path = damaged.path if damaged else directory / f"{start.strftime(_STAMP)}-{version}.json"
    # On an event loop a sync, or a Windows ACL call to a remote volume, would stall the
    # gateway: there the file is not synced, and inherits the folder's owner-only ACL. An
    # ACL that cannot be set only warns, as for ``config.json`` itself.
    inline = on_event_loop()
    owner_only = IS_POSIX or not inline or _is_local(directory)
    atomic_write(
        path,
        content,
        fsync=not inline,
        restrict_to_owner=owner_only,
        restrict_on_error="warn" if owner_only else "raise",
    )
    _note_written()
    held = sorted([Copy(path, start, version), *held], key=lambda c: c.since, reverse=True)
    place = [copy.path for copy in held].index(path)
    # Only the pair this write made: the newest is still in effect, so it has no duration.
    changed = place or 1
    if changed < len(held):
        older, end = held[changed], min(held[changed - 1].since, now)
        # After the clock was set back, names only give the order: the file has its own time.
        lasted = end - min(older.since, _written(older, older.since))
        # Written before that: nothing says for how long it was, so it counts as settled.
        lasted = _SETTLED if lasted < timedelta(seconds=-1) else max(lasted, timedelta())
        _with_duration(older, lasted)


def prune() -> None:
    """Delete the versions that have no place any more.

    Only for a moment when a new ``config.json`` has landed. Before a write, or after one that
    failed, a version deleted here can be the very one the owner is about to go back to.
    """
    for old in _outdated(copies(), datetime.now(timezone.utc)):
        with contextlib.suppress(OSError):
            old.path.unlink()


def read(copy: Copy) -> dict | None:
    """The settings *copy* holds, ``None`` when it is damaged.

    A cut, emptied or changed file keeps its name, so what it says is checked against the
    digest the name carries. A save by another process can rename the version it replaces after
    *copy* was listed, so one that is gone is looked for once under its new name.
    """
    try:
        try:
            content = copy.path.read_bytes()
        except FileNotFoundError:
            content = _renamed(copy).read_bytes()
    except OSError:
        return None
    document = parse(content)
    return document if document is not None and digest(document) == copy.digest else None


def gone(copy: Copy) -> bool:
    """Whether no file has *copy* any more: a save can remove an old one after it was listed."""
    try:
        with contextlib.suppress(FileNotFoundError):
            copy.path.lstat()
            return False
        _renamed(copy)
    except FileNotFoundError:
        return True
    except OSError:
        pass  # It cannot be told, so it is not said to be gone.
    return False


def _renamed(copy: Copy) -> Path:
    """Where *copy* is after :func:`_with_duration`. Raises ``OSError`` when it is not there."""
    if copy.lasted is None:  # the others already have their last name
        for now in copies():
            if (now.since, now.digest) == (copy.since, copy.digest):
                return now.path
    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(copy.path))


def _with_duration(copy: Copy, lasted: timedelta) -> None:
    """Rename *copy*, replaced by a newer version, to say for how long it was in effect."""
    if copy.lasted is not None:
        return
    micros = lasted // timedelta(microseconds=1)
    name = f"{copy.since.strftime(_STAMP)}-{micros}us-{copy.digest}.json"
    # Without it a pruning takes the time to its neighbour instead.
    with contextlib.suppress(OSError):
        rename_with_retry(copy.path, copy.path.with_name(name))


def set_aside(path: Path, content: bytes | None) -> SetAside:
    """Keep the file at *path* itself under a second name, needing no room for a copy.

    A hard link, so *path* keeps its name until the caller's rename replaces it. Where the
    disk gives no second name, as to another disk, *content*, the bytes read from the file,
    is written there instead; it is ``None`` for a file that cannot be read. Always in the
    history folder, which every sandbox hides: the file can hold a secret. The newest stay
    (:func:`drop_old_set_aside`). Raises ``OSError``, with nothing changed, when that folder does not take it
    or *path* is no regular file: a folder there holds files that are not Kiro Crew's.
    """
    try:
        regular = stat.S_ISREG(path.stat().st_mode)
    except OSError as exc:
        if exc.errno != errno.ELOOP:  # a link that leads to itself
            raise
        regular = False
    if not regular:
        raise OSError(errno.EINVAL, "it is not a regular file", str(path))
    path = path.resolve()
    if not _own_folder():
        mkdirs_owner_only(history_dir())
    # A name of its own each time: a rename would replace an earlier one.
    stamp = f"{datetime.now(timezone.utc).strftime(_STAMP)}-{secrets.token_hex(2)}"
    kept_at = history_dir() / f"set-aside-{stamp}-config.json"
    try:
        os.link(path, kept_at)
    except OSError:
        if content is None:
            raise
        atomic_write(kept_at, content, fsync=not on_event_loop(), restrict_to_owner=True)
    return SetAside(path, kept_at)


def drop_old_set_aside(just_now: list[SetAside]) -> None:
    """Delete all but the newest set-aside files: this account's own regular ones only."""
    with contextlib.suppress(OSError):
        if not _own_folder():
            return
        named = [path for path in history_dir().iterdir() if _SET_ASIDE_NAME.fullmatch(path.name)]
        new = {item.kept_at.name for item in just_now}
        named.sort(key=lambda path: (path.name in new, path.name), reverse=True)
        for path in named[_KEEP_SET_ASIDE:]:
            found = path.lstat()
            if stat.S_ISREG(found.st_mode) and (not IS_POSIX or found.st_uid == effective_uid()):
                path.unlink()


def _is_local(directory: Path) -> bool:
    try:
        return windows_acl.volume_is_local(directory)
    except Exception:
        return False  # as the config writer reads it: the ACL call would fail here too


def _note_written() -> None:
    global _failure, _writes_land
    _failure, _writes_land = None, True


def _note_held(newest: Copy) -> None:
    """Note when *newest* was written: past the last failure, by another process (a terminal
    command), it ends that failure."""
    global _newest_at
    with contextlib.suppress(OSError):
        _newest_at = newest.path.stat().st_mtime
        if _failure is not None and _newest_at > _failed_at:
            _note_written()


def reason_of(error: BaseException) -> str:
    """The system's reason for *error*, without the path or any content."""
    return (getattr(error, "strerror", None) or type(error).__name__).rstrip(".")


def note_failure(error: Exception) -> None:
    """Record that a copy could not be kept.

    Logged when the reason is new: one save keeps two versions, and fails twice.
    """
    global _failure, _writes_land, _failed_at
    _writes_land = False
    _failed_at = time.time()
    reason = reason_of(error)
    if reason == _failure:
        return
    _failure = reason
    # In an agent sandbox ``config.json`` is read-only too, so there the save itself fails
    # and says why. A gateway started from an agent's shell has a data home of its own,
    # so copies are tried there as anywhere.
    logger.log(
        logging.DEBUG if sandbox_launch_mark.launched_in_sandbox() else logging.WARNING,
        "could not keep a copy of config.json in %s (%s), so `kirocrew config restore` "
        "will not have this version",
        history_dir(),
        _failure,
    )


def _outdated(newest_first: list[Copy], now: datetime) -> list[Copy]:
    """The copies to delete. New and older ones have places of their own, so neither costs the other."""
    lasted = {
        older.path: newer.since - older.since if older.lasted is None else older.lasted
        for newer, older in zip(newest_first, newest_first[1:])
    }
    new: list[Copy] = []
    old: list[Copy] = []
    for place, copy in enumerate(newest_first):
        # A clock that was behind wrote too old a time, yet a version starts after the one before.
        age = now - max(copy.since, _written(copy, now))
        (new if place < _KEEP_FIRST or age < _KEEP_ALL else old).append(copy)
    first = newest_first[:_KEEP_FIRST]
    # Every short-lived one before any other, and of each the oldest first.
    spare = sorted(
        (copy for copy in reversed(_not_chosen(new, lasted)) if copy not in first),
        key=lambda copy: lasted[copy.path] >= _SETTLED,
    )
    return _not_chosen(old, lasted) + spare[: max(0, len(new) - _KEEP_MOST)]


def _not_chosen(newest_first: list[Copy], lasted: dict[Path, timedelta]) -> list[Copy]:
    """The copies in this list that the rule does not hold; the first is always held."""
    kept = {copy.path for copy in newest_first[:_KEEP_NEWEST]}
    settled = 0
    longest: dict[int, tuple[timedelta, Path]] = {}
    for copy in newest_first:
        if copy.path not in lasted or settled == _KEEP_SETTLED:
            continue
        this = (lasted[copy.path], copy.path)
        if this[0] >= _SETTLED:
            settled += 1
            kept.add(copy.path)
        else:
            longest[settled] = max(longest.get(settled, this), this)
    kept |= {path for _, path in longest.values()}
    last_of_day: dict[object, Path] = {}
    for copy in newest_first:
        last_of_day.setdefault(copy.since.date(), copy.path)
    kept |= set(list(last_of_day.values())[:_KEEP_DAYS])
    return [copy for copy in newest_first if copy.path not in kept]


def _written(copy: Copy, unknown: datetime) -> datetime:
    """When the copy itself was written, whatever time the version came with (``cp -p``)."""
    try:
        return datetime.fromtimestamp(copy.path.stat().st_mtime, timezone.utc)
    except OSError:
        return unknown
