"""Seal the crew-home ceilings, refusing a spawn whose protected leaf is aliased.

Publishes empty absent ceilings, materialises their parent dirs, and refuses a launch
when a READONLY or HIDDEN leaf is a symlink, a junction, a dangling link or otherwise
not the real file the seal must pin. One of the owners ``kiro_crew.sandbox`` is carved
into: every name here stays readable and patchable as ``kiro_crew.sandbox.<name>``.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import shlex
import stat
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import platform_compat
from kiro_crew.config.paths import config_dir, kiro_agents_dir
from kiro_crew.sandbox_precreate import (
    _CEILING_TEMP_PREFIX,
    _CREW_NOFOLLOW_READONLY_DIR_LEAVES,
    _CREW_NOFOLLOW_READONLY_FILE_LEAVES,
    _CREW_PRECREATE_HIDDEN_DIR_LEAVES,
    _CREW_PRECREATE_READONLY_DIR_LEAVES,
    _CREW_PRECREATE_READONLY_FILE_LEAVES,
    _EMPTY_CEILING_DOCUMENT,
)
from kiro_crew.sandbox_tiers import _resolved_mate_ledger_targets
from kiro_crew.terminal_safe import safe_terminal_line

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

# Logged under the sandbox's name, which operator log filters, level settings
# and the tests' caplog scopes key on.
logger = logging.getLogger("kiro_crew.sandbox")


def _sealable_absent_ceilings() -> tuple[list[str], list[str]]:
    """Resolved (dir, file) paths that may be created so their disposition can apply.

    Two kinds of directory, one requirement. A read-only ceiling is materialised so
    the SEAL can apply; a hidden leaf is materialised so the MASK can. Both are
    skipped by their launcher loop when absent, so both need the path to exist
    before the loop runs, and the creation rules are identical -- 0o700, never
    truncate, never remove, refuse a dangling symlink.

    Resolved through ``config_dir()`` — the LIVE data home — rather than expanded over
    both ``_CREW_HOME_PREFIXES`` the way the deny lists are. A deny rule covers both
    spellings because either tree may still hold bytes; creation has the opposite
    requirement, since a stub in the deprecated ``~/.kirocrew`` of a migrated host is a
    file nothing will ever read. Whichever spelling ``config_dir()`` resolves to is
    already in the launcher's ``readonly_dirs``: both ``$HOME``-relative prefixes are
    listed there, and ``_relocated_crew_targets`` adds a data home that escapes
    ``$HOME``.

    Never raises: an unresolvable data home yields nothing and the seal behaves exactly
    as it did before this function existed. Neither does an ABSENT one -- a data home
    that is not a directory returns no targets, because a host with no install at all is
    deliberately not scaffolded here. The missing-parent refusal lives in
    :func:`_materialize_sealable_ceilings`, and only for a leaf whose OWN parent tree is
    present. Each ceiling is judged against the home that owns it: the crew-home leaves
    against ``config_dir()``, the kiro agents leaf against kiro-cli's own home.
    """
    try:
        root = str(config_dir())
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        logger.debug("could not resolve the crew data home for ceiling sealing", exc_info=True)
        return ([], [])
    if not os.path.isdir(root):
        # An ABSENT data home is the documented skip, not a failure: there is no
        # install to protect, and a host with no install at all is deliberately
        # not scaffolded here (the absent-data-home contract). Creating a tree
        # for it would fabricate governance state nobody asked for, so this
        # returns nothing and the seal behaves exactly as it did before this
        # function existed. The refusal below is for the opposite case -- a home
        # that IS present with a ceiling leaf whose parent is missing, which is a
        # genuine hole rather than an absent install.
        return ([], [])
    file_targets = [os.path.join(root, leaf) for leaf in _CREW_PRECREATE_READONLY_FILE_LEAVES]
    # Read-only ceilings AND hidden leaves: the seal needs the former to exist,
    # the mask needs the latter (see the docstring), so both are materialised here.
    dir_targets = [
        os.path.join(root, leaf)
        for leaf in _CREW_PRECREATE_READONLY_DIR_LEAVES + _CREW_PRECREATE_HIDDEN_DIR_LEAVES
    ]
    try:
        # The kiro agents tree (fork governance's specs + their lock; see the
        # readonly-target entry above): the Linux mount seal needs a directory
        # to bind, and an install may not have created it yet — an unsealed
        # absent dir would be creatable from inside the sandbox, placing
        # forged specs where the next spawn resolves them.
        #
        # Gated on ITS OWN parent rather than on the Kiro Crew data home `root`
        # above: this leaf hangs off kiro-cli's home (``KIRO_HOME``, else
        # ``~/.kiro``), a different resolver with a different lifecycle, and
        # ``config_dir()`` mkdirs whatever it returns — so testing `root` here
        # was true unconditionally and said nothing about this leaf. Read as
        # "no kiro install" while the refusal in
        # :func:`_materialize_sealable_ceilings` is about a PRESENT home whose
        # intermediate is missing, it turned every host without a kiro install
        # into a failed spawn. An absent ``~/.kiro`` is the documented skip, and
        # ``~/.kiro/agents/*.json`` is out of scope for this ceiling anyway (see
        # ``docs/system-specs/modules/governance.md``); a PRESENT one still
        # refuses below if its own intermediate is missing.
        agents_dir = str(kiro_agents_dir())
        if os.path.isdir(os.path.dirname(agents_dir)):
            dir_targets.append(agents_dir)
    except Exception:  # pragma: no cover - defensive, same posture as above
        logger.debug("could not resolve the kiro agents dir for sealing", exc_info=True)
    return (dir_targets, file_targets)


def _resolved_kiro_mcp_registry_targets() -> list[str]:
    """kiro-cli's user MCP registry (``settings/mcp.json``), sealed read-only as a file.

    Every kiro-cli and KAS session that reads the user's MCP servers launches what this
    file names, and the MCP page writes it from the gateway, so only the person changes
    it: through the MCP page or a ``request_server`` card (the "agents ask before
    changing gateway-trusted files" entries in ``docs/decisions/``). Read stays open.
    The KAS engine only reads it. kiro-cli writes it from ``kiro-cli mcp add`` in a
    terminal, which runs outside every sandbox, and from its in-chat ``/mcp`` command;
    inside Crew the harness and its shell share one sandbox, so that in-chat write is
    refused like its writes to the agents tree already are.

    Both spellings: the one the gateway reads and writes (``$HOME/.kiro``) and the one
    kiro-cli reads (``KIRO_HOME``, else ``~/.kiro``), retaining an accepted override's
    unresolved spelling beside its resolved path so the parent guards pin its symlinks.
    Every spelling also contributes its resolved path, even when absent, so both paths
    are sealed. Resolving these targets makes no filesystem writes.
    Not part of the agents targets, so the delegated-workspace guard
    (``sandbox_delegation``) does not refuse a workspace that merely contains this file.
    Never raises.
    """
    from kiro_crew.config.paths import kiro_home

    spellings: list[str] = []
    try:
        spellings.append(os.path.normpath(str(Path.home() / ".kiro" / "settings" / "mcp.json")))
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        pass
    try:
        home = kiro_home()
        spellings.append(os.path.normpath(str(home / "settings" / "mcp.json")))
        override = os.environ.get("KIRO_HOME")
        if override and Path(override).expanduser().resolve() == home:
            spellings.append(
                os.path.normpath(os.path.join(os.path.expanduser(override), "settings", "mcp.json"))
            )
    except Exception:
        pass
    for spelling in tuple(spellings):
        try:
            spellings.append(os.path.realpath(spelling))
        except Exception:
            pass
    return list(dict.fromkeys(spellings))


def _resolved_kiro_internal_settings_targets() -> list[str]:
    """kiro-cli's internal-sandbox switch (``settings/amazon-internal.json``), sealed read-only.

    Its ``sandbox`` key decides whether a macOS kiro-cli spawn leaves Crew's Seatbelt
    profile for kiro-cli's own sandbox (``sandbox_delegation``), so on macOS it is sealed
    read-only with its parents guarded against rename. Only the ``$HOME`` copy, the one
    kiro-cli's launcher reads whatever ``KIRO_HOME`` says; a ``KIRO_HOME`` copy decides
    nothing and is not sealed. ``sandbox_delegation`` reads the switch through
    ``hooks.safe_read_file``, which follows a symlink, so the resolved spelling is sealed
    too: the file a link at the name reaches, and the canonical name under a symlinked
    ``~/.kiro`` or ``~/.kiro/settings``, which is the spelling Seatbelt matches. It is
    sealed when it is absent or a regular file, never when it is a directory or another
    kind: the switch is a file, and sealing a tree a link reaches would let whoever made
    the link pick what turns read-only. Never created when absent: kiro-cli reads this
    file, and a file Crew planted would change what it reads; Seatbelt denies creating it
    at either spelling.
    The live plan asks for these targets on macOS only (``sandbox_argv``): nothing on
    Linux reads the switch. Never raises.
    """
    spellings: list[str] = []
    try:
        literal = os.path.normpath(str(Path.home() / ".kiro" / "settings" / "amazon-internal.json"))
        spellings.append(literal)
        resolved = os.path.realpath(literal)
        if resolved != literal and (not os.path.lexists(resolved) or os.path.isfile(resolved)):
            spellings.append(resolved)
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        pass
    return spellings


def _default_kiro_hooks_dirs() -> list[str]:
    """The user's default hooks directories: Crew's (``~/.kiro/hooks``) and kiro-cli's,
    beside its agents tree (the same path unless ``KIRO_HOME`` is set). Never raises."""
    spellings: list[str] = []
    try:
        # Call-time import: the sandbox modules load before ``kiro_crew.agent`` and its
        # materialization owners, and the default lives there (the test floor pins it).
        from kiro_crew import agent

        spellings.append(os.path.normpath(str(agent._DEFAULT_KIRO_HOOKS_DIR)))
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        logger.debug("could not resolve the default hooks dir for sealing", exc_info=True)
    try:
        spellings.append(os.path.normpath(str(kiro_agents_dir().parent / "hooks")))
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        logger.debug("could not resolve kiro-cli's hooks dir for sealing", exc_info=True)
    return list(dict.fromkeys(spellings))


def _configured_kiro_hooks_dirs() -> list[str]:
    """The safe seal targets for the configured hooks folder.

    A setting whose text contains a ``..`` segment is rejected. For an accepted
    setting, the reader follows links and the seal targets both its absolute written
    spelling and, last, the resolved folder the reader validated. A fallback whose sensitive-path check could not finish
    in time is not a rejection: its accepted path-rules result is sealed fail-closed.
    Never raises.
    """
    try:
        from kiro_crew import agent  # call time, as in _default_kiro_hooks_dirs
        from kiro_crew.config.paths import (
            kiro_hooks_dir_as_written,
            kiro_hooks_dir_has_parent_segment,
        )

        # One snapshot for both forms, so a change between two reads cannot pair one
        # setting's resolved folder with another setting's written path.
        config = agent._load_json(agent._mc_config_path()) or {}
        resolved = os.path.normpath(str(agent.resolved_kiro_hooks_dir(config)))
        value = (config.get("agent") or {}).get("kiro_hooks_dir")
        if not (isinstance(value, str) and value):
            return []
        if kiro_hooks_dir_has_parent_segment(value):
            return []
        written_path = kiro_hooks_dir_as_written(value)
        written = str(written_path)
        if resolved in _default_kiro_hooks_dirs() and os.path.realpath(written) != resolved:
            # The reader also falls back when its sensitive-path check could not finish
            # in time. Unless the same check now finds the folder sensitive, apply the
            # reader's other path rules and seal their link-first result fail-closed.
            from kiro_crew import security  # call time: the security package is heavy

            reason = security.sensitive_path_refusal(written)
            if reason is not None and not security.is_unverifiable_path_refusal(reason):
                return []
            within = agent.kiro_hooks_dir_within_path_rules(written_path)
            if within is None:
                return []
            resolved = os.path.normpath(str(within))
        return list(dict.fromkeys([written, resolved]))
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        logger.debug("could not resolve the configured hooks dir for sealing", exc_info=True)
        return []


def _resolved_kiro_hooks_targets() -> list[str]:
    """The user's hook registrations, sealed read-only as directories.

    kiro-cli loads each ``*.json`` file there at session start, and Crew fires them on
    its permission path and folds the ``*.sh`` scripts into the agent specs it writes,
    so a sandboxed process that rewrote or deleted one would switch the person's own
    ``PreToolUse`` gate off from the next turn. The default spellings, each with its
    resolved path beside it for Seatbelt, which matches that one. Read stays open; only
    the person writes these, outside every sandbox. Not part of the agents targets, so
    the delegated-workspace guard is unchanged. The configured folder
    (:func:`_configured_kiro_hooks_dirs`) is sealed with the project files instead, so
    it never refuses an operator write exception that holds it. Never raises.
    """
    spellings = _default_kiro_hooks_dirs()
    for spelling in tuple(spellings):
        try:
            spellings.append(os.path.realpath(spelling))
        except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
            pass
    return list(dict.fromkeys(spellings))


# The link warnings this process has logged. Every plan build (each chat, cron and
# subagent spawn) reads the hooks and run-later folders again, so an unchanged link is
# reported once. At most ``_LINK_WARNED_MAX`` are kept, the least recent forgotten first,
# so a link repointed on every dotfiles update cannot grow the record without bound.
_LINK_WARNED: dict[tuple[str, ...], None] = {}
_LINK_WARNED_MAX = 512


def _warn_link_once(message: str, *paths: str, key: tuple[str, ...] = ()) -> None:
    """Log a link *message* naming *paths* at WARNING the first time this process meets
    it, then at DEBUG.

    The paths are passed as they are on disk and shown through ``safe_terminal_line``.
    The repeat check keys on them before that cut, plus *key* (what the message does not
    name, such as the file a link reaches), so a changed link warns again. A warning the
    sandbox logger would drop is not recorded, so it still warns once the level allows.
    """
    if not logger.isEnabledFor(logging.WARNING):
        return
    situation = (message, *paths, *key)
    seen = _LINK_WARNED.pop(situation, False) is None
    # Insertion order is recency: the first key is the least recent.
    _LINK_WARNED[situation] = None
    while len(_LINK_WARNED) > _LINK_WARNED_MAX:
        # Plans are also built on worker threads, so another build can drop the same
        # oldest key first, or change the record between ``iter`` and ``next``.
        with contextlib.suppress(KeyError, RuntimeError, StopIteration):
            del _LINK_WARNED[next(iter(_LINK_WARNED))]
    logger.log(
        logging.DEBUG if seen else logging.WARNING,
        message,
        *(safe_terminal_line(path) for path in paths),
    )


def _linked_kiro_hook_files(
    folders: list[str],
    walk: Callable[[str], list[str]],
    replaceable: Callable[[str], bool],
    is_scanned: Callable[[str], bool] | None = lambda name: name.endswith((".json", ".sh")),
    *,
    broken_names: list[str] | None = None,
    refuse_hard_links: bool = False,
    follow_symlinks: bool = True,
) -> tuple[list[str], list[str], list[str]]:
    """The names outside the hooks *folders* that a hook file in them reaches by a link.

    Only the folder entries *is_scanned* keeps are read: by default a hook's ``*.json``
    and ``*.sh``; ``None`` takes every name that is not a folder (the run-later folders,
    whose units and entries have many suffixes, and the hooks folders, where a hook's
    command runs a script by any name; a folder link there is the caller's, walked by
    ``sandbox_run_later.link_folder_walk`` for both). The same scan serves the kiro agents
    tree, whose specs kiro-cli and KAS load through a link the same way: the plan passes
    ``agent_spec_format.is_agent_spec_name`` (``*.json`` and ``*.md``, any case) for
    it, and "hook" below then reads "agent spec".

    Returns ``(files, links, folders)``: the files to seal, the links outside the folder
    on each hook's chain, and the folders outside it the chain steps through (one a
    ``..`` climbs back out of included). The plan guards the links and folders against
    rename, so none can be replaced and the chain cannot be redirected.

    The folder's read-only seal covers its names, not what a link there points to, and
    kiro-cli follows the link when it loads a ``*.json`` hook (a hook's command can run
    a ``*.sh`` script beside it the same way). The plan seals what this returns with the
    project MCP files (``PlanHost.project_mcp_targets``): names in the person's own
    folders, applied after any operator write exception, so a linked file inside an
    exception makes that one file read-only without refusing the exception. A link whose
    chain stays inside the folder adds nothing.

    * The file a link reaches is listed as written and as it resolves when the project
      MCP files' own test (``project_mcp_files._sealable``) keeps it: a regular file or
      a missing one. The written spelling is dropped only when it resolves elsewhere,
      as a ``..`` after a link does (the kernel resolves it after the links before it,
      not lexically). The plan pins every link on the way of each listed name against
      being re-pointed. Only a link *replaceable* says the agent could replace counts
      (``sandbox_workspace._caller_can_rename``: a folder it can write or owns, and so
      can make writable); a system link such as macOS's ``/tmp`` sits in a root-owned
      folder.
    * A device such as ``/dev/null``, a fifo, a socket or a folder is never listed:
      sealing one would break every sandboxed process that writes to it, or make a
      whole folder read-only.
    * Each chain is walked with *walk* (``sandbox_workspace._resolution_entries``: every
      entry a name's resolution steps on, passed in because it lives above this module).
      A chain that ends at a missing file, a loop or a non-file through a link outside
      the folder is logged, naming which, once per process. Every link outside the
      folder on the chain is returned in *links* whatever the chain ends at, so the
      agent cannot break the chain with a hook file of its own: Seatbelt denies writing
      each one, and the namespace launcher pins each link itself without following it.
      That launcher seals only a file that exists, so it does not seal a missing target
      or a missing folder a chain steps through (returned in *folders*); whether either
      can be created is left to folder permissions and other sandbox rules. For the hooks
      folders ``_broken_hook_link_seals`` seals the folder that would hold it where it
      can (elsewhere a known limit). The optional *broken_names* output records
      only the first missing name where the kernel lookup stops. It does not change the
      returned files, links or folders.
    * A hook file, or the file a hook link reaches, with a second hard link is logged by
      default: its other name cannot be found to seal, so it stays writable. On Linux,
      callers can set *refuse_hard_links* to refuse the spawn instead when the sandboxed
      user can write the file: it owns it or the kernel grants write access, including
      through a group or ACL. An inode marked immutable counts as writable by nobody.
      On a read-only mount, any group or other write bit counts. A file no name of which
      it can write, such as a root-owned system binary, is logged.
      A hook link the kernel cannot follow is also only logged. A check that raises an
      out-of-descriptors or out-of-memory error refuses the spawn, since it learned nothing
      about the hook; ``os.access`` reports such an error as no access, so it cannot.

    Raises :class:`SandboxCeilingUnsealable` for such a hard-linked regular file on Linux
    when *refuse_hard_links* is true. A name that cannot be read is left to the readers.
    When *follow_symlinks* is false, symlinks inside each folder are skipped without
    reading or following them, so only regular files directly in each folder are checked.
    """
    # Call-time import, so the facade's census of this module's names is unchanged.
    from kiro_crew.project_mcp_files import _sealable

    def inode_is_immutable(fd: int) -> bool:
        """Return whether Linux confirms that the inode cannot be changed."""
        import struct

        # shortcut: generic _IOR differs on ppc, mips and sparc; failure stays closed.
        FS_IOC_GETFLAGS = (2 << 30) | (struct.calcsize("l") << 16) | (ord("f") << 8) | 1
        FS_IMMUTABLE_FL = 0x00000010
        probe_fd = -1
        try:
            probe_fd = os.open(
                f"/proc/self/fd/{fd}",
                os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC,
            )
            flags = bytearray(4)
            # Call-time import, like _sealable, so this module's facade stays stable.
            from kiro_crew import flock_compat

            flock_compat.ioctl(probe_fd, FS_IOC_GETFLAGS, flags)
            return bool(struct.unpack("I", flags)[0] & FS_IMMUTABLE_FL)
        except OSError:
            return False
        finally:
            if probe_fd >= 0:
                os.close(probe_fd)

    def refuse_if_unfinished(name: str, exc: OSError) -> None:
        # Out of descriptors or memory says nothing about the hook, so the check refuses.
        if not (refuse_hard_links and platform_compat.IS_LINUX):
            return
        if exc.errno in (errno.EMFILE, errno.ENFILE, errno.ENOMEM):
            raise SandboxCeilingUnsealable(
                f"{safe_terminal_line(name)} could not be checked for another hard link "
                f"({safe_terminal_line(exc.strerror or str(exc))}). Refusing the spawn; "
                "try again once the gateway has descriptors and memory to spare."
            ) from exc

    def a_second_name_could_write(
        path: str, info: os.stat_result, *, follow_links: bool = False
    ) -> bool:
        writable_bits = stat.S_IWGRP | stat.S_IWOTH
        # ``O_PATH`` needs no read permission, so a file nobody can read is still judged.
        flags = getattr(os, "O_PATH", os.O_RDONLY | os.O_NONBLOCK) | os.O_CLOEXEC
        if not follow_links:
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            refuse_if_unfinished(path, exc)
            if follow_links:
                return False
            return (
                stat.S_ISREG(info.st_mode)
                and info.st_nlink >= 2
                and (
                    info.st_uid == platform_compat.effective_uid()
                    or bool(info.st_mode & writable_bits)
                )
            )
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink < 2:
                return False
            if inode_is_immutable(fd):
                return False
            if info.st_uid == platform_compat.effective_uid():
                return True
            try:
                read_only = bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY)
            except OSError:
                read_only = True
            if read_only:
                return bool(info.st_mode & writable_bits)
            proc_fd = f"/proc/self/fd/{fd}"
            access_path = proc_fd if os.path.isdir("/proc/self/fd") else path
            # The sandbox keeps this process's uid and groups, so its kernel answer applies.
            return os.access(access_path, os.W_OK)
        finally:
            os.close(fd)

    def end_warning(path: str) -> str:
        # Why the chain of the link *path* cannot be sealed as a file, as the kernel
        # opens it, so the person can tell which cause applies.
        try:
            os.stat(path)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                return (
                    "%s links to %s, which loops or passes the kernel's link limit; "
                    "the links on the way are guarded, nothing is sealed for it"
                )
            if exc.errno == errno.ENOTDIR:
                return (
                    "%s links to %s through a name on the way that is not a folder; the "
                    "links on the way are guarded, nothing is sealed for it"
                )
            if exc.errno != errno.ENOENT:
                return (
                    "%s links to %s, which cannot be read; the links on the way are "
                    "guarded, nothing is sealed for it"
                )
            return (
                "%s links to %s, which does not exist; the links on the way are guarded, "
                "the Linux seal binds only a file that exists"
            )
        return (
            "%s links to %s, which is not a file (a device, fifo, socket or folder); the "
            "links on the way are guarded, nothing is sealed for it"
        )

    def is_dir(entry: os.DirEntry[str]) -> bool:
        # A name that cannot be followed (a link loop) reads as not a folder, so one bad
        # entry does not drop the rest of its folder.
        try:
            return entry.is_dir()
        except OSError:
            return False

    targets: list[str] = []
    chain_links: list[str] = []
    way_folders: list[str] = []
    resolved_folders: list[str] = []
    for spelling in folders:
        try:
            resolved_folders.append(os.path.realpath(spelling))
        except (OSError, ValueError, RecursionError):
            continue
    for folder in dict.fromkeys(resolved_folders):
        try:
            with os.scandir(folder) as listing:
                names = sorted(
                    e.name
                    for e in listing
                    if (is_scanned(e.name) if is_scanned is not None else not is_dir(e))
                )
        except OSError as exc:
            refuse_if_unfinished(folder, exc)
            continue

        def inside(name: str, folder: str = folder) -> bool:
            return os.path.commonpath([folder, name]) == folder

        for name in names:
            path = os.path.join(folder, name)
            try:
                info = os.lstat(path)
                access_path = path
                follow_links = stat.S_ISLNK(info.st_mode)
                if follow_links and not follow_symlinks:
                    continue
                if follow_links:
                    text = os.readlink(path)
                    written = os.path.normpath(os.path.join(folder, text))
                    resolved = os.path.realpath(path)
                    exists = os.path.exists(resolved)
                    # Every entry outside the folder the resolution steps on, a folder a
                    # ``..`` climbs back out of included, that the agent could replace
                    # (*replaceable*). The folder's own ancestors are sealed with it.
                    if broken_names is not None:
                        try:
                            os.stat(path)
                        except OSError as exc:
                            if exc.errno == errno.ENOENT:
                                resolution_way = walk(path)
                                missing = next(
                                    (
                                        entry
                                        for entry in resolution_way
                                        if not os.path.lexists(entry)
                                    ),
                                    None,
                                )
                                if missing is None and not os.path.lexists(resolved):
                                    missing = resolved
                                if missing is not None:
                                    broken_names.append(missing)
                    outside_way = [
                        e
                        for e in walk(path)
                        if e != path
                        and not inside(e)
                        and not folder.startswith(e.rstrip(os.sep) + os.sep)
                        and replaceable(e)
                    ]
                    outside_links = [e for e in outside_way if os.path.islink(e)]
                    if not (exists and inside(resolved) and not outside_way):
                        # The hook name is checked by the kernel too: it gives up after
                        # 40 links where ``os.path.realpath`` does not, and the Linux seal
                        # refuses the spawn on a name it cannot open.
                        seal = "link target seal"
                        sealable = _sealable(path, seal=seal) and _sealable(resolved, seal=seal)
                        if not exists or (outside_way and not sealable):
                            _warn_link_once(
                                end_warning(path),
                                path,
                                resolved,
                            )
                        if sealable:
                            # The written spelling pins the links before the file, unless
                            # a ``..`` in it climbs out of a link to somewhere else.
                            same = os.path.realpath(written) == resolved
                            targets.extend((*([written] if same else []), resolved))
                        chain_links.extend(outside_links)
                        way_folders.extend(e for e in outside_way if e not in outside_links)
                    # The file the link reaches is checked for a second hard link too.
                    path = resolved
                    info = os.stat(resolved) if os.path.exists(resolved) else info
                if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                    if (
                        refuse_hard_links
                        and platform_compat.IS_LINUX
                        and a_second_name_could_write(access_path, info, follow_links=follow_links)
                    ):
                        if access_path != path and not any(
                            os.path.commonpath([scanned_folder, path]) == scanned_folder
                            for scanned_folder in resolved_folders
                        ):
                            raise SandboxCeilingUnsealable(
                                f"{safe_terminal_line(access_path)} links to "
                                f"{safe_terminal_line(path)}, which has another hard link, "
                                "so a sandboxed process could change it through its other "
                                "hard link. Replace the hook link "
                                f"{safe_terminal_line(access_path)} with a regular copy of "
                                "the file (copy it to a new name and move that over the "
                                "link). Refusing the spawn."
                            )
                        raise SandboxCeilingUnsealable(
                            f"{safe_terminal_line(path)} has another hard link, so a "
                            "sandboxed process could change it through its other hard link. "
                            "Replace the hard link with a regular copy of its own (copy it to "
                            "a new name and move that over it). Refusing the spawn."
                        )
                    _warn_link_once(
                        "%s has another hard link; it stays writable through that name",
                        path,
                    )
            except OSError as exc:
                refuse_if_unfinished(os.path.join(folder, name), exc)
                continue
            except ValueError:
                continue
            except RecursionError:
                # ``os.path.realpath`` recurses once per link and does not stop at the
                # kernel's hop limit, so a chain of a thousand links ends here.
                _warn_link_once(
                    "%s links through too many names to follow; nothing is sealed for it",
                    path,
                )
                continue
    return (
        list(dict.fromkeys(targets)),
        list(dict.fromkeys(chain_links)),
        list(dict.fromkeys(way_folders)),
    )


def _broken_hook_link_seals(
    names: list[str],
    sealed: list[str],
    folder_sealable: Callable[[str], bool] | None,
    work_folders: tuple[str, ...] = (),
    owner_uid: int | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Find candidate seals for a hook link that stops at an absent name.

    *names* are the first missing names where a hooks-folder link's kernel lookup
    stops, collected separately by ``_linked_kiro_hook_files``; *sealed* are the folders
    already sealed whole. Such a hook cannot load (``gate.sh ->
    ~/dotfiles/missing/../gate.sh`` with no ``missing``, or a link to a file that is
    gone). Creating the missing final file, or creating a missing intermediate as a
    folder so lookup can continue, can make the hook load. Returns ``(candidates,
    absent)``. *absent* is every such name, for Seatbelt to deny creating (pass
    *folder_sealable* ``None`` there). On Linux each candidate is the absent name and
    the resolved existing folder that would hold it. The namespace plan decides whether
    to seal it after every mount is known. A folder is not a candidate when
    *folder_sealable* rejects it, it holds one of *work_folders* or a per-user tool
    folder, or the caller cannot rename it. *owner_uid* decides the sticky-folder case:
    in a folder such as ``/tmp`` only the owner of the folder or of the sticky folder can
    rename it. The hook is already broken, so the folder seal is needed only until the
    person fixes or removes the link.
    """

    def inside(name: str, folder: str) -> bool:
        return os.path.commonpath([folder, name]) == folder

    def renameable(folder: str) -> bool:
        try:
            folder_stat, parent_stat = os.stat(folder), os.stat(os.path.dirname(folder))
        except OSError:
            return False
        uid = -1 if owner_uid is None else owner_uid
        sticky = parent_stat.st_mode & stat.S_ISVTX
        return not sticky or uid in (folder_stat.st_uid, parent_stat.st_uid)

    absent = [name for name in dict.fromkeys(names) if not os.path.lexists(name)]
    if not absent:
        return [], []
    if folder_sealable is None:
        for name in absent:
            _warn_link_once(
                "a hook link stops at %s, a name that is not there, so the hook cannot load; "
                "the sandbox denies creating it",
                name,
            )
        return [], absent

    candidates: list[tuple[str, str]] = []
    candidate_folders: dict[str, bool] = {}
    # The folder is wherever the first missing name sits, not one the person linked, so
    # one holding a folder the spawn works in, or a per-user tool folder every session
    # writes (``~/.config``, ``~/.cache``), stays open. All compared resolved.
    kept: list[str] | None = None

    def holds_kept(folder: str) -> bool:
        nonlocal kept
        if kept is None:
            home = str(Path.home())
            xdg = {
                "CONFIG": ".config",
                "CACHE": ".cache",
                "DATA": ".local/share",
                "STATE": ".local/state",
            }
            tool_folders = [os.path.join(home, default) for default in xdg.values()]
            for kind in xdg:
                override = os.environ.get(f"XDG_{kind}_HOME", "")
                if os.path.isabs(override):
                    tool_folders.append(override)
            kept = [os.path.realpath(f) for f in (*work_folders, *tool_folders) if f]
        return any(inside(k, folder) for k in kept)

    for name in absent:
        folder = os.path.dirname(name)
        while not os.path.lexists(folder) and folder != os.path.dirname(folder):
            folder = os.path.dirname(folder)
        folder = os.path.realpath(folder)
        if any(inside(folder, s) for s in sealed):
            continue
        sealable = candidate_folders.get(folder)
        if sealable is None:
            sealable = (
                os.path.isdir(folder)
                and folder_sealable(folder)
                and renameable(folder)
                and not holds_kept(folder)
            )
            candidate_folders[folder] = sealable
        if not sealable:
            _warn_link_once(
                "a hook link stops at %s, a name that is not there; %s, the folder that would "
                "hold it, holds a hooks folder, the crew data home, a folder this session "
                "works in or a per-user tool folder, or is a shared system folder, so "
                "Kiro Crew does not seal that folder; whether the name can be created is "
                "left to the folder's permissions and other sandbox rules",
                name,
                folder,
            )
            continue
        candidates.append((name, folder))
    return candidates, absent


def _materialize_kiro_hooks_dirs(configured_hooks_dirs: Sequence[str] | None = None) -> list[str]:
    """Create an absent default or configured hooks directory so the Linux seal has one to bind.

    The namespace launcher seals only a name that exists, and an absent hooks directory
    could be created from inside the sandbox with a hook of the agent's own in it. Only
    the default spellings, each made 0o700 under a parent directory that exists, and the
    configured folder; any other existing name is left alone. A dangling default link is
    kept, and its absent referent is created (like the MCP registry's, with
    ``_registry_chain_end``) only when the referent's parent is a real directory. The
    configured folder, unless it is a default spelling, is made with any missing parents
    by a walk that follows no link (``pinned_fs``), as the reader resolved and
    validated it: never through a link it became, and never by pathname. Never raises,
    like the MCP registry: a directory that cannot be created is logged and left
    unsealed for this spawn, and the file tools stay refused on it either way.
    *configured_hooks_dirs* is the configured folder as the launch already read it;
    ``None`` reads it here.
    """
    created: list[str] = []
    defaults = _default_kiro_hooks_dirs()
    for target in defaults:
        try:
            link_value = os.readlink(target)
        except OSError:
            link_value = None  # absent or not a link: the plain branch
        if link_value is not None:
            try:
                end = _registry_chain_end(target, link_value)
                if end is None:
                    continue  # the chain reaches an existing name: nothing to create
                # A link value may end in "/": create the name the seal lists.
                referent = os.path.normpath(end[0])
                parent = os.path.dirname(referent)
                if stat.S_ISDIR(os.lstat(parent).st_mode):
                    os.mkdir(referent, 0o700)
                    created.append(referent)
                    continue
            except FileExistsError:
                continue
            except (OSError, ValueError):
                pass
            logger.warning(
                "could not create the referent of %s; hooks left unsealed for this spawn",
                safe_terminal_line(target),
            )
            continue
        if os.path.lexists(target) or not os.path.isdir(os.path.dirname(target)):
            continue
        try:
            os.mkdir(target, 0o700)
        except FileExistsError:
            continue
        except OSError:
            logger.warning(
                "could not create %s; hooks left unsealed for this spawn",
                safe_terminal_line(target),
            )
            continue
        created.append(target)
    return created + _materialize_configured_kiro_hooks_dir(configured_hooks_dirs)


def _materialize_configured_kiro_hooks_dir(configured: Sequence[str] | None = None) -> list[str]:
    """The configured half of :func:`_materialize_kiro_hooks_dirs`, all the Seatbelt
    launcher calls: no default folder, and nothing with the setting unset."""
    configured = list(_configured_kiro_hooks_dirs() if configured is None else configured)
    # Only the reader's resolved folder is made: the written spelling names the same
    # folder through links, and resolving it again here would follow one re-pointed since.
    if not configured or configured[-1] in _default_kiro_hooks_dirs():
        return []
    target = configured[-1]
    # Anything already there is left alone, a link included: the walk below follows none.
    if os.path.lexists(target):
        return []
    # Its parents may not exist yet, unlike the default's (``~/.kiro`` always does): make
    # each missing one 0o700, so the folder is present and sealed before a sandbox could.
    missing = [target]
    while not os.path.lexists(os.path.dirname(missing[-1])):
        missing.append(os.path.dirname(missing[-1]))
    existing_parent = os.path.dirname(missing[-1])
    if not os.path.isdir(existing_parent):
        return []
    # Call time: the helper servers that load this module never create a folder.
    from kiro_crew import pinned_fs

    try:
        if not pinned_fs.supports_pinned_walk():
            raise pinned_fs.PinnedPathRefusal("no descriptor-relative walk here")
        # Opened in the folder above, following no link and never by pathname.
        fd = pinned_fs.pin_parent(existing_parent, what="hooks folder", traverse_only=True)
        try:
            for name in reversed(missing):
                child = pinned_fs.create_and_open_dir_at(fd, os.path.basename(name), what="hooks")
                os.close(fd)
                fd = child
        finally:
            os.close(fd)
    except (OSError, pinned_fs.PinnedPathRefusal):
        logger.warning(
            "could not create %s; hooks left unsealed for this spawn",
            safe_terminal_line(target),
        )
        return []
    return [target]


#: What an absent kiro-cli MCP registry is created with: the same "no servers" every
#: reader (kiro-cli, KAS, the MCP page) gives an absent file.
_EMPTY_KIRO_MCP_REGISTRY = b'{\n  "mcpServers": {}\n}\n'


#: How many links a registry chain may pass through before it is left unsealed.
_MAX_REGISTRY_LINK_HOPS = 40


def _registry_chain_end(link: str, value: str) -> tuple[str, str] | None:
    """The absent far end of the link chain at *link*, and its folder, or ``None``.

    *value* is *link*'s own ``readlink``. Each further hop is read exactly once
    with ``readlink`` and the next name is worked out from that value; only a
    hop's FOLDER is resolved, never a name a hop was read from. ``None`` means
    the chain reaches an existing non-link. Raises ``ValueError`` for a chain
    longer than :data:`_MAX_REGISTRY_LINK_HOPS`, and ``OSError`` as the calls do.
    """
    current, hop_value = link, value
    for _ in range(_MAX_REGISTRY_LINK_HOPS):
        lexical = os.path.join(os.path.dirname(current), hop_value)
        parent = os.path.realpath(os.path.dirname(lexical))
        current = os.path.join(parent, os.path.basename(lexical))
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            return current, parent
        if not stat.S_ISLNK(mode):
            return None
        hop_value = os.readlink(current)
    raise ValueError("too many links")


def _materialize_kiro_mcp_registry() -> list[str]:
    """Create an absent kiro-cli ``settings/mcp.json`` so the Linux seal has a file to bind.

    The namespace launcher seals only a name that exists. An absent registry is created
    only under a kiro home that exists, with ``settings`` made 0o700 when missing.
    A dangling registry symlink is preserved and its absent referent is published only
    when its resolved parent is a real directory; no referent parents are created. The
    link is read once with ``readlink`` and the referent comes from that value, so no
    link screen is followed by a second resolve of the same name.

    Published through ``_publish_empty_ceiling`` (a 0o600 sibling temp, then ``os.link``),
    so the name appears only once the whole document is in it: a full disk, a short write
    or a kill mid-write leaves no file rather than an empty one that every later spawn
    would skip and every reader would call corrupt. ``os.link`` never overwrites and never
    follows the target name, so an existing file, or a link the person put there, is
    never touched.

    Never raises, unlike the crew-home ceilings: this file is not a governance ceiling,
    and a spawn must not fail on it. A registry that cannot be created is logged and left
    unsealed for this spawn; the file tools stay refused on it either way.
    """
    created: list[str] = []
    targets = _resolved_kiro_mcp_registry_targets()
    # The far end of every registry link is also a target (its resolved spelling).
    # It is reached only through the link branch below, never through the plain
    # branch's settings mkdir, so a dangling chain creates no folder at its end.
    # Each link is read ONCE (``_registry_chain_end`` reads every further hop once
    # too), and the far end is worked out from those values, never by resolving
    # the registry name again: a link swapped after an ``islink`` screen would
    # otherwise send the publish somewhere unscreened.
    link_values: dict[str, str] = {}
    referents: set[str] = set()
    for target in targets:
        with contextlib.suppress(OSError, ValueError):
            link_values[target] = os.readlink(target)
            # This resolve only SKIPS a target; it never chooses where to write.
            referents.add(os.path.realpath(target))
    for target in targets:
        # Referents use only their existing parent, never the settings mkdir below.
        if target in referents:
            continue
        link_value = link_values.get(target)  # None: not a link, the plain branch
        if link_value is not None:
            try:
                end = _registry_chain_end(target, link_value)
                if end is None:
                    continue  # the chain reaches a real file: nothing to publish
                referent, parent = end
                referents.add(referent)
                if stat.S_ISDIR(os.lstat(parent).st_mode) and _publish_empty_ceiling(
                    referent, parent, _EMPTY_KIRO_MCP_REGISTRY
                ):
                    created.append(referent)
                    continue
            except (OSError, ValueError):
                pass
            logger.warning(
                "could not create the referent of %s; registry left unsealed for this spawn",
                safe_terminal_line(target),
            )
            continue
        settings = os.path.dirname(target)
        if os.path.lexists(target) or not os.path.isdir(os.path.dirname(settings)):
            continue
        try:
            if not os.path.lexists(settings):
                os.mkdir(settings, 0o700)
        except FileExistsError:
            continue
        except OSError as exc:
            logger.warning(
                "could not create %s to seal it read-only: %s",
                safe_terminal_line(target),
                exc.strerror or exc,
            )
            continue
        if _publish_empty_ceiling(target, settings, _EMPTY_KIRO_MCP_REGISTRY):
            created.append(target)
        elif not os.path.lexists(target):
            # Absent after a failed publish, so nothing raced in: really unsealed.
            logger.warning("could not create %s to seal it read-only", safe_terminal_line(target))
    return created


def _materialize_mate_ledger(established: list[str] | None = None) -> list[str]:
    """Create each absent Bot record that gates an approval as ``{}``, so the Linux
    seal has a file to bind.

    The Bot-move ledger first appears at the first Bot move and the revoked-approvals
    record at the first revocation, either of which can come after a sandbox started,
    and ``mount(2)`` cannot seal a name nothing occupies. Every reader
    (``mate_config_migration._read_ledger``, ``mate_held_rules._held_entries``,
    ``mate_approval_revocations.revoked``) reads ``{}`` as an absent record, and each
    writer rewrites it in place, so the seal placed now holds every later save. Only
    under a kiro home that exists, ``mates`` made 0o700 when missing. A record seen
    present is noted in *established*, so one gone by mount time refuses the spawn
    too; one that cannot be created raises :class:`SandboxCeilingUnsealable`, as an
    unsealable ceiling does.
    """
    created: list[str] = []
    for target in _resolved_mate_ledger_targets():
        mates = os.path.dirname(target)
        if os.path.lexists(target):
            _note_established(established, target)
            continue
        if not os.path.isdir(os.path.dirname(mates)):
            continue
        with contextlib.suppress(OSError):  # a failed mkdir fails the publish below
            os.mkdir(mates, 0o700)
        if _publish_empty_ceiling(target, mates):
            created.append(target)
        elif not os.path.lexists(target):  # absent after a failed publish: nothing raced in
            _warn_unsealed_ceiling(target, None)
            raise SandboxCeilingUnsealable(
                f"cannot create the Bot record {safe_terminal_line(target)}: a held "
                "limit or revoked approval recorded while this sandbox runs would stay "
                "writable inside it. "
                "Create it as {} (owner-only), or make its folder writable."
            )
        _note_established(established, target)
    return created


class SandboxCeilingUnsealable(RuntimeError):
    """A governance ceiling could not be made sealable, so the sandbox refuses to launch.

    The seal exists because an unsealed ceiling is a self-elevation hole: a sandboxed
    process that can write ``computer_use.json`` turns on desktop control for itself.
    Launching anyway would run the agent with that hole open while every log line said
    the ceiling was protected, so this is the ``_mount_or_die`` case rather than the
    best-effort one — a control was requested and could not be established.

    Raised out of ``namespace_argv``, so it surfaces to whichever ``wrap_argv`` caller
    asked for the spawn. Those callers report a failed operation; none of them falls back
    to running the command unconfined, which is what makes refusing safe here.

    The three states that reach it are all actionable by an operator, and the message
    names the path for that reason: a DANGLING SYMLINK squatting a ceiling path (either
    tampering, or a link whose destination went away); a data home where creation
    itself fails (a read-only mount, or a filesystem with no hardlink support); and a
    ceiling leaf whose parent directory is missing under a home that IS present,
    which cannot be created or published and would stay writable inside the sandbox.
    An ABSENT home is not among them -- that is the documented skip in
    :func:`_sealable_absent_ceilings`, not a refusal, and it is decided per ceiling
    against the home that owns that ceiling.
    """


# Named by the path callers import it from: an error chain renders each raised class
# as ``module.qualname`` (``subagent._describe_exception``), and that text reaches the
# Subagents panel and tracebacks, so this module's name must not leak into it.
SandboxCeilingUnsealable.__module__ = "kiro_crew.sandbox"


def _warn_unsealed_ceiling(target: str, exc: "OSError | None") -> None:
    """Say WHY the spawn is being refused: this ceiling could not be made sealable.

    Called immediately before :class:`SandboxCeilingUnsealable` is raised, so the spawn
    does NOT proceed — the log line carries the path and the errno that the exception
    message alone would not, and an operator reading it is the only one who can fix the
    data home. ``warning`` rather than ``debug`` for that reason: a refused spawn with no
    explanation is indistinguishable from an unrelated failure.

    Per spawn rather than once per process, matching the launcher's own ``expose_files``
    pre-read warning — a host where this keeps happening has a real problem, and
    de-duplicating it would hide how often the control cannot be established.
    """
    logger.warning(
        "sandbox: REFUSING to launch — could not create the governance ceiling %s (%s). "
        "mount(2) cannot seal a path that does not exist, so proceeding would leave it "
        "writable inside the sandbox",
        target,
        exc if exc is not None else "publish failed",
    )


#: Protected leaves where an ALIASED name is a hard spawn failure, not a warning.
#:
#: These two are reached by the SEALING loop, where ``_warn_if_alias_backed`` warns
#: deliberately: a sealed ceiling is an operator's config file and a dotfile manager
#: (chezmoi, stow) legitimately symlinks one, so refusing would turn a normal setup into a
#: spawn failure for a hole that is pre-existing and narrower than the breakage. The
#: MASKED leaves are a different population and refuse through
#: :func:`_refuse_aliased_masked_leaves`; this set is what the sealing loop refuses.
#:
#: These five are not config files and nothing has a reason to link them:
#:
#: * ``crew-panels`` -- created on demand by the GATEWAY and read by nothing else.
#:   It is bind-MASKED, so a link means the mask attaches to the target while the
#:   link name stays writable in the data home: a sandboxed process unlinks it,
#:   drops its own directory, and forges records the gateway reads back as
#:   authoritative -- past the ownership check and past the redactors.
#: * ``panel-templates`` -- holds the human-authored TEMPLATE whose separation from
#:   crew-published DATA is the whole containment story. Replacing that directory is
#:   authoring markup that renders in the panel, not changing a setting.
#: * ``panel-dismissals`` -- created on demand by the GATEWAY and read by nothing
#:   else, and the link hazard is identical to ``crew-panels``: the mask attaches to
#:   the target while the link NAME stays writable in the data home, so a sandboxed
#:   process unlinks it, drops its own directory, and forges dismissals the gateway
#:   reads back as the operator's -- hiding finished runs from the panel.
#: * ``member-records`` -- created by the GATEWAY and read by nothing else, with the
#:   same link hazard: the mask would attach to the target while the link NAME stays
#:   writable, and the gateway would then read rules, goals and DM bindings back from
#:   a directory a sandboxed process filled.
#: * ``released-sessions`` -- created on demand by the GATEWAY and read by nothing
#:   else, with the same link hazard: a sandboxed process unlinks it, drops its own
#:   directory, and forges entries that have the gateway delete the records they name.
#: * ``kept-grants`` -- created on demand by the GATEWAY and the operator's own
#:   ``kirocrew stop``, with the same link hazard: a sandboxed process unlinks it and
#:   drops a directory of its own, where the user-stop mark a stop writes is lost and
#:   the grants it should end are kept.
#:
#: So for these, a link is refused: the disposition must attach to the same name the
#: reader uses, and following a link is exactly the gap that voids it.
_CREW_NO_ALIAS_LEAVES: frozenset[str] = frozenset(
    {
        "crew-panels",
        "kept-grants",
        "member-records",
        "panel-dismissals",
        "panel-templates",
        "released-sessions",
    }
)


def _symlink_target_display(target: str) -> str:
    """Where the symlink *target* points, rendered for a refusal sentence.

    ``os.readlink`` hands back whatever the link holds, and every
    :class:`SandboxCeilingUnsealable` is printed to a terminal verbatim (``kirocrew
    chat``, ``kirocrew cloud``), so the value passes through ``safe_terminal_line`` here,
    where it is read, rather than at each refusal that quotes it.

    Two placeholders rather than an empty arrow: a link that cannot be READ renders as
    ``(unreadable)``, and one whose target is entirely control bytes escapes to the empty
    string, which would leave ``-> .`` and read as though the refusal had nothing to
    report. The party that plants the link chooses those bytes, so suppressing the value
    silently is the one outcome it must not buy; ``(unprintable)`` says the field was
    withheld and keeps the refusal itself intact.
    """
    pointed_at = "(unreadable)"
    with contextlib.suppress(OSError):
        pointed_at = os.readlink(target)
    return safe_terminal_line(pointed_at) or "(unprintable)"


def _refuse_if_aliased_protected_leaf(target: str) -> None:
    """Refuse the spawn when a protected leaf is reachable under a second name.

    Refuses a symlink at the name, and anything there that is not a real directory.
    Where ``_warn_if_alias_backed`` warns and continues for :data:`_CREW_NO_ALIAS_LEAVES`
    the outcome is a refusal: warning is what made this silent, because the log said the
    path was sealed while the writes went somewhere else. No ``st_nlink`` test, and not
    for lack of one -- every leaf in that set is a DIRECTORY, which cannot carry a second
    hard link, so the shape is unreachable rather than unchecked.
    """
    if os.path.basename(target.rstrip("/" + os.sep)) not in _CREW_NO_ALIAS_LEAVES:
        return
    try:
        info = os.lstat(target)
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode):
        raise SandboxCeilingUnsealable(
            f"the protected directory {safe_terminal_line(target)} is a SYMLINK -> "
            f"{_symlink_target_display(target)}. Its "
            "disposition attaches to this NAME, so the link would leave the name "
            "replaceable inside the sandbox while reads and writes went to an "
            "unfenced inode. Remove the link and use a real directory."
        )
    if stat.S_ISDIR(info.st_mode):
        return
    raise SandboxCeilingUnsealable(
        f"the protected directory {safe_terminal_line(target)} is not a directory. It "
        "must be a real directory under this name for its mask to apply."
    )


