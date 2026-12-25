"""Git coordination for TaskRunner — per-step commits, worktree isolation, revert."""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import logging
import os
import re
import stat
import uuid
import weakref
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

try:  # Windows-only module; absent on POSIX.
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

from kiro_crew import git_coord_output, platform_compat
from kiro_crew.git_worktree_scope import git_path_output
from kiro_crew.sandbox import (
    create_subprocess_limited,
    sandboxed_spawn_argv,
    sandboxed_spawn_argv_async,
)
from kiro_crew.task_models import TaskStatus

if TYPE_CHECKING:
    from kiro_crew.taskrunner import Project, Task

logger = logging.getLogger(__name__)


def _safe_task_name(task_id: str) -> str:
    """``task_id`` as one ref- and path-safe component; a rewritten id gets a hash so two never share one."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", task_id).replace("..", "-").strip(".")
    if safe.endswith(".lock"):
        safe = safe[: -len(".lock")] + "-lock"
    # Git for Windows refuses a $GIT_DIR past PATH_MAX - 40 (220) characters, and a linked
    # worktree's is ``<repo>/.git/worktrees/<name>``, so there any name stays within 41 characters.
    # shortcut: 41 fits a repo path up to about 160 characters; derive the cap from the repo path
    # if deeper repos need worktrees on Windows.
    if safe == task_id and not (platform_compat.IS_WINDOWS and len(safe) > 41):
        return safe
    # shortcut: the 200-character cap keeps prefix, hash and git's ``.lock`` under NAME_MAX (255 bytes).
    cap = 32 if platform_compat.IS_WINDOWS else 200
    return f"{(safe[:cap] or 'run')}-{hashlib.sha256(task_id.encode()).hexdigest()[:8]}"


def _branch_name(task_id: str) -> str:
    """The run's branch; a task id from a spec name (``My Spec``) is made a valid ref."""
    return f"kirocrew/task/{_safe_task_name(task_id)}"


def _worktree_dir(repo_root: str, task_id: str) -> str:
    """The run's worktree directory, named from the same safe component as its branch."""
    return str(Path(repo_root).parent / ".kirocrew-work" / _safe_task_name(task_id))


async def init_workspace(run: Project) -> None:
    """Set up git isolation for a run when the workspace is a git repo.

    The task runner is a general coding tool, so it must NOT assume the target
    is (or should become) a git repo:

    - **Git repo** (including a nested subdirectory of one — ``--show-toplevel``
      resolves the root): create an isolated worktree on a task branch and run
      there, leaving the user's working tree untouched.
    - **Non-git folder**: run in place. We do NOT ``git init`` — imposing version
      control on a folder the user didn't set up as a repo is surprising. Git
      isolation (per-step commit / revert / diff-review) is simply disabled for
      the run via ``git_enabled = False``.
    """
    orig_dir = run.work_dir
    branch = _branch_name(run.task_id)
    # Git stays disabled until this run's own worktree exists. Both callers
    # treat an exception from here as "continue without git coordination", so
    # a failure anywhere below must leave the run unable to run git in the
    # user's checkout -- the default ``git_enabled = True`` would otherwise
    # survive the failure with ``work_dir`` still naming that checkout.
    run.git_enabled = False

    if not await _is_git_repo(orig_dir):
        # General coding task on a non-git folder — run directly in it, no git.
        return

    base = (await _git(orig_dir, "rev-parse", "--abbrev-ref", "HEAD")).strip()
    if base == "HEAD":  # detached: the word "HEAD" would compare the worktree with itself
        base = (await _git(orig_dir, "rev-parse", "HEAD")).strip()
    run.base_branch = base
    repo_root = git_path_output(await _git(orig_dir, "rev-parse", "--show-toplevel"))
    wt_dir = _worktree_dir(repo_root, run.task_id)
    if await _branch_exists(repo_root, branch):
        # This run's own branch already exists: an earlier start created the
        # worktree and stopped before the run recorded it. A plain re-add with
        # ``-b`` would fail on the existing branch, so recover through the same
        # ownership checks a retry uses. The fields are tentative until recovery
        # succeeds: on a refusal, an error or a cancellation they are cleared
        # again, so ``finalize()`` -- which removes ``run.worktree_path`` with
        # ``--force`` -- cannot act on a directory recovery did not claim.
        run.repo_root = repo_root
        run.branch_name = branch
        run.worktree_path = wt_dir
        recovered = False
        try:
            recovered = await reinit_workspace_for_retry(run)
        finally:
            if not recovered:
                run.repo_root = run.branch_name = run.worktree_path = ""
                run.git_enabled = False
        if recovered:
            return
        raise RuntimeError(f"could not recover this run's leftover worktree at {wt_dir}")
    await _git_effect(orig_dir, "worktree", "add", wt_dir, "-b", branch)
    run.work_dir = wt_dir
    run.worktree_path = wt_dir
    run.repo_root = repo_root
    run.branch_name = branch
    run.git_enabled = True


async def _branch_exists(repo_root: str, branch: str) -> bool:
    """True when ``refs/heads/<branch>`` resolves in ``repo_root``."""
    try:
        await _git_effect(repo_root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    except (RuntimeError, OSError):
        return False
    return True


def _git_runs_in_own_worktree(run: Project) -> bool:
    """True when a step may run git in ``run.work_dir``.

    Git must be enabled AND ``work_dir`` must be the run's own worktree:
    ``init_workspace`` and ``reinit_workspace_for_retry`` set ``work_dir`` and
    ``worktree_path`` to the same path together, so any other state means the
    directory may be the user's own checkout, where ``git add -A`` would commit
    their uncommitted work and ``reset --hard`` would discard it. A pure string
    comparison, so it costs no filesystem call on the event loop.
    """
    if not run.git_enabled:
        return False
    if run.worktree_path and os.path.normpath(run.work_dir) == os.path.normpath(run.worktree_path):
        return True
    logger.warning(
        "refusing to run git for run %s in %s: it is not the run's own worktree",
        run.task_id,
        run.work_dir,
    )
    return False


#: One lock per run's worktree, held for a whole ``commit_step``. Steps of one level run
#: together in the run's worktree and share its index: a step whose ``git add`` met the
#: index lock of another step's commit would be marked, and that commit, which never
#: staged the step's files, would then clear the mark. Weak, so an entry goes once no
#: commit holds or waits on its lock.
_COMMIT_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def _commit_lock(run: Project) -> asyncio.Lock:
    """The lock the commits of *run* take in turn (:data:`_COMMIT_LOCKS`)."""
    lock = _COMMIT_LOCKS.get(run.worktree_path)
    if lock is None:
        lock = _COMMIT_LOCKS[run.worktree_path] = asyncio.Lock()
    return lock


async def commit_step(run: Project, step: Task) -> str:
    """Stage all changes and commit. Returns sha or empty string.

    No-op (returns "") when the run has no git workspace, or when ``work_dir``
    is not the run's own worktree (see :func:`_git_runs_in_own_worktree`).
    A commit that raises sets ``step.uncommitted_work`` while the worktree
    holds changes. ``git add -A`` stages all that git does not ignore, so a
    successful add clears every mark; a recoverable per-file add error that
    leaves an unindexable file behind keeps every existing mark and marks the
    current step instead.
    One commit of a run runs at a time (:data:`_COMMIT_LOCKS`).
    """
    if not _git_runs_in_own_worktree(run):
        return ""
    async with _commit_lock(run):
        return await _commit_in_turn(run, step)


class _GitCommandError(RuntimeError):
    """A git command that exited non-zero, keeping its status and stderr."""

    def __init__(self, message: str, *, returncode: int, stderr: str, command: str) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr
        self.command = command


#: Stderr fragments git prints for ``git add --ignore-errors`` failures on
#: individual files (reserved, trailing-dot, or invalid names on NTFS). Any
#: other add failure is fatal and must not commit an older staged index.
_RECOVERABLE_ADD_ERROR_SIGNS = (
    "short read while indexing",
    "unable to index",
    "invalid path",
    "unable to add",
)

#: Stderr fragments of a fatal add/index write that must never be treated as
#: a recoverable per-file failure, even if another sign appears in the text.
_FATAL_ADD_ERROR_SIGNS = (
    "unable to write new index file",
    "index.lock",
)

#: Caps on one ``git ls-files`` argv, so listing a whole directory's worth of
#: old entries stays below the Windows command-line limit.
_LS_FILES_CHUNK_ITEMS = 100
_LS_FILES_CHUNK_BYTES = 24_000

#: Streaming read shape for ``git ls-files -z``. The listing is parsed record by
#: record instead of going through ``_git``'s bounded output buffer, so a
#: repository with more than ``git_coord_output.MAX_KEPT_BYTES`` of tracked
#: paths still completes. The wall-clock bound matches the worktree git calls.
_LS_FILES_STREAM_CHUNK_BYTES = 64 * 1024
_LS_FILES_STDERR_BYTES = 64 * 1024
_LS_FILES_TIMEOUT_SECS = 120.0


def _is_recoverable_add_error(exc: Exception) -> bool:
    """True when *exc* is git's per-file add failure, not a fatal add abort.

    ``git add --ignore-errors`` keeps going past an unindexable file and still
    exits 1, while a fatal failure (a held ``index.lock``, a failed mandatory
    clean filter) exits non-zero without writing the new index. Only the former
    may commit the changes already staged.
    """
    if isinstance(exc, _GitCommandError):
        if exc.returncode != 1:
            return False
        text = exc.stderr
    else:
        text = str(exc)
    if any(line.lstrip().lower().startswith("fatal:") for line in text.splitlines()):
        return False
    lowered = text.lower()
    if any(sign in lowered for sign in _FATAL_ADD_ERROR_SIGNS):
        return False
    return any(sign in lowered for sign in _RECOVERABLE_ADD_ERROR_SIGNS)


_DirListing = tuple[set[str], dict[str, list[str]], set[str]]
_T = TypeVar("_T")


def _scan_dir_entries(names: list[str], real_dirs: set[str]) -> _DirListing:
    folded: dict[str, list[str]] = {}
    for name in names:
        folded.setdefault(name.casefold(), []).append(name)
    return set(names), folded, real_dirs


def _scan_dir_fd(fd: int) -> _DirListing | None:
    """List one open directory fd without following any entry symlink."""
    try:
        names = os.listdir(fd)
        real_dirs: set[str] = set()
        for name in names:
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode) and not _is_link(st):
                real_dirs.add(name)
    except OSError:
        return None
    return _scan_dir_entries(names, real_dirs)


