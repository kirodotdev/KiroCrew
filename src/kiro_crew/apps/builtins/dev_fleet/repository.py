"""Authoritative repository, worktree, and dirty-state access for Dev Fleet."""

from __future__ import annotations

import asyncio
import errno
import functools
import locale
import logging
import os
import re
import stat
import subprocess
from pathlib import Path, PurePosixPath

from kiro_crew.apps.builtins.dev_fleet import runtime, scratch_worktrees
from kiro_crew.apps.builtins.dev_fleet._host import read_json_or, running_package_dir
from kiro_crew.apps.builtins.dev_fleet.thread_pool import blocking_executor

logger = logging.getLogger(__name__)


def _resolve_primary_checkout(path: str) -> str:
    """Given any checkout (primary or linked worktree), return the primary
    checkout path. A linked worktree's --git-common-dir points at the
    primary's .git directory."""
    git = runtime._trusted_bin("git")
    if git is None:
        return path
    env = {k: v for k, v in os.environ.items() if runtime._is_safe_env_key(k)}
    env["PATH"] = runtime._TRUSTED_PATH
    try:
        out = subprocess.run(
            [git, "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            # Explicitly preserve the decoder text=True selected before this
            # call moved out of the facade; the refactor must not reinterpret
            # checkout paths under a different host locale.
            encoding=locale.getpreferredencoding(False),
            timeout=5,
            env=env,
        )
        common = out.stdout.strip()
        if out.returncode == 0 and Path(common).name == ".git":
            return str(Path(common).parent)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return path


class RepoUnavailable(RuntimeError):
    """No usable main checkout. Base of the two ways that happens.

    Sites that deliberately degrade rather than fail catch THIS, so a new reason
    for "there is no fleet to act on" cannot slip past a handler that enumerated
    only the reasons that existed when it was written.
    """


class RepoNotConfigured(RepoUnavailable):
    """No Kiro Crew checkout could be found, so there is no fleet to manage.

    Distinct from a discovery FAILURE, where a checkout was named and git could
    not read it: nothing is broken here, the app simply has no checkout to point
    at. Callers render a setup state asking where the checkout is, rather than an
    error blaming a path.
    """


class RepoUnreadable(RepoUnavailable):
    """A checkout was named but is not one this app can manage, OR a config file
    that would name one could not be read or parsed.

    Three shapes reach here: git cannot enumerate a named checkout's worktrees;
    the path is a readable directory that does not carry the Kiro Crew markers; or
    a present ``config.json`` / ``config.local.json`` could not be read or parsed,
    so no path could be resolved at all. All carry the same consequence as
    RepoNotConfigured for every route except ``/fleet``: the fleet is unknown, so
    no action that needs a worktree can run. Typed separately from
    RepoNotConfigured so the two states can be told apart — this one names what the
    user can fix (the path, or the config file), that one asks where the checkout
    is. The config-parse case is distinguished because the empty ``MAIN_REPO`` it
    leaves would otherwise be read as a genuinely absent checkout and sent to the
    setup card.
    """


#: Set at startup when the resolved checkout does not carry the Kiro Crew markers,
#: to the message ``_repo()`` raises. Tiers 1-2 (env var, config) are taken
#: verbatim, so a configured path can be a readable directory that is not this
#: project; the message is composed on the executor at startup because it embeds
#: the config-derived source hint.
_REPO_INVALID_MSG: str | None = None

#: Set when a config file that IS present could not be read or parsed, to the
#: message ``_repo()`` raises. Distinct from ``_REPO_INVALID_MSG`` (a resolved but
#: unmanageable *checkout* path): the config-parse refusal leaves ``MAIN_REPO``
#: empty, so this must be checked BEFORE the ``MAIN_REPO`` truthiness gate or the
#: operator is told "no checkout found" and sent to look for a checkout that was
#: never the problem — the real cause is a config file they can fix.
_REPO_CFG_UNREADABLE_MSG: str | None = None


def _repo() -> str:
    """The resolved main checkout path, guaranteed usable.

    The single gate between ``MAIN_REPO`` and every git argv or path built from
    it. ``git -C ""`` does not fail — it silently runs against this process's
    working directory — and ``Path("")`` is ``Path(".")``, so an unresolved
    checkout reaching a consumer would operate on an arbitrary directory and
    return plausible results. A configured path that is a readable but unrelated
    git repository is the same hazard wearing a valid-looking path: git answers
    happily, so nothing downstream can tell. Raising here makes both states fail
    loud at every call site — including the ones that never touch a route, like
    the background refresher and sync — instead of each site carrying (or
    forgetting) its own guard. Sites that deliberately degrade catch
    ``RepoUnavailable`` and say what the degraded answer is.
    """
    if _REPO_CFG_UNREADABLE_MSG:
        raise RepoUnreadable(_REPO_CFG_UNREADABLE_MSG)
    if not MAIN_REPO:
        raise RepoNotConfigured("no Kiro Crew checkout found to manage")
    if _REPO_INVALID_MSG:
        raise RepoUnreadable(_REPO_INVALID_MSG)
    return MAIN_REPO


@functools.cache
def _package_dir_name() -> str:
    """The folder a Kiro Crew checkout keeps its package in, under ``src/``.

    The running package's own folder name (``running_package_dir().name``): every
    checkout this app manages is a checkout of the Kiro Crew it runs under, so its
    layout is the running one's. Kept for the process, as the loaded package does
    not move.
    """
    return running_package_dir().name


def _checkout_static_dist(root: str | os.PathLike[str]) -> Path:
    """Where the checkout at *root* stages the dashboard bundle it serves."""
    return Path(root) / "src" / _package_dir_name() / "static" / "dist"


def _own_source_checkout() -> str | None:
    """The source checkout whose code this process is EXECUTING, or None.

    Derived from the location of the loaded package, so it needs no configuration
    and cannot go stale. None for a packaged or site-packages install, which is
    not a checkout at all.
    """
    package = running_package_dir()
    for parent in (package, *package.parents):
        if parent.name == "src" and (parent / _package_dir_name()).is_dir():
            return str(parent.parent)
    return None


def _is_kirocrew_checkout(path: str) -> bool:
    """Whether *path* is a Kiro Crew source checkout. Blocking — stats only.

    Fail-closed: every marker must be present. ``.git`` alone is not enough
    because adopting an unrelated repository would list ITS worktrees and run
    Pull+Build, rebase and worktree-removal git commands inside it. ``.git`` is
    tested as a path rather than a directory since a linked worktree's is a file.
    """
    if not path:
        return False
    try:
        p = Path(path)
        return (
            (p / ".git").exists()
            and (p / "src" / _package_dir_name()).is_dir()
            and (p / "pyproject.toml").is_file()
        )
    except (OSError, RuntimeError, ValueError):
        return False


# Conventional clone locations, probed in this order and ONLY as a last resort.
# A candidate is adopted solely when it passes _is_kirocrew_checkout, so an
# absent or unrelated directory is skipped rather than assumed; no candidate is
# ever named in a user-facing message, because a path the user did not choose is
# noise to them. Names are matched case-insensitively against what is on disk,
# so only the canonical spelling is listed here.
_CHECKOUT_DIR_NAMES = frozenset({"kirocrew", "kiro-crew"})
_CHECKOUT_PARENT_DIRS = (
    "",
    "repos",
    "src",
    "projects",
    "dev",
    "git",
    "code",
    "workplace",
)


def _matching_child_dirs(base: Path, wanted: frozenset[str] | set[str]) -> list[Path]:
    """Child directories of *base* whose name is in *wanted*, compared
    case-insensitively and returned as the filesystem spells them. Sorted so a
    directory holding two case-variants resolves deterministically.
    """
    try:
        return sorted(
            child for child in base.iterdir() if child.name.lower() in wanted and child.is_dir()
        )
    except (OSError, ValueError):
        return []


def _candidate_checkouts() -> list[str]:
    """Conventional clone locations under the user's home, in probe order.

    EVERY path segment comes from a directory listing rather than from joining
    the guessed spellings. On a case-insensitive filesystem a blind join succeeds
    against a differently-cased directory and yields a path that does not match
    the ones git reports for the same tree; matching on disk also finds a clone
    whose case is not in the name list, on any OS.
    """
    try:
        home = Path.home()
    except (OSError, RuntimeError):
        return []
    # One listing of home resolves every named parent to its real spelling.
    parents: dict[str, list[Path]] = {}
    for child in _matching_child_dirs(home, {p for p in _CHECKOUT_PARENT_DIRS if p}):
        parents.setdefault(child.name.lower(), []).append(child)
    found: list[str] = []
    for parent in _CHECKOUT_PARENT_DIRS:
        for base in ([home] if not parent else parents.get(parent, [])):
            found.extend(str(p) for p in _matching_child_dirs(base, _CHECKOUT_DIR_NAMES))
    return found


def _configured_main_repo() -> str:
    """The operator's explicit choice of main checkout, or ``""``.

    Env wins over config so a one-off override needs no file edit. Both are
    returned VERBATIM, with no marker test: the user named this path, so a typo
    must surface as an error against THAT path instead of being silently replaced
    by a discovered one.
    """
    explicit = os.environ.get("KIROCREW_DEVFLEET_REPO", "").strip()
    if explicit:
        return explicit
    configured = _load_dev_fleet_cfg().get("repo_path")
    return configured.strip() if isinstance(configured, str) else ""


def _configured_main_repo_checked(failed: list[str] | None = None) -> tuple[str, bool]:
    """``_configured_main_repo``'s answer, and whether the config read was whole.

    An env-set path is read off this process's own environment, which no other
    writer can be observed half-way through, so that route always reports a whole
    read. For the config route the flag is ``_load_dev_fleet_cfg_checked``'s own,
    because an unreadable ``config.json`` and one naming no path both resolve to
    ``""`` here -- the verbatim contract above cannot express "the file did not
    parse", and a caller comparing this value against a previous one must not read
    that as the operator having cleared the path.

    ``failed``, when supplied, is forwarded to ``_load_dev_fleet_cfg_checked`` and
    receives the names of the config files that could not be read or parsed on the
    config route (an env-set path reads no file, so it stays empty).
    """
    explicit = os.environ.get("KIROCREW_DEVFLEET_REPO", "").strip()
    if explicit:
        return explicit, True
    section, whole = _load_dev_fleet_cfg_checked(failed)
    configured = section.get("repo_path")
    return (configured.strip() if isinstance(configured, str) else ""), whole


def _cfg_unreadable_message(failed: list[str]) -> str:
    """A neutral sentence naming the config file(s) that could not be read or parsed.

    Pure — no file reads; it only formats names ``_load_dev_fleet_cfg_checked``
    already collected on its single read. "Could not be read or parsed" is
    deliberately neutral: the loader folds a missing stat, an access fault and a
    malformed body into one partial-read signal, so the message must not claim to
    know which of those it was. ``failed`` is empty only on a race where the file
    was fixed between the read and here, which still has to say something true.
    """
    if not failed:
        return "a Dev Fleet config file could not be read or parsed"
    joined = ", ".join(failed)
    verb = "is" if len(failed) == 1 else "are"
    return f"{joined} {verb} present but could not be read or parsed"


def _repo_source_hint() -> str:
    """Where the current MAIN_REPO came from, phrased as the remedy to apply.

    Blocking (reads the config files) — executor ONLY. Being on an error path is
    not a licence to read files on the event loop: a network-backed home stalls
    every other request while this one composes its banner.
    """
    if os.environ.get("KIROCREW_DEVFLEET_REPO", "").strip():
        return "It is set by the KIROCREW_DEVFLEET_REPO environment variable."
    configured = _load_dev_fleet_cfg().get("repo_path")
    if isinstance(configured, str) and configured.strip():
        return "It is set by dev_fleet.repo_path in config.json."
    return (
        "Point Dev Fleet at your Kiro Crew checkout with the "
        "KIROCREW_DEVFLEET_REPO environment variable, or with "
        "dev_fleet.repo_path in config.json."
    )


def _discover_main_repo(configured: str | None = None) -> str:
    """Resolve the main checkout, or ``""`` when there is none to find.

    Blocking (config read + stats) — executor only; ``dev_fleet_startup`` calls
    it there. Order: the operator's explicit choice, the active project
    directory, the checkout this gateway runs from, then conventional clone
    locations. Every INFERRED candidate must pass the marker test, so the fleet
    can only ever be pointed at a real Kiro Crew checkout.

    ``""`` means "no checkout found" and is deliberately not a path: inventing
    one made the out-of-the-box dashboard report a checkout as missing that the
    user had never asked for, hiding the real question of where theirs lives.

    ``configured`` lets a caller that has already read tier 2 hand its snapshot in
    rather than paying a second read. That is not only cheaper, it closes a window:
    two reads of one file can disagree, and a caller that acted on the first while
    this function acted on the second could latch an INFERRED checkout on the
    strength of a configured path the first read had seen. Passing ``None`` reads it
    here, which is what a caller holding no snapshot wants.
    """
    if configured is None:
        configured = _configured_main_repo()
    if configured:
        return configured
    for candidate in (
        os.environ.get("KIROCREW_PROJECT_DIR", ""),
        _own_source_checkout() or "",
        *_candidate_checkouts(),
    ):
        if _is_kirocrew_checkout(candidate):
            return candidate
    return ""


def _default_main_repo() -> str:
    """The import-time main checkout hint.

    Env and stat-only tiers of ``_discover_main_repo`` (NO subprocess and no file
    reads — this module is imported from the async route-registration path, where
    both would block the event loop). ``dev_fleet_startup`` then re-resolves via
    the full discovery chain and normalizes the result to the PRIMARY checkout,
    both on the app's thread pool.
    """
    explicit = os.environ.get("KIROCREW_DEVFLEET_REPO", "").strip()
    if explicit:
        return explicit
    for candidate in (os.environ.get("KIROCREW_PROJECT_DIR", ""), _own_source_checkout() or ""):
        if _is_kirocrew_checkout(candidate):
            return candidate
    return ""


# --- configuration ---
def _default_main_repo_state() -> tuple[str, bool]:
    """Import-time checkout hint and whether an inferred tier supplied it."""
    repo = _default_main_repo()
    explicit = os.environ.get("KIROCREW_DEVFLEET_REPO", "").strip()
    return repo, bool(repo and not explicit)


# Startup replaces this stat-only hint after the complete discovery chain runs.
MAIN_REPO, MAIN_REPO_INFERRED = _default_main_repo_state()

#: The resolved checkout's OWN default branch, resolved by
#: ``_resolve_base_branch`` on the discovery attempt that resolves. ``main`` is the
#: import-time value and the fallback: a repository that publishes no default branch
#: and carries none of ``_LOCAL_BASE_CANDIDATES`` keeps it, which is the same answer
#: every consumer read before any repository was known.
BASE_BRANCH = "main"

#: Whether the current :data:`BASE_BRANCH` was STATED by the repository rather than
#: guessed from it. True for exactly ONE tier -- a remote's published ``HEAD`` -- because
#: that is the only source that answers the question asked. False for the import-time
#: default, for a conventional name merely EXISTING locally, and for the last-resort
#: tier that publishes whatever branch happens to be checked out: a repository renamed
#: to ``trunk`` ordinarily keeps a stale ``main``, so its existence states nothing.
#:
#: Read by MUTATIONS, which is the whole reason it exists. A wrong base is nearly
#: free on a read -- the primary row carries a label, a behind-count goes unmeasured
#: -- and unrecoverable on a rebase, which rewrites a worktree's commits onto
#: ``{remote}/{BASE_BRANCH}`` and returns ``ok`` with no rollback path once the replay
#: is clean. The last-resort tier's own trigger is ordinary: a checkout sitting on a
#: feature branch is the normal state of a dev box, so on a repository publishing no
#: remote HEAD and carrying neither candidate a ``/rebase`` would rebase onto
#: ``origin/<that feature branch>`` -- and the branch it rewrites need not be the one
#: checked out there.
_BASE_BRANCH_POSITIVE = False

#: Local branch names tried, in order, when no remote states a default. Both
#: conventional names are needed: an older repository still carries the legacy name
#: as its only default.
_LOCAL_BASE_CANDIDATES = ("main", "master")  # wokeignore:rule=master

# --- full discovery: once per process, or once per attempt while unresolved ---
_DISCOVERY_DONE = False
_DISCOVERY_LOCK: asyncio.Lock | None = None
# The configured string the latching attempt read. `_invalid_resolution_is_stale`
# compares against THIS rather than against `MAIN_REPO`, because `MAIN_REPO` is
# `_resolve_primary_checkout` OF it and that rewrites a linked worktree to its
# primary -- so an operator whose path needs rewriting would differ on every poll
# and pay a re-resolution for a config nobody touched.
_LATCHED_CONFIGURED = ""


def _invalid_resolution_is_stale() -> bool:
    """True when a latched INVALID path differs from the operator's current config.

    A found-but-invalid path is truthy, so it latches like any other resolution and
    ``_repo()`` raises ``RepoUnreadable`` against it. The config tier re-reads
    ``config.json`` on every call, so an operator who corrects a typo changes the
    answer this process resolves to, and holding the old verdict freezes a state the
    operator can still change -- the one shape this chain exists to remove. Reopening
    on a changed string alone keeps the resolved-and-valid case at its single guard
    and costs no git and no stats.

    Blocking (reads the config files) -- executor ONLY, matching every other reader
    of ``config.json`` here. An env-set path cannot change inside one process, so
    this answers False for it and no retry fires.

    A read that did not parse answers False as well. An unreadable ``config.json``
    yields the same ``""`` as one naming no path, so treating that as a change would
    reopen the latch on evidence nobody read: the reopened discovery would find no
    configured path, fall through to the INFERRED tiers, and latch a checkout the
    operator never named while their own setting sat in a file this process merely
    failed to read. Only a whole read can say the operator's answer changed.
    """
    if not (_DISCOVERY_DONE and _REPO_INVALID_MSG and MAIN_REPO):
        return False
    configured, whole = _configured_main_repo_checked()
    if not whole:
        return False
    return configured != _LATCHED_CONFIGURED


async def ensure_main_repo_discovered() -> None:
    """Resolve the main checkout, and keep trying while there is none to find.

    The backend runs it from ``server.dev_fleet_startup``; the GATEWAY runs it lazily
    from its in-gateway routes (``gateway_routes._ensure_repo``), because they check
    a path against the discovered worktree set and the gateway never ran the
    backend's startup hook; and ``/api/fleet`` runs it per poll
    while nothing is resolved, so a user who answers the setup card stops seeing that
    card without restarting the gateway. Single-flight, so several concurrent first
    requests run discovery once between them rather than racing the globals below.

    Latched only once a checkout RESOLVED. An unresolved process has no answer worth
    keeping — there is no fleet to serve, and the answer changes the moment the
    operator writes ``dev_fleet.repo_path`` — so trying again is the point. Only that
    half self-heals: ``_load_dev_fleet_cfg`` re-reads ``config.json`` on every call,
    whereas ``KIROCREW_DEVFLEET_REPO`` is read off THIS process's environment, which
    no outside shell can change, so setting the variable still requires a restart and
    always will. A resolved path that FAILS the marker test latches
    too, and renders its own banner naming the path and the remedy rather than asking
    for a restart. That latch is reopened by ``_invalid_resolution_is_stale`` once the
    configured string changes: the config tier is re-read per call, so an operator who
    corrects a typo would otherwise meet exactly the frozen banner this chain removes
    for the not-found case. An env-set path cannot change inside one process, so the
    reopening never fires for it.

    Every global written here is a function of THIS attempt alone, including
    ``_REPO_INVALID_MSG``, which an unresolved attempt clears instead of inheriting.
    That is what makes a second attempt safe to run at all: the shape to avoid is a
    later attempt assigning ``MAIN_REPO`` while an earlier attempt's validation
    verdict survives beside it, because then ``_repo()`` hands out a path whose
    markers were never checked — and ``worktree remove``, ``update-ref -d``,
    ``pull --ff-only`` and ``pip install -e`` run inside whatever that is.

    Discovery runs on a local so the global is written exactly once per attempt —
    this keeps the function out of the ``MAIN_REPO`` AST ratchet's allowlist: nothing
    here reads the bare global, so a git call added to discovery (where it is most
    often still unresolved) cannot consume it unnoticed.
    """
    global _DISCOVERY_DONE, _DISCOVERY_LOCK, MAIN_REPO, MAIN_REPO_INFERRED, _REPO_INVALID_MSG
    global _LATCHED_CONFIGURED, _REPO_CFG_UNREADABLE_MSG
    # A latched VALID resolution is final and returns here with no await at all, so an
    # install that has a fleet to serve pays nothing for the per-poll retry. Only the
    # latched-INVALID state falls through, and it settles under the lock so concurrent
    # polls share one config read rather than each taking their own.
    if _DISCOVERY_DONE and not (_REPO_INVALID_MSG and MAIN_REPO):
        return
    if _DISCOVERY_LOCK is None:
        _DISCOVERY_LOCK = asyncio.Lock()
    async with _DISCOVERY_LOCK:
        loop = asyncio.get_running_loop()
        if _DISCOVERY_DONE:
            if not (_REPO_INVALID_MSG and MAIN_REPO):
                return
            if not await loop.run_in_executor(blocking_executor(), _invalid_resolution_is_stale):
                return
        # ONE checked read, handed to discovery below rather than read again there.
        # Two reads of one file can disagree, and the pair is what a torn write is
        # visible through: the staleness test above could see a whole, corrected path
        # and reopen, while a second read returned "" and sent discovery to the
        # INFERRED tiers. That latch is VALID, so it is final -- nothing re-resolves
        # it and only a restart clears it, with `Pull + Build` meanwhile mutating a
        # checkout the operator never named. A partial read therefore publishes
        # nothing: the attempt returns, and the next poll retries against a settled
        # file.
        failed_cfg_files: list[str] = []
        configured, configured_whole = await loop.run_in_executor(
            blocking_executor(), _configured_main_repo_checked, failed_cfg_files
        )
        if not configured_whole:
            # Publish the UNRESOLVED state rather than leaving the import-time hint
            # standing. `_repo()` gates on `_REPO_CFG_UNREADABLE_MSG` first, then on
            # `MAIN_REPO`, and never consults `_DISCOVERY_DONE`, so returning with the
            # import-time hint in place lets every consumer operate on a checkout this
            # attempt could not confirm: the provisional value `_default_main_repo_state`
            # picks before any config is read, which `dev_fleet_startup` exists to
            # replace and normalize. An attempt that cannot read tier 2 has no basis for
            # endorsing it, and the alternative is `Pull + Build` running inside a
            # checkout the operator may not have chosen. Cleared, `_repo()` raises
            # `RepoUnreadable` naming the config file that would not parse (recovered
            # from this same read, not a second pass) — the page shows the Discovery
            # Error banner pointing at a file the operator can fix, rather than the
            # setup card blaming a missing checkout — and the next poll retries against
            # a settled file. `_DISCOVERY_DONE` is part of that clearing. The reopen
            # path arrives here holding it True, and the gate above returns early once
            # the pair is empty, so leaving it set strands the very poll this branch
            # promises and freezes the page until a restart -- the failure this whole
            # attempt exists to end.
            _REPO_CFG_UNREADABLE_MSG = _cfg_unreadable_message(failed_cfg_files)
            MAIN_REPO = ""
            MAIN_REPO_INFERRED = False
            _REPO_INVALID_MSG = None
            _DISCOVERY_DONE = False
            return
        discovered = await loop.run_in_executor(
            blocking_executor(), _discover_main_repo, configured
        )
        invalid_msg: str | None = None
        if discovered:
            discovered = await loop.run_in_executor(
                blocking_executor(), _resolve_primary_checkout, discovered
            )
            # Tiers 1-2 are taken verbatim so a typo surfaces against the path the
            # user named — but "not replaced by a discovered checkout" and "not
            # validated" are separable, and only the first is wanted. An unvalidated
            # configured path that happens to be SOME readable git repository would
            # have its worktrees listed and `worktree remove`, `update-ref -d`,
            # `pull --ff-only` and `pip install -e` run inside it. Validated once here
            # rather than per call, so no request or refresher cycle pays the stats;
            # the message is composed here too because it embeds the config-derived
            # source hint, which reads files.
            valid, hint = await loop.run_in_executor(
                blocking_executor(),
                lambda: (_is_kirocrew_checkout(discovered), _repo_source_hint()),
            )
            invalid_msg = (
                None
                if valid
                else (
                    f"not a Kiro Crew checkout: {discovered} exists but does not carry the "
                    f"markers (.git, src/{_package_dir_name()}/, pyproject.toml). {hint}"
                )
            )
        MAIN_REPO = discovered
        MAIN_REPO_INFERRED = bool(discovered and not configured)
        # Assigned on BOTH branches. An attempt that found nothing must not inherit
        # an earlier attempt's invalid-path message, or `_repo()` would raise
        # RepoUnreadable against a path this process does not hold.
        _REPO_INVALID_MSG = invalid_msg
        # A whole read reaching here means no config file failed to parse this
        # attempt, so clear any parse message a prior partial read left standing;
        # otherwise it would mask a now-resolved checkout and keep the banner up.
        _REPO_CFG_UNREADABLE_MSG = None
        # Written with the rest of this attempt's state, so the staleness test compares
        # against the string THIS attempt read. `MAIN_REPO` is the resolved form of it
        # and is the wrong side of that comparison.
        _LATCHED_CONFIGURED = configured
        if runtime._GIT_TRUSTED_HELPERS is None:
            # Two `git config` subprocesses, and repo-INDEPENDENT (--system and
            # --global scope only, never repo-local), so this is a once-per-process
            # warm rather than something a re-resolution attempt repeats. `None` is
            # the not-yet-loaded sentinel; the loader always assigns a dict, so an
            # operator with no helpers configured still latches at `{}`.
            await _load_trusted_credential_helpers()
        # Resolved BEFORE the remote: remote resolution reads `branch.<base>.remote`
        # and so needs the base branch name, while the base branch resolver needs no
        # remote -- so the dependency runs one way only.
        await _resolve_base_branch()
        # Both decline to cache when `_repo()` raises and cost no subprocess in that
        # case, so an unresolved attempt leaves them to the attempt that resolves.
        await _load_fallback_repos()
        await _upstream_remote()
        # The local, not the global: see the ratchet note in the docstring.
        _DISCOVERY_DONE = bool(discovered)


# --- base branch resolution (replaces hardcoded 'main') ---

# A branch name plausible enough to put in an argv. Anchored whole, so a name
# carrying a space or a shell metacharacter is refused rather than quoted, and a
# leading ``-`` cannot arrive where git would read it as an option. ``..`` is
# excluded outright: it is the range separator every consumer here interpolates
# around, so a branch containing it changes what `A..B` means.
_BASE_BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")


def _plausible_branch_name(name: str) -> bool:
    """Whether *name* is safe to interpolate into a git argv as a branch."""
    return bool(name) and ".." not in name and bool(_BASE_BRANCH_RE.fullmatch(name))


def _plausible_remote_name(name: str) -> bool:
    """Whether *name* is safe to interpolate into a git argv as a remote.

    Every remote name reaches an argv unseparated -- ``git ls-remote --symref
    {remote} HEAD``, ``git fetch {remote} {base}``, ``git rebase {remote}/{base}`` --
    with no ``--`` terminator, and ``git remote`` prints a ``[remote "…"]`` section
    name from the agent-writable ``.git/config`` VERBATIM. A name like
    ``--upload-pack=/path/to/program`` would be parsed as an option and make the
    privileged backend exec a program the repository named, which is the same
    config-borne exec class ``_GIT_ENV_NEUTRALIZERS`` pins for ``core.sshCommand`` and
    friends but cannot reach through a section name. So EVERY remote -- the configured
    candidate AND the ``origin``/sole-remote fallback -- passes this one gate before it
    can reach a git argv: a leading ``-`` is refused, and only a plausible remote NAME
    is accepted.
    """
    return (
        bool(name)
        and not name.startswith("-")
        and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name))
    )


