"""Git worktree creation for the follow-up card's "Start in a separate copy" action.

One endpoint, ``POST /api/worktree/create``, which creates a sibling worktree of
an existing local git repository on a new branch. The follow-up card calls it
before opening a new chat session scoped to the resulting directory.

Threat model. Both inputs are attacker-influenceable in the sense that matters
here: ``branch`` originates from an LLM (``suggest_followup``) and ``repo`` from
whatever the calling session's project happens to be. So:

* git is invoked with an **argv list and no shell** — there is no command string
  for a metacharacter to escape from — with a credential-scrubbed environment,
  the POSIX resource-limit ceiling, and a wall-clock timeout.
* ``repo`` must resolve inside a directory some existing chat slot is already
  scoped to (:func:`_allowed_repo_roots`). Without that barrier any
  authenticated dashboard caller could name an arbitrary host directory.
  Both the submitted path AND the git toplevel it resolves to are checked, so
  resolving upward out of an allowed subdirectory is refused.

Why the git spawn is sandbox-routed
-----------------------------------
:func:`_run_git` goes through the ``sandboxed_spawn_argv`` chokepoint (OS
isolation + credential-scrubbed env), matching ``git_coord.py``'s treatment of
agent-influenced git. A host with no sandbox backend and no explicit
``agent.sandbox_allow_unsandboxed_exec`` opt-in gets a 503 rather than an
unisolated spawn.

The repo-supplied-code guards sit ON TOP of that, because isolation bounds what
a hook can reach but does not stop it running:

* ``git worktree add`` would otherwise run the repo's ``post-checkout`` hook or
  an ``core.fsmonitor`` command; both are removed by the ``-c`` overrides in
  :func:`_git_no_repo_code`, which beat every config file. ``core.hooksPath``
  points at :data:`_HOOKS_SINK` (``os.devnull``) — a non-directory OS device, so
  there is no ``post-checkout`` to find and no directory anyone could plant one
  in.
* A ``filter.<name>.process``/``.smudge`` driver cannot be disabled generically
  (driver names are arbitrary), so a repo declaring one in EITHER repository
  config scope is refused instead (:func:`_checkout_filter`).

Concurrency
-----------
The branch is claimed atomically with ``update-ref <ref> <base> ""`` (empty old
value = "must not exist") BEFORE anything is created, so two concurrent requests
for the same branch are decided by git's ref lock and only the winner proceeds.
Cleanup removes only what a request can prove it created — the branch only if it
won the claim, the destination only if git registers it against that same branch
(or against nothing, under the per-repo lock). Same-repo requests are also
serialized in-process by :func:`_repo_lock`.

Other input protections
-----------------------
* ``branch`` must satisfy :func:`~kiro_crew.validation.is_valid_followup_branch`,
  which excludes a leading ``-`` (git would read it as a flag), ``..``, ``~``,
  ``^``, ``:``, ``?``, ``*``, ``[``, ``\\`` and whitespace.
* ``repo`` is realpath'd, must be a directory, must not be a sensitive path, and
  must resolve to a git work tree whose **toplevel** is used thereafter — a path
  pointing anywhere inside a repo cannot be used to make git operate on a parent
  it does not control.
* The destination is *derived* by this module (never supplied by the caller) and
  must not already exist, so the endpoint cannot be aimed at an existing tree.
  The only existing tree it ever deletes is one its own failed create for the
  same branch recorded, when the cleanup's delete was refused, in a crew-home
  leaf every sandbox seals (:func:`worktree_leftovers.write_receipt`), and only
  while the directory's identity still matches that record.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shlex
import subprocess
import time
from typing import Callable, Literal

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.browser_harness.retiring_lock import RetiringLock, lock_for
from kiro_crew.dashboard.chat_handlers import deny_non_dashboard_caller
from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers
from kiro_crew.dashboard.handlers import worktree_listing
from kiro_crew.git_config_hooks import ConfigHookScanError, config_hook_disable_args_sandboxed
from kiro_crew.git_dubious_ownership import (
    GIT_DUBIOUS_OWNERSHIP_CODE,
    GIT_DUBIOUS_OWNERSHIP_FRAGMENT,
    GIT_DUBIOUS_OWNERSHIP_MESSAGE,
)
from kiro_crew.git_worktree_scope import git_path_output, worktree_probe_failure_is_empty_scope
from kiro_crew.platform import redact_via_context
from kiro_crew.sandbox import LAUNCHER_EXEC_FAILURE_RE, run_limited, sandboxed_spawn_argv
from kiro_crew.security import is_sensitive_canonical_path, is_sensitive_path
from kiro_crew.sel import sel
from kiro_crew.subprocess_utf8 import utf8_path_stdout, utf8_stdout
from kiro_crew.validation import MAX_FOLLOWUP_BRANCH, is_valid_followup_branch

logger = logging.getLogger(__name__)

# Wall-clock ceiling for each git invocation. `worktree add` copies a working
# tree, so it is not instant on a large repo, but it is local-only — a run
# longer than this means something is wedged (a lock, a hook prompting for
# input) and the request should fail rather than hold a connection open.
_GIT_TIMEOUT = 120

# Characters kept when turning a branch name into a directory suffix.
_DIR_SLUG_STRIP_RE = re.compile(r"[^A-Za-z0-9._-]+")

# `core.hooksPath` sink. A NON-DIRECTORY, non-replaceable OS device: git finds no
# `post-checkout` under it and there is no directory anyone could drop one into.
#
# Two other shapes are unsafe. An in-repo sentinel
# (`.git/kirocrew-no-hooks`) is resolved relative to the repo, so whoever prepared
# the checkout could create it and put `post-checkout` inside — the suppression
# becomes the execution vector. A gateway-owned `mkdtemp` directory moves the path
# out of the repo but leaves a same-uid, process-lifetime directory that a
# compromised agent could chmod and populate between calls. `os.devnull` has
# no such window and needs no bookkeeping.
_HOOKS_SINK = os.devnull


def _git_no_repo_code() -> tuple[str, ...]:
    """Config overrides that stop the REPOSITORY supplying a program to run.

    ``-c`` beats every config file, so these hold even against a hostile
    ``.git/config``:

    * ``core.hooksPath`` -> :data:`_HOOKS_SINK`, so no ``post-checkout`` (the one
      hook ``worktree add`` fires) can be found or planted.
    * ``core.fsmonitor=false`` -> repo config can otherwise name an arbitrary
      filesystem-monitor command that git spawns on index reads.

    Together these remove the repo-controlled-code-execution vector, which is
    what would otherwise argue for OS-sandbox isolation on this spawn.
    """
    return ("-c", f"core.hooksPath={_HOOKS_SINK}", "-c", "core.fsmonitor=false")


def _git_long_paths() -> tuple[str, ...]:
    """``core.longpaths=true`` on Windows, nothing elsewhere.

    Without it Git for Windows refuses a path past 260 characters ("Filename too
    long"), so a worktree holding a deep tracked path could be neither made, read
    nor removed, whatever the user's git config says. The key lifts a length limit,
    nothing more.
    """
    return ("-c", "core.longpaths=true") if platform_compat.IS_WINDOWS else ()


# Bound the derived directory suffix so a long branch name cannot push the
# resulting absolute path past the filesystem's component limit (255 on ext4).
_MAX_DIR_SLUG = 60

# Repo-local config keys that would hand git a program to run during checkout.
# `-c` cannot generically disable these (the driver name is arbitrary), so a repo
# declaring one is refused outright — see `_checkout_filter`.
_FILTER_KEY_RE = re.compile(r"^filter\.(?P<name>.*)\.(process|smudge|clean)$", re.IGNORECASE)

# Returned instead of a key name when a config scope could not be read at all.
# Treated as "refuse": an unreadable scope cannot be proven filter-free.
_FILTER_PROBE_FAILED = "unreadable git config"


_SANDBOX_REFUSAL = (
    "This host has no OS sandbox backend, so Kiro Crew will not run git for you. "
    "Create the worktree manually."
)

# Prefix every failure the sandbox launcher itself reports (see `sandbox.py`'s
# `sys.exit(f"sandbox: ...")` calls). Distinguishes "isolation could not be
# established" from a genuine git error.
_SANDBOX_LAUNCHER_PREFIX = "sandbox: "

# The launcher prints this prefix for an ADVISORY it emits while still going on to
# exec the child, so it must never be read as a refusal. Only one exists today: the
# pre-exec hardlink scan degrades OPEN when it exhausts its per-root file budget,
# because /tmp on a busy host exceeds any fixed budget from ordinary churn and
# failing closed there would break every sandboxed spawn on such a host.
_SANDBOX_LAUNCHER_WARNING_PREFIX = "sandbox: WARNING"

# STRICT, not the "standard" default. `_checkout_filter` runs `git config
# --includes`, and `include.path` is repo-controlled: a hostile checkout can point
# it at `~/.aws/credentials` (or `~/.netrc`, `~/.git-credentials`) and have git
# READ that file as config. "standard" leaves those visible; "strict" bind-mounts
# them away, along with `~/.ssh`. Nothing here
# needs a credential: the base ref is resolved from local refs and no remote is
# contacted, so strict costs the operation nothing.
_SANDBOX_MODE = "strict"


class SandboxUnavailable(RuntimeError):
    """No OS sandbox backend, so the git spawn is refused rather than run bare."""


# One lock per repo root, so two same-repo creates in this gateway never
# interleave their check/create/cleanup sequences. Cross-request atomicity does
# not depend on this (the branch claim in `_claim_branch` is what git enforces),
# but it removes the same-destination window between the "does dest exist" probe
# and `worktree add`, which is what lets `_cleanup_partial` treat an unregistered
# leftover directory as its own.
_REPO_LOCKS: dict[str, RetiringLock] = {}


def _repo_lock(root: str) -> RetiringLock:
    """Return (creating if needed) the serialization lock for ``root``.

    The lock leaves the registry once nobody holds or awaits it, so a gateway that
    has seen many repos does not accumulate locks, and a lock a waiter is queued on
    stays registered.
    """
    return lock_for(_REPO_LOCKS, root)


def _run_git(
    args: list[str],
    cwd: str,
    *,
    stdout_decoder: Callable[[bytes | str | None], str] = utf8_stdout,
    env: dict[str, str] | None = None,
    scan_git_stderr: bool = False,
    stdin: bytes | None = None,
    git: str = "git",
    c_locale: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run git with an argv list (never a shell) inside ``cwd``, OS-sandboxed.

    ``env`` is the environment the credential scrub starts from (default
    ``os.environ``). ``stdin`` is written to git's standard input. ``git`` is the
    program both the hook-config scan and the call run, by name (the default) or by
    absolute path, so the scan lists the hooks of the git that runs. The hook-config
    scan runs under ``env`` too, because its git can be the one whose error the caller
    reads. A scan that fails reads as exit 128 with
    the scan's one-line error as stderr; ``scan_git_stderr`` asks instead for the
    scan git's own stderr when that git refused the listing, which is how a caller
    that classifies git's reason gets git's whole line rather than a clipped one. A
    scan the sandbox launcher refused raises :exc:`SandboxUnavailable`, as the real
    call's own launcher refusal does.

    ``c_locale`` runs git with ``LC_ALL=C`` and ``LANGUAGE=C``, for a caller
    that classifies git's diagnostics and so needs them in English.

    Routed through the ``sandboxed_spawn_argv`` chokepoint, matching
    ``git_coord.py``'s treatment of agent-influenced git: the repository is
    agent-selected and the branch is LLM-authored, so this spawn takes the OS
    isolation layer plus the credential-scrubbed environment rather than relying
    on argument hygiene alone.

    :exc:`SandboxUnavailable` is raised when the host has no sandbox backend and
    ``agent.sandbox_allow_unsandboxed_exec`` is unset; the endpoint turns that
    into a 503 telling the user to create the worktree themselves. Fail CLOSED —
    a local convenience is not worth an unisolated spawn.

    The repo-supplied-code guards are still applied on top, because sandboxing
    bounds what a hook could reach but does not stop it running: the ``-c``
    overrides in :func:`_git_no_repo_code` remove ``core.hooksPath`` and
    ``core.fsmonitor``, and a repo declaring a checkout filter driver in either
    repository config scope is refused before this runs
    (:func:`_checkout_filter`).

    The remaining protections are all here: an argv list with no shell, the
    POSIX resource-limit ceiling (:func:`run_limited` applies it after ``exec``
    rather than in a forked child), a wall-clock timeout, and
    ``GIT_TERMINAL_PROMPT=0`` so a credential helper cannot block on an
    interactive prompt.
    """
    # A hook defined in config (`hook.<name>.command`, git 2.54+) is not reached by the
    # `core.hooksPath` override, and its name is the repository's choice, so each one git
    # can see is disabled by name (see `kiro_crew.git_config_hooks`). When the names
    # cannot be listed safely git does not run, and the call reads as a git failure.
    try:
        hook_off = config_hook_disable_args_sandboxed(
            cwd, spawn_argv=sandboxed_spawn_argv, mode=_SANDBOX_MODE, env=env, git=git
        )
    except ConfigHookScanError as exc:
        # The scan is the first sandboxed spawn, so a launcher that cannot confine git stops
        # it before the real call: that is answered as the real call's own refusal is, below.
        launcher_failure = _launcher_failure_line(exc.git_stderr or "")
        if launcher_failure:
            raise SandboxUnavailable(launcher_failure) from exc
        own = exc.git_stderr if scan_git_stderr else None
        return subprocess.CompletedProcess([git, *args], 128, "", own or f"fatal: {exc}")
    except RuntimeError as exc:  # no sandbox backend and no explicit opt-in (scan path)
        raise SandboxUnavailable(str(exc)) from exc
    try:
        argv, spawn_env, cleanup = sandboxed_spawn_argv(
            [git, *_git_no_repo_code(), *_git_long_paths(), *hook_off, *args],
            mode=_SANDBOX_MODE,
            env=env,
        )
    except RuntimeError as exc:  # no sandbox backend and no explicit opt-in
        raise SandboxUnavailable(str(exc)) from exc
    if c_locale:
        spawn_env.update(LC_ALL="C", LANGUAGE="C")
    spawn_env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        # Bytes mode, decoded by utf8_stdout: text mode's universal-newline
        # translation rewrites every ``\r`` in git's stdout, and a ``\r`` in a
        # ``rev-parse --absolute-git-dir`` answer is path CONTENT -- rewriting
        # it would misdirect the classifier's lstat in
        # :func:`_worktree_probe_failure_is_empty_scope` and clear a scope
        # whose ``config.worktree`` exists (see kiro_crew.git_worktree_scope).
        proc = run_limited(
            argv,
            cwd=cwd,
            env=spawn_env,
            input=stdin,
            capture_output=True,
            timeout=_GIT_TIMEOUT,
            check=False,
        )
    finally:
        if cleanup:
            with contextlib.suppress(OSError):
                os.unlink(cleanup)
    proc = subprocess.CompletedProcess(
        proc.args,
        proc.returncode,
        stdout_decoder(proc.stdout),
        utf8_stdout(proc.stderr),
    )
    # The launcher can only discover SOME isolation failures in the child, after
    # `wrap_argv` has already returned: `unshare(NEWNS)` is permitted by the
    # backend probe but denied at exec time on hosts that restrict mount
    # namespaces (GitHub Actions runners are one — errno 1/EPERM). git never
    # runs, so without this the non-zero exit is misread downstream as "not a git
    # repository" or "cannot list worktrees". Surface it as the same refusal a
    # missing backend gets, so the user is told the truth.
    launcher_failure = _launcher_failure_line(proc.stderr or "")
    if proc.returncode != 0 and launcher_failure:
        raise SandboxUnavailable(launcher_failure)
    return proc


def _launcher_failure_line(stderr: str) -> str:
    """The sandbox launcher's refusal line in *stderr*, or ``""`` when it did not refuse.

    Line-wise and WARNING-aware, and both properties are load-bearing.

    The launcher degrades OPEN on a truncated pre-exec hardlink scan and prints
    ``sandbox: WARNING — …`` before exec'ing the child anyway. Reading the whole
    stderr with ``startswith`` classified that advisory as a refusal, so on any host
    with more than the scan budget of files under /tmp — ordinary telemetry and cache
    churn reaches it — every git command that legitimately exits non-zero was
    reported as "this host has no OS sandbox backend". ``rev-parse --verify --quiet``
    on a branch that does not exist is exactly that shape, which made a plain
    "does this branch exist" probe answer "your host cannot sandbox git".

    Scanning per line rather than only the head also catches the opposite order: a
    real fatal line that an advisory happens to precede.

    A command the kernel would not exec is not a refusal either. The launcher built
    the sandbox and git could not start inside it, so answering "this host has no OS
    sandbox backend" would name the wrong cause on a host that has one. The line is
    left as git's stderr, and the caller reports the failed call as it reports any
    other git failure.
    """
    for line in stderr.splitlines():
        if (
            line.startswith(_SANDBOX_LAUNCHER_PREFIX)
            and not line.startswith(_SANDBOX_LAUNCHER_WARNING_PREFIX)
            and not LAUNCHER_EXEC_FAILURE_RE.match(line)
        ):
            return line.strip()
    return ""


def _dir_slug(branch: str) -> str:
    """Derive a filesystem-safe directory suffix from a branch name.

    Uses the last path segment ("feat/upload-limit" -> "upload-limit") so the
    sibling directory does not contain a slash, and strips anything outside
    ``[A-Za-z0-9._-]``. The branch has already been regex-gated by the caller;
    this is about path shape, not safety.
    """
    tail = branch.rstrip("/").split("/")[-1]
    slug = _DIR_SLUG_STRIP_RE.sub("-", tail).strip("-.") or "followup"
    return slug[:_MAX_DIR_SLUG]


def _resolve_base_ref(root: str) -> str:
    """Pick the ref to branch from: the remote's default branch, else HEAD.

    ``origin/HEAD`` is the repo's own declaration of its default branch, which
    beats hardcoding "main" (repos whose default branch is named something else,
    or with a different primary remote layout, would otherwise fail). Falls back
    to ``HEAD`` so a repo with no remote — or no fetched ``origin/HEAD`` — still
    works, at the cost of branching from whatever is currently checked out.
    """
    probe = _run_git(["rev-parse", "--verify", "--quiet", "refs/remotes/origin/HEAD"], root)
    if probe.returncode == 0 and probe.stdout.strip():
        return "refs/remotes/origin/HEAD"
    return "HEAD"


def _toplevel_probe(repo: str) -> tuple[str | None, str]:
    """``(work-tree root, "")`` for ``repo``, or ``(None, the failed probe's stderr)``.

    git's line in that stderr is what tells a folder with no repository apart from
    one git refuses for another reason (a ``.git`` file naming a missing directory,
    another user's repository, an unreadable one), so the create endpoint can say
    which (:func:`_not_a_repo_refusal`). The probe runs in the C locale, as the Git
    panel's probes do, because that classifier reads git's English wording; the
    credential scrub keeps ``LANG``, so a localized git would otherwise answer in
    words it does not know. When the hook-config scan's git is the one that
    refuses, the stderr is that git's own, not the scan's display-clipped error,
    so a long ``gitdir:`` path cannot cut git's reason off.
    """
    env = {**os.environ, "LC_ALL": "C", "LANGUAGE": "C"}
    probe = _run_git(["rev-parse", "--show-toplevel"], repo, env=env, scan_git_stderr=True)
    top = git_path_output(probe.stdout) if probe.returncode == 0 else ""
    if not top:
        return None, probe.stderr or probe.stdout or ""
    return os.path.realpath(top), ""


def _git_toplevel(repo: str) -> str | None:
    """Return the work-tree root containing ``repo``, or None if not a repo."""
    return _toplevel_probe(repo)[0]


# git opens each of its own diagnostics with one of these (its `die`, `error` and
# `warning` reports). The hook-config scan keeps only the end of a long stderr,
# which can begin inside a launcher advisory, and that fragment carries no
# prefix, so its words (an unreadable file's "Permission denied", say) never
# decide the cause.
_GIT_DIAGNOSTIC_PREFIXES = ("fatal:", "error:", "warning:")

# Why git could not open a project as a work tree, read from git's own line, in
# match order: (code, lowercase fragments any of which identify it, message).
# "not a git repository: <path>" is git's answer for a `.git` file whose
# `gitdir:` target is not a repository; with no `.git` at all git says
# "not a git repository (or any ...".
_NOT_A_REPO_REASONS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        GIT_DUBIOUS_OWNERSHIP_CODE,
        (GIT_DUBIOUS_OWNERSHIP_FRAGMENT,),
        GIT_DUBIOUS_OWNERSHIP_MESSAGE,
    ),
    (
        "git_permission_denied",
        ("permission denied",),
        "git cannot read this repository: permission denied",
    ),
    (
        "broken_gitfile",
        ("not a git repository: ", "gitfile"),
        "Not a git repository: this folder's .git file points at a git "
        "directory that is missing or invalid",
    ),
    ("not_a_git_repository", ("not a git repository",), "Not a git repository"),
)