def _scan_dir_path(directory: str) -> _DirListing | None:
    """List *directory* only when it is a real directory, not a link/reparse point."""
    pinned: int | None = None
    try:
        st = os.lstat(directory)
        if _is_link(st) or not stat.S_ISDIR(st.st_mode):
            return None
        if os.name == "nt":
            # Hold a no-reparse handle for the whole listing: Windows refuses a
            # directory symlink or junction here, and the directory cannot be
            # swapped for a link while os.scandir resolves it by path.
            from kiro_crew.platform_compat_links import pin_directory

            pinned = pin_directory(directory, links_only=True)
        with os.scandir(directory) as entries:
            names: list[str] = []
            real_dirs: set[str] = set()
            for entry in entries:
                names.append(entry.name)
                try:
                    # Fresh lstat: DirEntry.stat(follow_symlinks=False) on Windows
                    # can carry the followed attributes of a directory reparse
                    # point, which would let the walk descend into its target.
                    entry_st = os.lstat(os.path.join(directory, entry.name))
                except OSError:
                    continue
                if stat.S_ISDIR(entry_st.st_mode) and not _is_link(entry_st):
                    real_dirs.add(entry.name)
    except OSError:
        return None
    finally:
        if pinned is not None:
            os.close(pinned)
    return _scan_dir_entries(names, real_dirs)


def _resolve_case_only_renames(
    tracked: list[str],
    tracked_set: set[str],
    folded_tracked: dict[str, list[str]],
    scan: Callable[[tuple[str, ...]], _DirListing | None],
) -> list[tuple[str, str]]:
    renames: list[tuple[str, str]] = []
    for path in tracked:
        if len(folded_tracked[path.casefold()]) > 1:
            continue
        parts = path.split("/")
        actual_parts: list[str] = []
        rel: tuple[str, ...] = ()
        renamed = False
        for index, part in enumerate(parts):
            scanned = scan(rel)
            if scanned is None:
                renamed = False
                break
            names, folded, real_dirs = scanned
            if part in names:
                chosen = part
            else:
                matches = folded.get(part.casefold(), [])
                if len(matches) != 1:
                    renamed = False
                    break
                chosen = matches[0]
                renamed = True
            actual_parts.append(chosen)
            if index < len(parts) - 1:
                if chosen not in real_dirs:
                    renamed = False
                    break
                rel = (*rel, chosen)
        if renamed:
            new = "/".join(actual_parts)
            if new not in tracked_set:
                renames.append((path, new))
    return renames


def _same_disk_entry(old_path: str, new_path: str) -> bool:
    """True when both spellings resolve to one on-disk entry, never through a link.

    On a case-insensitive filesystem the old spelling resolves to the same entry
    as the new one. On a case-sensitive filesystem the old spelling is gone (or
    is a different file), so a deleted tracked path must not be paired with an
    unrelated case variant on disk. A tracked symlink leaf is accepted when
    both spellings are the same link itself (no-follow stat identity), so a
    case-only rename of a tracked symlink is not silently dropped. Directory
    components are never followed through a symlink or reparse point.
    """
    try:
        old_st = os.lstat(old_path)
        new_st = os.lstat(new_path)
    except OSError:
        return False
    if _is_link(old_st) and _is_link(new_st):
        # Both spellings name the same link itself: the rename is a case-only
        # change of the link's own name, not a descent through it. Compare the
        # no-follow stat identities so a case-insensitive filesystem's two
        # spellings of one link match, while two distinct links (different
        # targets) do not.
        return os.path.samestat(old_st, new_st)
    if _is_link(old_st) or _is_link(new_st):
        return False
    try:
        return os.path.samefile(old_path, new_path)
    except OSError:
        return False


def _disk_case_only_renames(work_dir: str, tracked: list[str]) -> list[tuple[str, str]]:
    """Tracked paths whose exact spelling is gone but a case variant is on disk.

    Only a rename whose old and new spellings resolve to the same on-disk entry
    is returned. Directory components are never followed through a symlink or
    reparse point, and a path whose casefold collides with another tracked path
    is skipped.
    """
    tracked_set = set(tracked)
    folded_tracked: dict[str, list[str]] = {}
    for path in tracked:
        folded_tracked.setdefault(path.casefold(), []).append(path)

    cache: dict[tuple[str, ...], _DirListing | None] = {}

    def verified(renames: list[tuple[str, str]]) -> list[tuple[str, str]]:
        return [
            (old, new)
            for old, new in renames
            if _same_disk_entry(os.path.join(work_dir, old), os.path.join(work_dir, new))
        ]

    if os.name == "nt":

        def scan_path(parts: tuple[str, ...]) -> _DirListing | None:
            if parts not in cache:
                directory = os.path.join(work_dir, *parts) if parts else work_dir
                cache[parts] = _scan_dir_path(directory)
            return cache[parts]

        return verified(_resolve_case_only_renames(tracked, tracked_set, folded_tracked, scan_path))

    root_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        root_fd = os.open(work_dir, root_flags)
    except OSError:
        return []
    try:

        def scan_fd(parts: tuple[str, ...]) -> _DirListing | None:
            if parts not in cache:
                fd = os.dup(root_fd)
                try:
                    for component in parts:
                        child = os.open(component, root_flags, dir_fd=fd)
                        os.close(fd)
                        fd = child
                    cache[parts] = _scan_dir_fd(fd)
                except OSError:
                    cache[parts] = None
                finally:
                    os.close(fd)
            return cache[parts]

        return verified(_resolve_case_only_renames(tracked, tracked_set, folded_tracked, scan_fd))
    finally:
        os.close(root_fd)


def _chunks(items: list[_T], cost: Callable[[_T], int]) -> list[list[_T]]:
    chunks: list[list[_T]] = []
    chunk: list[_T] = []
    chars = 0
    for item in items:
        item_cost = cost(item)
        if chunk and (
            len(chunk) >= _LS_FILES_CHUNK_ITEMS or chars + item_cost > _LS_FILES_CHUNK_BYTES
        ):
            chunks.append(chunk)
            chunk = []
            chars = 0
        chunk.append(item)
        chars += item_cost
    if chunk:
        chunks.append(chunk)
    return chunks


