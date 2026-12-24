"""Each crewmate works in a git worktree of its own.

Two crewmates handed the same repository must not share a working tree or a
checked-out branch: one would commit the other's edits, or land a commit on the
branch the other has checked out. The gateway does only the three things a
model cannot do for itself here:

* give each crewmate one worktree per repository (:func:`ensure`), at
  ``<crewmate workspace>/worktrees/<crewmate-slug>/<repo>-<hash>``
  (:func:`path_for`), on its own branch ``<prefix><crewmate-slug>/<repo>``
  (:func:`branch_for`; the prefix is ``agent.member_branch_prefix``, ``crew/``
  unless set), cut from the repository's default branch the first time and
  reused, as it is, after that; a repository the edition works in place
  (``AgentRuntime.works_in_place``) gets none, so the worker's project stays put;
  a repository the edition lays out per worker
  (``AgentRuntime.worker_worktree_subpath``) gives each worker its own worktree
  under ``<crewmate workspace>/worktrees/<crewmate-slug>/workers/<worker>/``
  (:func:`worker_path_for`), on ``<prefix><crewmate-slug>/<worker>/<repo>``
  (:func:`worker_branch_for`), and the edition sets up each new worktree
  (``AgentRuntime.prepare_worktree``);
* point the worker's ``slot.project`` at it at the start of each turn
  (:mod:`kiro_crew.dashboard.crewmate_worktree_scope`), with the repository's
  ``aws.project_profiles`` binding still applying there (:func:`source_path`);
* remove a crewmate's worktrees when the crewmate is removed
  (:func:`remove_crewmate_worktrees`), and a worker's own ones when its session is
  closed (:func:`remove_worker_worktrees`): only one :func:`is_provably_disposable`
  clears is removed, every other is kept and reported, the branch always stays,
  the repository's own checkout is never touched, and the edition tidies up after
  each one removed (``AgentRuntime.release_worktree``).

The module also makes the worktree an isolated ``spawn_run`` worker runs in
(``isolate: "worktree"``, :func:`make_run_worktree`): detached at the HEAD of the
checkout the task's ``cwd`` is in, BESIDE the repository as
``<parent>/<repo>-wt-<run id>`` and only under an allowed root of
``agent.subagent_cwd_allowed_roots``; and removes it once the run's retention
ends, only while it is clean (:func:`remove_run_worktree`). :func:`source_path`
maps such a worktree back to the repository too, so a binding there still applies.

Everything else is the worker's own git work, asked for in its prompt
(``worker.principles``): further branches under its prefix, rebasing onto the
default branch when it needs that branch's changes, checking before it pushes.

Every git call goes through the follow-up card's sandboxed runner
(:mod:`kiro_crew.dashboard.handlers.worktree`) with its repo-code guards: no
hooks, no fsmonitor, and a repository declaring a checkout filter is refused.
The folder a worktree goes in sits in the agent-writable workspace, so the
gateway makes (and, after a failed add, removes) it only through no-follow
descriptors. On a platform that cannot pin a tree walk (Windows), where that
descriptor-bound removal refuses, the empty half-made folder is instead removed
by a guarded ``os.rmdir`` of that same folder while it is still the one this
lookup made. All functions here block; callers run them off the event loop.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import stat
import subprocess
import threading
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any

from kiro_crew.platform_compat_links import (
    is_link_or_junction,
    strip_extended_length_prefix,
    unlink_link_or_junction,
)
from kiro_crew.subprocess_utf8 import utf8_path_stdout

logger = logging.getLogger(__name__)

#: The folder under a crewmate's workspace that holds its worktrees.
WORKTREES_DIR = "worktrees"
#: The folder under a crewmate's worktrees that holds one folder per worker with its own worktrees.
WORKERS_DIR = "workers"
#: Most folder names an edition's per-worker layout may give (``worker_worktree_subpath``).
_MAX_SUBPATH = 3
#: Every crewmate branch starts with this unless ``agent.member_branch_prefix`` names another.
BRANCH_PREFIX = "crew/"

# An absolute or home-relative path inside free text: a worker's brief.
_PATH_RE = re.compile(r"(?<![\w.~/-])((?:~|/)[^\s'\"`<>|;,()\[\]{}]+)")
# A Windows drive path (``D:\projects\tasklog`` or ``D:/projects``), unquoted.
_WIN_PATH_RE = re.compile(r"(?<![\w.~/\\-])([A-Za-z]:[\\/][^\s'\"`<>|;,()\[\]{}]*)")
# Any of those paths inside matching quotes, read whole so a space does not cut it.
_QUOTED_PATH_RE = re.compile(r"([\"'`])((?:~|/|[A-Za-z]:[\\/])[^\"'`\n]{0,400}?)\1")
_PATH_TRAILING = ".:!?*"
_MAX_PATHS = 20
_NAME_STRIP_RE = re.compile(r"[^A-Za-z0-9._-]+")
_DOTS_RE = re.compile(r"\.{2,}")
#: Longest name segment kept as it is; a longer one is cut and keeps a digest of the whole.
_NAME_MAX = 40
#: Local branches tried, in order, when the repository names no ``origin/HEAD``.
_LOCAL_BASES = ("main", "master")  # wokeignore:rule=master
#: Between a repository's name and a run id in a run worktree's folder name
#: (``<repo>-wt-<run id>``); also what keeps :func:`source_path` from running git.
RUN_WORKTREE_INFIX = "-wt-"
#: A run id's shape: ``kiro_crew.subagent._RUN_ID_HEX_CHARS`` lowercase hex characters.
_RUN_ID_RE = re.compile(r"[0-9a-f]{16}")
#: Most commits a run worktree's report names; the count covers the rest.
_RUN_COMMITS_SHOWN = 20


@dataclass(frozen=True)
class CrewmateWorktree:
    """A crewmate's worktree of one repository."""

    repo: str  # the repository's own checkout (the main worktree root)
    path: str  # this crewmate's worktree root
    branch: str
    cwd: str  # where the worker starts: the same subdirectory inside the worktree


@dataclass(frozen=True)
class RunWorktree:
    """The worktree one isolated ``spawn_run`` run works in."""

    source_cwd: str  # the cwd it was made from, as given; a retry or recovery starts there
    path: str  # ``<parent of the repository>/<repo name>-wt-<run id>``
    base: str  # the commit it was detached at
    cwd: str  # where the worker starts: the same subdirectory inside the worktree


@dataclass(frozen=True)
class RunWorktreeReport:
    """What :func:`remove_run_worktree` found and did."""

    path: str
    removed: bool
    kept_because: str  # "" when removed, or when only reporting
    commits: tuple[str, ...]  # short shas of ``base..HEAD``, newest first, at most 20
    commit_count: int  # all of ``base..HEAD``; -1 when git could not say


class WorktreeRefused(RuntimeError):
    """The repository cannot be given a crewmate worktree (the reason says why)."""


def _wt():
    from kiro_crew.dashboard.handlers import worktree as wt  # circular: handlers import config

    return wt


def _name(text: str) -> str:
    """*text* as one safe path segment and legal git ref component, distinct per name.

    A name already safe and short is kept as it is. One the cleaning changed
    (``app+tools``, ``app.lock``, ``app..tools``) or cut keeps an 8-character
    digest of the whole, so two names never share a segment.
    """
    clean = _DOTS_RE.sub("-", _NAME_STRIP_RE.sub("-", text)).strip("-.")
    while clean.lower().endswith(".lock"):
        clean = clean[: -len(".lock")].rstrip("-.")
    clean = clean or "repo"
    if clean == text and len(clean) <= _NAME_MAX:
        return clean
    digest = hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    return f"{clean[: _NAME_MAX - 9].rstrip('-.') or 'repo'}-{digest}"


def coerce_branch_prefix(value: object) -> str:
    """``agent.member_branch_prefix`` ending in ``/``; :data:`BRANCH_PREFIX` when unset or unusable.

    Every ``/``-separated part (one trailing ``/`` allowed) must be one :func:`_name`
    keeps as it is, so the branch is always a legal git name. Anything else is the
    default, with a warning.
    """
    if not isinstance(value, str) or not value:
        return BRANCH_PREFIX
    parts = value.removesuffix("/").split(sep="/")
    if all(_name(part) == part for part in parts):
        return "/".join(parts) + "/"
    # Once per disk read of the config files: ``load()`` runs this on every call.
    # Imported here (circular import): the config loader imports this module.
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    _warn_agent_field_once(
        "agent.member_branch_prefix %r is not a legal branch prefix; using %r",
        value,
        BRANCH_PREFIX,
        log=logger.warning,
    )
    return BRANCH_PREFIX


def branch_for(slug: str, repo: str, prefix: str = BRANCH_PREFIX) -> str:
    """The branch a crewmate of *slug* works on in *repo*: *prefix*, then its slug and the repo."""
    return f"{prefix}{_name(slug)}/{_name(os.path.basename(repo))}"


def _root(workspace_dir: str, slug: str) -> str:
    """The folder that holds crewmate *slug*'s worktrees."""
    return os.path.join(os.path.realpath(workspace_dir), WORKTREES_DIR, _name(slug))


def path_for(workspace_dir: str, slug: str, repo: str) -> str:
    """The worktree crewmate *slug* gets for *repo*, one per repository.

    Under the crewmate's workspace, in a folder of its own slug (two crewmates may
    share a workspace), named for the repository and a digest of its path (two
    repositories may share a name).
    """
    return os.path.join(_root(workspace_dir, slug), _folder_name(repo))