async def _resolve_base_branch() -> None:
    """Resolve ``BASE_BRANCH`` to the resolved checkout's own default branch.

    Read in the order the answer is trustworthy, and from ONE remote only. A
    remote's published ``HEAD`` is the repository's own statement of which branch is
    its default, but ``git remote`` lists names alphabetically, so consulting them in
    listing order lets an archive or fork remote outvote ``origin``.
    ``_upstream_remote`` resolves independently and falls back to ``origin``, so the
    pair could then disagree and ``/rebase`` would rewrite a branch onto a base the
    upstream never published. ``origin`` is therefore the only remote consulted, or
    the sole remote of a checkout that has exactly one under another name.

    The local candidates are the fallback, and they need no remote at all -- which
    matters, because remote resolution reads ``branch.<base>.remote`` and therefore
    cannot run before the base branch is known. A base taken from a local branch
    composes with that read: ``_upstream_remote`` resolves the remote THAT branch
    tracks.

    A resolution that finds nothing at all leaves the value alone, so a process with
    no readable checkout keeps ``main`` and every consumer reads the name it always
    did. A readable checkout always answers something, because its own HEAD is the
    final tier: a name that matches no ref is worse than a name that is merely not
    the base, since ``{remote}/{base}`` is queried against it.

    Each tier also records whether its answer is the repository's STATEMENT of its
    default branch or this function's guess, in :data:`_BASE_BRANCH_POSITIVE`. Only
    tier 1 states it; both fallbacks guess, and mutations refuse on a guess through
    :func:`base_branch_mutation_refusal`. Reads are served either way -- being wrong
    about the label costs a row's caption, being wrong about the rebase base costs
    another worktree's commits.
    """
    global BASE_BRANCH, _BASE_BRANCH_POSITIVE, _UPSTREAM_REMOTE
    # The remote is derived from ``branch.<BASE_BRANCH>.remote`` and cached, so it is
    # only valid for the base it was resolved against. This function re-resolves the
    # base, so a base that moves from a guess to a stated default (the remote begins
    # advertising a default) must NOT keep the remote derived from the old base's
    # config: that would rebase the worktree onto ``<stale-remote>/<new-base>`` with no
    # undo. Cleared here so the next ``_upstream_remote`` re-derives against the base
    # this call settles on.
    _UPSTREAM_REMOTE = None
    # The snapshot is the single source of truth; the globals are assigned FROM it, and
    # a ``None`` base means nothing resolved -- keep the prior ``BASE_BRANCH`` (a process
    # with no readable checkout keeps ``main``, and every consumer reads the name it
    # always did). ``_BASE_BRANCH_POSITIVE`` is taken from the snapshot unconditionally,
    # so a ``True`` latched by an earlier call cannot survive a later call that resolves
    # nothing -- it is earned fresh each call, never inherited.
    base, positive, remote = await _resolve_base_snapshot()
    if base is not None:
        BASE_BRANCH = base
    _BASE_BRANCH_POSITIVE = positive
    # Seed the cached upstream remote with the one the snapshot actually resolved
    # against. Without this the caption/sync path (``_upstream_remote``) would re-derive
    # and fall back to ``origin`` -- wrong when the checkout's sole remote is named
    # something else, leaving later reads and sync targeting a ``origin`` that does not
    # exist. Only seeded when the base resolved (a real remote was consulted); a
    # no-resolution call leaves it ``None`` so ``_upstream_remote`` re-derives.
    if base is not None:
        _UPSTREAM_REMOTE = remote