async def _core_ignorecase(work_dir: str) -> bool:
    """True when git's effective ``core.ignorecase`` for *work_dir* is true.

    An unset key makes ``git config --get`` exit 1, which answers False: a
    case-sensitive repository never has a case-only rename to fix up, and
    pairing a deleted tracked path with an unrelated case variant would stage
    the wrong file.
    """
    try:
        value = await _git(work_dir, "config", "--bool", "--get", "core.ignorecase")
    except RuntimeError:
        return False
    return value.strip().lower() == "true"


async def _stage0_entries(work_dir: str, paths: list[str]) -> dict[str, tuple[str, str]]:
    """The stage-0 ``(mode, blob)`` of the tracked *paths*, omitting unmerged ones."""
    stage0: dict[str, tuple[str, str]] = {}
    unmerged: set[str] = set()
    for chunk in _chunks(paths, lambda path: len(path) + 1):
        listed = await _git(
            work_dir,
            "--literal-pathspecs",
            "ls-files",
            "--stage",
            "-z",
            "--",
            *chunk,
            errors="surrogateescape",
        )
        for record in listed.split("\0"):
            if not record:
                continue
            header, sep, path = record.partition("\t")
            fields = header.split(" ")
            if not sep or len(fields) != 3:
                continue
            mode, sha, stage = fields
            if stage == "0" and path not in unmerged:
                stage0[path] = (mode, sha)
            else:
                unmerged.add(path)
                stage0.pop(path, None)
    return stage0


async def _stream_ls_files_z(work_dir: str) -> list[str]:
    """Tracked paths from ``git --literal-pathspecs ls-files -z``, streamed.

    ``_git`` keeps stdout only up to ``git_coord_output.MAX_KEPT_BYTES`` and
    raises rather than return part of a value. A repository whose tracked-path
    listing exceeds that would otherwise block every step commit, even with no
    rename to fix. Here each NUL-delimited record is decoded as its chunk arrives
    (a path split across reads stays buffered until its NUL), while the spawned
    process keeps ``_git``'s sandbox, locale and Windows long-path settings and is
    killed and reaped on timeout, error or cancellation.
    """
    from kiro_crew.dashboard.handlers import worktree as wt

    args = ("--literal-pathspecs", "ls-files", "-z")
    command = " ".join(("git", *args))
    long_paths = ("-c", "core.longpaths=true") if platform_compat.IS_WINDOWS else ()
    locale_env = wt._c_locale_env()
    argv, proc_env, cleanup = await sandboxed_spawn_argv_async(
        ["git", *long_paths, *args],
        env=locale_env,
        _prepare=sandboxed_spawn_argv,
    )
    proc_env = {
        **proc_env,
        "LC_ALL": locale_env["LC_ALL"],
        "LANGUAGE": locale_env["LANGUAGE"],
    }
    paths: list[str] = []
    seen: set[str] = set()
    stderr = bytearray()
    try:
        proc = await create_subprocess_limited(
            *argv,
            cwd=work_dir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=proc_env,
        )
        try:
            async with asyncio.timeout(_LS_FILES_TIMEOUT_SECS):
                assert proc.stdout is not None and proc.stderr is not None
                stderr_task = asyncio.create_task(_drain_ls_files_stderr(proc.stderr, stderr))
                try:
                    pending = b""
                    while chunk := await proc.stdout.read(_LS_FILES_STREAM_CHUNK_BYTES):
                        records = (pending + chunk).split(b"\0")
                        pending = records.pop()
                        for record in records:
                            if record:
                                _record_ls_files_path(record, paths, seen)
                    if pending:
                        _record_ls_files_path(pending, paths, seen)
                    await proc.wait()
                    await stderr_task
                finally:
                    if not stderr_task.done():
                        stderr_task.cancel()
                    await asyncio.gather(stderr_task, return_exceptions=True)
        except BaseException as exc:
            await platform_compat.kill_and_reap(proc)
            if isinstance(exc, TimeoutError):
                raise RuntimeError(
                    f"{command} in {work_dir} timed out after {_LS_FILES_TIMEOUT_SECS:g}s"
                ) from None
            raise
        if proc.returncode != 0:
            said = bytes(stderr).decode(errors="replace")
            raise _GitCommandError(
                f"{command} failed: {said}",
                returncode=proc.returncode if proc.returncode is not None else 1,
                stderr=said,
                command=command,
            )
        return paths
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)


def _record_ls_files_path(record: bytes, paths: list[str], seen: set[str]) -> None:
    path = record.decode("utf-8", "surrogateescape")
    if path not in seen:
        seen.add(path)
        paths.append(path)


async def _drain_ls_files_stderr(stream: asyncio.StreamReader, stderr: bytearray) -> None:
    while chunk := await stream.read(_LS_FILES_STREAM_CHUNK_BYTES):
        room = _LS_FILES_STDERR_BYTES - len(stderr)
        if room > 0:
            stderr.extend(chunk[:room])


async def _replace_case_only_renames(run: Project) -> None:
    """Move tracked index entries to the case variants actually on disk.

    Only a repository whose effective ``core.ignorecase`` is true can record a
    case-only rename; on a case-sensitive repository a casefold match is a
    deleted path beside an unrelated file. Each old entry keeps its mode and
    blob (a tracked ignored file stays tracked) and is replaced atomically by
    one ``git update-index --index-info`` write, so a failure leaves the old
    index intact. Paths are literal (``--literal-pathspecs``).
    """
    if not await _core_ignorecase(run.work_dir):
        return
    tracked = await _stream_ls_files_z(run.work_dir)
    renames = await asyncio.to_thread(_disk_case_only_renames, run.work_dir, tracked)
    stage0 = await _stage0_entries(run.work_dir, [old for old, _new in renames])
    payload = bytearray()
    for old, new in renames:
        mode_sha = stage0.get(old)
        if mode_sha is None:
            continue
        mode, sha = mode_sha
        # A SHA-256 repository spells object IDs with 64 hex digits; git's index
        # format is object-format-agnostic, so the zero ID here must match the
        # width of the entry's own blob SHA or the whole transaction is refused.
        zero_sha = "0" * len(sha)
        payload += f"0 {zero_sha}\t".encode("ascii")
        payload += old.encode("utf-8", "surrogateescape") + b"\0"
        payload += f"{mode} {sha}\t".encode("ascii")
        payload += new.encode("utf-8", "surrogateescape") + b"\0"
    if not payload:
        return
    await _git_effect(
        run.work_dir,
        "--literal-pathspecs",
        "update-index",
        "-z",
        "--index-info",
        stdin_data=bytes(payload),
    )


async def _commit_in_turn(run: Project, step: Task) -> str:
    """Stage, commit and settle the marks, with the run's commit lock held."""
    step.commit_sha = ""
    add_error: RuntimeError | None = None
    try:
        await _replace_case_only_renames(run)
        try:
            # Keep the repository's own core.ignorecase: a forced false sees a
            # case-only rename's old tracked path still present on NTFS/APFS and
            # stages both spellings (and stages ignored case variants). --ignore-errors
            # lets one unindexable name (a reserved or trailing-dot name on NTFS)
            # cost only that file, not every later step of the run.
            await _git_effect(run.work_dir, "add", "-A", "--ignore-errors")
        except RuntimeError as exc:
            if not _is_recoverable_add_error(exc):
                raise
            add_error = exc
        head_tree = (await _git(run.work_dir, "rev-parse", "HEAD^{tree}")).strip()
        idx_tree = (await _git(run.work_dir, "write-tree")).strip()
        if head_tree != idx_tree:
            await _git_effect(run.work_dir, "commit", "-m", f"step {step.index}: {step.title}")
            if add_error is not None:
                logger.warning(
                    "git add -A in %s failed but staged changes were committed; "
                    "the unindexable file stays in the worktree: %s",
                    run.work_dir,
                    add_error,
                )
        elif add_error is not None:
            raise add_error
    except Exception:
        step.uncommitted_work = await _worktree_has_changes(run)
        raise
    if add_error is None or not await _worktree_has_changes(run):
        for task in run.tasks:
            task.uncommitted_work = False
    else:
        # The partial commit left the unindexable file behind: keep every earlier
        # step's mark and add this step's, so a later partial commit cannot clear
        # a passed step's protection from keeps_worktree.
        step.uncommitted_work = True
    if head_tree == idx_tree:
        return ""
    sha = (await _git(run.work_dir, "rev-parse", "HEAD")).strip()
    run.commit_hashes.append(sha)
    step.commit_sha = sha
    return sha


