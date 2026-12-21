"""Git upkeep with no host authority: config-hook names and orphaned temporary packs.

Ported from Kiro Crew's ``kiro_crew.git_config_hooks`` (the listing and its default
runner) and ``kiro_crew.git_tmp_packs``. Standard library only.

**Config hooks.** Git 2.54 and later run a hook a repository names in its config
(``hook.<name>.command``), and ``core.hooksPath`` does not reach it. A repository's
``.git/config`` is written by whoever edits the tree, so a git call over a tree an agent
writes would run that command. There is no switch that turns them all off, so each call
first lists the names git will see (the repository's, every scope and include, and each
initialized submodule's, recursively) and disables each one by name, then pins
submodule recursion off. The listing runs with the git and environment of the real call
and is REFUSED (:class:`GitHookScanError`) rather than read as "no hooks" when it
cannot be completed.

:func:`git_hook_disable_args_unsandboxed` runs the listing in THIS process, for a git
call this process runs itself. A caller whose real git call runs inside an OS sandbox
must list the names inside the same sandbox, or the listing can read what the call
cannot: pass :func:`config_hook_disable_args` a *runner* that wraps each listing git
the way the real call is wrapped. Kiro Crew's backend SDK ``git_hook_disable_args`` is
that runner for its own sandbox.

**Temporary packs.** A fetch killed before its pack arrives whole leaves
``objects/pack/tmp_pack_*`` behind and git never goes back for it.
:func:`reap_stale_tmp_packs` removes the regular files of that name older than ten
minutes, twice the longest fetch bound Kiro Crew runs, so a pack a live fetch is still
writing (touched continuously) is never taken. It spawns no git, follows no link and
never raises.
"""

from __future__ import annotations

import asyncio
import os
import stat
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from ._native import IS_WINDOWS
from .processes import run_killing_tree_on_timeout

__all__ = [
    "GitHookScanError",
    "TMP_PACK_MAX_AGE_S",
    "config_hook_disable_args",
    "git_hook_disable_args_unsandboxed",
    "git_hook_disable_args_unsandboxed_async",
    "reap_stale_tmp_packs",
]

#: More names than this is refused rather than passed on: no real setup has this many, and each
#: one costs two argv entries.
_MAX_HOOK_NAMES = 256

#: Individual names longer than this (UTF-8 bytes) cannot be passed as ``-c`` arguments without
#: risking E2BIG. Reject them early.
_MAX_HOOK_NAME_BYTES = 512

#: Ceiling on how many repositories (superproject's submodules, their submodules, ...) the walk
#: scans. A pathological nest cannot turn one git call into unbounded scan subprocesses.
_MAX_SUBMODULE_REPOS = 256

_SCAN_TIMEOUT_SECS = 10

#: Bytes of a refused listing's stderr kept on :class:`ConfigHookScanError` for a caller that
#: reads git's reason. git writes one report in at most 4096 bytes and the report it dies on is
#: last, so the end of the stream is kept and twice that keeps git's final report whole.
_SCAN_STDERR_LIMIT = 8192

#: Stop git from spawning a child git in a submodule gitdir we did NOT scan by name: a recursive
#: fetch/checkout would otherwise read a submodule's config (including a deinitialized
#: submodule's gitdir, which has no working tree and so is invisible to the by-name scan) and
#: run its hooks. ``push.recurseSubmodules`` is pinned at the auto_improvement site. Placed
#: before the subcommand like the hook-disable flags. ``diff.ignoreSubmodules`` is deliberately
#: NOT pinned (overridable per submodule, and it would blind status to real changes).
_SUBMODULE_RECURSION_PINS = ["-c", "submodule.recurse=false", "-c", "fetch.recurseSubmodules=false"]

#: The tree-killing ``run``, bound once so a caller's stand-in for ``subprocess.run``
#: does not answer the listing. On Windows the stdlib's timeout kills only Git for
#: Windows' ``cmd\\git.exe`` launcher and then waits, unbounded, for the real git.
_run = run_killing_tree_on_timeout

