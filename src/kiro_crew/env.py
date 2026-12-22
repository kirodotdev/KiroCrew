"""Shared environment helpers for subprocess spawning."""

from __future__ import annotations

import functools
import getpass
import json
import logging
import ntpath
import os
import shutil
import stat
import string
import subprocess
import sys
import sysconfig
import threading
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import Any

from kiro_crew import env_node_pins, env_node_windows, env_own_kirocrew, env_wsl, platform_compat
from kiro_crew.config.paths import data_home
from kiro_crew.env_krb5_keyring import (  # noqa: F401  (re-exported from env)
    KRB5_KEYRING_REMEDY,
    _warn_keyring_ccache_once,
    krb5_keyring_ccache,
)
from kiro_crew.env_mise import _mise_bin, _pin_mise_dirs
from kiro_crew.subprocess_utf8 import UTF8_TEXT

# ``uv`` is a declared dependency shipped as a wheel (``setup.cfg``), so this
# import normally succeeds. An install repackaged without the wheel must still
# import this module — a missing uv is something :func:`resolve_uv` REPORTS, never
# an ImportError at load — so it is the optional-dependency form of
# `top-level-imports`. Tests patch this name to model the wheel being present,
# absent, or broken.
try:
    import uv as _uv_package
except ImportError:  # pragma: no cover - only on a repackaged install
    _uv_package = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# Common directories where MCP server binaries may be installed.
# Order matters — earlier entries take precedence. ``{mise_data}`` resolves to each
# of :func:`mise_data_dirs`, so a relocated mise data dir (``MISE_DATA_DIR`` /
# ``XDG_DATA_HOME``) keeps its shims ahead of the per-version install bins that
# :func:`node_all_bin_dirs` appends after this list — the shim honours the
# project's version pin, the raw install bin does not.
_EXTRA_PATH_DIRS = (
    "{home}/.local/bin",
    "{home}/.toolbox/bin",
    "{home}/.npm-packages/bin",
    "{mise_data}/shims",
    "{home}/.volta/bin",
    "/opt/homebrew/bin",  # Apple Silicon Homebrew node / global npm bins
    "/usr/local/bin",  # Intel Homebrew + pkg-installer symlink dir
    # Linuxbrew's default prefix, then its per-user one. A terminal gets them
    # from ``brew shellenv``; a gateway started as a service does not.
    "/home/linuxbrew/.linuxbrew/bin",
    "{home}/.linuxbrew/bin",
    # n's node dir is also its ``npm i -g`` bin, so a global adapter lands here.
    # Last, so a ``node`` the Homebrew dirs above already resolve keeps winning.
    "{home}/n/bin",
    "{home}/.n/bin",
)


# --- extending the MCP binary search path -------------------------------------
#
# ``_EXTRA_PATH_DIRS`` is a fixed set of guesses and can never be complete. A
# launcher installed outside it is invisible to every consumer of the search path
# (the MCP probe, the agent-config resolver, gatewayd's rewriter), so a server
# declared by bare name never launches and the session silently lacks its tools.
#
# Two sources extend it, both merged in :func:`mcp_search_path`, the one path all
# three consumers resolve against:
#
# * ``mcp.extra_path_dirs`` in the config -- an operator on one host.
# * :func:`register_mcp_path_dirs` -- a packaged build or embedding runtime with no
#   per-user config file.
#
# Both pass the absolute-only :func:`_validated_bin_dir` gate and rank ahead of the
# built-in guesses: a directory somebody named explicitly is more specific. A
# spec's own ``env.PATH`` still outranks everything.
#
# The contribution reaches resolution only, never :func:`spec_env_path` (whose
# result :func:`emit_env` persists into config files) and never
# :func:`augmented_path`; :func:`mcp_search_path` argues both exclusions.
#
# Exception 1, gatewayd: :func:`mcp_runtime_path` puts these dirs on the DAEMON's
# PATH, which every pooled backend inherits. A wrapper resolved out of a
# contributed dir ``exec``s a bare tool name against the CHILD's PATH, so
# resolution alone would exit rc=127. :func:`mcp_runtime_path` wraps
# :func:`augmented_path` rather than altering it, and nothing is persisted.
# gatewayd composes no platform, so its own registry is empty: the manager hands
# it the gateway's under :data:`REGISTERED_PATH_DIRS_ENV`, and gatewayd appends
# them (:func:`adopt_registered_path_dirs`) after a backend's declared ``env.PATH``.
# Exception 2, the agent child (kiro-cli): see :func:`append_mcp_path_dirs`.
# A script or command cron child gets the same PATH as the agent child
# (``cron_script_child_env._clean_cron_env``).
#
# Liveness: resolution callers read the current snapshot on every call. The
# daemon's PATH is fixed when ``manager._spawn_once`` spawns it, and an ADOPTED
# survivor never gets a new one (``manager``'s adoption gates compare the
# target-stem map and code fingerprint, not PATH), hence ``restart=True`` on
# ``mcp.extra_path_dirs``. A cold backend whose spec declares its own PATH does see
# an edit live: ``gatewayd._acquire_backend`` composes it through
# :func:`mcp_search_path` after ``_declared_env_pairs`` calls
# ``KiroCrewConfig.load``, which re-pushes the snapshot.
#
# The loader PUSHES the config value here (:func:`publish_config_path_dirs`, from
# ``KiroCrewConfig.load``) instead of this module reading it, because
# :func:`mcp_search_path` runs on the event loop (``probe_server``, the
# agent-config resolver) and must do no IO.
_registered_path_dirs: tuple[str, ...] = ()
_config_path_dirs: object = ()
_path_dirs_lock = threading.Lock()

#: Rejected operator-supplied bin dirs already logged, so a per-spawn call site
#: does not re-log the same bad entry on every subprocess launch. Bounded by the
#: number of distinct bad values an operator authored.
_warned_bad_bin_dirs: set[str] = set()


def _warn_rejected_bin_dir(raw: object, source: str) -> None:
    """Log a rejected bin dir once per distinct value.

    Silently dropping it would reproduce the failure this seam exists to fix:
    a directory that looks configured but contributes nothing, with no trace.
    """
    key = f"{source}\0{raw!r}"
    if key in _warned_bad_bin_dirs:
        return
    _warned_bad_bin_dirs.add(key)
    logger.warning(
        "%s: ignoring %r — expected a single absolute directory path",
        source,
        raw,
    )


def _validated_bin_dirs(values: object, source: str) -> list[str]:
    """Validate an operator-supplied LIST of bin directories, dropping bad ones.

    ``~`` is expanded (:func:`os.path.expanduser`), then each entry passes
    :func:`_validated_bin_dir`: one absolute directory, no path separator, no NUL.
    A bad entry is dropped, not fatal, so one typo cannot cost the other entries.

    A ``~otheruser`` prefix makes ``expanduser`` query ``pwd.getpwnam`` / the SAM
    database synchronously, which can block on an LDAP/SSSD/AD host. The live
    ``.env`` PATH hot-reload runs on the event loop, so it expands OFF the loop first
    (:func:`extend_process_path`, ``config.live.ConfigWatch._cycle``).

    *values* is ``object`` because both sources are hand-edited and may not parse as
    a list of strings.
    """
    if not isinstance(values, (list, tuple)):
        if values not in (None, ""):
            _warn_rejected_bin_dir(values, source)
        return []
    out: list[str] = []
    for raw in values:
        entry = _validated_bin_dir(os.path.expanduser(raw)) if isinstance(raw, str) else None
        if entry is None:
            _warn_rejected_bin_dir(raw, source)
            continue
        out.append(entry)
    return out


def register_mcp_path_dirs(*dirs: str) -> tuple[str, ...]:
    """Contribute directories to the MCP binary search path. Returns the accepted ones.

    For a downstream build or embedding host that has no per-user config file.
    Call it at startup; the registry is read on every resolution, so a later
    registration still takes effect.

    Entries are validated (:func:`_validated_bin_dirs`) and deduped, so repeating a
    call is a no-op. Registration order is precedence order, and the registry ranks
    behind ``mcp.extra_path_dirs``: a host setting outranks a distribution default.
    """
    global _registered_path_dirs
    accepted = _validated_bin_dirs(list(dirs), "register_mcp_path_dirs")
    with _path_dirs_lock:
        merged = _dedup_dirs([*_registered_path_dirs, *accepted])
        _registered_path_dirs = tuple(merged)
    return tuple(accepted)


#: The env key gatewayd is handed this process's :func:`register_mcp_path_dirs`
#: registry under, joined with :data:`os.pathsep`.
REGISTERED_PATH_DIRS_ENV = "KIROCREW_MCP_REGISTERED_PATH_DIRS"


def hand_registered_path_dirs(env: MutableMapping[str, str]) -> None:
    """Set :data:`REGISTERED_PATH_DIRS_ENV` in a gatewayd spawn *env* to this registry.

    gatewayd composes no platform, so a backend whose spec declares ``env.PATH``
    would miss these dirs (:func:`adopt_registered_path_dirs`). An inherited value
    is dropped, and nothing is set when the registry is empty. A validated entry
    holds no path separator, so the join round-trips.
    """
    env.pop(REGISTERED_PATH_DIRS_ENV, None)
    if _registered_path_dirs:
        env[REGISTERED_PATH_DIRS_ENV] = os.pathsep.join(_registered_path_dirs)


#: The registered dirs gatewayd was handed (:func:`adopt_registered_path_dirs`).
_handed_path_dirs: tuple[str, ...] = ()


def adopt_registered_path_dirs(value: str | None) -> None:
    """Keep the registered dirs gatewayd was handed (gatewayd only).

    :func:`mcp_search_path` appends them after every entry it composed, so they
    reorder nothing and only supply names found nowhere else. The entries are
    validated again, as any registration is.
    """
    global _handed_path_dirs
    if value:
        accepted = _validated_bin_dirs(value.split(os.pathsep), REGISTERED_PATH_DIRS_ENV)
        _handed_path_dirs = tuple(_dedup_dirs(accepted))


def publish_config_path_dirs(values: object) -> None:
    """Record ``mcp.extra_path_dirs`` for :func:`augmented_path` to merge.

    Called by ``KiroCrewConfig.load`` on every load (see the section comment for
    why the config is pushed). Stores the value as authored and validates it at
    use, so a load costs one tuple assignment and a malformed value is rejected,
    with a warning, at use. Thread-safe; a load with no setting clears the snapshot.
    """
    global _config_path_dirs
    # Copied to a tuple so a caller mutating its list afterwards cannot mutate
    # the search path; a non-sequence is kept as-is for _validated_bin_dirs to
    # reject and report.
    snapshot: object = tuple(values) if isinstance(values, (list, tuple)) else values
    with _path_dirs_lock:
        _config_path_dirs = snapshot


def _extra_mcp_path_dirs() -> list[str]:
    """Operator/downstream-contributed MCP bin dirs, highest precedence first.

    Pure: no IO and no config read, so it is safe on the event loop (the MCP
    probe and the agent-config resolver both reach it from there). Validation of
    the config-supplied entries happens here rather than at publish time because
    it is string-only work.
    """
    return [
        *_validated_bin_dirs(_config_path_dirs, "mcp.extra_path_dirs"),
        *_registered_path_dirs,
    ]


def prepare_env_path_additions(value: str) -> tuple[str, ...]:
    """Expand and validate a ``.env`` ``PATH`` line into absolute dirs to ADD.

    The part of :func:`extend_process_path` that does not touch ``os.environ``.
    Entries pass :func:`_validated_bin_dirs` (``~`` expands; a relative or
    unexpanded entry such as ``$HOME/bin`` is dropped with a warning), then are
    deduped in declared order.

    Split out because a ``~otheruser`` lookup can block on a directory service:
    ``config.live.ConfigWatch._cycle`` runs this in a worker thread and hands the
    result to :func:`extend_process_path`, leaving only the ``os.environ`` write
    on the loop.
    """
    wanted = [entry for entry in value.split(os.pathsep) if entry.strip()]
    return tuple(_dedup_dirs(_validated_bin_dirs(wanted, ".env PATH")))