# Bounded retry budget for a ``reset --hard`` that a Windows sharing violation
# aborts. On Windows an open handle on a tracked file the reset must rewrite
# (an AV scanner, an editor, a still-running prior step) makes ``git`` fail to
# unlink that file, so the reset aborts with exit 128 while nothing is actually
# wrong -- the hold is transient. POSIX unlinks an open file, so there is no
# such window there and a reset failure is a genuine fault that must surface at
# once rather than after a second of sleeping. Shape and numbers mirror
# ``atomic_write.replace_with_retry`` (~0.45s worst-case added latency on a
# doomed revert); they are a heuristic, not a measured hold-time distribution.
_REVERT_MAX_ATTEMPTS = 10
_REVERT_BACKOFF_SECONDS = 0.05

# Signatures git prints to stderr when a held handle blocks the unlink the
# reset needs (``_git`` folds stderr into the RuntimeError it raises, so the
# message text is all we have to key off). The reporter's 3/3 probe hit
# "unable to unlink old ... Invalid argument" / "Could not reset index file";
# a mid-rewrite hold on NTFS also surfaces as a WinError 32 sharing violation
# ("being used by another process" / "Permission denied" / "Device or resource
# busy"). Matched case-insensitively against the whole message.
_SHARING_VIOLATION_SIGNS = (
    "unable to unlink",
    "could not reset index file",
    "being used by another process",
    "sharing violation",
    "permission denied",
    "device or resource busy",
)


def _is_sharing_violation(exc: Exception) -> bool:
    """True when *exc* looks like a Windows held-handle unlink failure.

    Windows-only on purpose: on POSIX a ``reset --hard`` can unlink a file held
    open, so a failure there is a real fault (bad path, corrupt index) that must
    not be retried into a false success.
    """
    if not platform_compat.IS_WINDOWS:
        return False
    text = str(exc).casefold()
    return any(sign in text for sign in _SHARING_VIOLATION_SIGNS)


async def revert_step(run: Project, step: Task | None = None) -> None:
    """Revert the last commit (failed step). No-op if git-disabled or nothing to revert.

    *step* names the failed step, whose own commit (``Task.commit_sha``) is the one to
    take back. Steps of one parallel group share the worktree, so a sibling may have
    committed on top of it meanwhile; then only that commit is undone, with
    ``git revert``, and every later commit stays. A step commit that is off the
    ledger is left alone. With a step commit, the ledger check, the ``HEAD`` check
    and the reset or revert run under the run's commit lock, so no sibling commit
    lands between the check and the reset.

    The ledger entry goes ONLY after the reset actually succeeds, so the
    recorded history never diverges from the worktree. A reset blocked by a
    transient Windows sharing violation (a held handle on a tracked file the
    reset must rewrite) is retried a bounded number of times; a reset that still
    fails -- or fails for any other reason -- is surfaced at WARNING, not
    swallowed at debug, so an operator at default log levels can tell "reverted"
    from "revert refused" instead of silently proceeding on an un-reverted tree.
    """
    if not run.commit_hashes or not _git_runs_in_own_worktree(run):
        return
    sha = step.commit_sha if step is not None else ""
    if not sha:
        await _reset_last_commit(run)
        return
    async with _commit_lock(run):
        if sha not in run.commit_hashes:
            logger.debug(
                "step commit %s is not on the ledger of %s; nothing to take back",
                sha,
                run.work_dir,
            )
            return
        try:
            head = (await _git(run.work_dir, "rev-parse", "HEAD")).strip()
        except Exception:
            logger.warning(
                "git revert failed for %s; leaving commit_hashes unchanged "
                "(worktree may not be reverted)",
                run.work_dir,
                exc_info=True,
            )
            return
        if head == sha:
            await _reset_last_commit(run, sha)
        else:
            await _revert_commit(run, sha)


async def _reset_last_commit(run: Project, sha: str = "") -> None:
    """``reset --hard HEAD~1``, then drop *sha* (or the newest entry) from the ledger."""
    for attempt in range(_REVERT_MAX_ATTEMPTS):
        try:
            await _git_effect(run.work_dir, "reset", "--hard", "HEAD~1", "--")
            if sha:
                run.commit_hashes.remove(sha)
            else:
                run.commit_hashes.pop()
            return
        except Exception as exc:
            if _is_sharing_violation(exc) and attempt < _REVERT_MAX_ATTEMPTS - 1:
                logger.debug(
                    "git revert contended at %s (held handle?); retrying (attempt %d/%d)",
                    run.work_dir,
                    attempt + 1,
                    _REVERT_MAX_ATTEMPTS,
                    exc_info=True,
                )
                await asyncio.sleep(_REVERT_BACKOFF_SECONDS)
                continue
            # Exhausted the retry window, or a failure that is not a transient
            # sharing violation: do NOT pop -- commit_hashes stays consistent
            # with the un-reverted worktree -- and make the failure visible.
            logger.warning(
                "git revert failed for %s; leaving commit_hashes unchanged "
                "(worktree may not be reverted)",
                run.work_dir,
                exc_info=True,
            )
            return


async def _revert_commit(run: Project, sha: str) -> None:
    """Undo step commit *sha*, which is below ``HEAD``, with ``git revert``.

    The caller holds the run's commit lock: the revert commits in the index the
    parallel group's steps share. A revert that fails is aborted and logged, and
    the ledger is left unchanged, as a failed reset leaves it.
    """
    try:
        # A commit that raised after its ``git add -A`` leaves the index staged, and
        # ``git revert`` refuses a staged index; this matches the index to HEAD and
        # keeps worktree edits, which the next commit's ``add -A`` stages again.
        await _git_effect(run.work_dir, "reset", "-q", "--")
    except Exception:
        logger.warning(
            "could not unstage the index of %s before reverting %s; "
            "leaving commit_hashes unchanged",
            run.work_dir,
            sha,
            exc_info=True,
        )
        return
    try:
        # Like any ``git revert``, this commit does not run the pre-commit hook.
        await _git_effect(run.work_dir, "revert", "--no-edit", sha)
    except Exception:
        logger.warning(
            "git revert of %s failed for %s; leaving commit_hashes unchanged",
            sha,
            run.work_dir,
            exc_info=True,
        )
        try:
            await _git_effect(run.work_dir, "revert", "--abort")
        except Exception:
            logger.debug("git revert --abort failed for %s", run.work_dir, exc_info=True)
        return
    run.commit_hashes.remove(sha)


async def _changed_names(run: Project, revision: str) -> set[str]:
    """The paths ``git diff`` lists between ``revision`` and the run's worktree."""
    # surrogateescape: the names are compared, and "replace" would fold two names that
    # differ only in bytes that are not UTF-8 into one.
    out = await _git(
        run.work_dir, "diff", "--name-only", "-z", revision, "--", errors="surrogateescape"
    )
    return {name for name in out.split("\0") if name}


async def _files_changed_base(run: Project) -> str:
    """The revision the Files Changed section is measured from.

    The base branch itself while its tip is part of the run's history. Once the base
    branch holds commits the run lacks, a diff against its tip lists their files as the
    run's changes, so the last commit both histories share is used, but only when the
    base branch still holds the commit the run started from and the shared commit lists
    strictly fewer files than the tip does. After the user amends or rebases that commit
    away, the shared commit lies below it: a diff from there adds the replaced commit's
    files and hides a change the run made to them, so the tip stays.
    """
    base = run.base_branch
    try:
        await _git_effect(run.work_dir, "merge-base", "--is-ancestor", base, "HEAD")
        return base
    except RuntimeError:
        pass  # the base branch holds commits the run lacks, or the two share nothing
    # The run started from the parent of its first step commit, or from HEAD before one.
    start = f"{run.commit_hashes[0]}^" if run.commit_hashes else "HEAD"
    try:
        await _git_effect(run.work_dir, "merge-base", "--is-ancestor", start, base)
        shared = (await _git(run.work_dir, "merge-base", base, "HEAD")).strip()
    except RuntimeError:
        return base
    if shared and await _changed_names(run, shared) < await _changed_names(run, base):
        return shared
    return base


# The most files the Files Changed section lists. ``git`` ends a longer listing with a
# `` ...`` line and still prints the totals line, so a run that committed a vendored
# tree adds a bounded block to every later step prompt, not one line per file.
_SUMMARY_STAT_FILES = 50


