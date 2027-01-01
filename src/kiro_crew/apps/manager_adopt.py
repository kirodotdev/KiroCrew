"""Adopting a builtin-owned record onto its repository, and recovering interrupted updates.

:func:`adopt_builtin_record` is ``update_app`` with an adoption provenance: the
tree, ``data/``, ``.app_secret`` and approved grants are carried exactly as an
update carries them, and the record becomes a registry record in the same file
transaction (``manager_install.update_app``). :func:`recover_interrupted_adoption`
puts back the old version a hard kill in the middle of that transaction left beside it, for
an update of any app (``interrupted_updates.recover_all``), and
:func:`sweep_completed_swap_leftovers` removes what a kill after its record was
durable left behind, for any update of any app.

Part of the ``kiro_crew.apps.manager`` family: callers and tests reach every name here
as ``kiro_crew.apps.manager.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import re
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.apps import protected_app_state
from kiro_crew.apps.execution import APP_NAME_RE
from kiro_crew.apps.manager_builtins import _builtin_owns_install
from kiro_crew.apps.manager_install import AdoptionProvenance, app_lifecycle_lock, update_app
from kiro_crew.apps.manager_records import (
    INSTALLED_META_FILENAME,
    UPDATE_STAGING_DIRNAME,
    UPDATE_TREE_PHASES,
    AppResult,
    _read_installed,
    _tree_swap_state,
    _update_in_progress,
    _update_marker_dir,
    _update_tree_prefix,
    app_dir,
    apps_dir,
    hold_app_record_lock,
    holds_app_record_locks,
)
from kiro_crew.apps.manager_tree import (
    _keep_mark,
    _owned_data_dir,
    _pin,
    _pinned_app_dir,
    _remove_any_shape,
    _restore_old_entries,
    _update_trees,
)
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.platform_compat import is_link_or_junction, pid_exists, pinned_directory

if TYPE_CHECKING:
    from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline

logger = logging.getLogger("kiro_crew.apps.manager")


@holds_app_record_locks
def adopt_builtin_record(
    name: str,
    source: Path,
    *,
    repository: str,
    commit: str,
    baseline: GrantBaseline | None = None,
) -> AppResult:
    """Swap *name*'s builtin-owned record to the verified tree at *source*. Blocking.

    Refuses (``not_builtin_owned``) a record a user installed under the name, and
    (``adoption_would_widen``, from ``update_app``) a tree whose manifest would hold
    back a grant the adoption does not carry
    (``builtin_adoption_checks.held_outside_carried``) or widen session control. Nothing
    is mutated on a refusal.
    *baseline* is the pin row's frozen copy once the wheel copy is gone, compared
    and carried in place of the record's copy and approved set, as E9 compared it.
    """
    hold_app_record_lock(name)
    existing = _read_installed(name)
    if existing is None or not _builtin_owns_install(existing):
        return AppResult(
            ok=False,
            name=name,
            error=f"app {name!r} is not a built-in record",
            error_code="not_builtin_owned",
        )
    return update_app(
        source,
        expected_name=name,
        source_repository=repository,
        _adoption=AdoptionProvenance(repository=repository, commit=commit, baseline=baseline),
    )


@holds_app_record_locks
def readopt_record(
    name: str,
    source: Path,
    *,
    repository: str,
    commit: str,
    baseline: GrantBaseline | None = None,
    keep_old: Path,
    kept: list[str],
) -> AppResult:
    """:func:`adopt_builtin_record` again, for a record already on *repository*. Blocking.

    For ``builtin_adoption_heal``: the record lost its trust, and the verified tree
    replaces whatever its directory holds before it is granted again. The old app files
    are moved to *keep_old*; *kept* receives the path they ended up at.
    """
    from kiro_crew.apps.builtin_adoption import record_is_adopted_from

    hold_app_record_lock(name)
    if not record_is_adopted_from(_read_installed(name), repository):
        return AppResult(
            ok=False,
            name=name,
            error=f"app {name!r} is not installed from its pinned repository",
            error_code="not_adopted_record",
        )
    return update_app(
        source,
        expected_name=name,
        source_repository=repository,
        _adoption=AdoptionProvenance(
            repository=repository, commit=commit, baseline=baseline, keep_old=keep_old, kept=kept
        ),
    )


#: The ``<pid>-<8 hex>`` stem ``update_app`` gives its sibling trees and its token.
_LEFTOVER_STEM_RE = re.compile(r"(\d+)-[0-9a-f]{8}")


def _retired_trees(
    name: str,
    phases: tuple[str, ...] = UPDATE_TREE_PHASES,
    *,
    legacy: bool = False,
    strict: bool = False,
) -> list[Path]:
    """*name*'s update sibling trees in *phases*: a phase prefix, then exactly a generated stem.

    A bare prefix match would also take another app's sidecars when that app's
    name is *name* plus ``-update-old-<digits>``. *legacy* looks beside the app
    directory instead, where a version before the sealed staging folder left them.
    With *strict*, a folder that cannot be inspected (a link at the staging name, a
    listing error other than absence) raises ``OSError`` instead of reading as empty.
    """
    parent = app_dir(name).parent
    if not legacy:
        parent = parent / UPDATE_STAGING_DIRNAME
        if is_link_or_junction(parent):
            if strict:
                raise OSError(f"{parent} is a link: not inspected")
            return []  # a link at the gateway's name is not ours to list or sweep
    prefixes = [_update_tree_prefix(name, phase) for phase in phases]
    try:
        return sorted(
            p
            for p in parent.iterdir()
            for prefix in prefixes
            if p.name.startswith(prefix) and _LEFTOVER_STEM_RE.fullmatch(p.name[len(prefix) :])
        )
    except FileNotFoundError:
        return []
    except OSError:
        if strict:
            raise
        return []


def _tree_stem(tree: Path) -> str:
    """The ``<pid>-<8 hex>`` stem a sibling tree's name ends in."""
    return "-".join(tree.name.rsplit("-", 2)[1:])


