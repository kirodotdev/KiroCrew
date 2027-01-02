"""The crew home's POSIX ``kirocrew`` entry: the link check, its forwarder and its readers.

The entry in ``<crew home>/kirocrew-bin`` (:mod:`kiro_crew.env_own_kirocrew`) is a
symlink to the launcher this gateway runs. A launcher that finds its environment
from the path it was invoked by fails through that link, so a new link is checked
off the start path and becomes a forwarder script where it must
(:func:`replace_link_with_forwarder`). Kept out of :mod:`kiro_crew.env_own_kirocrew`,
which every MCP server imports at start: only the gateway's refresh and the readers
that ask which launcher the entry runs import this, when they need it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shlex
import stat
import subprocess
import sys
import uuid
from collections.abc import Callable
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.config.paths import peek_data_home
from kiro_crew.env_own_kirocrew import OWN_KIROCREW_DIR, _prints_this_version

logger = logging.getLogger(__name__)

#: The lines around the quoted target in a POSIX forwarder's body.
_POSIX_FORWARDER_HEAD = "#!/bin/sh\nexec "
_POSIX_FORWARDER_TAIL = ' "$@"\n'

#: Beside the POSIX entry: the launcher and version the last link check judged.
_CHECKED_NAME = "kirocrew.checked"

#: Larger than any forwarder :func:`posix_forwarder` writes for a path within
#: ``PATH_MAX``, quoting included, so the reader never sees a cut body.
_POSIX_FORWARDER_MAX_BYTES = 64 * 1024


def posix_forwarder(target: str) -> bytes:
    """The POSIX ``kirocrew`` body that runs *target* with the caller's arguments.

    ``exec`` runs *target* by its own path, with the caller's arguments,
    environment and exit code; ``shlex.quote`` makes any path one word.
    """
    return os.fsencode(f"{_POSIX_FORWARDER_HEAD}{shlex.quote(target)}{_POSIX_FORWARDER_TAIL}")


def _posix_forwarder_target(raw: bytes) -> str | None:
    """The target of a :func:`posix_forwarder` body, else ``None``."""
    text = os.fsdecode(raw)
    if not (text.startswith(_POSIX_FORWARDER_HEAD) and text.endswith(_POSIX_FORWARDER_TAIL)):
        return None
    quoted = text[len(_POSIX_FORWARDER_HEAD) : -len(_POSIX_FORWARDER_TAIL)]
    try:
        words = shlex.split(quoted)
    except ValueError:
        return None
    # Only an absolute target names one file: sh looks a bare word up on PATH.
    if len(words) != 1 or shlex.quote(words[0]) != quoted or not os.path.isabs(words[0]):
        return None
    return words[0]


def own_entry_target(path: str) -> str | None:
    """The launcher the crew home's POSIX forwarder runs, when *path* resolves to it.

    ``os.path.realpath`` follows the usual symlink entry to the launcher but stops
    at a forwarder, so a caller asking which launcher an agent's ``kirocrew``
    runs reads this instead. Judged by where *path* resolves, never by its name:
    only the entry in the sealed ``kirocrew-bin``, which no agent can write, is
    read. Anything else, a Windows host, or a file that is not exactly a
    :func:`posix_forwarder` body answers ``None``. A FIFO answers at once.
    """
    if platform_compat.IS_WINDOWS:
        return None
    try:
        own = os.path.realpath(peek_data_home() / OWN_KIROCREW_DIR)
        real = os.path.realpath(path)
    except (OSError, ValueError, RuntimeError):
        return None
    if real != os.path.join(own, "kirocrew"):
        return None
    return read_posix_forwarder(real)


def read_posix_forwarder(path: str) -> str | None:
    """The target of the :func:`posix_forwarder` at *path*, else ``None``.

    Wherever *path* is, so only for a caller that trusts its location, as
    :func:`own_entry_target` does. Opened without following a link and without
    waiting, so a FIFO answers at once, and read whole up to a bound no
    forwarder reaches.
    """
    raw = _read_small_file(path)
    return None if raw is None else _posix_forwarder_target(raw)


def _read_small_file(path: str | Path) -> bytes | None:
    """*path*'s bytes when it is a regular file within the forwarder bound, else ``None``."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _POSIX_FORWARDER_MAX_BYTES:
            return None
        return bounded_read_fd(fd, _POSIX_FORWARDER_MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)


def _check_key(target: str) -> bytes | None:
    """This version and *target*'s file identity, which a stored verdict must match."""
    from kiro_crew import version_line  # noqa: PLC0415  import cycle

    try:
        info = os.stat(target)
    except OSError:
        return None
    identity = f"{version_line()}\n{target}\n{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}"
    return hashlib.sha256(identity.encode("utf-8", "surrogateescape")).hexdigest().encode()


