"""Minimal stub for behavior-red tests: signatures only.

The real implementation lands in the next commit.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

Kind = Literal["sqlite", "jsonl", "json", "dir"]


@dataclass(frozen=True)
class BackupComponent:
    """One backed-up unit."""

    name: str
    paths: tuple[str, ...]
    kind: Kind
    fenced: bool = False
    opt_in: bool = False
    never_ship: tuple[str, ...] = ()
    paths_confirmed: bool = True
    identity_fn: Callable[..., str] | None = field(default=None, compare=False)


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
    raise NotImplementedError("stub: real implementation in next commit")


def backup_components() -> dict[str, BackupComponent]:
    """The full table of backup components."""
    raise NotImplementedError("stub: real implementation in next commit")
