"""Git plumbing for a code channel's workspace: worktree, branch, diff, cleanup.

Every git call here is BLOCKING and runs on a worker thread (the service wraps
each one in :func:`asyncio.to_thread`). Two runners, one policy:

* :func:`run_git` is the follow-up card's ``_run_git``
  (:mod:`kiro_crew.dashboard.handlers.worktree`) — OS-sandboxed, credential-scrubbed
  env, repo hooks / fsmonitor / config hooks disabled, wall-clock timeout. Used for
  the small probes whose output is a sha, a ref or a short listing.
* :func:`run_git_capped` is the same spawn with stdout hard-capped while it is
  read. ``git diff`` output is repository-sized and an agent decides its size, so
  an unbounded ``capture_output`` buffer would be a memory-DoS surface; the cap
  kills the child instead.

Worktree creation is the follow-up card's own ``_create_worktree_sync``: branch
claimed with a compare-and-create ``update-ref``, destination claimed with an
atomic ``mkdir``, checkout-filter repos refused, partial work unwound. Nothing in
that sequence is re-implemented here.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import subprocess
import threading
from dataclasses import dataclass

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers import worktree as _wt
from kiro_crew.git_config_hooks import ConfigHookScanError, config_hook_disable_args_sandboxed
from kiro_crew.sandbox import popen_limited, sandboxed_spawn_argv
from kiro_crew.security import is_sensitive_path
from kiro_crew.validation import MAX_FOLLOWUP_BRANCH, is_valid_followup_branch

logger = logging.getLogger(__name__)

#: Raised by both runners when the host cannot isolate a git spawn.
SandboxUnavailable = _wt.SandboxUnavailable
#: The per-repository lock the follow-up card's route serializes creates under.
repo_lock = _wt._repo_lock

#: Ceiling for one capped git read (a diff of a large tree is not instant).
_CAPPED_TIMEOUT = 60.0

#: ``--unified`` value that puts a whole file into one hunk (more lines than any
#: file the scan cap could hold).
_WHOLE_FILE_CONTEXT = 1_000_000_000

#: Branch namespace for code-channel worktrees, so they group in ``git branch``.
BRANCH_PREFIX = "slack/"

#: Longest title slug kept in a branch name; the channel hash follows it.
_MAX_TITLE_SLUG = 40

_SLUG_STRIP_RE = re.compile(r"[^a-z0-9]+")
#: A full object id (SHA-1 or SHA-256), the only thing a range diff accepts.
_SHA_RE = re.compile(r"\A(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def run_git(
    args: list[str], cwd: str, *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """One small sandboxed git call (see the module docstring)."""
    return _wt._run_git(args, cwd, env=env)


def run_git_capped(
    args: list[str], cwd: str, *, cap: int, timeout: float = _CAPPED_TIMEOUT
) -> tuple[int, bytes, bool]:
    """Run sandboxed git and keep at most ``cap`` bytes of stdout.

    Returns ``(returncode, stdout, truncated)``. ``truncated`` is True when the
    output overflowed ``cap`` (the child is then killed) or the run outlived
    ``timeout``; the bytes read so far are still returned. Same isolation as
    :func:`run_git`: sandbox chokepoint in strict mode, the follow-up card's
    ``-c`` overrides, config-defined hooks disabled by name, no terminal prompt.
    """
    try:
        hook_off = config_hook_disable_args_sandboxed(
            cwd, spawn_argv=sandboxed_spawn_argv, mode=_wt._SANDBOX_MODE
        )
    except ConfigHookScanError as exc:
        logger.warning("code channel git: config hooks could not be listed: %s", exc)
        return 128, b"", False
    except RuntimeError as exc:
        raise SandboxUnavailable(str(exc)) from exc
    try:
        argv, env, cleanup = sandboxed_spawn_argv(
            ["git", *_wt._git_no_repo_code(), *_wt._git_long_paths(), *hook_off, *args],
            mode=_wt._SANDBOX_MODE,
        )
    except RuntimeError as exc:
        raise SandboxUnavailable(str(exc)) from exc
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    try:
        try:
            proc = popen_limited(
                argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
        except OSError as exc:
            logger.warning("code channel git could not start: %s", exc)
            return -9, b"", False
        buf = bytearray()
        overflow = False

        def _drain() -> None:
            nonlocal overflow
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    return
                if len(buf) + len(chunk) > cap:
                    buf.extend(chunk[: cap - len(buf)])
                    overflow = True
                    return
                buf.extend(chunk)

        reader = threading.Thread(target=_drain, daemon=True)
        reader.start()
        reader.join(timeout)
        timed_out = reader.is_alive()
        if timed_out or overflow:
            platform_compat.kill_popen_tree(proc)
            reader.join(5)
        try:
            rc = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            platform_compat.kill_popen_tree(proc)
            rc = -9
        if timed_out:
            rc = rc or -9
        return rc, bytes(buf), timed_out or overflow
    finally:
        if cleanup:
            with contextlib.suppress(OSError):
                os.unlink(cleanup)


def channel_hash(team_id: str, channel_id: str) -> str:
    """The eight hex digits that tie a branch name to one channel."""
    return hashlib.sha256(f"{team_id}:{channel_id}".encode()).hexdigest()[:8]


def channel_branch(title: str, team_id: str, channel_id: str) -> str:
    """The branch a channel's worktree is cut on: ``slack/<title-slug>-<hash8>``.

    The hash is over ``team_id:channel_id``, so two channels with the same title
    on the same repo get distinct branches (and, because the worktree directory
    is derived from the branch's last segment, distinct directories), while the
    same channel always derives the same name — which is what lets a restart
    adopt the worktree it already made.
    """
    digest = channel_hash(team_id, channel_id)
    slug = _SLUG_STRIP_RE.sub("-", (title or "").lower()).strip("-")[:_MAX_TITLE_SLUG].strip("-")
    branch = f"{BRANCH_PREFIX}{slug or 'code-channel'}-{digest}"
    if len(branch) > MAX_FOLLOWUP_BRANCH or not is_valid_followup_branch(branch):
        branch = f"{BRANCH_PREFIX}code-channel-{digest}"
    return branch


def toplevel(path: str) -> str | None:
    """The git work-tree root containing ``path``, or ``None`` when it is not a repo."""
    return _wt._git_toplevel(path)


def toplevel_or_refusal(path: str) -> tuple[str | None, str, str]:
    """``(root, "", "")`` for ``path``, else ``(None, code, git's line)`` saying why
    git would not open it, read the way the follow-up card's worktree create reads it."""
    root, stderr = _wt._toplevel_probe(path)
    if root:
        return root, "", ""
    code, _message, line = _wt._not_a_repo_refusal(stderr)
    return None, code, line


def checkout_filter(root: str) -> str:
    """A repo-declared checkout filter git would run (refusal reason), or ``""``."""
    return _wt._checkout_filter(root)


@dataclass(frozen=True)
class CreatedWorktree:
    """A worktree this module made or adopted for one channel."""

    path: str
    branch: str
    base_sha: str
    #: ``refs/remotes/origin/HEAD`` when the repo declares a default branch, else
    #: ``""``: the diff base is then the recorded ``base_sha`` alone.
    base_ref: str
    adopted: bool


def _is_channel_branch(branch: str, team_id: str, channel_id: str) -> bool:
    """Whether ``branch`` is one :func:`channel_branch` derives for this channel."""
    return branch.startswith(BRANCH_PREFIX) and branch.endswith(
        "-" + channel_hash(team_id, channel_id)
    )


def is_channel_worktree(
    root: str, worktree: str, branch: str, team_id: str, channel_id: str
) -> bool:
    """Whether ``worktree`` is the registered worktree git created for THIS channel.

    The record that names a worktree is a file on disk; before the gateway reads
    files under it (outside any sandbox), the record is checked against git
    itself, with an identity that does not depend on the branch checked out
    there: ``branch`` must be one :func:`channel_branch` derives for this
    channel, and git must list ``worktree`` as a registered linked worktree
    (never the main checkout) at the deterministic destination the create step
    derives from that branch -- so the agent running ``git switch`` to any
    branch, ``main`` or a detached HEAD inside its own tree keeps it confirmed.
    A tree adopted at another path is confirmed while git reports ``branch`` on
    it. A record rewritten to point at the main checkout, another channel's
    tree or any unregistered path matches none of these.
    """
    if not _is_channel_branch(branch, team_id, channel_id):
        return False
    trees = _wt._worktree_branches(root)
    if not trees:
        return False
    target = _canonical(worktree)
    # The main checkout is the first entry git lists; it is never a channel's tree.
    main = _canonical(next(iter(trees)))
    if target in (main, _canonical(root)):
        return False
    registered = {_canonical(path): held for path, held in trees.items()}
    if target not in registered:
        return False
    # The tree git cut for this channel's branch lives at the create step's
    # deterministic destination (the hash in the branch keeps it apart from
    # every other channel's): confirmed there whatever HEAD the agent has moved
    # it to (another branch, main, detached mid-rebase). A tree adopted
    # elsewhere is confirmed while git still reports this channel's branch on it.
    expected = _canonical(
        os.path.join(os.path.dirname(root), f"{os.path.basename(root)}-wt-{_wt._dir_slug(branch)}")
    )
    if not (target == expected or registered[target] == branch):
        return False
    return _is_linked_tree_of(worktree, root)


def _canonical(path: str) -> str:
    """``path`` resolved and case-folded the way the OS compares paths."""
    return os.path.normcase(os.path.realpath(path))


def _is_linked_tree_of(worktree: str, root: str) -> bool:
    """Whether git, asked FROM ``worktree``, says it is a linked tree of ``root``.

    The registration list alone is entries under ``root``'s ``.git``, which a
    writer of that directory can add; this asks the other side. ``worktree``
    must hold a ``.git`` FILE (a linked worktree, not a repository of its own or
    a plain directory), be its own top level, and share ``root``'s common git
    directory. A directory swapped in at the path after registration, or a
    registration pointing at some other checkout, fails here.
    """
    if not os.path.isfile(os.path.join(worktree, ".git")):
        return False
    probe = ["rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"]
    mine = run_git(probe, worktree)
    theirs = run_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], root)
    if mine.returncode != 0 or theirs.returncode != 0:
        return False
    lines = mine.stdout.splitlines()
    if len(lines) != 2 or not theirs.stdout.strip():
        return False
    top, common = lines
    return _canonical(top) == _canonical(worktree) and _canonical(common) == _canonical(
        theirs.stdout.strip()
    )