def _not_a_repo_refusal(stderr: str) -> tuple[str, str, str]:
    """``(code, message, git's line)`` for a toplevel probe that failed with ``stderr``.

    Every line is read, because git's is not always first: the sandbox launcher
    can print a ``sandbox: WARNING`` advisory before it execs git, and those lines
    are skipped. The first of git's lines that names a reason decides; with none,
    the cause is unknown and git's first line (else the first remaining one, such
    as a launcher's exec failure) is shown. A line is classified and returned whole,
    never clipped here, because a reason can follow a long path ("failed to stat
    '<path>': Permission denied") and a clip can cut a credential URL's closing
    ``@`` so redaction would miss it. The caller redacts, then clips.
    """
    lines = []
    for raw in stderr.splitlines():
        line = raw.strip()
        if line and not line.startswith(_SANDBOX_LAUNCHER_WARNING_PREFIX):
            lines.append(line)
    gits = [line for line in lines if line.lower().startswith(_GIT_DIAGNOSTIC_PREFIXES)]
    for line in gits:
        folded = line.lower()
        for code, fragments, message in _NOT_A_REPO_REASONS:
            if any(fragment in folded for fragment in fragments):
                return code, message, line
    detail = (gits or lines or ["git failed"])[0]
    return "git_probe_failed", "git could not open this directory as a repository", detail


