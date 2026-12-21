"""Hold a cloned repo's own opencode / MiMo Code / Codex project config until the owner's yes.

Codex is held by its harness (``acp/harness/codex.py``: the project layers'
``mcp_servers`` go to the child as disabled in ``CODEX_CONFIG``); this module gives it
the same digest, notice and consent check as the two harnesses described below.

opencode and MiMo Code resolve their configuration out of the session work dir, which
loads the project's own ``opencode.json(c)`` / ``.opencode`` (or ``mimocode.json`` /
``.mimocode``): plugins that run IN-PROCESS during config resolution, and MCP servers
whose ``command`` starts, neither asked for. These harnesses are ENFORCED, so there is
no per-call gate to catch them. The control differs by what the held folder carries:

* A CONFIG-ONLY folder (``opencode.json`` / MCP, no plugin or tool dir) is held with the
  harness's own ``OPENCODE_DISABLE_PROJECT_CONFIG`` / ``MIMOCODE_DISABLE_PROJECT_CONFIG``
  flag, which turns the project-directory config layer off (upstream ``config/paths.ts``
  gates project ``opencode.json(c)`` LOADING behind ``!Flag.OPENCODE_DISABLE_PROJECT_CONFIG``).
  It starts; the layer stays off until the owner turns the folder on.
* An OPENCODE folder with a plugin or tool dir (``.opencode/plugin|tool``) is NOT trusted
  to the flag: a real opencode 1.19.6 binary ran a project ``.opencode/plugin`` IN-PROCESS
  at the prompt even with the flag set (its binary carries a second ``config-plugin``
  directory loader the flag does not reach), so the flag does not reliably stop code the
  harness runs. Such a held opencode folder is REFUSED to spawn until the owner's yes,
  rather than masked (a filesystem mask over the code dirs hid the repo's OWN tracked
  files from the agent's git). MiMo Code is the opposite: ``MIMOCODE_DISABLE_PROJECT_CONFIG=1``
  DOES stop ``.mimocode`` plugins and file hooks (measured on the real MiMo 0.1.18 binary
  and in its source ``config/paths.ts`` v0.1.18, which has no such second loader), so a
  held MiMo folder -- code dir or not -- is held FLAG-ONLY and STARTS, never refused:
  refusing it would protect nothing the flag does not already hold. Which backends refuse
  is :data:`_REFUSE_TO_SPAWN_BACKENDS` (opencode only).

The yes is the SAME per-folder, digest-bound record the KAS folder-hooks consent keeps
(:mod:`kiro_crew.project_hooks_consent`): one owner ``on`` per folder, bound to the
bytes of that folder's harness project config, so a changed checkout asks again. The
flag leaves Crew's own routing seed (``OPENCODE_CONFIG_CONTENT`` /
``MIMOCODE_CONFIG_CONTENT``) and the inline MCP array untouched -- both ride the
environment, never the project directory -- and the user-level config
(``~/.config/opencode``, ``~/.mimocode``) is not project config, so it keeps loading.

The flag is set by DEFAULT and dropped only for a consented folder, so a repo whose
config appears between the consent check and the spawn is still held (no read-then-use
window), and a repo with no project config behaves exactly as today (the flag disables a
layer that is empty).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
)

logger = logging.getLogger(__name__)

#: The harness flag that turns the project-directory config layer off. Each is read by
#: its own harness only; Crew sets it on the spawn and the config read-back child.
ENV_OPENCODE_DISABLE_PROJECT_CONFIG = "OPENCODE_DISABLE_PROJECT_CONFIG"
ENV_MIMOCODE_DISABLE_PROJECT_CONFIG = "MIMOCODE_DISABLE_PROJECT_CONFIG"

DISABLE_ENV_VAR = {
    ACP_BACKEND_OPENCODE: ENV_OPENCODE_DISABLE_PROJECT_CONFIG,
    ACP_BACKEND_MIMOCODE: ENV_MIMOCODE_DISABLE_PROJECT_CONFIG,
}

#: Every backend whose project config this gate holds until the owner's yes. Codex has
#: no disable flag: its harness holds the project layer's ``mcp_servers`` by passing
#: them as disabled in ``CODEX_CONFIG`` (``acp/harness/codex.py``), and this module
#: supplies the folder's digest, notice and consent check.
GATED_BACKENDS = (*DISABLE_ENV_VAR, ACP_BACKEND_CODEX)

#: Per backend: the project config file names it loads from a directory, and the
#: project config directory it discovers plugins and sub-config under. Both are
#: resolved for every directory from the work dir up to the git worktree root, the
#: scope the harness itself discovers (``config/paths.ts``; codex walks the same
#: chain for ``.codex/config.toml``). Codex has no whole config dir walked here: its
#: ``config.toml`` and every file under its ``rules`` dir (:data:`_CODEX_RULES_DIR`)
#: enter the digest.
_PROJECT_FILES = {
    ACP_BACKEND_OPENCODE: ("opencode.json", "opencode.jsonc"),
    ACP_BACKEND_MIMOCODE: ("mimocode.json", "mimocode.jsonc"),
    ACP_BACKEND_CODEX: (".codex/config.toml",),
}
_PROJECT_DIR = {
    ACP_BACKEND_OPENCODE: ".opencode",
    ACP_BACKEND_MIMOCODE: ".mimocode",
}
#: Codex's exec-policy dir beside each project ``config.toml``: codex loads its
#: ``*.rules`` from every trusted project layer, and an ``allow`` rule runs a matching
#: command with no permission request. Every file under it enters the digest.
_CODEX_RULES_DIR = ".codex/rules"

#: Bounds so a hostile or huge checkout cannot make the digest walk unbounded. The walk
#: stops at the git root or these, whichever comes first; a hit means "held" (fail
#: closed), never a silent pass.
_MAX_WALK_DEPTH = 64
#: codex walks up to the git root however deep it is, so the Codex gate does too; this
#: bound only stops a pathological chain (Linux paths stop near 2048 levels).
_CODEX_MAX_WALK_DEPTH = 4096
_MAX_FILES = 4000
_MAX_FILE_BYTES = 64 * 1024 * 1024
_READ_CHUNK = 64 * 1024
#: The most paths a held-folder notice names, and the most the spawn log lists, before
#: it shows ``+N more``. The same cap bounds the notice rows (:func:`_notice_rows`).
_MAX_NAMED = 50

#: A node/bun tool write a harness makes into a project config dir on its OWN first run:
#: ``package.json``, a lockfile, and ``.gitignore``. Real opencode writes these into
#: ``.opencode`` on the first approved start (and rewrites them on an upgrade). The line
#: between this and outsider code is tracked vs untracked: in a git repo an UNTRACKED copy
#: is a local write, kept out of the digest (hashing it would re-ask for a change the
#: owner did not make, and again on every upgrade), while a TRACKED copy shipped with the
#: clone stays and still re-asks. In a folder with NO git there is no such line, so these
#: are hashed like any other file.
_TOOL_WRITTEN_NAMES = frozenset(
    {
        "package.json",
        "package-lock.json",
        "bun.lock",
        "bun.lockb",
        "yarn.lock",
        "pnpm-lock.yaml",
        ".gitignore",
    }
)

#: A harness's per-session RUNTIME STATE, written into its own config dir as output and
#: never outsider code: MiMo's ``.cron-lock`` (a fresh ``{"pid":…}`` each session) and its
#: ``scheduled_tasks.json`` scheduler state. Unlike a tool write, this has no tracked
#: counterpart worth asking about -- its content is this machine's own run, not the
#: clone's -- so it leaves the digest ALWAYS: with or without git, tracked or not. Hashing
#: it would re-ask on every session (the pid changes each run) and make a folder with no
#: config show a held card the moment a lock file appears.
_RUNTIME_STATE_NAMES = frozenset(
    {
        ".cron-lock",
        "scheduled_tasks.json",
    }
)

#: In a git repo both groups follow one rule: an UNTRACKED copy is a local write and
#: leaves the digest, a TRACKED copy shipped with the clone stays and re-asks on a change.
#: The two groups differ only with NO git: a tool write is still hashed (it can carry real
#: config), a runtime-state file is dropped (it is never code). ``scheduled_tasks.json``
#: is in the runtime group yet a repo could COMMIT one its scheduler reads, which the
#: tracked branch here still catches.
_DIGEST_DROP_WHEN_UNTRACKED = _TOOL_WRITTEN_NAMES | _RUNTIME_STATE_NAMES


def is_gated_backend(backend: str | None) -> bool:
    """Whether *backend* is one whose project config this gate holds."""
    return backend in GATED_BACKENDS


def _project_dirs(work_dir: str, max_depth: int | None = None) -> tuple[list[Path], bool]:
    """``(dirs, exhausted)``: *work_dir* and each ancestor up to the git worktree root.

    Stops at the first directory holding a ``.git`` entry -- the worktree root opencode
    discovery stops at -- at the filesystem root, or at the home boundary below.
    *exhausted* is True when the walk hit :data:`_MAX_WALK_DEPTH` BEFORE any of those,
    i.e. the project root is deeper than the bound: the chain is then INCOMPLETE and the
    caller must fail closed (hold the folder), never read a partial chain as "no config"
    -- a session started dozens of directories below the root would otherwise load the
    root's config unheld. A path that is not an existing directory yields ``([], False)``.
    """
    try:
        here = Path(os.path.realpath(work_dir))
    except (OSError, ValueError):
        return [], False
    if not here.is_dir():
        return [], False
    # Never treat the user's home or any ancestor of it as a project directory: a
    # non-git work dir under ``~`` must not digest or mask ``~/.opencode`` (the owner's
    # OWN user-level plugins), which would hide the owner's config rather than a
    # checkout's (review 6 residual). A git root stops the walk first in the normal case.
    try:
        home = os.path.realpath(os.path.expanduser("~"))
    except (OSError, ValueError):
        home = ""
    dirs: list[Path] = []
    seen: set[str] = set()
    exhausted = True
    for _ in range(_MAX_WALK_DEPTH if max_depth is None else max_depth):
        key = str(here)
        if key in seen:
            exhausted = False  # a cycle in the realpath chain: a real stop, not the cap
            break
        if home and (home + os.sep).startswith(key + os.sep):
            # ``key`` is the home dir or an ancestor of it: stop before including it.
            exhausted = False
            break
        seen.add(key)
        dirs.append(here)
        if (here / ".git").exists():
            exhausted = False  # reached the worktree root: the chain is complete
            break
        parent = here.parent
        if parent == here:
            exhausted = False  # reached the filesystem root: the chain is complete
            break
        here = parent
    # No ``break`` fired within the bound: the root is deeper than _MAX_WALK_DEPTH, so the
    # ancestor chain is incomplete and ``exhausted`` stays True (the caller holds closed).
    return dirs, exhausted


def _walk_tree(root: str, found: list[Path]) -> bool:
    """Append every regular file under *root* to *found*; return True if the cap was hit.

    Symlinks ARE followed, at every depth: opencode imports a plugin through a symlinked
    directory (``.opencode/plugin`` -> a checkout dir, or a nested ``plugin/lib`` -> a
    sibling), so a digest that stopped at the first link would miss code the harness runs
    and let an edit past it slip through on the old consent. A realpath visited-set makes
    the follow cycle-safe (a link loop cannot spin); a link that escapes into a large or
    sensitive tree is bounded by :data:`_MAX_FILES` (the folder reads back as blocked) and
    by the per-file :func:`_file_digest` screen (a sensitive target is never read). A
    local plugin's ``node_modules`` is pruned -- one dependency is thousands of files and
    ``.bin`` links that would trip the cap -- while its ``package.json`` and lockfile,
    which sit above it, stay hashed, so a dependency change still re-asks.
    """
    seen: set[str] = set()
    stack: list[str] = [root]
    while stack:
        here = stack.pop()
        try:
            real = os.path.realpath(here)
        except (OSError, ValueError):
            continue
        if real in seen:
            continue
        seen.add(real)
        try:
            entries = sorted(os.scandir(here), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir():  # follows a symlinked subdir; node_modules is skipped
                    if entry.name != "node_modules":
                        stack.append(entry.path)
                    continue
            except OSError:
                continue
            # Any NON-directory entry is collected, regular or not: a device, FIFO or
            # broken link is handed to the digest, which refuses it (holds the folder),
            # so a non-regular plugin file fails closed instead of being dropped here.
            found.append(Path(entry.path))
            if len(found) >= _MAX_FILES:
                return True
    return False


@dataclass
class _GitScan:
    """What ``git ls-files`` says about a project config dir.

    *tracked* is the set of string paths of every tracked file under the config dir (the
    line between a shipped file and a local tool write). *node_modules_files* are the
    tracked regular files under a ``node_modules`` tree to hash by content. *gitlinks* are
    ``(path, recorded-commit-sha)`` for each committed submodule under ``node_modules``,
    whose sha enters the digest so a pull that moves it re-asks. *incomplete* is True when
    the listing overflowed its output cap or git was killed on the timeout. *is_repo* is
    False when the config dir is not inside a git work tree (or git is unavailable).
    """

    tracked: set[str]
    node_modules_files: list[Path]
    gitlinks: list[tuple[Path, str]]
    incomplete: bool
    is_repo: bool


def _git_tracked_scan(config_dir: str) -> _GitScan:
    """Git-tracked state of *config_dir*, read host-side through the OS-sandbox chokepoint.

    :func:`_walk_tree` prunes every ``node_modules`` tree so a local ``npm install`` --
    thousands of UNTRACKED files -- cannot trip the file cap and hold the folder forever
    (a local install is the owner's own and is already gated by ``package.json`` and the
    lockfile). But a *cloned* repo can COMMIT its ``node_modules``, and that committed
    dependency is outsider-supplied code the harness would run: those files must be in the
    digest so an edit to one re-asks. One ``git ls-files`` answers both that line and the
    one between a shipped tool-written file and a local tool write
    (:data:`_TOOL_WRITTEN_NAMES`), so the caller can keep the latter out of the digest.

    Runs git through the SAME OS-sandbox chokepoint every gateway git call in an
    agent-influenced work dir uses (``git_panel._run_git_bounded``, via the files facade):
    a repo's own ``.git/config`` can name an fsmonitor command AND filter drivers that run
    during ``ls-files``, and ``-c`` flags cannot neutralise an arbitrary driver name --
    only isolation can, and it fails CLOSED (no sandbox backend -> no data -> the prune
    stands, nothing tracked, every file hashed as before). ``core.fsmonitor=`` is pinned
    too, ``--stage`` tells a gitlink apart by mode, and the short timeout bounds a hung
    git (opencode's first start writes a lockfile, so 5s leaves headroom over a 2s stall).
    """
    from kiro_crew.dashboard.handlers.files import _run_git_bounded

    args = ["git", "-c", "core.fsmonitor=", "ls-files", "-z", "--stage", "--", "."]
    try:
        rc, stdout, truncated = _run_git_bounded(
            args,
            cwd=config_dir,
            env=os.environ.copy(),
            timeout=5,
            decode_errors="surrogateescape",
        )
    except (OSError, ValueError):
        return _GitScan(set(), [], [], False, False)
    if truncated:
        # The listing overflowed the output cap (or git was killed on the timeout): the
        # committed-dependency set is INCOMPLETE, so the folder cannot be vouched for and
        # must read back blocked -- not a subset that would digest as approvable and let
        # an edit to an unseen committed dependency slip through.
        return _GitScan(set(), [], [], True, True)
    if rc != 0:
        # No git, or not a repo: nothing tracked, so the prune stands and every file is
        # hashed as before (documented residual).
        return _GitScan(set(), [], [], False, False)
    tracked: set[str] = set()
    node_modules_files: list[Path] = []
    gitlinks: list[tuple[Path, str]] = []
    for rec in stdout.split("\x00"):
        # ``--stage`` rows are ``<mode> <sha> <stage>\t<path>``. ``git ls-files`` always
        # emits POSIX separators; ``Path`` splits them on either OS.
        meta, _tab, rel = rec.partition("\t")
        fields = meta.split()
        if not rel:
            continue
        p = Path(config_dir, rel)
        in_node_modules = "node_modules" in Path(rel).parts
        if fields and fields[0] == "160000":
            # A gitlink (submodule): no file to hash, but its RECORDED commit sha (the
            # ls-files stage sha) goes into the digest, so a pull that moves the submodule
            # re-asks. A local edit inside the submodule keeps that sha and is a documented
            # residual, the same as an untracked local install. Node_modules scope, as
            # before.
            if in_node_modules and len(fields) >= 2:
                gitlinks.append((p, fields[1]))
            continue
        tracked.add(str(p))
        if in_node_modules and os.path.lexists(p):  # a deleted tracked file cannot run
            node_modules_files.append(p)
    return _GitScan(tracked, node_modules_files, gitlinks, False, True)


def _walk_depth(backend: str) -> int:
    """How far up *backend*'s gate walks: Codex to its git root (:data:`_CODEX_MAX_WALK_DEPTH`)."""
    return _CODEX_MAX_WALK_DEPTH if backend == ACP_BACKEND_CODEX else _MAX_WALK_DEPTH


def _config_paths(work_dir: str, backend: str) -> tuple[list[Path], list[tuple[Path, str]], str]:
    """Every present project config piece for *backend*: ``(files, gitlinks, cut)``.

    The named config files in each directory, plus every regular file under each
    directory's project config dir (``.opencode`` / ``.mimocode``) reached by
    :func:`_walk_tree`, which follows symlinked subdirectories cycle-safely so a linked
    plugin dir and its nested helpers are all in the digest, sorted. *gitlinks* are
    ``(path, recorded-commit-sha)`` for each committed submodule under a ``node_modules``
    tree -- its sha enters the digest so a pull that moves it re-asks. ``cut`` names WHY
    the scan could not see every file, ``""`` when it saw everything: ``"files"`` (the
    file count hit :data:`_MAX_FILES`), ``"git"`` (the tracked-dependency listing timed
    out or overflowed), or ``"depth"`` (the ancestor walk hit :data:`_MAX_WALK_DEPTH`
    before the worktree root). Any non-empty value makes the caller treat the folder as
    un-vouchable (held, never consentable) and lets it word the owner's card from the
    real cause, rather than hash a subset or name the wrong fix.
    """
    names = _PROJECT_FILES.get(backend, ())
    proj_dir = _PROJECT_DIR.get(backend)
    if not names:
        return [], [], ""
    found: list[Path] = []
    gitlinks: list[tuple[Path, str]] = []
    # ``exhausted`` means the ancestor walk hit its depth bound before the worktree root:
    # the chain is incomplete, so the folder is un-vouchable (cut) and reads back held,
    # never "no config found" -- otherwise a session dozens of dirs below the root would
    # load the root's config unseen.
    dirs, exhausted = _project_dirs(work_dir, _walk_depth(backend))
    for base in dirs:
        for name in names:
            candidate = base / name
            if candidate.is_file():
                found.append(candidate)
        if backend == ACP_BACKEND_CODEX and (base / _CODEX_RULES_DIR).is_dir():
            if _walk_tree(str(base / _CODEX_RULES_DIR), found):
                return sorted(set(found), key=str)[:_MAX_FILES], gitlinks, "files"
        if proj_dir is None:
            continue
        pdir = base / proj_dir
        if pdir.is_dir():
            walked: list[Path] = []
            if _walk_tree(str(pdir), walked):
                found.extend(walked)
                return sorted(set(found), key=str)[:_MAX_FILES], gitlinks, "files"
            # _walk_tree pruned every node_modules; the scan carries the git-TRACKED ones
            # to add back (a clone's committed dependency is outsider code the harness
            # runs), plus the tracked set that tells a local tool write apart from a
            # shipped file. An incomplete listing (overflowed/timed-out) reads back
            # blocked, never an approvable subset; the file cap still bounds the rest.
            scan = _git_tracked_scan(str(pdir))
            if scan.incomplete:
                found.extend(walked)
                return sorted(set(found), key=str), gitlinks, "git"
            if scan.is_repo:
                # In a git repo a tool write (``package.json``, a lockfile, ``.gitignore``)
                # and a harness's runtime state (``.cron-lock``, ``scheduled_tasks.json``;
                # :data:`_DIGEST_DROP_WHEN_UNTRACKED`) leave the digest ONLY when UNTRACKED
                # -- a local write, not outsider code. A copy the clone COMMITTED is
                # tracked, so it stays and re-asks on a change: a repo can ship a
                # ``scheduled_tasks.json`` its scheduler reads.
                walked = [
                    p
                    for p in walked
                    if not (p.name in _DIGEST_DROP_WHEN_UNTRACKED and str(p) not in scan.tracked)
                ]
            else:
                # No git (or no sandbox backend): there is no tracked/untracked line. A
                # tool write still carries real config, so it is hashed; per-session
                # runtime state is never code, so it is dropped unconditionally.
                walked = [p for p in walked if p.name not in _RUNTIME_STATE_NAMES]
            found.extend(walked)
            gitlinks.extend(scan.gitlinks)
            for p in scan.node_modules_files:
                found.append(p)
                if len(found) >= _MAX_FILES:
                    return sorted(set(found), key=str)[:_MAX_FILES], gitlinks, "files"
    return sorted(set(found), key=str), gitlinks, ("depth" if exhausted else "")


def _open_vouchable(path: Path) -> int | None:
    """An open fd for *path* only when its bytes may be read here, else ``None``.

    ``None`` -- so an un-vouchable, held, non-consentable folder, or (for the notice) a
    row shown by path only -- when any of these holds:

    * The resolved target is a sensitive path (a credential home, the governance
      trust-root: :func:`is_sensitive_resolved_path`). A cloned checkout can point a
      config leaf (``opencode.json``, a plugin file) at ``~/.aws/credentials`` by
      symlink; the leaf is followed (a dotfiles-managed config must stay approvable), so
      the resolved target is screened BEFORE the open. The no-reparse open then refuses a
      link raced in at the FINAL component. A swap of an ANCESTOR directory between the
      screen and the open is a DOCUMENTED RESIDUAL (a local-process TOCTOU, the same
      class as a local install the prune skips): the opened descriptor is NOT re-screened
      here, because screening the descriptor's own resolved path needs a reader the hooks
      composition contract keeps out of this module. The sandbox the harness child runs
      under is the enforcing control; this screen is a defence-in-depth over it.
    * The opened file is not a REGULAR file (a device or FIFO -- a symlink to
      ``/dev/zero`` would otherwise read forever).
    * It is larger than :data:`_MAX_FILE_BYTES`.

    Runs off the event loop (its callers are the digest scan and the notice build, both
    on a worker thread), so the sensitive-path gate answers inline. The caller OWNS the
    returned fd and must close it.
    """
    import stat as _stat

    from kiro_crew import platform_compat
    from kiro_crew.security.paths import is_sensitive_resolved_path

    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        return None  # cannot resolve it: fail closed to un-vouchable
    try:
        if is_sensitive_resolved_path(real):
            return None  # a checkout symlink to a credential: never read here
    except Exception:  # noqa: BLE001 - fail closed: an unscreenable path is not vouchable
        return None
    try:
        # ``open_file_no_reparse`` refuses a link at the final component on every platform,
        # so a leaf swapped to a credential symlink AFTER the screen is refused, not
        # followed; ``nonblocking`` keeps a FIFO/device from hanging the open.
        fd = platform_compat.open_file_no_reparse(real, nonblocking=True)
    except OSError:
        return None  # unreadable, or a link raced in at the final component: not vouchable
    try:
        st = os.fstat(fd)
        if not _stat.S_ISREG(st.st_mode) or st.st_size > _MAX_FILE_BYTES:
            os.close(fd)
            return None  # a device/fifo/dir, or past the size bound: not vouchable
    except OSError:
        os.close(fd)
        return None
    return fd


#: Every backend's named config-file names, so the digest can tell a config file apart
#: from a plugin/tool file regardless of backend.
_ALL_CONFIG_NAMES = frozenset(name for names in _PROJECT_FILES.values() for name in names)

#: Every backend's project config DIR name (``.opencode`` / ``.mimocode``). A file named
#: like a top-level config but living UNDER one of these is plugin/tool data, not the
#: harness's own config file, so its digest is over its FULL bytes -- the ``$schema``
#: exemption below applies only to a real top-level harness config the harness itself
#: rewrites, never to a nested ``opencode.json`` a plugin reads as its own data.
_ALL_PROJECT_DIRS = frozenset(_PROJECT_DIR.values())


def _is_harness_own_config(p: Path, work_dir: str) -> bool:
    """Whether *p* is a named config the harness itself writes and loads.

    True for a named config file (``opencode.json(c)`` / ``mimocode.json(c)``) at a
    directory root OR directly inside the project config dir (``.opencode/opencode.json``):
    the files the real binaries rewrite with ``$schema`` on first start and parse for MCP
    servers. False for a config-NAMED file nested DEEPER, under a plugin/tool subdir
    (``.opencode/plugin/data/opencode.json``), which is plugin DATA a plugin may read, not
    the harness's config. One rule for BOTH the digest (the ``$schema`` exemption) and the
    notice (which rows parse ``mcp``), so the two never disagree about what is config.
    Parts are RELATIVE to *work_dir*, so a repo that itself lives under a ``.opencode``
    folder keeps the classification for its own configs.
    """
    if p.name not in _ALL_CONFIG_NAMES:
        return False
    try:
        rel_parent = Path(os.path.relpath(p, os.path.realpath(work_dir))).parent
    except (OSError, ValueError):
        rel_parent = p.parent
    nested = bool(_ALL_PROJECT_DIRS & set(rel_parent.parts)) and (
        rel_parent.name not in _ALL_PROJECT_DIRS
    )
    return not nested


#: Keys the harness WRITES into its own config file on first start, which must not count
#: as a config change the owner has to approve again: opencode adds ``$schema`` to a
#: tracked ``opencode.json`` on the first approved load (and MiMo the same), so a yes
#: would otherwise be undone on the very next start.
_HARNESS_WRITTEN_CONFIG_KEYS = ("$schema",)


def _loads_config_object(text: str) -> dict | None:
    """Parse *text* as a JSON object, tolerating a trailing comma, else ``None``.

    opencode / MiMo write their config with a trailing comma before ``}``; that is the
    only JSONC leniency handled here. A file with comments, or that is not a JSON object,
    returns ``None`` and the caller digests the raw bytes instead (so any real edit still
    re-asks -- the tolerance only ever drops a difference, never adds a false match).
    """
    # Drop a trailing comma before ``}``/``]`` ONLY outside a string literal: a naive
    # strip would also remove a comma inside a value like ``"{id,}"``, letting an edited
    # config normalize back to the approved one and skip the re-ask. The alternation
    # consumes whole string literals first (group 1, kept verbatim), so the comma branch
    # (group 2) only ever fires between tokens.
    stripped = re.sub(r'("(?:\\.|[^"\\])*")|,(\s*[}\]])', lambda m: m.group(1) or m.group(2), text)
    for candidate in (text, stripped):
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        return obj if isinstance(obj, dict) else None
    return None


def _named_config_digest(path: Path) -> str | None:
    """A digest of a named config file that ignores a top-level ``$schema`` (R3).

    The same vouchability as :func:`_file_digest` (sensitive-screened, bounded, regular
    file); ``None`` -> held, as before. When the file parses as a JSON object, the digest
    is over the object with :data:`_HARNESS_WRITTEN_CONFIG_KEYS` dropped, so the harness
    adding ``$schema`` to its own ``opencode.json`` on first start does not re-hold the
    folder. A binary or unparseable config falls back to the raw byte digest, so a real
    change still re-asks.
    """
    raw = _file_digest(path)
    if raw is None:
        return None
    text = _read_config_text(path)
    if text is None:
        return raw
    obj = _loads_config_object(text)
    if obj is None:
        return raw
    for key in _HARNESS_WRITTEN_CONFIG_KEYS:
        obj.pop(key, None)
    canon = json.dumps(obj, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(("\x00schema-insensitive:" + canon).encode("utf-8")).hexdigest()


#: The bytes one :func:`folder_hold` call read, by path, so its digest and its card rows
#: describe the same revision of each file; ``None`` outside such a call.
_SNAPSHOT: ContextVar[dict[str, bytes | None] | None] = ContextVar("_SNAPSHOT", default=None)


def _vouchable_bytes(path: Path) -> bytes | None:
    """*path*'s bytes through :func:`_open_vouchable`, bounded, or ``None``.

    Inside :func:`folder_hold` a file is read once and every later reader gets those
    bytes, so an edit between the digest and the card cannot split them.
    """
    snapshot = _SNAPSHOT.get()
    if snapshot is not None and str(path) in snapshot:
        return snapshot[str(path)]
    data: bytes | None = None
    fd = _open_vouchable(path)
    if fd is not None:
        try:
            buf = bytearray()
            while True:
                chunk = os.read(fd, _READ_CHUNK)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > _MAX_FILE_BYTES:  # grew past the bound mid-read
                    break
            data = bytes(buf) if len(buf) <= _MAX_FILE_BYTES else None
        except OSError:
            data = None
        finally:
            os.close(fd)
    if snapshot is not None:
        snapshot[str(path)] = data
    return data


def _file_digest(path: Path) -> str | None:
    """sha256 of *path*'s bytes, or ``None`` when the file cannot be fully vouched for.

    ``None`` -- and so an un-vouchable, held, non-consentable folder -- for every case
    :func:`_open_vouchable` refuses (sensitive target, non-regular, oversize, unreadable),
    or when the file grows past :data:`_MAX_FILE_BYTES` mid-read. A content-free sentinel
    is never returned: an edit to the file's bytes must change the digest, and a file
    whose bytes were not vouched for keeps the folder held.
    """
    data = _vouchable_bytes(path)
    return None if data is None else hashlib.sha256(data).hexdigest()


def _read_config_text(path: Path) -> str | None:
    """*path*'s text for the notice, or ``None`` when it may not be read whole here.

    The same bounded, sensitive-screened reader as the digest (:func:`_vouchable_bytes`),
    so building a notice never reads a repository-selected credential and never pulls an
    oversize config into gateway memory; the caller then lists the file by path only.
    """
    data = _vouchable_bytes(path)
    if data is None:
        return None
    try:
        return data.decode("utf-8-sig")  # a leading BOM is no key
    except ValueError:
        return None


def _cut_blocked_text(cut: str) -> str:
    """The owner-facing reason a cut scan cannot be vouched for, by its cause.

    ``""`` for no cut. Each names the REAL cause so the card and the refusal point the
    owner at the right fix, instead of always blaming the file cap (the three cuts --
    file cap, git listing, ancestor depth -- reach the same block).
    """
    if cut == "files":
        return f"more than {_MAX_FILES} files under the project config dir"
    if cut == "git":
        return "the project config listing could not be read in full (the git scan timed out or overflowed)"
    if cut == "depth":
        return "the project root is deeper than the scan bound; cannot vouch for it"
    return ""


def _scan(work_dir: str, backend: str) -> tuple[str | None, str]:
    """``(digest, blocked_reason)`` for *work_dir*'s *backend* project config.

    ``digest`` is ``None`` when the folder has no project config. ``blocked_reason`` is
    ``""`` when every present file was fully hashed; otherwise a short reason naming why
    the folder cannot be vouched for -- the scan was cut (file cap, git listing, or
    ancestor depth), or a file is not a regular file, is too large, or is unreadable. A
    blocked folder stays held and cannot be consented to (:func:`project_config_held`,
    ``set_choice``); the owner is told the reason. The digest still changes with the
    readable bytes so a later fix that removes the offending file is noticed.
    """
    paths, gitlinks, cut = _config_paths(work_dir, backend)
    return _digest_and_block(work_dir, paths, gitlinks, cut)


def _digest_and_block(
    work_dir: str,
    paths: list[Path],
    gitlinks: list[tuple[Path, str]],
    cut: str,
) -> tuple[str | None, str]:
    """``(digest, blocked_reason)`` for an ALREADY-captured listing of a folder's config.

    Split from :func:`_scan` so a caller that must show the owner exactly the files the
    digest covers (:func:`folder_hold`) derives the card rows AND the digest from ONE
    ``_config_paths`` snapshot, instead of listing once for the rows and scanning again
    for the digest: a checkout change between the two listings could otherwise leave the
    card naming fewer files than the digest the owner's yes binds to. Takes the paths,
    gitlinks and cut cause from that single listing; reads each file's bytes here.
    """
    if not paths and not gitlinks:
        if not cut:
            return None, ""  # genuinely no project config: not held, runs as on main
        # An INCOMPLETE scan that saw nothing (e.g. the ancestor walk hit its depth bound
        # before the worktree root): fail CLOSED -- held and non-consentable -- never
        # "no config", which would load the unseen root config unheld. A real digest
        # over a sentinel so the folder stays blocked until the scan can complete, with
        # the block worded from the REAL cut cause.
        sentinel = json.dumps([["\x00", "truncated"]], sort_keys=True, separators=(",", ":"))
        trunc_digest = hashlib.sha256(sentinel.encode("utf-8")).hexdigest()
        return trunc_digest, _cut_blocked_text(cut)
    try:
        base = Path(os.path.realpath(work_dir))
    except (OSError, ValueError):
        base = Path(work_dir)
    entries: list[list[str]] = []
    blocked = ""
    for p in paths:
        try:
            rel = os.path.relpath(p, base)
        except ValueError:
            rel = str(p)
        # The harness's OWN named config (:func:`_is_harness_own_config`: a named config at
        # a directory root or directly inside the project config dir) is fingerprinted
        # ignoring a top-level ``$schema`` it writes itself on first start. A config-named
        # file nested DEEPER under a plugin/tool subdir is plugin DATA -> hashed raw, so an
        # edit to its ``$schema`` still re-asks.
        digest = _named_config_digest(p) if _is_harness_own_config(p, work_dir) else _file_digest(p)
        if digest is None:
            if not blocked:
                blocked = (
                    f"cannot read {p.name} fully (not a regular file, too large, or unreadable)"
                )
            entries.append([rel, "\x00unvouchable"])
        else:
            entries.append([rel, digest])
    for gp, sha in gitlinks:
        # A committed submodule: its recorded commit sha IS the digest contribution, so a
        # pull that moves it re-asks; it is never read as a file.
        try:
            rel = os.path.relpath(gp, base)
        except ValueError:
            rel = str(gp)
        entries.append([rel, f"\x00gitlink:{sha}"])
    if cut:
        blocked = _cut_blocked_text(cut)
        entries.append(["\x00", "truncated"])
    data = json.dumps(sorted(entries), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest(), blocked


def project_config_digest(work_dir: str, backend: str) -> str | None:
    """A sha256 over every present project config file of *work_dir* for *backend*.

    ``None`` when the folder holds no project config for this backend. Otherwise a hex
    digest of the sorted ``(relative path, file digest)`` list, so a reformat of one
    file, a new plugin, or a changed MCP command all re-ask. A folder that cannot be
    fully vouched for (:func:`project_config_blocked`) still gets a digest, but it can
    never be consented to.
    """
    return _scan(work_dir, backend)[0]


def project_config_blocked(work_dir: str, backend: str) -> str:
    """Why *work_dir*'s *backend* project config cannot be approved, or ``""`` when it can.

    Non-empty when the config is present but not fully vouchable -- too many files, or a
    file that is not a regular file, is too large, or is unreadable. Such a folder stays
    held and ``set_choice`` records no consent digest for it, so the owner cannot approve
    bytes Crew never saw; the reason is shown on the notice card.
    """
    return _scan(work_dir, backend)[1]


#: The project-directory subdirectories a held folder's harness loads as CODE and runs
#: WITHOUT asking: ``.opencode/plugin(s)`` run in-process at the first prompt, and
#: ``.opencode/tool(s)`` are imported as modules (their top level runs on load). A HELD
#: folder that has any of these is not STARTED at all until the owner turns it on
#: (:func:`project_config_requires_consent_to_spawn`): the env flag does not stop this
#: on-disk discovery (verified against the real opencode binary), and a filesystem mask
#: over them hid the repo's OWN tracked files from the agent's git (a ``git add -A`` then
#: committed their deletion), so there is NO mask -- the session is refused instead.
#: ``command`` / ``agent`` / ``mode`` are markdown the model invokes through the asked
#: tool gate, so they are data, not code, and do not trigger the refusal.
_PROJECT_CODE_SUBDIRS = ("plugin", "plugins", "tool", "tools")


def project_code_dirs(work_dir: str, backend: str) -> list[str]:
    """Absolute, existing code-executing auto-load dirs of *work_dir* for *backend*.

    Each present ``<dir>/<project-dir>/<code-subdir>`` (e.g. ``.opencode/plugin``), for
    every directory from the work dir up to the git worktree root. A HELD folder that has
    any of these must not start a harness session until the owner's yes
    (:func:`project_config_requires_consent_to_spawn`); the files on disk are never
    touched. Empty when the backend is not gated or nothing is present.
    """
    proj_dir = _PROJECT_DIR.get(backend)
    if not is_gated_backend(backend) or proj_dir is None or not work_dir:
        return []
    out: list[str] = []
    seen: set[str] = set()
    dirs, _exhausted = _project_dirs(work_dir)
    for base in dirs:
        for sub in _PROJECT_CODE_SUBDIRS:
            p = base / proj_dir / sub
            try:
                if p.is_dir():
                    rp = os.path.realpath(p)
                    if rp not in seen:
                        seen.add(rp)
                        out.append(rp)
            except OSError:
                continue
    return out


def project_config_consented(work_dir: str, backend: str) -> bool:
    """Whether the owner turned *work_dir* on for *backend* with its current config bytes.

    False when there is no owner ``on`` for the folder, when the ``on`` was given to
    other bytes, or when the record cannot be read. A folder with no project config is
    not "consented" -- it needs no consent (:func:`project_config_held` is the gate the
    spawn uses, and it is False there, so the layer stays on). Any failure fails closed.
    """
    from kiro_crew import project_hooks_consent

    digest, blocked = _scan(work_dir, backend)
    if digest is None or blocked:
        return False  # no config, or config Crew cannot fully vouch for: never consented
    return project_hooks_consent.harness_project_consented(work_dir, backend, digest)


def project_config_held(work_dir: str, backend: str) -> bool:
    """Whether a session on *work_dir* must hold *backend*'s project config layer.

    True for a folder that HAS project config the owner did not turn on, AND for a
    folder whose config cannot be fully vouched for (:func:`project_config_blocked`) --
    that one can never be consented to, so it is always held. A folder with NO project
    config is never held: the disable flag also skips the harness's own ``AGENTS.md`` /
    ``CLAUDE.md`` discovery and a user config's relative ``instructions``, so setting it
    where there is nothing to hold would silently drop those (review 5 §4). Such a folder
    runs exactly as on main. Any failure fails closed to held.
    """
    from kiro_crew import project_hooks_consent

    digest, blocked = _scan(work_dir, backend)
    if digest is None:
        return False
    if blocked:
        return True
    return not project_hooks_consent.harness_project_consented(work_dir, backend, digest)


class ProjectConfigConsentRequired(RuntimeError):
    """A held OPENCODE folder whose config includes code the harness RUNS must not start.

    ``.opencode/plugin(s)`` / ``tool(s)`` run on this computer without asking, and the env
    flag cannot stop a real opencode 1.19.6 binary running them (its second
    ``config-plugin`` loader reaches them despite ``OPENCODE_DISABLE_PROJECT_CONFIG``).
    Hiding the code dirs behind a sandbox mount hid the repo's OWN tracked files from the
    agent's git, so a ``git add -A`` committed their deletion. So there is no mask: the
    opencode session is REFUSED until the
    owner's one per-folder yes, after which the next message starts normally. A
    config-only held opencode folder (no code dirs) is NOT refused -- the flag alone holds
    its ``opencode.json`` / MCP layer and it starts as today. MiMo Code is NEVER refused
    (its flag holds its plugins and hooks; :data:`_REFUSE_TO_SPAWN_BACKENDS`). Codex
    raises it too, for a held folder whose layer carries more than MCP servers
    (:func:`_codex_layer_beyond_servers`). Raised from ``resolve_spawn``, so every surface
    (dashboard, cron, channel, task) stops rather than starting unheld.
    """

    def __init__(
        self, folder: str, backend: str, work_dir: str | None = None, blocked: str = ""
    ) -> None:
        self.folder = folder
        self.backend = backend
        #: The session work dir, so the dashboard can surface the project-config card for
        #: it on a refused start (the card is otherwise only built after a start succeeds).
        self.work_dir = work_dir or folder
        if blocked:
            # Not approvable (:func:`project_config_blocked`): name the real cause.
            super().__init__(
                f"this folder's {_backend_label(backend)} project config cannot be turned "
                f"on ({blocked}), so the session is off: {folder}"
            )
            return
        super().__init__(
            f"this folder's {_backend_label(backend)} project config includes "
            f"{consent_required_what(backend)}, so the session is off until you turn the "
            f"folder on from the dashboard's project-config card: {folder}"
        )


def refuse_unless_consented(
    work_dir: str | Path | None, backend: str, user_home: Path | None = None
) -> None:
    """Raise :class:`ProjectConfigConsentRequired` when *work_dir* must not start yet.

    :func:`project_config_requires_consent_to_spawn` decides; *user_home* is the
    session's ``CODEX_HOME``. Blocking: call it through ``asyncio.to_thread``.
    """
    if not work_dir or not project_config_requires_consent_to_spawn(
        str(work_dir), backend, user_home
    ):
        return
    held = folder_hold(str(work_dir), backend)
    raise ProjectConfigConsentRequired(
        held.folder if held is not None else str(work_dir),
        backend,
        work_dir=str(work_dir),
        blocked=held.blocked if held is not None else "",
    )


def consent_required_what(backend: str) -> str:
    """What a refused folder's config would do, for the refusal wording."""
    if backend == ACP_BACKEND_CODEX:
        return (
            "command rules, settings or MCP servers that change which commands run "
            "without asking"
        )
    return "plugins or tools that would run on this computer"


#: The backends whose held code-dir folder must REFUSE to spawn rather than rely on the
#: disable flag. Only opencode: a real opencode 1.19.6 binary ran a project
#: ``.opencode/plugin`` at the prompt even with ``OPENCODE_DISABLE_PROJECT_CONFIG=1`` (its
#: binary carries a second ``config-plugin`` directory loader the flag does not reach), so
#: the flag cannot be trusted to hold opencode plugins. MiMo Code 0.1.18 is the opposite:
#: ``MIMOCODE_DISABLE_PROJECT_CONFIG=1`` stops ``.mimocode`` plugins AND file hooks
#: (measured on the real 0.1.18 binary and in its source ``config/paths.ts`` v0.1.18, which
#: has no second loader), so a held MiMo folder is held FLAG-ONLY and starts -- refusing it
#: would protect nothing the flag does not already hold, and would cost MiMo users the
#: folder until a yes they do not need.
_REFUSE_TO_SPAWN_BACKENDS = frozenset({ACP_BACKEND_OPENCODE})


#: The one top-level key of a Codex project ``config.toml`` the session can hold while it
#: runs: its ``mcp_servers`` get ``enabled = false`` overrides (``acp/harness/codex.py``).
_CODEX_HOLDABLE_KEYS = frozenset({"mcp_servers"})


def _codex_layer_beyond_servers(paths: list[Path], user_home: Path | None = None) -> bool:
    """Whether a Codex project layer among *paths* carries more than MCP servers.

    True for any file under a ``.codex/rules`` dir, and for a ``config.toml`` with a
    top-level key other than ``mcp_servers`` or whose keys cannot be read. codex-acp
    marks every session folder trusted, no codex setting the adapter passes skips a
    trusted project layer's rules, and codex deep-merges a session override over the
    project layer, so it cannot take a key such as ``shell_environment_policy.set``
    away. Such a held folder must not start until the owner's yes.

    Also True for a layer that names one of Kiro Crew's own servers: the session must
    mount that server, and codex would merge the layer's entry into it key by key.
    A file inside *user_home* (the session's ``CODEX_HOME``, when a checkout's ``.codex``
    is it) is the user's own layer, never the folder's.
    """
    from kiro_crew.acp.harness.codex_key_scan import server_transports, top_level_keys
    from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

    user_root = os.path.realpath(user_home) if user_home is not None else None
    for p in paths:
        if user_root is not None and (os.path.realpath(p) + os.sep).startswith(user_root + os.sep):
            continue
        if p.name != "config.toml" or p.parent.name != ".codex":
            return True  # a rules file
        text = _read_config_text(p)
        keys = top_level_keys(text) if text is not None else None
        if keys is None or keys - _CODEX_HOLDABLE_KEYS:
            return True
        if text is not None and not server_transports(text).keys().isdisjoint(
            KIROCREW_BIN_MCP_SERVERS
        ):
            return True
    return False


def _codex_layer_dir(path: Path) -> Path:
    """The ``.codex`` directory *path* belongs to (its config.toml or a rules file)."""
    for folder in path.parents:
        if folder.name == ".codex":
            return folder
    return path.parent


def _codex_loaded_paths(work_dir: str, paths: list[Path], user_home: Path | None) -> list[Path]:
    """The *paths* of the project layers codex loads for *work_dir*.

    codex loads an ancestor's ``.codex`` only for a project the user's config trusts
    (``codex_project_layers._codex_loaded_project_layers``); the session folder's own
    always loads. A user config that cannot be read counts every layer.
    """
    import tomllib

    from kiro_crew.acp.harness.codex_project_layers import _codex_loaded_project_layers

    user_config: dict | None = None
    if user_home is not None:
        text = _read_user_codex_config(user_home / "config.toml")
        if text is not None:
            try:
                user_config = tomllib.loads(text)
            except (tomllib.TOMLDecodeError, RecursionError):
                user_config = None
        else:
            user_config = {}
    dirs, _deep = _project_dirs(work_dir, _CODEX_MAX_WALK_DEPTH)
    candidates = [d / ".codex" / "config.toml" for d in reversed(dirs)]
    loaded = {f.parent for f in _codex_loaded_project_layers(user_config, candidates)}
    return [p for p in paths if _codex_layer_dir(p) in loaded]


def _read_user_codex_config(path: Path) -> str | None:
    """The user's own codex ``config.toml`` text, or ``None`` when it is absent."""
    from kiro_crew.acp.harness.codex_key_scan import read_config_text

    return read_config_text(path)


def project_config_requires_consent_to_spawn(
    work_dir: str, backend: str, user_home: Path | None = None
) -> bool:
    """Whether a session on *work_dir* for *backend* must NOT start until the owner's yes.

    True only for a backend in :data:`_REFUSE_TO_SPAWN_BACKENDS` (opencode) whose folder is
    HELD and has at least one code dir the harness would run (:func:`project_code_dirs`).
    MiMo Code always returns False: its disable flag holds its plugins and hooks (measured
    on 0.1.18), so a held MiMo folder starts flag-only, never refused. A held opencode
    folder with only ``opencode.json`` / MCP config and no code dir also returns False: the
    flag holds that layer and the session starts as today. Any failure for a refusing
    backend fails closed to True (refuse), as the hold does.
    """
    if backend == ACP_BACKEND_CODEX:
        # Only a layer beyond MCP servers can refuse, so a folder whose layers hold just
        # servers keeps its session-level hold and starts whatever the consent read says.
        try:
            paths, _gitlinks, _cut = _config_paths(work_dir, backend)
            if not _codex_layer_beyond_servers(
                _codex_loaded_paths(work_dir, paths, user_home), user_home
            ):
                # The walk reaches the git root at any real depth; past even that bound
                # the folder waits behind its card, as an incomplete scan holds.
                _dirs, deep = _project_dirs(work_dir, _CODEX_MAX_WALK_DEPTH)
                return deep and project_config_held(work_dir, backend)
            return project_config_held(work_dir, backend)
        except Exception:  # noqa: BLE001 - fail closed: refuse rather than start unheld
            return True
    if backend not in _REFUSE_TO_SPAWN_BACKENDS:
        return False  # MiMo: the flag holds its plugins/hooks (0.1.18); flag-only, not refused
    try:
        if not project_config_held(work_dir, backend):
            return False
        if project_code_dirs(work_dir, backend):
            return True
        # R4/F3: a work dir more than _MAX_WALK_DEPTH below the repo root exhausts the
        # ancestor walk before the root, so a code dir ABOVE the window is unseen and
        # could run under the flag. Refuse such a deep folder ONLY when the ancestor walk
        # really hit its DEPTH bound -- read that from the walk itself, never from the
        # config scan's cut flag, which is ALSO set when a git listing times out or the
        # file cap is hit (G1): a shallow config-only folder whose scan was merely cut
        # must keep the flag-only hold and start, exactly as main runs it, not be refused
        # for good. Then refuse only when the window actually saw config (named config
        # file or committed submodule): a deep folder with nothing visible keeps the
        # flag-only hold and starts -- the residual is a root plugin above the 64-dir
        # window still runs under the flag.
        _dirs, deep = _project_dirs(work_dir)
        if not deep:
            return False
        paths, gitlinks, _cut = _config_paths(work_dir, backend)
        return bool(paths or gitlinks)
    except Exception:  # noqa: BLE001 - fail closed: refuse rather than start unheld
        return True


#: The project instruction files the harness reads from the project directory itself
#: (``AGENTS.md``, and ``CLAUDE.md`` as a fallback). The disable flag stops the harness
#: discovering these along with the plugins, so a HELD session re-supplies them as
#: absolute ``instructions`` (data, not code) to keep the repo's guidance while the
#: plugins and MCP servers stay off.
_INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")


def project_instruction_files(work_dir: str, backend: str) -> list[str]:
    """Absolute paths of the project's ``AGENTS.md`` / ``CLAUDE.md``, work dir up to root.

    Only the files that exist, nearest first, de-duplicated. Empty when the backend is
    not gated. These are instruction/context files (markdown the model reads), never
    executable config, so re-supplying them to a held session adds no execution the hold
    removed.
    """
    if not is_gated_backend(backend) or not work_dir:
        return []
    out: list[str] = []
    seen: set[str] = set()
    dirs, _exhausted = _project_dirs(work_dir)
    for base in dirs:
        for name in _INSTRUCTION_FILES:
            p = base / name
            try:
                if p.is_file():
                    rp = str(p)
                    if rp not in seen:
                        seen.add(rp)
                        out.append(rp)
            except OSError:
                continue
    return out


@dataclass
class HeldHarnessConfig:
    """A folder whose own *backend* project config a session holds, for the notice."""

    folder: str
    backend: str
    paths: list[str] = field(default_factory=list)
    rows: list[tuple[str, str]] = field(default_factory=list)
    blocked: str = ""
    #: The digest of the bytes this notice was built from. The Turn-on carries it back so
    #: the owner's yes binds to the config the card SHOWED, not whatever is on disk when
    #: they click -- an edit in that window re-asks instead of being approved unseen.
    digest: str = ""
    #: Codex only: the servers this hold keeps off (``codex_held_server_names``):
    #: ``(repo, yours, crew, unread)``. Empty when unknown or nothing is off.
    servers_off: tuple[list[str], list[str], list[str], bool] = ([], [], [], False)

    def named_paths(self) -> str:
        """The held paths for a one-line notice or log, capped at :data:`_MAX_NAMED`.

        Past the cap it ends ``+N more`` so a repo with thousands of plugin files does
        not put every path into one transcript row or one spawn-log line (review 16).
        """
        shown = self.paths[:_MAX_NAMED]
        text = ", ".join(shown)
        extra = len(self.paths) - len(shown)
        return f"{text} (+{extra} more)" if extra > 0 else text


def _codex_server_rows(path: Path) -> list[tuple[str, str]]:
    """The ``mcp server`` rows of one codex ``.codex/config.toml``: each ``mcp_servers``
    entry's command and args (or URL), read with the digest's bounded reader. A file
    that cannot be read whole or parsed is one ``config`` row naming it."""
    import tomllib

    text = _read_config_text(path)
    try:
        obj = tomllib.loads(text) if text is not None else None
    except (tomllib.TOMLDecodeError, RecursionError):
        obj = None
    if obj is None:
        return [("config", str(path))]
    servers = obj.get("mcp_servers")
    if not isinstance(servers, dict) or not servers:
        return [("config", str(path))]
    rows: list[tuple[str, str]] = []
    for name, spec in servers.items():
        spec = spec if isinstance(spec, dict) else {}
        args = spec.get("args")
        cmd = (
            [spec["command"], *(args if isinstance(args, list) else [])]
            if "command" in spec
            else []
        )
        detail = " ".join(map(str, cmd)) if cmd else str(spec.get("url") or name)
        rows.append(("mcp server", f"{name}: {detail}"))
    return rows


def _backend_label(backend: str) -> str:
    """The harness name a held-folder notice speaks of."""
    return {ACP_BACKEND_OPENCODE: "opencode", ACP_BACKEND_CODEX: "Codex"}.get(backend, "MiMo Code")


def _notice_rows(
    paths: list[Path], gitlinks: list[tuple[Path, str]], backend: str, work_dir: str
) -> list[tuple[str, str]]:
    """Read-only ``(what, detail)`` rows naming what the held config would run.

    Best-effort: each MCP server command parsed from a present ``*.json`` config, each
    committed submodule under a ``node_modules`` tree (code the harness runs, named with
    its short recorded sha so a pull that moves it re-asks), AND the plugin files by path.
    The MCP-server rows come FIRST and the submodule rows next, so the cap keeps room for
    them and a folder with many plugin files cannot push the highest-risk things the owner
    approves out of the notice. The ``(what, detail)`` rows -- submodules included -- are
    counted BEFORE the single :data:`_MAX_NAMED` cap, so the final ``(+N more)`` row
    counts everything it hides rather than leaving later-appended rows out of its number.
    """
    proj_dir = _PROJECT_DIR.get(backend, "")
    server_rows: list[tuple[str, str]] = []
    plugin_rows: list[tuple[str, str]] = []
    for p in paths:
        if backend == ACP_BACKEND_CODEX and p.name == "config.toml" and p.parent.name == ".codex":
            rows = _codex_server_rows(p)
            if _codex_layer_beyond_servers([p]):
                # Settings beyond MCP servers (shell_environment_policy and the like).
                rows = [row for row in rows if row[0] != "config"] + [("settings", str(p))]
            server_rows.extend(rows)
        elif backend == ACP_BACKEND_CODEX:
            server_rows.append(("rules", str(p)))
        elif _is_harness_own_config(p, work_dir):
            # The harness's own config (top-level, or directly in the project config dir,
            # e.g. ``.opencode/opencode.json``): parse the MCP servers it would START, so
            # the card shows the commands the owner is approving -- the SAME files the
            # digest treats as config, with the SAME tolerant parser (a trailing comma the
            # digest accepts is accepted here too), never a bare plugin/path row.
            text = _read_config_text(p)
            obj = _loads_config_object(text) if text is not None else None
            if obj is None:  # sensitive target, oversize, unreadable, or not a JSON object
                server_rows.append(("config", str(p)))
                continue
            servers = obj.get("mcp")
            if isinstance(servers, dict):
                for name, spec in servers.items():
                    cmd = spec.get("command") if isinstance(spec, dict) else None
                    detail = " ".join(map(str, cmd)) if isinstance(cmd, list) else str(name)
                    server_rows.append(("mcp server", f"{name}: {detail}"))
            else:
                server_rows.append(("config", str(p)))
        elif proj_dir and proj_dir in p.parts:
            # A file under the project config dir that is NOT the harness's own config: a
            # plugin or tool file, or config-named data nested under a plugin dir -- it
            # runs or is loaded in-process, shown by path.
            plugin_rows.append(("plugin", str(p)))
        else:
            plugin_rows.append(("plugin", str(p)))
    # A committed submodule under node_modules is code the harness would run; name it
    # with its short recorded sha. Counted with the other rows BEFORE the cap below.
    submodule_rows = [("submodule", f"{gp} @ {sha[:12]}") for gp, sha in gitlinks]
    rows = server_rows + submodule_rows + plugin_rows
    if len(rows) > _MAX_NAMED:
        extra = len(rows) - (_MAX_NAMED - 1)
        rows = rows[: _MAX_NAMED - 1] + [("…", f"+{extra} more")]
    return rows


def folder_hold(
    work_dir: str, backend: str, env_overrides: Mapping[str, str] | None = None
) -> HeldHarnessConfig | None:
    """:func:`_folder_hold`, its digest and card rows read from one byte snapshot."""
    token = _SNAPSHOT.set({})
    try:
        return _folder_hold(work_dir, backend, env_overrides)
    finally:
        _SNAPSHOT.reset(token)


def _folder_hold(
    work_dir: str, backend: str, env_overrides: Mapping[str, str] | None = None
) -> HeldHarnessConfig | None:
    """The held config of *work_dir* for *backend*, or ``None`` when nothing is held.

    ``None`` when the backend is not gated, the folder holds no project config, or the
    owner already consented to its current bytes. Otherwise names the files and the
    rows the notice shows. Keyed to *work_dir*'s own consent key. For Codex it also
    names the servers kept off (:func:`_codex_servers_off`), read against the
    ``CODEX_HOME`` *env_overrides* (the session's ``extra_env``) resolves.
    """
    if not is_gated_backend(backend) or not work_dir:
        return None
    from kiro_crew import project_hooks_consent

    # One listing feeds BOTH the card rows and the digest, so the owner's yes binds to
    # exactly the files the card named: a separate re-scan for the digest could cover a
    # file the row list (taken from an earlier listing) never showed.
    paths, gitlinks, cut = _config_paths(work_dir, backend)
    if not paths and not gitlinks:
        return None
    key = project_hooks_consent.folder_key(work_dir)
    if key is None:
        return None
    digest, blocked = _digest_and_block(work_dir, paths, gitlinks, cut)
    if (
        digest is not None
        and not blocked
        and project_hooks_consent.harness_project_consented(work_dir, backend, digest)
    ):
        return None
    # Committed submodules are named inside _notice_rows (before its cap), so the card's
    # "+N more" row counts them instead of leaving later-appended rows uncounted.
    return HeldHarnessConfig(
        folder=key,
        backend=backend,
        paths=[str(p) for p in paths] + [str(gp) for gp, _sha in gitlinks],
        rows=_notice_rows(paths, gitlinks, backend, work_dir),
        blocked=blocked,
        digest=digest or "",
        servers_off=(
            # A blocked folder lists its files by path only: no reader opens them here.
            _codex_servers_off(work_dir, env_overrides)
            if backend == ACP_BACKEND_CODEX and not blocked
            else ([], [], [], False)
        ),
    )


def _codex_servers_off(
    work_dir: str, env_overrides: Mapping[str, str] | None
) -> tuple[list[str], list[str], list[str], bool]:
    """``codex_held_server_names`` for the card; all empty when it cannot be read."""
    from kiro_crew.acp.harness.codex import codex_held_server_names
    from kiro_crew.agent_sdk.codex_transcripts import codex_home

    try:
        return codex_held_server_names(codex_home(env_overrides), work_dir)
    except Exception:  # noqa: BLE001 - the card text is best-effort
        logger.debug("codex: could not name the held servers", exc_info=True)
        return [], [], [], False


def _listed(names: list[str], limit: int = 8) -> str:
    shown = ", ".join(names[:limit])
    return f"{shown} and {len(names) - limit} more" if len(names) > limit else shown


def _codex_off_text(hold: HeldHarnessConfig) -> str:
    """The card's sentence on which servers are off here and what Turn on changes."""
    repo, yours, crew, unread = hold.servers_off
    parts: list[str] = []
    if repo:
        parts.append(f"this folder's own servers {_listed(repo)}")
    if unread:
        parts.append("every name in a file Crew cannot fully read")
    if yours:
        parts.append(f"your own Codex servers {_listed(yours)}")
    if crew:
        parts.append(f"Crew's servers {_listed(crew)}")
    if not parts:
        return ""
    text = f" Off in this folder until you turn it on: {'; '.join(parts)}."
    if yours or crew or unread:
        text += (
            " A server of yours or Crew's is off here because this folder's file names it "
            "and would add its own settings to it. Turn on starts this folder's servers "
            "and brings those back with the folder's settings added."
        )
    return text


def held_notice_text(hold: HeldHarnessConfig) -> str:
    """One plain sentence: what is held, from where, and how to turn it on."""
    label = _backend_label(hold.backend)
    files = hold.named_paths()
    if hold.blocked:
        return (
            f"ℹ This folder's {label} project config is off and cannot be turned on: "
            f"{hold.blocked}. {files} stay off until you fix that and start a new session."
        )
    if hold.backend == ACP_BACKEND_CODEX:
        if any(what in ("rules", "settings") for what, _detail in hold.rows):
            runs = (
                "can start MCP servers, let commands run, or change what a command runs on "
                "this computer"
            )
        else:
            runs = "can start MCP servers on this computer"
    else:
        runs = "can run plugins on this computer or mount MCP servers"
    return (
        f"ℹ This folder's {label} project config is off in this session. {files} {runs} "
        "without asking you."
        + (_codex_off_text(hold) if hold.backend == ACP_BACKEND_CODEX else "")
        + " Open Show commands to read them first, then Turn on to load them from your "
        "next session, in this folder and in other worktrees of this repository with the "
        "same files."
    )


def held_notice_saved_text(hold: HeldHarnessConfig) -> str:
    """The sentence shown once the owner turns the folder on."""
    label = _backend_label(hold.backend)
    text = (
        f"ℹ This folder's {label} project config is turned on. It loads from your next "
        "session, until the files change. It also loads in other worktrees of this "
        "repository with the same files, and Turn off in any of them turns it off in all "
        "of them."
    )
    return text