def resolve_commit(root: str, ref: str) -> str:
    """Commit sha for ``ref`` in ``root``, or ``""``."""
    return _wt._resolve_commit(root, ref)


def _registered_path_for(root: str, branch: str) -> str | None:
    """The registered LINKED worktree holding ``branch``, if any.

    Never the main checkout (the first entry git lists) or ``root`` itself:
    with the channel's tree removed and its branch checked out in the shared
    checkout, adopting that checkout would run the channel there, the very
    thing the worktree exists to prevent (and the identity gate,
    :func:`is_channel_worktree`, refuses it for the diff). Such a branch takes
    the ordinary retry path instead. Nor a tree git still locks ``initializing``
    (an unfinished ``worktree add``, half checked out) or whose lock cannot be read.
    """
    trees = _wt._worktree_branches(root)
    if not trees:
        return None
    shared = {_canonical(next(iter(trees))), _canonical(root)}
    for path, held in trees.items():
        if held == branch and os.path.isdir(path) and _canonical(path) not in shared:
            if _wt._lock_reason(root, path, _wt._GIT_ADD_LOCK_REASON) == _wt._GIT_ADD_LOCK_REASON:
                continue
            return path
    return None


def channel_destination(root: str, branch: str) -> str:
    """Where the follow-up card's worktree path puts ``branch``'s tree for ``root``."""
    return os.path.join(
        os.path.dirname(root), f"{os.path.basename(root)}-wt-{_wt._dir_slug(branch)}"
    )


