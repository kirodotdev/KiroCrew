"""Save only the work of a dead scratch tree, in a place agents can reach.

When the scratch sweep (:func:`kiro_crew.agent_scratch.sweep_dead_scratch`) reclaims a
dead, idle tree that holds a git repository, this module keeps only the WORK, in
``<data home>/rescue``, which no sandbox tier masks (the scratch root, and its
``.quarantine``, are masked from every sandboxed process):

* a repository that is clean, with every commit on a remote-tracking ref (a linked
  worktree: no uncommitted change), saves nothing;
* otherwise an independent repository saves a ``git bundle`` of the commits no
  remote-tracking ref has, and any repository with a work tree saves one patch of its
  staged, unstaged and untracked text files against ``HEAD``;
* a linked worktree whose repository lives outside the tree is removed through that
  repository (``git worktree remove``), so no stale ``worktrees/<id>`` entry is left.

A tree is then deleted. Anything that goes wrong -- git missing, a timeout, an
answer that does not add up, a path that leads outside the tree, work larger than
the cap -- raises :class:`RescueFailed`, and the caller keeps the old whole-tree
quarantine for that tree. Nothing is ever deleted on a failure here.

Git runs on repositories an agent wrote, so it runs only inside Kiro Crew's sandbox
(``sandboxed_spawn_argv``, strict, with the tree as its one window into the masked
scratch root) under resource limits. A host with no sandbox backend (Windows, a Linux
without user namespaces) cannot run it there, so every tree keeps the whole-tree
quarantine. Inside the sandbox, every program a
repository can name is switched off on the command line, which outranks every config
file: hooks (``core.hooksPath`` and each config-defined ``hook.<name>``), the
filesystem monitor, the pager, external diff and textconv drivers, every clean,
smudge and process filter by its name, and every transport (``protocol.allow=never``).
System and global config are not read, replace objects are off, pathspecs are
literal, and the environment carries no ``GIT_*`` value of the gateway's. Each call has
a wall-clock timeout and an output size limit. A repository whose git directory or
object store leads outside the tree (``objects/info/alternates``, a ``.git`` link, a
``gitdir:`` elsewhere) is not saved this way.

Each saved tree is ``<data home>/rescue/<UTC time>-<name>/`` holding ``manifest.json``
and, per repository, ``<n>.bundle`` and ``<n>.patch``. The sweep deletes an entry
:data:`RESCUE_TTL_SECONDS` after its time, and the oldest entries first while the
directory is over its size cap (``agent.scratch_rescue_cap_gb``).
"""

from __future__ import annotations

import calendar
import contextlib
import contextvars
import json
import logging
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from kiro_crew import platform_compat
from kiro_crew.atomic_write import fsync_dir, rename_with_retry
from kiro_crew.bounded_read import bounded_read
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.sandbox import popen_limited, run_limited, sandboxed_spawn_argv

logger = logging.getLogger("kiro_crew.agent_scratch")

#: The rescue directory's name under the data home.
RESCUE_DIRNAME = "rescue"
#: How long a saved entry is kept, counted from the time in its name.
RESCUE_TTL_SECONDS = 14 * 24 * 3600.0
#: Default total size cap of the rescue directory, in GB.
DEFAULT_RESCUE_CAP_GB = 10
_STAMP = "%Y%m%dT%H%M%SZ"
_ENTRY_NAME = re.compile(r"(\d{8}T\d{6}Z)-(.+)")
#: An entry being written. Random, so no other writer can guess it; never expired by
#: name, only removed once older than :data:`_STAGING_MAX_AGE_SECONDS`.
_STAGING_PREFIX = ".saving-"
_STAGING_MAX_AGE_SECONDS = 3600.0
#: Wall-clock limit for one git command.
GIT_TIMEOUT_SECONDS = 600.0
_POLL_SECONDS = 0.05
#: Limit on git output read into memory (refs, config, file lists).
_CAPTURE_LIMIT = 64 * 1024 * 1024
#: Limit on a pointer file this module reads itself (``.git``, ``commondir``, ``gitdir``).
_POINTER_LIMIT = 4096
#: git's own text test: a NUL byte in the first 8000 bytes makes a file binary.
_TEXT_SNIFF_BYTES = 8000
_OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_EMPTY_TREE = {
    "sha1": "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    "sha256": "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321",
}
#: Files a git directory holds while a merge, rebase, cherry-pick, revert or bisect is
#: unfinished; the patches cannot carry that state (a second parent, an autostash).
_IN_PROGRESS = (
    "MERGE_HEAD",
    "MERGE_AUTOSTASH",
    "rebase-merge",
    "rebase-apply",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
    "sequencer",
)
#: What git reads from a git directory; each must be a real entry inside the tree, or
#: git (unsandboxed here) would bundle or diff data from wherever a link points.
_GIT_DIR_PARTS = (
    "objects", "refs", "packed-refs", "HEAD", "config", "config.worktree", "index",
    "info", "logs", "modules", "worktrees", "lfs", "shallow", "commondir",
)  # fmt: skip
#: Environment names that choose which config files git reads; the one config read
#: done in the operator's context (:func:`_effective_excludes`) keeps them.
_CONFIG_FILE_ENV = frozenset({"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM"})
#: Config sections whose ``<section>.<name>.<key>`` entries name a program.
_PROGRAM_KEYS = {
    "filter": ("clean", "smudge", "process"),
    "diff": ("textconv", "command"),
    "merge": ("driver",),
}
#: Command-line config every call carries; ``-c`` outranks every config file.
_HARDENING = (
    "--no-pager",
    "--no-optional-locks",
    "--no-replace-objects",
    "--literal-pathspecs",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.fsmonitor=false",
    "-c", "core.untrackedCache=false",
    "-c", "core.pager=cat",
    "-c", "core.askPass=",
    "-c", "core.alternateRefsCommand=",
    "-c", "core.sshCommand=false",
    "-c", "credential.helper=",
    "-c", "diff.external=",
    "-c", "protocol.allow=never",
    "-c", "gc.auto=0",
    "-c", "maintenance.auto=false",
    "-c", "color.ui=false",
)  # fmt: skip


class RescueFailed(Exception):
    """The work of a tree could not be saved; keep the tree whole."""


@dataclass
class Plan:
    """What :func:`save_work` found and wrote for one tree, before the tree is deleted."""

    staging: Path | None  #: the entry being written, or None when nothing needs saving
    #: ``(repository git dir, worktree path)`` for each linked worktree whose repository is
    #: outside the tree, so the repository keeps no stale entry.
    removals: list[tuple[Path, Path]] = field(default_factory=list)
    repositories: int = 0
    #: ``(path, st_mtime_ns)`` of git state kept outside the tree (a linked worktree's
    #: index and HEAD in its repository), read before the save; see :func:`still_fresh`.
    watched: list[tuple[Path, int]] = field(default_factory=list)
    #: Each file the save wrote into ``staging`` and its size; see :func:`publish`.
    files: dict[str, int] = field(default_factory=dict)
    window: Path | None = None  #: the tree, which the sandboxed git may see