async def _resolve_base_snapshot() -> tuple[str | None, bool, str]:
    """Resolve the base branch as a LOCAL ``(base, positive, remote)`` -- mutates no globals.

    This is the whole resolution logic; :func:`_resolve_base_branch` is a thin wrapper
    that assigns the module globals from it. The rebase path calls THIS directly and
    keeps the answer in a local, so it never writes ``BASE_BRANCH`` -- a shared global
    that ``_sync_start_locked`` reads across its own awaits. A rebase re-resolving into
    the global while a sync held its HEAD/base equality check would let the sync then
    fetch and merge a base it never validated; resolving locally removes that shared
    mutable state rather than guarding it with a second lock across two subsystems.

    ``base`` is ``None`` when nothing resolves (no readable checkout), so the caller
    keeps whatever it had. ``positive`` is whether the answer is the repository's own
    LIVE statement of its default (tier 1) or a guess (tiers 2-3); mutations refuse on
    a guess through :func:`base_branch_mutation_refusal`.

    ``remote`` is the SAME remote the answer was resolved against, returned as one
    inseparable part of the snapshot: the positive verdict is earned from a specific
    remote's advertised HEAD, so the rebase must fetch and replay from THAT remote --
    not re-derive one that can diverge. It is resolved in two passes because
    ``branch.<base>.remote`` -- what the rebase actually needs -- cannot be read before
    the base is known: the checked-out branch's tracking remote gives a PROVISIONAL
    base, then the base's OWN configured remote is read and, when it names a different
    remote, the base is re-verified against that remote's live HEAD (else the snapshot
    is NOT positive and the rebase refuses). So a fork whose checkout tracks ``origin``
    while its ``main`` tracks ``upstream`` does not silently rebase onto ``origin``'s
    base. Reading the base's own configured remote removes that guess rather than
    policing it.
    """
    try:
        repo = _repo()
    except RepoUnavailable:
        # No checkout to ask. Reaching git here would answer for whatever tree the
        # backend happens to sit in, which is the hazard the accessor exists for.
        return None, False, "origin"

    remotes = await _git(repo, "remote", timeout=5)
    names = remotes.split() if remotes else []
    # Prefer the remote the checkout is actually CONFIGURED to track, and fall back to
    # ``origin`` (or a sole remote under another name) only when none is configured.
    #
    # Guessing at the remote is the hazard, exactly as guessing at the base is: a fork
    # whose ``origin`` advertises ``main`` while the checkout's branch tracks
    # ``upstream`` is an ordinary dev-box state, and picking ``origin`` there would
    # verify AND rebase onto ``origin/main`` -- a base the configured upstream never
    # stated -- rewriting the worktree's commits with no undo and returning ``ok``.
    # Reading the configured remote removes the guess rather than policing it.
    #
    # ``branch.<base>.remote`` cannot be read before the base is known, but the
    # checked-out branch's tracking remote CAN: it is the operator's own statement of
    # which remote this checkout follows, knowable without resolving the base, and it
    # is the remote whose advertised HEAD should decide the base. Resolved first, so
    # the base is verified against the remote the checkout tracks.
    remote = ""
    checked_out_branch = await _git(repo, "symbolic-ref", "--short", "HEAD") or ""
    if _plausible_branch_name(checked_out_branch):
        configured = await _git(repo, "config", f"branch.{checked_out_branch}.remote", timeout=5)
        cand = (configured or "").strip()
        # Repo-writable config could smuggle an option-like value ("--exec=...") that a
        # later ``git rebase {remote}/{base}`` would parse as a flag. Accept only a
        # plausible remote NAME that git itself lists.
        if _plausible_remote_name(cand) and cand in names:
            remote = cand
    if not remote:
        # The ``origin``/sole-remote fallback passes the SAME gate as the configured
        # candidate: a sole remote configured under an option-like section name
        # (``[remote "--upload-pack=…"]``) is printed verbatim by ``git remote`` and
        # would otherwise flow unseparated into ``git ls-remote --symref {remote} HEAD``
        # and exec a repository-named program. ``origin`` is a fixed literal and always
        # passes; guarding it too costs nothing and keeps one rule for every remote.
        if "origin" in names:
            fallback = "origin"
        elif len(names) == 1:
            fallback = names[0]
        else:
            fallback = ""
        if _plausible_remote_name(fallback):
            remote = fallback
    if remote:
        # The remote's LIVE advertised HEAD, not the local ``refs/remotes/<remote>/HEAD``
        # tracking ref. That tracking ref is a value recorded once by ``clone`` or a
        # manual ``git remote set-head`` and NEVER refreshed by ``fetch``, so when the
        # remote's default moves while the old branch still exists it names a branch the
        # remote has stopped defaulting to -- and trusting it as positive would let
        # ``/rebase`` cleanly rewrite a worktree onto that former default with no undo.
        # ``ls-remote --symref`` asks the remote what its HEAD is RIGHT NOW; only that
        # earns the positive verdict. It is a network read, but both callers already do
        # network I/O on this path (startup warms alongside it, and rebase fetches
        # immediately after), and when it cannot answer -- offline, or a remote that
        # advertises no symref -- the tiers below take over as NOT positive, so a
        # rebase refuses rather than acting on an unconfirmed base.
        symref = await _git(repo, "ls-remote", "--symref", remote, "HEAD", timeout=15)
        head = ""
        for line in (symref or "").splitlines():
            # ``ref: refs/heads/<branch>\tHEAD`` -- the branch half may carry slashes,
            # so strip the fixed prefix rather than splitting on ``/``.
            stripped = line.strip()
            if stripped.startswith("ref:") and stripped.endswith("HEAD"):
                target = stripped[len("ref:") :].rsplit("\t", 1)[0].strip()
                if target.startswith("refs/heads/"):
                    head = target[len("refs/heads/") :]
                break
        if _plausible_branch_name(head):
            # The checkout's tracking remote resolved a base, but it is only a PROXY for
            # the remote the base itself tracks. The question the rebase asks is what the
            # BASE branch tracks (``branch.<base>.remote``) -- unreadable until the base
            # is known, which is why it is read HERE, second, once ``head`` names it.
            #
            # A fork layout makes the proxy diverge: the checked-out feature branch
            # tracks ``origin`` (the fork) while the base ``main`` tracks ``upstream``.
            # The first pass verified ``head`` against ``origin``'s advertised HEAD, but
            # ``/rebase`` would replay onto the base's own remote -- so a positive earned
            # against ``origin`` would rewrite the worktree onto history the configured
            # upstream never stated. Reading the base's OWN remote removes that guess
            # rather than policing it (the same move as reading a configured remote at
            # all, one level deeper: the base's config, not the checkout's).
            base_remote = ""
            base_configured = await _git(repo, "config", f"branch.{head}.remote", timeout=5)
            base_cand = (base_configured or "").strip()
            if _plausible_remote_name(base_cand) and base_cand in names:
                base_remote = base_cand
            if not base_remote or base_remote == remote:
                # The base tracks the same remote we already verified against (or names
                # none, so the checkout's remote is the only statement available) -- the
                # first pass's positive stands, paired with that remote.
                return head, True, remote
            # The base tracks a DIFFERENT remote than the checkout does. Re-verify the
            # base against ITS remote's live advertised HEAD: only a match earns the
            # positive, and the rebase then fetches and replays from that remote.
            base_symref = await _git(repo, "ls-remote", "--symref", base_remote, "HEAD", timeout=15)
            base_head = ""
            for line in (base_symref or "").splitlines():
                stripped = line.strip()
                if stripped.startswith("ref:") and stripped.endswith("HEAD"):
                    target = stripped[len("ref:") :].rsplit("\t", 1)[0].strip()
                    if target.startswith("refs/heads/"):
                        base_head = target[len("refs/heads/") :]
                    break
            if _plausible_branch_name(base_head):
                # The base's OWN remote states its default -- positive, paired with the
                # remote the rebase must actually fetch and replay from.
                return base_head, True, base_remote
            # The base tracks a divergent remote we could not confirm against (offline,
            # or it advertises no default). Trusting the proxy remote's answer would
            # rewrite the worktree onto the wrong history, so this is NOT positive: the
            # tiers below take over and the rebase refuses rather than act on the guess.
    for candidate in _LOCAL_BASE_CANDIDATES:
        if await _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{candidate}"):
            # A conventional default that EXISTS here -- the best LABEL available when
            # no remote states one, and still only a convention. NOT positive, because
            # the repository has not said this is its default: a branch named `main`
            # left behind by a rename to `trunk` is the ordinary residue of that
            # rename, and a hand-added remote (or an unreachable one) advertises no
            # default HEAD to confirm against, so both halves of "stale candidate, no
            # remote answer" are normal
            # dev-box states rather than an exotic pairing. Trusting it would let a
            # rebase rewrite a worktree onto `origin/main` while the real base is
            # `trunk`, and the fetch cannot catch that because `origin/main` is still
            # a fetchable ref.
            #
            # The remote is carried for shape only: this tier is NOT positive, so the
            # rebase refuses before it fetches -- the remote is never acted on here.
            return candidate, False, remote or "origin"
    # Last resort: the branch the checkout is actually on. A repository whose base is
    # named something else entirely -- `trunk`, `develop` -- publishes no remote HEAD
    # and carries neither candidate, and the alternative is keeping a name that names
    # no ref: the primary row is labelled with it and `{remote}/{base}` is queried
    # against it. It ranks BELOW the candidates because a checkout sitting on a
    # feature branch is the ordinary state of a dev box, and a present `main` is the
    # better answer there than whatever is checked out at this moment.
    #
    # Published as NOT positive for that same reason. It is the best label available
    # and a fine answer for a read, but it is a guess about which branch is the base,
    # and a rebase refuses rather than rewrite a worktree onto a guess.
    checked_out = await _git(repo, "symbolic-ref", "--short", "HEAD") or ""
    if _plausible_branch_name(checked_out):
        return checked_out, False, remote or "origin"
    # Nothing plausible resolved: keep whatever the caller already had, as a guess.
    return None, False, remote or "origin"


