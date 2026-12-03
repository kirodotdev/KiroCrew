"""Every path entry a hooks directory depends on, from one walker.

Crew and kiro-cli read the user's hook files from a directory named by a spelling:
``$HOME/.kiro/hooks``, kiro-cli's ``$KIRO_HOME/hooks``, and the ``agent.kiro_hooks_dir``
setting while Crew accepts it. Which directory a spelling reaches depends on every name
on the way: each directory, each symlink, each name a ``..`` follows (present or not).
Change any of them and the spelling reaches another directory.

:func:`walk` is the one place that answers both questions, what a spelling reaches and
which entries decide it. Crew's resolver for the setting
(:func:`resolve_kiro_hooks_dir`) takes its answer from it,
and the sandbox seal pins, creates and seals from it, so the two cannot disagree. It
follows :func:`os.path.realpath` (what ``Path.resolve`` does): a missing name is kept
as it is written and a later ``..`` removes it, so a missing name before a ``..`` is an
entry too, and must exist for the seal to hold it.

The seal is POSIX-only by design: Crew's launchers do not run on Windows, so there
:func:`walk` answers ``Path.resolve``'s directory and no entries.
"""

from __future__ import annotations

import errno
import os
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

# Links followed before a walk gives up, as the kernel does with ``ELOOP``: the one bound
# this walker shares with the sandbox's rename-guard walk.
from kiro_crew.sandbox_workspace import _MAX_LINK_HOPS

_ReadT = TypeVar("_ReadT")


@dataclass(frozen=True)
class Walk:
    """What :func:`walk` found: the directory reached and every entry on the way."""

    #: The path the spelling reaches, as ``os.path.realpath`` would answer.
    resolved: str
    #: Every name the walk stepped on, in order, as an absolute path to that name: real
    #: directories, symlinks, missing names. The reached path is included only when the
    #: walk stepped on it before a later ``..`` climbed back to it.
    entries: tuple[str, ...]
    #: The entries that did not exist when walked.
    missing: tuple[str, ...]


def walk(path: str) -> Walk:
    """Walk *path* one name at a time, the way ``os.path.realpath`` resolves it.

    POSIX only. On Windows no Crew sandbox runs and nothing is sealed, so the answer is
    ``Path.resolve``'s, with no entries. A relative *path* is joined onto the current
    directory, as ``Path.resolve`` joins it. Nothing is collapsed before the walk: a ``..`` applies to the directory reached
    so far, after the link before it is followed. Raises ``ValueError`` for a link loop
    or a chain longer than :data:`_MAX_LINK_HOPS`, and for a path with a NUL byte, and
    ``OSError`` when a name cannot be looked up for another reason (``EACCES``,
    ``ENAMETOOLONG``): what is there is then unknown.
    """
    found, error = _walk(path)
    if error is not None:
        raise error
    return found


@dataclass(frozen=True)
class KiroHooksSeal:
    """What one pass over the user's hooks spellings decided: what to seal and guard.

    Built by :func:`kiro_crew.sandbox_seals._materialize_kiro_hooks_dirs` from the same walks that decided
    whether the spawn may start, and consumed by the plan as it is, so no later lookup
    an agent's mode change can steer decides what is sealed.
    """

    #: The hooks directories sealed read-only: each accepted spelling's reached
    #: directory, and the spelling as written when it is absolute and has no ``.`` or
    #: ``..`` name, so it names that same directory as a path.
    targets: tuple[str, ...] = ()
    #: Every entry a spelling steps on, accepted or not, guarded against rename: the
    #: directories, symlinks and missing names that decide which directory it reaches.
    entries: tuple[str, ...] = ()
    #: The names this pass created.
    created: tuple[str, ...] = ()


class HooksDirUnreadable(Exception):
    """A hooks directory, or a folder on the way to it, cannot be listed or searched.

    A reader that met this would otherwise read "no hooks", or answer another
    directory, and an agent can cause it on Linux by changing the mode of a folder it
    owns (a pin holds a name in place, not its mode). So every reader raises this
    instead, and the caller refuses: Crew's permission path blocks the turn's tool
    calls, an agent-config rebuild keeps the config it had, and a sandbox refuses to
    start. Not an ``OSError``, so no handler that reads an OS error as "no hooks"
    catches it on the way.
    """

    def __init__(self, directory: str) -> None:
        super().__init__(
            f"Kiro Crew cannot read the hooks folder or a folder on its path ({directory}); "
            "restore its permissions"
        )
        self.directory = directory