def extend_process_path(value: str, *, prepared: tuple[str, ...] | None = None) -> None:
    """Append the directories of a data-home ``.env`` ``PATH`` line to this process's ``PATH``.

    The ``.env`` loader seeds with ``setdefault`` and a process always has a
    ``PATH``, so this key needs its own rule: the line names directories to ADD
    (validated by :func:`prepare_env_path_additions`), appended behind the existing
    ``PATH`` so they can add a launcher but never shadow a system tool. The
    existing string is kept byte for byte and held entries are skipped, so
    repeated loads do not grow it.

    *prepared* is :func:`prepare_env_path_additions` over this same *value*, run
    off the event loop by the caller; when omitted the expansion runs inline.

    Nothing else about the environment widens. An agent child still receives its
    environment through the launch tail's scrub, and the terminal completion
    probe still filters this ``PATH`` through its ownership check.
    """
    additions = prepare_env_path_additions(value) if prepared is None else prepared
    current = os.environ.get("PATH") or os.defpath
    held = _dedup_dirs(current.split(os.pathsep))
    merged = _dedup_dirs([*held, *additions])
    if len(merged) > len(held):
        os.environ["PATH"] = os.pathsep.join([current, *merged[len(held) :]])


# --- node build toolchain -----------------------------------------------------

# nvm's roots, both layouts: ``~/.nvm``, then the XDG root its installer picks
# when ``XDG_CONFIG_HOME`` is set (:func:`_xdg_config_dir`). ``~/.nvm`` comes
# first, so a host holding both roots searches it first. The one list every nvm
# lookup derives from: the version globs below, :func:`nvm_dirs` (the root that
# holds ``nvm.sh``) and :func:`nvm_version_bin_dirs`.
_NVM_ROOTS = ("{home}/.nvm", "{xdg_config}/nvm")
_NVM_VERSION_GLOBS = tuple(f"{root}/versions/node/*/bin" for root in _NVM_ROOTS)

# Per-version dirs a Node version manager installs ``node``/``npm`` into. Kept
# apart from the broad ``_EXTRA_PATH_DIRS``: build callers prepend these to a
# PINNED PATH, which the broad list would defeat. Each match is kept only if it
# holds an executable ``node``, so absent layouts cost nothing.
_NODE_MANAGER_GLOBS = (
    # mise: the manager ``install.sh --mise`` and ``ensure-node.sh`` use.
    "{mise_data}/installs/node/*/bin",
    "{home}/.asdf/installs/nodejs/*/bin",
    *_NVM_VERSION_GLOBS,
    # fnm: XDG default, legacy ``~/.fnm``, and the Apple data dir it uses on macOS.
    "{home}/.local/share/fnm/node-versions/*/installation/bin",
    "{home}/.fnm/node-versions/*/installation/bin",
    "{home}/Library/Application Support/fnm/node-versions/*/installation/bin",
    "{home}/.fnm/node-versions/*/bin",
)
# mise's Windows Node keeps ``node.exe`` in the version folder itself, no ``bin``;
# scanned on Windows only, beside mise's glob above (:func:`_per_mise_root`).
_MISE_WINDOWS_GLOBS = ("{mise_data}/installs/node/*",)
# Shim / single-dir managers. Each is also in ``_EXTRA_PATH_DIRS`` on purpose;
# if a manager moves its shim dir, edit BOTH lists.
_NODE_MANAGER_DIRS = (
    "{mise_data}/shims",
    "{home}/.volta/bin",
    "{home}/n/bin",
    # A common N_PREFIX="$HOME/.n" layout. Static because the gateway is a
    # non-login process and does not inherit N_PREFIX from the shell rc.
    "{home}/.n/bin",
)
# Windows default roots for these managers: :mod:`kiro_crew.env_node_windows`.
# Hand-unpacked nodejs.org trees. Only ``bin`` dirs of a Node-only tree belong
# here: entries are PREPENDED to the pinned build PATH, where a general bin dir
# would shadow the system tools pinning exists to guarantee.
_NODE_TREE_DIRS = (
    "{home}/.local/node/bin",
    "{home}/.local/share/node/bin",
)
# Where ``ensure-node.sh`` unpacks the glibc-2.17 build. Relative to
# ``data_home()``, resolved apart from the ``$HOME`` templates because that call
# can fail (see :func:`node_bin_dirs`).
_NODE_TREE_DATA_HOME_DIRS = ("node-glibc217/bin",)
# Marker ``ensure-node.sh`` writes with the bin dir it resolved; the Makefile
# reads it too, so Python and make agree on one answer.
_NODE_BIN_DIR_MARKER = "node-bin-dir"
# Operator override: an absolute node bin dir for layouts none of the above cover.
_NODE_BIN_DIR_ENV = "KIROCREW_NODE_BIN_DIR"


def mise_data_dirs(home: str, pinned_home: str | None = None) -> tuple[str, ...]:
    """mise's data dirs, in search order, honouring ``MISE_DATA_DIR`` then ``XDG_DATA_HOME``.

    Either one names the only dir. Without both it is ``~/.local/share/mise``; on
    Windows ``%LOCALAPPDATA%\\mise``, then ``~/.local/share/mise``, which mise used
    there until 2024. ``%LOCALAPPDATA%`` comes from :func:`env_node_windows.roots`:
    any *pinned_home* uses that home's ``AppData\\Local``, as does a value holding
    ``os.pathsep`` or NUL, which would split a PATH entry.
    """
    explicit = os.environ.get("MISE_DATA_DIR")
    if explicit:
        return (explicit,)
    xdg = os.environ.get("XDG_DATA_HOME")
    base = xdg if xdg else os.path.join(home, ".local", "share")
    if xdg or not platform_compat.IS_WINDOWS:
        return (os.path.join(base, "mise"),)
    local = env_node_windows.roots(home, pinned_home)["localappdata"]
    if os.pathsep in local or "\0" in local:
        local = os.path.join(home, "AppData", "Local")
    return (os.path.join(local, "mise"), os.path.join(base, "mise"))


def mise_data_dir(home: str, pinned_home: str | None = None) -> str:
    """mise's data dir: the first of :func:`mise_data_dirs`."""
    return mise_data_dirs(home, pinned_home)[0]


def _per_mise_root(templates: Sequence[str], mise_roots: Sequence[str]) -> list[tuple[str, str]]:
    """Each of *templates* with the mise root to format it with (``""`` for none).

    A ``{mise_data}`` template comes once per root. Those templates move together
    to the first one's place, each root taking all of them before the next, so an
    earlier root wins for every layout.
    """
    mise = [
        t for t in templates if "mise_data" in {f for _, f, _, _ in string.Formatter().parse(t)}
    ]
    out: list[tuple[str, str]] = []
    for t in templates:
        if t not in mise:
            out.append((t, ""))
        elif t == mise[0]:
            out.extend((m, root) for root in mise_roots for m in mise)
    return out


def _windows_globs(home: str, pinned_home: str | None = None) -> tuple[str, ...]:
    """The Windows-only version globs, mise's then :mod:`env_node_windows`'s; none elsewhere."""
    if not platform_compat.IS_WINDOWS:
        return ()
    return (*_MISE_WINDOWS_GLOBS, *env_node_windows.manager_globs(home, pinned_home))


def _xdg_config_dir(home: str) -> str:
    """The XDG config dir: ``XDG_CONFIG_HOME`` when absolute, else ``~/.config``.

    A relative value is ignored, as the XDG Base Directory spec requires: taken
    as given it would glob against the gateway's cwd and could put a
    cwd-relative entry on a spawned subprocess's PATH.
    """
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    return xdg if os.path.isabs(xdg) else os.path.join(home, ".config")


def nvm_dirs() -> tuple[str, ...]:
    """nvm's candidate root dirs (:data:`_NVM_ROOTS`), ``~/.nvm`` first.

    For a caller that needs nvm's ROOT rather than a version's ``bin`` -- the
    app backend sources ``<root>/nvm.sh`` when ``NVM_DIR`` is unset. Neither dir
    is checked for existence: the caller probes for the file it needs.
    """
    home = os.path.expanduser("~")
    xdg_config = _xdg_config_dir(home)
    return tuple(
        os.path.normpath(root.format(home=home, xdg_config=xdg_config)) for root in _NVM_ROOTS
    )


def nvm_version_bin_dirs() -> tuple[str, ...]:
    """Every existing nvm version ``bin`` dir, across both roots.

    The same scan :func:`node_all_bin_dirs` runs for nvm: root order
    (:data:`_NVM_ROOTS`), then newest version first within each root. For a
    builtin app that keeps its own Node search list and needs nvm's share of it.
    """
    home = os.path.expanduser("~")
    return tuple(
        _manager_version_bin_dirs(
            home,
            (),  # nvm's globs never reference {mise_data}
            _xdg_config_dir(home),
            all_versions=True,
            patterns=_NVM_VERSION_GLOBS,
        )
    )


def _has_node(d: Path) -> bool:
    """True when *d* holds an executable ``node``.

    This is the definition of "a node bin dir", and it is what lets the
    candidate lists above stay generous: a directory that does not actually
    provide node is not one.
    """
    names = ("node.exe", "node") if platform_compat.IS_WINDOWS else ("node",)
    return any(platform_compat.is_executable_file(d / n) for n in names)


def _node_version_key(name: str) -> tuple[int, tuple[int, ...], str]:
    """Sort key ranking a manager's version directory, highest/most-specific first.

    Version managers create ALIAS directories beside the real installs (mise
    alone has ``lts``, ``latest``, ``lts-jod``, plus truncations like ``22`` next
    to ``22.22.2``). Plain reverse-lexicographic order puts ``lts-krypton`` above
    ``24.16.0``, so the "newest" pick would be an arbitrary alias name. Rank
    parseable versions above unparseable aliases and compare them numerically.
    """
    stripped = name[1:] if name[:1] in ("v", "V") else name
    parts = stripped.split(".")
    if parts and all(p.isdigit() for p in parts):
        return (1, tuple(int(p) for p in parts), name)
    return (0, (), name)


def _manager_version_bin_dirs(
    home: str,
    mise_data: tuple[str, ...],
    xdg_config: str,
    *,
    all_versions: bool,
    patterns: tuple[str, ...] = _NODE_MANAGER_GLOBS,
) -> list[str]:
    """Scan the per-version manager roots (*patterns*, default all of them).

    - ``all_versions=False`` (build PATH, :func:`node_bin_dirs`): only the best
      version per root that holds an executable ``node``; a build wants one
      real toolchain, not every stale major.
    - ``all_versions=True`` (MCP discovery, :func:`node_all_bin_dirs`): every
      existing version bin dir, ``node`` or not, because an ``npm i -g`` binary
      lives under whichever version was active at install time.

    Within each root, best version first (:func:`_node_version_key`). *mise_data*
    is :func:`mise_data_dirs`; :func:`_per_mise_root` fills it into the patterns.
    """
    out: list[str] = []
    for pattern, mise_root in _per_mise_root(patterns, mise_data):
        # mise's Windows version folders are read only under one absolute data dir:
        # a relative or PATH-splitting MISE_DATA_DIR / XDG_DATA_HOME gets no such entry.
        if pattern in _MISE_WINDOWS_GLOBS and _validated_bin_dir(mise_root) is None:
            continue
        root, _, leaf = pattern.format(
            home=home, mise_data=mise_root, xdg_config=xdg_config
        ).partition("/*")
        keep = Path.is_dir if all_versions else _has_node
        try:
            matches = sorted(
                (p for p in Path(root).glob("*" + leaf) if keep(p)),
                # The version dir is the child of `root`; with a deeper leaf
                # (fnm's `<ver>/installation/bin`) that is not p.parent, so
                # index it off the root instead of walking up a fixed count.
                key=lambda p: _node_version_key(p.relative_to(root).parts[0]),
                reverse=True,
            )
        except (OSError, ValueError):
            continue
        out.extend(str(m) for m in (matches if all_versions else matches[:1]))
    return out