def worker_branch_for(slug: str, worker: str, repo: str, prefix: str = BRANCH_PREFIX) -> str:
    """The branch *worker* of crewmate *slug* works on in its own worktree of *repo*."""
    return f"{prefix}{_name(slug)}/{_name(worker)}/{_name(os.path.basename(repo))}"


def _worker_dir(workspace_dir: str, slug: str, worker: str) -> str:
    """The folder that holds *worker*'s own worktrees."""
    return os.path.join(_root(workspace_dir, slug), WORKERS_DIR, _name(worker))


def worker_path_for(workspace_dir: str, slug: str, worker: str, subpath: tuple[str, ...]) -> str:
    """The worktree *worker* of crewmate *slug* gets at the edition's *subpath*."""
    return os.path.join(_worker_dir(workspace_dir, slug, worker), *subpath)


def _worker_subpath(repo: str) -> tuple[str, ...] | None:
    """The edition's per-worker layout for *repo* (``AgentRuntime.worker_worktree_subpath``).

    One to :data:`_MAX_SUBPATH` names, each one :func:`_name` keeps as it is, so the
    path stays inside the worker's folder; anything else is ``None`` with a warning.
    """
    from kiro_crew.platform.context import current_context, safe_context_call

    def ask() -> object:
        ask_runtime = getattr(current_context().agent_runtime, "worker_worktree_subpath", None)
        return ask_runtime(repo) if ask_runtime is not None else None

    answer = safe_context_call(
        ask,
        fallback=None,
        log_message="agent_runtime.worker_worktree_subpath failed; the Bot's worktree is shared",
    )
    if answer is None:
        return None
    parts = tuple(answer) if isinstance(answer, (tuple, list)) else ()
    if 0 < len(parts) <= _MAX_SUBPATH and all(
        isinstance(p, str) and p not in (".", "..") and _name(p) == p for p in parts
    ):
        return parts
    logger.warning("agent_runtime.worker_worktree_subpath(%s) = %r is not a layout", repo, answer)
    return None


def _runtime_hook(name: str):
    """The edition runtime's *name* method, else ``None`` (an older edition lacks it)."""
    from kiro_crew.platform.context import current_context, safe_context_call

    return safe_context_call(
        lambda: getattr(current_context().agent_runtime, name, None),
        fallback=None,
        log_message=f"agent_runtime.{name} unreadable",
    )


def _folder_name(repo: str) -> str:
    """The last segment of every crewmate worktree of *repo*: its name and path digest."""
    real = os.path.realpath(repo)
    digest = hashlib.sha256(real.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    return f"{_name(os.path.basename(real))}-{digest}"


def _absolute_here(path: str) -> bool:
    """Whether *path*, ``~`` expanded, is absolute on the platform the gateway runs on."""
    try:
        return os.path.isabs(os.path.expanduser(path))
    except (TypeError, ValueError):
        return False


def paths_in(text: str) -> list[str]:
    """Absolute, ``~`` or Windows drive paths named in *text*, in order, at most a bounded few.

    A quoted path is read whole, spaces included (``"/projects/My Repo"``); an
    unquoted one ends at the first space. Only a path absolute on THIS platform is
    kept: ``C:\\tools\\x`` on a POSIX gateway would resolve against its own cwd.
    """
    text = text or ""
    found: list[tuple[int, str]] = []
    taken: list[tuple[int, int]] = []
    for match in _QUOTED_PATH_RE.finditer(text):
        taken.append(match.span())
        found.append((match.start(), match.group(2).strip()))
    # Windows paths first, so the ``/tools/x`` inside ``C:/tools/x`` is not a path of its own.
    for regex in (_WIN_PATH_RE, _PATH_RE):
        for match in regex.finditer(text):
            if any(a <= match.start() < b for a, b in taken):
                continue
            taken.append(match.span())
            found.append((match.start(), match.group(1).rstrip(_PATH_TRAILING)))
    out: list[str] = []
    for _start, candidate in sorted(found):
        if len(candidate) > 1 and candidate not in out and _absolute_here(candidate):
            out.append(candidate)
        if len(out) >= _MAX_PATHS:
            break
    return out


def _nearest_dir(real: str) -> str:
    """*real*, or its nearest existing ancestor: a brief may name a file not made yet."""
    current = real
    while not os.path.isdir(current):
        parent = os.path.dirname(current)
        if parent == current:
            return current
        current = parent
    return current


def _git_can_discover(start: str) -> bool:
    """Whether git could find a checkout from *start*: a ``.git`` entry in it or an ancestor.

    Without one, git's discovery finds nothing or a bare repository, which
    :func:`repo_root` answers ``None`` for, so its sandboxed git calls are skipped.
    A ``GIT_DIR`` in the environment names the repository instead of discovery.
    """
    if "GIT_DIR" in os.environ:
        return True
    current = start
    while True:
        if os.path.lexists(os.path.join(current, ".git")):
            return True
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent


def repo_root(path: str) -> str | None:
    """The repository checkout *path* belongs to, else ``None``.

    Read from git's common directory, so a path inside any worktree of a
    repository (another crewmate's included) maps to that repository's own
    checkout. A bare repository, or a path not absolute here, answers ``None``.
    """
    if not _absolute_here(path):
        return None
    start = _nearest_dir(os.path.realpath(os.path.expanduser(path)))
    if not os.path.isdir(start) or not _git_can_discover(start):
        return None
    proc = _wt()._run_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], start)
    common = proc.stdout.strip() if proc.returncode == 0 else ""
    if not common or os.path.basename(os.path.normpath(common)) != ".git":
        return None
    return os.path.realpath(os.path.dirname(os.path.normpath(common)))


def _contains(parent: str, child: str) -> bool:
    r"""Whether *child* is *parent* or inside it; paths on different drives are not.

    Both lose Windows' extended-length prefix first, lexically, so ``\\?\C:\w\t``
    and ``C:\w\t`` are one folder.
    """
    parent = strip_extended_length_prefix(parent)
    child = strip_extended_length_prefix(child)
    try:
        return os.path.commonpath([parent, child]) == parent
    except ValueError:
        return False


def source_path(cwd: str) -> str:
    """*cwd* as the same path in the repository's own checkout, when it is in a crewmate worktree.

    ``<workspace>/worktrees/<slug>/<repo>-<hash>/src`` answers ``<repo>/src``;
    any other path answers itself, so ``aws.project_profiles`` binds a worker in
    its worktree exactly as it would bind it in the checkout. It is read from git
    each time and nothing is remembered, so it holds after a restart: the folder
    git names as the work tree's top must sit at ``worktrees/<slug>/``, carry the
    name :func:`path_for` gives that repository, and be registered by that
    repository as one of its worktrees. A run worktree (:func:`make_run_worktree`)
    maps back the same way: its top must sit beside the repository, be named
    ``<repo>-wt-`` plus a run id's 16 lowercase hex characters, and be registered
    by that repository. A repository cloned inside the worktree is its own top,
    so it answers itself. A path with neither a ``worktrees`` folder nor a
    ``-wt-`` component in it runs no git. Never raises; blocks, so an async
    caller runs it off the loop.
    """
    if not cwd or not _absolute_here(cwd):
        return cwd
    try:
        real = os.path.realpath(os.path.expanduser(cwd))
    except (OSError, ValueError):
        return cwd
    parts = PurePath(real).parts
    crewmate = WORKTREES_DIR in parts[:-2]
    run = any(RUN_WORKTREE_INFIX in part for part in parts[1:])
    if not crewmate and not run:
        return cwd
    try:
        return (crewmate and _source_of(real)) or (run and _run_source_of(real)) or cwd
    except Exception:  # noqa: BLE001 - no sandbox, no git: the path matches as itself
        logger.debug("Bot worktree source of %s unknown", cwd, exc_info=True)
        return cwd


def _run_folder_name(repo: str, run_id: str) -> str:
    """The folder a run worktree of *repo* for *run_id* takes, beside *repo*."""
    return f"{_name(os.path.basename(repo))}{RUN_WORKTREE_INFIX}{run_id}"


def _plain_real(path: str) -> str:
    """*path*'s realpath without Windows' extended-length prefix: the form ``validate_cwd`` compares."""
    from kiro_crew.platform_compat import strip_extended_length_prefix

    return strip_extended_length_prefix(os.path.realpath(path))


def _is_run_worktree_of(repo: str, top: str) -> bool:
    """Whether the folder *top* is named and placed as a run worktree of *repo* (no git)."""
    prefix = f"{_name(os.path.basename(repo))}{RUN_WORKTREE_INFIX}"
    name = os.path.basename(top)
    return (
        name.startswith(prefix)
        and _RUN_ID_RE.fullmatch(name[len(prefix) :]) is not None
        and os.path.dirname(_plain_real(top)) == os.path.dirname(_plain_real(repo))
    )


def _run_source_of(real: str) -> str | None:
    """The checkout path *real* mirrors when it is in a run worktree, else ``None``."""
    wt = _wt()
    top = wt._git_toplevel(_nearest_dir(real))
    if not top or not _contains(top, real):
        return None
    repo = repo_root(top)
    if repo is None or repo == top or not _is_run_worktree_of(repo, top):
        return None
    trees = wt._worktree_branches(repo)
    if not trees or wt._norm_path(top) not in trees:
        return None
    rel = os.path.relpath(real, top)
    return repo if rel == "." else os.path.join(repo, rel)