#: How long a reader on the turn or tool-gate path waits for the hooks folder to be
#: walked and listed. A folder on a mount that stops answering would otherwise hold the
#: permission request it serves forever.
READ_BUDGET_SECS = 5.0


class HooksDirStalled(Exception):
    """Reading the hooks folder did not finish within :data:`READ_BUDGET_SECS`.

    Every caller treats it like :class:`HooksDirUnreadable`: the turn's tool calls and
    the file edit are refused, never let through as if there were no hooks.
    """


#: How many reads :func:`read_bounded` runs at once. A read wedged in the kernel keeps its
#: thread, so a mount that stays wedged costs at most this many threads.
_READ_WORKERS = 4
#: One slot per running read, held from start until the read finishes: a caller waits
#: for a slot within its budget instead of queueing behind a wedged read.
_read_slots = threading.BoundedSemaphore(_READ_WORKERS)


def read_bounded(read: Callable[[], _ReadT]) -> _ReadT:
    """Run *read* on its own thread and wait at most :data:`READ_BUDGET_SECS`.

    The budget covers waiting for a free slot and the read itself, so concurrent
    healthy reads take turns and all answer, and a caller is released within the budget
    when every slot stays held by a wedged read. Raises :class:`HooksDirStalled` when
    the budget runs out. The reading thread stays blocked in the kernel; only the
    caller is released. It is a daemon thread, so a wedged read never keeps the
    process from exiting, as a ``ThreadPoolExecutor`` worker would: the interpreter
    joins those at exit.
    """
    deadline = time.monotonic() + READ_BUDGET_SECS
    if not _read_slots.acquire(timeout=READ_BUDGET_SECS):
        raise HooksDirStalled(
            f"every hooks-folder reader stayed held for {READ_BUDGET_SECS:g}s by earlier reads"
        )
    answers: list[_ReadT] = []
    errors: list[BaseException] = []
    finished = threading.Event()

    def run() -> None:
        try:
            answers.append(read())
        except BaseException as exc:  # noqa: BLE001 (re-raised in the caller below)
            errors.append(exc)
        finally:
            _read_slots.release()
            finished.set()

    try:
        threading.Thread(target=run, name="mc-hooks-dir", daemon=True).start()
    except BaseException:
        _read_slots.release()
        raise
    if not finished.wait(timeout=max(0.0, deadline - time.monotonic())):
        raise HooksDirStalled(
            f"reading the user's hooks folder took longer than {READ_BUDGET_SECS:g}s"
        )
    if errors:
        raise errors[0]
    return answers[0]


# --------------------------------------------------------------------------- #
# The one rule for an access failure on the way to, or inside, a hooks folder.
#
# A step that refuses an access is a folder whose mode or ACL says no. When this uid
# owns that folder, an agent running as this uid could have set that mode, so the
# reader refuses (``HooksDirUnreadable``). When another user owns it, no agent could
# have, and the reader keeps main's answer: skip the entry, or keep the previous one.
# Which folder refuses is found by walking the path one name at a time through
# descriptors, never by a fresh path lookup an agent could race: each name is looked
# up in the open descriptor of the folder above it, so a mode put back between the
# failure and this walk shows as "nothing refuses now", which also refuses, since only
# the folder's owner can toggle a mode.
# --------------------------------------------------------------------------- #

#: Whether descriptor-relative lookups (``O_PATH`` plus ``dir_fd``) are available; Linux.
_DESCRIPTOR_WALK = hasattr(os, "O_PATH") and os.open in os.supports_dir_fd


def _this_uid() -> int | None:
    getuid = getattr(os, "getuid", None)
    return getuid() if getuid is not None else None


