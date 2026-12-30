# SPDX-License-Identifier: Apache-2.0
"""Whether a Bot's worktree can be removed without losing anything.

:func:`is_provably_disposable` is what a worker's close asks before ``git worktree
remove`` runs on the worker's own worktree, what the Bot's deletion
(:mod:`kiro_crew.crewmate_worktree`) asks before it runs on any of the Bot's
worktrees, the shared one included, and what :func:`~kiro_crew.crewmate_worktree.ensure`
asks before it makes again a worktree whose preparation never finished. It keeps
the worktree for anything the removal would lose that ``git worktree remove`` does
not itself refuse for: what ``status`` lists, a change a config or an index flag
hides from it, what the worktree's own git folder holds, a submodule folder's
files, a commit, tag, tree or blob only that git folder reaches. Anything it
cannot read keeps the worktree too. :func:`remove_dead_add` removes a tree a
``git worktree add`` that died left partial, while it holds only HEAD's own files.
Every function here blocks; callers run them off the event loop.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import stat
import tempfile
import time
from pathlib import PurePosixPath

from kiro_crew.bounded_read import bounded_read
from kiro_crew.pinned_fs import PinnedPathRefusal, open_pinned_descendant_dir
from kiro_crew.platform_compat_links import is_link_or_junction, lstat_is_name_surrogate
from kiro_crew.subprocess_utf8 import utf8_path_stdout

logger = logging.getLogger(__name__)

#: ``-c`` overrides for every git read in :func:`is_provably_disposable`: a command-line
#: ``-c`` beats repository and user config, so neither can hide a worktree's state
#: (untracked files, a stale untracked cache, a modification the stat check skips, an
#: untracked file folded onto a tracked one differing only in case; on a
#: case-insensitive filesystem the override can only make status list more, which
#: keeps the worktree). An executable-bit change is shown by :data:`_KEEP_FILE_MODE`.
_SHOW_ALL_STATE = (
    "-c",
    "status.showUntrackedFiles=all",
    "-c",
    "core.untrackedCache=false",
    "-c",
    "core.ignoreStat=false",
    "-c",
    "core.checkStat=default",
    "-c",
    "core.trustctime=true",
    "-c",
    "diff.ignoreSubmodules=all",
    "-c",
    "core.ignoreCase=false",
)
#: Added to the status read only where the worktree's own filesystem keeps the
#: executable bit (:func:`_exec_bit_kept`). Where it keeps none (FAT, exFAT, a WSL ``/mnt/c`` mount,
#: Windows) every file reads as executable, or none does, so git turns ``core.fileMode``
#: off at clone, and forcing it on would list every tracked file as changed.
_KEEP_FILE_MODE = ("-c", "core.fileMode=true")
#: A gitlink's mode in ``ls-files -s``: a submodule.
_GITLINK_MODE = "160000"


def is_provably_disposable(
    wt, repo: str, dest: str, own_branch: str | None, *, own_locks: tuple[str, ...] = ()
) -> tuple[bool, str]:
    """Whether removing the worktree *dest* of *repo* provably loses nothing, and if not, why.

    The check a Bot's worktrees get: a worker's close asks it of the worker's own,
    the Bot's deletion asks it before it removes any of them, and a remake asks it of
    one whose preparation never finished. Removable only when
    ALL hold, each status read with
    :data:`_SHOW_ALL_STATE`: git lists *dest* as a worktree of *repo*, not locked,
    on a branch (a detached HEAD's commits may be on no branch) that is
    *own_branch* unless that is ``None``; the repository names no checkout filter;
    its own git folder holds only entries known to be safe, ``AUTO_MERGE`` only
    while it names ``HEAD``'s tree (:func:`_git_folder_keep_reason`); no submodule
    folder holds anything and no gitlink is staged at another commit
    (:func:`submodule_keep_reason`, read before ``status`` so no submodule's
    own commands run); no commit or tag is reached only by what this
    worktree's own git folder records, its ``HEAD`` reflog, per-worktree refs and
    their reflogs, ``ORIG_HEAD``, ``REBASE_HEAD`` and ``FETCH_HEAD``, and every tree
    or blob those name is held by a shared ref through tags and trees alone
    (:func:`_commit_keep_reason`); ``status`` lists nothing at all, untracked and
    ignored files included, never entering a submodule, and opens every folder;
    and no tracked file flagged
    assume-unchanged or skip-worktree is edited or deleted (:func:`_flagged_changes`);
    and it has no settings of its own, sparse checkout among them
    (:func:`_worktree_settings_keep_reason`). Ignored files keep it: a ``.env`` or a notes file
    is ignored as often as build output is, and only a person can tell them apart.
    Anything else, a read that fails or times out included, is a reason to keep
    it. A lock whose reason is one of *own_locks* (the gateway's own, which it lays
    and lifts itself) is no reason to keep it, nor is the ``locked`` file it writes in the git
    folder. Never raises.
    """
    try:
        why = _keep_reason(wt, repo, dest, own_branch, own_locks)
    except Exception as exc:  # noqa: BLE001 - a check that cannot finish proves nothing
        why = f"it could not be checked ({type(exc).__name__})"
    return not why, why


def remove_dead_add(wt, repo: str, dest: str) -> str:
    """Remove the worktree *dest* left locked ``initializing`` by a dead add; "" or why it is kept.

    Git writes that lock before its add checks out a file and lifts it when the
    checkout ends. The caller holds the lookup's lock for *dest*, so only a git that
    outlived its gateway could still be adding there, and no add runs past
    ``_GIT_TIMEOUT``: a ``locked`` file older than that was left by an add that died.
    Its tree goes only while it holds nothing but HEAD's own files as HEAD has them
    (:func:`_beyond_heads_files`), all that a dying add checks out (every one, whole,
    once git wrote the index, which it does only after its checkout), and its own git
    folder nothing that is not the add's (:func:`_dead_add_git_keep_reason`): a build
    before the refusal handed such a tree to the Bot's worker, and work done in it
    keeps it. The folder goes by descriptor along *dest*, which is real as made, so a
    link on that path removes nothing, and only while it is the folder whose lock was
    read; then git drops the registration with its lock. A younger lock, one that
    cannot be read, a platform that cannot pin a tree walk (Windows) or a removal that
    leaves anything keeps it.
    """
    from kiro_crew import pinned_fs

    try:
        folder = _own_git_folder(wt, dest)
        here = os.lstat(dest)
        locked = os.stat(os.path.join(folder, "locked")) if folder else None
        if locked is None:
            return "git could not read its lock"
        if time.time() - locked.st_mtime <= wt._GIT_TIMEOUT:
            return f"its add may still be running (locked under {wt._GIT_TIMEOUT} s ago)"
        if why := _dead_add_git_keep_reason(wt, repo, dest, folder):
            return why
        if (exec_kept := _exec_bit_kept(dest)) is None:
            return "could not check whether its filesystem keeps the executable bit"
        finished = os.path.lexists(os.path.join(folder, "index"))

        def checked(root_fd: int, _tree: object) -> str | None:
            if not os.path.samestat(os.fstat(root_fd), here):
                return "it is not the folder checked"
            try:
                return _beyond_heads_files(wt, dest, root_fd, exec_kept, finished)
            except Exception as exc:  # noqa: BLE001 - a check that cannot finish proves nothing
                return f"it could not be checked ({type(exc).__name__})"

        removal = pinned_fs.remove_tree_pinned(
            dest, what="unfinished Bot worktree", approve=checked, refusal=OSError
        )
    except (OSError, wt.SandboxUnavailable) as exc:
        return f"it could not be removed ({exc})"
    if not removal.removed:
        return removal.reason or f"{removal.survivors} of its entries could not be removed"
    if not wt._deregister_missing(repo, dest):
        return "git still lists it"
    logger.warning("Bot worktree %s was from an add that did not finish; making it again", dest)
    return ""


def _dead_add_git_keep_reason(wt, repo: str, dest: str, folder: str) -> str:
    """Why the worktree *dest*'s own git *folder* keeps it, ``""`` when it holds only the add's.

    The folder goes with the tree, so it is asked what :func:`is_provably_disposable`
    asks of one: that *dest* is on a branch, that the folder holds only entries known
    to be safe (the add's own ``locked`` and the empty ``index.lock`` its checkout
    leaves among them: git writes the index into that file only after the checkout,
    so one with content, or that is not a plain file, is a write git did not finish),
    that an index, where there is one, stages nothing beyond HEAD, that the worktree
    has no settings of its own, and that no commit, tag, tree or blob only the folder
    reaches would be lost. A check that cannot finish keeps it.
    """
    try:
        entry = _worktree_entry(wt, repo, dest)
        if entry is None:
            return "git does not list it as a worktree of its repository"
        if not entry.get("branch"):
            return "its HEAD is detached"
        if os.path.lexists(os.path.join(folder, "index")):
            staged = wt._run_git(
                ["diff-index", "--cached", "--quiet", "--ignore-submodules=none", "HEAD", "--"],
                dest,
                env=_offline_env(),
            )
            if staged.returncode == 1:
                return "its index stages changes HEAD does not hold"
            if staged.returncode != 0:
                return "git could not read its index"
        with contextlib.suppress(FileNotFoundError):
            index_lock = os.lstat(os.path.join(folder, "index.lock"))
            if not stat.S_ISREG(index_lock.st_mode) or index_lock.st_size:
                return "its own git folder holds index.lock, an index write git did not finish"
        return (
            _git_folder_keep_reason(folder, also_safe=("locked", "index.lock"))
            or _worktree_settings_keep_reason(wt, repo, dest, folder)
            or _commit_keep_reason(wt, repo, dest)
        )
    except Exception as exc:  # noqa: BLE001 - a check that cannot finish proves nothing
        return f"it could not be checked ({type(exc).__name__})"


def _beyond_heads_files(wt, dest: str, root_fd: int, exec_kept: bool, finished: bool) -> str | None:
    """What the tree open at *root_fd* holds beyond HEAD's own files as HEAD has them, else None.

    Each file and link in it, git's own ``.git`` file aside, must be one HEAD lists at
    that path, of that kind, with that blob, or for a file the start of it: git creates
    a file and then writes it, so the add's death can cut one short
    (:func:`_holds_heads_file`). With *finished* (git wrote the index, so its checkout
    had ended) none is cut short and none of HEAD's is missing: either is a worker's
    change. A file's executable bit must be HEAD's where the
    filesystem keeps one (*exec_kept*, :func:`_exec_bit_kept`). A link's blob is its
    target, never followed. Folders are walked, not compared: an empty one loses
    nothing. A file git converted on checkout (an ``eol`` or ``ident`` attribute)
    differs from its blob and keeps the tree, as does a HEAD git cannot list or a
    folder the walk cannot open (the caller turns that raise into a refusal). Git
    reads here are offline (:func:`_offline_env`): an object a partial clone left out
    keeps the tree rather than being fetched.
    """
    listed = wt._run_git(
        ["ls-tree", "-r", "-z", "--full-tree", "HEAD"],
        dest,
        env=_offline_env(),
        stdout_decoder=utf8_path_stdout,
    )
    if listed.returncode != 0:
        return "git could not list its HEAD"
    heads: dict[str, tuple[str, str]] = {}
    for line in listed.stdout.split("\0"):
        if not line:
            continue
        meta, _, path = line.partition("\t")
        mode, _, oid = meta.split()
        heads[path] = (mode, oid)
    seen: set[str] = set()
    for top, dirs, files, top_fd in os.fwalk(
        ".", dir_fd=root_fd, follow_symlinks=False, onerror=_raise
    ):
        for name in (*dirs, *files):
            rel = os.path.normpath(os.path.join(top, name))
            kind = os.stat(name, dir_fd=top_fd, follow_symlinks=False).st_mode
            if stat.S_ISDIR(kind) or rel == ".git":
                continue
            mode, oid = heads.get(rel, ("", ""))
            if stat.S_ISLNK(kind) and mode == "120000":
                target = os.fsencode(os.readlink(name, dir_fd=top_fd))
                held = _blob_id(oid, target) == oid
            elif stat.S_ISREG(kind) and mode in ("100644", "100755"):
                executable = (mode == "100755") if exec_kept else None
                held = _holds_heads_file(wt, dest, name, top_fd, (oid, executable), finished)
            else:
                held = False
            if not held:
                return f"it holds {rel}, which is not HEAD's"
            seen.add(rel)
    missing = [p for p, (m, _) in heads.items() if m != _GITLINK_MODE and p not in seen]
    if finished and missing:
        return f"it lacks {min(missing)}, which HEAD has"
    return None


#: The largest HEAD file whose start a cut-short write is compared with: git reads that
#: blob back whole. A larger one cut short keeps the tree.
_CUT_SHORT_MAX = 64 << 20


def _holds_heads_file(
    wt, dest: str, name: str, dir_fd: int, blob: tuple[str, bool | None], finished: bool
) -> bool:
    """Whether the file *name* in *dir_fd* holds HEAD's *blob* (id, executable) or its start.

    Opened without following a link. Its executable bit must be HEAD's unless that is
    ``None``: git makes the file with its mode before it writes it. Its content is
    hashed; one that is not the blob is compared with the start of the blob git reads
    back, offline, when the blob is longer and at most :data:`_CUT_SHORT_MAX` bytes,
    and never when *finished*.
    """
    oid, executable = blob
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
    with open(os.open(name, flags, dir_fd=dir_fd), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            return False
        if executable is not None and bool(info.st_mode & stat.S_IXUSR) != executable:
            return False
        digest = _blob_hash(oid, info.st_size)
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
        if digest.hexdigest() == oid:
            return True
        if finished or info.st_size >= _CUT_SHORT_MAX:
            return False
        handle.seek(0)
        start = bounded_read(handle, info.st_size + 1)
    env = _offline_env()
    sized = wt._run_git(["cat-file", "-s", oid], dest, env=env)
    size = int(sized.stdout) if sized.returncode == 0 and sized.stdout.strip().isdigit() else -1
    if not len(start) < size <= _CUT_SHORT_MAX:
        return False
    read = wt._run_git(["cat-file", "blob", oid], dest, env=env, stdout_decoder=utf8_path_stdout)
    whole = read.stdout.encode("utf-8", "surrogateescape")
    return read.returncode == 0 and len(whole) == size and whole.startswith(start)


def _blob_hash(oid: str, size: int) -> "hashlib._Hash":
    """A hash of git's blob header for *size* bytes, in the algorithm *oid* is written in."""
    algo = "sha1" if len(oid) == 40 else "sha256"
    return hashlib.new(algo, b"blob %d\0" % size, usedforsecurity=False)


def _blob_id(oid: str, body: bytes) -> str:
    """The git blob id of *body*, in the algorithm *oid* is written in."""
    digest = _blob_hash(oid, len(body))
    digest.update(body)
    return digest.hexdigest()


def _keep_reason(
    wt, repo: str, dest: str, own_branch: str | None, own_locks: tuple[str, ...] = ()
) -> str:
    entry = _worktree_entry(wt, repo, dest)
    if entry is None:
        return "git does not list it as a worktree of its repository"
    if "locked" in entry and entry["locked"] not in own_locks:
        return "it is locked"
    branch = entry.get("branch", "").removeprefix("refs/heads/")
    if not branch:
        return "its HEAD is detached"
    if own_branch is not None and branch != own_branch:
        return f"it is on {branch!r}, not {own_branch!r}"
    if wt._checkout_filter(dest):
        return "the repository configures a checkout filter"
    folder = _own_git_folder(wt, dest)
    if not folder:
        return "git could not read its state"
    from kiro_crew.crewmate_worktree_history import auto_merge_names_heads_tree

    also_safe: tuple[str, ...] = ("locked",) if "locked" in entry else ()
    if auto_merge_names_heads_tree(wt, dest, folder):
        also_safe += ("AUTO_MERGE",)
    if why := _git_folder_keep_reason(folder, also_safe=also_safe):
        return why
    if why := _worktree_settings_keep_reason(wt, repo, dest, folder):
        return why
    if why := submodule_keep_reason(wt, dest):
        return why
    if why := _commit_keep_reason(wt, repo, dest):
        return why
    # Asked of the checkout, not of its git folder: that one sits with the
    # repository, which can be on another mount than the worktree. A probe that
    # cannot run keeps the worktree: an executable-bit change the repository hides
    # with core.fileMode=false would otherwise read as clean and be removed.
    exec_bit_kept = _exec_bit_kept(dest)
    if exec_bit_kept is None:
        return "could not check whether its filesystem keeps the executable bit"
    status = wt._run_git(
        [
            *_SHOW_ALL_STATE,
            *(_KEEP_FILE_MODE if exec_bit_kept else ()),
            "--no-optional-locks",
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--ignored=matching",
            "--ignore-submodules=all",
        ],
        dest,
        env=wt._c_locale_env(),
    )
    if status.returncode != 0:
        return "git could not read its status"
    # A folder git cannot open is only warned about, exit 0, and never listed.
    if _UNREADABLE_FOLDER in (status.stderr or ""):
        return "it holds a folder git cannot read"
    if listed := [line[3:] for line in status.stdout.split("\0") if line]:
        return f"it holds changed, untracked or ignored files ({_first(listed)})"
    if flagged := _flagged_changes(wt, dest):
        return f"it holds files flagged assume-unchanged or skip-worktree ({flagged})"
    return ""


#: What ``git status`` writes to stderr for a folder it cannot open. Git words that
#: warning in the user's language, so the status that reads it runs in the C locale.
_UNREADABLE_FOLDER = "could not open directory"
#: The files a worktree's own git folder holds that lose nothing once ``status`` is
#: clean, measured on git 2.50.1: a fresh worktree leaves ``HEAD``, ``ORIG_HEAD``,
#: ``commondir``, ``gitdir``, ``index``, ``logs/HEAD`` and an empty ``refs/``; a
#: commit, checkout, fetch, pull, reset and gc add ``COMMIT_EDITMSG`` and
#: ``FETCH_HEAD``; on git 2.47.3 a rebase that stopped and went on leaves
#: ``REBASE_HEAD``, whose commit :func:`_commit_keep_reason` reads as it does
#: ``ORIG_HEAD``'s; sparse checkout adds ``config.worktree`` and ``info/sparse-checkout``,
#: which :func:`_worktree_settings_keep_reason` reads. ``refs/`` and ``logs/refs/`` hold the per-worktree refs and their reflogs, which
#: :func:`_commit_keep_reason` reads. ``AUTO_MERGE`` is safe only while it names
#: ``HEAD``'s tree, as a finished rebase, cherry-pick or ``pull --rebase`` leaves it
#: on git 2.47.3 (the next commit removes it; :func:`_keep_reason` asks). Anything
#: else, a paused operation's state (``rebase-apply``, ``MERGE_HEAD``, ``sequencer``,
#: ``BISECT_LOG``) or a file a later git adds, keeps the worktree: what is not known
#: to be safe is kept.
_SAFE_GIT_FILES = frozenset(
    {
        "HEAD",
        "ORIG_HEAD",
        "index",
        "commondir",
        "gitdir",
        "COMMIT_EDITMSG",
        "FETCH_HEAD",
        "REBASE_HEAD",
        "config.worktree",
        os.path.join("logs", "HEAD"),
        os.path.join("info", "sparse-checkout"),
    }
)
#: Folders of a worktree's own git folder whose whole content is read elsewhere.
_SAFE_GIT_TREES = ("refs", os.path.join("logs", "refs"))


def _own_git_folder(wt, dest: str) -> str:
    """The worktree *dest*'s own git folder (removed with it), ``""`` when git names none or a link."""
    gitdir = wt._run_git(["rev-parse", "--absolute-git-dir"], dest)
    folder = gitdir.stdout.strip() if gitdir.returncode == 0 else ""
    if not folder or os.path.islink(folder) or not os.path.isdir(folder):
        return ""
    return folder


def _git_folder_keep_reason(folder: str, also_safe: tuple[str, ...] = ()) -> str:
    """Why a worktree's own git *folder* keeps it, ``""`` when it holds only safe entries.

    *also_safe* names more entries that are safe here. Links are never followed, and
    an entry that cannot be listed keeps it.
    """
    from kiro_crew.crewmate_worktree import _contains  # circular: it imports this module

    try:
        for current, dirs, files in os.walk(folder, followlinks=False, onerror=_raise):
            rel = os.path.relpath(current, folder)
            if rel != "." and any(_contains(t, rel) for t in _SAFE_GIT_TREES):
                # A ref write git did not finish leaves its ``.lock``, which no ref
                # read lists, and it may be the only record of its commit.
                if unfinished := next((name for name in files if name.endswith(".lock")), ""):
                    entry = os.path.normpath(os.path.join(rel, unfinished))
                    return f"its own git folder holds {entry}, a ref write git did not finish"
                continue
            for name in files + [d for d in dirs if is_link_or_junction(os.path.join(current, d))]:
                entry = os.path.normpath(os.path.join(rel, name))
                if entry not in _SAFE_GIT_FILES and entry not in also_safe:
                    return f"its own git folder holds {entry}, not known to be safe to remove"
    except OSError:
        return "its own git folder could not be read"
    return ""


def _raise(error: OSError) -> None:
    raise error


#: Refs git keeps per worktree, removed with it.
_PER_WORKTREE_REFS = ("refs/worktree", "refs/bisect", "refs/rewritten")


def _commit_keep_reason(wt, repo: str, dest: str) -> str:
    """Why a commit, tag, tree or blob keeps the worktree *dest* of *repo*, ``""`` when none does.

    The worktree's own ``HEAD`` reflog, its per-worktree refs and their reflogs go
    with it, so a commit only they reach (made on a detached HEAD and left, kept by
    a ``refs/worktree/`` or ``refs/bisect/`` ref, or one such a ref pointed at
    before it moved) would be lost, as would a tag, tree or blob only they name.
    What survives is every shared ref and reflog plus the main checkout's
    ``HEAD``, read from *repo* with ``--single-worktree``. Branches and stashes are
    shared refs. Two ``rev-list`` walks ask, offline (:func:`_offline_env`), so
    neither fetches from a partial clone's remote. The first lists commits alone,
    opens no commit's tree and stops at the first: one only these names reach, a
    tag's commit included. Only once every commit stays does the second run, with
    ``--objects``: no commit is left to walk, so it opens no commit's tree and
    prints only what the names hold that no shared ref holds through tags and trees
    alone, a named tag, tree or blob and what a named tag points at, and
    ``--filter=tree:0`` keeps it from listing what a named tree holds. Its output
    grows with the names and the tag chains they start, never with a commit's files.
    (A shared ref that moves between the walks can leave the second a commit to
    walk: that keeps the worktree under the second walk's reason, which then names a
    commit, or, where a partial clone left the commit's tree out, as a read that
    fails.) A tag fetched by name whose commit a branch holds keeps the worktree that
    way, as does a tag ``fetch --tags`` refused to move, which only ``FETCH_HEAD``
    names though its remote still has it. A tree or blob a shared commit holds is not
    looked for, as that would read every shared tree, so naming one keeps the
    worktree too.

    The names go to git on standard input, so a history of any length stays under
    the platform's command-line limit (32,767 characters on Windows).
    """
    refs = wt._run_git(
        ["for-each-ref", "--format=%(objectname) %(refname)", *_PER_WORKTREE_REFS], dest
    )
    if refs.returncode != 0:
        return "git could not read its history"
    listed = [line.split(" ", 1) for line in refs.stdout.splitlines() if " " in line]
    reached = {tip for tip, _name in listed}
    # Each per-worktree ref's own reflog goes with the worktree too, so a commit a
    # ref pointed at before it moved is as much the worktree's as HEAD's history.
    for ref in ("HEAD", *(name for _tip, name in listed)):
        reflog = wt._run_git(["reflog", "show", "--format=%H", ref], dest)
        if reflog.returncode != 0:
            return "git could not read its history"
        reached.update(reflog.stdout.split())
    # ``%H`` is each entry's new endpoint only. The old one is the commit an entry
    # moved away from, and once the entry that made it is expired it is the only
    # record left (a detached commit, the reflog expired, then a checkout).
    from kiro_crew.crewmate_worktree_history import history_commits

    both = history_commits(wt, dest)
    if both is None:
        return "git could not read its history"
    reached.update(both)
    names = sorted(reached)
    if not names:
        return ""
    shared = ["--stdin", "--not", "--single-worktree", "--all", "--reflog"]
    listed_names = "".join(f"{name}\n" for name in names).encode()
    env = _offline_env()
    commits = wt._run_git(["rev-list", "-n", "1", *shared], repo, env=env, stdin=listed_names)
    if commits.returncode != 0:
        return "git could not read its history"
    if lost := commits.stdout.split(None, 1):
        return f"it holds a commit no shared branch, tag or reflog keeps ({lost[0][:12]})"
    others = wt._run_git(
        ["rev-list", "-n", "1", "--objects", "--filter=tree:0", *shared],
        repo,
        env=env,
        stdin=listed_names,
    )
    if others.returncode != 0:
        return "git could not read its history"
    if lost := others.stdout.split(None, 1):
        return (
            "it holds a tag, tree or blob no shared branch, tag or reflog"
            f" is known to keep ({lost[0][:12]})"
        )
    return ""


def _offline_env() -> dict[str, str]:
    """The environment for a history read that must never reach a remote.

    A partial clone's git fetches an object it left out from the remote it came
    from when a read needs one. ``GIT_NO_LAZY_FETCH`` (git 2.44 and later) stops
    that fetch, and an empty ``GIT_ALLOW_PROTOCOL`` refuses it on an older git, so
    such a read fails instead, and a read that fails keeps the worktree.
    """
    return {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}


def submodule_keep_reason(wt, dest: str) -> str:
    """Why a submodule of the worktree *dest* keeps it, ``""`` when none does.

    Read before any ``status``, which would otherwise enter a submodule and run
    that submodule's own configured commands. A submodule folder holding
    anything keeps it: a checked-out submodule (a ``.git`` there) or files
    written into an empty one, which ``status`` never lists and ``git worktree
    remove`` deletes. So does a gitlink whose staged commit differs from
    ``HEAD``'s, which ``status --ignore-submodules=all`` does not show. An empty
    or missing folder, as ``git worktree add`` leaves every submodule, holds
    nothing. :func:`~kiro_crew.crewmate_worktree.remove_run_worktree` asks it of
    an isolated run's worktree too.
    """
    index = wt._run_git(["ls-files", "-z", "-s"], dest, stdout_decoder=utf8_path_stdout)
    if index.returncode != 0:
        return "git could not read its index"
    staged = _gitlinks(index.stdout, 1)
    if not staged:
        return ""
    for path in staged:
        if _holds_anything(dest, path):
            return f"it holds files in a submodule folder ({_shown(path)})"
    # The whole tree, no pathspecs: hundreds of submodule paths on one command
    # line can pass Windows' 32,767-character limit and keep a clean worktree.
    tree = wt._run_git(
        ["ls-tree", "-r", "-z", "HEAD"],
        dest,
        stdout_decoder=utf8_path_stdout,
    )
    if tree.returncode != 0:
        return "git could not read its HEAD tree"
    committed = _gitlinks(tree.stdout, 2)
    for path, sha in staged.items():
        if committed.get(path) != sha:
            return f"it holds a staged submodule change ({_shown(path)})"
    return ""


def _gitlinks(listing: str, commit_field: int) -> dict[str, str]:
    """``{path: commit}`` of the gitlinks in a ``-z`` listing whose entries are
    ``<fields>\\t<path>`` with the commit at *commit_field*: 1 for ``ls-files -s``
    (``mode commit stage``), 2 for ``ls-tree`` (``mode type commit``)."""
    found: dict[str, str] = {}
    for entry in listing.split("\0"):
        if entry[:6] == _GITLINK_MODE:
            fields, _, path = entry.partition("\t")
            found[path] = fields.split()[commit_field]
    return found


def _holds_anything(dest: str, path: str) -> bool:
    """Whether the folder at *path* (a gitlink path, ``/``-separated) below the
    worktree *dest* holds an entry; a folder that cannot be read, or a link or
    junction anywhere on the way to it, counts as holding one.

    A missing folder holds nothing. ``status`` never lists what sits in a
    submodule's folder, so this is the only check that sees it. No link is ever
    followed, on the folder itself or on any parent of it
    (:func:`~kiro_crew.pinned_fs.open_pinned_descendant_dir` opens each component
    no-follow): a worker that points a submodule's folder or a parent of it at a
    masked path would otherwise have the gateway list the target, and leak
    through the keep/remove outcome whether it holds anything.

    Outside Windows each component is ``os.fsdecode`` of git's own bytes, so
    under a file system codec other than UTF-8 a non-ASCII folder is not looked
    up under another name and read as missing. A codec that maps two byte
    sequences to one character (Big5, CP932) can give back other bytes; such a
    folder counts as holding something.
    """
    try:
        parts = list(PurePosixPath(path).parts)
        if os.name != "nt":
            raw = [_path_bytes(part) for part in parts]
            parts = [os.fsdecode(part) for part in raw]
            if [os.fsencode(part) for part in parts] != raw:
                return True
        with open_pinned_descendant_dir(dest, parts, what="submodule folder") as fd:
            with os.scandir(os.path.join(dest, *parts) if fd is None else fd) as entries:
                return next(entries, None) is not None
    except PinnedPathRefusal as refused:
        if _absent(refused.__cause__):
            return False
        return refused.__cause__ is not None or _holds_by_name(dest, parts)
    except OSError:
        return True


#: Windows ``ERROR_FILE_NOT_FOUND``. A path past the length limit (206) and a
#: missing parent (3) also arrive as ``FileNotFoundError``.
_ERROR_FILE_NOT_FOUND = 2


def _absent(exc: BaseException | None) -> bool:
    """Whether *exc* says the entry itself does not exist. A Windows path-length
    failure is no proof of absence, so the folder counts as holding something."""
    return isinstance(exc, FileNotFoundError) and getattr(exc, "winerror", None) in (
        None,
        _ERROR_FILE_NOT_FOUND,
    )


def _holds_by_name(dest: str, parts: list[str]) -> bool:
    """:func:`_holds_anything` for a refusal of the by-name (Windows) arm of
    :func:`~kiro_crew.pinned_fs.open_pinned_descendant_dir`, which gives no cause
    for a missing component, a link, or any reparse point alike.

    *dest* and each component are ``lstat``-ed in turn below parents already seen
    to be directories, so no link is followed to tell them apart: a missing one
    holds nothing, and a symlink, junction or other name surrogate holds
    something. A reparse directory that keeps its own contents (a cloud-files
    placeholder) is a directory, so the folder past it is listed as main did.
    """
    current = dest
    for part in ["", *parts]:
        current = os.path.join(current, part) if part else current
        try:
            found = os.lstat(current)
        except OSError as exc:
            return not _absent(exc)
        if (
            is_link_or_junction(current)
            or lstat_is_name_surrogate(found)
            or not stat.S_ISDIR(found.st_mode)
        ):
            return True
    try:
        with os.scandir(current) as entries:
            return next(entries, None) is not None
    except OSError:
        return True


def _path_bytes(path: str) -> bytes:
    return path.encode("utf-8", "surrogateescape")


def _shown(path: str) -> str:
    """*path* safe for a log line: a byte that is not UTF-8 shows as U+FFFD, and a
    character that does not print (a newline, an escape) shows as its escape."""
    text = _path_bytes(path).decode("utf-8", "replace")
    return "".join(
        ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii") for ch in text
    )


def _worktree_entry(wt, repo: str, dest: str) -> dict[str, str] | None:
    """The ``worktree list --porcelain`` fields of *dest* in *repo*, else ``None``.

    Read through ``wt._worktree_records``, which also reads a git older than 2.36
    that refuses ``-z``. Raises :class:`RuntimeError` when git cannot list them,
    which is not the same as *dest* being absent from the list.
    """
    records = wt._worktree_records(repo)
    if isinstance(records, str):
        raise RuntimeError(records)
    want = wt._norm_path(dest)
    for record in records:
        fields = {key: value for key, _, value in (field.partition(" ") for field in record)}
        if wt._norm_path(fields.get("worktree", "")) == want:
            return fields
    return None


def _first(paths: list[str]) -> str:
    """The first five of *paths*, and how many more, for a log line."""
    return ", ".join(paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")


def _flagged_changes(wt, path: str) -> str:
    """The first flagged tracked files of the worktree at *path* whose change git hides.

    ``""`` when there is none, ``"unknown"`` when git cannot say.

    Flagged means assume-unchanged (``ls-files -v`` tags it in lowercase) or
    skip-worktree (``S``), which ``git status`` and ``git worktree remove`` both
    skip. A flagged file counts present or absent: an absent one is a deletion
    ``status`` hides. A sparse checkout, whose patterns leave flagged files out by
    design, never gets here (:func:`_worktree_settings_keep_reason` keeps it). A
    name shows U+FFFD for a byte that is not UTF-8.
    """
    proc = wt._run_git(["ls-files", "-z", "-v"], path, stdout_decoder=utf8_path_stdout)
    if proc.returncode != 0:
        return "unknown"
    found = [
        entry[2:] for entry in proc.stdout.split("\0") if entry[:1] == "S" or entry[:1].islower()
    ]
    shown = ", ".join(found[:5]).encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    return shown + (f" and {len(found) - 5} more" if len(found) > 5 else "")


#: The ``config.worktree`` entries ``git sparse-checkout disable`` leaves behind,
#: which hold no setting of the worktree's own.
_SPARSE_OFF_SETTINGS = frozenset(
    {"core.sparsecheckout=false", "core.sparsecheckoutcone=false", "index.sparse=false"}
)


#: The ``config.worktree`` entries ``git worktree add`` does not copy from the checkout.
_UNCOPIED_SETTINGS = ("core.bare=", "core.worktree=")


def _worktree_settings_keep_reason(wt, repo: str, path: str, folder: str) -> str:
    """Why settings of the worktree at *path* alone keep it, ``""`` when it has none.

    A removal deletes its own git *folder*, and with it ``config.worktree`` (a
    worker's own identity, say) and the sparse patterns. ``git worktree add``
    copies both from the checkout *repo* (git 2.36 on), so what equals the
    checkout's own comes back on a recreated worktree; any other entry, beyond
    what turning sparse checkout off leaves, keeps it. A checkout with sparse
    checkout on gets no close cleanup: each worktree copies its patterns, and
    which of its files they leave out is not checked. Sparse checkout on in the
    worktree alone keeps it too, and a read that fails keeps it.
    """
    if (checkout_sparse := _sparse_checkout(wt, repo)) is None:
        return "git could not read the checkout's settings"
    if checkout_sparse:
        return "its repository's checkout uses sparse checkout, which gets no close cleanup"
    own = _settings(wt, path, os.path.join(folder, "config.worktree"))
    if own is None:
        return "git could not read its own settings"
    if own:
        checkout_folder = wt._run_git(["rev-parse", "--absolute-git-dir"], repo)
        if checkout_folder.returncode != 0:
            return "git could not read the checkout's settings"
        copied = _settings(
            wt, repo, os.path.join(checkout_folder.stdout.strip(), "config.worktree")
        )
        if copied is None:
            return "git could not read the checkout's settings"
        copied = {entry for entry in copied if not entry.startswith(_UNCOPIED_SETTINGS)}
        if own - copied - _SPARSE_OFF_SETTINGS:
            return "it has settings of its own (config.worktree)"
    worktree_sparse = _sparse_checkout(wt, path)
    if worktree_sparse is None:
        return "git could not read its own settings"
    if worktree_sparse:
        return "it has sparse-checkout patterns of its own"
    return ""


def _settings(wt, cwd: str, config_file: str) -> set[str] | None:
    """The ``key=value`` entries of *config_file*, empty when it is absent, None when unreadable."""
    if not os.path.lexists(config_file):
        return set()
    proc = wt._run_git(["config", "--file", config_file, "--null", "--list"], cwd)
    if proc.returncode != 0:
        return None
    return {entry.replace("\n", "=", 1) for entry in proc.stdout.split("\0") if entry}


def _sparse_checkout(wt, cwd: str) -> bool | None:
    """Whether sparse checkout is on where *cwd* is, None when git cannot say."""
    proc = wt._run_git(["config", "--type=bool", "--get", "core.sparseCheckout"], cwd)
    if proc.returncode not in (0, 1):
        return None
    return proc.stdout.strip() == "true"


def _exec_bit_kept(folder: str) -> bool | None:
    """Whether the filesystem holding *folder* keeps a file's executable bit.

    Asked as git asks it before it sets ``core.fileMode`` at clone: the bit is
    flipped on a scratch file made in *folder* and read back. ``True`` where the
    flip takes, ``False`` where it is proven not to (the mode does not change),
    and ``None`` where the probe itself could not run (the scratch file cannot be
    made or changed). A caller treats ``None`` as a reason to keep the worktree:
    it cannot prove the filesystem ignores the bit, so dropping the
    ``core.fileMode=true`` override could hide an executable-bit change and lose
    it on removal. The file is gone before this returns, so nothing that lists
    *folder* afterwards sees it.
    """
    scratch = ""
    try:
        handle, scratch = tempfile.mkstemp(prefix=".mode-probe-", dir=folder)
        os.close(handle)
        before = os.lstat(scratch).st_mode
        os.chmod(scratch, before ^ stat.S_IXUSR)
        return os.lstat(scratch).st_mode != before
    except OSError:
        return None
    finally:
        if scratch:
            with contextlib.suppress(OSError):
                os.unlink(scratch)
