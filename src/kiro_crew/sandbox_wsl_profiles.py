"""The Windows profiles a WSL host mounts, each treated by the sandbox like the WSL home.

WSL mounts each Windows drive with the Windows user's access, so a sandboxed process can
open the credential places and the Kiro Crew data of a Windows profile. The file tools
already refuse them (``security.paths_wsl_profiles``); this module finds the ones a spawn's
tier hides or seals under ``$HOME`` in each of those same profiles.
``sandbox_argv._live_plan_host`` imports it on use, on the namespace backend only.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from collections.abc import Iterator
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.sandbox_leaves import _CREW_HOME_PREFIXES

if TYPE_CHECKING:
    from kiro_crew.sandbox_plan import PlanHost, SandboxRequest

logger = logging.getLogger("kiro_crew.sandbox")

#: How long a spawn waits for the profiles' folders. A drive that does not answer by then
#: gets no mask, and the spawn starts: a mount on it could not be placed either.
_LISTING_BUDGET_SECS = 5.0
#: The last listing a spawn gave up on. While it still runs no other is started, so a drive
#: that never answers costs one wait, and later spawns neither wait nor pile up threads.
_missed: list[Future[Any] | None] = [None]
#: The one file created in a Windows data home that lacks it (:func:`_create_deny_settings`).
_DENY_SETTINGS = "denied_commands.json"
_CREW_ROOTS = tuple(f"{prefix}/" for prefix in _CREW_HOME_PREFIXES)


class WslProfileTargets(NamedTuple):
    """What a spawn hides, seals and pins in the Windows profiles, as paths on disk."""

    dirs: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    readonly: tuple[str, ...] = ()
    #: Files inside :attr:`dirs` that stay readable, as their ``$HOME`` namesakes do.
    exposed: tuple[str, ...] = ()
    #: The folders above Crew data, which a rename would carry out from under its mount.
    parents: tuple[str, ...] = ()


def with_wsl_profiles(host: PlanHost, request: SandboxRequest, crew_home: str) -> PlanHost:
    """*host* with every ``$HOME``-relative place it hides or seals at *request*'s tier also
    hidden or sealed in each Windows profile; *host* itself off WSL.

    *crew_home*, the data home, and ``$HOME`` keep their own rules when a profile holds them.
    The places join the fields for stores in the person's own folders, so none of them refuses
    an operator's write exception that holds the profile.
    """
    from kiro_crew.sandbox_plan import BACKEND_NAMESPACE  # on use: a helper never plans
    from kiro_crew.sandbox_probe import is_wsl  # call time: patched by tests

    if request.backend != BACKEND_NAMESPACE or not is_wsl():
        return host
    tier = request.tier
    hidden = {*host.tier_dirs, *(host.cc_files if tier in ("cc", "strict") else ())}
    exposed = set(host.cc_expose_files if tier == "cc" else ())
    if tier == "strict":  # the launcher hides ``~/.ssh`` but its ``known_hosts``
        hidden.add(".ssh")
        exposed.add(".ssh/known_hosts")
    # ``run`` is sealed in the data home through ``voice_runtime_parents``.
    readonly = {*host.crew_readonly_targets, *(f"{root}run" for root in _CREW_ROOTS)}
    found = _bounded_targets(host.home, crew_home, hidden, readonly, exposed)
    return dataclasses.replace(
        host,
        moved_store_dirs=(*host.moved_store_dirs, *found.dirs),
        moved_store_files=(*host.moved_store_files, *found.files),
        store_copies=found.exposed,
        project_mcp_targets=(*host.project_mcp_targets, *found.readonly),
        project_ancestor_guards=(*host.project_ancestor_guards, *found.parents),
    )


def _bounded_targets(
    home: str, crew_home: str, hidden: set[str], readonly: set[str], exposed: set[str]
) -> WslProfileTargets:
    """:func:`_targets` within :data:`_LISTING_BUDGET_SECS`. Never raises: a profile, folder or
    drive that cannot be listed adds nothing, and the spawn starts."""
    from kiro_crew.security.paths_wsl_profiles import _started

    job = _missed[0]
    try:
        if job is None or job.done():
            job = _started(_targets, home, crew_home, hidden, readonly, exposed)
            return job.result(timeout=_LISTING_BUDGET_SECS)
        raise FuturesTimeoutError
    except FuturesTimeoutError:
        _missed[0] = job
        logger.warning(
            "SECURITY: a Windows drive did not answer in %d seconds, so the sandbox does not "
            "hide the Windows profiles' credential folders from this command",
            _LISTING_BUDGET_SECS,
        )
    except Exception:
        logger.warning(
            "SECURITY: the Windows profiles could not be listed, so the sandbox does not hide "
            "their credential folders from this command",
            exc_info=True,
        )
    return WslProfileTargets()


def _targets(
    home: str, crew_home: str, hidden: set[str], readonly: set[str], exposed: set[str]
) -> WslProfileTargets:
    """The *hidden*, *readonly* and *exposed* places that exist in each Windows profile."""
    own = {ident for path in (home, crew_home) if (ident := _reached(path)) is not None}
    dirs: list[str] = []
    files: list[str] = []
    sealed: list[str] = []
    kept: list[str] = []
    parents: dict[str, None] = {}
    for profile in _profiles():
        if _reached(profile) in own:
            continue
        for rel, path, is_dir in _present(profile, hidden | readonly | exposed, own):
            if rel in hidden:
                # A ``~/.ssh`` linked here is one folder with this one. The launcher's own
                # ssh mask holds it, and reads its ``known_hosts`` after every other mask.
                if rel != ".ssh" or not _same_folder(os.path.join(home, rel), path):
                    (dirs if is_dir else files).append(path)
            elif rel in readonly:
                sealed.append(path)
            # A linked folder's file comes back by its ``$HOME`` name; twice ends the spawn.
            elif not is_dir and not _same_folder(
                os.path.dirname(os.path.join(home, rel)), os.path.dirname(path)
            ):
                kept.append(path)
            if rel.startswith(_CREW_ROOTS):
                above = os.path.dirname(path)
                while above != profile:
                    parents[above] = None
                    above = os.path.dirname(above)
    return WslProfileTargets(tuple(dirs), tuple(files), tuple(sealed), tuple(kept), tuple(parents))


def _reached(path: str) -> tuple[int, int] | None:
    """The identity of what *path* reaches, links followed; ``None`` when it cannot be read."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino)