def _git_error(proc: subprocess.CompletedProcess[str]) -> str:
    """Condense git's stderr into a single-line message for the UI."""
    text = (proc.stderr or proc.stdout or "").strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "git failed"
    # git names the cause on its first "error:" or "fatal:" line, which a progress line
    # such as `worktree add`'s "Preparing worktree (...)" can precede.
    causes = [line for line in lines if line.startswith(("error:", "fatal:"))]
    return (causes or lines)[0][:300]


def _norm_path(path: str) -> str:
    """Normalized, case-folded form used to compare paths against git's output."""
    return os.path.normcase(os.path.normpath(path))


#: The answer for a worktree list git could not give.
_WORKTREE_LIST_FAILED = "git could not list this repository's worktrees"


def _worktree_records(root: str) -> list[list[str]] | str:
    """Every registered tree's ``worktree list --porcelain`` fields, or why there are none.

    Each record is its fields, ``worktree <path>`` first, spelled as ``-z`` gives
    them, except that the line form C-quotes a lock reason that needs quoting.
    ``-z`` because a worktree path may itself contain a newline: in the line
    form such a path splits across records. A git older than 2.36 refuses ``-z``;
    there the line form is read instead, and only when it proves itself whole
    (:mod:`.worktree_listing`). A line listing that does not is refused with the
    message naming git 2.36. Any other failure is :data:`_WORKTREE_LIST_FAILED`.
    """
    listing = _run_git(["worktree", "list", "--porcelain", "-z"], root)
    if listing.returncode == 0:
        return worktree_listing.records_from_nul(listing.stdout)
    version = worktree_listing.git_version(_run_git(["version"], root).stdout)
    if version is None or version >= worktree_listing.Z_LISTING_GIT:
        return _WORKTREE_LIST_FAILED
    common = _run_git(["rev-parse", "--git-common-dir"], root, stdout_decoder=utf8_path_stdout)
    if common.returncode != 0 or not common.stdout.endswith("\n"):
        return _WORKTREE_LIST_FAILED
    common_dir = os.path.join(root, common.stdout[:-1])
    # The registry is counted on both sides of the listing: a tree added or removed
    # in between would leave room for one record that a split path made up.
    # shortcut: a removal and an addition that both land in that window still
    # balance; compare the listed paths with the gitdir files if that is ever seen.
    registered = worktree_listing.registered_linked_trees(common_dir)
    if registered is None:
        return _WORKTREE_LIST_FAILED
    lines = _run_git(["worktree", "list", "--porcelain"], root)
    if lines.returncode != 0 or worktree_listing.registered_linked_trees(common_dir) != registered:
        return _WORKTREE_LIST_FAILED
    records = worktree_listing.records_from_lines(lines.stdout, registered)
    return worktree_listing.UNSAFE_LISTING.format(*version) if records is None else records


def _worktree_list_failure(root: str) -> str:
    """Why :func:`_worktree_branches` answered None, for the user (asked again)."""
    records = _worktree_records(root)
    return records if isinstance(records, str) else _WORKTREE_LIST_FAILED


def _worktree_branches(root: str) -> dict[str, str] | None:
    """Map ``normalized worktree path -> branch name`` for every registered tree.

    Returns ``None`` when the git query itself FAILS, which is deliberately
    distinct from an empty mapping: "git could not tell us" must never be read as
    "nothing is registered", because cleanup keys destructive decisions off this
    answer.

    Parsed from ``worktree list --porcelain`` (:func:`_worktree_records`), whose
    per-tree block carries a ``branch refs/heads/<name>`` line (absent when
    detached, which maps to "").
    The path alone is not enough to identify a worktree for reuse: ``_dir_slug``
    keeps only a branch's LAST segment, so ``feat/foo`` and ``fix/foo`` derive the
    same destination. Matching on path only would hand back the wrong branch's
    worktree as "reused".
    """
    records = _worktree_records(root)
    if isinstance(records, str):
        return None
    trees: dict[str, str] = {}
    for record in records:
        current = _norm_path(record[0][len("worktree ") :])
        trees[current] = ""
        for field in record[1:]:
            if field.startswith("branch "):
                ref = field[len("branch ") :]
                trees[current] = ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else ref
    return trees