def _source_of(real: str) -> str | None:
    """The checkout path *real* mirrors, else ``None`` (see :func:`source_path`)."""
    wt = _wt()
    top = wt._git_toplevel(_nearest_dir(real))
    if not top or not _contains(top, real):
        return None
    repo = _laid_out_repo(top)
    if repo is None:
        return None
    trees = wt._worktree_branches(repo)
    if not trees or wt._norm_path(top) not in trees:
        return None
    rel = os.path.relpath(real, top)
    return repo if rel == "." else os.path.join(repo, rel)


def _laid_out_repo(top: str) -> str | None:
    """The repository whose worktree *top* is, when it sits where :func:`ensure` puts one.

    Either ``worktrees/<slug>/`` with the name :func:`path_for` gives, or
    ``worktrees/<slug>/workers/<worker>/`` followed by exactly the subpath the
    edition gives that repository (:func:`worker_path_for`). Else ``None``.
    """
    parts = PurePath(top).parts
    if len(parts) >= 3 and parts[-3] == WORKTREES_DIR:
        repo = repo_root(top)
        if repo is not None and repo != top and os.path.basename(top) == _folder_name(repo):
            return repo
    for depth in range(1, _MAX_SUBPATH + 1):
        if len(parts) < depth + 4:
            break
        if parts[-depth - 4] != WORKTREES_DIR or parts[-depth - 2] != WORKERS_DIR:
            continue
        repo = repo_root(top)
        if repo is None or repo == top:
            return None
        return repo if _worker_subpath(repo) == parts[-depth:] else None
    return None


def _plain(text: str) -> bool:
    """Whether *text* (a subfolder that becomes the printed project) has no control character or bracket."""
    return not any(ord(c) < 0x20 or c in "\x7f[]" for c in text)


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(dest: str) -> threading.Lock:
    """One lookup at a time per worktree: two worker turns of one crewmate may race."""
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(dest, threading.Lock())


#: The data-home folder holding one lock file per worktree :func:`ensure` looks up.
_PROCESS_LOCKS_DIR = "crewmate-worktree-locks"
#: How long :func:`ensure` waits for another process's lookup of the same worktree:
#: past the several git calls of one add (each bounded at two minutes) and the
#: edition's ``prepare_worktree``.
_PROCESS_LOCK_WAIT_SECS = 600.0


@contextlib.contextmanager
def _process_lock(dest: str) -> Iterator[None]:
    """Hold *dest*'s lookup against every other process on this data home.

    :func:`_lock` orders the threads of one process only. A second gateway,
    harness or CLI process would see the branch absent too, and every caller but
    the one that wins :func:`_claim_branch` would be refused. Under this lock the
    second caller waits, then finds the worktree the first one registered. The
    lock file is named for a digest of *dest*. Blocking: call it off the event
    loop, where ``file_lock`` refuses to wait. Raises :class:`WorktreeRefused`
    when the lock cannot be taken in :data:`_PROCESS_LOCK_WAIT_SECS`, or when the
    folder or the lock file is a link: neither is ever followed, and nothing's mode
    is changed.
    """
    from kiro_crew.config.paths import config_dir
    from kiro_crew.platform_compat import file_lock
    from kiro_crew.platform_compat_links import open_create_no_reparse

    digest = hashlib.sha256(_wt()._norm_path(dest).encode("utf-8", "surrogateescape"))
    folder = config_dir() / _PROCESS_LOCKS_DIR
    # shortcut: one small lock file per worktree is left in the folder; prune it
    # if the count of Bot worktrees per data home ever grows large.
    with contextlib.ExitStack() as held:
        try:
            if is_link_or_junction(folder):
                raise OSError(f"{folder} is a link")
            # Made owner-only by its mode at creation, inside the owner-only data home.
            folder.mkdir(mode=0o700, exist_ok=True)
            # A link at the name is refused on both platforms (O_NOFOLLOW; a
            # reparse-point check on Windows, which has no O_NOFOLLOW).
            fd = open_create_no_reparse(folder / f"{digest.hexdigest()[:16]}.lock", 0o600)
            held.callback(os.close, fd)
            held.enter_context(file_lock(fd, timeout=_PROCESS_LOCK_WAIT_SECS))
        except OSError as exc:
            raise WorktreeRefused(f"could not take the lookup lock for {dest}: {exc}") from exc
        yield


def _works_in_place(repo: str) -> bool:
    """Whether the edition keeps *repo* in its own checkout (``AgentRuntime.works_in_place``)."""
    from kiro_crew.platform.context import current_context, safe_context_call

    return safe_context_call(
        lambda: current_context().agent_runtime.works_in_place(repo) is True,
        fallback=False,
        log_message="agent_runtime.works_in_place failed; the Bot gets a worktree",
    )


def ensure(
    slug: str, workspace_dir: str, path: str, prefix: str = BRANCH_PREFIX, worker: str = ""
) -> CrewmateWorktree | None:
    """The crewmate's own worktree for the repository *path* is in, made if missing.

    ``None`` when *path* is in no git repository, in one that contains the
    crewmate's own workspace (a home folder under git is not a repository it was
    handed), or in one the edition works in place (its build needs the checkout
    where it is). Raises :class:`WorktreeRefused` when the gateway will not make it (a
    checkout filter, an unlistable worktree table, something else at the place (not
    a folder git half-removed, below parents holding no link (:func:`_parents_plain`), that
    :func:`~kiro_crew.crewmate_worktree_leftover.reclaim` removes), a registration still
    locked ``initializing`` by an add that did not finish and
    that :func:`~kiro_crew.crewmate_worktree_disposable.remove_dead_add` did not
    remove, one still locked as unprepared (:data:`_UNPREPARED_LOCK_REASONS`) that
    holds anything (:func:`_unprepared_keep_reason`) or whose folder could not be
    removed to make it again, or the edition's ``prepare_worktree`` raising).
    One git already registers at the place is used as it is, whatever branch the
    worker has checked out there: that is the worker's own work. Only a worktree
    made here takes *prefix* (:func:`branch_for`). With a *worker* (its session
    key) and a per-worker layout from the edition, the worktree is that worker's
    own (:func:`worker_path_for`, :func:`worker_branch_for`). A lookup of the same
    worktree in another process is waited for (:func:`_process_lock`).
    """
    from kiro_crew import crewmate_worktree_leftover as leftover

    wt = _wt()
    repo = repo_root(path)
    if repo is None or _contains(repo, os.path.realpath(workspace_dir)) or _works_in_place(repo):
        return None
    subpath = _worker_subpath(repo) if worker else None
    if subpath is None:
        dest = path_for(workspace_dir, slug, repo)
        parents: tuple[str, ...] = (WORKTREES_DIR, _name(slug))
        new_branch = branch_for(slug, repo, prefix)
    else:
        dest = worker_path_for(workspace_dir, slug, worker, subpath)
        parents = (WORKTREES_DIR, _name(slug), WORKERS_DIR, _name(worker), *subpath[:-1])
        new_branch = worker_branch_for(slug, worker, repo, prefix)
    with _lock(dest), _process_lock(dest):
        trees = wt._worktree_branches(repo)
        if trees is None:
            raise WorktreeRefused("git could not list this repository's worktrees")
        registered = trees.get(wt._norm_path(dest))
        if registered is None or not os.path.isdir(dest):
            if os.path.lexists(dest) and not (
                _parents_plain(workspace_dir, parents) and leftover.reclaim(wt, repo, dest)
            ):
                raise WorktreeRefused(f"{dest} exists and is not a worktree of {repo}")
            if registered is not None:
                # Its folder was deleted by hand: drop this one stale registration,
                # and the unprepared mark with it, since nothing is left to refuse.
                _lift_unprepared(wt, repo, dest)
                wt._deregister_missing(repo, dest)
            registered = new_branch
            _create(wt, repo, dest, registered, workspace_dir, parents)
        else:
            lock = wt._lock_reason(repo, dest)
            if lock == wt._GIT_ADD_LOCK_REASON:
                from kiro_crew.crewmate_worktree_disposable import remove_dead_add

                # A killed add: git's own lock says the tree is partial. Once that
                # add cannot still be running, the tree is removed and made again,
                # on the branch it was registered on.
                if why := remove_dead_add(wt, repo, dest):
                    raise WorktreeRefused(
                        f"{dest} is from a worktree add that did not finish and is kept: {why}"
                    )
                _create(wt, repo, dest, registered, workspace_dir, parents)
            if lock in _UNPREPARED_LOCK_REASONS:
                if why := _unprepared_keep_reason(wt, repo, dest):
                    raise WorktreeRefused(f"{dest} was never prepared and is kept: {why}")
                _discard_unprepared(wt, repo, dest, registered)
                if os.path.lexists(dest):
                    raise WorktreeRefused(f"{dest} was never prepared by the edition")
                registered = new_branch
                _create(wt, repo, dest, registered, workspace_dir, parents)
    return CrewmateWorktree(
        repo=repo, path=dest, branch=registered, cwd=_mapped_cwd(wt, repo, dest, path)
    )


def _mapped_cwd(wt, repo: str, dest: str, path: str) -> str:
    """The folder in *dest* matching the subfolder *path* names; the worktree root otherwise."""
    start = _nearest_dir(os.path.realpath(os.path.expanduser(path)))
    top = wt._git_toplevel(start) or repo
    rel = os.path.relpath(start, top)
    if rel == "." or rel.startswith("..") or not _plain(rel):
        return dest
    cwd = os.path.join(dest, rel)
    # A link inside the worktree (``docs -> ../../repo``) would lead back out of it.
    if not os.path.isdir(cwd) or not _contains(os.path.realpath(dest), os.path.realpath(cwd)):
        return dest
    return cwd