def _refusing_folder_owner(path: str, *, listing: bool) -> int | None:
    """The uid owning the first folder that refuses *path*'s lookup, or its listing.

    Links are followed as the lookup follows them. ``None`` when nothing refuses now, or
    the path is gone. Without descriptor walks (macOS, whose Seatbelt profile denies the
    mode change on every guarded name), each prefix is stat-ed by path.
    """
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    if not _DESCRIPTOR_WALK:
        return _refusing_folder_owner_by_path(path, listing=listing)
    lookup = os.O_PATH | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    folder = os.open(os.sep, lookup | os.O_DIRECTORY)
    pending = path.split(os.sep)
    hops = 0
    try:
        while pending:
            name = pending.pop(0)
            if name in ("", "."):
                continue
            try:
                found = os.open(name, lookup, dir_fd=folder)
            except PermissionError:
                return os.fstat(folder).st_uid
            except OSError:
                return None
            if stat.S_ISLNK(os.fstat(found).st_mode):
                os.close(found)
                hops += 1
                if hops > _MAX_LINK_HOPS:
                    return None
                target = os.readlink(name, dir_fd=folder)
                pending[:0] = target.split(os.sep)
                if target.startswith(os.sep):
                    os.close(folder)
                    folder = os.open(os.sep, lookup | os.O_DIRECTORY)
                continue
            os.close(folder)
            folder = found
        if listing:
            try:
                os.close(os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=folder))
            except PermissionError:
                return os.fstat(folder).st_uid
            except OSError:
                return None
        return None
    finally:
        os.close(folder)


def _refusing_folder_owner_by_path(path: str, *, listing: bool) -> int | None:
    resolved = os.path.realpath(path)
    prefix = os.sep
    for name in [n for n in resolved.split(os.sep) if n]:
        child = os.path.join(prefix, name)
        try:
            os.lstat(child)
        except PermissionError:
            return os.stat(prefix).st_uid
        except OSError:
            return None
        prefix = child
    if listing:
        try:
            with os.scandir(resolved):
                pass
        except PermissionError:
            return os.stat(resolved).st_uid
        except OSError:
            return None
    return None


def an_agent_could_have_refused(path: str, *, listing: bool = False) -> bool:
    """After a ``PermissionError`` on *path*, whether an agent of this uid could cause it.

    True when the folder that refuses is this uid's, or when nothing refuses now (a
    mode was toggled, which only the folder's owner can do). False when another user's
    folder refuses, and on Windows, where no Crew sandbox runs. Never raises.
    """
    uid = _this_uid()
    if uid is None:
        return False
    try:
        owner = _refusing_folder_owner(path, listing=listing)
    except OSError:
        return True
    return owner is None or owner == uid


def refuse_if_an_agent_could_have(
    exc: OSError, path: str, directory: str | Path, *, listing: bool = False
) -> None:
    """Raise :class:`HooksDirUnreadable` for *exc* on *path* unless main's answer stands.

    A ``PermissionError`` raises when :func:`an_agent_could_have_refused`, and returns
    when another user's folder refuses. Any other error but a gone entry raises: what
    is there is unknown. A gone entry returns.
    """
    if exc.errno in _ENTRY_GONE_ERRNOS:
        return
    if isinstance(exc, PermissionError) and not an_agent_could_have_refused(path, listing=listing):
        return
    raise HooksDirUnreadable(str(directory)) from exc


def walk_or_refuse(path: str) -> Walk:
    """:func:`walk`, raising :class:`HooksDirUnreadable` when an agent could have refused it.

    Any other failure propagates as it is, and the resolver answers the default.
    """
    found, error = _walk(path)
    if error is None:
        return found
    if isinstance(error, PermissionError) and an_agent_could_have_refused(path):
        raise HooksDirUnreadable(found.resolved) from error
    raise error


#: Errors that mean an entry of a listed folder is gone or is a link that leads nowhere.
#: A folder on the way made unsearchable after the listing reports ``EACCES`` instead,
#: never one of these.
_ENTRY_GONE_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENAMETOOLONG})


def entry_error_or_refuse(exc: OSError, directory: Path) -> None:
    """Return when *exc* on an entry of *directory* leaves main's answer; raise otherwise.

    The rule of :func:`refuse_if_an_agent_could_have`, judged on the path *exc* names: a
    gone entry, or a ``PermissionError`` from another user's folder (a link whose
    target sits under it), is skipped as on main; one an agent could have caused, and
    any other error, raises.
    """
    refuse_if_an_agent_could_have(exc, os.fspath(exc.filename or directory), directory)


def stat_entry_or_refuse(
    entry: Path, directory: Path, *, follow_links: bool
) -> os.stat_result | None:
    """*entry*'s ``stat`` (``lstat`` without *follow_links*), or ``None`` when it is gone.

    Any other failure raises, as :func:`entry_error_or_refuse` says.
    """
    try:
        return os.stat(entry) if follow_links else os.lstat(entry)
    except OSError as exc:
        entry_error_or_refuse(exc, directory)
        return None


