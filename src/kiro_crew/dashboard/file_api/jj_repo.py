"""jj workspaces: finding one, and running jj in it without trusting what it holds.

A jj workspace is repository content the gateway did not write, so every jj call goes
through :func:`_run_jj`. ``/api/project/git`` uses it for the project chip's label.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
from collections.abc import Sequence
from pathlib import PurePath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.files import (
        _GIT_ROOT_WALK_LIMIT,
        _HEAD_READ_LIMIT,
        _JJ_LABEL_ARGS,
        _JJ_LABEL_DEADLINE_S,
        _JJ_LABEL_OUTPUT_CAP,
        _JJ_LABEL_TIMEOUT_S,
        _JJ_LOOKUP_BUSY,
        _JJ_READ_ONLY_ARGS,
        _JJ_SCREEN_CAP,
        _ceiling_dirs,
        _run_git_bounded,
        applied_sandbox_state,
        is_sensitive_canonical_path,
        is_unc_shape,
        platform_compat,
        safe_read_prefix,
        safe_terminal_line,
    )


def _find_jj_root(path: str) -> str | None:
    """The jj workspace root holding *path* (absolute, real), or ``None`` when git is nearer.

    Walks up from *path* and stops at the first directory holding a ``.jj`` directory
    or a ``.git`` entry. ``.jj`` wins when both sit in one directory, as in a colocated
    repository, and ``.git`` alone ends the walk: a git clone inside a jj workspace is
    a git project. The walk is bounded as ``git_repo_touches.find_git_root`` is, by
    ``_GIT_ROOT_WALK_LIMIT`` and ``GIT_CEILING_DIRECTORIES``, and exhausting the
    budget claims no workspace. Path arithmetic and ``stat`` only, and never through a
    ``.jj`` or ``.git`` link: a linked ``.jj`` claims no workspace. Links are probed first
    everywhere here: on Windows, following one to a network share connects to its host with
    the user's credentials.
    """
    ceilings = _ceiling_dirs()
    cur = path
    for _ in range(_GIT_ROOT_WALK_LIMIT):
        if cur != path and cur in ceilings:
            return None
        dot_jj = os.path.join(cur, ".jj")
        if platform_compat.is_link_or_junction(dot_jj):
            return None
        if os.path.isdir(dot_jj):
            return cur
        if os.path.lexists(os.path.join(cur, ".git")):
            return None
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent
    return None


def _jj_reads_repo_config(root: str, repo_dir: str) -> bool:
    """Whether jj, started in *root*, could load a config file the repository holds.

    The files are ``config.toml`` in *repo_dir*, the repository :func:`_jj_repo_dir`
    found, and ``.jj/workspace-config.toml``. jj before v0.37 reads them on every
    command. Later versions import them too, with or without a ``config-id``, copy
    them into the user's config directory and leave the file in place, so any such
    file counts. It is repository content, and a template alias in it plus a repo-set
    ``signing.backends.gpg.program`` makes ``jj log`` run that program.
    """
    return os.path.lexists(os.path.join(repo_dir, "config.toml")) or os.path.lexists(
        os.path.join(root, ".jj", "workspace-config.toml")
    )


def _tree_has_link(*tops: str) -> bool:
    """Whether any of *tops*, or any entry below one, is a link. Unreadable counts as a link.

    A Windows junction counts as a link: it is not a symlink there, and reads as a directory.
    jj writes where a link leads, even for a read-only command: it rebuilds a missing index.
    The walk reads names only. Every entry below *tops*, file or directory, spends one shared
    budget of ``_JJ_SCREEN_CAP``, and past it the screen gives up and counts as a link, so a
    poll waits on at most that many names, at about 15 ms per 50,000.
    """
    seen = 0
    for top in tops:
        if platform_compat.is_link_or_junction(top):
            return True
        stack = [top]
        while stack:
            try:
                with os.scandir(stack.pop()) as entries:
                    for entry in entries:
                        seen += 1
                        if seen > _JJ_SCREEN_CAP or entry.is_symlink() or entry.is_junction():
                            return True
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
            except OSError:
                return True
    return False


def _jj_repo_dir(root: str) -> str | None:
    """The repository directory behind the ``.jj`` of *root*, or ``None`` when none is trusted.

    ``None`` when ``.jj`` or ``.jj/repo`` is a link, or no directory is there. A secondary
    workspace's ``.jj/repo`` is a file naming the shared repository, relative to
    ``.jj``. It is read once, through the sensitive-path gate: a second open would follow a
    link swapped in after the first. jj reads the pointer's raw bytes, so they must be exactly
    what is screened: a NUL, surrounding whitespace, bad UTF-8, a value past
    ``_HEAD_READ_LIMIT``, an unreadable file, a path that crosses a link, or a sensitive
    directory is refused. The repository chose the path, and the link screen lists it, so
    it must name a ``.jj/repo`` as jj writes it, never a tree above one. A network share is
    refused before anything resolves it: resolving one connects to the host it names.
    """
    jj_dir = os.path.join(root, ".jj")
    repo_dir = os.path.join(jj_dir, "repo")
    if platform_compat.is_link_or_junction(jj_dir) or platform_compat.is_link_or_junction(repo_dir):
        return None
    if os.path.isdir(repo_dir):
        return repo_dir
    if not os.path.isfile(repo_dir):
        return None
    raw = safe_read_prefix(repo_dir, _HEAD_READ_LIMIT + 1, canonical_gate=True)
    if not raw or len(raw) > _HEAD_READ_LIMIT:
        return None
    try:
        pointer = raw.decode()
    except UnicodeDecodeError:
        return None
    if "\0" in pointer or pointer != pointer.strip():
        return None
    target = os.path.normpath(os.path.join(jj_dir, pointer))
    if is_unc_shape(target):
        return None
    # Walk the pointer part by part, as jj does, so no link is followed and no ".." folds one away.
    walked = jj_dir
    for part in PurePath(pointer).parts:
        walked = os.path.join(walked, part)
        if platform_compat.is_link_or_junction(walked):
            return None
    if (
        target.split(os.sep)[-2:] != [".jj", "repo"]
        or os.path.realpath(target) != target
        or is_sensitive_canonical_path(target)
        or not os.path.isdir(target)
    ):
        return None
    return target


def _jj_has_link(root: str, repo_dir: str) -> bool:
    """Whether a link sits in the ``.jj`` of *root* or in *repo_dir*, the repository it names."""
    jj_dir = os.path.join(root, ".jj")
    if repo_dir == os.path.join(jj_dir, "repo"):
        return _tree_has_link(jj_dir)
    return _tree_has_link(jj_dir, repo_dir)


def _inside_root(path: str, root: os.stat_result) -> bool:
    """Whether real *path* is the directory *root* is the ``stat`` of, or below it.

    Judged by file identity, not spelling: on a case-insensitive file system, the macOS
    default, ``/Repo/bin`` and ``/repo/bin`` are one directory, and ``realpath`` keeps the
    spelling it was given.
    """
    cur = path
    while True:
        with contextlib.suppress(OSError):
            if os.path.samestat(os.stat(cur), root):
                return True
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent


def _jj_executable(root: str) -> str | None:
    """The first ``jj`` on an absolute ``PATH`` entry outside the repository.

    A relative or empty entry resolves against the repository's own directory,
    and an entry inside it is repository content, so a ``jj`` planted there would
    run with the gateway's reach. jj lives in ``~/.cargo/bin`` or a package
    manager prefix, never a fixed system directory, so ``PATH`` is the lookup.
    Each entry is probed here because ``shutil.which`` on Windows searches the
    working directory first, even when given *path*. Only ``jj.exe`` counts there:
    a ``.cmd`` or ``.bat`` runs under ``cmd.exe``, which searches the repository first.
    A ``jj`` that is a link is judged, and run, by the file it resolves to.
    """
    try:
        root_stat = os.stat(root)
    except OSError:
        return None
    name = "jj.exe" if os.name == "nt" else "jj"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        candidate = os.path.realpath(os.path.join(entry, name))
        if _inside_root(os.path.realpath(entry), root_stat) or _inside_root(candidate, root_stat):
            continue
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _run_jj(
    root: str, args: Sequence[str], *, timeout: float, cap: int
) -> tuple[int, str, bool] | None:
    """Run ``jj <args>`` read-only in the workspace at *root*. Worker thread only.

    Returns ``None``, and jj never starts, when:

    - a strict spawn here would not be confined (``applied_sandbox_state``): with no
      sandbox backend the launcher runs a command bare when the operator allows that,
      the Windows default. Asked first, so such a host reads nothing behind ``.jj``;
    - no ``jj`` sits outside the repository (:func:`_jj_executable`). Asked before the
      link screen, so a host without jj never waits on it;
    - no repository behind ``.jj`` is trusted (:func:`_jj_repo_dir`);
    - a link sits in ``.jj`` or in the repository it names (:func:`_jj_has_link`);
    - the repository carries a config jj would load (:func:`_jj_reads_repo_config`).

    Otherwise returns what ``_run_git_bounded`` does, ``(returncode, stdout, truncated)``;
    a timeout, an overflow of *cap* bytes and a launcher refusal are a nonzero returncode.
    jj runs confined, with the scrubbed environment, an empty stdin,
    ``_JJ_READ_ONLY_ARGS`` before *args*, and *root* as its working directory. *args* must
    name a subcommand that only reads: the flags keep jj from snapshotting the working copy
    and merging operations, not from running ``jj new``.
    """
    if applied_sandbox_state("strict")["state"] != "enforced":
        return None
    jj = _jj_executable(root)
    if jj is None:
        return None
    repo_dir = _jj_repo_dir(root)
    if repo_dir is None or _jj_has_link(root, repo_dir) or _jj_reads_repo_config(root, repo_dir):
        return None
    return _run_git_bounded(
        [jj, *_JJ_READ_ONLY_ARGS, *args],
        cwd=root,
        env=dict(os.environ),
        timeout=timeout,
        cap=cap,
        stdin=b"",
    )


def _jj_label(root: str) -> str | None:
    """The jj change ID and nearest bookmark of the workspace at *root*, e.g. ``kmxnxoxp main``.

    ``None`` when jj did not run or failed (:func:`_run_jj`) or printed nothing.
    Bookmark names are repository content: terminal escapes are dropped, jj's lines
    are joined with spaces. ``api_project_git`` redacts the label before it leaves the
    gateway: redaction runs at the registered output boundary.
    """
    ran = _run_jj(root, _JJ_LABEL_ARGS, timeout=_JJ_LABEL_TIMEOUT_S, cap=_JJ_LABEL_OUTPUT_CAP)
    if ran is None or ran[0] != 0:
        return None
    label = " ".join(
        word for line in ran[1].splitlines() for word in safe_terminal_line(line).split()
    )
    return label or None


def _with_jj_label(base: str, info: dict) -> dict:
    """*info*, the git answer for *base*, plus ``jjLabel`` when *base* sits in a jj workspace.

    The label is added to the git answer rather than replacing it: ``repo`` keeps
    meaning a git repository, so a workspace with no ``.git`` still answers
    ``{"repo": False}`` and the worktree and Git tab surfaces read what they did before.
    *info* comes back as it was when the nearest repository marker is git's, or jj
    gave no label.
    """
    root = _find_jj_root(base)
    if root is None:
        return info
    label = _jj_label(root)
    return info if label is None else {**info, "jjLabel": label}


async def _with_jj_label_by_deadline(base: str, info: dict) -> dict:
    """:func:`_with_jj_label` on its own thread, or *info* when it is late or still busy.

    Every filesystem call of the lookup and jj itself run on that thread: a stat on a hung
    mount blocks in the kernel, before jj's timeout starts, and no thread stuck there can be
    cancelled. The walk to the nearest ``.jj`` or ``.git`` comes first, on the directories
    git's lookup just read, and a project with git nearer settles with git's result at once.
    A jj workspace's lookups run one at a time, so at most one thread is ever stuck. A poll
    that finds one running waits for it on its own thread, within the same deadline, and
    gives up with git's result, so each waiting thread ends by then. A daemon thread,
    because interpreter exit waits for an executor's workers.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[dict] = loop.create_future()

    def settle(answer: dict) -> None:
        if not done.done():
            done.set_result(answer)

    def lookup() -> None:
        answer = info
        try:
            if _find_jj_root(base) is not None and _JJ_LOOKUP_BUSY.acquire(
                timeout=_JJ_LABEL_DEADLINE_S
            ):
                try:
                    answer = _with_jj_label(base, info)
                finally:
                    _JJ_LOOKUP_BUSY.release()
        finally:
            with contextlib.suppress(RuntimeError):  # the loop closed while jj ran
                loop.call_soon_threadsafe(settle, answer)

    try:
        threading.Thread(target=lookup, name="jj-label", daemon=True).start()
    except RuntimeError:  # no thread to be had
        return info
    try:
        return await asyncio.wait_for(done, _JJ_LABEL_DEADLINE_S)
    except asyncio.TimeoutError:
        return info