def _default_branch(wt, repo: str) -> str:
    """The ref the first cut comes from: ``origin/HEAD``, else a usual default branch name, else ``HEAD``.

    Fully qualified, so a tag named like the branch is never taken for it.
    """
    for ref in ("refs/remotes/origin/HEAD", *(f"refs/heads/{n}" for n in _LOCAL_BASES)):
        if wt._resolve_commit(repo, ref):
            return ref
    return "HEAD"


def _create(
    wt, repo: str, dest: str, branch: str, workspace_dir: str, parents: tuple[str, ...]
) -> None:
    """Add *dest* on *branch*, cutting the branch from the default branch when it is new.

    *dest* is the folder *parents* (relative to the workspace) holds. Once the add
    succeeds the edition's ``prepare_worktree`` runs, the registration locked with
    :data:`_UNPREPARED_LOCK_REASON` until it returns; a raise undoes the add. The add
    itself writes that lock, so no stop leaves the tree unmarked: on git older than
    2.33, which takes no ``--reason`` there, it writes git's own
    :data:`_OLD_GIT_ADD_LOCK_REASON`, which counts as the same mark. The Default's
    no-op ``prepare_worktree`` is not run (:func:`_is_default_hook`), and its add
    carries no lock.
    """
    offending = wt._checkout_filter(repo)
    if offending:
        raise WorktreeRefused(f"the repository configures a checkout filter ({offending})")
    prepare = _runtime_hook("prepare_worktree")
    if prepare is not None and _is_default_hook(prepare, "prepare_worktree"):
        prepare = None
    lock_args: tuple[str, ...] = ()
    if prepare is not None:
        reason = ("--reason", _UNPREPARED_LOCK_REASON) if _adds_locked(wt, repo) else ()
        lock_args = ("--lock", *reason)
    claimed = False
    base_sha = ""
    if not wt._resolve_commit(repo, f"refs/heads/{branch}"):
        base_sha = wt._resolve_commit(repo, _default_branch(wt, repo))
        if not base_sha:
            raise WorktreeRefused("the repository has no commit to branch from")
        if not wt._claim_branch(repo, branch, base_sha):
            raise WorktreeRefused(f"could not create {branch}")
        claimed = True
    try:
        made = _make_dest(workspace_dir, parents, dest)
    except (OSError, WorktreeRefused):
        if claimed:
            wt._cleanup_partial(repo, dest, branch, claimed=True, created=False, base_sha=base_sha)
        raise
    try:
        # Under the C locale, as the route's own add: the lock a killed add leaves
        # must read `initializing` for `_deregister_missing` to lift it, and the
        # bare `--lock` of a git older than 2.33 must write git's own English reason.
        # A killed add that locks leaves an unprepared reason instead, which `ensure`
        # reads.
        proc = wt._run_git(
            ["worktree", "add", *lock_args, dest, branch], repo, env=wt._c_locale_env()
        )
    except (subprocess.TimeoutExpired, OSError):
        _unwind_add(wt, repo, dest, branch, made, claimed=claimed, base_sha=base_sha)
        raise
    if proc.returncode != 0 or not os.path.exists(os.path.join(dest, ".git")):
        _unwind_add(wt, repo, dest, branch, made, claimed=claimed, base_sha=base_sha)
        raise WorktreeRefused(wt._git_error(proc) if proc.returncode else "worktree add failed")
    if prepare is not None:
        _prepare(
            wt,
            repo,
            dest,
            branch,
            made,
            prepare,
            claimed=claimed,
            base_sha=base_sha,
        )
    logger.info("Bot worktree %s on %s from %s", dest, branch, repo)


#: The first git whose ``worktree add --lock`` takes ``--reason``; an older one writes
#: :data:`_OLD_GIT_ADD_LOCK_REASON`.
_ADD_LOCK_REASON_GIT = (2, 33)


def _adds_locked(wt, repo: str) -> bool:
    """Whether this git can add a worktree locked with a reason of its own (2.33 or later)."""
    version = wt.worktree_listing.git_version(wt._run_git(["version"], repo).stdout)
    return version is not None and version >= _ADD_LOCK_REASON_GIT


def _is_default_hook(hook: object, name: str) -> bool:
    """Whether *hook* is ``DefaultAgentRuntime``'s own *name*, which does nothing.

    The public build's ``prepare_worktree`` is that no-op, so a worktree it adds gets
    no prepare lock and no git step beyond the add.
    """
    from kiro_crew.platform.defaults import DefaultAgentRuntime

    return getattr(hook, "__func__", None) is getattr(DefaultAgentRuntime, name, None)


def _prepare(
    wt,
    repo: str,
    dest: str,
    branch: str,
    made: tuple[int, int],
    prepare: Callable[[str, str], object],
    *,
    claimed: bool,
    base_sha: str,
) -> None:
    """Run the edition's *prepare* on the new worktree *dest*, locked until it returns.

    The registration carries the lock its add wrote (:data:`_UNPREPARED_LOCK_REASONS`)
    until the unlock after *prepare*, so a gateway that stops in between leaves a
    mark :func:`ensure` reads. A *prepare* that raises and an unlock that fails
    both undo the add and refuse this lookup: a tree handed to a worker while still
    locked would be taken for one never prepared and removed under that worker.
    """
    try:
        prepare(repo, dest)
        failure = "" if _unlock_prepared(wt, repo, dest) else "its prepare lock stayed"
    except Exception as exc:  # noqa: BLE001 - any edition or git failure refuses this worktree
        logger.warning("Bot worktree %s: prepare_worktree failed", dest, exc_info=True)
        failure = f"the edition could not prepare it: {exc}"
    if failure:
        _unwind_prepared(wt, repo, dest, branch, made, claimed=claimed, base_sha=base_sha)
        raise WorktreeRefused(failure)


#: The lock reason a Bot worktree carries from its ``git worktree add`` until the
#: edition's ``prepare_worktree`` has returned and the gateway unlocks it.
#: A registration still locked with it was not handed to a worker by a lookup, but a
#: project a person picked can still lead a turn into it. So it is removed only once
#: it provably holds nothing (:func:`_unprepared_keep_reason`): :func:`ensure` then
#: makes the worktree again, and a removal (worker close, Bot deletion) removes it.
_UNPREPARED_LOCK_REASON = "kiro-crew: prepare_worktree has not finished"

#: The reason git older than 2.33 writes for ``worktree add --lock``, which takes no
#: ``--reason`` there; run under the C locale (``_c_locale_env``), as every add here
#: is. On a Bot's worktree it is the unprepared mark too: only the gateway's own add
#: locks a tree in a Bot's folder that way.
_OLD_GIT_ADD_LOCK_REASON = "added with --lock"
#: Every lock reason that marks a Bot worktree as not yet prepared.
#: shortcut: a git older than 2.31 lists no lock in ``worktree list --porcelain``,
#: so there a tree a stop left marked still reads as prepared; read the registration's
#: ``locked`` file if such a git ever has to be supported.
_UNPREPARED_LOCK_REASONS = (_UNPREPARED_LOCK_REASON, _OLD_GIT_ADD_LOCK_REASON)


def _mark_unprepared(wt, repo: str, dest: str) -> bool:
    """Lock *dest*'s registration with :data:`_UNPREPARED_LOCK_REASON`; whether git did."""
    proc = wt._run_git(["worktree", "lock", "--reason", _UNPREPARED_LOCK_REASON, dest], repo)
    if proc.returncode != 0:
        logger.warning(
            "Bot worktree %s could not be marked unprepared: %s", dest, wt._git_error(proc)
        )
    return proc.returncode == 0


def _unlock_prepared(wt, repo: str, dest: str) -> bool:
    """Unlock *dest*, which this gateway locked; whether git did (a failure is logged)."""
    proc = wt._run_git(["worktree", "unlock", dest], repo)
    if proc.returncode != 0:
        logger.warning("Bot worktree %s could not be unlocked: %s", dest, wt._git_error(proc))
    return proc.returncode == 0


def _lift_unprepared(wt, repo: str, dest: str) -> None:
    """Unlock *dest* when it carries an unprepared mark (:data:`_UNPREPARED_LOCK_REASONS`); any other lock stays."""
    if wt._lock_reason(repo, dest) in _UNPREPARED_LOCK_REASONS:
        _unlock_prepared(wt, repo, dest)


def _unprepared_keep_reason(wt, repo: str, dest: str) -> str:
    """Why the worktree *dest*, locked as unprepared, must stay; ``""`` when it holds nothing.

    The check a worker's own worktree gets at its close
    (:func:`~kiro_crew.crewmate_worktree_disposable.is_provably_disposable`), on any
    branch, with the gateway's own unprepared lock no reason to keep it.
    """
    from kiro_crew.crewmate_worktree_disposable import is_provably_disposable

    _disposable, why = is_provably_disposable(
        wt, repo, dest, None, own_locks=_UNPREPARED_LOCK_REASONS
    )
    return why