#: Whether this platform takes ``dir_fd`` for the calls the recheck below makes.
_DESCRIPTOR_RELATIVE_CALLS = {os.open, os.access, os.stat} <= os.supports_dir_fd


def refuse_unless_the_entry_refuses(
    entry: Path, directory: Path, check: Callable[[str, int], bool]
) -> None:
    """After a check on *entry* failed by path, find out whether the entry or the way refused.

    *check* is asked again relative to the entry's own folder, opened as a descriptor,
    so no folder above it takes part. When it now passes, the failure came from
    a folder on the way (a mode toggled between the listing and the read), and
    :class:`HooksDirUnreadable` is raised naming *directory*. When it still fails, the
    entry itself refuses (its own mode, a ``noexec`` mount, an LSM denial) and the caller
    skips it, as before. A folder that cannot be opened is a way that cannot be read.
    Without descriptor-relative calls (Windows, where no Crew sandbox runs) the caller
    skips.
    """
    if not _DESCRIPTOR_RELATIVE_CALLS:
        return
    try:
        folder = os.open(entry.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError as exc:
        entry_error_or_refuse(exc, directory)
        return
    try:
        passes = check(entry.name, folder)
    finally:
        os.close(folder)
    if passes:
        raise HooksDirUnreadable(str(directory))


def refuse_unless_unread_by_shape(path: Path, directory: Path, *, max_bytes: int) -> None:
    """After a hook file of *directory* read as nothing, raise when a folder on the way refused.

    A read helper that answers ``None`` for any failure says nothing about which. A link,
    a hardlinked inode, a non-regular file or one over *max_bytes* is refused for its
    shape and is skipped. A plain file is opened again relative to its own folder
    (:func:`refuse_unless_the_entry_refuses`): when that opens, the failure came from a
    folder on the way and :class:`HooksDirUnreadable` is raised; a file whose own mode
    refuses reading is skipped, as before.
    """
    found = stat_entry_or_refuse(path, directory, follow_links=False)
    if found is None:
        return
    refused_by_shape = (
        not stat.S_ISREG(found.st_mode) or found.st_nlink > 1 or found.st_size > max_bytes
    )
    if not refused_by_shape:
        refuse_unless_the_entry_refuses(path, directory, opens_for_reading)


def opens_for_reading(name: str, folder: int) -> bool:
    """Whether *name* in the open *folder* opens for reading, without following a link."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        os.close(os.open(name, flags, dir_fd=folder))
    except OSError:
        return False
    return True


def runs_for_this_process(name: str, folder: int) -> bool:
    """Whether the kernel lets this process execute *name* in the open *folder*."""
    try:
        return os.access(name, os.X_OK, dir_fd=folder)
    except OSError:
        return False


def is_a_regular_file(name: str, folder: int) -> bool:
    """Whether *name* in the open *folder* is a regular file, its link followed."""
    try:
        return stat.S_ISREG(os.stat(name, dir_fd=folder).st_mode)
    except OSError:
        return False


def list_or_refuse(directory: Path) -> list[Path]:
    """The entries of *directory*, raising :class:`HooksDirUnreadable` when an agent could
    have stopped the listing (:func:`an_agent_could_have_refused`). A listing another
    user's folder stops propagates its ``PermissionError``, and the caller keeps main's
    answer. Any other ``OSError`` propagates as it is."""
    try:
        return list(directory.iterdir())
    except PermissionError as exc:
        if an_agent_could_have_refused(str(directory), listing=True):
            raise HooksDirUnreadable(str(directory)) from exc
        raise


def blocking_folder(
    spelling: str, found: Walk, error: OSError | ValueError | None, *, listing: bool
) -> str | None:
    """The folder that stops *spelling* from being read, when an agent could have, else ``None``.

    Judged on the walk the caller already made (*found* and *error*, from
    :func:`walk_spelling`), so the answer and whatever the caller seals come from one
    walk. A walk stopped by a folder it may not search (``EACCES``) blocks; with
    *listing*, the reached directory itself is also listed. The answer follows
    :func:`an_agent_could_have_refused`: a folder this uid owns counts, and so does a
    refusal that is gone by the time it is examined; a folder another user owns keeps
    the reader's usual answer. Never raises.
    """
    if isinstance(error, PermissionError):
        return found.resolved if an_agent_could_have_refused(spelling) else None
    if error is not None or not listing:
        return None
    try:
        with os.scandir(found.resolved):
            pass
    except PermissionError:
        refused = an_agent_could_have_refused(found.resolved, listing=True)
        return found.resolved if refused else None
    except OSError:
        return None
    return None


def owned_by_this_uid(path: str) -> bool:
    """Whether an agent of this uid could change what decides access to *path*.

    That is the first folder that refuses its lookup, or *path* itself when nothing
    refuses, found through descriptors (:func:`_refusing_folder_owner`) so a mode
    toggled on a folder above it cannot make it read as another user's. ``False`` on
    Windows, where no Crew sandbox runs, and when *path* is gone.
    """
    uid = _this_uid()
    if uid is None:
        return False
    try:
        refusing = _refusing_folder_owner(path, listing=False)
        if refusing is not None:
            return refusing == uid
        return os.stat(path).st_uid == uid
    except PermissionError:
        return True  # a mode toggled between the walk and the stat: only an owner can
    except OSError:
        return False


def _walk(path: str) -> tuple[Walk, OSError | ValueError | None]:
    if "\0" in path:
        return Walk(resolved=path, entries=(), missing=()), ValueError("path contains a NUL byte")
    if os.sep == "\\":
        # No Crew sandbox runs on Windows, so nothing there is sealed or guarded: the
        # answer is the OS's own, as ``Path.resolve`` gives it, with no entries.
        try:
            return Walk(resolved=str(Path(path).resolve()), entries=(), missing=()), None
        except (OSError, ValueError) as exc:
            return Walk(resolved=path, entries=(), missing=()), exc
    try:
        absolute = path if os.path.isabs(path) else os.path.join(os.getcwd(), path)
    except OSError as exc:  # the process's working directory was removed
        return Walk(resolved=path, entries=(), missing=()), exc
    entries: dict[str, None] = {}
    missing: dict[str, None] = {}
    resolved, pending = _anchor_and_names(absolute)
    hops = 0
    # The name the walk ended on, while nothing (a ``..``, a link) came after it.
    final: str | None = None
    while pending:
        name = pending.pop(0)
        if name in ("", "."):
            continue
        final = None
        if name == "..":
            resolved = os.path.dirname(resolved)
            continue
        current = os.path.join(resolved, name)
        entries[current] = None
        try:
            value = os.readlink(current)
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.ENOENT, errno.ENOTDIR):
                # EACCES, ENAMETOOLONG, ELOOP: the walk cannot say what is there
                return Walk(resolved, tuple(entries), tuple(missing)), exc
            if not os.path.lexists(current):
                missing[current] = None
            resolved = final = current
            continue
        hops += 1
        if hops > _MAX_LINK_HOPS:
            error = ValueError(f"too many links resolving {path!r}")
            return Walk(resolved, tuple(entries), tuple(missing)), error
        anchor, names = _anchor_and_names(value)
        pending[:0] = names
        resolved = anchor or os.path.dirname(current)
    if final is not None and list(entries)[-1] == final:
        # The reached directory itself, last stepped on: it is sealed, not guarded.
        # One a ``..`` climbed back to was stepped on before and stays an entry.
        entries.pop(final)
        missing.pop(final, None)
    return Walk(resolved=resolved, entries=tuple(entries), missing=tuple(missing)), None


def _anchor_and_names(path: str) -> tuple[str, list[str]]:
    """The root *path* starts from (``""`` when relative), and its names. POSIX only."""
    if path.startswith(os.sep):
        return os.sep, path.lstrip(os.sep).split(os.sep)
    return "", path.split(os.sep)


def _default_spelling() -> str:
    """``$HOME/.kiro/hooks``, where Crew and kiro-cli read hooks by default."""
    return os.path.join(os.path.expanduser("~"), ".kiro", "hooks")


def _kiro_home_written() -> str | None:
    """``$KIRO_HOME/hooks`` as written, ``~`` expanded, whenever the variable is set."""
    override = os.environ.get("KIRO_HOME")
    if not override:
        return None
    return os.path.join(os.path.expanduser(override), "hooks")


def agent_settings() -> dict:
    """The ``agent`` section of Crew's ``config.json``, for every reader of the hooks setting.

    Read as the load reads it (BOM-tolerant, gateway-endorsed). An absent file, one that
    does not parse, and one another user's folder keeps from being read are no settings,
    as on main. A file an agent of this uid could have made unreadable raises
    :class:`HooksDirUnreadable`: read as no settings, the configured hooks folder would
    drop out of the seal and the file-edit fence while Crew would read it again once the
    mode is put back.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.config.loader_locations import read_endorsed_config_text
    from kiro_crew.user_json import loads_user_json

    path = agent_mod._mc_config_path()
    try:
        document = loads_user_json(read_endorsed_config_text(path))
    except FileNotFoundError:
        return {}
    except OSError as exc:
        refuse_if_an_agent_could_have(exc, os.fspath(path), path)
        return {}
    except ValueError:  # not UTF-8, or not JSON: the load ignores it too
        return {}
    section = document.get("agent") if isinstance(document, dict) else None
    return section if isinstance(section, dict) else {}


def _configured_written() -> str | None:
    """``agent.kiro_hooks_dir`` as written, ``~`` expanded, whether Crew accepts it or not.

    ``None`` when the setting is unset or not a string. Raises
    :class:`HooksDirUnreadable` as :func:`agent_settings` does.
    """
    raw = agent_settings().get("kiro_hooks_dir")
    if not (isinstance(raw, str) and raw):
        return None
    return os.path.expanduser(raw)


def configured_dir_accepted(resolved: str) -> bool:
    """Whether Crew reads hooks from *resolved*, where ``agent.kiro_hooks_dir`` was walked to.

    ``config.json`` is LLM-writable, so the directory must sit strictly under ``$HOME``
    (not be it: that would scan the whole home) and outside every sensitive location.
    The resolver and the seal both judge the setting by this one rule. The walk's answer
    is already canonical, so the canonical-path gate judges it, inline off the event
    loop: a busy resolver pool cannot turn the person's folder into a rejected setting,
    which the seal would then leave writable while Crew went back to reading it. An
    answer that cannot be verified (only the bounded gate on the event loop gives one)
    raises :class:`HooksDirUnreadable`, so the caller refuses; nothing else raises.
    """
    from kiro_crew.security import (
        PathResolutionStalled,
        canonical_path_refusal,
        is_unverifiable_path_refusal,
    )

    try:
        if Path.home().resolve() not in Path(resolved).parents:
            return False
    except (OSError, RuntimeError, ValueError):
        return False
    try:
        refusal = canonical_path_refusal(resolved)
    except PathResolutionStalled as exc:
        raise HooksDirUnreadable(resolved) from exc
    if refusal is not None and is_unverifiable_path_refusal(refusal):
        raise HooksDirUnreadable(resolved)
    return refusal is None


def _kiro_home_accepted(override: str) -> bool:
    """Whether Crew honours ``KIRO_HOME`` at *override*, judged on the walker's answer.

    :func:`kiro_crew.config.paths.kiro_home`'s rule (not a filesystem root or a system
    directory), applied to what the walk reaches rather than to a non-strict
    ``Path.resolve``, which answers an unresolved name when a folder on the way cannot
    be searched. A walk an agent could have stopped raises :class:`HooksDirUnreadable`;
    one another user's folder stops keeps main's answer, which seals nothing.
    """
    from kiro_crew.config.paths import _is_unsafe_home

    found, error = _walk(override)
    if error is not None:
        if isinstance(error, PermissionError) and an_agent_could_have_refused(override):
            raise HooksDirUnreadable(found.resolved) from error
        return False
    return not _is_unsafe_home(Path(found.resolved))


@dataclass(frozen=True)
class HooksSpelling:
    """One spelling a reader of the user's hooks uses, as written, and what it is."""

    written: str
    #: ``"default"``, ``"kiro_home"`` or ``"configured"``; a spelling two sources write
    #: the same way carries both.
    sources: tuple[str, ...]
    #: For ``"kiro_home"``: the ``KIRO_HOME`` value, ``~`` expanded.
    kiro_home: str | None = None


@dataclass(frozen=True)
class SpellingWalk:
    """One spelling's walk, and whether a reader reads hooks where it ends."""

    spelling: str
    #: What the walk reached and the entries to guard (with the reached name too, for a
    #: rejected spelling a write inside ``$HOME`` could replace).
    found: Walk
    error: OSError | ValueError | None
    #: Whether a reader reads hooks from ``found.resolved``, so the seal seals it.
    accepted: bool


def hooks_spellings() -> list[HooksSpelling]:
    """Every spelling a reader of the user's hooks may use, from the raw inputs alone.

    ``$HOME/.kiro/hooks``, ``$KIRO_HOME/hooks`` whenever the variable is set, and the
    ``agent.kiro_hooks_dir`` setting whenever it is a string (:func:`agent_settings`),
    accepted or not: which ones a reader accepts is decided by :func:`walk_spelling` on
    the same walk that decides what is sealed. Raises :class:`HooksDirUnreadable` when
    an agent could have made the setting unreadable.
    """
    found: dict[str, list[str]] = {_default_spelling(): ["default"]}
    kiro_home_written = _kiro_home_written()
    if kiro_home_written:
        found.setdefault(kiro_home_written, []).append("kiro_home")
    configured = _configured_written()
    if configured:
        found.setdefault(configured, []).append("configured")
    override = os.environ.get("KIRO_HOME")
    return [
        HooksSpelling(
            written,
            tuple(sources),
            os.path.expanduser(override) if override and "kiro_home" in sources else None,
        )
        for written, sources in found.items()
    ]


def walk_spelling(spelling: HooksSpelling) -> SpellingWalk:
    """Walk *spelling* once and judge, from that walk, whether a reader accepts it.

    The default is always read. ``KIRO_HOME`` is accepted by :func:`_kiro_home_accepted`
    and the setting by :func:`configured_dir_accepted` on this walk's answer, which is
    the rule the resolver applies to its own walk. A walk that fails returns the entries
    it stepped on before: a loop or a NUL byte is how a reader rejects a spelling, and
    an agent that replaces one of those entries can make it resolve, so they are guarded
    like any other. A rejected spelling's reached name is an entry too, since nothing
    seals it and replacing it re-points the spelling, unless it is ``$HOME`` or a folder
    above it, which no write inside ``$HOME`` can replace. Raises
    :class:`HooksDirUnreadable` when an agent could have stopped the ``KIRO_HOME`` walk,
    and when the setting's verdict cannot be verified (:func:`configured_dir_accepted`).
    """
    found, error = _walk(spelling.written)
    accepted = "default" in spelling.sources
    if not accepted and spelling.kiro_home is not None:
        accepted = _kiro_home_accepted(spelling.kiro_home)
    if not accepted and "configured" in spelling.sources:
        accepted = error is None and configured_dir_accepted(found.resolved)
    if not accepted and _replaceable_from_home(found.resolved):
        missing = found.missing
        if not os.path.lexists(found.resolved):
            missing = (*missing, found.resolved)
        found = Walk(found.resolved, (*found.entries, found.resolved), missing)
    return SpellingWalk(spelling.written, found, error, accepted)


def _replaceable_from_home(path: str) -> bool:
    if not path or "\0" in path or not os.path.isabs(path):
        return False
    home = os.path.realpath(os.path.expanduser("~"))
    return path != home and not (home + os.sep).startswith(path.rstrip(os.sep) + os.sep)


def resolve_kiro_hooks_dir(agent_cfg: dict, *, audit: bool = True) -> Path:
    """The ``~/.kiro/hooks`` directory for *agent_cfg*, HOME-contained.

    ``agent.kiro_hooks_dir`` when set and safe, else the default
    ``~/.kiro/hooks``. ``config.json`` is LLM-writable, so a custom override is
    required to resolve UNDER the user's HOME (not equal to it) and outside a
    sensitive location; a rejected value falls back to the default rather than turning
    the directory off. A folder on the way an agent could have made unreadable, and a
    verdict that cannot be verified, raise :class:`HooksDirUnreadable` instead, so the
    caller refuses rather than read the default. Shared by the ``*.sh`` script autoimport and the standalone
    ``*.json`` hook-file loader
    (:func:`kiro_crew.agent_sdk.spec_hooks.user_hook_files`) so the two agree on
    exactly one directory and its containment rule.

    *audit* controls whether a rejected override writes the WARNING and the SEL
    rejection event. The install path leaves it ``True`` (the rejection is logged
    and audited once, where it happens). The per-turn resolution
    (:func:`kiro_crew.agent.resolved_kiro_hooks_dir`) passes ``False``: it runs on
    every KAS turn, so auditing there would fill the log and the SEL trail with the
    same rejection on each turn. The fallback itself is unchanged -- only the
    reporting is suppressed.
    """
    from kiro_crew import agent as agent_mod

    hooks_dir = agent_mod._DEFAULT_KIRO_HOOKS_DIR
    if not isinstance(agent_cfg, dict):
        return hooks_dir
    custom_dir = agent_cfg.get("kiro_hooks_dir")
    if not (isinstance(custom_dir, str) and custom_dir):
        return hooks_dir
    # config.json is LLM-writable; a malicious override could point hooks_dir at
    # /tmp, a world-writable mount, or ~/Downloads. Require the resolved path to
    # live under the user's HOME and not match a sensitive location. On any
    # failure, log + SEL audit and fall back to the default (~/.kiro/hooks)
    # rather than turning the directory off entirely - the safe default is still
    # available.
    requested = Path(os.path.expanduser(custom_dir))
    try:
        resolved: Path | None = Path(walk_or_refuse(str(requested)).resolved)
    except (OSError, ValueError):
        # OSError: ENAMETOOLONG, EACCES. ValueError: a symlink loop (the walk),
        # or Path() / the walk rejecting a string with null bytes
        # (``"\x00"``) or similar malformed Unicode. An LLM-writable
        # ``kiro_hooks_dir: "\x00"`` would otherwise propagate ValueError up
        # through install_agent() and crash agent bootstrap (denial of service).
        resolved = None
    # The rule the seal applies to its own walk, so the two accept the same directories.
    if resolved is None or not configured_dir_accepted(str(resolved)):
        if audit:
            agent_mod.logger.warning(
                "kiro_hooks_dir %s rejected (must resolve under %s and not be "
                "sensitive), falling back to %s",
                agent_mod._hook_diagnostic(custom_dir),
                os.path.expanduser("~"),
                agent_mod._DEFAULT_KIRO_HOOKS_DIR,
            )
            agent_mod._sel_hook_rejected(
                "autoimport", str(requested), "kiro_hooks_dir outside HOME or sensitive"
            )
        return agent_mod._DEFAULT_KIRO_HOOKS_DIR
    # Return the already-resolved path, not the unresolved ``requested``. Keeping
    # ``requested`` would leave a symlink-swap window: a path component could be
    # swapped between this resolve() and a later one, bypassing the HOME
    # containment check just performed.
    return resolved


def _configured_reached(written: str) -> str | None:
    """Where Crew reads hooks for the setting *written*, or ``None`` when it rejects it.

    The resolver's walk and rule. Raises :class:`HooksDirUnreadable` as
    :func:`walk_or_refuse` does.
    """
    try:
        found = walk_or_refuse(written)
    except (OSError, ValueError):
        return None
    return found.resolved if configured_dir_accepted(found.resolved) else None


def refuse_unless_every_spelling_walks() -> None:
    """Raise :class:`HooksDirUnreadable` when an agent could have stopped any spelling's walk.

    For the file-edit gate, which fences each spelling's reached directory: one it cannot
    walk names no directory to fence, so the gate refuses every edit until the folder
    is searchable again, as it does for an unreadable ``config.json``. Every spelling
    :func:`hooks_spellings` lists counts, accepted or not, a link's target included
    (``$KIRO_HOME`` through a link, a setting written through an alias or with ``..``).
    Another user's folder keeps main's answer, and so does any other walk failure.
    """
    for spelling in hooks_spellings():
        try:
            walk_or_refuse(spelling.written)
        except (OSError, ValueError):  # not HooksDirUnreadable, which passes through
            continue


def configured_kiro_hooks_dir_spellings() -> list[str]:
    """The configured directory's paths for the file-edit gate: reached, and as written.

    The written form is included only when it is absolute and has no ``.`` or ``..``
    name, so it names the same directory as a path. ``[]`` while Crew does not read
    the setting. Raises :class:`HooksDirUnreadable` when an agent could have made
    ``config.json`` or a folder on the setting's way unreadable, so the gate refuses
    every edit rather than fencing a partial answer; any other failure answers ``[]``.
    """
    written = _configured_written()
    if written is None:
        return []
    reached = _configured_reached(written)
    if reached is None:  # Crew reads the fenced default instead
        return []
    spellings = [reached]
    if os.path.isabs(written) and os.path.normpath(written) == written.rstrip(os.sep):
        spellings.insert(0, written.rstrip(os.sep) or os.sep)
    return list(dict.fromkeys(spellings))