async def get_state_summary(run: Project) -> str:
    """Build context from git log + diff stat. Empty when git-disabled."""
    if not _git_runs_in_own_worktree(run):
        return ""
    try:
        log = await _git(
            run.work_dir,
            "log",
            "--no-show-signature",
            "--oneline",
            f"{run.base_branch}..HEAD",
            errors="replace",
            partial=True,
        )
        since = await _files_changed_base(run)
        stat = await _git(
            run.work_dir,
            "diff",
            "--stat",
            since,
            f"--stat-count={_SUMMARY_STAT_FILES}",
            "--",
            errors="replace",
            partial=True,
        )
    except Exception:
        return ""
    parts = []
    if log.strip():
        parts.append(f"## Git Log (changes so far)\n```\n{log.strip()}\n```")
    if stat.strip():
        parts.append(f"## Files Changed\n```\n{stat.strip()}\n```")
    return "\n\n".join(parts)


async def get_step_diff(run: Project, step: Task | None = None) -> str:
    """The step's own commit for review, else ``HEAD~1`` against the worktree.

    Empty when git-disabled.

    For a *step* with a commit of its own the diff is that commit alone: steps of
    one parallel group share the worktree, so a sibling may have committed on top
    of it since.
    """
    if not _git_runs_in_own_worktree(run):
        return ""
    sha = step.commit_sha if step is not None else ""
    try:
        if sha:
            return await _git(
                run.work_dir, "diff", f"{sha}~1", sha, "--", errors="replace", partial=True
            )
        return await _git(run.work_dir, "diff", "HEAD~1", "--", errors="replace", partial=True)
    except Exception:
        return ""


async def _worktree_has_changes(run: Project) -> bool:
    """True when ``git status --porcelain`` in the run's worktree lists a change.

    A status that cannot be read counts as a change: keeping the worktree costs
    a folder, removing it could delete a step's work.
    """
    try:
        # --untracked-files=all: a status.showUntrackedFiles=no config must never hide
        # new files that ``git worktree remove`` would delete with the folder. Only
        # whether it lists anything counts, so the head of a long status is enough.
        status = await _git(
            run.work_dir,
            "status",
            "--porcelain",
            "--untracked-files=all",
            errors="replace",
            partial=True,
        )
    except Exception:
        logger.warning("could not read the status of %s", run.work_dir, exc_info=True)
        return True
    return bool(status.strip())


def keeps_worktree(run: Project) -> bool:
    """True when the run's worktree holds a passed step's work that no commit took.

    :func:`finalize` keeps such a worktree, and the completion notice
    (``task_reporter.format_completion_summary``) names it as the folder.
    """
    return bool(run.worktree_path) and any(
        task.status is TaskStatus.PASSED and task.uncommitted_work for task in run.tasks
    )


async def finalize(run: Project) -> str:
    """Clean up worktree if used, unless :func:`keeps_worktree`. Return branch name."""
    if keeps_worktree(run):
        logger.warning(
            "run %s: keeping its worktree %s, which holds a passed step's uncommitted work",
            run.task_id,
            run.worktree_path,
        )
    elif run.worktree_path:
        try:
            await _git_effect(run.repo_root, "worktree", "remove", run.worktree_path, "--force")
        except Exception as exc:
            # git's own reason: ``_git`` puts the command line, folder included, before it.
            reason = str(exc).rpartition(" --force failed: ")[2].strip()
            logger.warning(
                "run %s: could not remove its worktree: %s",
                run.task_id,
                reason.partition("\n")[0],
            )
    return run.branch_name


def _same_dir(a: str, b: str) -> bool:
    """True if two path strings name the same directory.

    Compared as resolved, normalized paths rather than as raw strings, because
    the two sides come from different producers and disagree textually while
    naming one directory: git prints ``--show-toplevel`` with forward slashes
    even on Windows and resolves symlinks (so a macOS ``/var/...`` temp dir
    comes back as ``/private/var/...``), while ``run.worktree_path`` holds
    whatever unresolved, natively-separated string was stored when the
    worktree was created. ``normcase`` additionally folds case and separators
    on Windows, where two spellings of one path are the same directory.
    """
    try:
        ra, rb = Path(a).resolve(), Path(b).resolve()
    except OSError:
        return False
    return os.path.normcase(str(ra)) == os.path.normcase(str(rb))


async def workspace_is_valid(run: Project) -> bool:
    """True if a run's git worktree, when it has one, is still THAT worktree.

    A run with no worktree (``git_enabled`` False from the start -- the
    ordinary non-git-folder case) is trivially valid, since there is nothing
    to check here. This exists to distinguish an ACTUALLY broken worktree
    (still present on disk after an interrupted ``finalize()``, or removed
    out from under the run entirely -- ``git worktree remove`` deregisters
    and deletes in separate steps, so a failure between them can leave the
    directory behind but already deregistered) from that ordinary case.

    Repo-ness alone is NOT sufficient and answers the wrong question: once the
    worktree has been deregistered but its directory survives, an ordinary
    directory nested anywhere inside another repository still reports as being
    inside a work tree -- git simply walks up to the ENCLOSING repository. The
    run would then be judged valid and every remaining step would commit into
    somebody else's checkout while reporting success. So require the repository
    git resolves from the run's directory to BE the run's own worktree.
    """
    if not run.branch_name:
        return True
    expected = run.worktree_path or run.work_dir
    if not expected:
        return False
    try:
        toplevel = git_path_output(await _git(run.work_dir, "rev-parse", "--show-toplevel"))
    except (RuntimeError, OSError):
        # Non-zero exit (not a repo at all) or the directory being gone
        # outright -- both mean there is no worktree here to resume against.
        # Broad on purpose, and safe in this direction: False here means
        # "not valid", which routes into recovery. (Contrast `_is_git_repo`,
        # where False means "no git isolation needed" and a transient error
        # must NOT be swallowed.)
        return False
    if not toplevel or not await asyncio.to_thread(_same_dir, toplevel, expected):
        return False
    if not run.repo_root:
        # A run persisted before repo_root was recorded cannot be fully
        # verified (no repository identity, no branch/history anchor) and
        # cannot be recovered either -- reinit_workspace_for_retry needs the
        # original repository. Path identity alone would accept a DIFFERENT
        # repository sitting at the expected path, and resuming there commits
        # the run's remaining steps into someone else's history. Fail closed:
        # the retry is refused with a clear error instead of resuming on a
        # workspace whose identity cannot be established.
        return False
    # Matching paths are still not proof of identity -- a DIFFERENT repository
    # created at the same path satisfies the check above, and resuming into it
    # would commit the run's remaining steps outside its own repository. A
    # linked worktree SHARES its main repository's git directory, so require
    # the common git dir seen from the run's worktree to be the very one
    # `run.repo_root` uses. That is what makes this a worktree OF this repo
    # rather than merely a repository sitting at the expected path.
    try:
        here = (await _git(run.work_dir, "rev-parse", "--git-common-dir")).strip()
        theirs = (await _git(run.repo_root, "rev-parse", "--git-common-dir")).strip()
    except (RuntimeError, OSError):
        return False
    if not here or not theirs:
        return False
    # `--git-common-dir` may answer relatively (to its own cwd); anchoring each
    # to the directory it was resolved from normalizes that, and an already
    # absolute answer wins the join unchanged.
    if not await asyncio.to_thread(
        _same_dir,
        str(Path(run.work_dir) / here),
        str(Path(run.repo_root) / theirs),
    ):
        return False
    # Same repository is still not the same WORKTREE: a linked worktree of
    # this very repo, checked out on some OTHER branch, would satisfy every
    # check above -- same path, same repo -- and retried steps would then
    # commit onto the wrong branch while reporting success. A worktree is
    # only "this run's own" if it is also on the run's branch.
    try:
        current_branch = (await _git(run.work_dir, "branch", "--show-current")).strip()
    except (RuntimeError, OSError):
        return False
    if current_branch != run.branch_name:
        return False
    # Same branch NAME is still not the same HISTORY: a force-moved branch
    # keeps its name while dropping the run's earlier commits, and resuming on
    # it would leave those steps marked passed although their work is gone --
    # every remaining step would then build on the wrong tree and report
    # success. The run's own commit ledger is the ground truth: its last
    # recorded commit must still be in the branch's history.
    return await _branch_history_intact(run.work_dir, run)