def cap_bytes(cap_gb: object) -> int:
    """The rescue size cap in bytes from the setting's value; 1 GB at the least."""
    try:
        value = int(cap_gb)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        value = DEFAULT_RESCUE_CAP_GB
    return max(1, value) * 1024**3


def _confined() -> bool:
    """Whether a git started here runs confined by an OS sandbox.

    Inside a Kiro Crew sandbox a child stays in it. Otherwise a backend must hold the
    strict tier's masks: :func:`kiro_crew.sandbox.credential_mask_applies` answers that
    without the unsandboxed-exec opt-in, which would let the chokepoint hand the argv
    back unwrapped (Windows by default).
    """
    from kiro_crew import sandbox

    return sandbox.enclosing_sandbox_tier() is not None or sandbox.credential_mask_applies("strict")


def _git_bin() -> str:
    git = platform_compat.trusted_git_bin()
    if git is None:
        raise RescueFailed("no git program was found")
    return git


def _env(index_file: Path | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    """This process's environment without any ``GIT_*`` value, plus the hardening ones."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_PAGER="cat",
        PAGER="cat",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_ASKPASS="",
        SSH_ASKPASS="",
        LC_ALL="C",
    )
    if index_file is not None:
        env["GIT_INDEX_FILE"] = str(index_file)
    env.update(extra or {})
    return env


#: The tree the git of one save may see: the scratch root is masked for every sandboxed
#: process, so the tree is handed to git as its window (``extra_private_dirs``).
_WINDOW: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "agent_scratch_rescue_window", default=()
)


#: Where git's own temporary files go (an index copy, a borrowing repository): a fresh
#: directory below *tmp_root*, which the sweep passes as a directory of the scratch
#: root. Every sandbox tier masks the scratch root, so no agent can plant a link there
#: that the unsandboxed side would write through; the rescue root, which agents can
#: write, is never used. It joins the sandboxed git's window and goes when the save ends.
_TMP: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "agent_scratch_rescue_tmp", default=None
)


@contextlib.contextmanager
def _window(*paths: Path):
    """Let every git started inside see *paths* through the sandbox."""
    token = _WINDOW.set(tuple(str(p) for p in paths))
    try:
        yield
    finally:
        _WINDOW.reset(token)


def _run(
    argv: list[str],
    *,
    cwd: Path,
    out: int | None = None,
    limit: int = _CAPTURE_LIMIT,
    ok: tuple[int, ...] = (0,),
    index_file: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> bytes:
    """Run one git *argv*; return its stdout, or write it to the descriptor *out*.

    Killed (with every process it started) at :data:`GIT_TIMEOUT_SECONDS` or once its
    output passes *limit* bytes; either, or an exit code not in *ok*, raises
    :class:`RescueFailed`.
    """
    with tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as captured:
        sink = captured.fileno() if out is None else out
        start = os.fstat(sink).st_size
        # Git runs only inside the sandbox (strict), seeing the tree through its window.
        # A host with no backend (Windows, a Linux without user namespaces) cannot
        # run it confined: the save fails and the tree keeps the whole-tree quarantine.
        try:
            wrapped, spawn_env, cleanup = sandboxed_spawn_argv(
                argv, "strict", env=_env(index_file, extra_env), extra_private_dirs=_WINDOW.get()
            )
        except RuntimeError as exc:
            raise RescueFailed(f"git cannot run in a sandbox here: {exc}") from exc
        try:
            try:
                proc = popen_limited(
                    wrapped,
                    cwd=cwd,
                    env=spawn_env,
                    stdin=subprocess.DEVNULL,
                    stdout=sink,
                    stderr=err,
                    start_new_session=not platform_compat.IS_WINDOWS,
                )
            except OSError as exc:
                raise RescueFailed(f"git could not start: {exc}") from exc
            deadline = time.monotonic() + GIT_TIMEOUT_SECONDS
            why = ""
            while True:
                done = proc.poll() is not None
                if os.fstat(sink).st_size - start > limit or os.fstat(err.fileno()).st_size > limit:
                    why = f"git {argv_name(argv)} wrote more than {limit} bytes"
                elif not done and time.monotonic() > deadline:
                    why = f"git {argv_name(argv)} timed out"
                if why:
                    if not done:
                        _kill(proc)
                    raise RescueFailed(why)
                if done:
                    break
                time.sleep(_POLL_SECONDS)
        finally:
            if cleanup:
                with contextlib.suppress(OSError):
                    os.unlink(cleanup)
        if proc.returncode not in ok:
            err.seek(0)
            detail = bounded_read(err, 500).decode("utf-8", "replace").strip()
            raise RescueFailed(f"git {argv_name(argv)} exited {proc.returncode}: {detail}")
        if out is not None:
            return b""
        captured.seek(0)
        return bounded_read(captured, limit + 1)


def argv_name(argv: list[str]) -> str:
    """The git subcommand in *argv*, for a log line."""
    for word in argv[1:]:
        if not word.startswith("-") and "=" not in word and word != "-c":
            return word
    return "?"


def _kill(proc: subprocess.Popen[bytes]) -> None:
    from kiro_crew.runtime_ownership import authorize_runtime_kill

    # The sweep's own git child: no lease is ever taken on it, so the gate only
    # writes who fired; a refusal still ends the child itself, never its group.
    if not authorize_runtime_kill(
        proc.pid,
        reason="scratch rescue git past its time or output limit",
        caller="agent_scratch_rescue._kill",
    ):
        proc.kill()
    else:
        # git starts pack-objects below it: SIGKILL to the group, which also ends a
        # stopped process; never raises.
        platform_compat.kill_popen_tree(proc)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _read_pointer(path: Path) -> str:
    """The first line of a small regular file git keeps a path in (lstat: no link)."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _POINTER_LIMIT:
            raise RescueFailed(f"{path} is not a small regular file")
        with open(path, "rb") as handle:
            text = os.fsdecode(handle.read(_POINTER_LIMIT))
    except (OSError, UnicodeDecodeError) as exc:
        raise RescueFailed(f"could not read {path}: {exc}") from exc
    line = text.splitlines()[0].strip() if text.strip() else ""
    if not line or "\0" in line:
        raise RescueFailed(f"{path} names no usable path")
    return line


def _recorded(pointer: Path, tree: Path, moved_from: Path | None) -> Path:
    """The path a ``gitdir`` file names: a relative one is read from the file's directory
    (``worktree.useRelativePaths``), an absolute one remapped for a moved tree."""
    named = Path(_read_pointer(pointer))
    if not named.is_absolute():
        return pointer.parent / named
    return _remap(named, tree, moved_from)


def _real(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(path: Path, root: Path) -> bool:
    real, base = _real(path), _real(root)
    return real == base or real.startswith(base.rstrip(os.sep) + os.sep)


def _remap(path: Path, tree: Path, moved_from: Path | None) -> Path:
    """*path* as it is now, when git recorded it under the tree's old place *moved_from*."""
    if moved_from is None:
        return path
    try:
        return tree / Path(os.path.normpath(path)).relative_to(moved_from)
    except ValueError:
        return path


def _plain_dir(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not platform_compat.lstat_is_name_surrogate(info)


@dataclass
class _Repo:
    path: Path  #: the work tree, or the bare repository itself
    git_dir: Path
    common_dir: Path
    bare: bool
    linked: bool  #: a linked worktree (its git dir is ``<common>/worktrees/<id>``)
    owner_outside: bool  #: a linked worktree whose repository is outside the tree
    moved: bool = False  #: the tree was moved since git recorded its paths
    tree: Path = Path()  #: the tree being swept
    moved_from: Path | None = None  #: where the tree was when git recorded its paths


def _resolve(path: Path, bare: bool, tree: Path, moved_from: Path | None) -> _Repo:
    """Find the git and common directories of the repository at *path*, read by hand."""
    if bare:
        git_dir = path
    else:
        dot = path / ".git"
        try:
            info = os.lstat(dot)
        except OSError as exc:
            raise RescueFailed(f"could not read {dot}: {exc}") from exc
        if stat.S_ISDIR(info.st_mode) and not platform_compat.lstat_is_name_surrogate(info):
            git_dir = dot
        elif stat.S_ISREG(info.st_mode):
            line = _read_pointer(dot)
            if not line.startswith("gitdir: "):
                raise RescueFailed(f"{dot} names no git directory")
            named = Path(line[len("gitdir: ") :])
            if not named.is_absolute():
                # Relative to where the checkout was when git wrote it.
                where = (moved_from / path.relative_to(tree)) if moved_from else path
                named = Path(os.path.normpath(where / named))
            git_dir = _remap(named, tree, moved_from)
        else:
            raise RescueFailed(f"{dot} is a link")
    if not _plain_dir(git_dir):
        raise RescueFailed(f"the git directory of {path} is not a plain directory")
    common = git_dir
    if os.path.lexists(git_dir / "commondir"):
        common = _remap(git_dir / _read_pointer(git_dir / "commondir"), tree, moved_from)
        if not _plain_dir(common):
            raise RescueFailed(f"the repository of {path} is not a plain directory")
    linked = _real(common) != _real(git_dir)
    if not linked:
        if not _inside(git_dir, tree):
            raise RescueFailed(f"the git directory of {path} is outside the tree")
        if os.path.lexists(git_dir / "objects" / "info" / "alternates"):
            raise RescueFailed(f"{path} borrows objects from another repository")
        for part in _GIT_DIR_PARTS:
            where = git_dir / part
            if os.path.lexists(where) and (
                platform_compat.is_link_or_junction(where) or not _inside(where, tree)
            ):
                raise RescueFailed(f"{where} is a link or leads outside the tree")
            _refuse_links_below(where)
        _check_own_worktrees(path, git_dir, bare, tree, moved_from)
        lfs = git_dir / "lfs" / "objects"
        if _plain_dir(lfs) and os.listdir(lfs):
            raise RescueFailed(f"{path} holds Git LFS objects, which a bundle does not carry")
        return _Repo(path, git_dir, common, bare, False, False)
    if bare or _real(git_dir.parent) != _real(common / "worktrees"):
        raise RescueFailed(f"{path} is not laid out as a linked worktree")
    outside = not _inside(common, tree)
    if outside:
        # The repository must list THIS worktree, or `worktree remove` acts on another one.
        recorded = _recorded(git_dir / "gitdir", tree, None)
        here = (moved_from or tree) / path.relative_to(tree) / ".git"
        if _real(recorded) != _real(here):
            raise RescueFailed(f"the repository of {path} records it at {recorded}")
    return _Repo(path, git_dir, common, False, True, outside)


def _refuse_links_below(top: Path) -> None:
    """Refuse a link or junction anywhere below the directory *top* (lstat, not followed)."""
    if not _plain_dir(top):
        return
    stack = [top]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError as exc:
            raise RescueFailed(f"could not list {current}: {exc}") from exc
        for entry in entries:
            path = current / entry.name
            try:
                info = os.lstat(path)
            except OSError as exc:
                raise RescueFailed(f"could not read {path}: {exc}") from exc
            if stat.S_ISLNK(info.st_mode) or platform_compat.lstat_is_name_surrogate(info):
                raise RescueFailed(f"{path} is a link")
            if stat.S_ISDIR(info.st_mode):
                stack.append(path)


def _check_own_worktrees(
    path: Path, git_dir: Path, bare: bool, tree: Path, moved_from: Path | None
) -> None:
    """Refuse a repository whose linked worktrees deleting it would break or skip.

    A worktree outside the tree still needs this repository. The sweep does not walk
    into a bare repository, so a worktree inside one is never found and saved.
    """
    admin = git_dir / "worktrees"
    if not _plain_dir(admin):
        return
    for name in os.listdir(admin):
        if bare:
            raise RescueFailed(f"the bare repository {path} has linked worktrees")
        recorded = _recorded(admin / name / "gitdir", tree, moved_from)
        if not _inside(recorded, tree):  # even one on a volume not mounted now
            raise RescueFailed(f"{path} has a linked worktree outside the tree at {recorded}")


def _check_worktrees_found(repos: list[_Repo], tree: Path, moved_from: Path | None) -> None:
    """Refuse when a repository registers a worktree inside the tree the walk did not find.

    The walk skips ``.git`` and rebuilt output, so a worktree placed there would be
    deleted with the tree and its edits never saved.
    """
    found = {_real(r.path) for r in repos if not r.bare}
    for repo in repos:
        admin = repo.git_dir / "worktrees"
        if repo.linked or not _plain_dir(admin):
            continue
        for name in os.listdir(admin):
            recorded = _recorded(admin / name / "gitdir", tree, moved_from)
            if _inside(recorded, tree) and _real(recorded.parent) not in found:
                raise RescueFailed(f"{repo.path} has a worktree at {recorded.parent} not found")


def _check_modules(repos: list[_Repo]) -> None:
    """Refuse when a submodule repository under ``.git/modules`` has no checkout found.

    A deinitialized submodule keeps its repository there, and the sweep's walk never
    enters a git directory, so its commits would not be saved.
    """
    known = {_real(r.git_dir) for r in repos}
    for repo in repos:
        stack = [repo.git_dir / "modules"]  # a linked worktree keeps its own, too
        while stack:
            current = stack.pop()
            if not _plain_dir(current):
                continue
            if os.path.lexists(current / "HEAD") and os.path.lexists(current / "objects"):
                if _real(current) not in known:
                    raise RescueFailed(f"{repo.path} keeps a submodule repository {current} "
                                       "with no checkout")  # fmt: skip
                stack.append(current / "modules")
                continue
            try:
                stack.extend(current / name for name in os.listdir(current))
            except OSError as exc:
                raise RescueFailed(f"could not list {current}: {exc}") from exc


def _tail(proc: subprocess.CompletedProcess[bytes]) -> str:
    """The start of git's stderr, for a log line."""
    return proc.stderr[:300].decode("utf-8", "replace").strip()


def _effective_excludes(
    git: str, git_dir: Path, moved: bool, tree: Path | None = None, old: Path | None = None
) -> list[str]:
    """``-c core.excludesFile=<path>`` with the value git itself would use here.

    Every other call runs with system and global config off, so a file the operator
    ignores everywhere (``.env``) would otherwise be saved as untracked work. This one
    read uses system, global and repository config in git's own order, includes too,
    named against the repository so an ``includeIf "gitdir:..."`` matches; reading
    config runs nothing. A moved tree (*moved*) sits away from the path such a condition
    was written for, so any ``includeIf`` in its config, in any scope, keeps it whole.
    """
    # The gateway's choice of config files is kept; every other GIT_* value is dropped.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith("GIT_") or k.upper() in _CONFIG_FILE_ENV
    }

    def read(*args: str) -> subprocess.CompletedProcess[bytes]:
        try:
            wrapped, spawn_env, cleanup = sandboxed_spawn_argv(
                [git, *_HARDENING, f"--git-dir={git_dir}", "config", *args],
                "strict",
                env=env,
                extra_private_dirs=_WINDOW.get(),
            )
        except RuntimeError as exc:
            raise RescueFailed(f"git cannot run in a sandbox here: {exc}") from exc
        try:
            return run_limited(
                wrapped, cwd=git_dir, env=spawn_env, stdin=subprocess.DEVNULL,
                capture_output=True, timeout=30, check=False,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RescueFailed(f"could not read the git excludes setting: {exc}") from exc
        finally:
            if cleanup:
                with contextlib.suppress(OSError):
                    os.unlink(cleanup)

    if moved:
        # Git resolves an include, a conditional include and a relative path against
        # where the tree is now, and skips an include it cannot open without a word; so
        # a moved tree whose config has any of them is kept whole.
        for key in (r"^includeif\.", r"^include\.path$"):
            found = read("--includes", "--name-only", "--get-regexp", key)
            if found.returncode not in (0, 1):
                raise RescueFailed(
                    f"could not read the git config (exit {found.returncode}): {_tail(found)}"
                )
            if found.stdout.strip():
                raise RescueFailed("the git config includes other files, read for the old path")
    out = read("--includes", "--path", "--get", "core.excludesFile")
    if out.returncode == 1:
        return []  # not set anywhere
    if out.returncode != 0:
        raise RescueFailed(
            f"could not read the git excludes setting (exit {out.returncode}): {_tail(out)}"
        )
    path = os.fsdecode(out.stdout.strip())
    if path and moved:
        if not os.path.isabs(path) or old is None or tree is None:
            raise RescueFailed(f"core.excludesFile {path!r} is relative to the old path")
        path = str(_remap(Path(path), tree, old))  # a file inside the moved tree
    return ["-c", f"core.excludesFile={path}"] if path else []


def _program_overrides(git: str, repo: _Repo) -> list[str]:
    """``-c`` entries that switch off each program the repository's config names by name."""
    out = _run(
        [git, *_HARDENING, f"--git-dir={repo.git_dir}", "config", "--list", "-z"],
        cwd=repo.git_dir,
    )
    overrides: list[str] = []
    for item in out.split(b"\0"):
        # surrogateescape: a name passes back to git byte for byte (os.fsencode).
        key = item.split(b"\n", 1)[0].decode("utf-8", "surrogateescape")
        section, _, rest = key.partition(".")
        name = rest.rpartition(".")[0]
        section = section.lower()
        if section == "hook" and name:
            pairs = [f"hook.{name}.enabled=false", f"hook.{name}.command="]
        elif section in _PROGRAM_KEYS and name:
            pairs = [f"{section}.{name}.{k}=" for k in _PROGRAM_KEYS[section]]
            if section == "filter":
                pairs.append(f"filter.{name}.required=false")
        else:
            continue
        if "=" in name or "\n" in name or "\0" in name:
            raise RescueFailed(f"config names a {section} {name!r} that cannot be switched off")
        for pair in pairs:
            overrides += ["-c", pair]
    return overrides


class _Writer:
    """Files of one staging entry, written through its directory descriptor when possible."""

    def __init__(self, staging: Path, budget: int) -> None:
        self.staging = staging
        self.budget = budget
        self.written: dict[str, int] = {}  #: each entry file and its size
        self._dir_fd: int | None = None
        if os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY"):
            self._dir_fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def open(self, name: str) -> int:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_BINARY", 0)
        if self._dir_fd is not None:
            return os.open(name, flags, 0o600, dir_fd=self._dir_fd)
        if not _plain_dir(self.staging):
            raise RescueFailed(f"{self.staging} is no longer a plain directory")
        return os.open(self.staging / name, flags, 0o600)

    def close(self) -> None:
        if self._dir_fd is not None:
            os.close(self._dir_fd)
            self._dir_fd = None


def _capture_to(writer: _Writer, name: str, argv: list[str], **kwargs: object) -> int:
    """Run git with its stdout in the entry file *name*; return the bytes written."""
    fd = writer.open(name)
    try:
        _run(argv, out=fd, limit=writer.budget, **kwargs)  # type: ignore[arg-type]
        size = os.fstat(fd).st_size
    finally:
        os.close(fd)
    writer.written[name] = size
    writer.budget -= size
    if writer.budget < 0:
        raise RescueFailed("the work is larger than the rescue size cap")
    return size


def _untracked_text(git: list[str], repo: _Repo) -> tuple[list[str], list[str]]:
    """Untracked, not ignored paths of *repo*: (text files and links, binary files skipped)."""
    out = _run([*git, "ls-files", "-z", "--others", "--exclude-standard"], cwd=repo.path)
    text: list[str] = []
    binary: list[str] = []
    git_dirs: dict[Path, bool] = {}

    def in_git_dir(name: str) -> bool:
        """Whether *name* sits in a git directory below the checkout (a bare clone)."""
        parent = (repo.path / name).parent
        while parent != repo.path and repo.path in parent.parents:
            if parent not in git_dirs:
                git_dirs[parent] = os.path.lexists(parent / "HEAD") and (
                    os.path.lexists(parent / "objects") or os.path.lexists(parent / "refs")
                )
            if git_dirs[parent]:
                return True
            parent = parent.parent
        return False

    for raw in out.split(b"\0"):
        if not raw:
            continue
        name = os.fsdecode(raw)
        if name.endswith("/") or in_git_dir(name):
            continue  # a repository nested in this one (its config included): its own record
        path = repo.path / name
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue  # gone since git listed it; the freshness walk sees the write
        except OSError as exc:
            raise RescueFailed(f"could not inspect the untracked file {path}: {exc}") from exc
        if stat.S_ISLNK(info.st_mode):
            text.append(name)
        elif stat.S_ISREG(info.st_mode):
            try:
                with open(path, "rb") as handle:
                    head = handle.read(_TEXT_SNIFF_BYTES)
            except OSError as exc:
                raise RescueFailed(f"could not read the untracked file {path}: {exc}") from exc
            (binary if b"\0" in head else text).append(name)
    return text, binary


def _remote_urls(text) -> dict[str, str]:  # noqa: ANN001 -- _save_repo's git reader
    """Each remote's fetch URL, with any user name and password removed.

    The bundle leaves out what a remote holds; this names the repository to clone.
    """
    urls: dict[str, str] = {}
    listing = text("config", "--includes", "--get-regexp", r"^remote\..*\.url$", ok=(0, 1))
    for line in listing.splitlines():
        key, _, url = line.partition(" ")
        name = key[len("remote.") : -len(".url")]
        if name and name not in urls:
            urls[name] = _without_credentials(url)
    return urls


def _without_credentials(url: str) -> str:
    """*url* without what can be a secret: for HTTP(S) the ``user:password@`` part,
    the query and the fragment; for other ``scheme://`` URLs a password, keeping the
    login name the host may need."""
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url  # a path or `host:path`; the part before `@` there is a login name
    authority, slash, path = rest.partition("/")
    userinfo, at, host = authority.rpartition("@")
    if scheme.lower() in ("http", "https"):
        try:
            parts = urllib.parse.urlsplit(url)
            port = parts.port
        except ValueError:
            return ""  # unparsable: nothing of it is recorded
        name = parts.hostname or ""
        if ":" in name:
            name = f"[{name}]"
        netloc = f"{name}:{port}" if port is not None else name
        return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    login = userinfo.split(":", 1)[0]
    return f"{scheme}://{login}{at}{host}{slash}{path}"


def _save_repo(git_bin: str, repo: _Repo, index: int, writer: _Writer) -> dict[str, object]:
    """Save one repository's work into *writer*; return its manifest record."""
    base = [git_bin, *_HARDENING, f"--git-dir={repo.git_dir}"]
    if not repo.bare:
        base.append(f"--work-tree={repo.path}")
    cwd = repo.git_dir if repo.bare else repo.path
    base += _program_overrides(git_bin, repo)
    configured = _run(
        [*base, "config", "--includes", "--path", "--get", "core.worktree"], cwd=cwd, ok=(0, 1)
    ).strip()
    if not repo.bare and configured:
        # A submodule's git directory names its checkout this way; anything else that is
        # not this checkout means git's own work tree is elsewhere.
        named = _remap(repo.git_dir / os.fsdecode(configured), repo.tree, repo.moved_from)
        if _real(named) != _real(repo.path):
            raise RescueFailed(f"{repo.path} sets core.worktree to {named}")
    base += _effective_excludes(git_bin, repo.git_dir, repo.moved, repo.tree, repo.moved_from)

    def text(*args: str, ok: tuple[int, ...] = (0,)) -> str:
        return _run([*base, *args], cwd=cwd, ok=ok).decode("utf-8", "replace").strip()

    head = text("rev-parse", "-q", "--verify", "HEAD^{commit}", ok=(0, 1)) or None
    if head is not None and not _OBJECT_ID.fullmatch(head):
        raise RescueFailed(f"HEAD of {repo.path} is not an object id")
    branch = text("symbolic-ref", "-q", "--short", "HEAD", ok=(0, 1)) or None
    if repo.bare and text("rev-parse", "--is-bare-repository") != "true":
        # A separate git directory of a checkout elsewhere: its index and work tree
        # are not here to save.
        raise RescueFailed(f"{repo.path} is the git directory of a checkout, not bare")
    from kiro_crew.crewmate_worktree_history import _stores_refs_as_files

    ref_format = text("rev-parse", "--show-ref-format")
    if not _stores_refs_as_files(ref_format):
        # The reflog scan below reads `logs/`; another ref store keeps it elsewhere.
        raise RescueFailed(f"{repo.path} keeps its refs as {ref_format!r}")
    object_format = text("rev-parse", "--show-object-format")
    if object_format not in _EMPTY_TREE:
        raise RescueFailed(f"{repo.path} uses object format {object_format!r}")
    record: dict[str, object] = {
        "path": str(repo.path),
        "kind": "bare" if repo.bare else ("worktree" if repo.linked else "clone"),
        "branch": branch,
        "head": head,
        "remotes": text("remote").split() if not repo.linked else [],
        "remote_urls": _remote_urls(text) if not repo.linked else {},
        "object_format": object_format,
    }
    if repo.linked and any(
        _plain_dir(repo.git_dir / d) and any(os.scandir(repo.git_dir / d))
        for d in ("refs", "logs/refs")
    ):
        # refs/worktree/* live in the worktree's own git dir and go with `worktree remove`.
        raise RescueFailed(f"{repo.path} keeps worktree-private refs")
    if repo.linked:
        record["repository"] = os.path.realpath(repo.common_dir)
        # Deleted with this tree: restore it from its own record in this entry first.
        record["repository_in_this_entry"] = not repo.owner_outside
        # A worktree's branches live in its repository; only a detached HEAD no branch,
        # tag or remote-tracking ref reaches is the worktree's own.
        revs = ["HEAD", "--not", "--branches", "--tags", "--remotes"] if head else []
    else:
        if text("rev-parse", "--is-shallow-repository") == "true":
            raise RescueFailed(f"{repo.path} is a shallow clone, so a bundle may miss parents")
        # `--all` names only the newest stash; an older one lives in the stash reflog.
        stashes = text("rev-list", "--walk-reflogs", "--count", "refs/stash", ok=(0, 128))
        if stashes.isdigit() and int(stashes) > 1:
            raise RescueFailed(f"{repo.path} holds {stashes} stashes, and a bundle keeps one")
        revs = ["--all", "--not", "--remotes"]
    saved = False
    if revs and text("rev-list", "--max-count=1", *revs):
        if not repo.linked and len(text("remote").split()) > 1:
            # Prerequisites could come from several remotes, and a clone of one would not
            # have them all: the bundle carries the whole history instead.
            revs = ["--all"]
            record["bundle_self_contained"] = True
        name = f"{index}.bundle"
        _capture_to(writer, name, [*base, "bundle", "create", "-", *revs], cwd=cwd)
        record["bundle"] = name
        # The bundle lists HEAD only when HEAD itself is one of the saved commits' tips.
        negatives = revs[revs.index("--not") :] if "--not" in revs else []
        record["bundle_has_head"] = bool(
            head and (not negatives or text("rev-list", "--max-count=1", "HEAD", *negatives))
        )
        saved = True
    lost = _reflog_only_tips(base, cwd, repo)
    if lost:
        name = f"{index}.reflog.bundle"
        _bundle_tips(git_bin, base, cwd, repo, lost, writer, name)
        record["reflog_bundle"] = name
        record["reflog_only_commits"] = lost
        saved = True
    if not repo.bare:
        if any(n.startswith("sharedindex.") for n in os.listdir(repo.git_dir)):
            # Reading a split index refreshes the shared file's time, which reads as a write.
            raise RescueFailed(f"{repo.path} uses a split index")
        if text("ls-files", "--unmerged"):
            raise RescueFailed(f"{repo.path} is in the middle of a merge")
        for state in _IN_PROGRESS:
            if os.path.lexists(repo.git_dir / state):
                raise RescueFailed(f"{repo.path} has an operation in progress ({state})")
        listed = _run([*base, "ls-files", "-z", "-v"], cwd=cwd)
        if any(e[:1].islower() or e[:1] == b"S" for e in listed.split(b"\0") if e):
            # The copied index would hide those files' edits from both patches.
            raise RescueFailed(f"{repo.path} marks files assume-unchanged or skip-worktree")
        untracked, binary = _untracked_text(base, repo)
        tracked = {e[2:] for e in listed.split(b"\0") if e}
        tracked_dirs = {t[:i] for t in tracked for i, c in enumerate(t) if c == ord("/")}
        for name in untracked:
            raw = os.fsencode(name)
            parts = raw.split(b"/")
            if raw in tracked_dirs or any(
                b"/".join(parts[:i]) in tracked for i in range(1, len(parts))
            ):
                # A tracked file became a directory, or a tracked directory a file:
                # adding the untracked path to the index would drop the other side.
                raise RescueFailed(f"{repo.path} replaced a tracked path with another kind")
        with tempfile.TemporaryDirectory(
            prefix=_STAGING_PREFIX + "tmp-", dir=_TMP.get()
        ) as scratch:
            index_file = Path(scratch) / "index"
            real_index = repo.git_dir / "index"
            try:
                if stat.S_ISREG(os.lstat(real_index).st_mode):
                    # copy2 keeps the index's own time: git rechecks a file written in the
                    # same tick as the index only when it can compare the two.
                    shutil.copy2(real_index, index_file)
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise RescueFailed(f"could not copy the index of {repo.path}: {exc}") from exc
            if not index_file.exists() and head:
                _run([*base, "read-tree", head], cwd=cwd, index_file=index_file)
            # Every output setting `git apply` depends on is pinned over repository config.
            diff = [*base, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--binary",
                    "--full-index", "--ignore-submodules=dirty", "--submodule=short",
                    "--src-prefix=a/", "--dst-prefix=b/", "--no-relative", "-U3"]  # fmt: skip
            # What is staged, against HEAD; then the work tree against the index, with the
            # untracked text files added intent-to-add. Two patches, so a staged change the
            # work tree later undid is kept too.
            staged = f"{index}.staged.patch"
            staged_size = _capture_to(
                writer,
                staged,
                [*diff, "--cached", head or _EMPTY_TREE[object_format]],
                cwd=cwd,
                index_file=index_file,
            )
            if untracked:
                listing = Path(scratch) / "untracked"
                listing.write_bytes(b"\0".join(os.fsencode(n) for n in untracked))
                # Any object `add` writes goes to a throwaway store, so the tree is not touched.
                objects = Path(scratch) / "objects"
                objects.mkdir()
                _run(
                    [*base, "add", "--intent-to-add", f"--pathspec-from-file={listing}",
                     "--pathspec-file-nul"],
                    cwd=cwd,
                    index_file=index_file,
                    extra_env={
                        "GIT_OBJECT_DIRECTORY": str(objects),
                        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(repo.common_dir / "objects"),
                    },
                )  # fmt: skip
            name = f"{index}.patch"
            size = _capture_to(writer, name, diff, cwd=cwd, index_file=index_file)
        for key, file, written in (("staged_patch", staged, staged_size), ("patch", name, size)):
            if written:
                record[key] = file
                record["patch_base"] = head
                saved = True
            else:
                _unlink_entry_file(writer, file)
        if binary:
            record["untracked_binary_not_saved"] = binary
            saved = True
    record["saved"] = saved
    return record


def _reflog_only_tips(base: list[str], cwd: Path, repo: _Repo) -> list[str]:
    """Commits the reflogs name that no ref or remote-tracking ref reaches.

    A commit made on a detached ``HEAD`` and then left, or a branch tip a reset or a
    force-push replaced, is in no ref, so the main bundle does not carry it; its id is
    still in a reflog. A linked worktree reads only its own ``HEAD`` reflog: its
    repository, and that repository's branch reflogs, stay.
    """
    # Both sides of every entry: a reset's old side can be the only record of a tip.
    logs = repo.git_dir / "logs"
    files = [logs / "HEAD"] if repo.linked else [
        Path(d) / f for d, _dirs, names in os.walk(logs) for f in names
    ]  # fmt: skip
    seen: list[str] = []
    for file in files:
        try:
            if not stat.S_ISREG(os.lstat(file).st_mode):
                continue
            with open(file, "rb") as handle:
                lines = bounded_read(handle, _CAPTURE_LIMIT + 1)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RescueFailed(f"could not read the reflog {file}: {exc}") from exc
        if len(lines) > _CAPTURE_LIMIT:
            raise RescueFailed(f"the reflog {file} is too large to read")
        for line in lines.splitlines():
            for word in line.split(b" ", 2)[:2]:
                sha = word.decode("ascii", "replace")
                if _OBJECT_ID.fullmatch(sha) and sha.strip("0"):
                    seen.append(sha)
    for pseudo in ("ORIG_HEAD",):  # a reset's old tip, even after its reflog entry expired
        try:
            sha = _read_pointer(repo.git_dir / pseudo)
        except RescueFailed:
            continue
        if _OBJECT_ID.fullmatch(sha):
            seen.append(sha)
    seen = list(dict.fromkeys(seen))
    if not seen:
        return []
    refs = ["--all", "--remotes"] if not repo.linked else ["--branches", "--tags", "--remotes"]
    unreached = set(
        _run(
            [*base, "rev-list", "--ignore-missing", *seen, "--not", *refs], cwd=cwd
        ).decode("ascii").split()
    )  # fmt: skip
    return [sha for sha in seen if sha in unreached]


def _bundle_tips(
    git_bin: str,
    base: list[str],
    cwd: Path,
    repo: _Repo,
    tips: list[str],
    writer: _Writer,
    name: str,
) -> None:
    """Bundle *tips* (commit ids no ref names) from a throwaway repository.

    ``git bundle`` lists only refs, so the tips get refs in an empty bare repository
    that borrows this one's objects; nothing is written into this repository.
    """
    remotes = _run(
        [*base, "for-each-ref", "--format=%(objectname)", "refs/remotes"], cwd=cwd
    ).decode("ascii").split()  # fmt: skip
    with tempfile.TemporaryDirectory(prefix=_STAGING_PREFIX + "tmp-", dir=_TMP.get()) as scratch:
        borrow = Path(scratch) / "borrow.git"
        plain = [git_bin, *_HARDENING]
        object_format = _run(
            [*base, "rev-parse", "--show-object-format"], cwd=cwd
        ).decode("ascii").strip()  # fmt: skip
        _run(
            [*plain, "init", "-q", "--bare", f"--object-format={object_format}", str(borrow)],
            cwd=Path(scratch),
        )
        alternates = borrow / "objects" / "info" / "alternates"
        alternates.write_text(str(repo.common_dir / "objects") + "\n", encoding="utf-8")
        here = [*plain, f"--git-dir={borrow}"]
        names = []
        for number, sha in enumerate(tips):
            ref = f"refs/rescued/reflog/{number}"
            _run([*here, "update-ref", ref, sha], cwd=borrow)
            names.append(ref)
        # Several remotes: a clone of one may lack the others' commits, so carry them all.
        several = len(_run([*base, "remote"], cwd=cwd).split()) > 1
        negatives = ["--not", *remotes] if remotes and not several else []
        _capture_to(writer, name, [*here, "bundle", "create", "-", *names, *negatives], cwd=borrow)


def _unlink_entry_file(writer: _Writer, name: str) -> None:
    writer.written.pop(name, None)
    try:
        if writer._dir_fd is not None:
            os.unlink(name, dir_fd=writer._dir_fd)
        else:
            os.unlink(writer.staging / name)
    except OSError:
        pass


_RESTORE = (
    "For each repository: start in a clone of the same remote; with `remotes` empty, in a "
    "new `git init --object-format=<object_format>`; for a linked worktree, in the repository named in `repository` "
    "(restored first from its own record here when `repository_in_this_entry` is true). With "
    "`bundle`: `git fetch <entry>/<bundle> 'refs/*:refs/rescued/*'`, adding "
    "`'HEAD:refs/rescued/HEAD'` when `bundle_has_head` is true. With `reflog_bundle`: "
    "`git fetch <entry>/<reflog_bundle> 'refs/rescued/*:refs/rescued/*'`. With a "
    "`patch_base`: `git checkout <patch_base>` (for a linked worktree, "
    "`git -C <repository> worktree add <new dir> <patch_base>` and work there); with "
    "`patch_base` null, run `git switch --orphan <unused branch>` first (a new `git init` "
    "is already on an empty branch; for a linked worktree, "
    "`git -C <repository> worktree add --orphan <new dir>` and work there). Then `git apply --index <entry>/<staged_patch>` when `staged_patch` is listed, "
    "and `git apply <entry>/<patch>` when `patch` is listed. `git apply` skips a submodule's "
    "commit, so then check out each submodule record's `head` inside that submodule. "
    "Untracked binary files are "
    "listed, not saved; ignored files are not kept."
)


def save_work(
    tree: Path,
    repositories: list[tuple[Path, bool]],
    *,
    rescue_root: Path,
    cap: int,
    tmp_root: Path,
    moved_from: Path | None = None,
) -> Plan:
    """Save the work of every repository in *tree* into a staging entry under *rescue_root*.

    *repositories* lists ``(path, bare)`` as the sweep found them. *moved_from* is where
    the tree was when git recorded its paths (a tree already in the quarantine). Returns a
    :class:`Plan` whose ``staging`` is None when there is nothing to save. Raises
    :class:`RescueFailed`, with nothing left behind, on anything it cannot vouch for.
    """
    if not _confined():
        raise RescueFailed("no OS sandbox here to run git on an agent's repository")
    git_bin = _git_bin()
    repos = [_resolve(path, bare, tree, moved_from) for path, bare in repositories]
    for repo in repos:
        repo.moved, repo.tree, repo.moved_from = moved_from is not None, tree, moved_from
    _check_modules(repos)
    _check_worktrees_found(repos, tree, moved_from)
    plan = Plan(staging=None, repositories=len(repos), window=tree)
    for repo in repos:
        if repo.owner_outside:
            for name in ("index", "HEAD"):
                try:
                    stamp = os.lstat(repo.git_dir / name).st_mtime_ns
                except OSError:
                    stamp = -1
                plan.watched.append((repo.git_dir / name, stamp))
    plan.removals = [(r.common_dir, r.path) for r in repos if r.owner_outside]
    _prepare_root(rescue_root)
    staging = rescue_root / f"{_STAGING_PREFIX}{secrets.token_hex(8)}"
    try:
        os.mkdir(staging, 0o700)
    except OSError as exc:
        raise RescueFailed(f"could not create {staging}: {exc}") from exc
    try:
        writer = _Writer(staging, cap)
        try:
            if platform_compat.is_link_or_junction(tmp_root):
                raise RescueFailed(f"{tmp_root} is a link")
            mkdirs_owner_only(tmp_root)
            _drop_stale_saves(tmp_root)
            private_tmp = tempfile.mkdtemp(prefix="save-", dir=tmp_root)
            token = _TMP.set(private_tmp)
            try:
                with _window(tree, Path(private_tmp)):
                    records = [_save_repo(git_bin, repo, i, writer) for i, repo in enumerate(repos)]
            finally:
                _TMP.reset(token)
                platform_compat.rmtree_force(private_tmp)
                with contextlib.suppress(OSError):
                    os.rmdir(tmp_root)  # only when no other save is using it
            if not any(r["saved"] for r in records):
                discard(Plan(staging))
                return plan
            manifest = {
                "source": str(moved_from or tree),
                "repositories": records,
                "restore": _RESTORE,
            }
            fd = writer.open("manifest.json")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(manifest, handle, indent=2)
                handle.flush()
                writer.written["manifest.json"] = os.fstat(handle.fileno()).st_size
                writer.budget -= writer.written["manifest.json"]
            if writer.budget < 0:
                raise RescueFailed("the work is larger than the rescue size cap")
        finally:
            writer.close()
    except BaseException:
        discard(Plan(staging))
        raise
    plan.staging = staging
    plan.files = dict(writer.written)
    return plan


def _drop_stale_saves(tmp_root: Path) -> None:
    """Remove ``save-*`` directories a save that died left, once nothing wrote them for an hour."""
    now = time.time()
    with contextlib.suppress(OSError):
        for entry in os.scandir(tmp_root):
            path = tmp_root / entry.name
            info = os.lstat(path)
            if (
                entry.name.startswith("save-")
                and stat.S_ISDIR(info.st_mode)
                and not platform_compat.lstat_is_name_surrogate(info)
                and now - info.st_mtime > _STAGING_MAX_AGE_SECONDS
            ):
                platform_compat.rmtree_force(path, expect=(info.st_dev, info.st_ino))


def _prepare_root(rescue_root: Path) -> None:
    if platform_compat.is_link_or_junction(rescue_root):
        raise RescueFailed(f"{rescue_root} is a link")
    try:
        mkdirs_owner_only(rescue_root)
    except OSError as exc:
        raise RescueFailed(f"could not create {rescue_root}: {exc}") from exc
    if not _plain_dir(rescue_root):
        raise RescueFailed(f"{rescue_root} is not a plain directory")


def still_fresh(plan: Plan) -> bool:
    """Whether the git state outside the tree that *plan* read is unchanged since then."""
    for path, before in plan.watched:
        try:
            now = os.lstat(path).st_mtime_ns
        except OSError:
            now = -1
        if now != before:
            return False
    return True


def remove_worktrees(plan: Plan, *, repair: bool) -> None:
    """``git worktree remove`` each linked worktree of *plan* through its own repository.

    *repair* first points the repository back at the worktree's current path (a tree
    that was moved into the quarantine). Raises :class:`RescueFailed` when git fails.
    """
    if not plan.removals:
        return
    git_bin = _git_bin()
    with _window(*([plan.window] if plan.window else [])):
        for common, worktree in plan.removals:
            base = [git_bin, *_HARDENING, f"--git-dir={common}", "worktree"]
            if repair:
                _run([*base, "repair", str(worktree)], cwd=common)
            _run([*base, "remove", "--force", "--force", str(worktree)], cwd=common)


def publish(plan: Plan, rescue_root: Path, name: str, now: float) -> Path | None:
    """Give the staging entry its final name ``<UTC time>-<name>``; None when nothing was saved."""
    if plan.staging is None:
        return None
    stamp = time.strftime(_STAMP, time.gmtime(now))
    target = rescue_root / f"{stamp}-{name}"
    suffix = 1
    while os.path.lexists(target):
        target = rescue_root / f"{stamp}-{name}.{suffix}"
        suffix += 1
    try:
        # The entry is in a folder agents can write: each file the save wrote must
        # still be there, whole, and durable before the caller deletes the only other
        # copy -- then the entry's directory, then its name in the rescue root.
        for file, size in plan.files.items():
            fd = os.open(
                plan.staging / file,
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0)  # a FIFO planted here must not park the sweep
                | getattr(os, "O_BINARY", 0),
            )
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                    raise RescueFailed(f"{plan.staging / file} changed after it was saved")
                os.fsync(fd)
            finally:
                os.close(fd)
        fsync_dir(plan.staging)
        rename_with_retry(plan.staging, target)
        fsync_dir(rescue_root)
        fsync_dir(rescue_root.parent)  # the first save created the rescue folder itself
    except OSError as exc:
        raise RescueFailed(f"could not move {plan.staging} to {target}: {exc}") from exc
    plan.staging = None
    return target


def finish(
    tree: Path,
    plan: Plan,
    name: str,
    now: float,
    root: Path,
    *,
    repair: bool,
    failures: list[str] | None = None,
) -> Literal["deleted", "kept", "partial"]:
    """Publish the saved work, remove the linked worktrees, then delete *tree*.

    The work is published first, so nothing after it can lose it. ``"kept"`` (logged)
    when the work could not be published or a worktree could not be removed: the caller
    keeps the tree whole. ``"partial"`` when the delete left part of the tree.
    *root* is the rescue folder. *failures* is the delete's (``rmtree_force``): a list
    collects what it could not remove instead of a WARNING line.
    """
    try:
        target = publish(plan, root, name, now)
    except RescueFailed as exc:
        discard(plan)
        logger.warning(
            "agent-scratch: could not save only the work of %s (%s); keeping it whole", tree, exc
        )
        return "kept"
    try:
        remove_worktrees(plan, repair=repair)
    except (RescueFailed, OSError) as exc:
        logger.warning(
            "agent-scratch: saved the work of %s to %s, but kept it whole: %s", tree, target, exc
        )
        return "kept"
    if not platform_compat.rmtree_force(tree, failures=failures):
        return "partial"
    if target is None:
        logger.warning(
            "agent-scratch: deleted %s: its %d git repositor%s held no unpushed or uncommitted work",
            tree,
            plan.repositories,
            "y" if plan.repositories == 1 else "ies",
        )
    else:
        expires = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now + RESCUE_TTL_SECONDS))
        logger.warning(
            "agent-scratch: saved the unpushed and uncommitted work of %s to %s and deleted "
            "the rest; it is deleted after %s, or sooner when %s passes its size cap",
            tree,
            target,
            expires,
            root,
        )
    return "deleted"