#: Runs one scan git argv and returns ``(returncode, stdout, stderr)``. May raise
#: ``FileNotFoundError`` (git absent), ``RuntimeError`` (sandbox could not confine the spawn),
#: :class:`ConfigHookScanError` (the sandbox launcher did not start git), or another
#: ``OSError``/``subprocess.SubprocessError``.
_ScanRunner = Callable[[list[str]], "tuple[int, bytes, bytes]"]


class ConfigHookScanError(RuntimeError):
    """The hook names could not be listed safely, so the git call must not run.

    ``str(exc)`` is the short form callers show. When the scan's spawn ran and refused the
    listing, ``git_stderr`` is that spawn's own stderr (its last :data:`_SCAN_STDERR_LIMIT`
    bytes), what the real call's would have said: git's when the scan's git refused the listing
    (the same git over the same repository, so it says why the repository could not be opened),
    and the sandbox launcher's when the launcher did not start the scan's git. It is ``None`` for
    every other refusal.
    """

    def __init__(self, message: str, *, git_stderr: str | None = None) -> None:
        super().__init__(message)
        self.git_stderr = git_stderr


def _add_hook_name(name: str, names: list[str], seen: set[str]) -> None:
    """Validate one hook name and append it (deduping via ``seen``).

    One home for the ``=``, byte-length and count rules the superproject and submodule scans
    share. Raises :class:`ConfigHookScanError` for a name that could not be disabled safely.
    """
    if name in seen:
        return
    if "=" in name:
        raise ConfigHookScanError(
            f"git hook name {name[:80]!r} contains '=' and cannot be disabled"
        )
    name_bytes = name.encode("utf-8", "surrogateescape")
    if len(name_bytes) > _MAX_HOOK_NAME_BYTES:
        raise ConfigHookScanError(
            f"git hook name is {len(name_bytes)} bytes (limit {_MAX_HOOK_NAME_BYTES})"
        )
    seen.add(name)
    names.append(name)
    if len(names) > _MAX_HOOK_NAMES:
        raise ConfigHookScanError(
            f"git config defines {len(names)} hook names (limit {_MAX_HOOK_NAMES})"
        )


#: The variables that make git read one named repository's config wherever it runs.
_REPOSITORY_SELECTING_VARS = ("GIT_DIR", "GIT_COMMON_DIR")

#: ``git config`` alone reads the file this names in place of every scope, and no other
#: git command reads it: a listing that honoured it would miss the hooks the real call runs.
_CONFIG_ONLY_FILE_VAR = "GIT_CONFIG"


