"""Installed apps' folders as read-only entries of the sandbox's read-only layer.

An agent's sandboxed shell must not change the code an installed app runs, which the
gateway later starts outside the sandbox. Every ``<data home>/apps/<name>/`` folder is
sealed read-only for a sandboxed spawn, and its ``data/`` folder stays writable. The seal
rides the layer ``agent.sandbox_readonly_paths`` and its exceptions already use, so the
planner and both renderers apply it as they apply an operator's own entries.

Three sandboxed gateway steps legitimately write their own app's folder: the spawn-time
``npm install`` of a Node backend, an app's lifecycle script and the dependency
provisioning that builds a local-path requirement. Each names that folder in
``extra_writable_dirs``, and :func:`split_own_app_dirs` turns the name into a seal left off
for that one folder and that one spawn. Every other app stays sealed. An app's long-running
backend names nothing, so it cannot write its own code.

Two kinds of app are left unsealed, so no existing app loses a write it has today:

* an app whose ``data/`` holds a mask or a read-only seal of its own (a built-in with
  declared credential files, or an app declaring ``credentialMasks`` or
  ``agentReadOnlyDirs``). The layer refuses a ``data/`` exception that holds a crew
  seal, which would leave the app's data unwritable;
* an app without a real ``data/`` folder. The layer needs the exception to exist, and the
  gateway creates the folder when it first runs the app.
"""

from __future__ import annotations

import errno
import os
from collections.abc import Iterable
from pathlib import Path

from kiro_crew.config.paths import config_dir
from kiro_crew.sandbox_plan import path_within

_DATA = "data"


def _apps_dir() -> Path:
    """The data home's ``apps/``, read now."""
    return Path(config_dir()) / "apps"


def _app_names(root: Path) -> list[str]:
    """The real app folders directly under *root*: no link, no name an app cannot have."""
    from kiro_crew.apps.manifest_names import KEBAB_RE

    try:
        entries = list(os.scandir(root))
    except (FileNotFoundError, NotADirectoryError):
        return []
    # Any other failure (a mode the agent set on ``apps/``) is not "no apps": it raises,
    # so the spawn fails closed instead of running unsealed.
    # ``app.json`` marks an installed app: a keep-data uninstall leaves only ``data/``.
    return sorted(
        e.name
        for e in entries
        if KEBAB_RE.fullmatch(e.name)
        and e.is_dir(follow_symlinks=False)
        and _installed(root, e.name)
    )


def _installed(root: Path, name: str) -> bool:
    """Whether *name* under *root* is an installed app, even part-way through an update.

    An update moves ``app.json`` out before the new one moves in (a rollback does the
    same), while its trees (``.<name>-update-<phase>-`` in the sealed staging folder)
    exist from before the move-out until after the move-in. So the manifest is looked
    for, then the trees are listed afresh, then the manifest is looked for again: a
    manifest missing at the first look is either still mid-swap at the listing or back
    by the last look.
    """
    from kiro_crew.apps.manager import (
        _LEFTOVER_STEM_RE,
        UPDATE_STAGING_DIRNAME,
        UPDATE_TREE_PHASES,
        _update_tree_prefix,
    )

    manifest = root / name / "app.json"
    if _is_file(manifest):
        return True
    prefixes = [_update_tree_prefix(name, phase) for phase in UPDATE_TREE_PHASES]
    # The whole generated name, as ``_retired_trees`` matches it: a bare prefix would also
    # take the trees of an app named ``<name>-update-old-...``. A listing error raises.
    try:
        with os.scandir(root / UPDATE_STAGING_DIRNAME) as listing:
            if any(
                e.name.startswith(p) and _LEFTOVER_STEM_RE.fullmatch(e.name[len(p) :])
                for e in listing
                for p in prefixes
            ):
                return True
    except FileNotFoundError:
        pass  # no staging folder yet: no update has run
    return _is_file(manifest)


def _is_file(path: Path) -> bool:
    """``path.is_file()``, but a folder a shell made unreadable under ``apps/`` (which is
    not sealed) is not an installed app, so it cannot make every spawn raise."""
    try:
        return path.is_file()
    except OSError:
        return False


def guarded_app_names(leaves: Iterable[str]) -> frozenset[str]:
    """The apps that have a crew mask or seal inside their folder, among crew-home *leaves*."""
    names: set[str] = set()
    for leaf in leaves:
        head, _, rest = leaf.partition("/")
        name, _, below = rest.partition("/")
        if head == "apps" and name and below:
            names.add(name)
    return frozenset(names)