def _validated_bin_dir(val: str) -> str | None:
    """Accept *val* as a single absolute bin directory, else ``None``.

    Used by BOTH untrusted-ish sources of a bin dir -- the
    ``KIROCREW_NODE_BIN_DIR`` override and the ``ensure-node.sh`` marker file --
    so they cannot drift apart. Each names ONE directory; a value carrying a path
    separator would smuggle extra entries into every PATH built from it, so it is
    rejected rather than split. (``os.path.isabs("/a:/b")`` is True on POSIX, so
    the absolute check alone does not catch that.)

    :func:`_manager_version_bin_dirs` applies the same test to a mise data dir
    before it scans mise's Windows version folders.
    """
    val = val.strip()
    if not val or os.pathsep in val or "\0" in val or not os.path.isabs(val):
        return None
    return val


def _marker_node_bin_dir() -> str | None:
    """Read the node bin dir recorded by ``ensure-node.sh``, or ``None``."""
    try:
        raw = (data_home() / _NODE_BIN_DIR_MARKER).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    return _validated_bin_dir(raw.strip().splitlines()[0] if raw.strip() else "")


@functools.lru_cache(maxsize=1)
def node_bin_dirs() -> tuple[str, ...]:
    """Directories holding a version-manager-installed node, best first.

    Resolution order, most specific first:

    1. ``KIROCREW_NODE_BIN_DIR`` -- explicit operator override.
    2. ``<data-home>/node-bin-dir`` -- the marker ``ensure-node.sh`` writes
       after installing/locating node. Preferred over a bare filesystem scan
       because it names the version that script decided on.
    3. The highest version found under each per-version manager root
       (mise / asdf / nvm / fnm; mise in each :func:`mise_data_dirs` dir; nvm
       under both ``~/.nvm`` and the XDG config dir; on Windows also mise's
       version folders, which hold ``node.exe`` themselves, and fnm and
       nvm-windows under ``%APPDATA%``).
    4. Shim and single-dir roots (mise shims, volta, n; on Windows also Volta's
       two roots and the nodejs.org installer's ``%ProgramFiles%\\nodejs``).
    5. Standalone Node trees -- the glibc-2.17 build ``ensure-node.sh`` unpacks
       into the data home (:data:`_NODE_TREE_DATA_HOME_DIRS`), then a
       hand-unpacked nodejs.org tarball under ``~/.local``
       (:data:`_NODE_TREE_DIRS`). Last because a manager's install is the version
       the build was resolved against; a tree found here is a fallback that keeps
       a plainly-installed Node from reading as "no Node at all" on a daemon
       whose ``$PATH`` omits it.

    Every entry holds an executable ``node``. Only the best version per manager
    root is kept: mise alone can add ~18 install and alias dirs, which slows every
    exec lookup and buries the toolchain behind stale majors.

    Why: ``install.sh --mise`` and ``ensure-node.sh`` put node under ``$HOME``,
    which a non-login gateway (systemd / launchd) and PATH-pinned build callers
    never see.

    Cached for the process lifetime (the globs run once); a node installed later
    needs a restart or ``cache_clear()``.
    """
    home = os.path.expanduser("~")
    mise_data = mise_data_dirs(home)
    ordered: list[str] = []

    override = _validated_bin_dir(os.environ.get(_NODE_BIN_DIR_ENV, ""))
    if override:
        ordered.append(override)
    marker = _marker_node_bin_dir()
    if marker:
        ordered.append(marker)

    globs = (*_NODE_MANAGER_GLOBS, *_windows_globs(home))
    ordered.extend(
        _manager_version_bin_dirs(
            home, mise_data, _xdg_config_dir(home), all_versions=False, patterns=globs
        )
    )

    dirs = _per_mise_root(_NODE_MANAGER_DIRS, mise_data)
    ordered.extend(d.format(home=home, mise_data=root) for d, root in dirs)
    ordered.extend(env_node_windows.manager_dirs(home))
    ordered.extend(env_node_windows.manager_dirs(home, templates=env_node_windows.INSTALLER_DIRS))
    # Under a KIROCREW_HOME override data_home() mkdirs, so it can raise on an
    # unwritable path. Only the data-home candidates depend on it; swallowing here
    # keeps a failure from taking out the manager and $HOME tiers with them.
    try:
        dh: Path | None = data_home()
    except OSError:
        dh = None
    if dh is not None:
        ordered.extend(str(dh / rel) for rel in _NODE_TREE_DATA_HOME_DIRS)
    ordered.extend(d.format(home=home) for d in _NODE_TREE_DIRS)

    out: list[str] = []
    seen: set[str] = set()
    for d in ordered:
        # Normalize before dedup: globs yield `str(Path(...))`, templates yield the
        # raw format string, so on Windows "C:\home/.volta/bin" and
        # "C:\home\.volta\bin" would both reach PATH and slip past `seen`.
        d = os.path.normpath(d)
        if d in seen:
            continue
        seen.add(d)
        try:
            if _has_node(Path(d)):
                out.append(d)
        except OSError:
            continue
    return tuple(out)


# Homebrew's keg-only node formulae (``node@20``, ``node@22``) are never linked
# into ``/opt/homebrew/bin``, so a global npm bin under one is invisible to the
# ``_EXTRA_PATH_DIRS`` guess. ``node`` itself is linked, but its keg bin is
# listed too so a ``brew unlink`` does not hide it.
_HOMEBREW_NODE_KEG_ROOT = "/opt/homebrew/opt"


def _homebrew_keg_node_bin_dirs() -> list[str]:
    """Existing ``<keg>/bin`` dirs of Homebrew node kegs, ``node`` then newest ``node@N``."""
    try:
        kegs = [
            k
            for k in Path(_HOMEBREW_NODE_KEG_ROOT).glob("node*")
            if k.name == "node" or k.name.startswith("node@")
        ]
        kegs.sort(
            key=lambda k: (k.name == "node", _node_version_key(k.name.partition("@")[2])),
            reverse=True,
        )
        return [str(k / "bin") for k in kegs if (k / "bin").is_dir()]
    except OSError:
        return []


@functools.lru_cache(maxsize=1)
def _node_all_bin_dirs(
    home: str, mise_data: tuple[str, ...], xdg_config: str, windows_globs: tuple[str, ...] = ()
) -> tuple[str, ...]:
    """Cached body of :func:`node_all_bin_dirs`, keyed on its inputs.

    Keyed on every root the globs format, so a caller under a different HOME or
    config dir gets a fresh scan while the steady-state gateway globs once.
    """
    out: list[str] = []
    seen: set[str] = set()
    for d in (
        *_manager_version_bin_dirs(
            home,
            mise_data,
            xdg_config,
            all_versions=True,
            patterns=(*_NODE_MANAGER_GLOBS, *windows_globs),
        ),
        *_homebrew_keg_node_bin_dirs(),
    ):
        d = os.path.normpath(d)
        # Only absolute entries may reach a spawned subprocess's PATH: a
        # relative one (possible via a relative MISE_DATA_DIR) would be
        # re-resolved against the CHILD's cwd, letting a work-dir-relative
        # ``npx`` shadow the system tool. Matches _validated_bin_dir's posture.
        if d in seen or not os.path.isabs(d):
            continue
        seen.add(d)
        out.append(d)
    return tuple(out)


def node_all_bin_dirs() -> tuple[str, ...]:
    """EVERY per-version node bin dir: manager installs, then Homebrew node kegs.

    The broad MCP-discovery companion to :func:`node_bin_dirs`: an ``npm i -g``
    binary lands under whichever version was active, so every existing version
    dir is searched, ``node`` or not (policy in :func:`_manager_version_bin_dirs`).
    Best version first within each root (:func:`_node_version_key`).

    Cached via :func:`_node_all_bin_dirs`: the glob must run once, since
    repeating it risks a GIL-contention wedge. A version installed later needs a
    restart or ``_node_all_bin_dirs.cache_clear()``.
    """
    home = os.path.expanduser("~")
    windows_globs = _windows_globs(home)
    return _node_all_bin_dirs(home, mise_data_dirs(home), _xdg_config_dir(home), windows_globs)


def node_augmented_path(base_path: str = "") -> str:
    """Return *base_path* with :func:`node_bin_dirs` PREPENDED.

    Prepended, not appended: a distribution's system ``node`` can be older than
    what ``website/package.json`` declares in ``engines`` (Amazon Linux 2023
    ships node 18 against a ``>=22`` requirement), whereas
    ``ensure-node.sh`` installs a version chosen to satisfy the build. Where
    both exist the managed toolchain is the one that works.
    """
    parts = [*node_bin_dirs()]
    if base_path:
        parts.append(base_path)
    return os.pathsep.join(parts)


def find_node_tool(name: str, base_path: str | None = None) -> str | None:
    """Resolve a node-toolchain executable (``npm``, ``node``, ``npx``) absolutely.

    Searches :func:`node_bin_dirs` first, then *base_path* (default: the
    inherited ``PATH``). Returns ``None`` when the tool is nowhere -- callers
    must surface an actionable message rather than spawning a bare name and
    letting the OS raise ``FileNotFoundError``.

    On WSL the inherited ``PATH`` loses its Windows drive folders
    (:mod:`kiro_crew.env_wsl`), so the default never returns a Windows ``npx``
    or ``npm`` wrapper; an explicit *base_path* is searched as given.

    Absolute by design: on Windows npm is ``npm.CMD``, which PATHEXT-aware
    ``shutil.which`` finds but ``CreateProcess`` cannot spawn by bare name.
    """
    if base_path is None:
        inherited = os.environ.get("PATH", "").split(os.pathsep)
        base = os.pathsep.join(env_wsl.without_windows_drives(inherited))
    else:
        base = base_path
    return shutil.which(name, path=node_augmented_path(base))


def resolve_uv() -> str | None:
    """Absolute path to a usable ``uv``, or ``None`` when genuinely absent.

    The ``uv`` wheel puts the binary in the venv's scripts dir, which a
    systemd/launchd gateway's minimal ``PATH`` omits. So:

    1. ``uv.find_uv_bin()``, trusted only when the file exists (it raises
       ``UvNotFound``, a ``FileNotFoundError``, on a repackaged install);
    2. ``shutil.which("uv")``, so a user's own uv still works;
    3. ``None``.

    Never raises: an app reports "unavailable" and pod provisioning falls
    back to pip. The result is always absolute. A ``which`` hit through a
    relative ``PATH`` entry is SKIPPED, not absolutized: pod provisioning runs uv
    with ``cwd=<checkout>`` where it would not resolve, and whatever sits in the
    current directory does not deserve the trust the rest of the ladder has.
    """
    if _uv_package is not None:
        try:
            found = _uv_package.find_uv_bin()
        except (FileNotFoundError, OSError) as exc:
            logger.debug("uv.find_uv_bin() did not resolve: %s", exc)
            found = None
        if found and os.path.isfile(found):
            return os.path.abspath(found)
    on_path = shutil.which("uv")
    if on_path and not os.path.isabs(on_path):
        logger.debug("ignoring uv found through a relative PATH entry: %s", on_path)
        return None
    return on_path