def base_branch_mutation_refusal(
    base: str | None = None, positive: bool | None = None
) -> str | None:
    """Why a MUTATION must not act on the base branch, or ``None`` when it may.

    The reason lives here, beside the flag, rather than at each mutation: a caller
    reads one value and reports it, so a mutation added later cannot get the gate
    subtly different, and there is one sentence to change.

    Called with no arguments it reads the module globals (the caption path). The
    rebase path passes its OWN locally-resolved ``base``/``positive`` snapshot so the
    verdict is about the base THAT operation will act on, never a value a concurrent
    rebase mutated in between -- the mutation gate and the argv it guards then read one
    consistent local answer.

    A refusal is a REFUSAL and not a fallback to ``main``. Guessing here is the whole
    hazard, and a same-named ref existing is not the escape it looks like: a ``main``
    left behind by a rename to ``trunk`` is still fetchable, so ``{remote}/main``
    resolves and the rebase rewrites the worktree onto a branch the repository stopped
    using. The fetch cannot catch that, which is why the gate is here and not there.

    Clears without a restart, because :func:`_rebase_locked` re-resolves the base
    branch immediately before reading this, and the resolver reads the remote's LIVE
    advertised HEAD (``ls-remote --symref``): a checkout whose remote publishes a
    default is served on its next attempt once that remote is reachable, with no
    manual step and no locally recorded ref to go stale.
    """
    if positive is None:
        positive = _BASE_BRANCH_POSITIVE
    if base is None:
        base = BASE_BRANCH
    if positive:
        return None
    return (
        f"refusing to rebase: the remote advertises no default branch for this checkout "
        f"(or could not be reached), so {base!r} is a guess -- a conventional name "
        f"that merely exists here, or whatever branch is checked out. Rebasing onto it "
        f"would rewrite this worktree's commits onto that guess, and the app names no undo "
        f"once the replay is clean. The next rebase re-resolves against the remote's live "
        f"HEAD and needs no restart once the remote publishes a default and is reachable."
    )