def _worktree_extension_on(root: str) -> bool:
    """True when ``extensions.worktreeConfig`` is enabled for this repo.

    Without the extension git ignores ``$GIT_DIR/config.worktree`` entirely, so
    the ``--worktree`` config scope is never live and is not probed. With it on
    the scope IS probed — unconditionally. Whether the file exists is decided
    only AFTER a probe fails (:func:`_worktree_probe_failure_is_empty_scope`):
    an existence pre-check would drop the scope on a stale fact and never look
    at a file git goes on to read.

    ``--local`` is load-bearing: git takes the extension from the REPO config
    only (a global ``true`` does not enable it), while a merged read lets a
    worktree-scoped ``extensions.worktreeConfig=false`` win the chain and hide
    the very scope it lives in — the file stays live and a driver in it would
    execute unseen. ``--bool`` folds every git-true spelling (yes/on/1/
    valueless) to ``true``; ``--includes`` keeps ``include.path`` resolution on.
    """
    ext = _run_git(
        ["config", "--local", "--includes", "--bool", "--get", "extensions.worktreeConfig"],
        root,
    )
    return ext.returncode == 0 and ext.stdout.strip() == "true"


def _worktree_probe_failure_is_empty_scope(root: str) -> bool:
    """True when a failed ``--worktree`` probe hit the empty scope git creates lazily.

    Called only AFTER ``git config --worktree ...`` exited non-zero. ``$GIT_DIR``
    is **per worktree**: the common dir for the main worktree, but
    ``$GIT_COMMON_DIR/worktrees/<id>`` for a linked one — so ``--git-common-dir``
    misses a linked worktree's own file entirely (verified: a filter declared
    there executed during checkout while the common dir had no
    ``config.worktree`` at all). ``--absolute-git-dir`` resolves the right
    directory in both cases. The classification itself is the shared decision in
    :func:`kiro_crew.git_worktree_scope.worktree_probe_failure_is_empty_scope`.
    """
    # utf8_path_stdout, not the default display decode: this answer is handed
    # to an ``os.lstat``, so a non-UTF-8 byte in the real path must survive as
    # a PEP 383 surrogate that ``os.fsencode`` restores byte-exactly. The
    # default ``errors="replace"`` would rewrite that byte to U+FFFD, the
    # lstat would miss an existing ``config.worktree``, and this fail-closed
    # guard would clear a scope git still reads.
    gitdir = _run_git(["rev-parse", "--absolute-git-dir"], root, stdout_decoder=utf8_path_stdout)
    return worktree_probe_failure_is_empty_scope(
        gitdir.stdout if gitdir.returncode == 0 else "", root
    )


def _checkout_filter(root: str) -> str:
    """Name of a repo-supplied content filter git would run on checkout, else "".

    Defense in depth for the same class the ``-c`` overrides close. A
    ``.gitattributes`` entry can name a filter (``foo``) whose driver is defined
    in config as ``filter.foo.process`` / ``.smudge``; ``git worktree add``
    checks files out, so that driver would run. Filter DRIVERS can only come from
    a config file (never from ``.gitattributes``, and never from a remote — clone
    does not transfer config), so the repository-scoped sources are the two
    config scopes git reads from inside the repo: ``--local`` (``.git/config``)
    and, when :func:`_worktree_extension_on`, ``--worktree``
    (``$GIT_DIR/config.worktree``, per-worktree). Probing only ``--local`` was a real
    hole: ``git config --local --name-only --list`` does NOT report
    worktree-scoped keys, so a repo with ``extensions.worktreeConfig=true`` and
    ``filter.evil.smudge`` in ``config.worktree`` passed the check and the driver
    executed during checkout (verified empirically).

    ``--includes`` is mandatory on both probes. For a *specific* scope query
    (``--local``/``--worktree``) git defaults include-following OFF, so a driver
    reached through ``include.path = hostile.cfg`` was invisible to the probe yet
    still resolved — and executed — during checkout (verified empirically).

    Rather than try to neutralize an unbounded set of ``filter.<name>.*`` keys
    with ``-c``, refuse the operation and tell the user to create the worktree
    themselves. A probe that fails (git error on a scope that is live) also
    refuses: we cannot prove the repo is filter-free, so we do not proceed.

    Global/system config is deliberately NOT probed: that is the user's own
    machine configuration (``git lfs install`` writes there), not something the
    repository supplies.
    """
    scopes = ["--local"]
    if _worktree_extension_on(root):
        scopes.append("--worktree")
    for scope in scopes:
        proc = _run_git(["config", scope, "--includes", "--name-only", "--list"], root)
        if proc.returncode != 0:
            # Probe-first, classify after: git creates config.worktree lazily,
            # so a --worktree probe that failed on a genuinely ABSENT file is
            # the empty scope, not an unreadable one. Every other failure —
            # this scope with the file present, or any --local failure —
            # refuses: the repo cannot be proven filter-free.
            if scope == "--worktree" and _worktree_probe_failure_is_empty_scope(root):
                continue
            return _FILTER_PROBE_FAILED
        for key in proc.stdout.splitlines():
            key = key.strip()
            if _FILTER_KEY_RE.match(key):
                return key[:120]
    return ""


def _resolve_commit(root: str, ref: str) -> str:
    """Commit sha for ``ref``, or "" when it does not resolve."""
    proc = _run_git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], root)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _claim_branch(root: str, branch: str, base_sha: str) -> bool:
    """Atomically create ``refs/heads/<branch>`` at ``base_sha``; False if taken.

    The empty old-value argument means "the ref must not exist", so git's ref
    lock decides the winner: exactly one of N concurrent requests for the same
    branch gets a zero exit. A check-then-create (a branch lookup followed by
    ``worktree add -b``) cannot do this: two requests could both observe the
    branch as absent, and the loser's cleanup would then delete the winner's
    branch and working tree.

    A True return is also this request's PROOF OF CREATION: only the claimant may
    later delete the branch.
    """
    proc = _run_git(
        ["update-ref", "--create-reflog", f"refs/heads/{branch}", base_sha, ""],
        root,
    )
    return proc.returncode == 0


def _delete_ref_if_unchanged(root: str, branch: str, base_sha: str) -> bool:
    """Delete ``refs/heads/<branch>`` only while it still points at ``base_sha``.

    ``update-ref -d <ref> <old>`` is git's compare-and-delete: it refuses when the
    ref has moved, which is what keeps cleanup from discarding commits a
    concurrent process added after our claim. With no ``base_sha`` recorded (older
    call sites) there is nothing to compare against, so nothing is deleted —
    leaving a claimed branch behind is recoverable, deleting someone's commits is
    not.
    """
    if not base_sha:
        logger.warning(
            "worktree cleanup has no claimed sha for %s in %s; leaving the branch in place",
            branch,
            root,
        )
        return False
    proc = _run_git(["update-ref", "-d", f"refs/heads/{branch}", base_sha], root)
    return proc.returncode == 0


def _deregister_missing(root: str, dest: str) -> bool:
    """Drop git's registration of ``dest`` once its folder is gone, and nothing else.

    Never ``git worktree prune``. This git runs inside the sandbox, which hides
    every session's scratch root, so a repository-wide prune reads every scratch
    worktree of ``root`` another session keeps there as "gitdir file points to
    non-existent location" and deletes its ``.git/worktrees/<id>`` while that
    session is still working in it. ``git worktree remove <path>`` on a path that
    is gone drops that one registration and exits 0; on a path git never
    registered it exits 128 and touches nothing, so a call with nothing to drop is
    harmless. It is only run once the folder is gone: with the folder in place git
    would delete the tree itself, and a tree still standing here is not proven to
    be this request's own. That check and the remove are two steps, so the caller
    holds the lock that serializes creation at ``dest`` across them (``_repo_lock``
    for the follow-up card, ``crewmate_worktree._lock`` for Bot and run worktrees);
    otherwise a worktree added at ``dest`` in between would be the one removed.

    A ``worktree add`` that was killed mid-way (the timeout) leaves its
    registration LOCKED with git's own reason ``initializing``: git writes that
    lock before it writes the tree and clears it only when the add completes, and
    a killed process never gets there. ``worktree remove`` refuses a locked
    registration, folder or no folder, so exactly that lock is lifted first; a
    lock with any other reason is someone's and stays. Returns whether git lists
    the registration no more (False when it could not be read, or is still
    there), so a caller about to recreate the tree can refuse instead of running
    an add that git would answer with "missing but locked worktree".
    """
    if os.path.lexists(dest):
        return False
    if _run_git(["worktree", "remove", dest], root).returncode != 0:
        if _lock_reason(root, dest) == _GIT_ADD_LOCK_REASON:
            _run_git(["worktree", "unlock", dest], root)
            _run_git(["worktree", "remove", dest], root)
    listing = _worktree_branches(root)
    return listing is not None and _norm_path(dest) not in listing