def _ensure_node_script() -> Path | None:
    """Locate the bundled ``ensure-node.sh``, or ``None`` on a wheel install.

    Search order mirrors :func:`kiro_crew.cli._ensure_node`: the explicit
    ``KIROCREW_PROJECT_DIR`` first, then the source-tree root two levels above
    this module. A pip/wheel install ships no shell script, so this returns
    ``None`` and the caller falls back to whatever Node is already on PATH.
    """
    env_dir = os.environ.get("KIROCREW_PROJECT_DIR")
    candidates = (
        Path(env_dir) / "ensure-node.sh" if env_dir else None,
        Path(__file__).resolve().parent.parent.parent / "ensure-node.sh",
    )
    for candidate in candidates:
        if candidate and candidate.is_file():
            return candidate
    return None


def ensure_node(timeout: float = 180.0) -> str | None:
    """Guarantee a usable ``node`` is resolvable, bootstrapping it if needed.

    Returns the absolute ``node`` path when one is (or becomes) available, else
    ``None``. Resolution: use an already-resolvable Node; otherwise invoke the
    bundled ``ensure-node.sh`` (mise / nvm / the nodejs glibc-217 tarball on old
    hosts), which records its bin dir in the ``node-bin-dir`` marker
    :func:`node_bin_dirs` reads — so a freshly bootstrapped toolchain is found
    without a restart. On Windows, where the bash installer cannot run, this only
    reports what is already present.

    Blocking (spawns a subprocess and walks the filesystem) — never call it on
    the event loop; offload with ``asyncio.to_thread`` / ``run_in_executor``.
    """
    node = find_node_tool("node")
    if node:
        return node
    script = _ensure_node_script()
    if script is None or platform_compat.IS_WINDOWS:
        return None
    try:
        # A timeout also ends what the script started, as in ``cli._ensure_node``.
        platform_compat.run_stopping_own_tree_on_timeout(
            ["bash", str(script)], timeout=timeout, capture_output=True
        )
    except (subprocess.SubprocessError, OSError) as exc:
        logger.warning("ensure-node.sh failed: %s", type(exc).__name__)
        return None
    node_bin_dirs.cache_clear()  # the marker/bin dir may have just appeared
    _node_all_bin_dirs.cache_clear()
    return find_node_tool("node")


@functools.lru_cache(maxsize=1)
def is_toolbox_install() -> bool:
    """Return True if the running kirocrew binary was installed via Toolbox.

    Toolbox installs every tool under its root: ``~/.toolbox`` on POSIX, and on
    Windows ``%LOCALAPPDATA%\\Toolbox`` (:func:`_windows_toolbox_root`).
    """
    exe = Path(sys.executable).resolve()
    roots = [Path.home() / ".toolbox"]
    if platform_compat.IS_WINDOWS and (
        windows_root := _windows_toolbox_root(os.path.expanduser("~"), None)
    ):
        roots.append(Path(windows_root))
    return any(exe.is_relative_to(root.resolve()) for root in roots)


@functools.lru_cache(maxsize=1)
def git_build_info() -> tuple[str, str]:
    """Return ``(branch, short_commit)`` for the running source checkout.

    Reads ``KIROCREW_PROJECT_DIR`` (the git tree the gateway runs from) and
    shells out to ``git`` once. The result is cached for the process lifetime
    (``lru_cache(maxsize=1)``): the running build's branch and commit cannot
    change without a restart, and status snapshots are emitted on every SSE /
    WebSocket tick, so this must not spawn ``git`` on the hot path repeatedly.

    Returns ``("", "")`` when there is no source tree to inspect — toolbox /
    pip-wheel installs (no ``KIROCREW_PROJECT_DIR`` or no ``.git``) — so callers
    can omit the fields gracefully. Any git failure also fails open to empty
    strings.
    """
    proj = os.environ.get("KIROCREW_PROJECT_DIR", "")
    if not proj or not (Path(proj) / ".git").exists():
        return ("", "")

    def _run(*args: str) -> str:
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=proj,
                capture_output=True,
                timeout=5,
                **UTF8_TEXT,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        if result.returncode != 0:
            return ""
        return result.stdout.strip()

    return (
        _run("rev-parse", "--abbrev-ref", "HEAD"),
        _run("rev-parse", "--short", "HEAD"),
    )


def _own_kirocrew_dirs() -> list[str]:
    """This install's ``kirocrew`` directory (:func:`env_own_kirocrew.own_kirocrew_dirs`)."""
    return env_own_kirocrew.own_kirocrew_dirs(_validated_bin_dir)


def _windows_toolbox_root(resolved_home: str, pinned_home: str | None) -> str | None:
    """Builder Toolbox's Windows root, ``%LOCALAPPDATA%\\Toolbox``.

    The Windows counterpart of ``~/.toolbox``: its ``bin`` directory
    (:func:`_windows_toolbox_bin_dir`) and the tools Toolbox installs live under it.

    ``LOCALAPPDATA`` names the account running this process, so a caller that
    pinned another account's *pinned_home* gets that home's ``AppData\\Local``.
    """
    local = os.environ.get("LOCALAPPDATA", "") if pinned_home is None else ""
    base = local or os.path.join(resolved_home, "AppData", "Local")
    return _validated_bin_dir(os.path.join(base, "Toolbox"))


def _windows_toolbox_bin_dir(resolved_home: str, pinned_home: str | None) -> str | None:
    """Builder Toolbox's Windows bin dir, ``%LOCALAPPDATA%\\Toolbox\\bin``.

    On Windows Toolbox does not use ``~/.toolbox/bin``: its install guide puts
    every tool (``claude``, ``kiro-cli``, ...) under ``%LOCALAPPDATA%\\Toolbox\\bin``
    and has the user add that to their own PATH, which a gateway started before
    that edit (or by a launcher that does not read it) never sees. So the Agent
    Harness probe reported a Toolbox-installed Claude Code as not installed.

    It is ``bin`` under :func:`_windows_toolbox_root`, which resolves the account.
    """
    root = _windows_toolbox_root(resolved_home, pinned_home)
    return os.path.join(root, "bin") if root else None


def user_tool_bin_dirs(home: str, pinned_home: str | None = None) -> list[str]:
    """:data:`_EXTRA_PATH_DIRS` formatted for *home*, invalid entries dropped.

    The fixed tool-manager bin dirs, and nothing else: no managed browser CLI,
    no per-version Node bins, no inherited ``PATH`` and no interpreter dir. That
    is the part of :func:`augmented_path`'s search a process can pin once for a
    whole account, which is what the pod gateway's default ``PATH`` needs (see
    ``pod.config.default_gateway_path``). Every entry passes the same
    absolute-only :func:`_validated_bin_dir` gate, so a relative
    ``MISE_DATA_DIR`` cannot introduce a cwd-relative entry. Each entry is
    ``os.path.normpath``-ed first: the templates join with ``/``, so on Windows
    the raw entry mixes separators with *home*'s ``\\`` and would not match the
    native spelling of the same directory. *pinned_home* is passed on to
    :func:`mise_data_dirs`, for its Windows default.
    """
    mise_data = mise_data_dirs(home, pinned_home)
    return [
        e
        for d, root in _per_mise_root(_extra_path_templates(), mise_data)
        if (e := _validated_bin_dir(os.path.normpath(d.format(home=home, mise_data=root))))
    ]


def _extra_path_templates() -> tuple[str, ...]:
    """:data:`_EXTRA_PATH_DIRS`, minus the ones that do not belong on this OS.

    ``/opt/homebrew/bin``, ``/usr/local/bin`` and Linuxbrew's
    ``/home/linuxbrew/.linuxbrew/bin`` name nothing on Windows, where
    Python 3.12's ``isabs`` still accepts them and they resolve against the
    current drive (``C:\\opt\\homebrew\\bin``), a folder any local account can
    create. ``{home}/.toolbox/bin`` is not Toolbox's folder there either
    (:func:`_windows_toolbox_bin_dir` is), so it would only rank a folder
    nothing installs into ahead of the real one.

    On macOS ``/home`` is the automount point, so each command lookup that
    misses in Linuxbrew's system prefix is a directory-service query.
    """
    if platform_compat.IS_WINDOWS:
        return tuple(
            d for d in _EXTRA_PATH_DIRS if not d.startswith("/") and d != "{home}/.toolbox/bin"
        )
    if platform_compat.IS_MACOS:
        return tuple(d for d in _EXTRA_PATH_DIRS if not d.startswith("/home/"))
    return _EXTRA_PATH_DIRS


# Where a POSIX PATH's system section starts. An inherited well-known dir only
# anchors :func:`augmented_path`'s prepend when it sits ahead of these. POSIX
# only: augmented_path does no anchoring on Windows.
_SYSTEM_BIN_DIRS = frozenset(
    os.path.normcase(os.path.normpath(d)) for d in ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
)


