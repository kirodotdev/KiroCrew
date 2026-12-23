"""Classify stored project rows as transient work state."""

from __future__ import annotations

import json
import re
from typing import Final

_STATE_WORDS: Final = frozenset(
    {
        "pr",
        "prs",
        "issue",
        "issues",
        "ci",
        "checks",
        "branch",
        "round",
        "sha",
        "head",
        "status",
        "pending",
        "awaiting",
        "waiting",
        "blocked",
        "blocker",
        "worktree",
        "scratch",
        "wip",
    }
)
_STATE_PAIRS: Final = frozenset(
    {"pr_number", "pr_status", "next_action", "next_step", "next_steps", "in_progress"}
)
_STATUS_WORDS: Final = frozenset(
    {"status", "pending", "awaiting", "waiting", "blocked", "blocker", "sha", "head", "wip"}
)
_DURABLE_HEADS: Final = frozenset(
    {
        "decision",
        "decisions",
        "contract",
        "contracts",
        "rule",
        "rules",
        "policy",
        "convention",
        "conventions",
        "gate",
        "gates",
        "invariant",
        "invariants",
        "design",
        "pattern",
        "protocol",
        "workflow",
        "approval",
        "guideline",
        "guidelines",
        "principle",
        "principles",
        "approach",
        "strategy",
        "rationale",
    }
)
_OPEN_STATE_VALUE_RE: Final = re.compile(
    r"\b(awaiting|waiting|pending|blocked|wip|in progress|under review|"
    r"next (action|step)|to-?do|remaining|working on|queued)\b|"
    r"^\s*open\s*$|\b(?:is|still) open\b",
    re.IGNORECASE,
)
_PROGRESS_VALUE_RE: Final = re.compile(
    r"\b(running|draft|fail(ed|ing|s)?|pass(ed|ing|es)?|green|red|merged|closed|"
    r"rebas(ed|ing)|fix(ed|ing)|implemented|deployed|complete(d)?|updated)\b",
    re.IGNORECASE,
)
_ASCII_DIGITS: Final = "0123456789"


def is_work_state(key: str, value: object) -> bool:
    """Whether a ``project.*`` row is state another system already holds."""
    if not key.startswith("project."):
        return False
    parts = key[len("project.") :].replace(".", "_").split("_")
    words = [_before_digit(part) for part in parts]
    topic = any(word in _STATE_WORDS for word in words)
    pair = any(
        f"{part}_{_before_digit(parts[i + 1])}" in _STATE_PAIRS for i, part in enumerate(parts[:-1])
    )
    if not topic and not pair:
        return False
    if pair or any(word in _STATUS_WORDS for word in words):
        return True
    text = _value_text(value)
    open_state = bool(_OPEN_STATE_VALUE_RE.search(text))
    if any(word in _DURABLE_HEADS for word in words):
        return open_state
    return open_state or bool(_PROGRESS_VALUE_RE.search(text))


def _value_text(value: object) -> str:
    if isinstance(value, str):
        return value[:2_000]
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)[:2_000]
    except (TypeError, ValueError):
        return str(value)[:2_000]


def _before_digit(part: str) -> str:
    for i, char in enumerate(part):
        if char in _ASCII_DIGITS:
            return part[:i]
    return part
