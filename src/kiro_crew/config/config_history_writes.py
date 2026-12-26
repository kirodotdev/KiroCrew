"""When a version of ``config.json`` is kept: around each write, and at each gateway load.

:func:`kiro_crew.config.loosening_provenance.endorsing`, the one way a write of the file
goes, calls this before and after it; the gateway's config watcher calls
:func:`keep_loaded_config`. What a kept version is, and how many stay, is
:mod:`kiro_crew.config.config_history`.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
import time
from collections.abc import Iterator
from pathlib import Path

from kiro_crew.config import config_history, loosening_provenance, write_provenance
from kiro_crew.config.paths import config_dir
from kiro_crew.platform_compat import IS_LINUX, IS_POSIX, effective_uid


def _config_versions() -> tuple[Path, ...]:
    """The files that hold a version of ``config.json``: the one in effect, then the file."""
    endorsed = (
        (loosening_provenance._endorsed_path(loosening_provenance.LEAF_CONFIG),)
        if loosening_provenance.enforcement_active()
        else ()
    )
    return (*endorsed, config_dir() / loosening_provenance.LEAF_CONFIG)


def an_empty_version_exists() -> bool:
    """Whether the version in effect really says ``{}``, as none and a broken one also read."""
    for path in _config_versions():
        try:
            return config_history.parse(loosening_provenance.read_regular_with_retry(path)) == {}
        except FileNotFoundError:
            continue
        except OSError:
            return False
    return False


def keep_replaced(new: bytes, *, aside_too: bool, required: bool) -> list[config_history.SetAside]:
    """Keep the version that the save of *new* is about to replace: the one in effect.

    An outside edit still held for review never was in effect, so it is no version: it is set
    aside, unless *new* is that edit, which is a version once the save has landed. The same
    goes for a file beside an endorsed copy that is there but cannot be read or parsed: what
    was in effect is not known then.

    With *aside_too*, a file no copy can be kept of is set aside instead and returned, so a
    full disk or an unreadable file never leaves the owner without a way on. Only when
    *required* does a file that is neither kept nor set aside refuse the write; every other
    save goes ahead, and the failure is reported.
    """
    aside: list[config_history.SetAside] = []
    saved: list[bytes] = []
    in_effect: str | None = None  # "" when a file is there but does not say
    for path in _config_versions():
        content, held_edit = None, False
        try:
            content, since = (
                loosening_provenance.read_regular_with_retry(path),
                path.stat().st_mtime,
            )
        except FileNotFoundError:
            continue
        except OSError as exc:
            config_history.note_failure(exc)
            in_effect = in_effect or ""
        else:
            # Bytes that are no settings document are never a version.
            document = config_history.parse(content)
            says = None if document is None else config_history.digest(document)
            held_edit = None not in (says, in_effect) and says != in_effect
            in_effect = in_effect or says or ""
            if held_edit and says == config_history.digest(config_history.parse(new) or {}):
                continue
            if not held_edit and keep_version(content, since) and says:
                continue
        if not (aside_too or held_edit) or content in saved:
            continue
        try:
            aside.append(config_history.set_aside(path, content))
        except OSError as exc:
            if required:
                undo_set_aside(aside)
                raise _refused(path, exc, readable=content is not None) from exc
            config_history.note_failure(exc)
            continue
        except BaseException:
            undo_set_aside(aside)
            raise
        if content is not None:
            saved.append(content)
    return aside


def _refused(path: Path, error: OSError, *, readable: bool) -> Exception:
    """The refusal of a write whose *path* could not be kept: what happened, what to do next."""
    from kiro_crew.config.loader_document import ConfigWriteRefused

    folder = config_history.history_dir()
    if error.errno == errno.EINVAL:
        happened, next_step = f"{path} is not a regular file", "Move it away"
    else:
        happened = (
            f"Kiro Crew could not keep the current {path} in {folder} "
            f"({config_history.reason_of(error)})"
        )
        next_step = (
            f"Make {folder} a folder your account owns (`chmod 700`), free some space on its disk"
            if readable
            else f"Make {path} a file your account owns and can read (`chown`, then `chmod 600`)"
        )
    return ConfigWriteRefused(f"{happened}, so nothing was changed. {next_step}, then try again.")


def undo_set_aside(aside: list[config_history.SetAside]) -> None:
    """Put back each file set aside for a write that then failed."""
    for item in aside:
        # Only the gateway writes the endorsed copy, so what is there is the failed write's.
        # ``config.json`` may hold what another program wrote since.
        item.undo(replace=item.source.parent.name == loosening_provenance.ENDORSED_SUBDIR)


@contextlib.contextmanager
def replacing_config() -> Iterator[None]:
    """Hold the config lock over the owner's whole restore, with a readable endorsed copy.

    A write reads the endorsed copy first and stops when it cannot. The copy must keep its
    name until the new one replaces it, so it is made readable where it is, or the restore is
    refused. ``config.json`` itself may be unreadable: the write sets it aside first
    (:func:`keep_replaced`). All under one lock, so no other writer can land in between.
    """
    from kiro_crew.config.loader_document import (
        ConfigWriteRefused,
        _config_write_lock,
        _lock_target,
    )

    leaf = loosening_provenance.LEAF_CONFIG
    path = config_dir() / leaf
    if path.is_symlink() and not os.path.lexists(os.path.realpath(path)):
        # Its folder may be on a disk that is not mounted: a file written there is lost.
        # Asked before the lock, whose own file would make that folder.
        raise ConfigWriteRefused(
            f"{path} is a link to a file that is not there, so nothing was changed. "
            "Bring that file back or remove the link, then try again."
        )
    with _config_write_lock(_lock_target(path)):
        if loosening_provenance.enforcement_active():
            endorsed = loosening_provenance._endorsed_path(leaf)
            try:
                _readable(endorsed)
            except OSError as exc:
                raise ConfigWriteRefused(
                    f"Kiro Crew could not read {endorsed}, its record of the settings in effect "
                    f"({config_history.reason_of(exc)}), so nothing was changed. Make it a "
                    "regular file your account can read (`chmod 600`), then try again."
                ) from exc
        yield


def _readable(path: Path) -> None:
    """Make sure the file at *path*, if there is one, can be read; else raise ``OSError``.

    Its mode is put back to owner-only when it is this account's own regular file. On Linux
    the file is held open while it is judged and changed, so no other file can take its
    place in between. macOS cannot hold a file it may not read: there the change does not
    follow a link, and the folder is one that no sandbox can write to.
    """
    try:
        loosening_provenance.read_regular_with_retry(path)
        return
    except FileNotFoundError:
        return
    except PermissionError:
        if not IS_POSIX:
            raise
        held = os.open(path, os.O_PATH | os.O_NOFOLLOW) if IS_LINUX else None
        try:
            found = path.lstat() if held is None else os.fstat(held)
            if not stat.S_ISREG(found.st_mode) or found.st_uid != effective_uid():
                raise
            if held is None:
                os.chmod(path, 0o600, follow_symlinks=False)
            else:
                os.chmod(f"/proc/self/fd/{held}", 0o600)
        finally:
            if held is not None:
                os.close(held)
    loosening_provenance.read_regular_with_retry(path)


def keep_version(
    content: bytes,
    since: float | None = None,
    *,
    unless_held: bool = False,
    landed: bool = False,
) -> bool:
    """Whether *content* is held in the history now; a failure is reported, never raised.

    Old versions are deleted only with *landed*: *content* is what ``config.json`` says now,
    and never for a write the program makes on its own (:func:`kiro_crew.config.write_provenance.upkeep`).
    """
    try:
        config_history.keep(content, since, unless_held=unless_held)
        if landed and not write_provenance.in_upkeep():
            config_history.prune()
    except Exception as exc:
        config_history.note_failure(exc)
        return False
    return True


#: How long the watcher waits for a save, or another holder of the lock, to end.
_KEEP_LOCK_WAIT_SECS = 2.0


def keep_loaded_config(
    content: bytes | None, read_since: float | None = None, *, at_start: bool = False
) -> None:
    """Keep *content*, the ``config.json`` text a load has parsed, for the config watcher.

    What an editor, a script or an older Kiro Crew wrote never passes :func:`loosening_provenance.endorsing`,
    so this is what holds it before the next write from outside replaces it. The load's own
    text, never a second read: the file may say something else by now. A pending edit is not
    in effect, so a load does not read it. Waits briefly for the config lock, then goes on
    without it: not every holder is a save that keeps this version, and the lock only spares
    a copy of a version whose save is about to fail. A half-written file does not parse, so
    it is no version and pushes none out; the finished one is kept at the next load. Old
    versions are deleted only when *content* is new here, so another program's: a save by
    Kiro Crew has seen to its own. Nor with *at_start*: a start follows no write. Never raises; blocks its
    thread, so call it off the event loop.
    """
    if content is None or config_history.parse(content) is None:
        return
    try:
        _keep_loaded_config(content, read_since, at_start)
    except Exception as exc:
        config_history.note_failure(exc)


def _keep_loaded_config(content: bytes, read_since: float | None, at_start: bool) -> None:
    from kiro_crew.config.loader_document import _lock_target, try_config_write_lock
    from kiro_crew.config.loader_writeback import _inside_data_home

    path = config_dir() / loosening_provenance.LEAF_CONFIG
    # A read leaves no lock file beside the target of a link out of the data home. Without the
    # lock a save may be on its way there, and may fail, so nothing is deleted either.
    ours = _inside_data_home(_lock_target(path))
    deadline = time.monotonic() + _KEEP_LOCK_WAIT_SECS
    while True:
        with try_config_write_lock(path) if ours else contextlib.nullcontext(False) as locked:
            if locked or not ours or time.monotonic() >= deadline:
                since = _in_effect_since(content)
                # Still in effect, a version put back from outside is the newest again.
                # Otherwise it goes before the ones that took its place.
                settled = (locked or not ours) and since is not None
                new = locked and settled and not at_start and not _is_newest(content)
                keep_version(
                    content,
                    since or read_since,
                    unless_held=not settled,
                    landed=new,
                )
                return
        time.sleep(0.05)


def _is_newest(content: bytes) -> bool:
    newest = config_history.copies()[:1]
    return bool(newest) and newest[0].digest == config_history.digest(
        config_history.parse(content) or {}
    )


def _in_effect_since(content: bytes) -> float | None:
    """When *content* was written, ``None`` when the version in effect says otherwise now.

    Compared as settings: a load reads CRLF as LF and drops a BOM, so the bytes can differ.
    """
    loaded = config_history.parse(content)
    for path in _config_versions():
        try:
            if config_history.parse(loosening_provenance.read_regular_with_retry(path)) != loaded:
                return None
            return path.stat().st_mtime
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return None