def declared_app_guards(names: Iterable[str]) -> frozenset[str]:
    """Those of *names* whose mask or seal a sandboxed spawn could not have declared.

    An app-declared leaf can come from a retained ``apps/.<name>-*.json`` record, which
    sits beside the app folders, outside the seal. So a guard counts only when the app's
    own installed ``app.json`` (sealed), the ``app.json`` of a tree this process's open
    update swap made (where the manifest is while the swap moves it; a tree merely
    found in the staging folder may predate its seal and is never read) or a
    shipped built-in (or its frozen pin) declares it; for an installed app the record
    matches its ``app.json`` anyway. A manifest that cannot be read declares nothing,
    which leaves the app sealed.
    """
    from kiro_crew.apps import agent_readonly_dirs, credential_masks
    from kiro_crew.apps.manager import _tree_swap_paths

    root = _apps_dir()
    kinds = (credential_masks.CREDENTIAL_MASKS, agent_readonly_dirs.KIND)
    shipped = {n for k in kinds for n in credential_masks.declared_masks(installed=False, kind=k)}
    return frozenset(
        n
        for n in names
        if n in shipped
        or any(
            credential_masks._read_entries(folder / "app.json", n, k)
            for folder in (root / n, *_tree_swap_paths(n))
            for k in kinds
        )
    )


def split_own_app_dirs(dirs: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split *dirs* into the installed app folders and every other directory.

    An app folder is a real directory directly under the data home's ``apps/``, spelled
    as the gateway spelled it. Only the gateway's own spawns name one, so it is not a
    carve-out the planner validates: :func:`app_tree_layer` leaves it unsealed instead.
    """
    root = os.path.realpath(_apps_dir())
    own: list[str] = []
    rest: list[str] = []
    for raw in dirs:
        # The entry itself, never its link target: a link named for one app must not
        # exempt the app it points at. Only the parent (``apps/``) is resolved.
        path = os.path.normpath(raw) if raw and os.path.isabs(raw) else ""
        name = os.path.basename(path)
        if (
            path
            and os.path.realpath(os.path.dirname(path)) == root
            and not name.startswith(".")
            and not os.path.islink(path)
            and os.path.isdir(path)
        ):
            own.append(raw)
        else:
            rest.append(raw)
    return tuple(own), tuple(rest)


def app_tree_layer(
    guarded: frozenset[str],
    own: Iterable[str] = (),
    operator_readonly: Iterable[str] = (),
    protected_roots: Iterable[str] = (),
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The read-only entries and ``data/`` exceptions for the installed apps.

    *guarded* names the apps left unsealed (:func:`guarded_app_names`); *own* names the
    folders of the app a spawn is installing or running a lifecycle script for.
    An app inside one of the operator's own read-only entries (*operator_readonly*) gets no
    ``data/`` exception: that would re-open what the operator sealed. Its folder stays an
    entry, so a rule the plan refuses leaves the code sealed. An entry the plan refuses
    (``/``, or one holding a *protected_roots* stand-in root) withholds no exception.
    """
    from kiro_crew.apps.manager import ensure_update_staging_dir

    root = _apps_dir()
    # Every update's trees live here, so it is sealed whether or not an update is running:
    # a session started before an update cannot edit what the update moves in.
    # A file at its name is kept and raises: the spawn fails closed, never unsealed.
    # On a read-only ``apps/`` mount it cannot be made, and nothing can write there.
    try:
        readonly: list[str] = [str(ensure_update_staging_dir())]
    except OSError as exc:
        if exc.errno != errno.EROFS:
            raise
        readonly = []
    skip = {os.path.basename(os.path.normpath(p)) for p in own}
    # normpath first, as the planner probes it: ``link/..`` must resolve the same way here.
    ceilings = [
        os.path.realpath(os.path.normpath(p)) for p in operator_readonly if os.path.isabs(p)
    ]
    held = [os.path.normpath(r) for r in protected_roots]
    # The plan refuses these entries (``operator_readonly_layer``): they govern nothing.
    ceilings = [c for c in ceilings if c != os.sep and not any(path_within(r, c) for r in held)]
    writable: list[str] = []
    for name in _app_names(root):
        data = root / name / _DATA
        if name in guarded or name in skip or data.is_symlink() or not data.is_dir():
            continue
        readonly.append(str(root / name))
        real = os.path.realpath(data)  # a rule on ``data/`` itself already seals it
        if not any(real == c or real.startswith(c.rstrip(os.sep) + os.sep) for c in ceilings):
            writable.append(str(data))
    return tuple(readonly), tuple(writable)