def discard(plan: Plan) -> None:
    """Remove *plan*'s staging entry, if any."""
    if plan.staging is not None and _plain_dir(plan.staging):
        platform_compat.rmtree_force(plan.staging)
    plan.staging = None


def _size(path: Path) -> int:
    """Bytes of the regular files under *path* (lstat, links never followed)."""
    if not _plain_dir(path):
        return 0  # a link planted in the agent-writable rescue folder: not walked
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            for entry in os.scandir(current):
                info = os.lstat(entry.path)
                if stat.S_ISDIR(info.st_mode) and not platform_compat.lstat_is_name_surrogate(info):
                    stack.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode):
                    total += info.st_size
        except OSError:
            continue
    return total


def _saved_at(name: str) -> float | None:
    match = _ENTRY_NAME.fullmatch(name)
    if match is None:
        return None
    try:
        return float(calendar.timegm(time.strptime(match.group(1), _STAMP)))
    except ValueError:
        return None


def saved_this_sweep(rescue_root: Path, now: float) -> int:
    """Bytes of the entries the sweep that runs at *now* has saved so far."""
    stamp = time.strftime(_STAMP, time.gmtime(now))
    if not _plain_dir(rescue_root):
        return 0
    try:
        names = [e.name for e in os.scandir(rescue_root)]
    except OSError:
        return 0
    return sum(_size(rescue_root / n) for n in names if n.startswith(stamp + "-"))