def _checkout_kept_branch(root: str, branch: str) -> str | None:
    """Check the channel's existing ``branch`` out again at its destination.

    For a tree removed by hand (``git worktree remove``, or a delete and a
    prune): the branch, with the channel's commits, is still there and no
    worktree holds it. The destination is claimed by an atomic ``mkdir`` as the
    follow-up card claims it, and only what this call made is unwound on a
    failure. Returns the path, or None when that is not the case or it failed.
    """
    if not resolve_commit(root, f"refs/heads/{branch}"):
        return None
    if checkout_filter(root):
        return None  # git would run the repository's filter: refused as the first cut is
    registered = _wt._worktree_branches(root)
    if registered is None or branch in registered.values():
        return None  # unreadable, or still held (a stale registration included)
    dest = channel_destination(root, branch)
    if is_sensitive_path(dest):
        return None
    try:
        os.mkdir(dest)
    except OSError:
        return None
    # The path was free, so any receipt for it names a directory that is gone.
    _wt.leftovers.drop_receipt(root, dest)
    try:
        made = _wt.leftovers.dir_identity(dest)
    except OSError:
        made = None
    try:
        # Under the C locale, as the route's own add: the lock a killed add leaves
        # must read `initializing` for `_deregister_missing` to lift it.
        proc = run_git(["worktree", "add", dest, branch], root, env=_wt._c_locale_env())
    except subprocess.TimeoutExpired:
        _wt._cleanup_partial(root, dest, branch, claimed=False, created=True, made=made)
        raise
    if proc.returncode != 0 or not os.path.isdir(dest):
        _wt._cleanup_partial(root, dest, branch, claimed=False, created=True, made=made)
        logger.info("channel branch %s could not be checked out again", branch)
        return None
    return dest