def _discard_unprepared(wt, repo: str, dest: str, branch: str) -> None:
    """Remove the worktree *dest* on *branch* that is still locked as unprepared.

    The caller has checked it holds nothing (:func:`_unprepared_keep_reason`):
    :func:`_unwind_prepared` takes it down as after a failed prepare, the branch kept
    (this lookup did not cut it). The folder's current identity anchors the folder rollback, which
    removes nothing when *dest* is a link. A folder that survives keeps its lock.
    """
    logger.warning("Bot worktree %s was never prepared; making it again", dest)
    here = os.lstat(dest)
    made = (here.st_dev, here.st_ino)
    _unwind_prepared(wt, repo, dest, branch, made, claimed=False, base_sha="")


def _claim_folder(
    anchor: str, parts: tuple[str, ...], dest: str, *, what: str, create: bool
) -> tuple[int, int]:
    """Make the empty folder *dest* in *anchor*/*parts* without following a link; its ``(dev, ino)``.

    Each part is opened (with *create*, made first) with a no-follow descriptor from
    *anchor* down (``pinned_fs.open_pinned_descendant_dir``) and *dest* is made
    relative to the last one. Raises ``PinnedPathRefusal`` for a part it cannot open
    that way and ``FileExistsError`` when *dest* is taken.
    """
    from kiro_crew.pinned_fs import open_pinned_descendant_dir

    name = os.path.basename(dest)
    with open_pinned_descendant_dir(anchor, parts, what=what, create=create) as dir_fd:
        if dir_fd is None:  # Windows: the walk lstat-refused every link
            os.mkdir(dest)
            made = os.lstat(dest)
        else:
            os.mkdir(name, dir_fd=dir_fd)
            made = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    return made.st_dev, made.st_ino


def _make_dest(workspace_dir: str, parents: tuple[str, ...], dest: str) -> tuple[int, int]:
    """Make the empty folder *dest* without following a link; its ``(dev, ino)``.

    *parents* (``worktrees/<slug>``, or a worker's folders below it) sit in the
    agent-writable workspace and this runs in the gateway: each part is made and
    opened with a no-follow descriptor from the workspace down
    (:func:`_claim_folder`). A link raises :class:`WorktreeRefused`.
    """
    from kiro_crew.pinned_fs import PinnedPathRefusal

    workspace = os.path.realpath(workspace_dir)
    os.makedirs(workspace, exist_ok=True)  # configured, not the agent's
    try:
        return _claim_folder(
            workspace,
            parents,
            dest,
            what="Bot worktree folder",
            create=True,
        )
    except FileExistsError:
        raise WorktreeRefused(f"{dest} already exists") from None
    except PinnedPathRefusal as exc:
        raise WorktreeRefused(f"{dest} is not a plain folder: {exc}") from None


def _parents_plain(workspace_dir: str, parents: tuple[str, ...]) -> bool:
    """Whether *parents* open from the workspace down with no link, as :func:`_make_dest` walks them."""
    from kiro_crew.pinned_fs import PinnedPathRefusal, open_pinned_descendant_dir

    try:
        with open_pinned_descendant_dir(
            os.path.realpath(workspace_dir), parents, what="Bot worktree folder", create=False
        ):
            return True
    except PinnedPathRefusal:
        return False


def _unwind_add(
    wt, repo: str, dest: str, branch: str, made: tuple[int, int], *, claimed: bool, base_sha: str
) -> None:
    """Undo a failed ``worktree add``: the folder this lookup made, then git's records.

    The folder goes by descriptor, and only when it is still the one made (its
    ``(dev, ino)``), so a parent swapped for a link in between leads to nothing
    being removed; never by a by-name ``rmtree``. Then ``_cleanup_partial`` with
    ``created=False`` deregisters that one path and drops the branch this lookup cut.

    A platform that cannot pin a tree (``supports_pinned_tree_walk`` is false, so
    Windows) makes ``remove_tree_pinned`` refuse before touching anything. Left
    there, the empty folder this lookup made stays and every later ``ensure``
    refuses it as "not a worktree", so the worker silently runs in the shared
    checkout. On that platform fall back to one guarded ``os.rmdir`` of that same
    folder: only while ``os.lstat(dest)`` is still a directory (not a link or
    junction) whose ``(dev, ino)`` equals the one made, and ``os.rmdir`` removes
    only an empty directory, so a re-resolved path can at worst drop an empty
    folder, never a tree. Anything else keeps the warning.
    """
    from kiro_crew import pinned_fs

    def _approve(root_fd: int, _tree: object) -> str | None:
        opened = os.fstat(root_fd)
        return None if (opened.st_dev, opened.st_ino) == made else "not the folder made"

    try:
        pinned_fs.remove_tree_pinned(
            os.path.realpath(dest),
            what="half-made Bot worktree",
            approve=_approve,
            refusal=OSError,
        )
    except OSError:
        if pinned_fs.supports_pinned_tree_walk() or not _rmdir_if_made(dest, made):
            logger.warning("Bot worktree %s left in place after a failed add", dest, exc_info=True)
    wt._cleanup_partial(repo, dest, branch, claimed=claimed, created=False, base_sha=base_sha)


def _unwind_prepared(
    wt, repo: str, dest: str, branch: str, made: tuple[int, int], *, claimed: bool, base_sha: str
) -> None:
    """Undo a ``worktree add`` that succeeded but whose ``prepare_worktree`` raised.

    The folder now holds a checkout, so :func:`_unwind_add`'s empty-folder
    fallback cannot clear it where a tree walk cannot be pinned (Windows). Git
    removes the worktree it registered at *dest* first, and the branch this lookup
    cut goes with it. When git cannot, :func:`_unwind_add` clears whatever is left
    and the branch stays: a checkout that survives keeps its branch, and the next
    lookup reuses one left with no folder. Once the folder is gone the edition's
    ``release_worktree`` runs, as after any removal, so what the failed prepare set
    up outside the folder goes too. A folder neither could remove is refused by
    the next :func:`ensure` for as long as it stays: as "not a worktree" when git
    dropped the registration while failing to delete the tree (its usual way on
    Windows), else through :data:`_UNPREPARED_LOCK_REASON`, which this lays on
    the registration again.
    """
    trees = wt._worktree_branches(repo)
    if trees is not None and trees.get(wt._norm_path(dest)) == branch:
        # Forced twice: git removes a locked worktree only so, and the lock is ours.
        wt._run_git(["worktree", "remove", "--force", "--force", dest], repo)
    if not os.path.lexists(dest):
        wt._cleanup_partial(repo, dest, branch, claimed=claimed, created=False, base_sha=base_sha)
        _release(repo, dest)
        return
    # Unlocked first, so the folder rollback's deregistration is not refused.
    _lift_unprepared(wt, repo, dest)
    _unwind_add(wt, repo, dest, branch, made, claimed=False, base_sha=base_sha)
    if os.path.lexists(dest):
        logger.warning("Bot worktree %s left unprepared after a failed prepare", dest)
        if wt._lock_reason(repo, dest) is None:
            _mark_unprepared(wt, repo, dest)
    else:
        _release(repo, dest)


def _rmdir_if_made(dest: str, made: tuple[int, int]) -> bool:
    """Remove *dest* by name, only while it is still the empty folder this lookup made.

    For a platform that cannot pin a tree walk, where ``remove_tree_pinned`` refuses.
    ``os.lstat`` must report a directory (no link or junction is followed) whose
    ``(dev, ino)`` equals *made*, and ``os.rmdir`` removes only an empty directory, so a
    folder with content, a foreign folder, or a swapped link is never torn down. Returns
    whether the folder was removed; a non-empty or vanished folder returns False and the
    caller keeps its warning.
    """
    try:
        here = os.lstat(dest)
        if not stat.S_ISDIR(here.st_mode) or (here.st_dev, here.st_ino) != made:
            return False
        os.rmdir(dest)
        return True
    except OSError:
        return False


def _allowed_anchor(parent: str, allowed_roots: list[str]) -> tuple[str, tuple[str, ...]] | None:
    """The longest allowed root holding *parent*, and the parts from it down to *parent*.

    ``validate_cwd``'s own test (``sandbox_plan.path_within`` on realpaths with the
    extended-length prefix stripped), so the folder made here passes it later. The parts
    are cut from those same strings, never case-folded ones.
    """
    from kiro_crew.sandbox_plan import path_within

    plain_parent = _plain_real(parent)
    best: tuple[str, tuple[str, ...]] | None = None
    best_len = -1
    for root in allowed_roots:
        try:
            real_root = os.path.realpath(os.path.expanduser(root))
            plain_root = _plain_real(real_root)
            if not path_within(plain_parent, plain_root) or len(plain_root) <= best_len:
                continue
            rel = os.path.relpath(plain_parent, plain_root)
        except (OSError, ValueError, TypeError):
            continue
        parts = () if rel == os.curdir else tuple(rel.split(os.sep))
        if any(part in ("", os.curdir, os.pardir) for part in parts):
            continue
        best, best_len = (real_root, parts), len(plain_root)
    return best


