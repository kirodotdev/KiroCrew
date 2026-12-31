"""Minimal stub for behavior-red tests: signatures only, all raise NotImplementedError.

The real implementation lands in the next commit.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

DROPPED = "<dropped>"


def memory_identity(rows: Iterable[Mapping[str, Any]]) -> str:
    raise NotImplementedError("stub: real implementation in next commit")


def pin_identity(memory_ids: Iterable[str]) -> str:
    raise NotImplementedError("stub: real implementation in next commit")


def lesson_identity(rows: Iterable[tuple[str, str]]) -> str:
    raise NotImplementedError("stub: real implementation in next commit")


def session_identity(
    headers: Iterable[Mapping[str, Any]],
    home_anchor: str,
) -> str:
    raise NotImplementedError("stub: real implementation in next commit")


def cron_identity(rows: Iterable[Mapping[str, Any]]) -> str:
    raise NotImplementedError("stub: real implementation in next commit")


def skill_identity(rows: Iterable[Mapping[str, Any]]) -> str:
    raise NotImplementedError("stub: real implementation in next commit")


def tree_identity(
    paths: Iterable[str],
    read_bytes: Any,
) -> str:
    raise NotImplementedError("stub: real implementation in next commit")