def _warn_unsealed_ceiling_parent_missing(target: str, verb: str) -> None:
    """Say WHY the spawn is being refused when the ceiling's PARENT is missing.

    Its own message rather than :func:`_warn_unsealed_ceiling` with no errno,
    because nothing was created or published in this case -- reporting
    "publish failed" would name a syscall that was never attempted and send an
    operator looking at a write path that was never the problem. The leaf's own
    home is present here (an absent one is the documented skip, decided per
    ceiling in :func:`_sealable_absent_ceilings`), so this is a real hole: the
    leaf's parent is missing, so the leaf cannot be sealed and would stay
    writable from inside the sandbox.
    """
    logger.warning(
        "sandbox: REFUSING to launch — cannot %s the governance ceiling %s: its "
        "parent is not a directory. mount(2) cannot seal a path that does not "
        "exist, so proceeding would leave it writable inside the sandbox",
        verb,
        target,
    )


def _warn_if_alias_backed(target: str) -> None:
    """Warn when an ALREADY-PRESENT ceiling is reachable under a second name.

    ``MS_RDONLY`` binds a MOUNT, not an inode, so the seal only covers the path it was
    established on. Two shapes therefore survive it, and both are invisible to the seal
    loop because the path resolves and reads as present:

    * the ceiling is a **symlink**. The launcher seals the inode it resolves to, but the
      link NAME lives in the writable data home, so a sandboxed process can unlink it and
      put a real file of its own there instead;
    * the ceiling is a **regular file with another hardlink**. The alias is a different
      path, so it is outside the read-only mount, and a write through it changes the very
      inode the ceiling exposes.

    Reported, not refused, and deliberately so. Refusing would break the ordinary reasons
    a config file has a second name — a dotfile manager such as chezmoi or GNU stow, or a
    snapshot tool holding a hardlink — by turning them into a hard spawn failure, which is
    a much wider blast radius than the exposure. Neither shape is introduced here either:
    the ceilings this module publishes end at ``st_nlink == 1`` and are never symlinks, so
    this is a PRE-EXISTING property of every entry in ``readonly_dirs``, reachable only on
    a host where something else already created the ceiling that way. Closing it needs the
    data-home root sealed, which is a different change.

    The warning exists because the alternative is worse than the hole: without it the log
    says the ceiling is sealed while it is writable under another name.
    """
    try:
        info = os.lstat(target)
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode):
        logger.warning(
            "sandbox: the governance ceiling %s is a SYMLINK. The seal covers the file it "
            "resolves to, but the link itself sits in a writable directory, so a sandboxed "
            "process can replace the name. Make it a regular file to close that.",
            target,
        )
    elif stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        logger.warning(
            "sandbox: the governance ceiling %s has %d hardlinks. The seal covers this "
            "path only, so a write through another name reaches the same inode. Remove the "
            "extra link to close that.",
            target,
            info.st_nlink,
        )