# --- upstream remote resolution (replaces hardcoded 'origin') ---
_UPSTREAM_REMOTE: str | None = None


async def _upstream_remote() -> str:
    """Resolve the configured remote for BASE_BRANCH, falling back to 'origin'.

    Uses `git config branch.<BASE_BRANCH>.remote` so renamed remotes (e.g.
    'kirocrew' instead of 'origin') are honoured automatically. Cached at
    startup via dev_fleet_startup().
    """
    global _UPSTREAM_REMOTE
    if _UPSTREAM_REMOTE is not None:
        return _UPSTREAM_REMOTE
    _UPSTREAM_REMOTE = await _resolve_remote_for(BASE_BRANCH)
    return _UPSTREAM_REMOTE


async def _resolve_remote_for(base: str) -> str:
    """The remote configured for ``base`` (``branch.<base>.remote``), else ``origin``.

    Pure: resolves from the given base and touches no module globals, so the rebase
    path can resolve the remote for its OWN locally-resolved base without reading or
    writing the shared ``_UPSTREAM_REMOTE`` cache that a concurrent operation relies
    on. :func:`_upstream_remote` is the cached wrapper for the caption/startup path.
    """
    try:
        repo = _repo()
    except RepoUnavailable:
        # A repo that never resolved must not reach git at all — it would
        # answer for whatever tree the backend happens to sit in. Remote
        # resolution degrades to git's conventional default instead of failing.
        return "origin"
    rc, out, _ = await runtime._run_cmd(
        ["git", "-C", repo, "config", f"branch.{base}.remote"],
        timeout=5,
    )
    cand = out.strip() if rc == 0 else ""
    # Repo-writable config could smuggle an option-like value ("--exec=...")
    # that later argv interpolation (`git rebase {remote}/main`) would parse
    # as a flag. Accept only a plausible remote NAME that git itself lists.
    if _plausible_remote_name(cand):
        rc2, remotes, _ = await runtime._run_cmd(["git", "-C", repo, "remote"], timeout=5)
        if rc2 == 0 and cand in remotes.split():
            return cand
    return "origin"


# Legacy-remote fallback: a renamed project keeps old remotes (e.g. origin ->
# the pre-rename repo) whose PRs cover older worktrees. A fallback repo's
# merged verdict is trusted ONLY when that remote's BASE_BRANCH is an ANCESTOR
# of the upstream BASE_BRANCH — i.e. everything merged there is contained in
# the current main, so "merged" still means "content is shipped".
_FALLBACK_REPOS: list[str] | None = None


def _same_path(a: str, b: str) -> bool:
    # "Cannot resolve" means "not the same path", never a crash: ValueError
    # covers unresolvable operands (an embedded NUL byte in caller-supplied
    # input), OSError covers ELOOP and friends, and RuntimeError covers the
    # symlink-loop signal Path.resolve() raises on some platform/version
    # combinations instead of ELOOP.
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, ValueError, RuntimeError):
        return False


# owner/repo capture, shared by identity normalization and the fallback scan.
_REPO_PATH_RE = re.compile(r"[:/]([^/]+/[^/]+?)(?:\.git)?$")


def _normalize_repo_identity(url: str) -> tuple[str, str] | None:
    """Return a ``(host, owner/repo)`` identity for a git remote URL, or None.

    Normalizes across the spellings git accepts for the same repository so two
    aliases of one repo compare equal:

    - ``https://github.com/owner/Repo.git`` and ``git@github.com:owner/repo``
      collapse to the same identity;
    - a trailing ``.git`` is stripped and the whole identity is lowercased;
    - the host is part of the identity, so ``owner/repo`` on two different
      forges stays distinct.

    Returns None when no ``owner/repo`` can be extracted.

    The query is cut before ``_REPO_PATH_RE``, which anchors on ``$``: a remote
    carrying ``?access_token=...`` would otherwise keep its ``.git`` unstripped and
    fold the token into the identity, so the same repository written with and
    without a query would compare as two.
    """
    url = runtime.remote_url_locator(url)
    m = _REPO_PATH_RE.search(url)
    if not m:
        return None
    owner_repo = m.group(1).lower()
    # Host: scp-style ``user@host:owner/repo`` or a URL with a scheme.
    host = ""
    scp = re.match(r"(?:[^@/]+@)?([^/:]+):", url)
    if scp and "://" not in url:
        host = scp.group(1).lower()
    else:
        scheme = re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*://(?:[^@/]+@)?([^/:]+)", url)
        if scheme:
            host = scheme.group(1).lower()
    return (host, owner_repo)


async def _load_fallback_repos() -> None:
    global _FALLBACK_REPOS
    try:
        repo = _repo()
    except RepoUnavailable:
        # No checkout, no remotes to enumerate; the fallback list stays empty.
        return
    repos: list[str] = []
    seen: set[tuple[str, str]] = set()
    upstream = await _upstream_remote()
    # Resolve upstream's own repo identity so a remote carrying upstream's own
    # repo NAME is not mistaken for a pre-rename repo — whether it is an alias
    # of upstream (e.g. an ``origin`` left in place after the tracking remote
    # was renamed) or a fork of it under another owner. ``merge-base
    # --is-ancestor`` is trivially true for identical refs and stays true for a
    # fork until it diverges, so either would enter the fallback list under
    # upstream's own name, and the derived ``<reponame>-wt-`` prefix then flags
    # every worktree as legacy.
    upstream_identity: tuple[str, str] | None = None
    rc_up, up_url, _ = await runtime._run_cmd(
        ["git", "-C", repo, "remote", "get-url", upstream],
        timeout=5,
    )
    if rc_up == 0:
        upstream_identity = _normalize_repo_identity(up_url)
    rc, out, _err = await runtime._run_cmd(["git", "-C", repo, "remote"], timeout=5)
    if rc == 0:
        for remote in out.split():
            if remote == upstream:
                continue
            rc2, _, _ = await runtime._run_cmd(
                [
                    "git",
                    "-C",
                    repo,
                    "merge-base",
                    "--is-ancestor",
                    f"refs/remotes/{remote}/{BASE_BRANCH}",
                    f"refs/remotes/{upstream}/{BASE_BRANCH}",
                ],
                timeout=10,
            )
            if rc2 != 0:
                continue
            rc3, url, _ = await runtime._run_cmd(
                ["git", "-C", repo, "remote", "get-url", remote],
                timeout=5,
            )
            if rc3 != 0:
                continue
            identity = _normalize_repo_identity(url)
            if identity is None:
                continue
            # Skip a remote whose repo NAME is upstream's — an alias of upstream
            # itself, or a fork of it under another owner. Name equality is the
            # right predicate for both consumers of the fallback list: the
            # legacy-worktree prefixes are derived from the repo name alone, so
            # a same-named entry yields the ``<name>-wt-`` prefix that every
            # current-convention worktree matches, and the PR-status fallback
            # should not consult a fork either — a fork is not a pre-rename
            # repo. Name equality also subsumes identity equality, so the alias
            # case stays covered. The genuine pre-rename case — a DIFFERENTLY
            # named repo whose main is an ancestor of upstream's — still
            # qualifies.
            if upstream_identity is not None and (
                identity[1].rsplit("/", 1)[-1] == upstream_identity[1].rsplit("/", 1)[-1]
            ):
                continue
            if identity in seen:
                continue
            seen.add(identity)
            repos.append(identity[1])
    _FALLBACK_REPOS = repos