class WorktreeRefused(str):
    """A reason no worktree can be made that a retry would meet again: the
    repository or its destination refuses it (a content filter, someone else's
    directory, a refused path, no commit to branch from). Its text is the reason."""


#: Statuses of ``_create_worktree_sync`` that describe the repository or the
#: destination, not a passing failure (403 refused path, 409 filter or occupied
#: destination or branch). A 400 is one only when there is no commit to branch
#: from; a failed ``git worktree add`` (a lock, say), a 409 ``worktree_leftover``
#: (a failed create's tree still held open) and any 5xx are retried.
_REFUSED_STATUSES = frozenset({403, 409})


def create_or_adopt_worktree(root: str, branch: str) -> CreatedWorktree | str:
    """Create the channel's worktree off the default branch, or adopt the one it has.

    Returns the worktree, or a short reason string when none could be made (the
    caller degrades to the original project): a :class:`WorktreeRefused` when
    no retry could succeed, a plain string for a failure worth retrying. The
    branch name is channel-derived (:func:`channel_branch`), so a branch that
    already exists with a registered worktree is this channel's own from an
    earlier bind (a restart, a lost record) and is adopted rather than refused.
    """
    base_ref = _wt._resolve_base_ref(root)
    recorded_ref = base_ref if base_ref == "refs/remotes/origin/HEAD" else ""
    payload, status = _wt._create_worktree_sync(root, branch)
    if status == 200:
        path = str(payload.get("path") or "")
        sha = resolve_commit(root, f"refs/heads/{branch}")
        return CreatedWorktree(path, branch, sha, recorded_ref, bool(payload.get("reused")))
    reason = str(payload.get("error") or "worktree could not be created")[:300]
    if payload.get("code") == "worktree_leftover":
        # A tree an earlier failed create left behind, still held by some process
        # (a scanner's open file): the next bind can pass once it lets go. Judged
        # BEFORE the adoption below, since a registration that survived the
        # failed create would otherwise hand the channel that half-built tree.
        return reason
    if payload.get("code") == "worktree_leftover_touched":
        # The same tree, written into since: no retry clears that, and it is still
        # not a worktree to adopt.
        return WorktreeRefused(reason)
    if payload.get("code") == "worktree_unfinished":
        # A tree a killed `git worktree add` left half checked out: settled, never adopted.
        return WorktreeRefused(reason)
    existing = _registered_path_for(root, branch) or _checkout_kept_branch(root, branch)
    if existing:
        # Resolve the base in the MAIN checkout: inside the worktree "HEAD" is
        # the channel's own branch, and merge-base HEAD HEAD answers HEAD.
        base_sha = resolve_commit(root, base_ref)
        sha = (merge_base(existing, "HEAD", base_sha) if base_sha else "") or base_sha
        return CreatedWorktree(existing, branch, sha, recorded_ref, True)
    if resolve_commit(root, f"refs/heads/{branch}") or reason.startswith("Branch already exists"):
        # The channel's branch is kept and checking it out again failed: that
        # fallback also fails on a passing lock or an unreadable worktree list,
        # and the branch holds the channel's commits, so it is always retried.
        # With no branch, that refusal is a held ref lock: retried as well.
        return reason
    if status in _REFUSED_STATUSES or (status == 400 and not resolve_commit(root, base_ref)):
        return WorktreeRefused(reason)
    return reason