def link_checked(link: Path, target: str) -> bool:
    """Whether a :func:`replace_link_with_forwarder` run found *target* works through *link*.

    Keyed by this version and *target*'s device, inode and change time, so a
    reinstall at the same path or an upgrade is checked again.
    """
    key = _check_key(target)
    return key is not None and _read_small_file(link.with_name(_CHECKED_NAME)) == key


def _in_running_install(target: str) -> bool:
    """Whether *target*, as spelled and as resolved, lies in the running install's root.

    The check runs its launcher with the gateway's access, outside any sandbox,
    so only a launcher of the install this process already runs from is run, and
    only by a path no link outside that root can redirect between the check and
    the run.
    """
    root = os.path.realpath(sys.exec_prefix)
    return all(
        os.path.commonpath([root, path]) == root
        for path in (os.path.abspath(target), os.path.realpath(target))
    )


def _still_the_link(link: Path, target: str) -> bool:
    return link.is_symlink() and os.readlink(link) == target


def replace_link_with_forwarder(link: Path, target: str) -> None:
    """Swap the symlink *link* for :func:`posix_forwarder` when only *target* runs.

    A launcher that finds its environment from the path it was invoked by reads
    the crew home's path through a link and fails there. Blocking, so the
    gateway runs it off its start path. Only a *target* inside the running
    install's root is run (:func:`_in_running_install`). It is run with
    ``--version`` directly and then through a private link to it beside *link*,
    never through *link*, which another gateway may repoint. When both print this install's version line, the link works
    and that is recorded beside it (:func:`link_checked`), so later starts do not
    run the check again. When only *target* does, the forwarder is written
    through a staged file and a rename. Either write happens only while *link*
    is still the symlink to *target* that was run, so a newer gateway's entry is
    never replaced. Anything else (*target* failing, an error, a timeout) records
    nothing and keeps the link, and the next start checks again. Never raises.
    """
    staged = link.with_name(f".kirocrew.{uuid.uuid4().hex}.tmp")
    probe = link.with_name(f".kirocrew.{uuid.uuid4().hex}.probe") / link.name
    try:
        key = _check_key(target)
        if key is None or not _in_running_install(target) or not _still_the_link(link, target):
            return
        if not _prints_this_version(Path(target)):
            return
        probe.parent.mkdir(mode=0o700)
        probe.symlink_to(target)
        if _prints_this_version(probe):
            if _still_the_link(link, target):
                atomic_write(link.with_name(_CHECKED_NAME), key)
            return
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
        with os.fdopen(fd, "wb") as handle:
            handle.write(posix_forwarder(target))
        if not _still_the_link(link, target):
            return
        replace_with_retry(staged, link)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Kept the kirocrew link %s: %s", link, exc)
        return
    finally:
        try:
            staged.unlink(missing_ok=True)
            probe.unlink(missing_ok=True)
            if probe.parent.is_dir():
                probe.parent.rmdir()
        except OSError:
            logger.debug("Could not remove %s or %s", staged, probe)
    logger.info("%s does not run through a link; wrote a forwarder at %s", target, link)


def path_launcher(usable: Callable[[str], bool]) -> str:
    """The first *usable* ``kirocrew`` on PATH, reading a crew home's entry as its launcher.

    A ``kirocrew-bin`` entry, this crew home's or another's an agent PATH passed
    on, names the launcher a gateway last ran, not a launcher of its own: its
    link is read one hop and its forwarder read
    (:func:`~kiro_crew.env_own_kirocrew.read_posix_forwarder`), so the cache holds
    the install rather than an entry a refresh rewrites. One whose launcher is
    gone is passed over, as a lookup skips a dangling link.
    """
    for entry in (os.environ.get("PATH") or os.defpath).split(os.pathsep):
        candidate = os.path.join(entry, "kirocrew")
        if not entry or not (os.path.isfile(candidate) and os.access(candidate, os.X_OK)):
            continue
        if in_a_kirocrew_bin(candidate):
            # One hop only: the link names the launcher, which may itself be a
            # dispatcher that picks its tool from the name it is run as.
            forwarded = read_posix_forwarder(candidate)
            if forwarded is None:
                try:  # not a link: the entry itself
                    forwarded = os.path.join(os.path.dirname(candidate), os.readlink(candidate))
                except OSError:
                    forwarded = None
            candidate = forwarded or candidate
        if usable(candidate):
            return candidate
    return ""


def in_a_kirocrew_bin(path: str) -> bool:
    """Whether *path* sits in a crew home's ``kirocrew-bin``, by real directory name."""
    return os.path.basename(os.path.realpath(os.path.dirname(path))) == OWN_KIROCREW_DIR