def _default_runner(env: Mapping[str, str] | None) -> _ScanRunner:
    """A runner that spawns git directly, for callers whose real call is unsandboxed.

    It runs with *env* (this process's environment for ``None``) less
    :data:`_CONFIG_ONLY_FILE_VAR`, so the listing reads the scopes the real call reads.
    """
    env_dict = dict(env if env is not None else os.environ)
    env_dict.pop(_CONFIG_ONLY_FILE_VAR, None)

    def run(argv: list[str]) -> tuple[int, bytes, bytes]:
        proc = _run(
            argv,
            env=env_dict,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_SCAN_TIMEOUT_SECS,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    return run


def _add_names_from_config_output(out: bytes, names: list[str], seen: set[str]) -> None:
    """Parse ``config -z --name-only --get-regexp ^hook.`` output and add each hook name."""
    for raw in out.split(b"\0"):
        key = raw.decode("utf-8", "surrogateescape")  # surrogateescape: non-UTF-8 round-trips
        if not key.startswith("hook."):
            continue
        rest = key[len("hook.") :]
        if "." not in rest:
            continue  # `hook.jobs`: a setting, not a named hook
        _add_hook_name(rest[: rest.rindex(".")], names, seen)


def _submodule_hook_names(
    cwd: str | os.PathLike[str],
    git: str,
    run: _ScanRunner,
    names: list[str],
    seen: set[str],
    *,
    repository_selected: bool = False,
) -> None:
    """Add the hook names of every INITIALIZED gitlinked submodule reachable from ``cwd``.

    Recursive (a submodule of a submodule too). Each submodule is scanned by running git IN its
    own working tree (``git -C <dir> config``), covering absorbed and non-absorbed layouts alike.
    A submodule with no checked-out working tree, or any git error running IN it, is skipped: no
    child git runs there on ``status``/``diff``, so there is nothing to disable (a recursive
    fetch/checkout, which could reach a deinitialized gitdir, is pinned off separately). The walk
    bounds the repositories RETAINED (scanned + pending) by :data:`_MAX_SUBMODULE_REPOS`,
    deduping and cycle-guarding by real path, and RAISES rather than returning a partial list
    when the bound (or a name rule) is exceeded.

    *repository_selected*: the scan's environment names a repository (``GIT_DIR`` or
    ``GIT_COMMON_DIR``). Git clears those for its own submodule children, but a scan run
    in the submodule under them reads the superproject's config instead, so a checked-out
    submodule is then refused rather than listed wrong.
    """

    def _exec(argv: list[str]) -> tuple[int, bytes, bytes] | None:
        # Best-effort below the superproject: a submodule we cannot run git in is one no child
        # runs in either. A sandboxed runner whose launcher did not start git raises
        # ConfigHookScanError, which propagates: that scan says nothing about the submodule,
        # and the real call's own git may still run there.
        try:
            return run(argv)
        except ConfigHookScanError:
            raise
        except subprocess.TimeoutExpired as exc:
            # git started there and did not answer in time: the real call's git can run
            # there too, so a missing answer is a refusal, never "no hooks".
            raise ConfigHookScanError(f"git hook listing timed out in {argv[2]!r}") from exc
        except (OSError, subprocess.SubprocessError, RuntimeError):
            return None

    top = _exec(
        [git, "-C", os.fspath(cwd), "-c", "core.fsmonitor=false", "rev-parse", "--show-toplevel"]
    )
    if top is None or top[0] != 0:
        return
    # Strip only git's terminating newline, not real whitespace: a work tree whose own path ends
    # in a space must still resolve, or its submodules are silently dropped.
    toplevel = top[1].decode("utf-8", "surrogateescape").removesuffix("\n")
    if not toplevel:
        return

    seen_repos: set[str] = {os.path.realpath(toplevel)}
    stack: list[str] = [toplevel]
    while stack:
        repo_dir = stack.pop()
        listed = _exec([git, "-C", repo_dir, "-c", "core.fsmonitor=false", "ls-files", "-s", "-z"])
        if listed is None or listed[0] != 0:
            continue
        for entry in listed[1].split(b"\0"):
            if not entry.startswith(b"160000 "):
                continue  # only gitlinks (submodules)
            tab = entry.find(b"\t")  # format: "<mode> <oid> <stage>\t<path>"
            if tab == -1:
                continue
            rel = entry[tab + 1 :].decode("utf-8", "surrogateescape")
            sub_dir = os.path.join(repo_dir, rel)
            sub_real = os.path.realpath(sub_dir)
            if sub_real in seen_repos:
                continue  # already scanned/queued (dedupe), or a cycle back to an ancestor
            if repository_selected and os.path.lexists(os.path.join(sub_dir, ".git")):
                raise ConfigHookScanError(
                    f"the environment selects one git repository, so the hooks of the "
                    f"submodule at {rel!r} cannot be listed"
                )
            if len(seen_repos) >= _MAX_SUBMODULE_REPOS:
                raise ConfigHookScanError(
                    f"git config spans more than {_MAX_SUBMODULE_REPOS} nested repositories"
                )
            seen_repos.add(sub_real)
            cfg = _exec(
                [
                    git,
                    "-C",
                    sub_dir,
                    "config",
                    "--includes",
                    "-z",
                    "--name-only",
                    "--get-regexp",
                    r"^hook\.",
                ]
            )
            if cfg is None:
                continue  # cannot run git in this submodule -> no child runs there either
            if cfg[0] not in (0, 1):
                continue
            _add_names_from_config_output(cfg[1], names, seen)
            stack.append(sub_dir)  # recurse: this submodule can itself contain gitlinks


def config_hook_names(
    cwd: str | os.PathLike[str],
    *,
    git: str = "git",
    env: Mapping[str, str] | None = None,
    runner: _ScanRunner | None = None,
) -> list[str]:
    """Every ``hook.<name>.*`` name git would read: the superproject (all scopes/includes) plus
    every initialized gitlinked submodule, recursively.

    ``git`` and ``env`` should be what the real call uses. ``runner`` executes each scan git
    argv; the default spawns git directly. A ``cwd`` that is not a directory, or a ``git`` that
    cannot be found, returns ``[]``. Raises :class:`ConfigHookScanError` when the listing fails,
    a name contains ``=``, a name exceeds :data:`_MAX_HOOK_NAME_BYTES`, there are more than
    :data:`_MAX_HOOK_NAMES` names, or more than :data:`_MAX_SUBMODULE_REPOS` repositories; a
    runner's own spawn failure propagates unchanged for the caller to map like its real call.
    """
    if not os.path.isdir(cwd):
        return []
    run = runner if runner is not None else _default_runner(env)
    argv = [
        git,
        "-C",
        os.fspath(cwd),
        "-c",
        "core.fsmonitor=false",
        "config",
        "-z",
        "--name-only",
        "--get-regexp",
        r"^hook\.",
    ]
    try:
        rc, out, err = run(argv)
    except FileNotFoundError:
        return []  # the real call spawns the same name and cannot run either
    except (OSError, subprocess.SubprocessError) as exc:
        raise ConfigHookScanError(f"could not list git hook config: {exc}") from exc
    if rc not in (0, 1):  # 0 found, 1 no match; anything else is an unreadable config
        tail = err.decode("utf-8", "replace").strip()[-200:]
        raise ConfigHookScanError(
            f"could not list git hook config ({rc}): {tail}",
            git_stderr=err[-_SCAN_STDERR_LIMIT:].decode("utf-8", "replace"),
        )
    names: list[str] = []
    seen: set[str] = set()
    _add_names_from_config_output(out, names, seen)
    scan_env = env if env is not None else os.environ
    selected = any(scan_env.get(name) for name in _REPOSITORY_SELECTING_VARS)
    _submodule_hook_names(cwd, git, run, names, seen, repository_selected=selected)
    return names


def _disable_args_for_names(names: list[str]) -> list[str]:
    """Hook-disable flags for ``names`` followed by the submodule-recursion pins."""
    args: list[str] = []
    for name in names:
        args += ["-c", f"hook.{name}.enabled=false"]
    args += _SUBMODULE_RECURSION_PINS
    return args


def config_hook_disable_args(
    cwd: str | os.PathLike[str],
    *,
    git: str = "git",
    env: Mapping[str, str] | None = None,
    runner: _ScanRunner | None = None,
) -> list[str]:
    """Argv entries to place before the subcommand: ``-c hook.<name>.enabled=false`` for each
    hook (superproject and initialized submodules), then the submodule-recursion pins. Raises
    like :func:`config_hook_names`.
    """
    return _disable_args_for_names(config_hook_names(cwd, git=git, env=env, runner=runner))


#: The name core's listing class has. One class, re-exported by the backend SDK.
GitHookScanError = ConfigHookScanError


def _checked_git(git: str | os.PathLike[str] | None) -> str:
    """The program the listing runs: ``git`` by name for ``None``, else *git* checked.

    *git* must be a ``str`` or ``os.PathLike`` (``TypeError`` otherwise) naming, by an
    absolute path, an existing regular file this process may execute (``ValueError``
    otherwise). The path is passed on as given, so the listing runs the spelling the
    real call runs. It stats the path, so it blocks.
    """
    if git is None:
        return "git"
    if not isinstance(git, (str, os.PathLike)):
        raise TypeError(f"git must be a str or os.PathLike path, not {type(git).__name__}")
    path = os.fspath(git)
    if not isinstance(path, str) or not path or "\x00" in path or not os.path.isabs(path):
        raise ValueError("git must be the absolute path of an executable file")
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        raise ValueError(f"git names no file this process can reach: {path}") from None
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
        raise ValueError(f"git is not a regular executable file: {path}")
    return path


def git_hook_disable_args_unsandboxed(
    cwd: str | os.PathLike[str],
    *,
    env: Mapping[str, str] | None = None,
    git: str | os.PathLike[str] | None = None,
) -> list[str]:
    """The ``-c`` entries that turn off every config-defined hook git sees in *cwd*.

    Each listing git runs in this process with *env* (this process's environment when
    ``None``); use it only for a git call this process runs itself, and pass that
    call's *env* and *git*. The answer is one ``-c hook.<name>.enabled=false`` per name
    git lists, then the pins that stop submodule recursion; put them before the
    subcommand. It is the pins alone when *cwd* is not a directory or the program
    cannot be found, where the real call cannot run either. Raises
    :class:`GitHookScanError` when the names cannot be listed safely (git refused the
    listing or did not answer in time, a name cannot be passed as an override, or there
    are more than 256 names or 256 submodule repositories): refuse the git call then.

    *git* ``None`` runs ``git`` by name; anything but the absolute path of an existing
    regular executable file raises ``ValueError`` (``TypeError`` for a value that is no
    path) before a git starts. It blocks on git, so call it off the event loop, or use
    :func:`git_hook_disable_args_unsandboxed_async`.
    """
    program = _checked_git(git)
    return config_hook_disable_args(cwd, git=program, env=env)


async def git_hook_disable_args_unsandboxed_async(
    cwd: str | os.PathLike[str],
    *,
    env: Mapping[str, str] | None = None,
    git: str | os.PathLike[str] | None = None,
) -> list[str]:
    """:func:`git_hook_disable_args_unsandboxed` on a worker thread, for an event loop."""
    return await asyncio.to_thread(git_hook_disable_args_unsandboxed, cwd, env=env, git=git)


# ── temporary packs ──

#: What git names an in-progress received pack (see ``index-pack``/``unpack
#: -objects`` in git's own sources; only ``index-pack`` writes this one).
TMP_PACK_PREFIX = "tmp_pack_"

#: A ``tmp_pack_*`` older than this is orphaned. Twice the largest total-time
#: bound any CALLING fetch runs under (``clone_setup._run``'s 300s and the update
#: check's 300s; the other bounded callers run 60-120s) — see the module docstring for why the number
#: is the safety argument, not bookkeeping.
TMP_PACK_MAX_AGE_S = 600.0


def _pack_dirs(clone: Path) -> list[Path]:
    """Every ``objects/pack`` directory *clone* could hold a temp pack in.

    Resolved from the filesystem, not by spawning ``git rev-parse --git-path``:
    the layouts that matter here are fixed (plain checkout, bare repo, linked
    worktree whose ``.git`` is a gitfile pointing at a per-worktree gitdir that
    shares the common object store). Nonexistent candidates are dropped;
    anything weirder than these three simply yields no reaping this call, which
    is the correct failure mode for a janitor.
    """
    candidates: list[Path] = []
    dot_git = clone / ".git"
    if not dot_git.exists():
        # Bare repo only. A checkout's own ``objects/pack`` is project data,
        # so this branch runs only when there is no ``.git`` and the folder
        # carries a bare repo's own metadata.
        if _looks_bare(clone):
            candidates.append(clone / "objects" / "pack")
    elif dot_git.is_dir():
        candidates.append(dot_git / "objects" / "pack")
    elif dot_git.is_file():
        gitdir = _gitfile_target(dot_git, clone)
        if gitdir is not None:
            candidates.append(gitdir / "objects" / "pack")
            common = _commondir_target(gitdir)
            if common is not None:
                # A linked worktree's gitdir holds no objects: they live in the
                # common dir, and that is where its fetches write temp packs.
                candidates.append(common / "objects" / "pack")
    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        # ``..`` after a linked folder is the link target's parent, which only the file
        # system knows: such a path is resolved, never collapsed as text.
        if not os.path.isdir(candidate):
            continue  # the file system cannot reach it (a missing folder before ``..`` too)
        target = os.path.realpath(candidate) if ".." in candidate.parts else str(candidate)
        identity = os.path.realpath(target)
        if identity in seen:
            continue
        seen.add(identity)
        unique.append(Path(target))
    return unique


#: What a ``.git`` file starts with, space included, as git requires it.
_GITFILE_PREFIX = "gitdir: "


def _looks_bare(repo: Path) -> bool:
    """True when *repo* holds a bare repo's own files: ``HEAD``, ``config``, ``refs/``, ``objects/``."""
    try:
        return (
            (repo / "HEAD").is_file()
            and (repo / "config").is_file()
            and (repo / "refs").is_dir()
            and (repo / "objects").is_dir()
        )
    except OSError:
        return False


def _git_pointer_text(path: Path) -> str | None:
    """A ``.git`` file's or a ``commondir`` file's text as git reads it, or None.

    Git trims only the trailing line terminators, never other whitespace: a directory
    whose name starts or ends with a space is named with that space, and stripping it
    would point the reaper at another directory.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    # The bytes as the file system has them: a name that is not UTF-8 round-trips.
    return os.fsdecode(raw.rstrip(b"\r\n"))


def _gitfile_target(dot_git: Path, clone: Path) -> Path | None:
    """The gitdir a ``.git`` FILE points at (``gitdir: <path>``, git's exact prefix), or None."""
    text = _git_pointer_text(dot_git)
    if text is None or not text.startswith(_GITFILE_PREFIX):
        return None
    named = text[len(_GITFILE_PREFIX) :]
    if not named:
        return None  # git refuses an empty pointer; Path("") would be the checkout itself
    target = Path(named)
    if not target.is_absolute():
        target = clone / target
    return target


def _commondir_target(gitdir: Path) -> Path | None:
    """The common dir a linked worktree's ``commondir`` file names, or None."""
    common = _git_pointer_text(gitdir / "commondir")
    if not common:
        return None
    target = Path(common)
    if not target.is_absolute():
        target = gitdir / target
    return target


def reap_stale_tmp_packs(
    clone: str | os.PathLike,
    *,
    max_age_s: float = TMP_PACK_MAX_AGE_S,
    now: float | None = None,
) -> list[str]:
    """Unlink every stale ``tmp_pack_*`` under *clone*'s object store.

    Best-effort and silent by design — see the module docstring for the safety
    argument behind :data:`TMP_PACK_MAX_AGE_S`. Returns the absolute paths it
    reaped, so a test can assert the work without this module ever logging.
    """
    if now is None:
        now = time.time()
    reaped: list[str] = []
    for pack_dir in _pack_dirs(Path(clone)):
        try:
            entries = list(os.scandir(pack_dir))
        except OSError:
            continue
        for entry in entries:
            if not entry.name.startswith(TMP_PACK_PREFIX):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                age = now - entry.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue  # vanished / unreadable mid-scan: skip, never raise
            if age < max_age_s:
                continue  # possibly still in flight — the threshold is the guard
            try:
                _unlink_tmp_pack(entry.path)
            except OSError:
                continue  # gone already, or a live process still holds it open
            reaped.append(entry.path)
    return reaped


def _unlink_tmp_pack(path: str) -> None:
    """Unlink *path*, clearing a read-only attribute and retrying once if refused.

    Git for Windows writes ``tmp_pack_*`` read-only, and Windows refuses to unlink
    a read-only file. The chmod runs only there, on Windows: on POSIX a refused unlink
    is the directory's permission, which no chmod of the file changes, so the file's
    mode is left as it was. A file a live process holds open still fails the retry,
    and the caller swallows that.
    """
    try:
        os.unlink(path)
    except PermissionError:
        if not IS_WINDOWS:
            raise
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)
