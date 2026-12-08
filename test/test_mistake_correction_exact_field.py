"""A correction in the mistake book lands only on the groups for the field it names.

The ``mistakes`` fold (``crew_log/projection_dashboard.py``) groups refusals by
``(code, field)`` under the flattened key ``"<code> <field>"``. A refused
``unknown_field`` name is whatever the agent asked for, so it can hold a space -- an
agent that tries a page label such as ``"Open items"`` is refused under exactly that
name. A correction for the shorter name ``"items"`` must not land on the
``"Open items"`` group: a suffix match on the key would put it there, and the field
list the agent reads before every write (``fields_for_agent(...)["mistakes"]``)
would then tell it to use the other field instead.

Driven through the real refusal, correction, fold and field-list code; no gateway.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import dashboard_agentic
from kiro_crew.crew_log import entry_types, projection
from kiro_crew.crew_log.schema import Entry
from kiro_crew.dashboard_templates.manifest import parse_manifest

REFUSED = entry_types.DASHBOARD_REFUSED_ENTRY_TYPE


def _instance() -> dashboard_agentic.Instance:
    model = parse_manifest(
        {
            "id": "demo",
            "version": 2,
            "title": "Demo",
            "description": "A demo dashboard",
            "source": "builtin",
            "fields": {
                "open_items": {"type": "number", "source": {"agentic": True}},
                "item_count": {"type": "number", "source": {"agentic": True}},
            },
        }
    )
    return dashboard_agentic.Instance(manifest=model, instance_version=7)


class _Book:
    """The mistake book as the write route keeps it: fold state, read back rendered."""

    def __init__(self) -> None:
        self.state = projection._mistakes_start()
        self.seq = 0

    def append(self, data: dict[str, Any]) -> None:
        self.seq += 1
        # Seconds apart, so every stamp is distinct.
        when = 1_759_000_000_000 + self.seq * 1000
        projection._mistakes_step(
            self.state, Entry(type=REFUSED, seq=self.seq, time=when, src="gateway", data=data)
        )

    def read(self) -> dict[str, Any]:
        return projection._mistakes_render(self.state)

    def write(self, field: str, value: Any) -> None:
        """One ``dashboard_write``: refusal recorded, or the correction it earns."""
        try:
            dashboard_agentic.check_write(_instance(), field, value, self.read())
        except dashboard_agentic.WriteRefused as refused:
            self.append(dashboard_agentic.refusal_entry(refused))
            return
        correction = dashboard_agentic.correction_entry(field, self.read())
        if correction is not None:
            self.append(correction)


def test_a_correction_for_one_name_does_not_answer_a_longer_name_ending_in_it() -> None:
    book = _Book()
    # The agent reaches for the page's label, is refused, and is answered.
    book.write("Open items", 3)
    book.write("open_items", 3)
    groups = {group["field"]: group for group in book.read()["groups"]}
    assert groups["Open items"]["corrected_to"] == ["open_items"]

    # Later it guesses a different name, is refused, and is answered by another field.
    book.write("items", 4)
    book.write("item_count", 4)
    groups = {group["field"]: group for group in book.read()["groups"]}
    assert groups["items"]["corrected_to"] == ["item_count"]

    # The "Open items" lesson is untouched by a correction about "items".
    assert groups["Open items"]["corrected_to"] == ["open_items"]
    shown = {
        row["field"]: row
        for row in dashboard_agentic.fields_for_agent(_instance(), book.read())["mistakes"]
    }
    assert shown["Open items"]["use_instead"] == "open_items"


def test_the_correction_still_reaches_every_group_for_the_exact_name() -> None:
    """Guard: two codes on one field are both answered, as before."""
    book = _Book()
    book.append({"code": "unknown_field", "field": "open_items", "reason": "r"})
    book.append({"code": "field_not_agentic", "field": "open_items", "reason": "r"})
    book.append(
        {
            "code": entry_types.MISTAKE_CORRECTED_CODE,
            "field": "item_count",
            "corrects": ["open_items"],
        }
    )
    for group in book.read()["groups"]:
        assert group["corrected_to"] == ["item_count"]