def _refuse_if_dangling_symlink(target: str) -> None:
    """Refuse the spawn when *target* is a symlink that resolves to nothing.

    A RESOLVING symlink is left to the caller. Most legacy ceilings report that
    alias and seal its referent; a strict directory such as the gateway launcher
    follows this check with :func:`_refuse_if_symlink_leaf` because its lexical name
    selects executable code and must remain the mounted name.
    """
    if not os.path.islink(target) or os.path.exists(target):
        return
    raise SandboxCeilingUnsealable(
        f"the governance ceiling {safe_terminal_line(target)} is a DANGLING symlink -> "
        f"{_symlink_target_display(target)}. "
        "mount(2) cannot seal it and it would leave the path writable inside the "
        "sandbox. Remove the link, or lower agent.sandbox to run without the seal "
        "deliberately."
    )


def _refuse_if_symlink_leaf(target: str) -> None:
    """Refuse when a masked or strict read-only directory leaf is a link.

    Stronger than :func:`_refuse_if_dangling_symlink`, which refuses only a link that
    resolves to nothing. A leaf that RESOLVES -- a link pointing at a real directory --
    is the attacker's entry here: ``os.path.isdir`` follows it and reports a directory,
    so the mask or seal binds over the link's TARGET, not the leaf name. The leaf name
    lives in the writable data home, so a sandboxed process can unlink it and drop an
    agent-controlled directory in its place. Refused, not removed, because ``lstat``
    then ``unlink`` is not atomic.
    """
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SandboxCeilingUnsealable(
            f"cannot stat the masked directory {safe_terminal_line(target)} to check for "
            f"a symlink: {safe_terminal_line(str(exc))}"
        ) from exc
    if stat.S_ISLNK(info.st_mode):
        raise SandboxCeilingUnsealable(
            f"the masked directory {safe_terminal_line(target)} is a SYMLINK -> "
            f"{_symlink_target_display(target)}. The mask would "
            "bind over the link's target, not the name, leaving the leaf replaceable in a "
            "writable parent so a sandboxed process could point the pre-created staging "
            "directory at a tree it controls. Remove the link. To keep what it points at, "
            "put a real directory at this name instead."
        )


