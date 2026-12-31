"""What a Crew backup carries, component by component.

This extends :mod:`kiro_crew.snapshot_components` (which stays the table a snapshot bundle
reads) with the components a backup adds -- chat transcripts, the harness session layer,
Bot records, workflows -- and the three facts a backup run needs per component: how to read
it (``kind``), whether it needs a per-component yes at restore (``fenced``), and which of
its own paths never ship.

Paths here are data-home-relative. Where the data-home location of a component is not yet
established, ``paths_confirmed`` is False and ``paths`` is empty rather than a guess: a
wrong path would back up nothing and report success.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Literal

from kiro_crew.snapshot_components import (
    _DERIVED_INDEXES,
    COMPONENTS,
    NEVER_SNAPSHOT_FILES,
    _is_host_local,
)

Kind = Literal["sqlite", "jsonl", "json", "dir"]


@dataclass(frozen=True)
class BackupComponent:
    """One backed-up unit."""

    name: str
    paths: tuple[str, ...]
    kind: Kind
    #: Needs a per-component yes at restore (prompt, checkbox or ``--accept``).
    fenced: bool = False
    #: Only ships when the person asks for it.
    opt_in: bool = False
    #: Paths inside this component that are rebuilt on the target and never ship.
    never_ship: tuple[str, ...] = ()
    #: False while the component's data-home location is unestablished (``paths`` is empty).
    paths_confirmed: bool = True
    #: Reduces the component's staged items to the identity hash restore compares. Bound
    #: by the backup run (a later phase); the table only names the component.
    identity_fn: Callable[..., str] | None = field(default=None, compare=False)


#: Paths no backup carries, in either direction: the run's own staging (it may hold
#: unscrubbed copies), the run state files, and keys regenerated on the target.
NEVER_SHIP_PATHS: tuple[str, ...] = (
    "backup-staging",
    "restore-staging",
    "backup-state.json",
    "restore-journal.json",
    "restore-pending.json",
    "restore-held",
)


def is_never_shipped(rel: str) -> bool:
    """Is the data-home-relative *rel* one no backup carries?"""
    parts = PurePosixPath(rel).parts
    if not parts:
        return False
    if parts[0] in NEVER_SHIP_PATHS and len(parts) >= 1:
        return True
    if parts[-1] in NEVER_SNAPSHOT_FILES:
        return True
    return _is_host_local(parts)


def _config_paths() -> tuple[str, ...]:
    spec = COMPONENTS["config"]
    return tuple(f for f in spec.files if f not in spec.host_local)


def _build() -> dict[str, BackupComponent]:
    memory = COMPONENTS["memory"]
    table = [
        BackupComponent(
            "memory",
            tuple(f for f in memory.files if f not in _DERIVED_INDEXES) + memory.trees,
            "sqlite",
            never_ship=tuple(sorted(_DERIVED_INDEXES)),
        ),
        # Live transcripts and their archive segments are one tree: a rotation moves rows
        # between the two, so a backup must read them together.
        BackupComponent("sessions", ("sessions",), "jsonl"),
        # The harness's own session layer lives outside the data home; the run resolves it.
        BackupComponent("layer-b", (), "jsonl", opt_in=True, paths_confirmed=False),
        BackupComponent("config", _config_paths(), "json", fenced=True),
        BackupComponent("cron-scripts", (), "dir", paths_confirmed=False),
        BackupComponent("member-records", ("member-records",), "dir", fenced=True),
        BackupComponent("crew-teams", COMPONENTS["crew-teams"].trees, "dir", fenced=True),
        BackupComponent("members", COMPONENTS["members"].trees, "dir", fenced=True),
        BackupComponent("workflows", (), "dir", paths_confirmed=False),
        BackupComponent("artifact-folders", ("artifact_folders.json",), "json"),
        BackupComponent("agent-templates", (), "dir", paths_confirmed=False),
        BackupComponent("skills", COMPONENTS["skills"].files + COMPONENTS["skills"].trees, "dir"),
        # Per-app data trees are listed at run time (`snapshot_components.app_data_trees`).
        BackupComponent("apps", (), "dir", paths_confirmed=False),
    ]
    return {c.name: replace(c) for c in table}


def backup_components() -> dict[str, BackupComponent]:
    """The component table, as a fresh dict: a caller cannot change the next caller's view."""
    return _build()
