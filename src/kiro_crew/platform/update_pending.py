"""The record that a source-checkout ``kirocrew update`` moved the tree but has not finished it.

``kirocrew update`` on a git checkout resets the tree, then builds the dashboard and
installs the revision. Everything that decides "nothing to pull" reads git state only, so
once the reset has run, an update stopped before its install and build finish (Ctrl-C, a
failed step, a killed process) looks done to every later run. The update therefore writes
a marker into the checkout's own git directory just before the reset and removes it only
once the install and the build have succeeded; a later run that finds nothing to pull but
finds the marker finishes the update instead of reporting it up to date.

The git directory of a source install is writable to sandboxed agents (only its control
files are sealed, ``sandbox_git_control``), while ``kirocrew update`` runs unsandboxed. So
nothing here follows a link, blocks on a FIFO, or reads without bound: presence is one
``lstat``, the content is read only from a regular file and only to word a message, and
the decision to finish never depends on what the marker says. A planted marker can cause at
most one finish of the checkout as it is on disk.

The same directory holds the lock that keeps one update at a time per checkout
(:class:`UpdateHold`): finishing would otherwise let a second run start a second install
into the same interpreter while the first is still installing.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import subprocess
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

from kiro_crew.atomic_write import atomic_write
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.platform_lock_compat import file_lock, open_create_or_existing
from kiro_crew.subprocess_utf8 import UTF8_TEXT

#: The marker's name in the checkout's git directory (``git rev-parse --git-path``).
MARKER_NAME = "kirocrew-update-pending"
#: The lock's name beside it. No ``.lock`` suffix: that is git's own lockfile convention.
LOCK_NAME = "kirocrew-update-lock"
#: The most of the marker ever read; it holds one short JSON object.
_CONTENT_LIMIT = 4096
_TARGET_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
#: Flags that keep an open from following a planted link or parking on a FIFO, where the
#: platform has them (Windows has neither).
_SAFE_OPEN = (
    getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
)


def git_path(proj: str, name: str, env: Mapping[str, str]) -> Path | None:
    """The path git gives *name* in *proj*'s own git directory, or ``None``.

    ``--git-path`` resolves a linked worktree to that worktree's own git directory, which is
    the one whose HEAD the reset moves. It is asked WITHOUT ``--path-format=absolute``: that
    form resolves the path through a link at *name* itself (git 2.50), so a planted link
    would hand back its target and every read, write and unlink here would act on that file
    instead of the link. The plain form answers relative to the directory git ran in, *proj*,
    so a relative answer is joined to *proj* and never read against the process's own working
    directory. A failed or timed-out call, or an answer that is not one line, is ``None``: no
    location rather than a guess.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-path", name],
            cwd=proj,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    answer = (result.stdout or "").strip()
    if result.returncode != 0 or not answer or "\n" in answer:
        return None
    return Path(os.path.abspath(proj), answer)


def present(path: Path | None) -> bool:
    """Whether anything at all is at *path*: a file, a link, a FIFO or a folder.

    One ``lstat``. Only an absent name is absent; an entry that cannot even be looked at
    counts as present, so an update that cannot tell finishes rather than skips.
    """
    if path is None:
        return False
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def read_target(path: Path) -> str:
    """The commit the unfinished update was moving to, or ``""`` when it cannot be read.

    Read only from a regular file, opened without following a link or blocking on a FIFO,
    and at most :data:`_CONTENT_LIMIT` bytes. The answer words a message; it never decides
    anything.
    """
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return ""
        fd = os.open(path, os.O_RDONLY | _SAFE_OPEN)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        raw = bounded_read_fd(fd, _CONTENT_LIMIT)
    except OSError:
        return ""
    finally:
        os.close(fd)
    try:
        record = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ""
    target = record.get("target") if isinstance(record, dict) else None
    return target if isinstance(target, str) and _TARGET_RE.fullmatch(target) else ""


def write(path: Path, target: str) -> None:
    """Record that the update moving to *target* has not finished. Raises ``OSError``.

    A unique temporary in the same folder, then a rename: whatever entry is at the name, a
    planted link included, is replaced, never written through.
    """
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    atomic_write(path, json.dumps({"target": target, "started_at": started}) + "\n")


def remove(path: Path) -> None:
    """Remove the marker; an absent one is fine. Raises ``OSError`` for anything else.

    ``unlink`` removes a link itself, never its target; a folder at the name cannot be
    removed this way and raises.
    """
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)


class UpdateHold:
    """This run's hold on the one-update-per-checkout lock, released on exit or :meth:`release`.

    The lock file is opened without following a link or blocking on a FIFO, refused unless it
    is a regular file, and locked without waiting. Its descriptor is not inheritable (the
    ``os.open`` default), so no child the update starts can keep it held.
    """

    def __init__(self) -> None:
        self._stack: contextlib.ExitStack | None = None

    @property
    def held(self) -> bool:
        return self._stack is not None

    def acquire(self, path: Path | None) -> None:
        """Take the lock at *path*.

        Raises ``BlockingIOError`` when another process holds it, and ``OSError`` for any
        other failure: no location, a link, a FIFO or a folder at the name, an unopenable
        file. A second call while held does nothing.
        """
        if self._stack is not None:
            return
        if path is None:
            raise OSError("git named no location for the update lock")
        stack = contextlib.ExitStack()
        try:
            fd = open_create_or_existing(path, os.O_RDWR | _SAFE_OPEN, 0o600)
            stack.callback(os.close, fd)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(f"{path} is not a regular file")
            stack.enter_context(file_lock(fd, wait=False))
        except BaseException:
            stack.close()
            raise
        self._stack = stack

    def release(self) -> None:
        stack, self._stack = self._stack, None
        if stack is not None:
            stack.close()

    def __enter__(self) -> UpdateHold:
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()