async def _load_trusted_credential_helpers() -> None:
    extra: dict[str, str] = {}
    base = int(runtime._GIT_ENV_NEUTRALIZERS["GIT_CONFIG_COUNT"])
    idx = base
    # SYSTEM scope first, then GLOBAL, mirroring git's own precedence: for a
    # multi-valued key like credential.helper the later entry wins, so the
    # operator's own global setting still overrides a machine-wide default.
    #
    # System scope is read at all because that is where macOS puts the operator's
    # helper: Xcode's Command Line Tools ship
    # `credential.helper = osxkeychain` in
    # /Library/Developer/CommandLineTools/usr/share/git-core/gitconfig, and a
    # stock install has NOTHING in global. Scanning only --global therefore left
    # the neutralizer's reset unrepaired on every stock macOS host, and `git
    # fetch` died with "could not read Username" — no tty to prompt on.
    #
    # Repo-LOCAL scope stays excluded. That is the attack surface the reset
    # exists for: a checkout Dev Fleet builds can write .git/config, and a helper
    # from there would run in the credential-bearing standard tier.
    for scope in ("--system", "--global"):
        rc, out, _err = await runtime._run_cmd(
            ["git", "config", scope, "--get-regexp", r"^credential(\..+)?\.helper$"],
            timeout=5,
        )
        # A missing system gitconfig is rc != 0 with no output — normal, not an
        # error worth surfacing.
        if rc != 0 or not out:
            continue
        for line in out.splitlines():
            key, _, val = line.partition(" ")
            if not key.endswith(".helper"):
                continue
            trusted_val = runtime._sanitize_helper_value(val.strip())
            if trusted_val is None:
                # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                # No secret is logged: the helper VALUE is deliberately
                # withheld; only the config KEY name is recorded.
                runtime.logger.warning(
                    "dev-fleet: skipping helper with unverifiable provenance"
                    " for config key %s (%s scope)",
                    key,
                    scope.lstrip("-"),
                )
                continue
            extra[f"GIT_CONFIG_KEY_{idx}"] = key
            extra[f"GIT_CONFIG_VALUE_{idx}"] = trusted_val
            idx += 1
            if idx - base >= 9:
                break
        if idx - base >= 9:
            break
    if idx > base:
        extra["GIT_CONFIG_COUNT"] = str(idx)
    runtime._GIT_TRUSTED_HELPERS = extra


def _load_dev_fleet_cfg_checked(failed: list[str] | None = None) -> tuple[dict, bool]:
    """The ``dev_fleet`` config section, and whether every file present parsed.

    Read lazily and best-effort from ``config.json`` plus its local overlay, and
    never raising: a missing file or section gives ``{}``. Read directly rather
    than through KiroCrewConfig (a separate process owns the validated loader) so
    a purely cosmetic template needs no schema dependency and can never break the
    fleet payload.

    The second element is the one thing a caller cannot recover from the first. A
    file that is present but unreadable or unparseable contributes no keys, so it
    is indistinguishable from a file that simply carries none -- and a caller that
    decides something on a CHANGE in a value needs those two apart, because a read
    that failed is not evidence the operator cleared the setting. ``False`` means
    at least one file that is present could not be read, so the section is a
    partial view rather than the operator's answer.

    ``failed``, when supplied, is appended with the name of each present file that
    could not be read or parsed, recovered from THIS one read rather than a second
    pass over the directory. It lets a caller that already has the ``whole`` flag
    name the offending file to the operator without re-statting anything.
    """
    section: dict = {}
    try:
        from kiro_crew.apps.builtins.dev_fleet._host import data_home

        base = data_home()
    except Exception:  # noqa: BLE001
        return section, False
    whole = True
    _unread = object()
    for fname in ("config.json", "config.local.json"):
        p = base / fname
        try:
            present = p.is_file()
        except OSError:
            # A non-absent stat failure (an access fault or a network-backed
            # home going unreachable) leaves the view partial, the same signal
            # a non-absent read failure carries -- never propagating out of a
            # function the docstring promises will not raise.
            whole = False
            if failed is not None:
                failed.append(fname)
            continue
        if not present:
            continue
        raw = read_json_or(p, _unread, logger=logger, what=fname)
        if raw is _unread:
            # A file that is present but unreadable or unparseable contributes no
            # keys and leaves the view partial -- the same signal ``whole=False``
            # carried before. A non-absent I/O failure (the Windows
            # sharing-violation window, a real access fault) now also emits one
            # log line naming which config file; a malformed/unparseable file
            # stays silent, exactly as before.
            whole = False
            if failed is not None:
                failed.append(fname)
            continue
        if isinstance(raw, dict) and isinstance(raw.get("dev_fleet"), dict):
            section.update(raw["dev_fleet"])
    return section, whole


def _load_dev_fleet_cfg() -> dict:
    """The ``dev_fleet`` config section alone, for callers that read one setting.

    A caller fetching a single value wants the best-effort section and has no use
    for whether the read was whole, so this keeps the plain signature.
    """
    return _load_dev_fleet_cfg_checked()[0]


# --- worktree discovery via git worktree list --porcelain ---
def _parse_worktree_porcelain(raw: str) -> list[dict]:
    """Parse `git worktree list --porcelain` output into a list of dicts."""
    entries: list[dict] = []
    current: dict = {}
    for line in raw.splitlines():
        if not line.strip():
            if current:
                entries.append(current)
                current = {}
            continue
        if line.startswith("worktree "):
            current["path"] = line[9:]
        elif line.startswith("HEAD "):
            current["head"] = line[5:]
        elif line.startswith("branch "):
            ref = line[7:]
            current["branch"] = ref.split("refs/heads/", 1)[-1] if "refs/heads/" in ref else ref
        elif line == "detached":
            current["branch"] = None
        elif line == "prunable" or line.startswith("prunable "):
            # git flags an entry `prunable` when its checkout directory is gone
            # but the admin record survives (a `rm -rf` with no
            # `git worktree prune`). The reason text is optional.
            current["prunable"] = line[len("prunable") :].strip() or "unknown"
        elif line == "locked" or line.startswith("locked "):
            # An explicit human "do not touch this tree". `git worktree remove`
            # refuses a locked tree, and its refusal comes LAST -- after any
            # pre-removal cleanup has already run -- so every removal path has
            # to recognise the lock up front instead of discovering it too late.
            # The reason text is optional and author-controlled.
            current["locked"] = line[len("locked") :].strip() or "unknown"
    if current:
        entries.append(current)
    return entries


async def _worktree_porcelain_entries() -> list[dict]:
    """List all git worktree records of MAIN_REPO, including prunable entries."""
    # Nothing to discover when no checkout resolved; _repo() raises
    # RepoNotConfigured and the setup state is the caller's job.
    repo = _repo()
    rc, stdout, stderr = await runtime._run_cmd(
        ["git", "-C", repo, "worktree", "list", "--porcelain"], timeout=10
    )
    if rc != 0:
        # Propagate sandbox/git failures as a RuntimeError so callers can
        # surface the real reason instead of returning silent empty lists.
        raw = (stderr or stdout or "").strip()
        if "sandbox unavailable" in raw:
            # Do NOT clip to the generic git-error length here. The sandbox layer
            # puts the *remedy* (which opt-in to set, or that an EPERM is a
            # Seatbelt nesting artifact rather than a missing backend) AFTER a
            # ~180-char preamble, so a tight cap would surface the diagnosis and
            # swallow the fix. Keep a generous bound purely to stop an unbounded
            # stderr reaching the UI.
            raise RepoUnreadable(raw[: runtime._SANDBOX_ERR_MAX])  # already prefixed by _run_cmd
        if raw.startswith(runtime._UNRESOLVED_TOOL_PREFIX):
            # git never ran: the HOST has no git the resolver is willing to
            # execute. Checked before the .git probe because the probe's
            # outcome is irrelevant here — wrapping this in "worktree
            # discovery failed in <repo>" would send users to debug a healthy
            # checkout. The trusted-PATH detail is
            # operator-diagnostic, so it goes to the log, not the banner.
            runtime.logger.warning("dev-fleet: %s", raw)
            raise RepoUnreadable(runtime._unresolved_tool_message("git"))
        # Every other git failure must NOT be swallowed into a silent [] —
        # which the UI renders as the "No worktrees found / Nothing under the
        # worktrees root yet" empty state. When MAIN_REPO is wrong that empty
        # state is a lie: the fleet is not empty, it is unreadable. Reaching here
        # means a checkout WAS named — discovery only ever adopts a path that
        # carries the Kiro Crew markers, so an unverifiable one came from the
        # operator's own env var or config — so name it and raise, and
        # api_dev_fleet_fleet's error path renders the Discovery Error banner.
        # The .git probe is a filesystem stat — on a wedged network mount it
        # can block indefinitely, and this branch is reachable precisely when
        # the checkout is unhealthy (git already failed or timed out against
        # it). Same "Blocking — executor only" convention as _is_checkout().
        loop = asyncio.get_running_loop()
        repo_is_git = await loop.run_in_executor(blocking_executor(), (Path(repo) / ".git").exists)
        if not repo_is_git:
            # Name the mechanism that supplied the path: the remedy is to edit
            # THAT one, and a message listing both leaves the user guessing which
            # of the two they set. Resolved on the executor with the probe above —
            # it reads config files, and a network-backed home would otherwise
            # stall the gateway loop on the way to rendering an error banner.
            hint = await loop.run_in_executor(blocking_executor(), _repo_source_hint)
            raise RepoUnreadable(
                f"main checkout not found: {repo} is missing or not a git " f"checkout. {hint}"
            )
        # The repo exists but git failed for some other reason (corrupt repo,
        # permissions): surface git's own message, redacted and bounded.
        raise RepoUnreadable(
            f"git worktree discovery failed in {repo}: "
            f"{runtime._redact(raw)[:runtime._GIT_ERR_MAX] or 'unknown git error'}"
        )
    entries = _parse_worktree_porcelain(stdout)
    # `git worktree list --porcelain` always lists the primary checkout
    # first — that is the authoritative main, regardless of whether
    # MAIN_REPO itself points at a linked worktree (it is only the
    # repository discovery hint).
    for i, e in enumerate(entries):
        e["is_main"] = i == 0
    # git never flags a LOCKED record `prunable`, even when its checkout is gone, so
    # a locked worktree this process cannot see (one under another session's scratch,
    # which the sandbox masks) is marked `missing` here, from the same test git applies
    # to an unlocked one: the `.git` file its record points to does not exist. A stat
    # per locked record, which can block on a network mount, so it runs on the executor.
    locked = [e for e in entries if e.get("locked") and not e["is_main"]]
    if locked:
        await asyncio.get_running_loop().run_in_executor(
            blocking_executor(), _mark_missing_checkouts, locked
        )
    return entries