#: The lock reason ``git worktree add`` writes for itself while it builds a tree
#: (``builtin/worktree.c``), and the only one :func:`_deregister_missing` lifts.
#: Git translates it with the locale of the ADDING process, so that add runs
#: under :func:`_c_locale_env`, where it is this word.
_GIT_ADD_LOCK_REASON = "initializing"


def _c_locale_env() -> dict[str, str]:
    """The environment for a git whose words this module reads back.

    Every ``worktree add`` this package runs takes it, so the lock a killed add
    leaves reads ``initializing`` whatever the user's locale. Its cost is that
    git's own error for a failed add, which :func:`_git_error` shows the user,
    is English under any locale.
    """
    return {**os.environ, "LC_ALL": "C", "LANGUAGE": "C"}


def _lock_reason(root: str, dest: str, unread: str | None = None) -> str | None:
    """The lock reason git records for the worktree at ``dest``, "" when locked
    without one, None when it is not locked or not listed, ``unread`` when the listing failed."""
    records = _worktree_records(root)
    if isinstance(records, str):
        return unread
    for record in records:
        if _norm_path(record[0][len("worktree ") :]) != _norm_path(dest):
            continue
        for field in record[1:]:
            if field == "locked" or field.startswith("locked "):
                return field[len("locked") :].strip()
    return None


def _dest_taken(dest: str) -> tuple[dict, int]:
    """The 409 for a destination that is someone else's directory."""
    return ({"error": f"Directory already exists: {dest}"}, 409)


#: What :func:`_reclaim` found: the tree is gone and the path free; it is this
#: route's own but still held (a coded 409); it is this route's own but has been
#: written into since (a coded 409 that never clears on its own); nothing of ours
#: is there (no receipt, or one that does not match; the plain 409); or the
#: directory changed identity while being removed (the plain 409, and nothing
#: there is to be trusted).
_Reclaim = Literal["gone", "held", "touched", "taken", "foreign"]


def _reclaim_leftover(root: str, branch: str, dest: str) -> tuple[dict, int] | None:
    """:func:`_reclaim` for an unregistered destination: the answer, or None to go on."""
    return _reclaim(root, branch, dest)[1]


def _reclaim(root: str, branch: str, dest: str) -> tuple[_Reclaim, tuple[dict, int] | None]:
    """Delete the tree a failed create for ``branch`` left at ``dest``, or say why not.

    For an existing destination git registers to no branch, or registers to
    ``branch`` while a receipt names it (a ``worktree add`` that timed out after
    registering). ``"gone"`` (with ``None``) means the tree is gone and the create
    can proceed. Otherwise the answer is the plain 409 for a tree this route
    cannot prove it made (``"taken"``: no receipt, or a receipt for another
    directory) or that changed under the removal (``"foreign"``), 409
    ``worktree_leftover`` (``"held"``) naming the tree when it is this route's
    own but a file in it is still held (the receipt stays for the next retry),
    or 409 ``worktree_leftover_touched`` (``"touched"``) when it is this route's
    own but not as the failed create left it.

    The proof is a receipt in a crew-home leaf every sandbox seals read-only
    matching root, branch, dest and the directory's identity (device, inode and
    birth time, read when this route's ``mkdir`` made it): neither repository
    content nor the sandboxed agent can write it, and a clone or any other
    directory placed at the path later has another identity. A receipt the
    directory at the path does not match is dropped on the spot. A receipt naming
    the directory for another branch that derives the same destination is left
    for that branch. The removal itself runs against a descriptor on the
    directory whose identity was checked (:func:`worktree_leftovers.remove_leftover`),
    so a directory swapped in under the name is left alone.
    """
    try:
        if not leftovers.has_receipt(root, dest):
            # Nothing recorded, so nothing to reclaim: the directory is not even
            # opened, and whatever is there is someone else's.
            return "taken", _dest_taken(dest)
        identity = leftovers.dir_identity(dest)
        verdict = leftovers.receipt_verdict(root, branch, dest, identity)
    except OSError:
        # Could not look, at the directory or at the receipt (a sharing or
        # permission refusal): neither proof the directory is ours nor proof it
        # is not, so the receipt stays for the next retry and this one is
        # answered as a held leftover.
        return "held", _leftover_refusal(dest, branch)
    if verdict == "stale":
        leftovers.drop_receipt(root, dest)
    if verdict != "ours":
        return "taken", _dest_taken(dest)
    assert identity is not None
    try:
        rows = leftovers.recorded_rows(root, dest)
    except OSError:
        # The receipt matched a moment ago but cannot be read now: doubt keeps
        # the receipt and refuses this retry, never the guard.
        return "held", _leftover_refusal(dest, branch)
    if rows is None or leftovers.tree_differs(dest, rows):
        # A receipt with no snapshot to compare with cannot vouch for the tree
        # any more than a differing one can.
        # The identity cannot see work done inside the directory since; a tree
        # that differs from the receipt's snapshot is somebody's and is not
        # deleted. Its own code: it never clears on its own, so a retry loop
        # must stop, and it must never be mistaken for a reusable worktree. A
        # directory swapped in since the identity was read differs too, and is
        # told apart by reading the identity again: that one is simply taken.
        try:
            still_ours = leftovers.dir_identity(dest) == identity
        except OSError:
            still_ours = False
        if not still_ours:
            return "taken", _dest_taken(dest)
        return "touched", _touched_refusal(dest, branch)
    outcome = leftovers.remove_leftover(dest, identity, recorded=rows)
    if outcome == "gone":
        leftovers.drop_receipt(root, dest)
        return "gone", None
    if outcome == "foreign":
        return "foreign", _dest_taken(dest)
    if outcome == "touched":
        return "touched", _touched_refusal(dest, branch)
    return "held", _leftover_refusal(dest, branch)


#: The ``code`` of the 409 for this route's own leftover; the Slack bind retries it.
_LEFTOVER_CODE = "worktree_leftover"


def _leftover_refusal(dest: str, branch: str) -> tuple[dict, int]:
    """The 409 for this route's own leftover that still cannot be removed."""
    return (
        {
            "error": (
                f"{dest} is left over from an earlier attempt to create the worktree "
                f"for {branch} that failed, and something in it cannot be removed yet "
                "(a file held open, or an entry without permission). Close whatever "
                "has it open, or delete the folder, and try again."
            ),
            "code": _LEFTOVER_CODE,
        },
        409,
    )


#: The ``code`` of the 409 for this route's own leftover that has been written
#: into since: never cleared by a retry, so the Slack bind settles on it.
_TOUCHED_CODE = "worktree_leftover_touched"


def _touched_refusal(dest: str, branch: str) -> tuple[dict, int]:
    """The 409 for this route's own leftover that has been written into since."""
    return (
        {
            "error": (
                (
                    f"{dest} is left from an earlier failed try to create the worktree for "
                    f"{branch}, and something was written into it since. Move anything you "
                    "want to keep out of it, delete the folder, then try again."
                )
            ),
            "code": _TOUCHED_CODE,
        },
        409,
    )


#: The 409 ``code`` for a tree git still locks ``initializing``: the Slack bind settles on it.
_UNFINISHED_CODE = "worktree_unfinished"


def _unfinished_refusal(root: str, dest: str, branch: str) -> tuple[dict, int]:
    """The 409 for a registered tree whose ``git worktree add`` never finished.

    A create never takes a branch it did not claim, so the add's branch goes with the tree: while
    the base a create claims from holds its tip, first, by one ref transaction git refuses unless
    the base is still at the commit read here (and locks meanwhile); else last, by ``branch -d``,
    refused while it holds commits not in its upstream (HEAD when it has none)."""
    git, ref, base = f"git -C {shlex.quote(root)}", f"refs/heads/{branch}", _resolve_base_ref(root)
    tip, at, note = _resolve_commit(root, ref), _resolve_commit(root, base), ""
    steps = [f"`{git} worktree {v} {shlex.quote(dest)}`" for v in ("unlock", "remove --force")]
    if tip and at and _run_git(["merge-base", "--is-ancestor", tip, at], root).returncode == 0:
        edits = f"'verify %s %s\\ndelete %s %s\\n' {base} {at} {shlex.quote(ref)} {tip}"
        steps.insert(0, f"`printf {edits} | {git} update-ref --stdin`")
        note = (
            f" The first deletes the branch only while {base} is at the commit read here, so after"
            " any move, even forward, it deletes nothing (trying again prints it anew), as it does"
            " outside a POSIX shell (no printf, or Windows PowerShell 5.1's CRLF line ends)."
        )
    else:
        steps.append(f"`{git} branch -d {shlex.quote(branch)}`")
    return (
        {
            "error": (
                f"The worktree for {branch} at {dest} is left over from a `git worktree add` "
                f"that did not finish. If nothing in it is yours, run {steps[0]}, {steps[1]} "
                f"and {steps[2]} in that order, stopping at any that fails, then try again.{note}"
            ),
            "code": _UNFINISHED_CODE,
        },
        409,
    )


