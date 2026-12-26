"""Folders whose files a program outside the sandbox runs later, sealed read-only.

A sandboxed command that writes a systemd user unit, a session-bus service file, a
desktop autostart entry or a user-manager environment file has a program started
OUTSIDE the sandbox, with the person's full rights, at the next login, session start or
bus call. Nothing in ordinary agent work writes these folders, so the namespace
launcher seals them read-only at every tier, beside kiro-cli's trusted files: they ride
``PlanHost.kiro_agents_targets`` (``sandbox_argv._live_plan_host``), so each is bound
over itself read-only and its parents are guarded against rename. A spawn that keeps
the session services (``keep_session_services``: Dev Fleet's pod verbs, which write
their own user units) gets none of them: it reaches the user manager anyway.

* Linux: :data:`LINUX_RUN_LATER_DIRS` under ``$HOME``, plus the same folders under the
  gateway's own absolute ``XDG_CONFIG_HOME`` / ``XDG_DATA_HOME`` when those are set,
  under each absolute ``XDG_CONFIG_DIRS`` / ``XDG_DATA_DIRS`` entry inside the home (the
  user manager and the bus search those too), and under :data:`FLATPAK_EXPORTS_SHARE`.
* macOS: no folder (``kirocrew service install`` writes ``~/Library/LaunchAgents``).

The namespace launcher seals only a name that exists, and a folder created later would
be writable, so :func:`materialize_run_later_dirs` creates each absent default folder
(0o700) before a Linux spawn. An empty unit, service, autostart or environment folder
reads the same as none.

Files are sealed only when they exist, and never created: an empty one is not safe to
create (an empty ``~/.bash_profile`` stops bash reading ``~/.profile``, an empty
``~/.xinitrc`` ends the X session at once).

* The X session and PAM files (:data:`X_SESSION_FILES`, Linux): at every tier.
* The shell start files (:data:`SHELL_START_FILES`) and the global git files
  (:data:`GIT_GLOBAL_FILES`, which the person's next ``git`` runs programs from):
  only at the tiers in :data:`START_FILE_TIERS`. People ask an agent to add a line to
  them in ordinary work, so at ``standard`` they stay writable, a stated limit.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Callable, Mapping
from pathlib import Path, PurePath, PurePosixPath

from kiro_crew import platform_compat
from kiro_crew.terminal_safe import safe_terminal_line

#: The home the namespace spawn creates the absent run-later folders in. A module
#: binding, so the test floor points it at each test's own home
#: (``conftest_floor_home._SHARED_KIRO_PATHS``) and a suite run creates nothing in the
#: real one.
_DEFAULT_RUN_LATER_HOME = Path.home()

# Logged under the sandbox's name, like the other seals' materialisers.
logger = logging.getLogger("kiro_crew.sandbox")

#: ``$HOME``-relative folders a program outside the sandbox loads from later, on Linux:
#: the systemd user manager's configuration and units (``user/``, ``user.control/``,
#: ``user.conf``, ``user.conf.d/``), the units of per-user packages, the session bus's
#: activatable services, the desktop's autostart entries and the user manager's
#: environment generator input, and the user ``systemd-tmpfiles`` rules (its user unit
#: runs them at login, and a rule can write any file of the person's). Also mise's
#: config and state folders: the gateway runs ``mise env`` at every start and takes
#: the variables its global config (and every config its trust list in the state
#: folder names) sets (``env.activate_mise``).
LINUX_RUN_LATER_DIRS = (
    ".config/systemd",
    ".local/share/systemd",
    ".local/share/dbus-1",
    ".config/autostart",
    ".config/environment.d",
    ".config/user-tmpfiles.d",
    ".local/share/user-tmpfiles.d",
    ".config/mise",
    ".local/state/mise",
)

#: The :data:`LINUX_RUN_LATER_DIRS` entries that are mise's, not the desktop's.
_MISE_RELS = frozenset({".config/mise", ".local/state/mise"})

#: ``$HOME``-relative files the X session or PAM reads at login, Linux only; sealed when
#: present, at every tier.
X_SESSION_FILES = (".pam_environment", ".xprofile", ".xsessionrc", ".xinitrc", ".xsession")

#: ``$HOME``-relative shell start files (and fish's start and autoload folders), both
#: backends; sealed when present, at :data:`START_FILE_TIERS` only.
SHELL_START_FILES = (
    ".bashrc",
    ".bash_profile",
    ".bash_login",
    ".bash_logout",
    ".profile",
    ".zshrc",
    ".zshenv",
    ".zprofile",
    ".zlogin",
    ".zlogout",
    ".config/fish/config.fish",
    ".config/fish/conf.d",
    ".config/fish/functions",
)

#: ``$HOME``-relative global git files: ``core.fsmonitor``, a filter or an alias there
#: runs in the person's next ``git`` in any repository. Same switch as the shell files.
#: ``~/.git-credentials`` is not one: the credential store writes it.
GIT_GLOBAL_FILES = (".gitconfig", ".config/git/config", ".config/git/attributes")

#: zsh reads these from ``$ZDOTDIR`` instead of ``$HOME`` when it is set.
_ZSH_FILES = (".zshrc", ".zshenv", ".zprofile", ".zlogin", ".zlogout")

#: The one switch for the shell start files and the global git files: the tiers that
#: seal them.
START_FILE_TIERS = frozenset({"cc", "strict"})

#: Which XDG variable replaces which ``$HOME``-relative prefix.
_XDG_PREFIXES = (
    (".config/", "XDG_CONFIG_HOME"),
    (".local/share/", "XDG_DATA_HOME"),
    (".local/state/", "XDG_STATE_HOME"),
)

#: Which XDG search list stands beside which ``$HOME``-relative prefix.
_XDG_DIRS_PREFIXES = ((".config/", "XDG_CONFIG_DIRS"), (".local/share/", "XDG_DATA_DIRS"))

#: ``$HOME``-relative: Flatpak's per-user folder, and its exports folder, which Flatpak's
#: user-environment generator adds to the user manager's ``XDG_DATA_DIRS``. The gateway
#: may not share that environment, so the exports folder is named outright.
_FLATPAK_HOME = ".local/share/flatpak"
FLATPAK_EXPORTS_SHARE = f"{_FLATPAK_HOME}/exports/share"

#: The folders under :data:`FLATPAK_EXPORTS_SHARE` created for the seal, when the person
#: uses Flatpak: the ones the user manager, the session bus and ``systemd-tmpfiles
#: --user`` load from.
_FLATPAK_CREATED = ("systemd", "dbus-1", "user-tmpfiles.d")


def _xdg_spellings(home: str, env: Mapping[str, str]) -> list[str]:
    """The Linux folders under every other folder that stands for a home-relative prefix.

    The gateway's own absolute ``XDG_*_HOME``; each absolute ``XDG_*_DIRS`` entry inside
    the home (one outside it is the system's, and a home of ``/`` has no inside); and the
    Flatpak exports folder, under the home and under an absolute ``XDG_DATA_HOME``, where
    Flatpak keeps its per-user folder when that is set.
    """
    homes = list(dict.fromkeys((os.path.normpath(home), os.path.realpath(home))))
    # Each base says whether it is mise's own: mise reads only its config and state
    # homes, never an ``XDG_*_DIRS`` search entry or Flatpak's exports folder.
    bases: list[tuple[str, str, bool]] = []
    for prefix, var in _XDG_PREFIXES:
        if os.path.isabs(env.get(var, "")):
            bases.append((prefix, env[var], True))
    for prefix, var in _XDG_DIRS_PREFIXES:
        for entry in env.get(var, "").split(os.pathsep):
            if (
                os.sep not in homes
                and os.path.isabs(entry)
                and _inside_any(os.path.normpath(entry), homes)
            ):
                bases.append((prefix, entry, False))
    bases.append((".local/share/", os.path.join(home, FLATPAK_EXPORTS_SHARE), False))
    if os.path.isabs(env.get("XDG_DATA_HOME", "")):
        exports = FLATPAK_EXPORTS_SHARE[len(".local/share/") :]
        bases.append((".local/share/", os.path.join(env["XDG_DATA_HOME"], exports), False))
    return [
        os.path.normpath(os.path.join(base, rel[len(prefix) :]))
        for prefix, base, mise_reads in bases
        for rel in LINUX_RUN_LATER_DIRS
        if rel.startswith(prefix) and (mise_reads or rel not in _MISE_RELS)
    ]


#: The variables that move mise's config and state folders. The gateway keeps a value
#: the person set (``env_mise._pin_mise_dirs``) and runs mise with it.
_MISE_DIR_VARS = ("MISE_CONFIG_DIR", "MISE_STATE_DIR")


def _mise_override_dirs(home: str, env: Mapping[str, str]) -> list[str]:
    """Each absolute ``MISE_CONFIG_DIR`` / ``MISE_STATE_DIR`` in *env* inside the home.

    The gateway's ``mise env`` reads these folders, not the defaults, when they are
    set. One outside the home is not the sandboxed agent's to write, like an
    ``XDG_*_DIRS`` entry outside it.
    """
    homes = list(dict.fromkeys((os.path.normpath(home), os.path.realpath(home))))
    dirs: list[str] = []
    for var in _MISE_DIR_VARS:
        value = env.get(var, "")
        if os.path.isabs(value) and _inside_any(os.path.normpath(value), homes):
            dirs.append(os.path.normpath(value))
    return dirs


def _mise_dirs_in_home(home: str, env: Mapping[str, str]) -> list[str]:
    """mise's config and state folders the gateway reads, when moved inside the home.

    A ``MISE_*_DIR`` override, and the ``mise`` folder under an absolute
    ``XDG_CONFIG_HOME`` / ``XDG_STATE_HOME`` inside the home (mise's own fallback when
    no override is set). Each is created before a spawn like the defaults, since the
    seal binds only a name that exists. One outside the home is left alone.
    """
    homes = list(dict.fromkeys((os.path.normpath(home), os.path.realpath(home))))
    dirs = list(_mise_override_dirs(home, env))
    for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        value = env.get(var, "")
        if os.path.isabs(value):
            leaf = os.path.normpath(os.path.join(value, "mise"))
            if _inside_any(leaf, homes):
                dirs.append(leaf)
    return list(dict.fromkeys(dirs))


def _mise_state_dirs(home: str, env: Mapping[str, str]) -> list[str]:
    """Every spelling of mise's state folder, each resolved one beside it."""
    dirs = [os.path.join(home, ".local", "state", "mise")]
    for var, leaf in (("XDG_STATE_HOME", "mise"), ("MISE_STATE_DIR", "")):
        value = env.get(var, "")
        if os.path.isabs(value):
            dirs.append(os.path.join(value, leaf) if leaf else value)
    spellings = [os.path.normpath(d) for d in dirs]
    for spelling in tuple(spellings):
        try:
            spellings.append(os.path.realpath(spelling))
        except (OSError, ValueError):  # pragma: no cover - defensive; never raises
            pass
    return list(dict.fromkeys(spellings))


def _present_files(home: str, tier: str, *, namespace: bool, env: Mapping[str, str]) -> list[str]:
    """The run-later files that exist now and that *tier* seals on this backend."""
    files = [os.path.join(home, rel) for rel in X_SESSION_FILES] if namespace else []
    if tier in START_FILE_TIERS:
        files += [os.path.join(home, rel) for rel in (*SHELL_START_FILES, *GIT_GLOBAL_FILES)]
        xdg_config = env.get("XDG_CONFIG_HOME", "")
        if os.path.isabs(xdg_config):
            files += [os.path.join(xdg_config, "git", name) for name in ("config", "attributes")]
            files += [
                os.path.join(xdg_config, rel[len(".config/") :])
                for rel in SHELL_START_FILES
                if rel.startswith(".config/fish/")
            ]
        zdotdir = env.get("ZDOTDIR", "")
        if os.path.isabs(zdotdir):
            files += [os.path.join(zdotdir, name) for name in _ZSH_FILES]
    # ``isfile`` / ``isdir`` follow a link: a dangling one has nothing to seal yet, and
    # one that reaches a device (``~/.zshrc -> /dev/null``) must not seal the device,
    # which every sandboxed command writes to.
    return [path for path in files if os.path.isfile(path) or os.path.isdir(path)]


def _file_in_the_way(path: str) -> str | None:
    """The highest folder name above *path* that exists and is not a folder, if any.

    ``~/.local`` as a regular file, or as a link to one. The seal pins a name's parent
    folder before it binds the name, and a parent that is a file cannot be opened as
    one. ``exists`` follows a link, so a link to a folder counts as a folder, and a
    dangling one as absent, which the seal already treats as nothing to bind.
    """
    ancestors: list[str] = []
    parent = os.path.dirname(path)
    while parent and parent != os.path.dirname(parent):
        ancestors.append(parent)
        parent = os.path.dirname(parent)
    for ancestor in reversed(ancestors):
        # One ``stat`` per name, read as ``exists`` and ``isdir`` would read it.
        try:
            mode = os.stat(ancestor).st_mode
        except (OSError, ValueError):
            continue
        if not stat.S_ISDIR(mode):
            return ancestor
    return None


def _seal_in_the_way(blocker: str, home: str) -> list[str]:
    """What to seal for a file in the way under *home*, so it cannot be swapped out.

    A child that could unlink ``~/.local`` and make it a folder could plant a unit under
    it, so the file itself is sealed read-only: a mount point cannot be unlinked or
    renamed. A link is sealed with what it reaches only while that stays under the home;
    a link out of the home seals nothing new. Never raises.
    """
    try:
        homes = list(dict.fromkeys((os.path.normpath(home), os.path.realpath(home))))
        if not _inside_any(blocker, homes):
            return []
        if not os.path.islink(blocker):
            return [blocker]
        resolved = os.path.realpath(blocker)
    except (OSError, ValueError):  # pragma: no cover - defensive; never raises
        return []
    return [blocker, resolved] if _inside_any(resolved, homes) else []


def run_later_targets(
    home: str, *, namespace: bool, env: Mapping[str, str], tier: str = "standard"
) -> list[str]:
    """Every spelling to seal read-only for this backend and *tier*, each resolved one beside it.

    *namespace* picks the Linux folders and X session files (the Seatbelt backend gets
    neither); the shell start files follow *tier* on both. The resolved spelling
    is the one Seatbelt matches and the one a Linux bind lands on when a name is a link.
    Never raises.
    """
    # A name with a file above it cannot be pinned, and the seal refuses the whole spawn
    # on one it cannot pin, so the name is replaced by the file in the way, sealed so
    # that it cannot be swapped for a folder (``_seal_in_the_way``).
    kept: list[str] = []
    held: list[str] = []
    unsealed: list[str] = []
    for spelling in _spellings(home, namespace=namespace, env=env, tier=tier):
        blocker = _file_in_the_way(spelling)
        if blocker is None:
            kept.append(spelling)
            continue
        sealed = _seal_in_the_way(blocker, home)
        kept += sealed
        if sealed:
            continue
        (held if _link_to_hold(blocker, home) else unsealed).append(blocker)
    # Call-time import: ``sandbox_seals`` is one of the owners ``kiro_crew.sandbox``
    # is carved into, and this module must not change that facade's census.
    from kiro_crew.sandbox_seals import _warn_link_once

    def reaches(name: str) -> str:
        try:
            return os.path.realpath(name)
        except (OSError, ValueError, RecursionError):  # pragma: no cover - defensive
            return ""

    # Each warning is keyed on what the name reaches too, so a repointed link warns again.
    for blocker in dict.fromkeys(held):
        _warn_link_once(
            "%s links out of the home to a file: the link is held, what it reaches is "
            "not sealed",
            blocker,
            key=(reaches(blocker),),
        )
    reached = {reaches(link) for link in held}
    # What a held link reaches is named once, by the line above, not again here.
    for blocker in dict.fromkeys(b for b in unsealed if b not in reached):
        _warn_link_once(
            "%s is not a folder and is not sealed, so the run-later folders under it are "
            "not either",
            blocker,
            key=(reaches(blocker),),
        )
    return list(dict.fromkeys(kept))


def run_later_links_in_the_way(
    home: str, *, namespace: bool, env: Mapping[str, str], tier: str = "standard"
) -> list[str]:
    """Each link in the home, in the way of a run-later folder, that reaches out of it.

    :func:`run_later_targets` seals nothing for such a link (what it reaches is not the
    home's), so the caller pins the link itself, without following it: a child that
    could unlink ``~/.local`` and make a folder there could plant a unit under it.
    Never raises.
    """
    links: list[str] = []
    for spelling in _spellings(home, namespace=namespace, env=env, tier=tier):
        blocker = _file_in_the_way(spelling)
        if blocker is not None and _link_to_hold(blocker, home):
            links.append(blocker)
    return list(dict.fromkeys(links))


def _link_to_hold(blocker: str, home: str) -> bool:
    """Whether *blocker* is a link in the home that ``_seal_in_the_way`` seals nothing for."""
    try:
        homes = list(dict.fromkeys((os.path.normpath(home), os.path.realpath(home))))
        return (
            os.path.islink(blocker)
            and _inside_any(blocker, homes)
            and not _seal_in_the_way(blocker, home)
        )
    except (OSError, ValueError):  # pragma: no cover - defensive; never raises
        return False


def _spellings(home: str, *, namespace: bool, env: Mapping[str, str], tier: str) -> list[str]:
    """Every candidate name for this backend and *tier*, each resolved one beside it."""
    if namespace:
        spellings = [os.path.join(home, rel) for rel in LINUX_RUN_LATER_DIRS]
        spellings += _xdg_spellings(home, env)
        spellings += _mise_override_dirs(home, env)
    else:
        # No macOS folder: ``kirocrew service install`` writes its launchd plist to
        # ``~/Library/LaunchAgents`` from an agent shell (``service/macos.py``).
        spellings = []
    try:
        spellings += _present_files(home, tier, namespace=namespace, env=env)
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        pass
    spellings = [os.path.normpath(s) for s in spellings]
    for spelling in tuple(spellings):
        try:
            spellings.append(os.path.realpath(spelling))
        except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
            pass
    return list(dict.fromkeys(spellings))


def _make_chain(home: str, rel: str) -> str | None:
    """Create the missing folders of *rel* under *home*, each 0o700; the leaf if made.

    Stops at a component that exists and is not a directory (a file, or a link the
    seal's own link handling owns). Returns the leaf when this call created it.
    """
    current = home
    parts = PurePosixPath(rel).parts
    for index, part in enumerate(parts):
        current = os.path.join(current, part)
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            os.mkdir(current, 0o700)
            if index == len(parts) - 1:
                return current
            continue
        if stat.S_ISLNK(mode) and index < len(parts) - 1 and os.path.isdir(current):
            continue  # a linked parent: the seal resolves through it and pins the link
        if not stat.S_ISDIR(mode):
            return None
    return None


def _flatpak_dirs(home: str, env: Mapping[str, str]) -> list[str]:
    """Each Flatpak per-user folder that exists: under the home, and under an absolute
    ``XDG_DATA_HOME``, where Flatpak keeps it when that is set."""
    dirs = [os.path.join(home, _FLATPAK_HOME)]
    if os.path.isabs(env.get("XDG_DATA_HOME", "")):
        dirs.append(os.path.join(env["XDG_DATA_HOME"], "flatpak"))
    return [d for d in dict.fromkeys(os.path.normpath(d) for d in dirs) if os.path.isdir(d)]


def materialize_run_later_dirs(home: str, env: Mapping[str, str] | None = None) -> list[str]:
    """Create each absent default Linux folder so the namespace seal has one to bind.

    Only the ``$HOME`` spellings, never an ``XDG_*`` one (it may be a test or scratch
    tree), plus :data:`_FLATPAK_CREATED` under the exports folder of each Flatpak per-user
    folder that exists (:func:`_flatpak_dirs`; *env* defaults to the gateway's own, and
    an empty folder there reads as none). A
    dangling link at a folder's name gets its absent referent created when the
    referent's own folder is a real directory, as the hooks directory's does
    (``sandbox_seals._materialize_kiro_hooks_dirs``). Never raises: a folder that
    cannot be created is logged and stays unsealed for this spawn.
    """
    # Call-time import: ``sandbox_seals`` is one of the owners ``kiro_crew.sandbox``
    # is carved into, and this module must not change that facade's census.
    from kiro_crew.sandbox_seals import _registry_chain_end

    created: list[str] = []
    if not os.path.isdir(home):
        return created
    # Not on a host without Flatpak: its folders are not made for nothing.
    exports = FLATPAK_EXPORTS_SHARE[len(_FLATPAK_HOME) + 1 :]
    source = os.environ if env is None else env
    # mise's own folders when the person moved them inside the home: the gateway's
    # ``mise env`` reads those, so they are made for the seal like the defaults.
    lexical_home = os.path.normpath(home)
    moved = [
        # ``_make_chain`` splits a POSIX path.
        (home, PurePath(os.path.relpath(path, lexical_home)).as_posix())
        for path in _mise_dirs_in_home(home, source)
        if _inside_any(path, [lexical_home]) and path != lexical_home
    ]
    chains = (
        [(home, rel) for rel in LINUX_RUN_LATER_DIRS]
        + moved
        + [
            (flatpak, f"{exports}/{name}")
            for flatpak in _flatpak_dirs(home, source)
            for name in _FLATPAK_CREATED
        ]
    )
    for base, rel in chains:
        target = os.path.join(base, rel)
        try:
            link_value = os.readlink(target)
        except OSError:
            link_value = None  # absent or not a link
        try:
            if link_value is not None:
                end = _registry_chain_end(target, link_value)
                if end is None:
                    continue  # the chain reaches an existing name: nothing to create
                referent = os.path.normpath(end[0])
                if not stat.S_ISDIR(os.lstat(os.path.dirname(referent)).st_mode):
                    raise NotADirectoryError(referent)
                os.mkdir(referent, 0o700)
                created.append(referent)
                continue
            made = _make_chain(base, rel)
        except FileExistsError:
            continue
        except (OSError, ValueError):
            logger.warning(
                "could not create %s; it stays writable inside this spawn's sandbox",
                safe_terminal_line(target),
            )
            continue
        if made is not None:
            created.append(made)
        elif not os.path.lexists(target):
            logger.warning(
                # The file in the way is sealed instead, or held when it is a link out of
                # the home (``run_later_targets``, ``run_later_links_in_the_way``).
                "could not create %s: a folder above it is not a directory",
                safe_terminal_line(target),
            )
    return created


def _inside_any(path: str, roots: list[str]) -> bool:
    return any(path == root or path.startswith(root.rstrip(os.sep) + os.sep) for root in roots)


def run_later_link_folders(
    home: str, *, namespace: bool, env: Mapping[str, str], tier: str = "standard"
) -> tuple[list[str], list[str], list[str]]:
    """The folders to scan for links out of the sealed run-later folders, the folders
    those links reach, and the folder links themselves.

    The seal covers a folder's names, not what a link there points to, and the user
    manager or the desktop follows the link when it loads a unit or an entry
    (``systemctl --user link``, a dotfiles manager). Returns :func:`link_folder_walk` of
    the sealed run-later folders, keeping a folder a link reaches when the caller could
    change it. mise's state folders are not walked: their trust list holds a link to
    each folder the person trusted (``~/.local/state/mise/trusted-configs/home-* ->
    $HOME``), and mise reads the link itself, not what it reaches, so walking it would
    seal those whole folders. Never raises.
    """
    unwalked = _mise_state_dirs(home, env)
    roots: list[str] = []
    for spelling in run_later_targets(home, namespace=namespace, env=env, tier=tier):
        try:
            if _inside_any(spelling, unwalked):
                continue
            if os.path.isdir(spelling) and not os.path.islink(spelling):
                roots.append(spelling)
        except (OSError, ValueError):
            continue
    return link_folder_walk(roots, lambda _link, folder: writable_by_caller(folder))


def link_folder_walk(
    roots: list[str],
    can_seal: Callable[[str, str], bool],
    *,
    on_error: Callable[[OSError], None] | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Walk the sealed *roots* and the folders their folder links reach, for the run-later
    folders and the hooks folders alike.

    Returns ``(folders, linked, links)``: every folder under *roots*, each to be scanned
    for linked files (``sandbox_seals._linked_kiro_hook_files`` with no suffix filter);
    every folder outside them that a folder link there reaches and ``can_seal(link,
    folder)`` keeps, to be sealed as well (and walked and scanned too); and each such
    folder link, whose chain the caller guards so a link on its way cannot be re-pointed.
    A folder that cannot be listed is skipped after *on_error* sees its error. Never
    raises, except what *on_error* raises.
    """
    folders: list[str] = []
    linked: list[str] = []
    links: list[str] = []
    pending = list(dict.fromkeys(roots))
    seen: set[str] = set()
    while pending:
        top = pending.pop()
        if top in seen:
            continue
        seen.add(top)
        try:
            for dirpath, dirnames, _files in os.walk(top, followlinks=False, onerror=on_error):
                folders.append(dirpath)
                for name in dirnames:
                    entry = os.path.join(dirpath, name)
                    if not os.path.islink(entry):
                        continue
                    # Every folder link's chain is guarded, also one that ends inside a
                    # sealed folder: a link on its way outside could be re-pointed.
                    links.append(entry)
                    resolved = os.path.realpath(entry)
                    if (
                        os.path.isdir(resolved)
                        and not _inside_any(resolved, roots)
                        and can_seal(entry, resolved)
                    ):
                        linked.append(resolved)
                        pending.append(resolved)
        except (OSError, ValueError, RecursionError):
            continue
    return (
        list(dict.fromkeys(folders)),
        list(dict.fromkeys(linked)),
        list(dict.fromkeys(links)),
    )


def writable_by_caller(path: str) -> bool:
    """Whether this uid could change *path*: it or its folder is writable, or this uid
    owns either (and so can make it writable with a chmod). A unit linked to a system
    file (``/usr/lib/systemd/user/...``) is neither, and needs no seal of its own."""
    uid = platform_compat.effective_uid()
    for name in (path, os.path.dirname(path)):
        try:
            if os.access(name, os.W_OK) or (uid is not None and os.stat(name).st_uid == uid):
                return True
        except (OSError, ValueError):
            continue
    return False
