"""How the Task Runner reads a self-review reply's verdict.

The review prompt asks for ``{"ok": true}`` or ``{"ok": false, "issue": "..."}``,
but a reviewer that explains before it answers can quote JSON from the step's
change first: a config line, a fixture, an API response. ``parse_llm_json``
returns the first object in such a reply, so a quote could decide the step.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew.llm_helpers import _extract_json_of_type, parse_llm_json


def _is_answer(value: Any) -> bool:
    """An object shaped like the answer the review prompt asks for."""
    if not isinstance(value, dict):
        return False
    return isinstance(value.get("ok"), bool) and set(value) <= {"ok", "issue"}


def _is_rejection(value: Any) -> bool:
    """A rejection that names its issue, whatever else it carries.

    A falsy ``ok`` counts, as it does where ``self_review`` reads the verdict.
    """
    return isinstance(value, dict) and "issue" in value and "ok" in value and not value["ok"]


def _first_of(wanted: Callable[[Any], bool]) -> Callable[[Any], bool]:
    """*wanted*, holding only for the first value it holds for (never ambiguous)."""
    seen: list[Any] = []

    def first(value: Any) -> bool:
        if seen or not wanted(value):
            return False
        seen.append(value)
        return True

    return first


def read_review_verdict(text: str) -> dict | None:
    """The verdict in a self-review reply, not a JSON value the reply quotes.

    The first rejection that names its issue wins wherever it stands, so no quote
    before or after it passes a step the reviewer rejected. With none, the first
    object in the answer's own shape decides. A reply with neither reads as
    ``parse_llm_json`` reads it, and so does a pure-JSON reply.
    """
    for wanted in (_is_rejection, _is_answer):
        found = _extract_json_of_type(text, dict, _first_of(wanted))
        if wanted(found):
            return found  # type: ignore[return-value]
    return parse_llm_json(text)