def adopt_confirmed_worktree(root: str, tree: str, branch: str) -> CreatedWorktree | str:
    """Adopt ``tree``, ALREADY confirmed by :func:`is_channel_worktree` as this
    channel's worktree of ``root``, whatever its HEAD is now.

    The by-branch lookup in :func:`create_or_adopt_worktree` cannot find a tree
    the agent has switched off the channel branch, and would refuse its
    destination as occupied; the confirmed tree is taken as it stands, with the
    base resolved in the checkout as an adoption does. A tree git still locks ``initializing`` gets
    the route's refusal (the confirmation sees no lock); an unlisted lock gets a retried reason.
    """
    lock = _wt._lock_reason(root, tree, unread=" ")  # never a reason: those come back stripped
    if lock == " ":
        return _wt._WORKTREE_LIST_FAILED
    if lock == _wt._GIT_ADD_LOCK_REASON:
        payload, _status = _wt._unfinished_refusal(root, tree, branch)
        return WorktreeRefused(str(payload["error"])[:300])
    base_ref = _wt._resolve_base_ref(root)
    recorded_ref = base_ref if base_ref == "refs/remotes/origin/HEAD" else ""
    base_sha = resolve_commit(root, base_ref)
    sha = (merge_base(tree, "HEAD", base_sha) if base_sha else "") or base_sha
    return CreatedWorktree(tree, branch, sha, recorded_ref, True)


def merge_base(cwd: str, left: str, right: str) -> str:
    """``git merge-base left right`` or ``""``."""
    proc = run_git(["merge-base", "--end-of-options", left, right], cwd)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def worktree_heads(root: str) -> dict[str, str]:
    """``canonical tree path -> HEAD sha`` of every tree registered in *root*'s repository.

    Read by ``worktree list --porcelain`` in *root* (the common git directory's
    own records), so no file in another tree is opened. ``{}`` when git fails or
    an old git's line listing cannot be read safely (``_wt._worktree_records``).
    """
    records = _wt._worktree_records(root)
    heads: dict[str, str] = {}
    for record in records if not isinstance(records, str) else ():
        current = _canonical(record[0][len("worktree ") :])
        for field in record[1:]:
            if field.startswith("HEAD "):
                heads[current] = field[len("HEAD ") :]
    return heads


def tree_head(heads: dict[str, str], project: str) -> str:
    """The HEAD of the registered tree holding *project* (the deepest such tree), else ``""``."""
    path = _canonical(project) if project else ""
    trees = [t for t in heads if path == t or path.startswith(t.rstrip(os.sep) + os.sep)]
    return heads[max(trees, key=len)] if path and trees else ""


