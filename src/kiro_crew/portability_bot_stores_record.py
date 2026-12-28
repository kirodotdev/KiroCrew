"""The locked steps of a carried dashboard: its package published, its record added.

``portability_bot_stores`` imports these names and calls them. Each function here reads
what it needs of that module at call time, so a test's patch on
``portability_bot_stores`` reaches it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
from collections.abc import Sequence
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.members import MEMBERS_DIR_NAME

if TYPE_CHECKING:
    from kiro_crew.portability_bot_stores import BoundIndex

logger = logging.getLogger("kiro_crew.portability_bot_stores")


def _holds_a_dashboard(folder: Path, *, owned: bool) -> bool:
    """Whether *folder* holds a dashboard the import must not add a record to.

    A link does: nothing is written behind it. Else, for this Bot's own slug that is a
    record, and for any other slug it is anything but the two lock files: a page, a
    preview or versions there are another Bot's.
    """
    from kiro_crew.portability_bot_stores import _is_link

    if _is_link(folder):
        return True
    if owned:
        return os.path.lexists(folder / "instance.json")
    if not os.path.lexists(folder):
        return False
    from kiro_crew.dashboard_templates import instance

    locks = {instance._LOCK_FILE, instance._PACKAGE_SAVE_LOCK_FILE}
    try:
        with os.scandir(folder) as entries:
            return any(entry.name not in locks for entry in entries)
    except OSError:
        return True


#: What a stopped import leaves in a Bot's folder: a file or folder it had not published
#: yet, or the second name of a file it had (``_publish_file``, ``_rename_noreplace``).
_LEFTOVER_RE = re.compile(
    r"\.(?:instance\.json|history\.json|versions|briefing\.md|welcome_claimed\.json)"
    r"\.publish-[0-9a-f]{16}"
)


def _remove_leftovers(mc: Path, slug: str) -> None:
    """Remove what an import that stopped left hidden in *slug*'s two folders; log a failure.

    Asked before the folders are judged: a hidden name would make a new Bot's folder
    another Bot's, and a published file with a second name is left out of an export.
    Only names this module makes go, under the instance's lock, which the record step
    of a running import holds.
    """
    from kiro_crew.dashboard_templates import instance
    from kiro_crew.portability_bot_stores import _FAILURES, _is_link, _pinned_dir, _remove_sibling

    failures: tuple[type[BaseException], ...] = (*_FAILURES, instance.InstanceError)
    member = (MEMBERS_DIR_NAME, slug)

    def left(parts: Sequence[str]) -> list[str]:
        folder = mc.joinpath(*parts)
        if any(_is_link(mc.joinpath(*parts[: n + 1])) for n in range(len(parts))):
            return []
        return [name for name in os.listdir(folder) if _LEFTOVER_RE.fullmatch(name)]

    for parts in (member, (*member, "dashboard")):
        try:
            if not left(parts):
                continue
            with instance._locked(instance.instance_dir(slug)), _pinned_dir(mc, parts) as fd:
                if fd is None:
                    continue
                for name in left(parts):
                    if name.startswith(".versions."):
                        _remove_sibling(fd, name)
                    else:
                        os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            continue
        except failures:
            logger.warning("import: a leftover stayed in %s", "/".join(parts), exc_info=True)


def _move(mc: Path, parts: Sequence[str], root: Path, to: Sequence[str]) -> None:
    """Rename ``mc/parts`` to the free name ``root/to`` through pinned parents.

    A plain rename, unlike :func:`_rename_noreplace`, which removes what it could
    not publish: what this moves is never deleted.
    """
    from kiro_crew.portability_bot_stores import _pinned_dir

    with _pinned_dir(mc, parts[:-1]) as src_fd, _pinned_dir(root, to[:-1]) as dst_fd:
        if src_fd is None or dst_fd is None:
            rename_with_retry(mc.joinpath(*parts), root.joinpath(*to))
        else:
            os.rename(parts[-1], to[-1], src_dir_fd=src_fd, dst_dir_fd=dst_fd)


def _move_back(mc: Path, parts: Sequence[str], stage: Path, name: str) -> bool:
    """Move what this import added at ``mc/parts`` into the stage as *name*; True when moved."""
    from kiro_crew.portability_bot_stores import _FAILURES

    try:
        _move(mc, parts, stage, (name,))
    except _FAILURES:
        logger.warning("import: %s stayed in place", "/".join(parts), exc_info=True)
        return False
    return True


def _package_mark(root: Path, package: str) -> tuple[int, int, str]:
    """What ``root/artifacts/<package>`` is: its ``(st_dev, st_ino)`` and its files' digest.

    A rename keeps all three; an edit, or another folder at the name, changes one.
    """
    from kiro_crew.portability_bot_stores import _list_files, _package_file_cap, _read_staged

    folder = root / "artifacts" / package
    st = os.stat(folder, follow_symlinks=False)
    digest = hashlib.sha256()
    for key in _list_files(root, PurePath("artifacts", package)):
        name = "/".join(key).encode()
        data = _read_staged(folder.joinpath(*key), _package_file_cap())
        digest.update(b"%d %d " % (len(name), len(data)) + name + data)
    return st.st_dev, st.st_ino, digest.hexdigest()


def _publish_bound(stage: Path, mc: Path, package: str, slug: str, index: "BoundIndex") -> str:
    """Publish *slug*'s checked package, then ask the library again whether it may stay.

    :meth:`BoundIndex.refusal` let it through on what was read before. Another writer
    may have saved a dashboard since: this Bot's first one, or one that fills the
    library. So the store is read anew with the package in it, and a refusal, a read
    that fails included, takes this package back (:func:`_take_back`), never the other
    writer's; one that cannot be taken back is named in ``index.stays``. All of it runs
    under the lock a dashboard save holds from its lookup to its write
    (``instance.package_save_lock``), so a save of this Bot is wholly before it, and is
    seen, or wholly after it, and updates this package. That lock is refused where the
    Bot's dashboard folder is a link: nothing is then published.

    Lock order: this one, then the artifact store's. The instance's own lock is never
    held here, and the record and page steps that take it come after.

    ``""`` when published, ``exists`` as :func:`_publish_artifact` says, else the reason.
    """
    from kiro_crew.dashboard_templates import instance
    from kiro_crew.portability_bot_stores import _FAILURES, _publish_artifact

    failures: tuple[type[BaseException], ...] = (*_FAILURES, instance.InstanceError)
    try:
        with instance.package_save_lock(slug):
            mark = _package_mark(stage, package)
            reason = _publish_artifact(stage, mc, package)
            if reason:
                return reason
            index.forget()
            reason = index.refusal(package, slug)
            if reason:
                if not _take_back(stage, mc, package, mark):
                    index.stays.append(
                        f"dashboard: artifacts/{package} stays in place although it was refused "
                        f"({reason}); delete it if a dashboard can no longer be saved"
                    )
                index.forget()
            return reason
    except failures:
        logger.warning("import: dashboard artifact %r was not installed", package, exc_info=True)
        return "write_failed"


def _take_back(stage: Path, mc: Path, package: str, mark: tuple[int, int, str]) -> bool:
    """Move the package just published into the stage while it is still what *mark* says.

    True when it left.

    Under the artifact store's lock, which every writer of a stored artifact in this
    process holds, so none edits it between the check and the move. One that changed,
    cannot be read or cannot be moved stays, and the log says so.
    """
    from kiro_crew.artifacts import STORED_READ_FAILURES
    from kiro_crew.portability_bot_stores import _FAILURES, _artifact_store, _move_back

    try:
        with _artifact_store(mc)._lock:
            if _package_mark(mc, package) == mark:
                return _move_back(mc, ("artifacts", package), stage, f"withdrawn-{package}")
        logger.warning("import: dashboard artifact %r changed meanwhile and stays", package)
    except (*_FAILURES, *STORED_READ_FAILURES):
        logger.warning("import: dashboard artifact %r stays in place", package, exc_info=True)
    return False


#: A dashboard file or folder a record step adds, and the name one with no record is
#: kept under. The record goes in last: it is what makes a dashboard here.
_RECORD_PARTS = (
    ("versions", "versions-set-aside-{}"),
    ("history.json", "history-set-aside-{}.json"),
    ("instance.json", ""),
)


def _add_record(mc: Path, slug: str, stage: Path, *, owned: bool, notes: list[str]) -> str:
    """Add the staged ``versions/``, history and record into the dashboard folder.

    The one way a record goes in, into a new folder and into one that is here, all
    under the instance's write lock, which makes the folder and which an adopt, an
    apply, a rollback and a preview take. A package save takes it for its apply, which
    then writes over what is added here. Whether the folder holds a dashboard is judged
    inside (:func:`_holds_a_dashboard`), and what is there with no record to name it is
    set aside. A failure, or a record that does not read back, moves what this call
    added into the stage, never the folder.

    ``""`` when added and read back, ``here`` when the folder holds a dashboard,
    ``write_failed`` or ``unreadable_record`` when no record added here is left,
    ``stuck`` when it is. *notes* gets a line for each thing set aside or left.
    """
    from kiro_crew.dashboard_templates import instance
    from kiro_crew.portability_bot_stores import (
        _FAILURES,
        MAX_FILE_BYTES,
        _move_back,
        _publish_file,
        _read_staged,
        _record_state_ok,
        _rename_noreplace,
    )

    dash = (MEMBERS_DIR_NAME, slug, "dashboard")
    where = "/".join(dash)
    staged = stage / "dashboard"
    try:
        with instance._locked(instance.instance_dir(slug)):
            if _holds_a_dashboard(mc.joinpath(*dash), owned=owned):
                return "here"
            added: list[str] = []
            try:
                for name, aside in _RECORD_PARTS:
                    if aside and os.path.lexists(mc.joinpath(*dash, name)):
                        aside = aside.format(secrets.token_hex(8))
                        _move(mc, (*dash, name), mc, (*dash, aside))
                        notes.append(f"dashboard {name} with no record: kept at {where}/{aside}")
                    if name == "versions":
                        if os.path.lexists(staged / name):
                            source = (stage.name, "dashboard", name)
                            _rename_noreplace(stage.parent, source, mc, (*dash, name))
                            added.append(name)
                    elif os.path.lexists(staged / name):
                        data = _read_staged(staged / name, MAX_FILE_BYTES)
                        _publish_file(data, mc, (*dash, name))
                        added.append(name)
                if _record_state_ok(slug):
                    return ""
                failed = "unreadable_record"
            except _FAILURES:
                logger.warning("import: %r's dashboard was not installed", slug, exc_info=True)
                failed = "write_failed"
            # The record first: what it names never leaves while it stays.
            while added and _move_back(mc, (*dash, added[-1]), stage, f"rolled-back-{added[-1]}"):
                added.pop()
            notes.extend(f"dashboard: {where}/{name} stays in place" for name in added)
            if "instance.json" in added:
                return "stuck"
            # A record at the name now is another writer's.
            return "here" if os.path.lexists(mc.joinpath(*dash, "instance.json")) else failed
    except (OSError, instance.InstanceError):
        logger.warning("import: %r's dashboard was not installed", slug, exc_info=True)
        return "write_failed"