def _registration_refusal(dest: str, branch: str) -> tuple[dict, int]:
    """The 409 for a reclaimed leftover whose git registration would not go."""
    return (
        {
            "error": (
                f"{dest} was left over from an earlier attempt to create the worktree "
                f"for {branch} that failed and has been removed, but git still lists it "
                "as a worktree and refused to drop that entry. Run "
                f"`git worktree remove --force --force {shlex.quote(dest)}` in the "
                "repository, and try again."
            ),
            "code": _LEFTOVER_CODE,
        },
        409,
    )


def _cleanup_partial(
    root: str,
    dest: str,
    branch: str,
    *,
    claimed: bool,
    created: bool,
    base_sha: str = "",
    made: leftovers.DirIdentity | None = None,
) -> None:
    """Best-effort unwind of a half-created worktree/branch pair.

    ``git worktree add`` can register the worktree and create the branch before
    failing later in the same command (or time out mid-way), leaving artifacts
    that make every retry 409 on "already exists".

    Removes ONLY what this request can PROVE it created:

    * the destination, only when ``created`` — i.e. this request's own
      :func:`os.mkdir` created that directory, which is an atomic claim that fails
      with ``EEXIST`` if anyone else got there first. An additional guard skips it
      if git reports the path registered to a DIFFERENT branch, and if the
      listing could not be read at all (``None``) the directory is still ours by
      the mkdir claim, so only the deregistration is best-effort. ``made`` is the
      identity the directory had when this request's ``mkdir`` made it; with it
      the delete runs against a descriptor on the directory of that identity
      (:func:`worktree_leftovers.remove_leftover`), so a directory swapped in at
      the name since is left alone, and a destination the delete leaves standing
      (a file in it held open, on Windows) gets a receipt in a sealed crew-home
      leaf (:func:`worktree_leftovers.write_receipt`) so the next create for the
      same branch can try the delete again (:func:`_reclaim_leftover`); an
      identity without a birth time still anchors the delete and writes no
      receipt. Without any (a caller that read none) the tree goes by name and
      no receipt is written.
    * the branch, only when ``claimed`` — :func:`_claim_branch` returned True, so
      the ref did not exist beforehand.

    Never inferring ownership from "git lists nothing here" is the point: that
    answer is also what a transient listing failure looks like, and a wrong read
    would recursively delete a directory belonging to something else.
    """
    record_leftover = False
    if created:
        registered = _worktree_branches(root)
        foreign = registered is not None and registered.get(_norm_path(dest), branch) != branch
        if not foreign and made is not None:
            # The registration, if git left one, goes with `_deregister_missing`
            # below once the directory is gone.
            outcome = leftovers.remove_leftover(dest, made)
            if outcome == "held":
                logger.warning(
                    "worktree cleanup could not remove the new worktree for branch %s", branch
                )
                # Written once the branch step below has run, so the receipt
                # records the branch tip the cleanup leaves.
                record_leftover = True
            elif outcome == "foreign":
                logger.warning(
                    "worktree cleanup left %s alone: the directory there is not the one "
                    "this request made for branch %s",
                    dest,
                    branch,
                )
        elif not foreign:
            _run_git(["worktree", "remove", "--force", dest], root)
            if os.path.isdir(dest):
                # `worktree remove` refused (e.g. never registered) — drop the
                # directory we created ourselves so the retry path is clear.
                left: list[str] = []
                if not platform_compat.rmtree_force(dest, failures=left):
                    logger.warning(
                        "worktree cleanup could not remove %d entries of the new worktree "
                        "for branch %s",
                        len(left),
                        branch,
                    )
    # Deregister BEFORE deleting the branch: when `worktree remove` failed and the
    # tree was dropped with rmtree, git still lists the worktree as checked out on
    # this branch and refuses `branch -D` ("used by worktree"), which would leave
    # the claimed branch behind and make the retry the docstring promises hit
    # "branch already exists". Delete is retried once after a second
    # deregistration, and a branch that survives both is logged rather than ignored.
    _deregister_missing(root, dest)
    if claimed:
        # A concurrent `git worktree add` (or a plain checkout) can ADOPT the
        # branch we claimed while this request was failing. `update-ref -d` has
        # none of `branch -D`'s "used by worktree" protection, so deleting here
        # would leave that worktree sitting on a dangling ref. Re-list AFTER the
        # deregistration — that is what removes our own stale registration — and
        # keep the branch when any surviving worktree other than our own
        # destination holds it. An unreadable listing cannot PROVE nobody adopted
        # it, so it keeps the branch too: a retry reporting "already exists" is
        # recoverable, breaking someone else's worktree is not.
        registered = _worktree_branches(root)
        if registered is None or any(
            held == branch and path != _norm_path(dest) for path, held in registered.items()
        ):
            logger.warning(
                "worktree cleanup left claimed branch %s in %s: another worktree "
                "holds it (or the worktree list could not be read)",
                branch,
                root,
            )
        # COMPARE-AND-DELETE, never `branch -D`: a concurrent git process can
        # advance the ref between our claim and this cleanup (a commit, a push
        # into it), and a force delete would leave those commits unreferenced.
        # `update-ref -d <ref> <old>` deletes ONLY while the ref still points at
        # the value we claimed, so an advanced branch is left alone.
        elif _delete_ref_if_unchanged(root, branch, base_sha) is False:
            _deregister_missing(root, dest)
            if _delete_ref_if_unchanged(root, branch, base_sha) is False:
                logger.warning(
                    "worktree cleanup could not delete claimed branch %s in %s; "
                    "a retry will report it as already existing",
                    branch,
                    root,
                )
    if record_leftover:
        assert made is not None
        leftovers.write_receipt(
            root,
            branch,
            dest,
            made,
            now=time.time(),
            branch_tip=_resolve_commit(root, f"refs/heads/{branch}"),
        )


_IN_USE_UNVERIFIED = "git could not confirm it is unused"


def _worktree_in_use(root: str, dest: str, branch: str) -> str:
    """Why the registered worktree at ``dest`` is not a retry's untouched tree, or "".

    A retry of a request whose session never opened finds the tree exactly as
    ``worktree add`` left it: a clean working tree, and a branch with no commit
    beyond the base it is cut from. Anything else means a session has worked
    there, and handing the tree to a new caller would put two sessions in one
    checkout. Every probe that cannot answer counts as in use.

    ``status`` runs inside ``dest``, so dest's own config scopes are screened
    for a filter driver first (:func:`_checkout_filter`), and
    ``--no-optional-locks`` keeps it from taking the index lock of a tree an
    agent may be using.

    ``--ignore-submodules=all`` keeps the probe out of every submodule.
    :func:`_checkout_filter` screens only the superproject's config, so a
    submodule carrying its own ``filter.<name>.clean``/``.smudge`` in
    ``.git/modules/<name>/config`` would otherwise run during a recursive
    ``status`` -- repository-controlled code the superproject screen never saw.
    A fresh ``worktree add`` does not check submodules out, and a session that
    advanced a submodule POINTER did so in a commit, which the branch-ahead
    count below still catches; so ignoring submodule working state loses no
    signal this check needs.
    """
    if _checkout_filter(dest):
        return _IN_USE_UNVERIFIED
    status = _run_git(
        ["--no-optional-locks", "status", "--porcelain", "--ignore-submodules=all"], dest
    )
    if status.returncode != 0:
        return _IN_USE_UNVERIFIED
    if status.stdout.strip():
        return "it has uncommitted changes"
    base = _resolve_base_ref(root)
    base_sha = _resolve_commit(root, base)
    if not base_sha:
        return _IN_USE_UNVERIFIED
    ahead = _run_git(["rev-list", "--count", f"{base_sha}..refs/heads/{branch}"], root)
    try:
        ahead_count = int(ahead.stdout.strip()) if ahead.returncode == 0 else -1
    except ValueError:
        ahead_count = -1
    if ahead_count < 0:
        return _IN_USE_UNVERIFIED
    if ahead_count:
        return f"its branch has commits that are not on {base}"
    return ""