def _same_folder(one: str, other: str) -> bool:
    ident = _reached(one)
    return ident is not None and ident == _reached(other)


def _profiles() -> list[str]:
    """Each profile folder the file tools anchor their floor on, resolved, once each."""
    from kiro_crew.security import paths_targets
    from kiro_crew.security.paths_wsl_profiles import _wsl_windows_profiles

    fixed, drives, _fenced = _wsl_windows_profiles(oldest=paths_targets._HOME_TARGETS_TTL_MAX_SECS)
    return list(dict.fromkeys([*(real for _p, real in fixed), *(real for _p, real, _e in drives)]))


def _present(
    profile: str, wanted: set[str], own: set[tuple[int, int]]
) -> Iterator[tuple[str, str, bool]]:
    """``(place, path on disk, is a folder)`` of each *wanted* place under *profile*.

    Each folder is listed once and only when a wanted place may lie in it: asking for every
    place by name costs one round trip to Windows each. Names match without case, as Windows
    opens them. A folder in *own*, one that cannot be listed and a broken link are skipped.
    """
    tree: dict[str, Any] = {}
    for rel in wanted:
        node = tree
        for name in rel.split("/"):
            node = node.setdefault(name.casefold(), {})
        node[""] = rel  # no name is empty
    crew = tree.get(".kiro", {}).get("crew")
    todo = [(profile, tree)]
    while todo:
        folder, node = todo.pop()
        try:
            hits = _listed(folder, node)
            if node is crew and _create_deny_settings(folder, hits):
                hits = _listed(folder, node)
        except OSError:
            continue
        for entry, below in hits:
            try:
                is_dir = entry.is_dir()
                if not is_dir and not entry.is_file():
                    continue
            except OSError:
                continue
            if is_dir and _reached(entry.path) in own:
                continue
            if "" in below:
                yield below[""], entry.path, is_dir
            if is_dir and below.keys() - {""}:
                todo.append((entry.path, below))


def _listed(folder: str, node: dict[str, Any]) -> list[tuple[os.DirEntry[str], dict[str, Any]]]:
    """Each entry of *folder* whose name *node* wants, with what is wanted below it."""
    with os.scandir(folder) as entries:
        return [(e, node[key]) for e in entries if (key := e.name.casefold()) in node]


def _create_deny_settings(folder: str, hits: list[Any]) -> bool:
    """Create the deny settings a Windows data home *folder* lacks, so their seal has a target.

    Empty, which the install that owns the folder reads as no file.
    shortcut: every other ceiling and hidden leaf absent there has no rule until a later spawn
    finds it; upgrade one by one, once its Windows reader is shown to take it empty as absent.
    """
    from kiro_crew.sandbox_seals import _publish_empty_ceiling

    if any(entry.name.casefold() == _DENY_SETTINGS for entry, _below in hits):
        return False
    return _publish_empty_ceiling(os.path.join(folder, _DENY_SETTINGS), folder)