def _is_link_or_junction(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or platform_compat.lstat_is_name_surrogate(info)


def _refuse_linked_models_leaf() -> None:
    """Refuse a sealed spawn when the live ``models`` NAME is a symlink or junction.

    The Seatbelt builder's half of the strict-name rule the namespace builder applies
    to every entry of :data:`_CREW_NOFOLLOW_READONLY_DIR_LEAVES` in
    :func:`_materialize_sealable_ceilings`; Seatbelt has no such pass, so it asks here.
    The name lives in the writable data home, so a deny rule written for it covers the
    link and leaves the tree it points at open, and a sandboxed process can write the
    weights there. Steps BELOW the name are not checked here: they sit inside the seal,
    so only the host can have linked one, and the loader that reads the file judges them
    (:func:`require_real_model_path`), failing that one load rather than every spawn.
    Metadata only; the link is neither followed nor removed.
    """
    target = os.path.join(str(config_dir()), "models")
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SandboxCeilingUnsealable(
            f"cannot stat the sealed model directory {safe_terminal_line(target)} to check "
            f"for a symlink: {safe_terminal_line(str(exc))}"
        ) from exc
    if _is_link_or_junction(info):
        raise SandboxCeilingUnsealable(
            f"the sealed model directory {safe_terminal_line(target)} is a SYMLINK or "
            f"JUNCTION -> {_symlink_target_display(target)}. The seal would cover the link "
            "and leave the tree it points at writable from the sandbox. Make models a real "
            "directory; to put the weights on another disk, relocate the whole data home "
            "(KIROCREW_HOME), so the seal covers them."
        )


def require_real_model_path(path: str, *, models_root: str) -> None:
    """Refuse a model LOAD when any name from *models_root* down to *path* is a link.

    PUBLIC, and called by each loader that reads weights from the sealed ``models``
    tree before it opens the file: whisper's ``stt.models.ModelStore._accept_existing``
    (so a link refuses the verify and a download through it alike) and the GGUF's
    ``embeddings._model_file_stamp_unaliased``. The decoder needs no call: the bytes it
    runs are a snapshot ``transcribe._authenticated_ffmpeg`` re-hashes after copying.

    Both backend seals cover paths, not inodes, so a symlink or junction anywhere on the
    way leaves the bytes the loader reads at a target the seal may not cover. A step
    below ``models`` sits inside the seal, so only the host can have made such a link,
    and it threatens only this file's bytes; refusing here fails this one load, where a
    check on the spawn path would refuse every sealed spawn on the host. The ``models``
    name itself is walked too, and also refuses the spawn
    (:func:`_refuse_linked_models_leaf`), because that name sits in the writable data
    home. A HARD LINK on the file is judged on the loader's descriptor instead
    (:func:`require_unaliased_model_file`), and the loader's ``O_NOFOLLOW`` open
    refuses a leaf that becomes a link after this walk.

    Metadata only: ``lstat`` per name, nothing followed, read or removed. A missing
    name ends the walk (the loader then finds no file, or downloads one); a name that
    cannot be stat'ed refuses this load. A path outside *models_root* is not the
    seal's and is not checked.
    """
    root = os.path.normpath(models_root)
    try:
        relative = os.path.relpath(os.path.normpath(path), root)
    except ValueError:  # different Windows drives: not under the models tree
        return
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return
    steps = [] if relative == os.curdir else relative.split(os.sep)
    targets = [root]
    for step in steps:
        targets.append(os.path.join(targets[-1], step))
    for target in targets:
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise SandboxCeilingUnsealable(
                f"cannot stat the sealed model path {safe_terminal_line(target)} to check "
                f"for a link: {safe_terminal_line(str(exc))}. This model is not loaded."
            ) from exc
        if _is_link_or_junction(info):
            raise SandboxCeilingUnsealable(
                f"the sealed model path {safe_terminal_line(target)} is a SYMLINK or "
                f"JUNCTION -> {_symlink_target_display(target)}. The seal covers paths, so "
                "its target could remain writable outside the model tree, and this model "
                "is not loaded. Replace the link with a real directory or file under "
                "models/; to put the weights on another disk, relocate the whole data home "
                "(KIROCREW_HOME), so the seal covers them."
            )


def _require_real_dir_nofollow(target: str) -> None:
    """Confirm *target* is a real directory with NO-FOLLOW semantics, else refuse.

    Called after ``mkdir`` loses the ``EEXIST`` race: something else won the create, and
    ``FileExistsError`` alone does not say WHAT now sits at the name. A plain
    ``os.path.isdir`` would follow a symlink that a racing sandboxed process planted in
    the window between our checks, so the mask would bind over that link's target. Use
    ``lstat`` (never follows) and require a real directory at the leaf itself; a link, a
    file, or anything else there refuses the spawn rather than mask an attacker's target.
    """
    try:
        info = os.lstat(target)
    except OSError as exc:
        raise SandboxCeilingUnsealable(
            f"cannot re-check the masked directory {safe_terminal_line(target)} after a "
            f"create race: {safe_terminal_line(str(exc))}"
        ) from exc
    if stat.S_ISLNK(info.st_mode):
        raise SandboxCeilingUnsealable(
            f"the masked directory {safe_terminal_line(target)} became a SYMLINK -> "
            f"{_symlink_target_display(target)} in the create "
            "race. Refusing rather than binding the mask over the link's target."
        )
    if not stat.S_ISDIR(info.st_mode):
        raise SandboxCeilingUnsealable(
            f"cannot mask {safe_terminal_line(target)}: a non-directory won the create "
            "race at the path"
        )


def _require_real_file_nofollow(
    target: str,
    *,
    harm: str,
    remedy: str,
    fd: "int | None" = None,
    subject: str = "strict governance ceiling",
) -> None:
    """Confirm *target* is a lone regular file, else refuse. For strict file leaves only.

    The file analogue of :func:`_require_real_dir_nofollow`, and stricter than
    :func:`_warn_if_alias_backed` on purpose. That function only WARNS about the two
    shapes an ``MS_RDONLY`` bind cannot cover -- a symlink whose NAME stays replaceable,
    and a regular file carrying a second hardlink whose alias sits outside the mount --
    because refusing them for every ceiling would turn an ordinary dotfile manager or
    snapshot tool into a hard spawn failure, a wider blast radius than the exposure.

    That trade is right for a ceiling whose worst case is a stale policy, and wrong for a
    leaf whose contents pick an unrecoverable action. Two do: an aliased ``cloud.json``
    picks the container image a Fargate launch runs, and the task's execution role
    delivers the model credential into it; an aliased launch record picks which stack a
    ``cloud destroy --yes`` deletes. Both refuse, and both refuse at the seam that
    CONSUMES the file rather than on the spawn path, so the cost is one command's refusal
    instead of every sandboxed spawn on a host whose files legitimately carry a second
    name. Callers keep using :func:`_warn_if_alias_backed` for every other leaf.

    *harm* names what a write through the second name buys, and *remedy* is the one
    command that clears it. They come from the CALLER, with no default, because the two
    strict leaves are refused for different reasons and a message naming the wrong
    consequence sends an operator at the wrong file -- and because a third leaf must state
    its own reason rather than silently inherit the first one's.

    UNCONDITIONAL, and an earlier version of this was not. It exempted a file that
    carried no Fargate block, on the reasoning that an alias selects no image when there
    is no image -- which is wrong, because the agent does not need to swap a field it can
    CREATE. Given a writable alias and no block, an agent writes a COMPLETE block through
    the alias and the owner's next launch runs the image it chose. That is the same
    reasoning that already put this leaf in the pre-create list, where an ABSENT file is
    the dangerous case for exactly this reason; the exemption failed to carry it one step
    further. Any rule that reads the file's current contents has the same hole, because
    contents are what the attacker supplies, so this rule reads no contents at all.

    *fd* is an OPEN descriptor for the file the caller has ALREADY READ, and it changes
    which inode this answers about. Without it the check ``lstat``s the NAME and the
    caller then opens that name again, so the inode that was judged and the inode that was
    consumed are two separate resolutions and nothing ties them together. With it the
    judgement lands on the very descriptor the bytes came from, so a swap at the name
    between the two cannot put un-judged content in front of a caller: the alias question
    is asked about what was read rather than about what the name pointed at earlier.

    The symlink branch is skipped in that mode because it cannot arise there and cannot be
    answered there: a descriptor obtained with ``O_NOFOLLOW`` refuses a symlinked leaf at
    ``open`` time with ``ELOOP``, and ``fstat`` on an ordinary descriptor never reports
    ``S_IFLNK`` in any case. Callers therefore keep the by-name form as well, which is what
    still produces the symlink refusal and its remedy.

    *subject* names the KIND of file in the refusal, because the sentences are read by an
    operator who has to find the thing being described. It defaults to the governance
    ceilings this was written for; a caller guarding a file that is not a ceiling passes its
    own noun rather than sending that operator looking for a policy document.
    """
    if fd is not None:
        try:
            info = os.fstat(fd)
        except OSError as exc:
            raise SandboxCeilingUnsealable(
                f"cannot stat the {subject} {safe_terminal_line(target)}: "
                f"{safe_terminal_line(str(exc))}"
            ) from exc
    else:
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise SandboxCeilingUnsealable(
                f"cannot stat the {subject} {safe_terminal_line(target)}: "
                f"{safe_terminal_line(str(exc))}"
            ) from exc
        if stat.S_ISLNK(info.st_mode):
            raise SandboxCeilingUnsealable(
                f"the {subject} {safe_terminal_line(target)} is a SYMLINK -> "
                f"{_symlink_target_display(target)}. The seal "
                "binds the file it resolves to while the link name stays in a writable "
                "directory, so a sandboxed process could replace the name and "
                f"{safe_terminal_line(harm)}. {safe_terminal_line(remedy)}"
            )
    if not stat.S_ISREG(info.st_mode):
        raise SandboxCeilingUnsealable(
            f"the {subject} {safe_terminal_line(target)} is not a regular file, so the "
            "read-only bind would not cover what a reader resolves there. "
            f"{safe_terminal_line(remedy)}"
        )
    if info.st_nlink > 1:
        raise SandboxCeilingUnsealable(
            f"the {subject} {safe_terminal_line(target)} has "
            f"{info.st_nlink} hardlinks. A bind mount seals a MOUNT, not an inode, so a "
            "write through the other name reaches the very inode this seal exposes "
            f"and can {safe_terminal_line(harm)}. {safe_terminal_line(remedy)}"
        )


def _publish_empty_ceiling(
    target: str, parent: str, content: bytes = _EMPTY_CEILING_DOCUMENT
) -> bool:
    """Write *content* (default: the empty document) to a sibling temp, then link it in.

    Two steps rather than ``open(target, O_CREAT | O_EXCL)`` followed by a write,
    because the one-step form publishes the NAME before the BYTES: a crash, a full
    disk, or a signal in between leaves a zero-length file at the ceiling path, and
    zero length is not valid JSON — the reader would see corrupt where this function
    means absent. Here the target only ever appears once its content is complete.

    ``os.link`` is the publish because it is the no-clobber one: unlike ``os.replace``
    it fails with ``EEXIST`` instead of overwriting, so a racing spawn — or an operator
    writing the real document in the same instant — keeps its file. That is also why
    the ``os.path.exists`` pre-check upstream is an optimisation and not the guard.

    ``mkstemp`` creates the temp file 0o600 before the first byte, so no separate
    lockdown call is needed (and none may be added: a lockdown applied after content
    reaches a published path is the defect ``scripts/check_lockdown_before_publish.py``
    refuses). The mode needs no reassertion either — a umask can only clear bits, never
    add them.

    Returns ``False`` on any failure, having published nothing. The caller decides what
    a failure means; this function's only contract is that the ceiling path is either
    absent or holds the complete document.
    """
    fd = -1
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=_CEILING_TEMP_PREFIX, suffix=".tmp")
        # ``os.write`` is not obliged to consume the whole buffer, and a short write is
        # not an error — it returns a count. Taking that count for success would link a
        # TRUNCATED document, which reads as corrupt rather than as absent and is the
        # exact outcome the temp-then-link shape exists to prevent. Loop, and treat zero
        # progress as an error so a filesystem that accepts nothing cannot spin here.
        view = memoryview(content)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(errno.EIO, "short write to a ceiling temp file", tmp)
            view = view[written:]
        os.close(fd)
        fd = -1
        os.link(tmp, target)
        return True
    except OSError:
        return False
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def _materialize_sealable_parent_dirs(target: str, leaf: str) -> None:
    """Create a nested ceiling's parents without following aliases.

    ``leaf`` is the full relative entry from the strict no-follow list. Each
    intermediate component gets the same owner-only mode and post-race
    validation as the final directory. The data-home root itself is never
    created here.
    """
    relative = os.path.normpath(leaf)
    suffix = os.sep + relative
    normalized = os.path.normpath(target)
    if not normalized.endswith(suffix):
        raise SandboxCeilingUnsealable(
            f"cannot derive the data home for nested governance ceiling {target}"
        )
    data_home = normalized[: -len(suffix)]
    parent_relative = os.path.dirname(relative)
    if not parent_relative or parent_relative == "." or not os.path.isdir(data_home):
        return

    current = data_home
    for component in parent_relative.split(os.sep):
        current = os.path.join(current, component)
        _refuse_if_dangling_symlink(current)
        _refuse_if_symlink_leaf(current)
        if os.path.exists(current):
            _require_real_dir_nofollow(current)
            continue
        try:
            os.mkdir(current, 0o700)
        except FileExistsError:
            _require_real_dir_nofollow(current)
        except OSError as exc:
            raise SandboxCeilingUnsealable(
                f"cannot create the governance ceiling parent {current}: {exc}"
            ) from exc