@holds_app_record_locks
def recover_interrupted_adoption(name: str) -> bool:
    """Restore the version a hard-killed update or adoption swap was replacing. Blocking.

    Acts only when an update marker is present and the
    live record is gone, and only on an unambiguous state: exactly one ``out`` or
    ``old`` tree holding the old record. An update still running in another process
    holds the app's record lock, so this waits for it and then finds its record.
    What the update had replaced outside the app's folder (approved permissions, startup
    approval, the owner's disable, the UI script copy) goes back first, since the
    record that ends the recovery comes back last. The old entries go back by the swap's own
    restore (``data/`` and ``.app_secret`` stay where they are); a swap of the
    earlier shape, which moved the whole tree and set ``data/`` aside, is put back
    by the branch below it. Returns True when it restored anything; an ambiguous
    state is logged (``recovery_ambiguous``) and left untouched, and
    ``register_builtin_apps`` registers nothing over it.
    """
    if not _update_in_progress(name):
        return False
    hold_app_record_lock(name)
    dest = app_dir(name)
    if (dest / INSTALLED_META_FILENAME).is_file():
        return False
    retired = _retired_trees(name, ("out", "old"))
    tmp_data = dest.parent / f".{name}-data-tmp"
    tmp_secret = dest.parent / f".{name}-secret-tmp"
    legacy = _retired_trees(name, ("out", "old"), legacy=True)
    if legacy:
        # A tree from before the sealed staging folder sat where a sandboxed
        # session could write, so it is not restored on trust; the marker stays.
        logger.warning("recovery_needs_operator: %s has a pre-upgrade tree %s", name, legacy)
        return False
    # Only the tree the swap recorded in gateway-protected state: one merely found in the
    # staging folder may predate its seal. No record leaves the marker and the files.
    stem = protected_app_state.read_update_stem(name)
    if stem is None:
        logger.warning("recovery_needs_operator: %s has no recorded update tree", name)
        return False
    named = {f"{_update_tree_prefix(name, phase)}{stem}" for phase in ("out", "old")}
    retired = [t for t in retired if t.name in named]
    if len(retired) != 1 or not (retired[0] / INSTALLED_META_FILENAME).is_file():
        logger.warning("recovery_ambiguous: %s has %d retired trees", name, len(retired))
        return False
    if is_link_or_junction(dest) or is_link_or_junction(retired[0]):
        logger.warning("recovery_ambiguous: %s or its retired tree is a link", name)
        return False
    from kiro_crew.apps import interrupted_updates  # noqa: PLC0415 - the listing's import budget

    try:
        interrupted_updates.restore_outside_the_tree(name)
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("The approvals of %s could not be put back", name, exc_info=True)
        return False
    # ``out``: the old entries were still moving out, so none of the new are in.
    moving_out = retired[0].name.startswith(_update_tree_prefix(name, "out"))
    set_aside = os.path.lexists(tmp_data) or os.path.lexists(tmp_secret)
    if moving_out or (dest.is_dir() and not set_aside):
        if not dest.is_dir():
            logger.warning("recovery_ambiguous: %s has no app directory", name)
            return False
        trees = _update_trees(name, _tree_stem(retired[0]))
        with contextlib.ExitStack() as pins:
            try:
                dest_pin = pins.enter_context(contextlib.closing(_pin(_pinned_app_dir(name))))
                retired_pin = pins.enter_context(
                    contextlib.closing(_pin(trees[1] if moving_out else trees[2]))
                )
            except OSError:
                logger.warning("recovery_ambiguous: %s or its retired tree cannot be held", name)
                return False
            if not _restore_old_entries(
                name, trees, [] if moving_out else None, dest_pin, retired_pin
            ):
                return False
    elif not _recover_whole_tree_swap(name, retired[0]):
        return False
    shutil.rmtree(_update_marker_dir(name), ignore_errors=True)
    with contextlib.suppress(OSError):
        protected_app_state.write_update_stem(name, None)
    logger.info("Put back the version of %s that an interrupted update was replacing", name)
    return True