async def _branch_history_intact(git_cwd: str, run: Project) -> bool:
    """True when the run's branch still carries the run's recorded commits.

    ``run.commit_hashes`` is the run's own ledger of step commits, appended by
    ``commit_step`` and popped by ``revert_step``, so its last entry is the
    commit the branch tip must still descend from. A branch that was
    force-moved after those steps ran keeps its NAME but not that history;
    resuming on it would leave earlier steps marked passed while their commits
    are absent. With no recorded commits there is nothing to verify -- that is
    a run which never committed a step, not a rewritten branch.

    Fails closed: a recorded commit that does not resolve (rewritten then
    garbage-collected) and any git error both answer False.
    """
    if not run.commit_hashes:
        return True
    try:
        await _git_effect(
            git_cwd,
            "merge-base",
            "--is-ancestor",
            run.commit_hashes[-1],
            f"refs/heads/{run.branch_name}",
        )
    except (RuntimeError, OSError):
        return False
    return True


_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)  # 0 on Windows (constant absent)


def _is_link(st: os.stat_result) -> bool:
    """POSIX symlink OR Windows reparse point (symlink/junction)."""
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)  # absent on POSIX -> 0
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _windows_open_reparse_handle(filepath: str) -> int:
    """Open *filepath* on Windows WITHOUT following a reparse point.

    ``CreateFileW`` with ``FILE_FLAG_OPEN_REPARSE_POINT`` opens the reparse
    point ITSELF: a symlink or junction leaf is never dereferenced, so a link
    to a UNC target performs no outbound authentication. This is atomic --
    there is no check-then-open window in which the file can be swapped for a
    link. The caller validates the opened handle's attributes via
    ``os.fstat`` and refuses a reparse point or non-regular file.
    """
    if msvcrt is None:  # pragma: no cover - unreachable off-Windows
        raise OSError("msvcrt unavailable: not a Windows platform")

    generic_read = 0x80000000
    share_all = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    flag_open_reparse_point = 0x00200000

    kernel32 = getattr(ctypes, "windll").kernel32
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = kernel32.CreateFileW(
        filepath,
        generic_read,
        share_all,
        None,
        open_existing,
        flag_open_reparse_point,
        None,
    )
    if handle in (None, wintypes.HANDLE(-1).value):
        raise OSError(f"cannot open worktree metadata file: {filepath}")
    try:
        return msvcrt.open_osfhandle(int(handle), os.O_RDONLY)  # type: ignore[attr-defined]
    except BaseException:
        kernel32.CloseHandle(handle)
        raise


def _open_nofollow_text(filepath: str):  # type: ignore[no-untyped-def]
    """Open for reading without following a final-component link.

    THE RECOVERY-PATH INVARIANT: no filesystem operation on the
    worktree-recovery path ever follows a link. POSIX: ``O_NOFOLLOW`` makes
    the open itself fail ELOOP on a symlinked leaf. Windows: the file is
    opened with reparse-point-safe handle semantics
    (``FILE_FLAG_OPEN_REPARSE_POINT`` -- the link is opened, never followed).
    Both opens are ATOMIC -- no check-then-open window -- and the OPENED
    handle is then validated: a reparse point or non-regular file is refused
    after the fact, from the handle's own attributes, not from a separate
    path probe a concurrent swap could invalidate.
    """
    if _O_NOFOLLOW:
        fd = os.open(filepath, os.O_RDONLY | _O_NOFOLLOW)
    else:
        fd = _windows_open_reparse_handle(filepath)
    try:
        st = os.fstat(fd)
        if _is_link(st) or not stat.S_ISREG(st.st_mode):
            raise OSError("refusing linked/non-regular worktree metadata file")
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, encoding="utf-8", errors="replace")


def _run_worktree_admin_dir(worktrees_dir: str, worktree_path: str) -> str:
    """Return the admin entry under *worktrees_dir* registering *worktree_path*.

    Git maps a linked worktree back to its checkout through the ``gitdir``
    file inside each entry of the repository's ``worktrees`` directory: its
    one line is the checkout's ``.git`` path. The entry for a given checkout
    is found by that recorded path, not by directory name -- git suffixes
    names on collision, so the basename is not reliable. Returns "" when no
    entry registers the path.

    Every consumed component obeys the recovery-path invariant (never follow
    a link): the ``worktrees`` directory and each entry are ``lstat``-checked
    and a symlink/junction is skipped, and the ``gitdir`` file is opened
    no-follow. A planted link anywhere in the span yields "" -- it is never
    dereferenced.
    """
    expected = os.path.normcase(os.path.normpath(os.path.join(worktree_path, ".git")))
    try:
        if _is_link(os.lstat(worktrees_dir)):
            return ""
        entries = os.listdir(worktrees_dir)
    except OSError:
        return ""
    for name in entries:
        entry = os.path.join(worktrees_dir, name)
        try:
            if _is_link(os.lstat(entry)):
                continue
            with _open_nofollow_text(os.path.join(entry, "gitdir")) as stream:
                recorded = stream.readline().strip()
        except OSError:
            continue
        if recorded and os.path.normcase(os.path.normpath(recorded)) == expected:
            return entry
    return ""


def _orphaned_worktree_gitdir(path: str, worktrees_dir: str) -> str:
    """Return a missing worktree admin path named by a regular ``.git`` file.

    A deregistered linked worktree retains the ``.git`` pointer Git wrote into
    its checkout even after the pointed-to admin directory is gone.  That
    pointer is evidence of a stale checkout; a directory merely being non-Git
    is not.  Symlinks and live targets are rejected so an arbitrary
    replacement cannot borrow another file as proof of ownership.

    The pointer text is attacker-writable content inside the leftover tree,
    so nothing from it may reach a filesystem probe until it is proven,
    LEXICALLY, to name an entry directly under this repository's own
    ``worktrees`` directory (*worktrees_dir*).  On Windows, merely calling
    ``exists()`` on a UNC target (``\\\\host\\share``) performs an outbound
    SMB authentication -- a credential exposure that happens before any
    ``OSError`` is caught.  So UNC and device targets are rejected on the RAW
    string, before any normalization or syscall, and containment is decided
    by pure string comparison; only a target already proven local and
    repo-owned is probed for existence.
    """
    dotgit = Path(path) / ".git"
    try:
        if not stat.S_ISREG(os.lstat(dotgit).st_mode):
            return ""
        # No-follow open closes the lstat->open TOCTOU: a leaf swapped for a
        # link between the check and the read is refused by the open itself.
        with _open_nofollow_text(str(dotgit)) as stream:
            text = stream.read(4097)
    except (OSError, UnicodeError):
        return ""
    if len(text) > 4096:
        return ""
    lines = text.splitlines()
    if len(lines) != 1 or not lines[0].startswith("gitdir: "):
        return ""
    raw = lines[0][len("gitdir: ") :].strip()
    # UNC and device paths ('\\\\host\\share', '//host/share', '\\\\.\\',
    # '\\\\?\\', and separator-mixed spellings) all begin with two path
    # separators. Reject them on the raw text -- no Path object, no syscall.
    if len(raw) >= 2 and raw[0] in ("\\", "/") and raw[1] in ("\\", "/"):
        return ""
    target = Path(raw)
    if not target.is_absolute():
        target = dotgit.parent / target
    # Lexical containment: the target's PARENT must be the repository's own
    # worktrees directory. Both accepted spellings of that directory -- as
    # given and fully resolved -- are computed from the repo-owned path only;
    # the attacker-influenced target is never resolved, only normalized as a
    # string. Only after this proof does any syscall touch the target.
    target_parent = os.path.normcase(os.path.dirname(os.path.normpath(str(target))))
    allowed = {
        os.path.normcase(os.path.normpath(worktrees_dir)),
        os.path.normcase(os.path.realpath(worktrees_dir)),
    }
    if target_parent not in allowed:
        return ""
    try:
        # ``lexists`` stats the final component WITHOUT following it: a leaf
        # symlink/junction (even one pointing at a UNC target) is seen as the
        # link itself -- no dereference, no outbound authentication. A link
        # leaf reads as "exists" and is therefore rejected as evidence, which
        # is the correct, safe outcome.
        if os.path.lexists(str(target)):
            return ""
    except OSError:
        return ""
    return str(target)


