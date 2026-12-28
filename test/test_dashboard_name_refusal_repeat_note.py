"""A refusal about a field NAME quotes only the lessons about names.

``check_write`` ends an ``unknown_field`` or ``field_not_agentic`` refusal with the
mistake book's note for that name: "You have made this mistake N times before; 'x'
worked." A VALUE mistake on the same name (a wrong type or shape, answered by a later
write to that same name) is not that lesson. Quoting it tells a Bot whose page has stopped
declaring ``status`` that ``'status' worked`` -- the very name it was just refused for.

Driven through the real write check, refusal and correction entries and the real
mistake fold; no gateway.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew import dashboard_agentic
from kiro_crew.crew_log import entry_types, projection
from kiro_crew.crew_log.schema import Entry
from kiro_crew.dashboard_templates.manifest import parse_manifest

REFUSED = entry_types.DASHBOARD_REFUSED_ENTRY_TYPE


def _page(version: int, fields: dict[str, Any]) -> dashboard_agentic.Instance:
    model = parse_manifest(
        {
            "id": "demo",
            "version": version,
            "title": "Demo",
            "description": "A demo dashboard",
            "source": "builtin",
            "fields": fields,
        }
    )
    return dashboard_agentic.Instance(manifest=model, instance_version=version)


#: The page the Bot first wrote to: ``status`` is one of three words.
FIRST = _page(
    1,
    {
        "status": {
            "type": "string",
            "enum": ["green", "amber", "red"],
            "source": {"agentic": True},
        }
    },
)
#: The page after the Bot renamed the field: ``status`` is gone, ``health`` is new.
RENAMED = _page(2, {"health": {"type": "string", "source": {"agentic": True}}})
#: A page where ``status`` is a fold field, not the Bot's to write.
FOLDED = _page(3, {"status": {"type": "number", "source": {"fold": "work", "path": "count"}}})


class _Book:
    """One Bot's mistake book, written the way the write route writes it."""

    def __init__(self) -> None:
        self.state = projection._mistakes_start()
        self.seq = 0

    def read(self) -> dict[str, Any]:
        return projection._mistakes_render(self.state)

    def _append(self, data: dict[str, Any]) -> None:
        self.seq += 1
        entry = Entry(
            type=REFUSED,
            seq=self.seq,
            time=1_759_000_000_000 + self.seq * 1000,
            src="gw",
            data=data,
        )
        projection._mistakes_step(self.state, entry)

    def write(self, page: dashboard_agentic.Instance | None, field: str, value: Any) -> str:
        """One write; the refusal sentence, or ``""`` when it landed."""
        try:
            dashboard_agentic.check_write(page, field, value, self.read())
        except dashboard_agentic.WriteRefused as refused:
            self._append(dashboard_agentic.refusal_entry(refused))
            return dashboard_agentic.refusal_sentence(refused)
        correction = dashboard_agentic.correction_entry(field, self.read())
        if correction is not None:
            self._append(correction)
        return ""


@pytest.mark.parametrize("later", [RENAMED, FOLDED], ids=["renamed", "folded"])
def test_a_name_refusal_does_not_quote_a_value_lesson(later) -> None:
    book = _Book()
    # A wrong word, then the right one: a VALUE mistake on `status`, answered by `status`.
    assert book.write(FIRST, "status", "yellow")
    assert book.write(FIRST, "status", "amber") == ""
    assert any(g["code"] == "wrong_shape" for g in book.read()["groups"])

    # The page changes and `status` is not the Bot's to write any more.
    refusal = book.write(later, "status", "amber")
    assert refusal, "the write to the dropped name was not refused"
    # The value lesson would end the sentence "You have made this mistake once before;
    # 'status' worked." -- the name it was just refused for.
    assert "'status' worked" not in refusal, refusal


def test_a_name_refusal_does_not_quote_an_answered_page_lesson() -> None:
    book = _Book()
    # No page yet, then the page that declares `status`: a PAGE mistake on `status`,
    # answered by `status`.
    assert book.write(None, "status", "amber")
    assert book.write(FIRST, "status", "amber") == ""
    assert any(g["code"] == "no_instance" for g in book.read()["groups"])

    refusal = book.write(RENAMED, "status", "amber")
    assert refusal, "the write to the dropped name was not refused"
    assert "'status' worked" not in refusal, refusal


@pytest.mark.parametrize("first", [(FIRST, "yellow"), (None, "amber")], ids=["value", "page"])
def test_a_same_field_write_does_not_answer_an_older_name_lesson(first) -> None:
    book = _Book()
    # The NAME group comes first, then a value or page group on the same name.
    assert book.write(RENAMED, "status", "amber")
    page, value = first
    assert book.write(page, "status", value)
    assert book.write(FIRST, "status", "amber") == ""

    groups = {g["code"]: g for g in book.read()["groups"]}
    assert groups["unknown_field"]["corrected_to"] == [], groups
    refusal = book.write(RENAMED, "status", "amber")
    assert "'status' worked" not in refusal, refusal


def test_a_name_correction_does_not_answer_a_value_lesson_on_the_old_name() -> None:
    book = _Book()
    assert book.write(FIRST, "status", "yellow")
    assert book.write(RENAMED, "status", "amber")
    # `health` answers the name lesson on `status`, not the wrong value for `status`.
    assert book.write(RENAMED, "health", "amber") == ""

    groups = {g["code"]: g for g in book.read()["groups"]}
    assert groups["unknown_field"]["corrected_to"] == ["health"], groups
    assert groups["wrong_shape"]["corrected_to"] == [], groups


def test_a_name_refusal_still_quotes_the_name_that_worked() -> None:
    """The guard: the lesson the note exists for still comes back."""
    book = _Book()
    assert book.write(RENAMED, "status", "amber")
    assert book.write(RENAMED, "health", "amber") == ""
    refusal = book.write(RENAMED, "status", "amber")
    assert refusal.endswith("You have made this mistake once before; 'health' worked."), refusal
