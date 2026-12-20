"""Cross-process serialization for workspace ``cli.json`` overlays.

kiro-cli reads workspace settings only from ``.kiro/settings/cli.json`` in the
folder it starts in, so the overlay must live in the work dir. When that work
dir is inside a user's git repository, the overlay and its lock would show up in
``git status`` as changes the user never made. When the work dir is a git
work-tree top, :func:`_exclude_from_git` keeps them out by adding them to the
repository's local ``info/exclude`` -- git's per-clone ignore list, which is
never committed. The overlay is added only when it was created under the lock: a
``cli.json`` that was already there can be the person's own, and an entry would
hide it in every worktree of the repository. A file the repository already
TRACKS is not hidden by that list; that case is a known limit.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.bounded_read import bounded_read
from kiro_crew.config.paths import kiro_home

logger = logging.getLogger(__name__)

CLI_SETTINGS_LOCK_NAME = ".kirocrew-cli-settings.lock"
_INTO_KIRO_HOME = "workspace CLI settings folder is a link into the global kiro settings"
_EXCLUDE_COMMENT = "# Kiro Crew session settings (local only)"
_READ_LIMIT = 1 << 20
_EXCLUDE_LINES = (f"/.kiro/settings/{CLI_SETTINGS_LOCK_NAME}",)
#: Added only for an overlay created under the lock (:func:`workspace_cli_settings_lock`).
_CREATED_EXCLUDE_LINES = ("/.kiro/settings/cli.json",)
#: The STARTUP ceiling. A native launch cannot wait long for this file, and a
#: launch that loses the lock has a safe fallback (authored agents).
CLI_SETTINGS_LOCK_TIMEOUT_SECS = 2.0
#: The ceiling for an operator action that is NOT on the startup path. Projection
#: holds this lock across a sub-second critical section, so a ceiling this far
#: above it makes losing the lock a stuck holder rather than routine contention --
#: which is what lets a caller keep a two-valued result instead of a third state
#: for a failure that only a stuck holder produces. Callers using it MUST be off
#: the event loop: waiting this long on it would freeze every session.
CLI_SETTINGS_LOCK_ACTION_TIMEOUT_SECS = 30.0


def _read_small(path: Path) -> str:
    """Read a regular file as text without following a final symlink.

    Opened non-blocking and refused unless regular, so a FIFO or device planted
    at a git path cannot hang spawn prep.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"{path} is not a regular file")
    with os.fdopen(fd, encoding="utf-8", errors="surrogateescape") as handle:
        text = bounded_read(handle, _READ_LIMIT + 1)
    if len(text) > _READ_LIMIT:
        # A partial read would misjudge the trailing newline; leave it alone.
        raise OSError(f"{path} is larger than {_READ_LIMIT} characters")
    return text


def _git_common_dir(work_dir: Path) -> Path | None:
    """Return the git common dir when *work_dir* is a work-tree top, else None.

    Only ``work_dir/.git`` is consulted: a session pointed at the user's repo
    has it there, while a Crew run dir or a subfolder does not, so nothing is
    written into a repository further up. Resolved from the files git itself
    reads, without running git: a ``.git`` directory, or a ``.git`` file (linked
    worktree, submodule) naming the git dir, whose optional ``commondir`` names
    the shared dir. ``info/exclude`` lives in the common dir, which is the one
    git honors for every linked worktree.
    """
    dot_git = work_dir / ".git"
    if dot_git.is_dir():
        git_dir = dot_git
    elif dot_git.is_file():
        text = _read_small(dot_git).strip()
        if not text.startswith("gitdir:"):
            return None
        git_dir = Path(text[len("gitdir:") :].strip())
        if not git_dir.is_absolute():
            git_dir = work_dir / git_dir
    else:
        return None
    try:
        named = _read_small(git_dir / "commondir").strip()
    except FileNotFoundError:
        return git_dir
    common = Path(named)
    return common if common.is_absolute() else git_dir / common