def _in_use_refusal(dest: str, branch: str, reason: str) -> tuple[dict, int]:
    """The 409 the follow-up card shows when the worktree for ``branch`` is in use."""
    return (
        {
            "error": (
                f"The worktree for {branch} at {dest} is already in use ({reason}). "
                "Continue in the session working there instead of starting a second one."
            ),
            "code": "worktree_in_use",
        },
        409,
    )


def _create_worktree_sync(root: str, branch: str, at_head: bool = False) -> tuple[dict, int]:
    """Blocking half of the endpoint: ``(json_body, http_status)``; *at_head* branches at HEAD."""
    parent = os.path.dirname(root)
    dest = os.path.join(parent, f"{os.path.basename(root)}-wt-{_dir_slug(branch)}")
    # A `dest` that is its own realpath gives both gates the same spelling to judge, so the
    # canonical one answers, inline on this worker: a resolver stall cooldown cannot refuse
    # a healthy repository. A link at the derived name keeps the bounded gate.
    try:
        canonical = os.path.realpath(dest) == dest
    except OSError:
        canonical = False
    if is_sensitive_canonical_path(dest) if canonical else is_sensitive_path(dest):
        return ({"error": "Access denied"}, 403)

    offending = _checkout_filter(root)
    if offending:
        return (
            {
                "error": (
                    f"This repository configures a content filter ({offending}) that git "
                    "would run on checkout. Create the worktree manually."
                )
            },
            409,
        )

    registered = _worktree_branches(root)
    if registered is None:
        return ({"error": _worktree_list_failure(root)}, 503)

    # Idempotent re-entry: if the destination is ALREADY the registered worktree
    # for this repo ON THIS BRANCH, this may be a retry of a request whose second
    # half (opening the session) failed. Report success with the existing pair
    # instead of 409-ing, so the card's retry can complete -- but only while the
    # tree is as `worktree add` left it. A tree with changes or new commits is a
    # session's work, and the same card offered again must not open a second
    # session in it. Anything else at that path is someone else's -- including a
    # worktree for a DIFFERENT branch that happens to derive the same directory
    # name -- and is refused. The one exception is a tree a failed create for
    # THIS branch left behind, vouched for by the receipt `_cleanup_partial`
    # wrote when its delete was refused. That delete is tried again here, and a
    # tree still refusing is named as the leftover it is. Such a tree is usually
    # unregistered, but a `worktree add` that timed out after registering leaves
    # the registration too (the deregistration waits for the folder to go), and
    # that registration must not pass the held tree off as a reusable worktree:
    # with a receipt for it the reclaim runs first, and once the tree is gone
    # the registration is dropped and the create goes on as for a free path. A
    # receipt the registered tree does not match is dropped by the reclaim and
    # the tree is judged as any registered worktree is. Unlike the unregistered
    # leftover, a registered one is a working worktree someone could have taken
    # up since the failed create, and the receipt's identity cannot see work
    # done inside the directory. A branch ref that does not name the commit the
    # receipt recorded (none, when the cleanup deleted the branch it claimed; the
    # kept branch's tip for a Slack channel's own branch) means a commit was made
    # in the tree or by hand, and sends the tree to the ordinary reuse judgement
    # instead; a tree that is not as the failed create left it is refused by
    # `_reclaim` itself ("touched"), never judged for reuse, since a half-built
    # tree is not a worktree to hand anyone. A registered tree no receipt vouches for that git
    # still locks `initializing` is an add a SIGKILL stopped: it is refused as unfinished before
    # the reuse judgement and nothing is removed, as an agent's sandbox can write that `.git` lock.
    if os.path.lexists(dest):
        reclaimed = False
        if (
            registered.get(_norm_path(dest)) == branch
            and leftovers.has_receipt(root, dest)
            and _resolve_commit(root, f"refs/heads/{branch}")
            == (leftovers.recorded_branch_tip(root, dest) or "")
        ):
            outcome, answer = _reclaim(root, branch, dest)
            if outcome in ("held", "touched", "foreign"):
                assert answer is not None
                return answer
            reclaimed = outcome == "gone"
            if reclaimed and not _deregister_missing(root, dest):
                return _registration_refusal(dest, branch)
            # "taken": the receipt did not name this tree (dropped, or another
            # branch's); the registered tree is judged as any other below.
        if not reclaimed:
            if registered.get(_norm_path(dest)) == branch:
                if _lock_reason(root, dest) == _GIT_ADD_LOCK_REASON:
                    return _unfinished_refusal(root, dest, branch)
                in_use = _worktree_in_use(root, dest, branch)
                if in_use:
                    return _in_use_refusal(dest, branch, in_use)
                return (
                    {"ok": True, "path": dest, "branch": branch, "base": "", "reused": True},
                    200,
                )
            if _norm_path(dest) in registered:
                return _dest_taken(dest)
            refusal = _reclaim_leftover(root, branch, dest)
            if refusal is not None:
                return refusal

    base = "HEAD" if at_head else _resolve_base_ref(root)
    base_sha = _resolve_commit(root, base)
    if not base_sha and at_head:
        # No commit yet, so no HEAD to copy; the fork's notice shows this line.
        return ({"error": "This project has no commit yet. Commit once, then fork again."}, 400)
    if not base_sha:
        return ({"error": f"Cannot resolve a commit to branch from ({base})"}, 400)
    # Claim the branch BEFORE creating anything, so concurrent requests for the
    # same branch are decided by git's ref lock rather than by a check that both
    # can pass. `worktree add` then checks out the ref we own instead of creating
    # it with `-b`.
    if not _claim_branch(root, branch, base_sha):
        return ({"error": f"Branch already exists: {branch}"}, 409)

    # Claim the DESTINATION the same way, with an atomic mkdir: EEXIST means
    # something else owns that path, and a successful mkdir is this request's
    # proof of creation — the only thing that later authorizes deleting it.
    # `git worktree add` accepts an existing EMPTY directory, so pre-creating it
    # costs nothing (its "already exists" refusal applies to non-empty paths).
    try:
        os.mkdir(dest)
    except FileExistsError:
        _cleanup_partial(root, dest, branch, claimed=True, created=False, base_sha=base_sha)
        return _dest_taken(dest)
    except OSError as exc:
        _cleanup_partial(root, dest, branch, claimed=True, created=False, base_sha=base_sha)
        # The OSError detail and destination path stay server-side; the client
        # body (rendered verbatim in the UI) gets a generic message + code.
        logger.warning("worktree create failed: %s", exc)
        return ({"error": "cannot create worktree directory", "code": "worktree_mkdir_failed"}, 500)
    # The path was free, so the directory any receipt for it recorded is gone
    # (deleted by hand, say); the receipt must not outlive it. The identity read
    # here, before any checkout, is the one a receipt for this directory carries.
    leftovers.drop_receipt(root, dest)
    try:
        made = leftovers.dir_identity(dest)
    except OSError:
        made = None

    try:
        # Under the C locale, so the lock git writes for itself while it builds the
        # tree reads `initializing` in every language: that is the one lock
        # `_deregister_missing` lifts after an add the timeout killed.
        proc = _run_git(["worktree", "add", dest, branch], root, env=_c_locale_env())
    except subprocess.TimeoutExpired:
        # A timeout can still leave a registered worktree behind.
        _cleanup_partial(
            root, dest, branch, claimed=True, created=True, base_sha=base_sha, made=made
        )
        raise
    if proc.returncode != 0:
        _cleanup_partial(
            root, dest, branch, claimed=True, created=True, base_sha=base_sha, made=made
        )
        return ({"error": _git_error(proc)}, 400)
    if not os.path.isdir(dest):
        # Defensive: git reported success but the tree is not there.
        _cleanup_partial(
            root, dest, branch, claimed=True, created=True, base_sha=base_sha, made=made
        )
        return ({"error": "worktree add reported success but no directory was created"}, 500)
    return ({"ok": True, "path": dest, "branch": branch, "base": base, "reused": False}, 200)


def _allowed_repo_roots(state: object) -> list[str]:
    """Realpath'd project directories that some existing chat slot is scoped to.

    This is the allow-list ``repo`` must fall inside. The frontend only ever
    sends the active slot's own ``project``, so constraining to this set costs
    the feature nothing while removing the endpoint's arbitrary-path surface:
    without it, any authenticated dashboard caller could name *any* directory on
    the host and have git run against it (CodeQL: "uncontrolled data used in
    path expression"). Slot projects are set through
    ``/api/chat/slots/{slot}/project``, which already realpaths and
    sensitive-path-screens them.
    """
    roots: list[str] = []
    slots = getattr(state, "_slots", None) or {}
    for slot in list(getattr(slots, "values", list)()):
        project = str(getattr(slot, "project", "") or "")
        # Only blank text is skipped, never trimmed: Windows resolves "   " to the
        # gateway's working directory, which would then pass as an allowed root.
        if not project.strip():
            continue
        resolved = os.path.realpath(project)
        if os.path.isdir(resolved) and resolved not in roots:
            roots.append(resolved)
    return roots