def _recover_whole_tree_swap(name: str, retired: Path) -> bool:
    """Put back a swap that moved the whole tree to *retired* and set ``data/`` aside."""
    dest = app_dir(name)
    tmp_data = dest.parent / f".{name}-data-tmp"
    tmp_secret = dest.parent / f".{name}-secret-tmp"
    partial_data = dest / "data"
    if (retired / "data").exists() and tmp_data.exists():
        logger.warning("recovery_ambiguous: %s has data in two places", name)
        return False
    if dest.exists() and partial_data.exists() and tmp_data.exists():
        logger.warning("recovery_ambiguous: %s has data in two places", name)
        return False
    # A kill after the copy: the half-written replacement tree goes, after
    # anything preserved that was already put back into it is moved aside again.
    if dest.exists():
        if _owned_data_dir(partial_data):
            rename_with_retry(partial_data, tmp_data)
        partial_secret = dest / ".app_secret"
        if partial_secret.is_file() and not tmp_secret.exists():
            rename_with_retry(partial_secret, tmp_secret)
        shutil.rmtree(dest)
    retired.rename(dest)
    if _owned_data_dir(tmp_data) and not (dest / "data").exists():
        rename_with_retry(tmp_data, dest / "data")
    if tmp_secret.is_file() and not (dest / ".app_secret").exists():
        rename_with_retry(tmp_secret, dest / ".app_secret")
    return True


#: An update marker (``.<name>-update-inflight``) or a sibling tree
#: (``.<name>-update-{new,out,old}-<pid>-<8 hex>``), with the app name as group 1.
_SWAP_LEFTOVER_RE = re.compile(r"\.(.+)-update-(?:inflight|(?:new|out|old)-\d+-[0-9a-f]{8})")


def _leftover_owner_dead(stem: str) -> bool:
    """Whether the ``<pid>-<8 hex>`` *stem* of a token or sibling tree names a dead process.

    Any other stem, this process, and a pid that still exists (or cannot be
    signalled) all count as alive: such a leftover is kept.
    """
    match = _LEFTOVER_STEM_RE.fullmatch(stem)
    if match is None:
        return False
    pid = int(match.group(1))
    return pid != os.getpid() and not pid_exists(pid)


def swap_leftover_names() -> list[str]:
    """App names that have an update marker beside their directory or a staged tree."""
    try:
        entries = [entry.name for entry in apps_dir().iterdir()]
    except OSError:
        return []
    staging = apps_dir() / UPDATE_STAGING_DIRNAME
    try:
        if not is_link_or_junction(staging):
            entries += [entry.name for entry in staging.iterdir()]
    except OSError:
        pass
    names = {match.group(1) for match in map(_SWAP_LEFTOVER_RE.fullmatch, entries) if match}
    return sorted(name for name in names if APP_NAME_RE.fullmatch(name))


@holds_app_record_locks
def sweep_completed_swap_leftovers(name: str) -> bool:
    """Remove what a hard-killed update of *name* left that nothing can still need. Blocking.

    ``update_app`` writes the new ``installed.json`` and only then removes the
    retired tree and its token in ``.<name>-update-inflight``. A kill in between
    leaves both: the retired tree is read as a second record of the app, and the
    marker reads as an update still in flight, which withholds grants and keeps a
    former built-in from being released once it is uninstalled. The caller holds
    ``app_lifecycle_lock(name)``.

    A token is removed only when its process is gone, and the rest only when no
    token of a live process remains. A sibling tree (``new``, ``out`` or ``old``)
    is removed only beside a readable live record in a directory that is not a
    link: none then holds anything the live app needs, and removing an ``old`` one
    is the step ``update_app`` would have run next. The UI script copy the update set
    aside goes with them. Without a record no tree is
    removed, and the marker goes only when nothing is set aside (no ``out`` or
    ``old`` tree, ``.<name>-data-tmp`` or ``.<name>-secret-tmp``), since it is
    what keeps ``register_builtin_apps`` and a later update off a killed swap's
    files. Returns True when it removed anything.
    """
    if _tree_swap_state(name)[0]:
        return False
    hold_app_record_lock(name)
    try:
        return _sweep_dead_leftovers(name)
    except OSError:
        logger.warning("Could not sweep the interrupted update of %s", name, exc_info=True)
        return False