def enforce_limits(rescue_root: Path, now: float, cap: int) -> int:
    """Delete expired entries, then the oldest ones while the total is over *cap*.

    Only plain directories named ``<UTC time>-<name>`` are judged and counted; a staging
    entry older than :data:`_STAGING_MAX_AGE_SECONDS` is removed too (a crashed save).
    Anything else is left alone and not counted. An entry this sweep (*now*) saved is
    never evicted for space: its tree is already gone, and each save in one sweep was
    held to what the earlier ones left of the cap. Returns the number of entries deleted.
    """
    if platform_compat.is_link_or_junction(rescue_root) or not _plain_dir(rescue_root):
        return 0
    try:
        entries = list(os.scandir(rescue_root))
    except OSError:
        return 0
    judged: list[tuple[float, Path, int, tuple[int, int]]] = []
    total = 0
    deleted = 0
    for entry in entries:
        path = rescue_root / entry.name  # name-composed: cannot escape the root
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(info.st_mode) or platform_compat.lstat_is_name_surrogate(info):
            continue
        if entry.name.startswith(_STAGING_PREFIX):
            if now - info.st_mtime > _STAGING_MAX_AGE_SECONDS:
                platform_compat.rmtree_force(path, expect=(info.st_dev, info.st_ino))
            continue
        saved_at = _saved_at(entry.name)
        if saved_at is None:
            continue
        size = _size(path)
        if now - saved_at >= RESCUE_TTL_SECONDS:
            if platform_compat.rmtree_force(path, expect=(info.st_dev, info.st_ino)):
                logger.warning("agent-scratch: deleted %s, whose rescue time expired", path)
                deleted += 1
                continue
        judged.append((saved_at, path, size, (info.st_dev, info.st_ino)))
        total += size
    this_sweep = float(calendar.timegm(time.gmtime(now)))
    for saved, path, size, identity in sorted(judged):
        if total <= cap:
            break
        if saved >= this_sweep:
            continue
        if platform_compat.rmtree_force(path, expect=identity):
            logger.warning(
                "agent-scratch: deleted %s to keep %s under its %d GB cap",
                path,
                rescue_root,
                cap // 1024**3,
            )
            total -= size
            deleted += 1
    return deleted