def make_run_worktree(
    cwd: str, run_id: str, allowed_roots: list[str], *, pre_add: Callable[[str], None] | None = None
) -> RunWorktree:
    """The worktree isolated run *run_id* works in, made from the checkout *cwd* is in.

    Detached at that checkout's HEAD (uncommitted changes there are not carried
    over), at ``<parent of the repository>/<repo>-wt-<run id>``, and only when that
    folder is under one of *allowed_roots*: the longest root holding the parent is
    where the no-follow walk down to the new folder starts. Made again for the same
    run id, a worktree the repository registers at that exact place is reused.
    Raises :class:`WorktreeRefused` with a plain reason: no repository (or a bare
    one), a repository the edition works in place or lays out per worker, a checkout filter,
    no parent folder, no allowed root, the place taken by something else, a registered
    worktree there that git still locks as an add that did not finish, no HEAD, a folder
    on the way that cannot be opened, or a failed ``worktree add`` (which leaves no folder,
    registration or ref behind). *pre_add*, given the folder, runs just before the add;
    a :class:`WorktreeRefused` it raises refuses so too. Blocks; callers run it off the loop.
    """
    from kiro_crew.pinned_fs import PinnedPathRefusal

    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise WorktreeRefused(f"isolate: {run_id!r} is not a run id")
    wt = _wt()
    repo = repo_root(cwd)
    if repo is None:
        raise WorktreeRefused(f"isolate: {cwd} is not in a git repository with a checkout")
    if _works_in_place(repo):
        raise WorktreeRefused(
            f"isolate: this edition works {repo} in place, so it gets no worktree"
        )
    if _worker_subpath(repo) is not None:
        raise WorktreeRefused(f"isolate: this edition lays out each worker's worktree of {repo}")
    offending = wt._checkout_filter(repo)
    if offending:
        raise WorktreeRefused(f"isolate: {repo} configures a checkout filter ({offending})")
    parent = os.path.dirname(repo)
    if not parent or parent == repo:
        raise WorktreeRefused(f"isolate: {repo} has no parent folder to put a worktree beside it")
    anchor = _allowed_anchor(parent, allowed_roots)
    if anchor is None:
        raise WorktreeRefused(
            f"isolate: the folder beside {repo} is not under subagent_cwd_allowed_roots"
        )
    dest = os.path.join(parent, _run_folder_name(repo, run_id))
    with _lock(dest):
        trees = wt._worktree_branches(repo)
        if trees is None:
            raise WorktreeRefused("isolate: git could not list this repository's worktrees")
        registered = wt._norm_path(dest) in trees
        if registered and os.path.isdir(dest) and not os.path.islink(dest):
            if wt._lock_reason(repo, dest) == wt._GIT_ADD_LOCK_REASON:
                # A killed add: git's own lock says the tree is partial, as in ensure.
                raise WorktreeRefused(f"isolate: {dest} is from a worktree add that did not finish")
            base = wt._resolve_commit(dest, "HEAD")
            if not base:
                raise WorktreeRefused(f"isolate: cannot read the HEAD of {dest}")
            return RunWorktree(
                source_cwd=cwd, path=dest, base=base, cwd=_mapped_cwd(wt, repo, dest, cwd)
            )
        if os.path.lexists(dest):
            raise WorktreeRefused(f"isolate: {dest} already exists and is not this run's worktree")
        if registered:
            # Its folder was deleted by hand: drop this one stale registration.
            wt._deregister_missing(repo, dest)
        checkout = _nearest_dir(os.path.realpath(os.path.expanduser(cwd)))
        base = wt._resolve_commit(checkout, "HEAD")
        if not base:
            raise WorktreeRefused(f"isolate: the checkout {cwd} is in has no commit at HEAD")
        try:
            made = _claim_folder(
                anchor[0], anchor[1], dest, what="run worktree folder", create=False
            )
        except FileExistsError:
            raise WorktreeRefused(f"isolate: {dest} already exists") from None
        except PinnedPathRefusal:
            raise WorktreeRefused(f"isolate: cannot open {parent} to make the worktree") from None
        except OSError as exc:
            raise WorktreeRefused(f"isolate: cannot make {dest}: {exc.strerror or exc}") from None
        try:
            if pre_add is not None:
                pre_add(dest)
            proc = wt._run_git(
                ["worktree", "add", "--detach", dest, base], repo, env=wt._c_locale_env()
            )
        except (subprocess.TimeoutExpired, OSError, WorktreeRefused):
            _unwind_add(wt, repo, dest, "", made, claimed=False, base_sha="")
            raise
        if proc.returncode != 0 or not os.path.exists(os.path.join(dest, ".git")):
            _unwind_add(wt, repo, dest, "", made, claimed=False, base_sha="")
            reason = wt._git_error(proc) if proc.returncode else "worktree add failed"
            raise WorktreeRefused(f"isolate: {reason}")
    logger.info("Run worktree %s at %s from %s", dest, base[:12], repo)
    return RunWorktree(source_cwd=cwd, path=dest, base=base, cwd=_mapped_cwd(wt, repo, dest, cwd))


def _commits_since(wt, path: str, base: str) -> tuple[tuple[str, ...], int]:
    """The short shas of ``base..HEAD`` in *path* (newest first, bounded) and their count."""
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base or ""):
        return (), -1
    counted = wt._run_git(["rev-list", "--count", f"{base}..HEAD"], path)
    try:
        count = int(counted.stdout.strip()) if counted.returncode == 0 else -1
    except ValueError:
        count = -1
    if count <= 0:
        return (), count
    listed = wt._run_git(
        ["rev-list", f"--max-count={_RUN_COMMITS_SHOWN}", "--abbrev-commit", f"{base}..HEAD"], path
    )
    shas = tuple(line.strip() for line in listed.stdout.splitlines() if line.strip())
    return (shas if listed.returncode == 0 else ()), count


def remove_run_worktree(
    path: str, base: str, run_id: str, *, remove: bool = True
) -> RunWorktreeReport:
    """Remove run *run_id*'s worktree at *path* when it is clean; what it found.

    *path* and *base* come from the gateway's own record. The folder is first
    re-derived from *run_id* and the repository git says *path* belongs to, and
    that repository must register a worktree at exactly that place; anything else
    is left alone. Clean means its HEAD is still *base*, ``git status`` shows
    nothing (untracked files included, whatever the config), it holds no
    ignored files and no file flagged assume-unchanged or skip-worktree (which
    both git checks skip) is still in the folder; only then ``git worktree
    remove`` runs, never with ``--force``. An empty *base* (recorded before an add that
    never returned) is removed forced, only while git locks it with its own add reason.
    What a removal leaves unregistered is cleared or kept as
    :func:`~kiro_crew.crewmate_worktree_leftover.clear_half_removed` says.
    *remove* false only reports the commits ``base..HEAD``.
    Never raises; blocks, so callers run it off the loop.
    """
    from kiro_crew import crewmate_worktree_leftover as leftover

    wt = _wt()

    def kept(why: str, commits: tuple[str, ...] = (), count: int = -1) -> RunWorktreeReport:
        if remove and why:
            logger.warning("Run worktree %s kept: %s", path, why)
        return RunWorktreeReport(path, False, why, commits, count)

    try:
        if not path or not os.path.isdir(path) or os.path.islink(path):
            return RunWorktreeReport(path, False, "the folder is not there", (), -1)
        repo = repo_root(path)
        real = os.path.realpath(path)
        if repo is None or repo == real:
            return kept("it is not a worktree of a repository")
        expected = os.path.join(os.path.dirname(repo), _run_folder_name(repo, run_id))
        if wt._norm_path(expected) != wt._norm_path(path) or (
            wt._norm_path(real) != wt._norm_path(expected)
        ):
            return kept("it is not where this run's worktree goes")
        with _lock(expected):
            trees = wt._worktree_branches(repo)
            if not trees or wt._norm_path(expected) not in trees:
                return kept("the repository does not register it")
            commits, count = _commits_since(wt, expected, base)
            if not remove:
                return kept("", commits, count)
            why = ""
            if not base:
                if wt._lock_reason(repo, expected) != wt._GIT_ADD_LOCK_REASON:
                    why = "its add never returned and git does not lock it as unfinished"
            elif wt._resolve_commit(expected, "HEAD") != base:
                why = "it has commits" if count > 0 else "its HEAD moved"
            elif wt._checkout_filter(expected):
                why = "the repository configures a checkout filter"
            else:
                # --untracked-files=all: a status.showUntrackedFiles=no config must never
                # hide new files that ``git worktree remove`` would delete with the folder.
                status = wt._run_git(
                    [
                        "--no-optional-locks",
                        "status",
                        "--porcelain",
                        "--untracked-files=all",
                        "--ignore-submodules=all",
                    ],
                    expected,
                )
                if status.returncode != 0:
                    why = "git could not read its status"
                elif status.stdout.strip():
                    why = "it has uncommitted changes"
                elif ignored := _ignored_files(wt, expected):
                    why = f"it holds ignored files ({ignored})"
                elif flagged := _flagged_files(wt, expected):
                    why = f"it holds files flagged assume-unchanged or skip-worktree ({flagged})"
            if why:
                return kept(why, commits, count)
            # Forced twice: git removes a locked tree only so; its own add lock marks it partial.
            force = [] if base else ["--force", "--force"]
            identity = leftover.folder_identity(expected)
            proc = wt._run_git(["worktree", "remove", *force, expected], repo)
            left: str | None = None
            if proc.returncode != 0:
                left = leftover.clear_half_removed(wt, repo, expected, identity)
    except Exception:  # noqa: BLE001 - no sandbox, no git: keep it
        logger.warning("Run worktree %s could not be checked; kept", path, exc_info=True)
        return RunWorktreeReport(path, False, "it could not be checked", (), -1)
    if proc.returncode != 0 and left != "":
        partly = f"{left}: " if left else ""
        return kept(partly + wt._git_error(proc), commits, count)
    logger.info("Run worktree %s removed", expected)
    return RunWorktreeReport(path, True, "", commits, count)