async def _leftover_dir_is_ours(run: Project, path: str | None = None) -> bool:
    """True only when *path* identifies this run's worktree.

    A live checkout must belong to the original repository (same
    ``--git-common-dir``) and remain on the run's branch.  A broken checkout
    must retain Git's regular ``.git`` pointer to a now-missing admin entry
    directly under that repository's ``worktrees`` directory -- proven
    lexically against the repo-owned path before the pointer target is
    touched at all (see ``_orphaned_worktree_gitdir``).  An arbitrary non-Git
    directory satisfies neither proof and is never safe to move.

    Either proof authorizes only CAPTURE (setting the tree aside so recovery
    can proceed); nothing in recovery deletes a leftover tree.

    *path* defaults to ``run.worktree_path``. Pass it explicitly to judge a
    tree that has been renamed aside, where the saved path differs from
    the directory in question.
    """
    path = path or run.worktree_path
    repo_root = run.repo_root
    if not path or not repo_root or not run.branch_name:
        return False
    if not await _is_git_repo(path):
        try:
            theirs = (await _git(repo_root, "rev-parse", "--git-common-dir")).strip()
        except (RuntimeError, OSError):
            return False
        if not theirs:
            return False
        worktrees_dir = str(Path(repo_root) / theirs / "worktrees")
        stale_gitdir = await asyncio.to_thread(_orphaned_worktree_gitdir, path, worktrees_dir)
        return bool(stale_gitdir)
    try:
        here = (await _git(path, "rev-parse", "--git-common-dir")).strip()
        theirs = (await _git(repo_root, "rev-parse", "--git-common-dir")).strip()
    except (RuntimeError, OSError):
        # It answered "is a repo" a moment ago but a follow-up probe just
        # failed outright -- treat as unidentifiable/foreign rather than
        # risk moving something real.
        return False
    if not here or not theirs:
        return False
    if not await asyncio.to_thread(
        _same_dir, str(Path(path) / here), str(Path(repo_root) / theirs)
    ):
        return False
    try:
        branch = (await _git(path, "branch", "--show-current")).strip()
    except (RuntimeError, OSError):
        return False
    return branch == run.branch_name


async def reinit_workspace_for_retry(run: Project) -> bool:
    """Recreate a lost worktree before resuming a retried run.

    ``init_workspace()`` cannot simply be called again here: it overwrites
    ``run.work_dir`` with the worktree path on its original call, so a second
    call would check git-repo-ness of the now-DEAD WORKTREE rather than the
    original repo, and silently disable git (``git_enabled = False``) instead
    of recovering. This uses ``run.repo_root`` instead -- set once by the
    original ``init_workspace()`` and never overwritten -- and reuses the
    run's EXISTING branch: ``finalize()`` only ever removes the worktree,
    never the branch, so creating a fresh branch of the same name would fail
    with "already exists".

    Returns True if the workspace is valid to resume against afterward;
    False means the caller must not resume and should fail the run instead
    of continuing against a broken workspace.
    """
    if not run.repo_root or not await _is_git_repo(run.repo_root):
        return False
    if not run.branch_name:
        return False
    if not await _branch_history_intact(run.repo_root, run):
        # Re-adding the branch by NAME would silently resume on a rewritten
        # history: the run's earlier steps would stay marked passed although
        # their commits are gone. Refuse before touching anything on disk --
        # the leftover tree, whatever it is, stays exactly where it was.
        logger.warning(
            "refusing to recover run %s: branch %s no longer carries the "
            "run's last recorded commit",
            run.task_id,
            run.branch_name,
        )
        return False
    if run.worktree_path:
        path_exists = await asyncio.to_thread(os.path.exists, run.worktree_path)
        if path_exists and not await _leftover_dir_is_ours(run):
            logger.warning(
                "refusing to recover run %s: an unowned directory now "
                "occupies its worktree path %s",
                run.task_id,
                run.worktree_path,
            )
            return False
        # CAPTURE, THEN PARK. The ownership proof above resolves
        # ``run.worktree_path``; acting on a re-resolved path later -- with
        # awaited ``git`` subprocesses in between -- would let a directory
        # swapped onto the path be the one acted on, while the proof had
        # validated a different tree.
        #
        # Renaming first collapses that gap. The single atomic ``os.rename`` is
        # the LAST operation to resolve the saved path, and everything
        # afterwards addresses ``doomed`` -- a private name carrying a random
        # token, which nothing else can be holding. A later swap onto the
        # saved path redirects nothing; it merely loses the race
        # to the ``worktree add`` below, which then fails and returns False
        # rather than clobbering whatever arrived.
        #
        # Same-parent rename, so never cross-device. Fails CLOSED on anything
        # but the path having vanished on its own: when the leftover cannot be
        # captured (Windows holds a handle inside it, or permissions refuse),
        # recovery gives up instead of falling back to acting by path.
        doomed: str | None = None
        if path_exists:
            doomed = f"{run.worktree_path}.kirocrew-stale-{uuid.uuid4().hex[:12]}"
            try:
                await asyncio.to_thread(os.rename, run.worktree_path, doomed)
            except FileNotFoundError:
                doomed = None
            except OSError:
                logger.warning(
                    "refusing to recover run %s: could not set aside the "
                    "leftover directory at %s",
                    run.task_id,
                    run.worktree_path,
                    exc_info=True,
                )
                return False
        if doomed is not None and not await _leftover_dir_is_ours(run, path=doomed):
            # The CAPTURE is what gets parked and re-added over, so ownership
            # has to hold for the captured tree -- not merely for whatever
            # occupied the saved path when the proof above ran. A directory
            # swapped in between those two points would otherwise be renamed
            # aside on the strength of a proof about a different tree, which
            # is the whole failure this capture exists to prevent. Proving it
            # again here is what closes that gap: after the rename the tree
            # sits at a private name nothing else knows, so this second proof
            # and everything after it cannot disagree about which directory
            # they mean.
            #
            # Put it back if it is not ours -- nothing has been moved
            # anywhere unexpected yet, and leaving a stranger's directory
            # under a `.kirocrew-stale-*` name would be a surprising side
            # effect of a refusal. Say where it ended up when the restore
            # itself fails, so it is recoverable by hand rather than merely
            # lost.
            restored = True
            try:
                await asyncio.to_thread(os.rename, doomed, run.worktree_path)
            except OSError:
                restored = False
            logger.warning(
                "refusing to recover run %s: the directory captured from %s is "
                "not this run's worktree%s",
                run.task_id,
                run.worktree_path,
                "" if restored else f"; it remains at {doomed}",
            )
            return False
        # Git may still hold an admin entry registering the run's ORIGINAL
        # path, whose directory is now gone -- renamed away just above, or
        # already absent -- and ``worktree add`` refuses a path git believes
        # is a missing-but-registered worktree. A repository-wide ``worktree
        # prune`` is the WRONG tool for that: it deregisters EVERY worktree
        # whose directory is currently missing, including unrelated checkouts
        # on a temporarily unmounted share or removable drive, corrupting
        # them for when they come back. So remove ONLY this run's entry:
        # ``_run_worktree_admin_dir`` walks the repo-owned ``worktrees``
        # directory and returns the single entry whose recorded ``gitdir``
        # names the run's own worktree path -- every input is repo-owned, no
        # leftover-tree content is consulted -- and only that directory is
        # removed. Other runs' and other users' registrations are untouched.
        try:
            theirs = (await _git(run.repo_root, "rev-parse", "--git-common-dir")).strip()
        except (RuntimeError, OSError):
            theirs = ""
        if theirs:
            worktrees_dir = str(Path(run.repo_root) / theirs / "worktrees")
            admin_dir = await asyncio.to_thread(
                _run_worktree_admin_dir, worktrees_dir, run.worktree_path
            )
            if admin_dir and not await asyncio.to_thread(platform_compat.rmtree_force, admin_dir):
                logger.warning(
                    "run %s: could not remove its stale worktree registration "
                    "at %s; the re-add below may fail",
                    run.task_id,
                    admin_dir,
                )
        if doomed is not None:
            # The captured tree is PARKED, never deleted. Recovery's ownership
            # proofs top out at "this run's own leftover" -- and for the
            # orphaned-checkout case this function exists for, the only
            # available evidence is a plain-text ``.git`` pointer file that a
            # forgery reproduces exactly, so no leftover that reaches this
            # point carries evidence strong enough to authorize destruction.
            # The rename above already freed the saved path for the re-add
            # below; the tree stays on disk under the private set-aside name,
            # and the warning says where it went so a human can inspect or
            # remove it by hand.
            logger.warning(
                "run %s: the leftover from %s has been parked at %s -- "
                "inspect and remove it by hand if it is not needed",
                run.task_id,
                run.worktree_path,
                doomed,
            )
    wt_dir = run.worktree_path or _worktree_dir(run.repo_root, run.task_id)
    try:
        await _git_effect(run.repo_root, "worktree", "add", wt_dir, run.branch_name)
    except Exception:
        logger.debug("worktree re-add on retry failed", exc_info=True)
        return False
    run.work_dir = wt_dir
    run.worktree_path = wt_dir
    run.git_enabled = True
    # Validate the worktree that ``worktree add`` actually produced, not the
    # one the prechecks reasoned about. Every check so far ran BEFORE the add,
    # so a branch force-updated inside that window would be checked out here
    # with the run's earlier commits gone -- and those steps would stay marked
    # passed. ``workspace_is_valid`` re-proves path, repository, branch and
    # history identity on the freshly added checkout; on mismatch, deregister
    # the just-added worktree (plain ``worktree remove``, which refuses a
    # dirty tree rather than destroying anything unexpected) and fail closed.
    if not await workspace_is_valid(run):
        logger.warning(
            "refusing to recover run %s: the freshly added worktree at %s "
            "failed revalidation (branch moved during recovery?)",
            run.task_id,
            wt_dir,
        )
        try:
            await _git_effect(run.repo_root, "worktree", "remove", wt_dir)
        except Exception:
            logger.warning(
                "run %s: could not remove the failed recovery worktree at %s; "
                "it remains on disk",
                run.task_id,
                wt_dir,
                exc_info=True,
            )
        run.git_enabled = False
        return False
    return True