def _note_established(established: list[str] | None, target: str) -> None:
    """Record *target* as seen present by THIS process, for the launcher to require.

    Separate from each materialiser's return value, which means "what I created" and
    is asserted as such by callers that check an existing ceiling was left alone. The
    launcher needs a different set: every protected target this pass has just SEEN,
    created or already there. It is collected HERE, where the pass is already
    statting and creating off the event loop, and never in the plan --
    ``test_the_planner_reads_nothing_but_its_arguments`` pins that the planner reads
    no path at all, because on a stalled home each probe would block the one loop
    every session, cron and heartbeat shares.
    """
    if established is not None:
        established.append(target)


def _mint_gateway_id_before_seal() -> None:
    """Mint the real gateway id so the read-only seal has the gateway's own inode to bind.

    The id is minted lazily on first read and never changes after that, and
    ``mount(2)`` cannot seal an absent name. Minting here, before the launcher builds
    its mounts, gives the ``gateway_id`` READONLY leaf a target on a fresh install.
    A pre-created stub would not do: the gateway's later mint would ``os.replace`` the
    bound name from the host namespace, which detaches the bind in a running sandbox.

    Skipped for an absent data home, which this path deliberately never scaffolds.
    Imported lazily so this module keeps not loading the config loader. Never raises:
    ``gateway_id`` already falls back to a process-local id on any failure.
    """
    try:
        if not os.path.isdir(config_dir()):
            return
        from kiro_crew import gateway_identity

        gateway_identity.gateway_id()
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        logger.debug("could not mint the gateway id before sealing", exc_info=True)