def _ignored_files(wt, path: str) -> str:
    """The first ignored paths in the worktree at *path*, ``""`` when none; ``"unknown"`` if git cannot say."""
    proc = wt._run_git(
        ["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"], path
    )
    if proc.returncode != 0:
        return "unknown"
    found = [p for p in proc.stdout.split("\0") if p]
    return ", ".join(found[:5]) + (f" and {len(found) - 5} more" if len(found) > 5 else "")


def _flagged_files(wt, path: str) -> str:
    """The first flagged tracked files in the worktree at *path*, returned as :func:`_ignored_files`.

    Flagged means assume-unchanged (``ls-files -v`` tags it in lowercase) or
    skip-worktree (``S``), which ``git status`` and ``git worktree remove`` both
    skip. Only a flagged file still in the folder counts: an absent one (a sparse
    checkout leaves skipped files out) holds nothing a removal could lose. The
    presence check uses the exact bytes git listed, whatever the locale, and a
    name shows U+FFFD for a byte that is not UTF-8.
    """
    proc = wt._run_git(["ls-files", "-z", "-v"], path, stdout_decoder=utf8_path_stdout)
    if proc.returncode != 0:
        return "unknown"
    found = [
        entry[2:]
        for entry in proc.stdout.split("\0")
        if (entry[:1] == "S" or entry[:1].islower()) and _in_folder(path, entry[2:])
    ]
    shown = ", ".join(found[:5]).encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    return shown + (f" and {len(found) - 5} more" if len(found) > 5 else "")


def _in_folder(path: str, name: str) -> bool:
    """Whether git's ``/``-separated *name* is in the folder *path*."""
    if os.name == "nt":
        # The path flavour, not IS_WINDOWS. Unprefixed, Win32 refuses a path past 260
        # characters, which git writes under core.longpaths.
        full = os.path.abspath(path) + "\\" + name.replace("/", "\\")
        if not full.startswith(("\\\\?\\", "\\\\.\\")):
            full = "\\\\?\\UNC\\" + full[2:] if full.startswith("\\\\") else "\\\\?\\" + full
        return os.path.lexists(full)
    return os.path.lexists(os.path.join(os.fsencode(path), name.encode("utf-8", "surrogateescape")))


def remove_crewmate_worktrees(
    workspace_dir: str,
    slug: str,
    live_workers: Collection[str] | None = None,
    keep_shared: Collection[str] = (),
) -> tuple[list[str], list[str]]:
    """Remove crewmate *slug*'s worktrees, its workers' included; ``(removed, kept)``.

    Found by listing ``<workspace>/worktrees/<slug>``. Each goes with ``git worktree
    remove`` (never ``--force``, but twice for one still locked as unprepared, which
    git removes no other way), a shared one and a worker's own one under
    ``workers/`` alike, only when :func:`is_provably_disposable` proves it holds
    nothing a removal would lose, on whatever branch it has: the crewmate is gone,
    so no later worktree depends on which one. *live_workers* are the slot keys of
    the workers that may be working in their folder now (an open session, a start
    still running): theirs are kept, and nothing else in their folders is unlinked
    or removed, since a clean worktree is no proof that nothing runs in it.
    ``None`` means that cannot be told (a process with no slot map), and keeps
    every worker's own folder that way. A shared worktree in *keep_shared* (real
    paths) stays too: a session may still resume into it. Every kept one is listed
    in ``kept``, and one git left half-removed is cleared as
    :func:`~kiro_crew.crewmate_worktree_leftover.clear_half_removed` says, or
    recorded for :func:`ensure` to clear once nothing in it is held. Branches
    stay, and the repository's own checkout is never touched. A link where the folder
    should be is not followed.
    """
    wt = _wt()
    root = _root(workspace_dir, slug)
    if (
        is_link_or_junction(os.path.dirname(root))
        or is_link_or_junction(root)
        or not os.path.isdir(root)
    ):
        return [], []
    live = None if live_workers is None else {_name(worker) for worker in live_workers}
    shared = _unless_disposable(None)
    removed: list[str] = []
    kept: list[str] = []
    for item in sorted(os.scandir(root), key=lambda e: e.name):
        if is_link_or_junction(item.path) or not item.is_dir(follow_symlinks=False):
            continue
        if item.name == WORKERS_DIR:
            try:
                workers = sorted(os.scandir(item.path), key=lambda e: e.name)
            except OSError:
                logger.warning(
                    "Bot worker folders %s could not be listed", item.path, exc_info=True
                )
                workers = []
            for worker in workers:
                # A worker that may still run there keeps its whole folder as it
                # is: its worktrees are listed as kept and nothing in it is unlinked.
                may_run = live is None or worker.name in live
                if is_link_or_junction(worker.path):
                    if not may_run:
                        _unlink_link(worker.path)
                elif worker.is_dir(follow_symlinks=False):
                    keep_reason = _bot_deletion_keep_reason(live, worker.name)
                    _remove_worker_dir(
                        wt, worker.path, removed, kept, keep_reason, tidy=not may_run
                    )
            with contextlib.suppress(OSError):
                os.rmdir(item.path)
            continue
        held = os.path.realpath(item.path) in keep_shared
        _remove_one(wt, item.path, removed, kept, _held_shared if held else shared)
    with contextlib.suppress(OSError):
        os.rmdir(root)  # only once empty; rmdir never follows a link
    return removed, kept


def remove_worker_worktrees(
    workspace_dir: str,
    slug: str,
    worker: str,
    prefix: str = BRANCH_PREFIX,
) -> tuple[list[str], list[str]]:
    """Remove *worker*'s own worktrees under crewmate *slug*; ``(removed, kept)``.

    Each one is removed only when :func:`is_provably_disposable` proves it holds
    nothing a removal would lose, on the worker's own branch
    (:func:`worker_branch_for` with *prefix*): a worktree made again later starts
    on that branch, so removing one on another would leave the worker on the wrong
    branch. The worker's folders go once empty. The Bot's shared worktrees are
    untouched.
    """
    wt = _wt()
    root = _root(workspace_dir, slug)
    base = _worker_dir(workspace_dir, slug, worker)
    above = (os.path.dirname(root), root, os.path.dirname(base), base)
    if any(is_link_or_junction(p) for p in above) or not os.path.isdir(base):
        return [], []
    removed: list[str] = []
    kept: list[str] = []
    own = _unless_disposable(lambda repo: worker_branch_for(slug, worker, repo, prefix))
    _remove_worker_dir(wt, base, removed, kept, own)
    return removed, kept


def _remove_worker_dir(
    wt,
    base: str,
    removed: list[str],
    kept: list[str],
    keep_reason: _KeepReason,
    *,
    tidy: bool = True,
) -> None:
    """Remove the worktrees found within :data:`_MAX_SUBPATH` folders of *base*, then tidy *base*.

    A folder holding a ``.git`` entry is a worktree and is not searched further.
    Links are never followed, nor is a folder that became one by the time the walk
    descends into it. *keep_reason* is passed to :func:`_remove_one`.

    Tidying unlinks the links in *base* (their targets are left as they are) and
    removes the folders left empty, *base* included. It runs only with *tidy* and
    once every worktree found was removed: a worktree that stays may be used again,
    and the edition's layout around it (a dependency link, a folder it made) is
    part of what it needs, so nothing beside a kept worktree goes. A *base* that
    could not be listed is not tidied either.
    """

    def remove_worktrees(folder: str, depth: int) -> None:
        if is_link_or_junction(folder):
            return
        for item in sorted(os.scandir(folder), key=lambda e: e.name):
            if is_link_or_junction(item.path) or not item.is_dir(follow_symlinks=False):
                continue
            if os.path.lexists(os.path.join(item.path, ".git")):
                _remove_one(wt, item.path, removed, kept, keep_reason)
            elif depth < _MAX_SUBPATH:
                remove_worktrees(item.path, depth + 1)

    def tidy_up(folder: str, depth: int) -> None:
        if is_link_or_junction(folder):
            _unlink_link(folder)
            return
        for item in sorted(os.scandir(folder), key=lambda e: e.name):
            if is_link_or_junction(item.path):
                _unlink_link(item.path)
                continue
            if not item.is_dir(follow_symlinks=False):
                continue
            if os.path.lexists(os.path.join(item.path, ".git")):
                continue  # a worktree made after the removal pass is left alone
            if depth < _MAX_SUBPATH:
                tidy_up(item.path, depth + 1)
            with contextlib.suppress(OSError):
                os.rmdir(item.path)  # only once empty; rmdir never follows a link

    kept_before = len(kept)
    try:
        remove_worktrees(base, 1)
    except OSError:
        logger.warning("Bot worker folder %s could not be listed", base, exc_info=True)
        return
    if not tidy or len(kept) > kept_before:
        return
    try:
        tidy_up(base, 1)
    except OSError:
        logger.warning("Bot worker folder %s could not be tidied", base, exc_info=True)
    with contextlib.suppress(OSError):
        os.rmdir(base)


def _unlink_link(path: str) -> None:
    """Remove the link or junction at *path* itself, never its target; a failure leaves it."""
    try:
        unlink_link_or_junction(path)
    except OSError:
        logger.warning("Bot worker folder link %s could not be removed", path, exc_info=True)


#: ``keep_reason(wt, repo, dest)``: why the worktree *dest* of *repo* stays, ``""`` to remove it.
_KeepReason = Callable[[Any, str, str], str]


def _held_shared(_wt, _repo: str, _dest: str) -> str:
    """Bot deletion's *keep_reason* for a shared worktree a session may still resume into."""
    return "a session may still resume into it"


