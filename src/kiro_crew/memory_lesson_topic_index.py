"""Name the topics of the rules the session-start rule block left out.

The rule block holds what fits its budget, so most stored rules are left out and
reachable only through ``memory_recall``. The block's omission notice says how
many, not what about, so a model has nothing to search for. This stage adds a
short topic index after the rule block: one line per group of left-out rules
(its top words and its rule count), then a line for the rest, under
:data:`INDEX_CHARS_CAP` characters in all. The skills index (a name and one line
each) is the model.

``memory.lesson_topic_index`` picks the mode:

* ``off`` (default) -- nothing is computed; the prompt is today's.
* ``shadow`` -- the prompt is byte-identical to ``off``. The index ``enforce``
  would render is recorded on the injection receipt (topic ids, rule counts,
  chars and a short hashed tag per indexed rule), within the stage caps of
  :mod:`kiro_crew.injection_receipts`.
* ``enforce`` -- the index follows the rule block.

Groups come from data the rows already carry, with no model call and no embedding
of the message: rules are visited in the rule block's own order, and each joins
the group whose leader's stored vector is closest, when that is at cosine
:data:`TOPIC_COSINE` or more, else leads a new one. A rule with no usable vector groups by its stored
``category``. A group of one rule goes to the "more" line. A group's label is
its :data:`LABEL_WORDS` most distinctive words (count in the group times rarity
across all rules), so ``memory_recall`` with those words finds its rules.

Only rules the budget left out are indexed. What the rule block keeps, and its
order, are unchanged under every mode. Render only: no row is written.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from kiro_crew.config.memory_sections import lesson_topic_index_mode_from
from kiro_crew.lesson_value_decode import decode_lesson_value
from kiro_crew.memory_item_identity import unit_vector

_np: Any
try:
    import numpy as _np
except ImportError:  # pragma: no cover - numpy is a declared dependency
    _np = None

logger = logging.getLogger(__name__)

MODE_OFF: Final = "off"
MODE_SHADOW: Final = "shadow"
MODE_ENFORCE: Final = "enforce"

#: Bump when grouping, labels or what the receipt field means changes.
POLICY_VERSION: Final = 1
#: Hard cap on the whole index, header and "more" line included.
INDEX_CHARS_CAP: Final = 1500
#: A rule joins a group whose leader's stored vector is this close.
TOPIC_COSINE: Final = 0.6
#: Words in a topic's label.
LABEL_WORDS: Final = 3
#: Hex characters of a rule's hashed tag on the receipt.
MEMBER_TAG_CHARS: Final = 6

INDEX_HEADER: Final = (
    "[Topics of the rules left out above. To read a topic's rules, call "
    "memory_recall with its words.]"
)
_MORE_LINE: Final = "- {count} more rules in smaller topics"

#: Words that say how a rule applies rather than what it is about.
_RULE_WORDS: Final = frozenset(
    "not never always don don't before after only must also each every any all more "
    "than then just like make sure instead without rather same one new first own "
    "other else even keep run get set via per its it's out off way need needs".split()
)


def configured_mode() -> str:
    """``memory.lesson_topic_index`` from the live config; the default when unreadable."""
    try:
        from kiro_crew.config import load_memo
        from kiro_crew.config.loader import KiroCrewConfig

        raw = load_memo.memoized(
            "memory.lesson_topic_index",
            KiroCrewConfig.load,
            lambda c: getattr(c.memory, "lesson_topic_index", None),
        )
    except Exception:
        logger.debug("Could not read memory.lesson_topic_index; using the default", exc_info=True)
        raw = None
    return lesson_topic_index_mode_from(raw)


def member_tag(key: object) -> str:
    """The short hash the receipt names a rule by; ``""`` for no key."""
    if not isinstance(key, str) or not key:
        return ""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:MEMBER_TAG_CHARS]


@dataclass
class Topic:
    """One group of left-out rules: its member keys and its label words."""

    keys: list[str] = field(default_factory=list)
    label: tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return member_tag(self.keys[0]) if self.keys else ""


def _terms(text: str) -> set[str]:
    from kiro_crew import memory_v2
    from kiro_crew.vector_memory_runtime.text_scoring import _is_selective_keyword

    # shortcut: a label is cut as lesson recall cuts its query, the alphanumeric split, so
    # a Hindi topic is labelled by letter runs; cut both whole once lesson ranking reads
    # whole Indic words.
    return {
        t
        for t in memory_v2.terms(text, marked_words=False)
        if _is_selective_keyword(t) and t not in _RULE_WORDS and not any(c.isdigit() for c in t)
    }


def _category(row: object) -> str:
    try:
        stored = row["value_json"]  # type: ignore[index]
    except (KeyError, TypeError):
        return ""
    value = decode_lesson_value(stored)
    category = value.get("category") if isinstance(value, dict) else None
    return category if isinstance(category, str) else ""


def group(
    omitted: Sequence[tuple[dict, str]],
    every: Sequence[tuple[dict, str]],
    *,
    dim: int,
) -> list[Topic]:
    """The topics of *omitted* ``(row, text)`` rules, largest first.

    *every* is the whole rule tier, whose word counts make a label word rare or
    common. Ties keep the rule block's order, so the same rows give the same index.
    """
    # One row per possible leader, filled as leaders appear: one matrix product
    # per rule rather than one Python call per pair.
    leaders = _np.zeros((len(omitted), dim)) if _np is not None and dim > 0 else None
    vector_groups: list[Topic] = []
    by_category: dict[str, Topic] = {}
    texts: dict[str, str] = {}
    for row, text in omitted:
        key = row.get("key") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key or key in texts:
            continue
        texts[key] = text
        vector = unit_vector(row.get("embedding"), dim) if leaders is not None else None
        if leaders is None or vector is None:
            by_category.setdefault(_category(row), Topic()).keys.append(key)
            continue
        if vector_groups:
            sims = leaders[: len(vector_groups)] @ vector
            best = int(_np.argmax(sims))
            if sims[best] >= TOPIC_COSINE:
                vector_groups[best].keys.append(key)
                continue
        leaders[len(vector_groups)] = vector
        vector_groups.append(Topic(keys=[key]))
    topics = [t for t in vector_groups + list(by_category.values()) if len(t.keys) > 1]
    if not topics:
        return []
    df: dict[str, int] = {}
    for _, text in every:
        for term in _terms(text):
            df[term] = df.get(term, 0) + 1
    total = max(len(every), 1)
    for topic in topics:
        counts: dict[str, int] = {}
        for key in topic.keys:
            for term in _terms(texts[key]):
                counts[term] = counts.get(term, 0) + 1
        scored = sorted(
            counts.items(),
            key=lambda kv: (-kv[1] * math.log(1 + total / df.get(kv[0], 1)), kv[0]),
        )
        topic.label = tuple(term for term, _ in scored[:LABEL_WORDS])
    topics = [t for t in topics if t.label]
    order = {id(t): i for i, t in enumerate(topics)}
    return sorted(topics, key=lambda t: (-len(t.keys), order[id(t)]))


def render(
    topics: Sequence[Topic], omitted: int, cap: int = INDEX_CHARS_CAP
) -> tuple[str, list[Topic]]:
    """The index text and the topics it names, within *cap* characters.

    *cap* is at most :data:`INDEX_CHARS_CAP`. *omitted* is how many rules the
    budget left out; those in no named topic are counted on the "more" line.
    A topic line that does not fit is skipped and a later one may still be shown.
    Room for the "more" line is held back only while rules remain that no shown
    topic names, so the line, when written, always fits. ``""`` when no topic fits.
    """
    cap = min(cap, INDEX_CHARS_CAP)
    used = len(INDEX_HEADER)
    rest = omitted
    lines: list[str] = []
    shown: list[Topic] = []
    for topic in topics:
        line = f"- {', '.join(topic.label)}: {len(topic.keys)} rules"
        left = rest - len(topic.keys)
        reserve = len(_MORE_LINE.format(count=left)) + 1 if left > 0 else 0
        if used + len(line) + 1 + reserve > cap:
            continue
        used += len(line) + 1
        rest = left
        lines.append(line)
        shown.append(topic)
    if not shown:
        return "", []
    if rest > 0:
        lines.append(_MORE_LINE.format(count=rest))
    return INDEX_HEADER + "\n" + "\n".join(lines), shown


def receipt_topics(shown: Sequence[Topic]) -> list[dict[str, Any]]:
    """The receipt's ``topics``: each shown topic's id, rule count and member tags."""
    return [
        {"id": t.id, "count": len(t.keys), "members": [member_tag(k) for k in t.keys]}
        for t in shown
    ]