def _materialize_sealable_ceilings(established: list[str] | None = None) -> list[str]:
    """Create every absent sealable ceiling; return the paths actually created.

    Runs on the Linux spawn path only, immediately before the launcher builds its
    ``readonly_dirs`` mount sequence, so a ceiling that did not exist a moment ago is
    a read-only mountpoint by the time the sandboxed command runs.

    **Fail-closed.** If a ceiling cannot be made sealable this raises
    :class:`SandboxCeilingUnsealable` and the spawn does not happen. That is a
    deliberate reversal of an earlier best-effort version, which warned and continued:
    continuing means the launcher's ``os.path.exists`` guard skips the path, so the
    sandboxed process runs with a writable governance keystone and nothing downstream
    notices. An unsealed ceiling is the one thing this function exists to prevent, so it
    refuses for the same reason ``_mount_or_die`` refuses a failed hiding mount.

    Three states trigger it:

    * a **missing parent** for a ceiling path. Creating the parents would build
      a writable ancestor the agent could rename through, so the safe answer is
      to refuse rather than scaffold;
    * a **dangling symlink** squatting a ceiling path. ``os.path.exists`` follows
      symlinks, so it reads as absent to this function AND to the launcher's guard,
      while ``os.link`` refuses the name as ``EEXIST`` — the sandboxed process's write
      then follows the link and the host reads the result back through the ceiling path.
      It is not removed here: ``islink`` followed by ``unlink`` is not atomic, and the
      dashboard publishes a real keystone over that same name with ``atomic_write``, so
      a removal racing a validated operator write would delete the operator's new
      settings. POSIX offers no unlink-only-if-still-a-symlink, so the safe answer is to
      refuse and let a human resolve it;
    * a **creation failure** other than ``EEXIST`` — a read-only mount, or a filesystem
      with no hardlink support.

    ``EEXIST`` is benign for ordinary ceilings: another spawn or the operator won
    the race and the launcher seals the winner. Strict executable directories have
    a higher bar. Their winner is re-checked with ``lstat`` and must be a real
    directory, because a symlink would move the mount off the name the gateway later
    resolves.

    Never TRUNCATES and never REMOVES: an existing ceiling is left byte-for-byte alone,
    so this can only ever add the absent default.
    """
    created: list[str] = []
    dir_targets, file_targets = _sealable_absent_ceilings()
    _mint_gateway_id_before_seal()

    for target in dir_targets:
        normalized = os.path.normpath(target)
        strict_leaf = next(
            (
                leaf
                for leaf in _CREW_NOFOLLOW_READONLY_DIR_LEAVES
                if normalized.endswith(os.sep + os.path.normpath(leaf))
            ),
            None,
        )
        strict_nofollow = strict_leaf is not None
        if strict_leaf is not None:
            _materialize_sealable_parent_dirs(target, strict_leaf)
        _refuse_if_dangling_symlink(target)
        # BEFORE the warn-and-continue below: for a protected leaf an alias is a
        # refusal, and reaching `_warn_if_alias_backed` would log that the path was
        # covered while the bytes went elsewhere.
        _refuse_if_aliased_protected_leaf(target)
        if strict_nofollow:
            _refuse_if_symlink_leaf(target)
        if os.path.exists(target):
            _note_established(established, target)
            if strict_nofollow:
                _require_real_dir_nofollow(target)
            else:
                # Present, so the launcher will seal it -- but say so when the seal is
                # reachable around rather than through this path.
                _warn_if_alias_backed(target)
            continue
        if not os.path.isdir(os.path.dirname(target)):
            _warn_unsealed_ceiling_parent_missing(target, "create")
            raise SandboxCeilingUnsealable(
                f"cannot seal the governance ceiling {target}: its parent is not "
                "a directory; it would stay writable inside the sandbox"
            )
        try:
            # 0o700 needs no reassertion: a umask can only clear bits, never add them.
            os.mkdir(target, 0o700)
        except FileExistsError:
            if strict_nofollow:
                # A competing creator may have planted a link after the check above.
                # Re-check the winner without following it before trusting the name.
                _require_real_dir_nofollow(target)
            _note_established(established, target)
            continue
        except OSError as exc:
            _warn_unsealed_ceiling(target, exc)
            raise SandboxCeilingUnsealable(
                f"cannot create the governance ceiling {target}: {exc}"
            ) from exc
        created.append(target)
        _note_established(established, target)

    for target in file_targets:
        parent = os.path.dirname(target)
        _refuse_if_dangling_symlink(target)
        if os.path.exists(target):
            _note_established(established, target)
            # WARNS for every leaf, strict ones included. This function runs from
            # ``namespace_argv`` on every Linux sandboxed spawn, so refusing here refuses the
            # whole host's agent work -- a chat turn, a cron job, a subagent -- whenever a
            # governance leaf carries a second name, and a second name is what stow, chezmoi
            # and ``rsync --link-dest`` leave behind. That cost is not paid for the residual:
            # each strict leaf's real harm is answered at the seam that CONSUMES the file --
            # ``require_unaliased_cloud_config`` from the provisioner seam for ``cloud.json``,
            # whose alias would choose the container a launch hands the model credential to,
            # and ``require_unaliased_launch_state`` from ``LaunchState.load`` for the launch
            # record, whose alias would choose the stack a ``destroy --yes`` deletes.
            # The seal is defence in depth here, not the property the design rests on.
            #
            # The warn still fires, because the alias really is outside the read-only bind:
            # a silent skip would leave the log claiming a seal that another name reaches.
            _warn_if_alias_backed(target)
            continue
        if not os.path.isdir(parent):
            _warn_unsealed_ceiling_parent_missing(target, "publish")
            raise SandboxCeilingUnsealable(
                f"cannot publish the governance ceiling {target}: its parent is "
                "not a directory; it would stay writable inside the sandbox"
            )
        if _publish_empty_ceiling(target, parent):
            created.append(target)
            _note_established(established, target)
        elif not os.path.exists(target):
            # Absent after a failed publish, so nothing won the race: the seal really
            # did not apply. ``exists`` rather than a plumbed-through errno because the
            # publish is two syscalls and only the OUTCOME decides whether this matters.
            _warn_unsealed_ceiling(target, None)
            raise SandboxCeilingUnsealable(
                f"cannot publish the governance ceiling {target}; it would stay writable "
                "inside the sandbox"
            )
        else:
            # A competing creator won the publish. Re-checked on the same terms as the
            # present-file branch above -- warned, not refused -- because the reason is the
            # same: this path decides whether every spawn on the host runs, and the alias
            # harm is answered where a launch consumes the file.
            _warn_if_alias_backed(target)
            # Accepted, so ESTABLISHED: losing the race still ends with the object there
            # and this pass having just seen it, which is the same standing a target this
            # pass created has. Leaving it out would hand the launcher a set missing
            # exactly the names a concurrent creator touched.
            _note_established(established, target)

    # The cron store's layout is decided here, on the trusted side, once its directory
    # exists, before any sandboxed process runs.
    # A home with no old store whose layout cannot be recorded refuses the launch: a
    # sandbox must not run while the move could still take an old-location file as the store.
    # An unresolvable data home is the documented skip of `_sealable_absent_ceilings`: no
    # install to protect, so no layout to record either.
    from kiro_crew.cron_service.store_location import settle_layout

    try:
        home = Path(str(config_dir()))
    except Exception:  # pragma: no cover - defensive, same posture as the resolver above
        logger.debug("could not resolve the crew data home for the cron layout", exc_info=True)
        return created
    try:
        settle_layout(home)
    except OSError as exc:
        _warn_unsealed_ceiling(str(home / "cron-store" / ".layout"), exc)
        raise SandboxCeilingUnsealable(
            f"cannot record the cron store layout in {home}: {exc}"
        ) from exc
    return created


