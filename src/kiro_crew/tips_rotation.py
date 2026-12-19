"""Card-tip rotation: show a tip at most twice, then move to tips not yet seen.

Used by ``GET /api/tips/next`` for the machines in the ``treatment`` arm. About one
machine in five is in the ``holdout`` arm and keeps the weighted-random pick, so
the effect of the rotation can be measured against it. The arm comes from the
install id alone, never from a random draw, so it survives a reinstall of
``tips_state.json`` and a restart.

Pure functions plus one read of a bundled data file; nothing here raises into the route.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import random
from pathlib import Path

logger = logging.getLogger(__name__)

#: A tip is picked at most this many times per machine while another tip is eligible.
SHOWINGS_CAP = 2

#: Rank score of a tip the bundled order does not list.
UNLISTED_SCORE = 0.5

#: Percent of installs that keep the weighted-random pick.
HOLDOUT_PERCENT = 20

ARM_TREATMENT = "treatment"
ARM_HOLDOUT = "holdout"
#: The rotation is switched off (``dashboard.tips_rotation``), or there is no install id.
ARM_OTHER = "other"

_RANK_FILE = Path(__file__).resolve().parent / "data" / "tips_rank.json"
_ARM_SALT = "kirocrew.tips.arm.v1:"


@functools.lru_cache(maxsize=256)
def arm_for_install(install_id: str) -> str:
    """``holdout`` for a fixed ``HOLDOUT_PERCENT`` of install ids, else ``treatment``."""
    bucket = int(hashlib.sha256((_ARM_SALT + install_id).encode("utf-8")).hexdigest()[:8], 16) % 100
    return ARM_HOLDOUT if bucket < HOLDOUT_PERCENT else ARM_TREATMENT


def tips_arm(rotation_on: bool, install_id: str) -> str:
    """The arm of this install: ``other`` with the rotation off or without an install id."""
    if rotation_on is not True or not install_id:
        return ARM_OTHER
    return arm_for_install(install_id)


def current_arm(rotation_on: bool) -> str:
    """The arm of this install, read from its persisted install id. Never raises.

    The id is only read, never created: an install that has none (no usage
    heartbeat yet) is ``other``, and so keeps the weighted-random pick.
    """
    try:
        from kiro_crew import beacon

        arm = tips_arm(rotation_on, beacon.install_id(create=False))
        if arm == ARM_TREATMENT:
            _load_rank()  # read the bundled order here, off the event loop, before it is used
        return arm
    except Exception:
        logger.debug("tips arm unreadable; treating the install as unassigned", exc_info=True)
        return ARM_OTHER


def in_holdout() -> bool:
    """Whether this install is in the holdout arm. Never raises."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        rotation_on = KiroCrewConfig.load().dashboard.tips_rotation is True
        return current_arm(rotation_on) == ARM_HOLDOUT
    except Exception:
        logger.debug("tips holdout unreadable; treating the install as not in it", exc_info=True)
        return False


@functools.lru_cache(maxsize=1)
def _load_rank() -> dict[str, float]:
    """Score by tip id, 1.0 for the front of the bundled order down to 0; empty when unreadable.

    A tip the file does not list scores ``UNLISTED_SCORE``, the middle.
    """
    try:
        order = json.loads(_RANK_FILE.read_text(encoding="utf-8"))["order"]
        ids = [t for t in order if isinstance(t, str)]
        return {t: 1.0 - i / len(ids) for i, t in enumerate(ids)}
    except (OSError, ValueError, KeyError, TypeError):
        logger.debug("tips rank file unreadable; every tip ranks equal", exc_info=True)
        return {}


def under_cap(tips: list[dict], shown: dict[str, int]) -> list[dict]:  # type: ignore[type-arg]
    """The tips picked fewer than ``SHOWINGS_CAP`` times; all of them when none qualifies.

    A machine that has seen every tip twice falls back to the whole list rather than nothing.
    """
    kept = [t for t in tips if shown.get(str(t.get("id", "")), 0) < SHOWINGS_CAP]
    return kept or tips


def pick_unseen_first(
    tips: list[dict],  # type: ignore[type-arg]
    shown: dict[str, int],
    rng: random.Random,
    curated_ids: set[str] | frozenset[str] = frozenset(),
) -> dict | None:  # type: ignore[type-arg]
    """The tip picked fewest times, then a hand-written one, then the best ranked, then random.

    So a machine meets every tip once before any repeats, hand-written tips ahead of
    others that were picked as often, and the bundled order (hand-written ids only)
    decides among them.
    """
    if not tips:
        return None
    scores = _load_rank()

    def key(t: dict) -> tuple[int, int, float, float]:  # type: ignore[type-arg]
        tid = str(t.get("id", ""))
        return (
            shown.get(tid, 0),
            0 if tid in curated_ids else 1,
            -scores.get(tid, UNLISTED_SCORE),
            rng.random(),
        )

    return min(tips, key=key)
