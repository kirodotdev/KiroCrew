"""What a loader's skill list is made from, as values a later request can ask for again.

``SkillsLoader.list_skills`` answers from three sources in this process: the catalog list
(:func:`~kiro_crew.skill_runtime.catalog._iter_visible`), the fingerprints of the walk that
made it, and the delivery ledger. The files behind the rows are the reader's to note. The
skills page keeps its built answer while these read the same
(:mod:`kiro_crew.dashboard.prepared_view`).

Each function here is read-only and keeps nothing. Asked for a version of a stand-in that is
no :class:`~kiro_crew.skills.SkillsLoader` they answer ``None``: nothing is known about it. The
loader does not use this module, so it is no part of ``skill_runtime``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew.skill_runtime import listing as _listing
from kiro_crew.skills import SkillsLoader


def writes_seen(loader: Any) -> tuple[int, Any] | None:
    """What every writer of a crew skill in this process moves before it answers.

    Each of them drops the catalog through ``_invalidate_iter_cache``: the generation moves
    first, and the list served until the stored rows are gone is dropped last. From memory,
    so it can be asked on the event loop.
    """
    if not isinstance(loader, SkillsLoader):
        return None
    served = loader._iter_cache.get("")
    return loader._catalog_generation, None if served is None else served[1]


def listing_version(loader: Any) -> tuple[Any, Any] | None:
    """The global catalog's rows and the fingerprints of the walk that made them.

    Asking also queues the walk again once the rows are due for it, as a listing does, so
    asking finds files changed by hand as soon as listing would. ``None`` while the first
    walk runs: its partial list says nothing about the next one.
    """
    if not isinstance(loader, SkillsLoader):
        return None
    rows = loader._iter_visible(None)
    if loader.catalog_status(None) != "complete":
        return None
    return rows, loader._catalog_fingerprint_hint(None)


def listed_rows(loader: Any, unread: Callable[[], None]) -> list[dict[str, Any]]:
    """``loader.list_skills()``; *unread* is called for each row it leaves out for a failed read.

    Such a file may be readable a moment later with nothing about it changed, so the version
    above does not move for it.
    """
    with _listing.telling_unread(unread):
        return loader.list_skills()


def deliveries_seen(loader: Any) -> dict[str, tuple[int, float]] | None:
    """Every skill's delivery count and last delivery now; ``None`` without a ledger."""
    if not isinstance(loader, SkillsLoader) or loader._usage is None:
        return None
    return loader._usage.snapshot()


def usage_fields(seen: dict[str, tuple[int, float]], key: str) -> dict[str, int | float | None]:
    """The listing's usage fields for *key*, as the loader fills them in, from *seen*."""
    return _listing.usage_row(*seen.get(key, (0, 0.0)))
