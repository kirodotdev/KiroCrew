"""The record step of a carried dashboard: judged and added under the instance's write lock.

``portability_bot_stores`` imports these names and calls them. Each function here reads
what it needs of that module at call time, so a test's patch on
``portability_bot_stores`` reaches it.
"""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Sequence
from pathlib import Path

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.members import MEMBERS_DIR_NAME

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
                        _publish_file(data, staged / name, mc, (*dash, name))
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