def augmented_path(base_path: str = "", *, home: str | None = None) -> str:
    """Return *base_path* prepended with well-known MCP binary directories.

    A gateway under systemd, launchd or another non-login shell inherits a
    ``PATH`` without dirs like ``~/.local/bin``; the MCP probe and the kiro-cli
    spawn share this one augmentation. ``home`` pins user-relative candidates to
    a specific account instead of the process owner.

    Node (:mod:`kiro_crew.env_node_pins`): an operator's ``KIROCREW_NODE_BIN_DIR``
    follows :func:`_own_kirocrew_dirs` and is always prepended, ahead of every
    guess and every inherited entry: it is never an anchor, and a *base_path*
    copy of it is dropped. The data
    home's glibc-2.17 tree sits just ahead of the per-version manager dirs, so
    an ``npx`` server and its ``#!/usr/bin/env node`` reach a Node chosen for
    this host before nvm's newest, which may not load (Amazon Linux 2). Each
    must hold an executable ``node``; a pinned ``home`` gets neither.
    On Windows the nodejs.org installer's folder is the last extra, behind every
    version manager's dirs.

    The interpreter's own dir and its console-scripts dir (they differ only on
    the Windows desktop backend, ``python.exe`` at the root and scripts in
    ``Scripts\\``) are appended LAST so the ``kirocrew`` wrappers and bundled
    ``uv`` resolve on a Windows gateway. Last, not first: that dir also holds
    ``python``/``pip``, which must not rebind a spec's bare ``python`` or the
    agent's shell calls to the gateway venv. Only ``kirocrew`` itself must win,
    so :func:`_own_kirocrew_dirs` goes ahead of ``~/.local/bin``.

    NOT extended by ``mcp.extra_path_dirs`` / :func:`register_mcp_path_dirs`:
    callers include the trusted agent-runtime resolvers
    (``kiro_cli.known_kiro_cli_dirs``, ``acp.client``'s claude-backend
    resolvers), which must not consume a contributed directory; see
    :func:`mcp_search_path` and the section comment near ``_registered_path_dirs``.

    POSIX only: a well-known dir that ``base_path`` already lists ahead of its
    system dirs (``/usr/bin``, ``/bin``, ``/usr/sbin``, ``/sbin``) is an ANCHOR
    and keeps the user's position (a Nix devshell's tool dirs stay first). Other
    extras keep their rank: those before the first anchor are prepended, later
    ones go right after the right-most higher-ranked anchor. A dir behind a
    system dir is not an anchor, so a
    :func:`~kiro_crew.service.common.service_path` ``PATH`` keeps its order.
    Windows lists ``System32`` first, so there every extra is prepended.
    Matching uses ``normcase(normpath(...))`` as :func:`_dedup_dirs` does.
    """
    resolved_home = home or os.path.expanduser("~")
    mise_data = mise_data_dirs(resolved_home, home)
    own = home is None
    # Absolute-only (_validated_bin_dir): a relative MISE_DATA_DIR would put a
    # relative shims entry on PATH, re-resolved against the CHILD's cwd, so a
    # work-dir-relative executable could shadow the configured command.
    extra = _own_kirocrew_dirs() if own else []
    pinned = (
        env_node_pins.override_bin_dirs(_NODE_BIN_DIR_ENV, _validated_bin_dir, _has_node)
        if own
        else []
    )
    # With an override, this install's own dirs lead with it: an inherited copy of
    # either (a PATH this function already built) is dropped and both are
    # prepended in this order, so the override's own ``kirocrew`` never shadows it.
    lead = extra + pinned if pinned else []
    extra += pinned
    extra += user_tool_bin_dirs(resolved_home, home)
    if platform_compat.IS_WINDOWS and (
        toolbox_bin := _windows_toolbox_bin_dir(resolved_home, home)
    ):
        extra.append(toolbox_bin)
    extra += env_node_windows.manager_dirs(resolved_home, home)
    if own:
        extra += env_node_pins.data_home_tree_dirs(
            _NODE_TREE_DATA_HOME_DIRS, _validated_bin_dir, _has_node
        )
    windows_globs = _windows_globs(resolved_home, home)
    extra += _node_all_bin_dirs(
        resolved_home, mise_data, _xdg_config_dir(resolved_home), windows_globs
    )
    extra += env_node_windows.manager_dirs(resolved_home, home, env_node_windows.INSTALLER_DIRS)
    # No anchors on Windows: System32 comes first there and _SYSTEM_BIN_DIRS never
    # matches, so anchoring would push every extra behind System32.
    entries = env_node_pins.without_dirs(base_path.split(os.pathsep) if base_path else [], lead)
    anchors: dict[str, int] = {}
    for i, p in enumerate(entries if not platform_compat.IS_WINDOWS else ()):
        n = os.path.normcase(os.path.normpath(p)) if p else ""
        if n in _SYSTEM_BIN_DIRS:
            break
        if n:
            anchors.setdefault(n, i)
    before: list[str] = []
    after: dict[int, list[str]] = {}
    anchor: int | None = None
    for e in extra:
        n = os.path.normcase(os.path.normpath(e))
        if n in anchors:
            # Never move back left: a lower-ranked extra stays behind every
            # higher-ranked anchor, whatever order the user listed them in.
            anchor = anchors[n] if anchor is None else max(anchor, anchors[n])
        elif anchor is None or e in lead:
            before.append(e)
        else:
            after.setdefault(anchor, []).append(e)
    parts = list(before)
    for i, p in enumerate(entries):
        parts.append(p)
        parts.extend(after.get(i, ()))
    parts.extend(_interpreter_script_dirs())
    return os.pathsep.join(parts)


def _interpreter_script_dirs() -> list[str]:
    """The running interpreter's own directory, then its console-scripts directory.

    One entry when they are the same directory (a venv, POSIX
    python-build-standalone); two on the Windows desktop backend, where
    ``python.exe`` sits at the tree root and pip installs ``uv.exe`` and the
    ``kirocrew`` wrappers into ``Scripts\\``.
    """
    dirs = [str(Path(sys.executable).parent)]
    scripts = _INTERPRETER_SCRIPTS_DIR
    same = os.path.normcase(os.path.normpath(scripts)) == os.path.normcase(
        os.path.normpath(dirs[0])
    )
    if scripts and os.path.isabs(scripts) and not same:
        dirs.append(scripts)
    return dirs


#: The interpreter's console-scripts directory, read once at import. It
#: depends only on ``sys.prefix``, which does not change at runtime, and
#: ``sysconfig.get_path`` runs ``os.path.expanduser`` over its result, so a
#: per-call read would follow whatever home the caller is pinning.
_INTERPRETER_SCRIPTS_DIR = sysconfig.get_path("scripts") or ""


#: How many directories :func:`describe_search_path` names before truncating.
#: The effective search path carries a bin dir per installed Node version, so an
#: unbounded dump would push the actionable first entries out of a log reader's
#: view.
_SEARCH_PATH_REPORT_LIMIT = 40

#: Appended to "MCP command not found" warnings. Naming the directories searched
#: tells a reader the binary is installed somewhere uncovered; this tells them
#: what to do about it, so the diagnosis and the remedy arrive together instead
#: of the remedy living only in the source.
MCP_PATH_HINT = "if it is installed elsewhere, add that directory to mcp.extra_path_dirs"


def describe_search_path(path: str) -> str:
    """Render *path* as a human-readable list of searched directories.

    ``command not found: <name>`` never said WHERE it looked, so a reader could
    not tell "this install directory is not covered by the search path" from
    "this binary is not installed" -- two different problems with two different
    fixes -- without reading the source. Every caller formats the search path
    through here so the two failures read differently everywhere they are
    reported.

    Truncated at :data:`_SEARCH_PATH_REPORT_LIMIT`; the count is always stated,
    so a truncated tail is visible rather than silent.
    """
    dirs = [d for d in path.split(os.pathsep) if d]
    if not dirs:
        return "searched no directories (empty PATH)"
    shown = dirs[:_SEARCH_PATH_REPORT_LIMIT]
    suffix = f" (+{len(dirs) - len(shown)} more)" if len(dirs) > len(shown) else ""
    return f"searched {len(dirs)} directories: {', '.join(shown)}{suffix}"


def _dedup_dirs(dirs: Iterable[str]) -> list[str]:
    """Drop repeated (and empty) directory entries, keeping the first of each.

    Entries are compared through ``normcase(normpath(...))`` but emitted in
    their original spelling. On Windows ``os.path`` IS ``ntpath``, so that folds
    case and separator flavour together -- ``C:\\Tools`` and ``C:/tools`` name
    one directory, and emitting both would put two spellings of it on the
    child's PATH. Matches the normalization :func:`node_bin_dirs` applies for
    the same reason. The original spelling is kept rather than the normalized
    one so the value stays byte-comparable against what a caller authored.
    """
    seen: set[str] = set()
    out: list[str] = []
    for entry in dirs:
        if not entry:
            continue
        key = os.path.normcase(os.path.normpath(entry))
        if key in seen:
            continue
        seen.add(key)
        out.append(entry)
    return out


def dedup_path(path: str) -> str:
    """Drop repeated entries from a ``PATH`` string, keeping the first of each.

    First-wins so precedence is preserved, and so :func:`spec_env_path` is
    idempotent: feeding an already-expanded value back in contributes only
    duplicates, which collapse to the same string. Comparison rules are
    :func:`_dedup_dirs`'.
    """
    return os.pathsep.join(_dedup_dirs(path.split(os.pathsep)))


def _spec_path_entries(env_path: str) -> list[str]:
    """The usable entries of a spec-authored ``PATH``, in order.

    Drops anything not absolute, applying to caller-authored entries the rule
    :func:`_validated_bin_dir` already applies to this module's own well-known
    dirs: a relative entry is re-resolved against the CHILD's cwd, so it lets a
    work-dir-relative executable shadow the configured command -- and a spec's
    entries lead the emitted PATH, which is the strongest position to shadow
    from. NUL is rejected for the same reason it is there: it cannot survive
    ``execve``, so keeping it only converts a bad entry into a failed spawn.
    """
    out: list[str] = []
    for entry in env_path.split(os.pathsep):
        if not entry:
            continue
        if not os.path.isabs(entry) or "\0" in entry:
            logger.debug("ignoring non-absolute MCP spec PATH entry: %r", entry)
            continue
        out.append(entry)
    return out


def spec_env_path(env_path: str) -> str:
    """Expand an MCP spec's ``env.PATH`` into the PATH its child actually needs.

    A spec's ``env`` is applied per key by the spawner (``mcp_gateway.gatewayd``
    does ``dict(env)`` then ``update(declared)``), so a declared ``PATH``
    REPLACES the inherited one. A spec naming one dir to add would hand the
    server a PATH of only that dir: a wrapper launcher then dies "not found"
    while the merging dashboard probe reports it healthy. Expanding before the
    agent config is written makes the child's PATH the one the probe validated.

    The spec's own entries stay FIRST, so a pinned toolchain still wins.
    Idempotent (:func:`dedup_path` collapses re-expansion), since the agent
    config is rewritten on every gateway start. The result is a host-specific
    SNAPSHOT (mise dir, Node version bins, interpreter bin), so such a config is
    not portable; that is why only a spec already declaring ``env.PATH`` is
    expanded. A non-string value degrades to no override rather than raising,
    so one malformed ``env.PATH`` cannot fail a gateway start.
    """
    if not isinstance(env_path, str):
        logger.debug("ignoring non-string MCP spec PATH: %s", type(env_path).__name__)
        env_path = ""
    return _joined_spec_path(_spec_path_entries(env_path), gateway_spec_path())


#: The gateway part this process is fixed to (:func:`pin_gateway_spec_path`).
_PINNED_GATEWAY_SPEC_PATH: str | None = None


def gateway_spec_path() -> str:
    """The part of an expanded spec ``PATH`` that comes from this process.

    :func:`spec_env_path` appends it after the spec's own entries. It is this
    process's own ``PATH`` plus the well-known MCP directories, so it moves when
    the service unit is re-rendered or a package installer adds a version
    directory, while the spec's own entries stay as written. The launch
    approval hash (``mcp_gateway.hashing``) reads it from here, so the writer
    and the hash use one composition. A pinned part stays fixed whatever this
    process's ``PATH`` does, so a live ``.env`` ``PATH`` edit or an added ``ffmpeg``
    directory reaches a declared spec ``PATH`` at the next gateway start, as it
    reaches a pooled backend's inherited env.
    """
    if _PINNED_GATEWAY_SPEC_PATH is not None:
        return _PINNED_GATEWAY_SPEC_PATH
    return augmented_path(os.environ.get("PATH", ""))


def pin_gateway_spec_path(value: str) -> None:
    """Fix this process's gateway part to *value*.

    The gateway pins it when its MCP broker starts and hands it to gatewayd,
    so the rewriter, the dashboard and gatewayd fold one composition
    (:func:`spec_path_own_entries`) for the life of the daemon.
    """
    global _PINNED_GATEWAY_SPEC_PATH
    _PINNED_GATEWAY_SPEC_PATH = value


def pinned_gateway_spec_path() -> str | None:
    """The part :func:`pin_gateway_spec_path` fixed, or ``None``; never scans."""
    return _PINNED_GATEWAY_SPEC_PATH


def _joined_spec_path(own: list[str], gateway_part: str) -> str:
    return dedup_path(os.pathsep.join(filter(None, [*own, gateway_part])))


def spec_path_own_entries(value: str, gateway_part: str) -> list[str] | None:
    """The spec's own leading entries of an expanded *value*, or ``None``.

    The shortest prefix of *value* that :func:`spec_env_path`, given
    *gateway_part* as this process's part, expands back to exactly *value*.
    ``None`` when no prefix does, so *value* is not this composition (a
    hand-written ``PATH``, or one expanded under another gateway ``PATH``).
    Shortest, so a spec entry that also leads *gateway_part* in the same order
    counts as the gateway's; that can only cost a re-approval later, since the
    child's ``PATH`` is the same either way.
    """
    if not gateway_part:
        return None
    entries = value.split(os.pathsep)
    for k in range(len(entries) + 1):
        if _joined_spec_path(entries[:k], gateway_part) == value:
            return entries[:k]
    return None