def _warn_aliased_strict_leaves() -> None:
    """Report an aliased strict leaf on the universal spawn path, without refusing.

    Same two shapes :func:`_warn_if_alias_backed` covers, over the strict leaves, and
    reported for the same reason: a second name on a configuration file is what a dotfile
    manager or a hardlinking backup leaves behind, and refusing it here refuses EVERY
    sandboxed spawn on the host. The seal is still not covering that alias, so saying
    nothing would leave a log claiming a seal that is reachable under another name.

    The refusal for the one leaf whose alias picks a credential recipient lives at the point
    that consumes it, :func:`require_unaliased_cloud_config`, so the consequence lands on the
    launch rather than on everything else the host does.
    """
    for leaf in _CREW_NOFOLLOW_READONLY_FILE_LEAVES:
        _warn_if_alias_backed(os.path.join(str(config_dir()), leaf))


def require_unaliased_cloud_config() -> None:
    """Refuse an aliased ``cloud.json`` at the point a launch consumes it.

    PUBLIC, and called from ``platform.defaults.DefaultRemoteProvisionerProvider`` where the
    saved block becomes a `FargateLaunchEngine`. That is the only place the alias matters: a
    write through an unsealed second name picks the container image a launch runs, and the
    task's execution role delivers the model credential into it.

    Placed here rather than on the spawn path so the refusal costs one lane's launch instead
    of every sandboxed spawn on a host whose files legitimately carry a second name. It is
    still unconditional on CONTENT -- an agent that can write through an alias does not need
    to swap a block it can create -- and reads no file contents, only ``lstat``.

    Platform-independent, and that is why it is one function rather than a check inside each
    launcher: the refusal is a fact about the NAME and never depended on the sealing
    mechanism, so a per-launcher copy would only give the two platforms something to drift
    on. Both mechanisms are name-based and neither follows a link -- a read-only bind seals a
    mount, a Seatbelt ``deny file-write*`` matches a pathname -- so in each case the alias
    reaches the same inode by a name the rule does not cover.
    """
    for leaf in _CREW_NOFOLLOW_READONLY_FILE_LEAVES:
        _require_real_file_nofollow(
            os.path.join(str(config_dir()), leaf),
            harm=(
                "choose the container image a Fargate launch runs, which is what the task's "
                "execution role delivers the model credential into"
            ),
            remedy=(
                "Make the path a lone regular file: replace a link with a regular file, or "
                "break the extra hardlink."
            ),
        )


