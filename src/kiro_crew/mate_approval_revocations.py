# SPDX-License-Identifier: Apache-2.0
"""Approvals the owner took away from a crewmate's worker, kept beside its file.

The worker base wins for its own approvals (``mate_worker.merge_worker_spec``),
so a removed one is recorded in ``~/.kiro/mates/revoked-approvals.json``
(``{"<file id>": ["@server/tool", ...]}``) and :func:`strip` takes it back out.
An unreadable record raises :class:`RevocationsUnreadable`, never reads empty.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The capability sections whose rows are approvals.
APPROVAL_SECTIONS = ("allowedTools", "autoApprove")


def _path() -> Path:
    from kiro_crew.config import paths as paths_mod

    return paths_mod.mate_agents_dir().parent / "revoked-approvals.json"


class RevocationsUnreadable(Exception):
    """The revoked-approvals record exists but cannot be read as one."""


def _journal() -> Path:
    return _path().with_name("revoked-approvals.next.json")


def _read(path: Path, *, journal: bool = False) -> dict[str, list[str]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise  # the caller decides what an absent file means
    except (OSError, ValueError) as exc:
        logger.warning("%s is unreadable", path.name, exc_info=True)
        raise RevocationsUnreadable(f"{path.name} is unreadable") from exc
    if not isinstance(raw, dict):
        raise RevocationsUnreadable(f"{path.name} is not an object")
    if journal:
        version = raw.get("journal")
        raw = raw.get("record")
        if type(version) is not int or version != 1 or not isinstance(raw, dict):
            # In particular, the materializer's bare {} is not a saved record.
            raise RevocationsUnreadable(f"{path.name} is not a recovery journal")
        if not all(
            isinstance(rows, list) and all(isinstance(row, str) for row in rows)
            for rows in raw.values()
        ):
            raise RevocationsUnreadable(f"{path.name} contains invalid approvals")
        return raw
    return {
        k: [r for r in v if isinstance(r, str)]
        for k, v in raw.items()
        if isinstance(k, str) and isinstance(v, list)
    }


def _read_record() -> tuple[dict[str, list[str]], bool]:
    """Return the record and whether it came from the journal."""
    path = _path()
    try:
        return _read(path), False
    except FileNotFoundError:
        return {}, False
    except RevocationsUnreadable:
        pass
    try:
        return _read(_journal(), journal=True), True
    except (FileNotFoundError, RevocationsUnreadable):
        # The writer may have finished the primary while we were reading the journal.
        try:
            return _read(path), False
        except FileNotFoundError as exc:
            raise RevocationsUnreadable(f"{path.name} disappeared during recovery") from exc


def revoked(file_id: str) -> list[str]:
    """The approvals revoked for crewmate file *file_id*, ``[]`` when none. Blocking.

    Raises :class:`RevocationsUnreadable` when the record exists but cannot be read.
    A reader that sees a cut-off save uses the journal without changing either file.
    """
    if not file_id:
        return []
    data, _ = _read_record()
    return list(data.get(file_id, []))


def record(file_id: str, removed: list[str], added: list[str]) -> None:
    """Note *removed* approvals as revoked and *added* ones as granted again. Blocking.

    Returns once the record and its directory entry are on disk. Raises
    :class:`RevocationsUnreadable` rather than overwrite a record it cannot read.
    Callers serialize saves with ``agents_spec_lock``. Journal before rewriting in
    place: a running Linux sandbox bind-mounts the inode read-only.
    """
    if not file_id or not (removed or added):
        return
    from kiro_crew.atomic_write import fsync_dir, rewrite_in_place

    data, recovered = _read_record()
    path = _path()
    if recovered:
        recovered_text = json.dumps(data, indent=2, sort_keys=True) + "\n"
        rewrite_in_place(path, recovered_text, restrict_to_owner=True)
        fsync_dir(path.parent)
    current = [r for r in data.get(file_id, []) if r not in set(added)]
    current = list(dict.fromkeys([*current, *removed]))
    if current:
        data[file_id] = current
    else:
        data.pop(file_id, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    journal_text = json.dumps({"journal": 1, "record": data}, indent=2, sort_keys=True) + "\n"
    rewrite_in_place(_journal(), journal_text, restrict_to_owner=True)
    fsync_dir(path.parent)
    rewrite_in_place(path, text, restrict_to_owner=True)
    fsync_dir(path.parent)


def changed_approvals(
    old_rows: dict[str, dict[str, Any]], new_rows: dict[str, dict[str, Any]]
) -> tuple[list[str], list[str]]:
    """The approvals an edit removes and adds, from the editor's section rows."""
    removed: list[str] = []
    added: list[str] = []
    for section in APPROVAL_SECTIONS:
        before = set(old_rows.get(section, {}))
        after = set(new_rows.get(section, {}))
        removed += sorted(before - after)
        added += sorted(after - before)
    return removed, added


def strip(spec: dict[str, Any], refs: list[str]) -> dict[str, Any]:
    """*spec* with every approval in *refs* taken out of ``allowedTools`` and ``autoApprove``."""
    if not refs:
        return spec
    gone = set(refs)
    allowed = spec.get("allowedTools")
    if isinstance(allowed, list):
        spec["allowedTools"] = [r for r in allowed if r not in gone]
    servers = spec.get("mcpServers")
    if isinstance(servers, dict):
        for name, entry in servers.items():
            approve = entry.get("autoApprove") if isinstance(entry, dict) else None
            if isinstance(approve, list):
                entry["autoApprove"] = [t for t in approve if f"@{name}/{t}" not in gone]
    return spec