def _mark_missing_checkouts(entries: list[dict]) -> None:
    """Set ``missing`` on each entry whose checkout's ``.git`` does not exist. Blocking."""
    for e in entries:
        if not os.path.exists(os.path.join(e.get("path") or "", ".git")):
            e["missing"] = True


def _usable_worktrees(entries: list[dict]) -> list[dict]:
    # A `prunable` or `missing` entry has no checkout on disk, so every git call
    # against its path fails and it renders as a ghost row with no branch, behind
    # count or timestamp — and no refresh ever clears it, because git keeps
    # reporting the record until `git worktree prune` runs (never, for a locked
    # one). Each refresh would also run every git read against it again. Drop
    # those. The primary checkout is never filtered: it anchors `is_main`, and
    # losing it would promote a linked worktree to main.
    return [e for e in entries if e.get("is_main") or not (e.get("prunable") or e.get("missing"))]


async def _discover_worktrees() -> list[dict]:
    """List usable git worktrees of MAIN_REPO."""
    return _usable_worktrees(await _worktree_porcelain_entries())


async def _git(git_dir: str, *args: str, timeout: int = 6, mode: str = "standard") -> str | None:
    # Repo-controlled execution vectors are neutralized centrally in
    # _run_cmd via _GIT_ENV_NEUTRALIZERS — no per-call-site flags needed.
    rc, stdout, _ = await runtime._run_cmd(
        ["git", "-C", git_dir, *args], timeout=timeout, mode=mode
    )
    return stdout.strip() if rc == 0 else None


async def _git_info(path: str) -> dict:
    info: dict = {
        "branch": None,
        "head": None,
        "head_oid": None,
        "dirty": False,
        "ahead": 0,
        "behind": 0,
        "last_updated_at": None,
    }
    info["branch"] = await _git(path, "rev-parse", "--abbrev-ref", "HEAD")
    full_head = await _git(path, "rev-parse", "HEAD")
    info["head_oid"] = full_head
    info["head"] = full_head[:7] if full_head else None
    st = await _git(path, "status", "--porcelain")
    if st is not None:
        info["dirty"] = len(st) > 0
    remote = await _upstream_remote()
    behind = await _git(path, "rev-list", "--count", f"HEAD..refs/remotes/{remote}/{BASE_BRANCH}")
    if behind and behind.isdigit():
        info["behind"] = int(behind)
    ct = await _git(path, "log", "-1", "--format=%ct")
    if ct and ct.isdigit():
        info["last_updated_at"] = int(ct)
    return info


async def _git_ahead(path: str) -> int | None:
    """Patch-unique local commits via git cherry."""
    remote = await _upstream_remote()
    ch = await _git(path, "cherry", f"refs/remotes/{remote}/{BASE_BRANCH}", "HEAD", timeout=12)
    if ch is not None:
        return sum(1 for ln in ch.splitlines() if ln.startswith("+"))
    ar = await _git(path, "rev-list", "--count", f"refs/remotes/{remote}/{BASE_BRANCH}..HEAD")
    return int(ar) if ar and ar.isdigit() else None


async def _own_commits_count(path: str) -> int | None:
    remote = await _upstream_remote()
    out = await _git(path, "rev-list", "--count", f"refs/remotes/{remote}/{BASE_BRANCH}..HEAD")
    return int(out) if out and out.isdigit() else None


def _discard_untracked_files(worktree: str, rel_paths: list[str]) -> str | None:
    """Delete exactly the approved untracked files. None on success, else a reason.

    Deliberately NOT ``git clean``. A pathspec naming an entry whose type changed
    between consent and execution is followed recursively -- verified: an approved
    regular file ``scratch`` replaced by a directory ``scratch/`` containing an
    unapproved file loses that file, with ``-fd`` AND with a bare ``-f``, even
    when the pathspec is spelled ``:(literal)``. ``os.unlink`` cannot do that: it
    removes ONE non-directory entry and raises ``IsADirectoryError`` when the name
    now refers to a directory, so a type change is a refusal rather than a sweep.
    Having no pathspec at all also removes the pathspec-magic surface entirely.

    EVERY component of the given absolute worktree path is opened ``O_NOFOLLOW``
    from ``/`` down, and the unlink is issued relative to that directory fd.
    Opening the worktree by path in one call re-resolves its ancestors, so a
    writable ancestor swapped for a symlink would redirect the deletion before
    the walk began. ``realpath`` is deliberately NOT used first: resolution
    follows the topology as it stands NOW, so it resolves INTO a swapped ancestor
    and lands the deletion in the attacker's target -- tried and verified to
    destroy an external file, which is laundering the swap rather than refusing
    it. The price is that a worktree path containing a legitimately symlinked
    ancestor is refused; that is the same trade as the platform check below.
    Where these primitives do not exist (Windows has no ``openat``/``O_NOFOLLOW``)
    the discard is REFUSED rather than downgraded to a path-based unlink, since a
    junction swapped into an ancestor is not even reported as a link by
    ``os.path.islink``. Empty directories are left behind on purpose -- git does
    not track them, ``status``/``ls-files`` do not report them, and ``git worktree
    remove`` does not object to them (verified), so removing them would be scope
    this consent does not cover.
    """
    if not ({"O_NOFOLLOW"} <= set(dir(os)) and os.unlink in os.supports_dir_fd):
        # No openat/O_NOFOLLOW (Windows). A path-based unlink re-resolves every
        # ancestor at each step, so a directory component swapped for a symlink
        # -- or a Windows junction, which `os.path.islink` does not even report
        # as a link -- redirects the deletion outside the worktree. There is no
        # safe way to do this here, so the affordance is withdrawn rather than
        # approximated: the caller loses a button, not a file.
        return (
            "cannot discard untracked files safely on this platform (no "
            "openat/O_NOFOLLOW, so a swapped directory could redirect the "
            "deletion outside the worktree) -- clean the worktree manually, "
            "then remove it"
        )
    # Walk the GIVEN path from `/`, pinning every component with O_NOFOLLOW.
    # Opening the worktree by path in one call re-resolves its ancestors, so a
    # writable ancestor swapped for a symlink redirects the deletion before the
    # walk starts.
    #
    # Deliberately NOT `realpath` first. That was tried and it DEFEATS the guard:
    # resolution follows whatever the topology says NOW, so a swapped ancestor is
    # resolved into and the deletion lands in the attacker's target -- verified,
    # an external file was destroyed. Resolution launders the swap instead of
    # refusing it.
    #
    # The cost is that a worktree whose path genuinely contains a symlinked
    # ancestor (a linked home directory, macOS /tmp) is refused. That is the same
    # trade as the platform check above: withdraw the affordance and say so,
    # rather than approximate it. git records worktree paths as plain absolute
    # paths, so this is the uncommon case, and the caller can still clean by hand.
    root_parts = PurePosixPath(worktree).parts
    if not root_parts or root_parts[0] != "/":
        return f"refusing to discard inside a non-absolute worktree path: {worktree!r}"

    for rel in rel_paths:
        parts = PurePosixPath(rel).parts
        if (
            not parts
            or any(p in ("", ".", "..") for p in parts)
            or PurePosixPath(rel).is_absolute()
        ):
            return f"refusing to discard a path that is not worktree-relative: {rel!r}"
        dir_fds: list[int] = []
        walked = 0
        try:
            try:
                dir_fds.append(os.open("/", os.O_RDONLY | os.O_DIRECTORY))
                for comp in (*root_parts[1:], *parts[:-1]):
                    dir_fds.append(
                        os.open(
                            comp,
                            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=dir_fds[-1],
                        )
                    )
                    walked += 1
                os.unlink(parts[-1], dir_fd=dir_fds[-1])
            except FileNotFoundError:
                if walked < len(root_parts) - 1:
                    # A component of the WORKTREE path is missing, which is not
                    # the idempotent "file already gone" case below.
                    return (
                        "cannot discard untracked files: the worktree path no "
                        "longer resolves -- nothing was discarded"
                    )
                continue
            except IsADirectoryError:
                return (
                    f"refusing to discard {rel!r}: it is now a directory, not the "
                    "file that was confirmed"
                )
            except PermissionError as exc:
                # Same type change, different errno. Linux answers EISDIR from
                # unlink(2) on a directory; darwin and the BSDs answer EPERM, so the branch
                # above never sees it and the user reads a bare "operation not
                # permitted" that names nothing. Confirmed with a stat before it is
                # reported, so a genuine permission refusal keeps its own message,
                # and only the LEAF can be this case -- an EPERM from the ancestor
                # walk never reached the unlink.
                reached_unlink = walked == len(root_parts) - 1 + len(parts) - 1
                if reached_unlink and _is_dir_at(parts[-1], dir_fds[-1]):
                    return (
                        f"refusing to discard {rel!r}: it is now a directory, not the "
                        "file that was confirmed"
                    )
                return f"could not discard {rel!r}: {exc.strerror or exc}"
            except OSError as exc:
                if walked < len(root_parts) - 1 and exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    # A component of the worktree path is a symlink. Could be a
                    # host whose home directory is linked, could be an ancestor
                    # swapped since git reported the path -- indistinguishable
                    # from here, so both are refused.
                    return (
                        "cannot discard untracked files: a directory in the "
                        "worktree's own path is a symlink, so the deletion "
                        "cannot be pinned to the checkout -- clean the worktree "
                        "manually, then remove it"
                    )
                return f"could not discard {rel!r}: {exc.strerror or exc}"
        finally:
            for fd in dir_fds:
                try:
                    os.close(fd)
                except OSError:  # pragma: no cover - defensive
                    pass
    return None


def _count_missing(worktree: str, rel_paths: list[str]) -> int:
    """How many of the approved paths are absent -- i.e. how many the discard
    deleted before it was refused. Read-only (``lstat``, never follows the
    leaf) and consulted only so an incomplete-discard refusal says what is gone;
    it takes no decision, so it needs none of the helper's fd pinning."""
    gone = 0
    for rel in rel_paths:
        try:
            os.lstat(os.path.join(worktree, rel))
        except OSError:
            gone += 1
    return gone