def _bot_deletion_keep_reason(live: set[str] | None, folder: str) -> _KeepReason:
    """Bot deletion's *keep_reason* for the worker folder *folder*, given the *live* folder names.

    Each worktree of a worker that may be working there now is kept, whatever it
    holds; ``None`` (no slot map to ask) keeps every worker's. The rest go only
    when :func:`is_provably_disposable` clears them, on any branch.
    """
    if live is None:
        why = "no session list to tell whether its worker still runs there"
    elif folder in live:
        why = "its worker's session is open or still running there"
    else:
        return _unless_disposable(None)
    return lambda _wt, _repo, _dest: why


def _unless_disposable(own_branch: Callable[[str], str] | None) -> _KeepReason:
    """A *keep_reason* that keeps whatever :func:`is_provably_disposable` does not clear.

    ``own_branch(repo)`` is the branch the worktree must be on; ``None`` takes any.
    """
    # Imported here, not at module scope: config reads BRANCH_PREFIX from this module on
    # the MCP listing path, and the disposability check only runs when a worktree is removed.
    from kiro_crew.crewmate_worktree_disposable import is_provably_disposable

    def keep_reason(wt, repo: str, dest: str) -> str:
        branch = own_branch(repo) if own_branch is not None else None
        disposable, why = is_provably_disposable(
            wt, repo, dest, branch, own_locks=_UNPREPARED_LOCK_REASONS
        )
        return "" if disposable else why

    return keep_reason


def _remove_one(
    wt, dest: str, removed: list[str], kept: list[str], keep_reason: _KeepReason
) -> None:
    """``git worktree remove`` *dest* unless *keep_reason* names a reason, then release it.

    Holds the lookup's lock for *dest*, so a worker turn reopening it waits.
    """
    with _lock(dest):
        _remove_one_locked(wt, dest, removed, kept, keep_reason)


def _remove_one_locked(
    wt, dest: str, removed: list[str], kept: list[str], keep_reason: _KeepReason
) -> None:
    from kiro_crew import crewmate_worktree_leftover as leftover

    force: list[str] = []
    try:
        repo = repo_root(dest) or ""
        # Read before the check, so an entry saved after it is never recorded for removal.
        entries = leftover.folder_entries(dest)
        if not repo or repo == os.path.realpath(dest):
            why = "it is not a worktree of a repository"
        elif wt._lock_reason(repo, dest) in _UNPREPARED_LOCK_REASONS:
            # Its own keep reasons (a live worker) and proof it holds nothing; git
            # then removes a locked worktree only when forced twice.
            why = keep_reason(wt, repo, dest) or _unprepared_keep_reason(wt, repo, dest)
            force = ["--force", "--force"]
        else:
            why = keep_reason(wt, repo, dest)
        if why:
            logger.warning("Bot worktree %s kept: %s", dest, why)
            kept.append(dest)
            return
        identity = leftover.folder_identity(dest)
        proc = wt._run_git(["worktree", "remove", *force, dest], repo)
    except Exception:  # noqa: BLE001 - no sandbox, no git: keep it
        logger.warning("Bot worktree %s could not be removed", dest, exc_info=True)
        kept.append(dest)
        return
    if proc.returncode != 0:
        left = leftover.clear_half_removed(wt, repo, dest, identity)
        if left == leftover.PARTLY_REMOVED:
            leftover.record_half_removed(repo, dest, identity, entries)
        if left != "":
            partly = f"{left}: " if left else ""
            logger.warning("Bot worktree %s kept: %s%s", dest, partly, wt._git_error(proc))
            kept.append(dest)
            return
    removed.append(dest)
    _release(repo, dest)


def _release(repo: str, dest: str) -> None:
    """The edition's ``release_worktree(repo, dest)`` for a worktree that is gone; never raises."""
    release = _runtime_hook("release_worktree")
    if release is not None:
        try:
            release(repo, dest)
        except Exception:  # noqa: BLE001 - the worktree is gone either way
            logger.warning("Bot worktree %s: release_worktree failed", dest, exc_info=True)


def remove_for_member(
    name: str,
    config,
    live_workers: Collection[str] | None = None,
    keep_shared: Collection[str] = (),
) -> tuple[list[str], list[str]] | None:
    """Remove the worktrees of crewmate *name* (its record read from *config*). Best-effort.

    Called when the crewmate is deleted; never raises, so it cannot block that.
    *live_workers* and *keep_shared* are as :func:`remove_crewmate_worktrees` takes them. Returns
    ``(removed, kept)`` as that does, or ``None`` when the worktrees could not be
    looked at at all.
    """
    from kiro_crew.config import loader
    from kiro_crew.members import member_slug

    record = getattr(config, "agents", {}).get(name)
    if record is None:
        return [], []
    try:
        workspace = str(loader.workspace_dir_for(getattr(record, "workspace", "") or None))
        removed, kept = remove_crewmate_worktrees(
            workspace, member_slug(name, config), live_workers, keep_shared
        )
    except Exception:  # noqa: BLE001 - never blocks the crewmate's removal
        logger.warning("worktrees of %s were not removed", name, exc_info=True)
        return None
    if kept:
        logger.warning("kept %d worktree(s) of %s: %s", len(kept), name, kept)
    return removed, kept


def worker_folder_for(name: str, config, worker: str) -> str | None:
    """The folder holding *worker*'s own worktrees under crewmate *name*, else ``None``.

    Real path, not created. ``None`` when *name* has no record or no *worker* is given.
    """
    from kiro_crew.config import loader
    from kiro_crew.members import member_slug

    record = getattr(config, "agents", {}).get(name)
    if record is None or not worker:
        return None
    workspace = str(loader.workspace_dir_for(getattr(record, "workspace", "") or None))
    return _worker_dir(workspace, member_slug(name, config), worker)


def rebuild_worker_worktree(
    slug: str,
    workspace_dir: str,
    repo: str,
    project: str,
    worker: str,
    prefix: str = BRANCH_PREFIX,
) -> CrewmateWorktree | None:
    """Make *worker*'s own worktree of *repo* again at its place, when the missing *project* is in it.

    *project* is a folder a removed worktree held (a saved project written back over
    a close's move, or a person's pick). The worktree comes back at the same path on
    the worker's own branch (:func:`ensure`), so *project* names its folder again.
    Raises :class:`WorktreeRefused`, creating nothing, when *project* is outside the
    worker's own folder: its real path is outside it, or a link below the workspace
    leads to the worker's folder (the folder itself included). The two are compared
    as real paths, so a link above the workspace (a home folder reached through
    one) changes nothing. ``None``, creating nothing, when *project* lies in the
    worker's folder but not where its worktree of *repo* goes.
    """
    # Built on the workspace's real path, so it differs from its own real path only
    # when a link below the workspace is on the way.
    own = _worker_dir(workspace_dir, slug, worker)
    real = os.path.realpath(project)
    if os.path.realpath(own) != own or not _contains(own, real):
        raise WorktreeRefused(f"{project} is not in worker {worker}'s own folder")
    subpath = _worker_subpath(repo)
    dest = worker_path_for(workspace_dir, slug, worker, subpath) if subpath is not None else ""
    if not dest or not _contains(dest, real):
        return None
    if os.path.lexists(os.path.join(dest, ".git")):
        # One still locked as unprepared goes through ensure(), which makes it again,
        # so a picked project in it never runs in a tree the edition did not prepare.
        unprepared = _wt()._lock_reason(repo, dest) in _UNPREPARED_LOCK_REASONS
        return ensure(slug, workspace_dir, repo, prefix, worker) if unprepared else None
    # A start in the missing folder (an agent process given it as its cwd) may have
    # made it again empty; only empty folders go, so anything holding a file stays
    # and ensure() refuses the place.
    _remove_empty_folders(dest)
    return ensure(slug, workspace_dir, repo, prefix, worker)


def _remove_empty_folders(top: str) -> None:
    """Remove the folders under *top*, *top* included, that hold nothing; links are never followed."""
    if is_link_or_junction(top) or not os.path.isdir(top):
        return
    for folder, _dirs, _files in os.walk(top, topdown=False, followlinks=False):
        with contextlib.suppress(OSError):
            os.rmdir(folder)  # refuses a folder that holds anything


def remove_for_worker(name: str, config, worker: str) -> tuple[list[str], list[str]] | None:
    """Remove *worker*'s own worktrees under crewmate *name*. Best-effort.

    Called when the worker's session is closed; never raises, so it cannot fail
    that. Returns ``(removed, kept)`` as :func:`remove_worker_worktrees` does, or
    ``None`` when they could not be looked at at all.
    """
    from kiro_crew.config import loader
    from kiro_crew.members import member_slug

    record = getattr(config, "agents", {}).get(name)
    if record is None or not worker:
        return [], []
    try:
        workspace = str(loader.workspace_dir_for(getattr(record, "workspace", "") or None))
        prefix = getattr(getattr(config, "agent", None), "member_branch_prefix", BRANCH_PREFIX)
        removed, kept = remove_worker_worktrees(
            workspace, member_slug(name, config), worker, prefix or BRANCH_PREFIX
        )
    except Exception:  # noqa: BLE001 - never fails the worker's close
        logger.warning("worktrees of %s worker %s were not removed", name, worker, exc_info=True)
        return None
    if kept:
        logger.warning("kept %d worktree(s) of %s worker %s: %s", len(kept), name, worker, kept)
    return removed, kept