def current_branch(cwd: str) -> str:
    """The checked-out branch name, ``""`` when detached or unreadable."""
    proc = run_git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def short_head(cwd: str) -> str:
    """Abbreviated HEAD sha, or ``""``."""
    proc = run_git(["rev-parse", "--short", "HEAD"], cwd)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def has_commits_since(cwd: str, base: str) -> bool:
    """Whether HEAD has a commit *base* does not (``git rev-list base..HEAD``).

    False when *base* is empty or unreadable: a PR is offered only for commits
    that are known to be there.
    """
    if not base:
        return False
    proc = run_git(["rev-list", "--max-count=1", "--end-of-options", f"{base}..HEAD"], cwd)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def default_branch_name(cwd: str) -> str:
    """The remote's default branch name (``main``) from ``origin/HEAD``, or ``""``.

    Read in full: beside a local branch named ``origin/main``, ``--short`` prints
    ``remotes/origin/main``.
    """
    proc = run_git(["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], cwd)
    name = proc.stdout.strip() if proc.returncode == 0 else ""
    return name.removeprefix("refs/remotes/origin/")


def remote_url(cwd: str, remote: str = "origin") -> str:
    """The configured URL of ``remote`` (``""`` when absent)."""
    proc = run_git(["config", "--get", f"remote.{remote}.url"], cwd)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def has_remote_branch(cwd: str, branch: str, remote: str = "origin") -> bool:
    """Whether ``refs/remotes/<remote>/<branch>`` exists locally (i.e. it was pushed)."""
    if not branch:
        return False
    return bool(resolve_commit(cwd, f"refs/remotes/{remote}/{branch}"))


def untracked_files(cwd: str, *, cap: int) -> tuple[list[str], bool] | None:
    """Untracked, not-ignored paths (relative), with whether the list was cut short."""
    rc, out, truncated = run_git_capped(
        ["-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard", "-z"],
        cwd,
        cap=cap,
    )
    if rc != 0 and not truncated:
        return None
    names = [os.fsdecode(n) for n in out.split(b"\0") if n]
    if truncated and names:
        names.pop()  # the last record may be cut mid-name
    return names, truncated


def tracked_diff(cwd: str, base: str, *, cap: int) -> tuple[bytes, bool] | None:
    """Unified diff of the working tree against ``base`` (committed + uncommitted).

    ``git diff <base>`` compares the working tree with ``base``, so one call holds
    both the branch's commits and its staged/unstaged edits. External diff
    drivers and textconv are off (both would run repo-configured programs), and
    binary files render as git's ``Binary files ... differ`` line.

    Every hunk carries the WHOLE file as context and renames are off, so each
    file section holds both complete versions: :func:`.diff.screen_tracked`
    checks those for credentials, then cuts the context back to git's three
    lines. One read means what is checked is what is published.
    """
    rc, out, truncated = run_git_capped(
        [
            "-c",
            "core.quotePath=false",
            # Pinned so repository config cannot change the shape the screen
            # parses (path prefixes, blank context lines, merged hunks).
            "-c",
            "diff.noprefix=false",
            "-c",
            "diff.mnemonicPrefix=false",
            "-c",
            "diff.suppressBlankEmpty=false",
            "-c",
            "diff.interHunkContext=0",
            "diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            f"--unified={_WHOLE_FILE_CONTEXT}",
            "--ignore-submodules=all",
            "--end-of-options",
            base,
            "--",
        ],
        cwd,
        cap=cap,
    )
    if rc != 0 and not truncated:
        return None
    return out, truncated


def branch_commit(cwd: str, branch: str) -> str:
    """The commit a branch name points at, local first, then ``origin``'s; ``""`` else.

    Only a name :func:`is_valid_followup_branch` accepts is looked up, and only
    under ``refs/heads/`` or ``refs/remotes/origin/``: a worker-reported branch
    can never name an option, a sha, ``HEAD`` or another ref namespace.
    """
    if not branch or not is_valid_followup_branch(branch):
        return ""
    return resolve_commit(cwd, f"refs/heads/{branch}") or resolve_commit(
        cwd, f"refs/remotes/origin/{branch}"
    )


def commit_range_diff(cwd: str, base: str, head: str, *, cap: int) -> tuple[bytes, bool] | None:
    """Unified diff between two COMMITS (``git diff base head``), capped.

    Reads git's object database only -- no working tree, so nothing outside the
    channel's own checkout is opened, whichever worktree made the commits. Both
    arguments must be full shas the caller resolved. The read has the same shape
    as :func:`tracked_diff` (pinned config, whole-file context, renames off), so
    :func:`.diff.screen_tracked` can check it the same way.
    """
    if not (_SHA_RE.match(base) and _SHA_RE.match(head)):
        return None
    rc, out, truncated = run_git_capped(
        [
            "-c",
            "core.quotePath=false",
            "-c",
            "diff.noprefix=false",
            "-c",
            "diff.mnemonicPrefix=false",
            "-c",
            "diff.suppressBlankEmpty=false",
            "-c",
            "diff.interHunkContext=0",
            "diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            f"--unified={_WHOLE_FILE_CONTEXT}",
            "--ignore-submodules=all",
            "--end-of-options",
            base,
            head,
            "--",
        ],
        cwd,
        cap=cap,
    )
    if rc != 0 and not truncated:
        return None
    return out, truncated