def _is_dir_at(name: str, dir_fd: int) -> bool:
    """Whether *name* under *dir_fd* is a real directory right now.

    ``lstat`` through the descriptor and without following links, so the answer is
    about the entry the failed ``unlink`` addressed and not about whatever a link
    at that name points to. Never raises: the caller is already handling a refusal
    and only needs to know which refusal to report, so any error reads as "not a
    directory" and the caller reports the original failure instead of a guess.
    """
    try:
        return stat.S_ISDIR(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
    except OSError:
        return False


async def _real_dirty(path: str) -> bool | None:
    st = await _git(path, "status", "--porcelain")
    if st is None:
        return None
    return any(ln.strip() for ln in st.splitlines())


# Bound on the untracked paths reported to the client. The list exists so a
# human can see what a discard would destroy; past a couple of dozen entries it
# stops informing that decision and only grows the payload.
_DIRTY_PATH_SAMPLE = 20


async def _dirty_split(path: str) -> tuple[bool | None, list[str]]:
    """Classify a worktree's dirt: tracked modifications vs untracked files.

    Returns ``(tracked_dirty, untracked_paths)``.

    * ``tracked_dirty`` is True when at least one TRACKED file is modified,
      staged, deleted, renamed or unmerged, False when none is, and ``None``
      when git could not answer — which callers must treat as unverifiable,
      never as clean.
    * ``untracked_paths`` are files git considers untracked and NOT ignored, so
      build output (``.venv``, ``node_modules``, anything in ``.gitignore``)
      never counts as dirt. An empty list means "none found OR git failed" — it
      is deliberately not a promise, and the discard path treats an empty list
      as "nothing approved to discard".

    Why two commands instead of parsing one ``--porcelain`` blob: ``-uno``
    suppresses untracked entries, so anything it prints is a tracked change and
    a plain non-empty test suffices; ``ls-files --others`` prints bare paths
    with no status columns to misparse.

    The untracked half deliberately bypasses the shared ``_git`` helper, which
    strips its output and would corrupt a first or last filename carrying
    leading or trailing whitespace. These paths are not merely displayed — they
    become the ``git clean`` pathspec deciding which files a discard destroys —
    so they must survive byte-exact. A corrupted path would simply fail to
    match and abort the removal, which is safe but is a refusal nobody earned.
    """
    tracked_out = await _git(path, "status", "--porcelain", "-uno")
    tracked_dirty: bool | None = (
        None if tracked_out is None else any(ln.strip() for ln in tracked_out.splitlines())
    )
    rc, others_raw, _ = await runtime._run_cmd(
        ["git", "-C", path, "ls-files", "--others", "--exclude-standard", "-z"],
        timeout=6,
    )
    untracked = [p for p in others_raw.split("\0") if p] if rc == 0 else []
    return tracked_dirty, untracked


def _dirt_fields(tracked_dirty: bool | None, untracked: list[str]) -> dict:
    """The structured dirt description carried on a refusal or a fleet row.

    Kept separate from the human message so the client can RENDER the blocking
    files instead of parsing a sentence — a refusal that only says "uncommitted
    changes" leaves the user no way to find out what is in the way.

    Emitted paths go through ``_redact``, like every other path-ish string this
    module puts on the wire (the worktree path, the design-doc list). A filename
    is author-controlled text, so it is scrubbed on the way OUT while callers
    that need to act on the file keep the raw list from ``_dirty_split``.
    """
    return {
        "dirty_tracked": tracked_dirty,
        "dirty_untracked": len(untracked),
        "dirty_untracked_paths": [runtime._redact(p) for p in untracked[:_DIRTY_PATH_SAMPLE]],
    }


def _dirt_detail(tracked_dirty: bool | None, untracked: list[str]) -> str:
    """A short phrase naming what is dirty, appended to a refusal message.

    For callers that surface only the error string (the prune checklist's
    inline failure reason), this is the whole explanation they get, so it says
    which KIND of dirt is blocking. It deliberately never suggests forcing:
    force is refused for tracked modifications too.
    """
    if tracked_dirty is None:
        return ""
    parts = []
    if tracked_dirty:
        parts.append("tracked files are modified")
    if untracked:
        shown = ", ".join(runtime._redact(p) for p in untracked[:3])
        more = f" +{len(untracked) - 3} more" if len(untracked) > 3 else ""
        parts.append(f"{len(untracked)} untracked ({shown}{more})")
    if not parts:
        return ""
    return " -- " + "; ".join(parts)


async def _dirt_report(path: str) -> tuple[dict, str]:
    """Classify a dirty worktree for a refusal payload: fields + message tail."""
    tracked_dirty, untracked = await _dirty_split(path)
    return (
        _dirt_fields(tracked_dirty, untracked),
        _dirt_detail(tracked_dirty, untracked),
    )


def _find_worktree_sync(worktrees: list[dict], name: str) -> tuple[dict | None, str | None]:
    """Resolve a worktree by display name, rejecting ambiguous basenames."""
    matches = []
    for w in worktrees:
        wname = Path(w["path"]).name if not w.get("is_main") else BASE_BRANCH
        if wname == name:
            matches.append(w)
    if not matches:
        return None, f"worktree not found: {name}"
    if len(matches) > 1:
        paths = ", ".join(w["path"] for w in matches)
        return None, f"ambiguous worktree name {name!r} matches multiple checkouts: {paths}"
    return matches[0], None


async def _find_worktree(name: str) -> tuple[dict | None, str | None]:
    target, err = _find_worktree_sync(await _discover_worktrees(), name)
    if target is None and err == f"worktree not found: {name}":
        # Not found: name the cause when it is the scratch mask, not a typo.
        try:
            entries = await _worktree_porcelain_entries()
        except RepoUnavailable:
            return target, err
        scratch = await asyncio.get_running_loop().run_in_executor(
            blocking_executor(), scratch_worktrees.scratch_worktree_entry, entries, name
        )
        if scratch is not None:
            return None, scratch_worktrees.scratch_worktree_error(name, scratch, _repo())
    return target, err


async def _find_retained_worktree_path(name: str) -> tuple[str | None, str | None]:
    """Find a non-main worktree record, including a prunable checkout."""
    matches = [
        worktree
        for worktree in await _worktree_porcelain_entries()
        if not worktree.get("is_main") and Path(worktree["path"]).name == name
    ]
    if not matches:
        return None, f"worktree not found: {name}"
    if len(matches) > 1:
        paths = ", ".join(worktree["path"] for worktree in matches)
        return None, f"ambiguous worktree name {name!r} matches multiple checkouts: {paths}"
    return matches[0]["path"], None


async def _valid_worktree_names() -> set[str]:
    return {
        Path(w["path"]).name if not w.get("is_main") else BASE_BRANCH
        for w in await _discover_worktrees()
    }


async def _find_worktree_by_path(path: str) -> tuple[dict | None, str | None]:
    """Resolve a discovered worktree by filesystem path.

    Reuses the same ``git worktree list`` enumeration the fleet listing uses,
    so the caller-supplied path is only ever a SELECTOR validated against the
    server's authoritative set — an arbitrary path can never be made live."""
    if not path:
        return None, "'path' must be a non-empty string"
    # Explicit on every platform: POSIX ``realpath`` raises ValueError on an
    # embedded NUL, but Windows' swallows it and resolves the string anyway,
    # which would send garbage on to the enumeration instead of refusing it.
    if "\x00" in path:
        return None, f"invalid path: {path!r}"
    worktrees = await _discover_worktrees()

    def _select() -> tuple[dict | None, str | None]:
        # ``resolve()`` walks the filesystem for the selector and for every
        # discovered worktree; this runs on the gateway's loop, so it hops out.
        try:
            want = Path(path).resolve()
        except (OSError, ValueError, RuntimeError):
            return None, f"invalid path: {path!r}"
        for w in worktrees:
            try:
                if Path(w["path"]).resolve() == want:
                    return w, None
            except OSError:
                continue
        return None, None

    found, err = await asyncio.get_running_loop().run_in_executor(blocking_executor(), _select)
    if found is not None or err is not None:
        return found, err
    return None, f"path is not a known worktree: {path!r}"


__all__ = (
    "BASE_BRANCH",
    "MAIN_REPO",
    "MAIN_REPO_INFERRED",
    "RepoNotConfigured",
    "RepoUnavailable",
    "RepoUnreadable",
    "_BASE_BRANCH_POSITIVE",
    "_BASE_BRANCH_RE",
    "_CHECKOUT_DIR_NAMES",
    "_CHECKOUT_PARENT_DIRS",
    "_DIRTY_PATH_SAMPLE",
    "_FALLBACK_REPOS",
    "_LATCHED_CONFIGURED",
    "_LOCAL_BASE_CANDIDATES",
    "_REPO_INVALID_MSG",
    "_REPO_CFG_UNREADABLE_MSG",
    "_REPO_PATH_RE",
    "_UPSTREAM_REMOTE",
    "base_branch_mutation_refusal",
    "_plausible_branch_name",
    "_plausible_remote_name",
    "_resolve_base_branch",
    "_resolve_base_snapshot",
    "_resolve_remote_for",
    "_candidate_checkouts",
    "_configured_main_repo",
    "_configured_main_repo_checked",
    "_cfg_unreadable_message",
    "_default_main_repo",
    "_default_main_repo_state",
    "_dirt_detail",
    "_dirt_fields",
    "_dirt_report",
    "_dirty_split",
    "_discard_untracked_files",
    "_discover_main_repo",
    "ensure_main_repo_discovered",
    "_discover_worktrees",
    "_find_retained_worktree_path",
    "_find_worktree",
    "_find_worktree_by_path",
    "_find_worktree_sync",
    "_git",
    "_git_ahead",
    "_git_info",
    "_invalid_resolution_is_stale",
    "_is_kirocrew_checkout",
    "_load_dev_fleet_cfg",
    "_load_dev_fleet_cfg_checked",
    "_load_fallback_repos",
    "_load_trusted_credential_helpers",
    "_matching_child_dirs",
    "_normalize_repo_identity",
    "_own_commits_count",
    "_own_source_checkout",
    "_parse_worktree_porcelain",
    "_real_dirty",
    "_repo",
    "_repo_source_hint",
    "_resolve_primary_checkout",
    "_same_path",
    "_upstream_remote",
    "_valid_worktree_names",
)