async def _read_git_output(
    proc: asyncio.subprocess.Process, args: tuple[str, ...], work_dir: str
) -> git_coord_output.Output:
    """Git's stdout and stderr, read until git exits plus a short drain.

    A hook's background job that keeps git's output open does not hold the run's
    step past that drain (``git_coord_output.read_until_exit``); the one warning
    names the command and where it ran. So does the warning for output past
    ``git_coord_output.MAX_KEPT_BYTES``, which is not kept.
    """
    output = await git_coord_output.read_until_exit(proc)
    for stream, dropped in (("stdout", output.stdout_dropped), ("stderr", output.stderr_dropped)):
        if dropped:
            logger.warning(
                "%r in %s wrote more than %d bytes to %s; kept the first %d and dropped %d",
                " ".join(("git", *args)),
                work_dir,
                git_coord_output.MAX_KEPT_BYTES,
                stream,
                git_coord_output.MAX_KEPT_BYTES,
                dropped,
            )
    how = output.how
    if how == git_coord_output.HELD:
        logger.warning(
            "%r in %s exited, but a process it started (a hook's background job) still "
            "held its output %.0fs later; went on without it, dropping what it writes",
            " ".join(("git", *args)),
            work_dir,
            git_coord_output.EXIT_DRAIN_SECS,
        )
    elif how == git_coord_output.CLOSED:
        logger.warning(
            "%r in %s exited, but a process it started (a hook's background job) still "
            "held its output %.0fs later, and %d such outputs are already being read; "
            "closed it, so that job's next write to it fails",
            " ".join(("git", *args)),
            work_dir,
            git_coord_output.EXIT_DRAIN_SECS,
            git_coord_output.MAX_HELD_READS,
        )
    return output


async def _is_git_repo(path: str) -> bool:
    # git runs against an agent-selected repo whose local hooks and config can
    # execute code, so route through the sandbox chokepoint (OS isolation +
    # credential-scrubbed env).
    from kiro_crew.dashboard.handlers import worktree as wt

    probe = ("rev-parse", "--is-inside-work-tree")
    locale_env = wt._c_locale_env()
    argv, proc_env, cleanup = await sandboxed_spawn_argv_async(
        ["git", *probe], env=locale_env, _prepare=sandboxed_spawn_argv
    )
    proc_env = {
        **proc_env,
        "LC_ALL": locale_env["LC_ALL"],
        "LANGUAGE": locale_env["LANGUAGE"],
    }
    try:
        proc = await create_subprocess_limited(
            *argv,
            cwd=path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=proc_env,
        )
        await _read_git_output(proc, probe, path)
        return proc.returncode == 0
    except (FileNotFoundError, NotADirectoryError):
        # Something in the invocation is NOT THERE, which is genuinely
        # answerable as "no git repo here": either no ``git`` binary on the
        # host (the task runner is git-optional, so such a host simply has no
        # git repos), or *path* itself is absent -- exactly the
        # lost-worktree state the retry path probes for. The platforms spell
        # the missing-cwd case differently: POSIX raises ``FileNotFoundError``
        # from the spawn, Windows raises ``NotADirectoryError`` (WinError 267)
        # out of ``CreateProcess``, so both names are needed.
        #
        # Deliberately NOT a blanket ``except OSError``. A transient spawn
        # failure in a perfectly valid repo -- ``EMFILE``, ``ENOMEM``,
        # ``EAGAIN`` -- is also an ``OSError``, and answering False to those
        # would report a real repo as non-git: ``init_workspace`` would then
        # set ``git_enabled = False`` and every step would run directly
        # against the user's own checkout with no worktree isolation and no
        # per-step commits. Those must propagate and fail the run instead.
        logger.debug("git unavailable for %s; treating as non-git", path, exc_info=True)
        return False
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)


async def _git(
    work_dir: str,
    *args: str,
    errors: str = "strict",
    partial: bool = False,
    stdin_data: bytes | None = None,
) -> str:
    # Agent-influenced git invocation: sandbox + scrubbed env.
    # ``errors`` decodes stdout only. Output that is compared or reused as a path
    # keeps "strict"; a read that only feeds a prompt passes "replace".
    # A read whose head is enough (one that only feeds a prompt) also passes
    # ``partial``: a stdout past ``git_coord_output.MAX_KEPT_BYTES`` comes back cut
    # there. Any other read raises rather than act on part of a value. A call that
    # uses no stdout at all goes through ``_git_effect``.
    # Without core.longpaths Git for Windows refuses a path past 260 characters, so a
    # run's worktree holding a deep tracked path could be neither added nor removed.
    from kiro_crew.dashboard.handlers import worktree as wt

    long_paths = ("-c", "core.longpaths=true") if platform_compat.IS_WINDOWS else ()
    locale_env = wt._c_locale_env()
    argv, proc_env, cleanup = await sandboxed_spawn_argv_async(
        ["git", *long_paths, *args],
        env=locale_env,
        _prepare=sandboxed_spawn_argv,
    )
    # A test/sandbox prepare seam may ignore the passed env; keep the C locale
    # on the env the child actually runs with, without re-adding anything the
    # sandbox scrubbed.
    proc_env = {
        **proc_env,
        "LC_ALL": locale_env["LC_ALL"],
        "LANGUAGE": locale_env["LANGUAGE"],
    }
    try:
        proc = await create_subprocess_limited(
            *argv,
            cwd=work_dir,
            stdin=asyncio.subprocess.PIPE if stdin_data is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=proc_env,
        )
        if stdin_data is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_data)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass  # git exited early; its stderr and status explain why
            finally:
                proc.stdin.close()
        output = await _read_git_output(proc, args, work_dir)
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    command = " ".join(("git", *args))
    if proc.returncode != 0:
        # Replace, not strict: git's message is what the error is for, and a hook's
        # non-UTF-8 output, or a character cut at the drain or the cap, must not hide it.
        said = output.stderr.decode(errors="replace")
        if output.stderr_dropped:
            said += f"\n[{output.stderr_dropped} more bytes of stderr dropped]"
        raise _GitCommandError(
            f"{command} failed: {said}",
            returncode=proc.returncode if proc.returncode is not None else 1,
            stderr=said,
            command=command,
        )
    if output.stdout_dropped and not partial:
        raise RuntimeError(
            f"{command} wrote more than {git_coord_output.MAX_KEPT_BYTES} bytes to stdout "
            f"({output.stdout_dropped} dropped); not using part of its output"
        )
    return output.stdout.decode(errors=errors)


async def _git_effect(work_dir: str, *args: str, stdin_data: bytes | None = None) -> None:
    """Run git for what it does (a commit, a reset, a worktree add): its exit decides.

    Its stdout is not used, so it is neither required whole nor decoded strictly. By
    the time git has exited the commit or reset is made, and raising then, because
    git printed more than ``git_coord_output.MAX_KEPT_BYTES`` (a step that adds a
    million files) or bytes that are not UTF-8, would report it as not made. A
    non-zero exit still raises with git's message. It goes through ``_git``, the one
    seam the tests replace git at.
    """
    await _git(work_dir, *args, errors="replace", partial=True, stdin_data=stdin_data)