def _delete_file_command(target: str, *, windows: "bool | None" = None) -> str:
    """The command an operator runs to delete *target*, in the shell they are actually in.

    A refusal's whole value is that the person reading it can act on it, so the remedy has to
    be a command that exists on their box. ``rm`` is not one on Windows outside PowerShell, and
    POSIX single quotes are not quoting characters to ``cmd`` at all -- so ``shlex.quote`` on a
    ``C:\\...`` path produces ``rm 'C:\\Users\\...'``, which names a command they do not have,
    quoted in a way their shell would not accept, for a file they do have.

    ``del`` is the one spelling that works in both shells a Windows operator is plausibly in:
    a ``cmd`` builtin, and a PowerShell alias for ``Remove-Item``. Double quotes are what both
    accept, and a Windows path cannot contain ``"``, so no escaping question arises.

    *windows* defaults to this host and exists as a PARAMETER so BOTH renderings are
    exercisable from one platform. Every platform defect in this area came from the same shape:
    a string written once, verified where it was written, and asserted as general. A default-only
    reading of ``IS_WINDOWS`` would leave the Windows branch measurable on Windows alone, which
    is how this one reached CI.
    """
    on_windows = platform_compat.IS_WINDOWS if windows is None else windows
    if on_windows:
        return f'del "{target}"'
    return f"rm {shlex.quote(target)}"


def require_unaliased_launch_state(path: str, *, fd: "int | None" = None) -> None:
    """Refuse an alias-backed launch record at the point a command consumes its tag.

    PUBLIC, and called from ``cloud.launch_state.LaunchState.load`` -- the one read every
    tag-consuming verb goes through, and the read ``cloud destroy`` resolves its target
    from. The harm is narrower than ``cloud.json``'s and just as unrecoverable: a write
    through an unsealed second name puts any tag in the record, and ``cloud destroy --yes``
    deletes the stack it names. ``cloud launch`` re-attaching to a forged tag is the same
    substitution, quieter.

    The record is sealed against agent writes on three layers already -- the file-write
    gate, the kernel read-only seal, and pre-creation so an absent name cannot be squatted
    -- and every one of those covers a PATH. An alias reaches the same inode by a name none
    of them names, which is exactly the gap this refuses; the layers are what keep an agent
    from creating the alias in the first place, and this is what stops a tag being consumed
    from one that already exists.

    Takes the path being READ rather than deriving it, so the file this checks and the file
    the caller goes on to consume cannot be two different files.

    *fd* is how the check stops being a check-then-use. Without it this ``lstat``s the NAME
    and the caller opens that name again, so the judged inode and the consumed inode are two
    resolutions with a window between them. ``LaunchState.load`` therefore calls this twice:
    once by name, which is what refuses a symlinked leaf and names the remedy, and once on
    the DESCRIPTOR the record's bytes were actually read from, after the read. The second
    call is what ties the answer to the inode that was consumed, so content that was never
    judged cannot be put in front of a caller by swapping the name in between.

    What that does NOT close, stated because the guard's value depends on it: an alias that
    existed EARLIER, was written through in place, and was unlinked before this read leaves a
    lone regular file holding forged bytes, and no ``lstat`` or ``fstat`` rule can see that
    an inode once had a second name. Closing that shape needs the tag verified through a
    channel the sandbox cannot reach, or the unbounded verb requiring an explicit ``--tag``;
    both are design choices for the launch lane rather than something this seam can decide.
    So this remains one layer of several -- what it now guarantees is that the layer answers
    about the right inode.

    NOT added to :data:`_CREW_NOFOLLOW_READONLY_FILE_LEAVES`. That list is walked where a
    spawn is prepared, so a leaf in it refuses every sandboxed spawn on a host whose files
    legitimately carry a second name (stow, chezmoi, ``rsync --link-dest``) -- the whole box
    for one command's exposure, and the regression a review already blocked once. The warn
    on the spawn path stays a warn.
    """
    _require_real_file_nofollow(
        path,
        harm=(
            "choose which stack `kirocrew cloud destroy --yes` deletes, and a deleted stack "
            "and its data do not come back"
        ),
        remedy=(
            f"Remove the aliased name with `{_delete_file_command(path)}`; `kirocrew cloud list` "
            "finds your instance again."
        ),
        fd=fd,
    )


def require_unaliased_model_file(path: str, *, fd: int) -> None:
    """Refuse an alias-backed loader file at the point a loader is about to trust it.

    PUBLIC, and called from ``embeddings._model_file_stamp_unaliased`` before llama.cpp maps
    the bundled GGUF, and from ``stt.models.ModelStore._verified_on_disk`` -- the single gate
    for "there is already a usable file here", which hashes the file and then hands its PATH
    to a native loader that reopens it. That gap is the whole exposure: a second name on the
    same inode is a writable handle onto bytes the digest already blessed, and the ``models``
    seal covers paths, so no mount or Seatbelt rule names the alias. The GGUF has no
    digest at load, which makes the same alias worse rather than harmless: nothing else
    stands between a write through it and the next load.

    Takes a DESCRIPTOR and nothing else, which is what makes this a check rather than a
    check-then-use. The judgement lands on the inode the digest was computed from, so a swap
    at the name between the hash and this call cannot put un-judged content in front of the
    loader. There is deliberately no by-name mode: ``O_NOFOLLOW`` on the loader's own open
    already refuses a symlinked leaf, reported as this same exception, and the loader's own
    walk (:func:`require_real_model_path`) is what refuses a symlink or junction at the
    directory components above it.

    Refuses the LOAD, not the spawn. The blast radius of refusing here is one model load on a
    host whose weights carry a second name; refusing on the spawn path would cost every
    sandboxed spawn on that host, which is the whole box for one file's exposure.

    What this does NOT close: an alias that existed earlier, was written through, and was
    unlinked before the check leaves a lone regular file holding forged bytes, and no
    ``fstat`` rule can see that an inode once had a second name; the whisper digest catches
    those bytes, and the GGUF has no digest at load. Nor does it see a descriptor opened
    through such an alias and still held. The whisper verifier judges before its first read
    and refuses an inode stamp that moves during the read, but a write through a held
    descriptor after the hash and before the native loader reopens the path is not seen.
    The seal and the file-write gate are what keep the agent from creating the alias at
    all; this is what stops bytes being consumed through one that already exists.
    """
    _require_real_file_nofollow(
        path,
        harm=(
            "replace the verified weights with bytes no digest covered, which the loader "
            "then reopens by name and uses for every later request"
        ),
        remedy=(
            "Replace the link with a plain copy: copy it to a temporary name in the same "
            "directory, then rename that copy over this path."
        ),
        fd=fd,
        subject="verified model file",
    )