def _sweep_dead_leftovers(name: str) -> bool:
    """The removal half of :func:`sweep_completed_swap_leftovers`; raises ``OSError``."""
    dest = app_dir(name)
    # A pre-upgrade tree beside the app is removed under the same checks; it is
    # never restored (see recover_interrupted_adoption), only deleted.
    retired = _retired_trees(name) + _retired_trees(name, legacy=True)
    if is_link_or_junction(dest):
        return False
    stands = _read_installed(name) is not None
    if not stands:
        set_aside = (dest.parent / f".{name}-data-tmp", dest.parent / f".{name}-secret-tmp")
        if (
            _retired_trees(name, ("out", "old"), strict=True)
            or _retired_trees(name, ("out", "old"), legacy=True, strict=True)
            or any(map(os.path.lexists, set_aside))
        ):
            return False
        retired = []
    removed = False
    marker = _update_marker_dir(name)
    if is_link_or_junction(marker) or (os.path.lexists(marker) and not marker.is_dir()):
        return False
    if marker.is_dir():
        for token in sorted(marker.iterdir()):
            if _leftover_owner_dead(token.name):
                token.unlink(missing_ok=True)
                removed = True
        try:
            marker.rmdir()
        except OSError:
            return removed  # a live update still holds a token: it owns the rest
        removed = True
    if stands:
        from kiro_crew.apps import protected_app_ui  # noqa: PLC0415 - the listing's import budget

        protected_app_ui.discard_set_aside(name)
    for tree in retired:
        # Re-checked at deletion: the folder a tree was listed from must still be ours.
        # shortcut: a path check, not a pinned dir fd; the staging name is sealed from
        # sandboxed spawns, so only an unsandboxed local process could swap it in between.
        if is_link_or_junction(tree.parent):
            continue
        if _leftover_owner_dead(_tree_stem(tree)):
            # "new" is the fetched tree; under a mark the others are the only copy.
            mark = _keep_mark(tree.parent, name, _tree_stem(tree))
            if os.path.lexists(mark) and not tree.name.startswith(_update_tree_prefix(name, "new")):
                # Phase and stem only: the full tree name would read as a leftover again.
                phase = "old" if tree.name.startswith(_update_tree_prefix(name, "old")) else "out"
                kept = tree.with_name(f".{name}-kept-{phase}-{_tree_stem(tree)}")
                rename_with_retry(tree, kept)
                logger.warning("The old files of %s are kept in %s", name, kept)
            else:
                _remove_any_shape(tree)
            removed = True
    _sweep_dead_keep_marks(name)
    if removed:
        logger.info("Removed what an interrupted update of %s left beside its directory", name)
    return removed


def _sweep_dead_keep_marks(name: str) -> None:
    """Remove *name*'s keep marks that no dead or live swap's old tree needs any more."""
    staging = app_dir(name).parent / UPDATE_STAGING_DIRNAME
    try:
        # Held open across the listing and the deletes: both act on this folder, not its name.
        pin = pinned_directory(staging, links_only=True)
    except OSError as exc:
        # Absent, or a link at the name (the errno differs by platform): nothing of ours.
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EMLINK):
            return
        raise
    with pin:
        entries = pin.names()
        held = {
            entry[len(tree) :]
            for tree in (_update_tree_prefix(name, phase) for phase in ("out", "old"))
            for entry in entries
            if entry.startswith(tree) and _LEFTOVER_STEM_RE.fullmatch(entry[len(tree) :])
        }
        prefix = _keep_mark(staging, name, "").name
        for entry in entries:
            stem = entry[len(prefix) :]
            if entry.startswith(prefix) and stem not in held and _leftover_owner_dead(stem):
                with contextlib.suppress(FileNotFoundError):
                    pin.unlink(entry)


async def sweep_interrupted_updates(names: Iterable[str] | None = None) -> None:
    """Run :func:`sweep_completed_swap_leftovers` for *names*, or every app with leftovers.

    Never raises. Each app under its ``app_lifecycle_lock``, off the event loop.
    Without *names* it lists the apps directory first: a tracked task kicked after
    the listener serves. Before APPLY only the few names
    ``builtin_adoption.apply_builtin_adoptions`` passes are swept.
    """
    if names is None:
        try:
            names = await asyncio.to_thread(swap_leftover_names)
        except Exception:  # noqa: BLE001 - a sweep failure must not escape the task
            logger.warning("Could not list interrupted app updates", exc_info=True)
            return
    for name in names:
        try:
            async with app_lifecycle_lock(name):
                await asyncio.to_thread(sweep_completed_swap_leftovers, name)
        except Exception:  # noqa: BLE001 - one app's leftovers must not stop the others
            logger.warning("Could not sweep the interrupted update of %s", name, exc_info=True)
