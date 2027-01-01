"""Resolve a recommendation's evidence pointers against the records one Bot owns.

Each pointer is ``{kind, id}``. It resolves only inside the calling Bot's own
records, read here by the gateway: its goal record (:mod:`kiro_crew.member_goals`)
and the work ledger of its own thread. Another Bot's id, or an id that is gone,
resolves to ``None``, and the candidate is dropped (check C1). Nothing is fetched
from outside, and no copied text leaves a record: a pointer resolves to its kind,
id, when it last changed and whether it still holds now (check C4).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kiro_crew.member_recommendations import Resolver

logger = logging.getLogger(__name__)


def _iso_epoch(value: Any) -> float:
    if not isinstance(value, str) or not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


_NUMBER_PREFIX = re.compile(r"^\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?")


def _leading_number(text: str) -> float | None:
    """The number *text* starts with, as JavaScript's ``parseFloat`` reads it ("95%" -> 95)."""
    found = _NUMBER_PREFIX.match(text)
    return float(found.group(0)) if found else None


def _behind(kr: Mapping[str, Any]) -> bool:
    """Whether a key result's latest reading is not yet its target.

    The Goals view's reading (``keyResultProgress``): two leading numbers with a
    non-zero target are met once their ratio reaches 1 (a negative target too), anything else is met when the
    reading is the target word (case and spacing aside), and no reading is behind.
    """
    current = str(kr.get("current") or "").strip().lower()
    target = str(kr.get("target") or "").strip().lower()
    if not current:
        return True
    cur, tgt = _leading_number(current), _leading_number(target)
    if cur is not None and tgt is not None and tgt != 0:
        return cur / tgt < 1
    return current != target


def for_bot(slug: str, member: str, slot_key: str) -> Resolver:
    """The resolver for *member*'s own records. Reads once per kind, lazily. Blocking IO."""
    from kiro_crew import member_goals

    cache: dict[str, Any] = {}

    def goals() -> dict[str, Any]:
        if "goals" not in cache:
            cache["goals"] = member_goals.read_goals(slug, member)
        return cache["goals"]

    def ledger_key() -> str | None:
        if "ledger" not in cache:
            from kiro_crew import session_ledger

            try:
                cache["ledger"] = session_ledger.ledger_key(slot_key) if slot_key else None
            except Exception:
                cache["ledger"] = None
        return cache["ledger"]

    def resolve(pointer: Mapping[str, str]) -> dict[str, Any] | None:
        kind, pid = pointer.get("kind"), pointer.get("id")
        try:
            if kind == "goal":
                g = next((g for g in goals().get("goals") or [] if g.get("id") == pid), None)
                if g is None:
                    return None
                at = max(float(g.get("created_at") or 0), float(g.get("updated_at") or 0))
                return {"kind": kind, "id": pid, "updated_at": at, "holds": True}
            if kind == "key_result":
                kr = next((k for k in goals().get("key_results") or [] if k.get("id") == pid), None)
                if kr is None:
                    return None
                at = float(kr.get("updated_at") or 0)
                return {"kind": kind, "id": pid, "updated_at": at, "holds": _behind(kr)}
            if kind == "work_item":
                key = ledger_key()
                if not key or not isinstance(pid, str):
                    return None
                from kiro_crew import work_ledger

                item = work_ledger.read_work_item(key, pid)
                if item is None:
                    return None
                # A conductor's decision or a remote report's receipt is news too.
                at = max(
                    _iso_epoch(item.last_report_at),
                    _iso_epoch(item.received_at),
                    _iso_epoch(item.decided_at),
                    _iso_epoch(item.created_at),
                )
                return {"kind": kind, "id": pid, "updated_at": at, "holds": not item.is_terminal}
        except member_goals.GoalsUnreadable:
            return None
        except Exception:
            logger.debug("evidence %r of %r could not be read", pointer, slug, exc_info=True)
            return None
        return None

    return resolve