def _exclude_from_git(work_dir: Path, lines: tuple[str, ...] = _EXCLUDE_LINES) -> None:
    """Add *lines* (by default the lock's) to the work tree's ``info/exclude``.

    Appends only the lines that are missing and never rewrites the user's own
    lines. Does nothing unless *work_dir* is a git work-tree top.
    """
    common = _git_common_dir(work_dir)
    # The work dir is agent-writable, so a planted ``.git`` file can name any
    # directory. Only write where a real git dir already keeps its ``info/``
    # (``git init`` creates it): never create directories on that path, and
    # never write through a linked ``info`` (a Windows junction is not a symlink
    # to ``pathlib``, so the platform predicate is the one that sees it).
    if (
        common is None
        or not (common / "HEAD").is_file()
        or not (common / "objects").is_dir()
        or not (common / "info").is_dir()
        or platform_compat.is_link_or_junction(common / "info")
    ):
        return
    info = common / "info"
    exclude = info / "exclude"
    try:
        existing = _read_small(exclude)
    except FileNotFoundError:
        existing = ""
    present = {line.strip() for line in existing.splitlines()}
    missing = [line for line in lines if line not in present]
    if not missing:
        return
    lead = "\n" if existing and not existing.endswith("\n") else ""
    header = [] if _EXCLUDE_COMMENT in present else [_EXCLUDE_COMMENT]
    text = lead + "\n".join([*header, *missing]) + "\n"
    # Both opens keep append positioning in the kernel: POSIX uses ``O_APPEND``
    # and Windows uses append-only access, so a line another writer appends
    # between this process's open and write is never overwritten. Neither open
    # follows a link at the name. A hardlink is a second name for the same file,
    # which no open flag refuses, so a file with another name is left alone
    # rather than carrying the lines to it.
    if platform_compat.IS_POSIX:
        fd = platform_compat.open_create_or_existing(
            exclude,
            os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
            0o644,
        )
    else:
        fd = platform_compat.win_open_no_reparse(
            exclude, directory=False, links_only=True, append=True
        )
    with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as handle:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            return
        handle.write(text)


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _links_into_kiro_home(settings_dir: Path) -> bool:
    """Whether a ``.kiro`` or ``settings`` link makes *settings_dir* a kiro home's own.

    That folder holds the user's own kiro-cli defaults. Both homes are checked: the
    user's own kiro-cli reads ``~/.kiro`` even when ``KIRO_HOME`` moves this one. A
    work dir with no link, or a link to any other folder, is left alone.
    """
    work_dir = settings_dir.parent.parent
    unlinked = os.path.join(os.path.realpath(work_dir), ".kiro", "settings")
    if os.path.realpath(settings_dir) == unlinked:
        return False
    return any(
        _same_dir(settings_dir.parent, home) or _same_dir(settings_dir, home / "settings")
        for home in (kiro_home(), Path(os.path.expanduser("~")) / ".kiro")
    )


@contextmanager
def workspace_cli_settings_lock(
    work_dir: Path, *, timeout: float = CLI_SETTINGS_LOCK_TIMEOUT_SECS
) -> Iterator[Path]:
    """Yield a workspace ``cli.json`` path while its verified lock is held.

    Refused, before anything is created, when ``.kiro`` or ``.kiro/settings`` is a
    link into the global kiro settings. A ``cli.json`` that was absent when the lock
    was taken and is there when the caller's block ends was written under it, and is
    added to the repository's ``info/exclude`` (:func:`_exclude_from_git`).
    """
    stack = ExitStack()
    try:
        settings_dir = work_dir / ".kiro" / "settings"
        if _links_into_kiro_home(settings_dir):
            raise OSError(_INTO_KIRO_HOME)
        settings_dir.mkdir(parents=True, exist_ok=True)
        lock_path = settings_dir / CLI_SETTINGS_LOCK_NAME
        if platform_compat.is_link_or_junction(lock_path):
            raise OSError("workspace CLI settings lock is a symlink or junction")
        lock_fd = stack.enter_context(platform_compat.open_lock_file(lock_path))
        opened = os.fstat(lock_fd)
        named = pinned_fs.lstat_by_name(lock_path)
        if (
            platform_compat.is_link_or_junction(lock_path)
            or named is None
            or not stat.S_ISREG(opened.st_mode)
            or not stat.S_ISREG(named.st_mode)
            or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)
        ):
            raise OSError("workspace CLI settings lock changed while it was opened")
        stack.enter_context(
            platform_compat.file_lock(
                lock_fd,
                exclusive=True,
                timeout=timeout,
            )
        )
        current = pinned_fs.lstat_by_name(lock_path)
        if (
            platform_compat.is_link_or_junction(lock_path)
            or current is None
            or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino)
        ):
            raise OSError("workspace CLI settings lock changed while it was acquired")
        cli_json = settings_dir / "cli.json"
        absent = not os.path.lexists(cli_json)
        _exclude_quietly(work_dir, _EXCLUDE_LINES)
        yield cli_json
        if absent and os.path.lexists(cli_json):
            _exclude_quietly(work_dir, _CREATED_EXCLUDE_LINES)
    finally:
        stack.close()


def _exclude_quietly(work_dir: Path, lines: tuple[str, ...]) -> None:
    """:func:`_exclude_from_git`, best effort: a failed exclude never blocks the overlay."""
    try:
        _exclude_from_git(work_dir, lines)
    except OSError as exc:
        logger.debug("could not add CLI settings files to git exclude: %s", exc)