def mcp_search_path(env_path: str) -> str:
    """:func:`spec_env_path` plus the contributed MCP directories.

    The path an MCP command is RESOLVED against (the probe, the agent-config
    resolver, gatewayd's rewriter). Kept apart from :func:`spec_env_path` for
    safety on two counts:

    * :func:`spec_env_path`'s result is PERSISTED by :func:`emit_env` and read
      back as an authored ``env.PATH`` on the next rebuild, so a contributed dir
      written there could never be removed by clearing ``mcp.extra_path_dirs``.
      This path is recomputed every time and stored nowhere.
    * It keeps the contribution off :func:`augmented_path`, whose callers include
      the trusted agent-runtime resolvers. :func:`mcp_runtime_path` is the one
      composition that carries contributed dirs into a SPAWNED process's env;
      the exception is argued at the section comment near ``_registered_path_dirs``.

    Contributed dirs sit BETWEEN the spec's own entries and the generic
    augmentation: a spec's pinned toolchain still wins, while an explicitly
    named dir outranks the built-in guesses. ``dedup_path`` collapses overlap.
    In gatewayd the handed registered dirs (:func:`adopt_registered_path_dirs`)
    follow every other entry.
    """
    extra = _extra_mcp_path_dirs()
    if not extra:
        # Byte-identical to the unextended path when nothing is contributed, so
        # an install that never uses the setting cannot be perturbed by it; in
        # gatewayd any handed dirs still trail it.
        return _appended_dirs(spec_env_path(env_path), _handed_path_dirs)
    if not isinstance(env_path, str):
        logger.debug("ignoring non-string MCP spec PATH: %s", type(env_path).__name__)
        env_path = ""
    parts = [
        *_spec_path_entries(env_path),
        *extra,
        augmented_path(os.environ.get("PATH", "")),
    ]
    return _appended_dirs(dedup_path(os.pathsep.join(filter(None, parts))), _handed_path_dirs)


def resolved_command_casing(path: str | None) -> str:
    """Restore a PATH-resolved Windows basename without resolving aliases.

    ``shutil.which`` spells the appended extension as ``PATHEXT`` does (upper
    case on a stock install), so ``demo-mcp`` resolves to ``...\\demo-mcp.EXE``
    while the file is ``demo-mcp.exe``; a launcher that dispatches on its
    ``argv[0]`` basename case-sensitively (a multiplexer shim) then refuses to
    run. The three MCP command resolvers (agent-config, dashboard probe,
    gatewayd's rewriter), ``kirocrew restart``'s respawn lookup in
    ``cli_server`` and the PATH step of ``agent._resolve_kirocrew_bin`` route
    through here so they agree on what they emit. Outside it: the ``kiro_cli`` resolver (own
    ``realpath``), and the ACP ladders, which use
    ``acp.launch._normalize_exe_casing``.

    The spelling comes from the matching parent-directory entry, keeping the
    lexical route and a symlink's own name; ``os.path.realpath`` would follow
    the alias. ``None`` becomes ``""``. POSIX paths are returned unchanged.
    """
    if not path:
        return ""
    if not platform_compat.IS_WINDOWS:
        return path
    parent, name = os.path.split(path)
    if not name:
        return path
    folded = ntpath.normcase(name)
    matches: list[str] = []
    try:
        with os.scandir(parent or os.curdir) as entries:
            for entry in entries:
                if entry.name == name:
                    return path
                if ntpath.normcase(entry.name) == folded:
                    matches.append(entry.name)
    except OSError:
        return path
    # A case-sensitive Windows directory may legally contain ambiguous names.
    # Never turn the requested launcher into a different directory entry.
    if len(matches) != 1:
        return path
    return path[: -len(name)] + matches[0]


def saved_command_casing(path: str) -> str:
    """Fix the case of a saved absolute command's PATHEXT extension.

    A saved ``shutil.which`` result such as ``...\\demo-mcp.EXE`` is accepted
    verbatim by every resolver, so it is repaired here: only when the stem
    matches the on-disk entry exactly and the extension differs in case alone.
    Any other spelling, a stem in different case included, is the operator's
    own and is returned unchanged.
    """
    repaired = resolved_command_casing(path)
    if repaired == path:
        return path
    stem, ext = os.path.splitext(os.path.basename(path))
    new_stem, new_ext = os.path.splitext(os.path.basename(repaired))
    if stem == new_stem and ext != new_ext:
        return repaired
    return path


def mcp_runtime_path(base_path: str = "") -> str:
    """Contributed MCP directories, then :func:`augmented_path` unchanged.

    For an INHERITED process PATH such as the gateway daemon's.
    :func:`mcp_search_path` would treat inherited entries as spec pins and move
    them ahead of the managed launcher dirs.

    Contributed dirs (``mcp.extra_path_dirs``, :func:`register_mcp_path_dirs`)
    LEAD, so an operator overriding a wrong built-in guess gets their own dir;
    a duplicate of a built-in guess appears once, at the front.
    :func:`augmented_path` follows as one block in its own order. With nothing
    contributed the result is byte-identical to ``augmented_path(base_path)``.

    Read at spawn time: an edited ``mcp.extra_path_dirs`` governs the next
    daemon, not the running one (the section comment above says why an adopted
    daemon never receives a new PATH).
    """
    path = augmented_path(base_path)
    extra = _dedup_dirs(_extra_mcp_path_dirs())
    if not extra:
        return path
    return os.pathsep.join(_dedup_dirs([*extra, *path.split(os.pathsep)]))


def append_mcp_path_dirs(path: str) -> str:
    """*path* with the contributed MCP dirs appended AFTER every entry, for an agent child.

    kiro-cli resolves a bare-name server command against the PATH it inherits, and
    its spec carries no contributed dir (:func:`spec_env_path`), so a gateway whose
    PATH lacks one (a service installed from a non-login shell) starts no such
    server. The dirs TRAIL, unlike :func:`mcp_runtime_path`, because the agent's
    shell resolves against this PATH too: they only supply names found nowhere
    else. Every existing entry, an empty (cwd) one too, is kept verbatim. Computed
    per spawn, stored nowhere. A ``~user`` entry may block on lookup: run off-loop.
    """
    return _appended_dirs(path, _dedup_dirs(_extra_mcp_path_dirs()))


def _appended_dirs(path: str, dirs: Sequence[str]) -> str:
    """*path* with each of *dirs* it lacks appended; every entry of *path* kept verbatim."""
    present = {os.path.normcase(os.path.normpath(p)) for p in path.split(os.pathsep) if p}
    norm = os.path.normcase
    added = [d for d in dirs if norm(os.path.normpath(d)) not in present]
    return os.pathsep.join([p for p in (path, *added) if p]) if added else path


# Env keys a spec's declared ``env`` must never set on a process WE spawn.
#
# Both families execute attacker-controlled code in the LAUNCHER — the process
# that goes on to establish confinement — so they run before any sandbox exists:
#
# * ``LD_*`` / ``DYLD_*`` are dynamic-loader channels honoured by every
#   ELF/Mach-O binary in the spawn chain, the sandbox wrapper included.
# * The ``PYTHON`` namespace matters because Kiro Crew's Linux sandbox launcher
#   IS a Python process: ``sandbox.namespace_argv`` returns
#   ``[<interpreter>, "-I", "-S", <generated script>, *argv]`` (sandbox_argv.py), and
#   that interpreter starts with the env we hand ``Popen``. A declared
#   ``PYTHONPATH`` carrying ``sitecustomize.py`` — or a shadowing ``os.py`` —
#   would be imported at interpreter startup, i.e. before ``unshare`` and before
#   the target is exec'd. ``PYTHONSTARTUP``/``PYTHONHOME`` are the same channel.
#   ``PYTHONUSERBASE`` is too: it relocates user-site, whose ``.pth`` files are
#   EXECUTED during startup.
#
# NOTE the ``PYTHON`` entry covers that whole namespace by prefix, but this is
# still a PREFIX set rather than a general glob: it does not cover ``HOME``,
# which also derives the user-site path when ``PYTHONUSERBASE`` is unset, and
# stripping ``HOME`` from a spec overlay would break servers that legitimately
# need it. The launcher's ``-I -S`` is what
# actually closes that class (site processing never happens, so no ``.pth`` runs
# whatever the paths point at); these prefixes are defense in depth for it and the
# primary control for any future launcher that forgets those flags.
#
# ``PYTHON`` is denied as a NAMESPACE, not as a list of the dangerous names in
# it, for the same reason ``KIROCREW_`` is below: an enumeration cannot cover the
# variable nobody has added yet. ``python3 --help-env`` documents 29 ``PYTHON*``
# variables on 3.12 alone, plus platform-only spellings like
# ``PYTHONEXECUTABLE``, and several are execution channels rather than
# preferences -- ``PYTHONPATH`` places a ``sitecustomize`` module,
# ``PYTHONSTARTUP`` names a file, ``PYTHONBREAKPOINT`` takes a dotted callable
# and imports it, ``PYTHONWARNINGS`` resolves a dotted filter category through
# ``warnings._getcategory``'s ``__import__``, ``PYTHONHOME`` and
# ``PYTHONPLATLIBDIR`` move where the standard library is found. Naming them
# one at a time was tried and did not converge: this set reached six entries by
# accretion while 23 documented siblings stayed open.
#
# The cost is a benign ``PYTHON*`` variable in a spec being refused --
# ``PYTHONUNBUFFERED=1`` on a user's own Python MCP server is the realistic
# example. That is a logged refusal rather than a broken server (see the
# asymmetry note below), and ``denied_spec_env_keys`` names the key so the probe
# explains itself instead of reading as a bug. Every first-party ``PYTHON*`` use
# in this tree sets the variable directly on a child process rather than
# declaring it in a spec ``env``, so none of them route through here.
#
# Prefix-matched, case-insensitively (Windows env is case-insensitive).
#
# KNOWN ASYMMETRY, accepted deliberately: ``emit_env`` does NOT strip these, so
# a kiro-cli session still receives a declared ``PYTHONPATH`` — kiro-cli spawns
# the server itself and no Python launcher of ours is in that chain. A Python
# MCP server configured through ``env.PYTHONPATH`` therefore works in a session
# while its PROBE reports an error, which is a visible, logged inconsistency
# rather than a silent one (each dropped key warns). Closing it properly means
# teaching the launcher to apply child env AFTER confinement, which belongs to
# the sandbox module; letting the variable into the launcher instead would trade
# a reporting inconsistency for arbitrary unsandboxed execution.
_SPEC_ENV_DENIED_PREFIXES: tuple[str, ...] = (
    "LD_",
    "DYLD_",
    "PYTHON",
)