def _match_allowed_root(candidate: str, roots: list[str]) -> str | None:
    """Return the allow-listed root that ``candidate`` names or sits inside.

    Returns the value FROM ``roots`` (a server-held slot project), never the
    caller's string — every filesystem operation downstream then runs on a path
    the server chose, which is both the point of the barrier and why CodeQL's
    "uncontrolled data used in path expression" does not apply: the request value
    is used for comparison only.

    ``candidate`` must be normalized by the caller. Comparison goes through
    ``os.path.normcase`` because Windows paths are case-insensitive and
    ``realpath`` does not reliably canonicalize case there — without it a
    differently-cased but identical path would be refused. The prefix test is
    ``os.sep``-terminated, so ``/repo-evil`` does not pass as inside ``/repo``.

    When several roots contain ``candidate`` the most specific (longest) one
    wins, whatever the slot order: a session scoped to ``/work`` must not shadow
    one scoped to the repository ``/work/app``, or git would probe ``/work``.
    """
    # ``normcase`` neither adds nor strips Windows' ``\\?\`` prefix, and a
    # ``realpath``-ed root can carry it while the caller's candidate does not; the
    # prefix is folded off both sides first so the lone prefix is not read as an
    # escape. Lexical only.
    from kiro_crew.platform_compat import strip_extended_length_prefix

    probe = os.path.normcase(strip_extended_length_prefix(candidate))
    best: str | None = None
    best_len = -1
    for root in roots:
        normalized = os.path.normcase(strip_extended_length_prefix(root))
        prefix = normalized.rstrip(os.sep)
        if (probe == normalized or probe.startswith(prefix + os.sep)) and len(prefix) > best_len:
            best, best_len = root, len(prefix)
    return best


async def api_worktree_create(request: web.Request) -> web.Response:
    """POST ``/api/worktree/create`` with ``{repo, branch}``: :func:`create_worktree` makes
    ``<parent>/<repo>-wt-<slug>`` on a new ``branch`` off the repo's default branch.
    """
    # Dashboard users only. The allow-list below is built from EVERY slot's
    # project, so an app caller reaching here could create a worktree inside a
    # repository belonging to another app's session.
    denied = deny_non_dashboard_caller(request, "worktree_create")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON", "code": "body_not_object"}, status=400)

    repo = body.get("repo")
    branch = body.get("branch")
    if not isinstance(repo, str) or not isinstance(branch, str):
        return web.json_response({"error": "repo and branch must be strings"}, status=400)
    return await create_worktree(request, repo, branch)


async def create_worktree(
    request: web.Request, repo: str, branch: str, *, at_head: bool = False
) -> web.Response:
    """The endpoint's work past its gate, or a fork's copy with *at_head* (chat_fork_worktree).
    See the module docstring for the input trust model."""
    caller = str(request.get("user") or "dashboard")
    # *repo* is a chat's stored project, kept as sent: a folder name can end in a space.
    branch = branch.strip()
    if not repo.strip() or not branch:
        return web.json_response({"error": "repo and branch are required"}, status=400)
    if len(branch) > MAX_FOLLOWUP_BRANCH or not is_valid_followup_branch(branch):
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="denied",
            resources=f"branch={branch[:120]}",
            error="invalid branch name",
        )
        return web.json_response({"error": "Invalid branch name"}, status=400)

    # Allow-list barrier FIRST, before the submitted value touches the
    # filesystem: it is normalized and compared as a string, and what comes back
    # is the server-held slot project. Every path operation from here down uses
    # `repo_root` (server-chosen), never the request value.
    # `_allowed_repo_roots` realpaths and stats every slot project, and the
    # checks below stat again. A project on stalled network storage would block
    # the event loop — and with it every session — for as long as the filesystem
    # takes to answer, so all of it runs on a worker thread, per the repo's
    # no-blocking-calls-on-the-loop rule.
    roots = await asyncio.to_thread(_allowed_repo_roots, request.app.get("state"))
    try:
        submitted = os.path.normpath(os.path.expanduser(repo))
    except ValueError:  # a NUL byte or a lone surrogate in the path
        submitted = ""
    repo_root = _match_allowed_root(submitted, roots) if submitted else None
    if repo_root is None:
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="denied",
            resources=f"repo={submitted[:300]}",
            error="outside slot project directories",
        )
        return web.json_response(
            {
                "error": (
                    "repo must be a project directory of an existing session. "
                    "Set the session's project first."
                )
            },
            status=403,
        )

    if not await asyncio.to_thread(os.path.isdir, repo_root):
        return web.json_response({"error": "repo is not a directory"}, status=400)
    if await asyncio.to_thread(is_sensitive_canonical_path, repo_root):
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="denied",
            resources=f"repo={repo_root}",
            error="sensitive path",
        )
        return web.json_response({"error": "Access denied"}, status=403)

    try:
        root, probe_stderr = await asyncio.to_thread(_toplevel_probe, repo_root)
    except SandboxUnavailable as exc:
        # Fail CLOSED: no OS isolation available, so the spawn does not happen.
        logger.warning("worktree_create: sandbox unavailable: %s", exc)
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="denied",
            resources=f"repo={repo_root}",
            error="sandbox backend unavailable",
        )
        return web.json_response({"error": _SANDBOX_REFUSAL}, status=503)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("worktree_create: git toplevel probe failed: %s", exc)
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="error",
            resources=f"repo={repo_root}",
            error=f"git is unavailable: {exc}",
        )
        return web.json_response({"error": "git is unavailable"}, status=503)
    if not root:
        # git's own line says which of several causes this is, and the card shows
        # the message, so a folder whose `.git` file points at a missing directory
        # is not answered as if it had no repository at all.
        code, message, detail = _not_a_repo_refusal(probe_stderr)
        # Redact the whole line first and clip second: a clip taken first can cut
        # a credential URL's closing `@` and leave a password prefix readable.
        shown = redact_via_context(detail)[:300]
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="denied",
            resources=f"repo={repo_root}",
            error=f"not a git repository: {code}: {shown}",
        )
        return web.json_response(
            {"error": message, "code": code, "detail": shown},
            status=400,
        )
    # Re-check the toplevel: resolving upward from an allowed subdirectory can
    # land on a repo root ABOVE every allowed root, which the match above never
    # saw. Without this, granting a nested directory would let git operate on an
    # ancestor the caller was never granted.
    if _match_allowed_root(root, roots) is None:
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="denied",
            resources=f"root={root}",
            error="git toplevel outside slot project directories",
        )
        return web.json_response(
            {"error": "The repository root is outside this session's project directory."},
            status=403,
        )
    if await asyncio.to_thread(is_sensitive_canonical_path, root):
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="denied",
            resources=f"root={root}",
            error="sensitive path",
        )
        return web.json_response({"error": "Access denied"}, status=403)

    head = {"at_head": True} if at_head else {}
    try:
        async with _repo_lock(root):
            payload, status = await asyncio.to_thread(_create_worktree_sync, root, branch, **head)
    except subprocess.TimeoutExpired:
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="error",
            resources=f"root={root} branch={branch}",
            error="git timeout",
        )
        return web.json_response({"error": "git timed out"}, status=504)
    except SandboxUnavailable as exc:
        logger.warning("worktree_create: sandbox unavailable: %s", exc)
        sel().log_api_access(
            caller=caller,
            operation="worktree_create",
            outcome="denied",
            resources=f"root={root} branch={branch}",
            error="sandbox backend unavailable",
        )
        return web.json_response({"error": _SANDBOX_REFUSAL}, status=503)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("worktree_create failed: %s", exc)
        return web.json_response({"error": "worktree creation failed"}, status=500)

    if status == 200 and payload.get("reused") is True:
        # A clean tree is still in use when a session is already scoped to it or
        # to a directory inside it: that session opened and may be working there
        # without having changed anything yet. `roots` holds every slot's
        # realpath'd project, and the reused path derives from the realpath'd
        # toplevel, so the two compare as plain normalized strings.
        reused = _norm_path(str(payload.get("path") or ""))
        if any(
            _norm_path(r) == reused or _norm_path(r).startswith(reused.rstrip(os.sep) + os.sep)
            for r in roots
        ):
            payload, status = _in_use_refusal(
                str(payload["path"]), branch, "a session is already open in it"
            )

    sel().log_api_access(
        caller=caller,
        operation="worktree_create",
        outcome="allowed" if status == 200 else "error",
        resources=f"root={root} branch={branch} path={payload.get('path', '')}",
        error="" if status == 200 else str(payload.get("error", "")),
    )
    if status == 200:
        logger.info("Created worktree %s (branch %s) from %s", payload.get("path"), branch, root)
    return web.json_response(payload, status=status)
