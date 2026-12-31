"""The ``dashboard.update_nudge`` record, kept readable for configs that still carry it.

The removed update prompts wrote "Remind me tomorrow" (a snooze for one
version) and "Skip this version" (``skipped_versions``) here. Nothing reads the
record to decide an install: the overnight update brings in every
staged release, and no surface is left that could clear a skip. A config that
holds the record must still validate, and a whole-record writer (a change card
and its Undo) still stores the skip list as sent.
"""

from __future__ import annotations

from typing import Any

# How many skips the record holds (the PATCH spec's ``max_items``). A new skip
# past the cap is refused rather than evicting one that still holds.
# shortcut: no skip is ever dropped, so the cap is reached after this many
# distinct skipped releases; add pruning that knows every update route's
# notion of "offered again" if users hit it.
MAX_SKIPPED_VERSIONS = 100


class SkipListFull(Exception):
    """A new skip would push the record past ``MAX_SKIPPED_VERSIONS``."""


def _skips_of(record: Any) -> list[str]:
    """The skips *record* holds, including a top-level skip from before the list."""
    if not isinstance(record, dict):
        return []
    raw = record.get("skipped_versions")
    skips = [v for v in raw if isinstance(v, str) and v] if isinstance(raw, list) else []
    version = record.get("version")
    if record.get("skipped") is True and isinstance(version, str) and version not in skips:
        skips.append(version)
    return skips


def with_skip_list(record: Any) -> Any:
    """*record* with its ``skipped_versions`` spelled out, as a whole-record
    writer (a change card and its Undo) reads it."""
    if not isinstance(record, dict) or "skipped_versions" in record:
        return record
    return {**record, "skipped_versions": _skips_of(record)}


def merge_update_nudge_record(saved: Any, submitted: dict) -> dict:
    """The record to store when *submitted* replaces *saved*.

    The popup sends only its verdict, with no list: the saved skips are kept in
    their order and a skip moves its version to the newest end, so a verdict
    from a dashboard holding a stale record cannot drop a skip. A new skip past
    ``MAX_SKIPPED_VERSIONS`` raises ``SkipListFull`` instead of evicting a skip
    that still holds. A record that sends the list is a whole record (a change
    card, or its Undo restoring the one it replaced) and is stored as sent.
    """
    if "skipped_versions" in submitted:
        return dict(submitted)
    skips = list(dict.fromkeys(_skips_of(saved)))
    version = submitted.get("version")
    if submitted.get("skipped") is True and isinstance(version, str) and version:
        if version not in skips and len(skips) >= MAX_SKIPPED_VERSIONS:
            raise SkipListFull(
                f"already {MAX_SKIPPED_VERSIONS} skipped versions; install an update first"
            )
        skips = [v for v in skips if v != version] + [version]
    return {**submitted, "skipped_versions": skips}