# The env namespace Kiro Crew reserves for ITSELF. A spec-declared ``env`` may
# not set any key in it.
#
# This is an AUTHORIZATION boundary, and it is a different class from the loader
# prefixes above — not a variant of them. Several ``KIROCREW_*`` variables are
# how the gateway tells a process it spawns WHO IS CALLING, and the consumers
# treat them as vouched-for:
#
# * ``KIROCREW_CLI`` — no consumer reads it. It is covered because the deny is on
#   the NAMESPACE rather than on a list of keys, which is the same property that
#   covers the next identity variable somebody adds.
# * ``KIROCREW_SESSION_KEY`` / ``KIROCREW_HOST_PID`` — two of the three sources
#   ``mcp_core._resolve_session_key_strict()`` accepts, chosen precisely because
#   they are, in its own words, sources "the gateway authors and an agent cannot
#   write". A spec overlay authoring one makes that claim false, which is worse
#   than the loader class: it corrupts the resolver the ownership checks are
#   built on rather than the process that hosts them. These two are the live
#   reason this boundary exists.
# * ``KIROCREW_OWNER_ID`` / ``KIROCREW_INTERNAL_SECRET`` — the Slack owner
#   identity and the loopback shared secret. ``cron_script`` already denies these
#   two on its own path; putting them here extends the same control to the probe,
#   which had no such deny.
#
# Denying the NAMESPACE rather than those five keys is deliberate. Dozens of
# ``KIROCREW_*`` variables are read across the tree today, several of them
# security-relevant beyond identity (sandbox level, approval mode, admission
# policy), and a key-by-key list fails open for the next one somebody adds —
# the reviewable property we want is "a config cannot author our namespace",
# which a prefix states and a list only approximates.
#
# Nothing legitimately needs the namespace in a spec overlay. Every caller of
# this sanitizer builds its child env from ``os.environ`` FIRST and overlays the
# spec on top (``cron_script._clean_cron_env()``, ``mcp_discovery``'s
# ``dict(os.environ)``), so a gateway-authored ``KIROCREW_*`` value is INHERITED
# either way. Denying it here removes only a config file's ability to OVERRIDE
# one — exactly the capability being abused, and nothing else. Kiro Crew's own
# spawn paths set these variables directly on the child env (``apps.backend``'s
# ``KIROCREW_APP_NAME``, the gateway's ``KIROCREW_MCP_TARGET_*``). App MCP
# registration also puts some in an app entry's ``env`` (the host CLI pin's home,
# the app's name and data folder); a server this sanitizes starts without them.
#
# Prefix-matched case-insensitively, like the loader set above.
_SPEC_ENV_RESERVED_PREFIXES: tuple[str, ...] = ("KIROCREW_",)
#: Keys in the reserved namespace a declaration may still carry: they tell Kiro
#: Crew how to launch the server (``acp.kas_mcp_lazy_launch`` reads
#: ``KIROCREW_MCP_LAZY``) and name no caller, so no authorization check reads them.
SPEC_ENV_LAUNCH_HINTS: frozenset[str] = frozenset({"KIROCREW_MCP_LAZY"})


def _launch_hint(folded: str) -> bool:
    """*folded* is a launch hint the runtime fabric reads; off, none is (main's drop)."""
    from kiro_crew.edition_locks import runtime_fabric_on

    return runtime_fabric_on() and folded in SPEC_ENV_LAUNCH_HINTS


def sanitize_spec_env(
    pairs: Iterable[tuple[str, str]], *, pinned: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Drop loader-injection and reserved-namespace keys from a spec env.

    For paths that let a config-declared ``env`` reach a child process. Two
    shapes qualify and both are covered: a spawn path that launches the child
    ITSELF (the probe), and a path that EMITS the env into an agent spec for
    ``kiro-cli`` to launch from (``agent._enforce_managed_mcp_ownership``, for
    a managed server's entry merged out of the agent-writable
    ``agent.json``). The launcher's identity does not change the argument --
    what matters is that config-file text becomes a child's environment.

    That second caller does NOT disturb the ``emit_env`` asymmetry noted above.
    The asymmetry protects a USER'S OWN Python MCP server, which may
    legitimately be configured through ``env.PYTHONPATH``; the managed
    population is ours, its ``command``/``args`` are ours, and it runs as the
    entry point holding the internal API secret, so no declared loader or
    namespace variable on it is legitimate in the first place.

    The declared env is config-file
    text -- the same trust level as the command itself, which those paths
    already refuse to run unsandboxed -- so a key that executes code in the
    launcher before confinement is established must not pass through.

    Two independent classes are dropped, for two different reasons:

    * ``_SPEC_ENV_DENIED_PREFIXES`` — loader/interpreter channels that execute
      code in the launcher before confinement exists.
    * ``_SPEC_ENV_RESERVED_PREFIXES`` — Kiro Crew's own namespace, which carries
      the caller identity our authorization checks read. Sandboxing does not
      mitigate this one at all: confinement bounds what the child may touch, not
      whose jobs Kiro Crew believes the child is entitled to. That is why "the
      command is equally config-authored, and it runs sandboxed" does not settle
      this class the way it settles the command itself. This prefix set is depth,
      not the authorization control, and it cannot be: it stops the ``env`` block
      from spelling an identity key, while the same config's ``command`` field
      reaches the identical consumer (``sh -c 'KIROCREW_SESSION_KEY=... exec
      ...'``). The control belongs at the CONSUMER, which must not grant
      authority from ambient environment at all. Keep this set regardless:
      ``KIROCREW_SESSION_KEY`` / ``KIROCREW_HOST_PID`` have legitimate producers,
      so for them the consumer-side answer is a strict resolver, and this prefix
      keeps a config out of the overlay it reads.

    Matching is case-INSENSITIVE on purpose: Windows environment variables
    are case-insensitive, so ``pythonpath`` reaches Python exactly like
    ``PYTHONPATH`` there. On POSIX a lowercase spelling is inert, and
    dropping it anyway costs a benign oddly-named variable at most — the
    asymmetry (fail closed everywhere vs. bypass on one OS) decides it.
    Dropped keys are logged at WARNING: a spec relying on one is broken by
    policy, not by accident, and silence would read as the credential-drop
    bug this sanitizer's caller exists to fix.

    An entry whose key or value is not a string is dropped for a different
    reason -- not policy but type. The signature promises ``str -> str`` and
    every caller builds ``pairs`` from parsed JSON, so without this the
    ill-typed value reaches an emitted spec whose schema is a string map.

    *pinned* is the env Crew writes on its own managed entries
    (``agent._managed_mcp_env``). A reserved entry equal to one of those pairs,
    in key spelling and value, is still dropped, but without the WARNING: it is
    Crew's own value read back (the ``KIROCREW_HOME`` pin the last rebuild
    wrote), not a config declaring the namespace. Only the log differs; the
    returned mapping is the same with or without *pinned*.
    """
    pinned = pinned or {}
    out: dict[str, str] = {}
    for key, value in pairs:
        # Honor this function's own str -> str signature. Every caller builds
        # `pairs` from parsed JSON, where a value may be any JSON type, so an
        # `env` of {"PORT": 3000} would otherwise be copied through into an
        # emitted spec whose schema is a string map -- and a spec kiro-cli
        # rejects costs the user every Crew MCP tool, from one mistyped config
        # value. Dropped rather than coerced with str(), matching how a
        # malformed non-dict `env` is dropped by the managed-entry caller: a
        # value we invent is not the one the user wrote. A non-string KEY is
        # unreachable from JSON (object keys are always strings) but would
        # crash `key.upper()` below, so it is guarded in the same place.
        if not isinstance(key, str) or not isinstance(value, str):
            logger.warning(
                "dropping spec env entry %r: keys and values must be strings, got "
                "key %s and value %s",
                key,
                type(key).__name__,
                type(value).__name__,
            )
            continue
        folded = key.upper()
        if any(folded.startswith(p) for p in _SPEC_ENV_DENIED_PREFIXES):
            logger.warning("dropping spec env key %r: loader/interpreter injection channel", key)
            continue
        if not _launch_hint(folded) and any(
            folded.startswith(p) for p in _SPEC_ENV_RESERVED_PREFIXES
        ):
            if pinned.get(key) == value:
                continue
            # Distinct message on purpose: reporting a forged KIROCREW_CLI as a
            # "loader injection channel" would send the next reader looking for a
            # sandbox-escape that is not there, and hide the one that is.
            logger.warning(
                "dropping spec env key %r: the KIROCREW_ namespace is reserved for "
                "the gateway's own caller-identity channel and cannot be declared "
                "by a config",
                key,
            )
            continue
        out[key] = value
    return out


def denied_spec_env_keys(env: "Mapping[str, object]") -> list[str]:
    """The keys :func:`sanitize_spec_env` would drop from *env*, in spec order.

    Exists so a caller can EXPLAIN itself. The sanitizer's WARNING lands in the
    gateway log, which is not where someone staring at a red status badge is
    looking: a Python server configured through ``env.PYTHONPATH`` probes as an
    error while working fine in a session, and without naming the dropped key
    that reads as a probe bug rather than a policy decision.

    Deliberately covers the LOADER prefixes only, not
    ``_SPEC_ENV_RESERVED_PREFIXES``. The consumer
    (``mcp_discovery._note_denied_env``) tells the reader the drop happens
    because the key "execute[s] in the sandbox launcher before confinement, so
    the probe cannot honour them — a session still does", and every clause of
    that is false for a reserved key: it is not a launcher-execution channel, and
    a session must not honour a forged caller identity either. Reserved-namespace
    drops are therefore log-only. A spec declaring one is a policy violation to
    be recorded, not a working server to be apologised to — so this stays the
    "here is why your legitimate config was refused" surface, and does not become
    a hint sheet for the identity boundary.
    """
    return [
        k
        for k in env
        if isinstance(k, str) and any(k.upper().startswith(p) for p in _SPEC_ENV_DENIED_PREFIXES)
    ]


def spec_path_key(env: "Mapping[str, object]") -> str | None:
    """The key under which *env* declares a PATH, or ``None``.

    A spec written on Windows legitimately says ``"Path"``; an exact lookup
    would miss it and the fragment would REPLACE the child's inherited PATH.
    Matched case-insensitively on every platform, since a config authored on
    Windows may be copied to a POSIX host. The caller's key is returned to read
    the value; :func:`emit_env` writes the result under canonical ``PATH``.
    With BOTH spellings present, exact ``PATH`` wins, as a POSIX child would.
    """
    if "PATH" in env:
        return "PATH"
    for key in env:
        if isinstance(key, str) and key.upper() == "PATH":
            return key
    return None


def emit_env(env: dict) -> dict:
    """Normalize an MCP spec's ``env`` for emission into a consumed config file.

    The one normalization point for every surface another process launches MCP
    servers from: the agent config (kiro-cli), the kiro-global ``mcp.json``
    (ACP runtime) and the Claude Code ``~/.mcp.json`` sidecar. Each applies a
    declared ``env`` per key (see :func:`spec_env_path`), so a writer that skips
    expansion starts a server that works under the probe and dies in a session.

    Returns a NEW dict; the caller's env is never mutated. A STRING ``PATH``,
    empty included, is expanded via :func:`spec_env_path` as the probe does (raw
    ``""`` would give the child NO path). A NON-string passes through verbatim
    so the consumer's own rejection surfaces the config error. Other keys pass
    through untouched.

    The key is found case-insensitively (:func:`spec_path_key`) and emitted as
    canonical ``PATH``, alternate spellings dropped: the probe applies it as
    ``PATH``, the only spelling a POSIX child honours. Nothing is lost on POSIX,
    since the expansion appends the inherited PATH.
    """
    key = spec_path_key(env)
    if key is None:
        return dict(env)
    path = env[key]
    if not isinstance(path, str):
        # Malformed value: pass the whole env through untouched, author's
        # spelling included, so the config error stays visible.
        return dict(env)
    out = {k: v for k, v in env.items() if not (isinstance(k, str) and k.upper() == "PATH")}
    out["PATH"] = spec_env_path(path)
    return out


#: The variables a stdio MCP ``args`` element may reference. Only home and
#: login-name spellings: kiro-cli expands ``${VAR}`` in a declared ``env`` map
#: but never in ``args``, so a launch path written as ``${HOME}/...`` reaches
#: the child literally. Any wider set would put an arbitrary variable's VALUE on
#: argv (world-readable through ``/proc/<pid>/cmdline``) and into the emitted
#: agent spec, which agents can write -- a spec naming
#: ``${AWS_SECRET_ACCESS_KEY}`` must stay a literal.
_SPEC_ARG_VARS = frozenset({"HOME", "USER", "LOGNAME", "USERPROFILE", "USERNAME"})


def expand_spec_args(args: Any, *, server: str | None = None) -> Any:
    """Resolve home and login-name references in a stdio MCP spec's ``args``.

    Uses the gateway's declared-env expander with a source holding only
    :data:`_SPEC_ARG_VARS`, so any other name stays literal. A set-but-empty
    variable is left out too, so ``${HOME}/x`` never collapses to ``/x``. Plain
    text substitution, never a shell. The import is function-local because the
    rewriter imports this module.

    On Windows a missing ``HOME``/``USER`` is filled from ``USERPROFILE``/
    ``USERNAME``, so a POSIX-written ``${HOME}`` resolves to the same home
    ``Path.home()`` uses there instead of reaching the child literally.

    Returns a NEW list, leaving the caller's config untouched. Non-string
    elements and a non-list ``args`` pass through, so a malformed spec keeps
    its own error.
    """
    if not isinstance(args, list):
        return args
    from kiro_crew.mcp_gateway.rewriter import _expand_env_placeholders

    source = {name: value for name in _SPEC_ARG_VARS if (value := os.environ.get(name))}
    # The twins are read from this filtered source, so no name outside
    # _SPEC_ARG_VARS is read and no other value reaches argv.
    source.update(windows_twin_fills(source))
    return [
        _expand_env_placeholders(a, source=source, server=server) if isinstance(a, str) else a
        for a in args
    ]


def windows_twin_fills(source: Mapping[str, str]) -> dict[str, str]:
    """The ``HOME``/``USER`` values *source* lacks, read from their Windows twins.

    Windows keeps the home and login name in ``USERPROFILE``/``USERNAME`` and the
    process may have no ``HOME``/``USER``, so a POSIX-written ``${HOME}`` would
    stay literal. A name missing or empty in *source* is filled from its twin,
    the one home ``Path.home()`` resolves there (see managed_mcp.py's
    ``_HOME_DERIVING_ENV_KEYS``); a set one still wins. ``{}`` off Windows.
    """
    if not platform_compat.IS_WINDOWS:
        return {}
    return {
        name: value
        for name, twin in (("HOME", "USERPROFILE"), ("USER", "USERNAME"))
        if not source.get(name) and (value := source.get(twin))
    }


def activate_mise(env: MutableMapping[str, str] | None = None) -> list[str]:
    """Merge mise's resolved environment into *env* (defaults to ``os.environ``).

    Run once at gateway start so every spawned subprocess (MCP servers, script
    crons, kiro-cli) inherits the user's mise toolchain as a shell would. Without
    it a Node MCP server runs on system ``/usr/bin/node`` (v18 on AL2), fails
    "version 20 or higher is required" on stderr, and shows only as "MCP server
    disconnected during 'initialize' call".

    Best-effort: returns ``[]`` when mise is absent, ``KIROCREW_NO_MISE`` is set,
    or invoking/parsing fails; the gateway always starts. Returns the sorted
    names of vars added or changed, for logging. ``mise env --json`` emits only
    mise-managed vars, so the merge is bounded; it runs from ``$HOME`` so the
    user's GLOBAL config applies, not a ``.mise.toml`` in the daemon's cwd.
    First :func:`_pin_mise_dirs` sets mise's own dirs, so a child that changes
    ``HOME`` keeps a working shim instead of one that execs itself forever.
    """
    target = os.environ if env is None else env
    if target.get("KIROCREW_NO_MISE"):
        logger.debug("mise activation skipped: KIROCREW_NO_MISE set")
        return []
    mise = _mise_bin()
    if not mise:
        return []
    pinned = _pin_mise_dirs(target, str(Path.home()))
    try:
        proc = subprocess.run(
            [mise, "env", "--json"],
            capture_output=True,
            **UTF8_TEXT,
            timeout=10,
            env=dict(target),
            cwd=str(Path.home()),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("mise activation skipped: %s", type(exc).__name__)
        return pinned
    if proc.returncode != 0:
        # Imported here rather than at module scope: the platform package is
        # heavy and ``env`` is imported during interpreter bootstrap. Redact
        # the WHOLE stream, then keep the TAIL where mise prints its error.
        from kiro_crew.platform.context import redact_log_via_context

        logger.debug(
            "mise env --json exited %s: %s",
            proc.returncode,
            redact_log_via_context(proc.stderr.strip())[-200:],
        )
        return pinned
    try:
        resolved = json.loads(proc.stdout)
    except ValueError as exc:
        logger.debug("mise env --json unparsable: %s", type(exc).__name__)
        return pinned
    if not isinstance(resolved, dict):
        return pinned
    changed = list(pinned)
    for key, value in resolved.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if target.get(key) != value:
            target[key] = value
            changed.append(key)
    return sorted(changed)


def resolve_krb5_ccname(env: dict[str, str]) -> None:
    """Point *env* at a FILE: Kerberos ccache, mutating it in place.

    On AL2023 the default ``krb5.conf`` uses ``KEYRING:persistent:<uid>`` for
    the ccache.  The Linux sandbox starts every agent child in a new user
    namespace, and the kernel keeps persistent (and user) keyrings per user
    namespace, so inside the sandbox ``KEYRING:persistent:<uid>`` resolves to a
    fresh, EMPTY keyring rather than the one ``kinit`` filled in the user's
    terminal.  A child (kiro-cli / claude / an MCP server it starts) inheriting
    that default sees no ticket, and Kerberos-gated MCP servers fail with
    "no Kerberos ticket" even though ``klist`` in the user's shell shows one.
    A FILE: cache is a plain file, so it reads the same on both sides.

    This mirrors :func:`_resolve_ssh_auth_sock` in ``acp.client``: repair the
    credential pointer at spawn time rather than trusting the daemon's stale
    env.  Resolution rules:

    * If ``KRB5CCNAME`` already names a non-default scheme (``FILE:`` operator
      override, or a platform-native ``KCM:`` / ``DIR:`` / ``API:`` cache),
      leave it — the caller already has a working, non-keyring ccache.
    * Only act on Linux: the ``/tmp/krb5cc_<uid>`` workaround targets the
      AL2023 ``KEYRING:persistent`` default.  On macOS the default is the
      ``KCM:`` daemon, so blindly pointing at a stale ``/tmp`` file (e.g. left
      by a prior Linux session or container mount) would hijack a working
      ccache — gate the whole thing on ``sys.platform == "linux"``.
    * Else, if ``/tmp/krb5cc_<uid>`` resolves to a regular file we own, point
      at it.
    * Else, do nothing — no ticket to find; let the MCP surface its own
      auth error rather than masking it.  When the cache the child is left on
      is a per-namespace keyring (``KEYRING:persistent:`` / ``KEYRING:user:``),
      log a single warning per process naming the remedy (see
      :func:`krb5_keyring_ccache`), so the failure is not silent.

    The candidate lives in ``/tmp`` (world-writable, sticky-bit), so we ``lstat``
    it first and require ownership by the current uid.  We do NOT reject a
    uid-owned symlink: sssd-krb5 / systemd-pam-krb5 legitimately ship
    ``/tmp/krb5cc_<uid>`` as a symlink into ``/run/user/<uid>/krb5cc/...`` — the
    exact keyring-default distros this fix targets.  For a uid-owned symlink we
    follow it (``os.stat``) and require the *resolved* target to be a regular
    file owned by the current uid.  A symlink or file owned by anyone else is
    rejected, which preserves the co-tenant defense (a foreign user cannot plant
    ``/tmp/krb5cc_<victim_uid>`` and have us trust it).

    ``KRB5CCNAME`` is intentionally absent from the MCP-gateway scrub list
    (``mcp_gateway.manager._SENSITIVE_ENV_PREFIXES``), so a value set here
    propagates to pooled backends as well.
    """
    current = env.get("KRB5CCNAME", "")
    # FILE: = explicit operator override; KCM:/DIR:/API: = platform-native
    # schemes (KCM: is the macOS default). Any of these is already a working,
    # subprocess-visible ccache — never override it.
    if current.startswith(("FILE:", "KCM:", "DIR:", "API:")):
        return
    # The /tmp/krb5cc_<uid> workaround only applies to the Linux kernel-keyring
    # default. On macOS/other platforms the keyring-isolation problem does not
    # exist and a stray /tmp file must not hijack the native ccache. Routing
    # through ``platform_compat`` (rather than a raw ``sys.platform`` compare)
    # keeps this consistent with the rest of the codebase's POSIX/Linux gates
    # and gives Windows the same no-op behaviour it needs (no ``os.getuid``).
    if not platform_compat.IS_LINUX:
        return
    cache = usable_file_ccache()
    if cache is not None:
        env["KRB5CCNAME"] = f"FILE:{cache}"
        logger.debug("resolved KRB5CCNAME to FILE:%s", cache)
        return
    _warn_keyring_ccache_once(env)


def usable_file_ccache() -> str | None:
    """Return the ``/tmp/krb5cc_<uid|user>`` path a child can use, else ``None``.

    Linux only (callers gate on :data:`platform_compat.IS_LINUX`).  A candidate
    that exists but fails :func:`_reject_reason` is logged at debug.
    """
    # The kernel's default FILE ccache is named by numeric UID
    # (``/tmp/krb5cc_<uid>``) — this is also what the documented workaround
    # ``kinit -c /tmp/krb5cc_$(id -u)`` produces.  Some setups instead use the
    # login name, so check that as a fallback.  ``getpass.getuser()`` is only
    # evaluated for the fallback path.
    candidates = [f"/tmp/krb5cc_{os.getuid()}"]
    try:
        candidates.append(f"/tmp/krb5cc_{getpass.getuser()}")
    except Exception as exc:  # getuser() can raise without a passwd entry / env
        logger.debug("krb5 ccache username fallback skipped: %s", type(exc).__name__)
    rejected: list[str] = []
    for cache in candidates:
        reason = _reject_reason(cache)
        if reason is None:
            return cache
        if reason != "absent":
            # A candidate physically exists but failed the ownership/type gate.
            # Log it so this is distinguishable from the plain "no ccache" case —
            # otherwise it reproduces the silent-failure gap this resolver fixes.
            rejected.append(f"{cache} ({reason})")
    if rejected:
        logger.debug("KRB5CCNAME left unset; rejected ccache candidate(s): %s", ", ".join(rejected))
    return None


def _reject_reason(cache: str) -> str | None:
    """Return ``None`` if *cache* is a usable FILE ccache, else a rejection reason.

    Accepts a regular file owned by us, or a uid-owned symlink whose resolved
    target is a regular file owned by us (sssd/systemd ship the ccache as a
    symlink into ``/run/user/<uid>/krb5cc/...``).  Rejects anything owned by
    another uid — a co-tenant on a shared ``/tmp`` cannot make us trust a
    planted file or symlink.

    Reasons are coarse, log-only labels (``absent`` means the path does not
    exist, i.e. the ordinary no-op case — callers skip logging it).
    """
    uid = os.getuid()
    try:
        st = os.lstat(cache)  # lstat: inspect the link itself, do not follow yet
    except OSError:
        return "absent"
    if stat.S_ISLNK(st.st_mode):
        # A foreign-owned symlink is an attack vector; a uid-owned one may
        # legitimately point at /run/user/<uid>/krb5cc/... — follow and validate.
        if st.st_uid != uid:
            return "foreign-owned-symlink"
        try:
            st = os.stat(cache)  # resolves the symlink to its target
        except OSError:
            return "dangling-symlink"
        if not stat.S_ISREG(st.st_mode):
            return "symlink-target-not-regular"
        if st.st_uid != uid:
            return "symlink-target-foreign-owned"
        return None
    if not stat.S_ISREG(st.st_mode):
        return "not-regular"
    if st.st_uid != uid:
        return "foreign-owned"
    return None
