"""A mistake-book correction reaches only the groups for the exact name it answers.

The ``mistakes`` fold keys a group as ``"<code> <field>"``, and an ``unknown_field``
refusal records the name the agent asked for, which can hold a space. So a
correction for ``"items"`` must not land on an ``"Open items"`` group, whose key
ends with ``" items"``: the field list the agent reads before every write would then
advise the other field.

Driven through the real write check, refusal and correction entries, the fold and
the field list; no gateway. A slot savepoint written under the fold's earlier version
can still hold such a misplaced answer, so it is folded again rather than resumed.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from crew_log_drain import assert_drained

from kiro_crew import crew_log as lg
from kiro_crew import dashboard_agentic
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import checkpoint as savepoints
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import entry_types, projection
from kiro_crew.crew_log.projection_catalogue import _FOLD_STATE_VERSION_BASE
from kiro_crew.crew_log.schema import Entry
from kiro_crew.dashboard_templates.manifest import parse_manifest

REFUSED = entry_types.DASHBOARD_REFUSED_ENTRY_TYPE
SLOT = "chat-mistakes"
UNIT = "acp-mistakes-one"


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
    """One crewmate's mistake book, written the way the write route writes it."""

    def __init__(self) -> None:
        self.state = projection._mistakes_start()
        self.seq = 0

    def append(self, data: dict[str, Any]) -> None:
        self.seq += 1
        when = 1_759_000_000_000 + self.seq * 1000
        entry = Entry(type=REFUSED, seq=self.seq, time=when, src="gateway", data=data)
        projection._mistakes_step(self.state, entry)

    def read(self) -> dict[str, Any]:
        return projection._mistakes_render(self.state)

    def write(self, field: str, value: Any) -> None:
        """One write: its refusal is recorded, or the correction it earns."""
        try:
            dashboard_agentic.check_write(_instance(), field, value, self.read())
        except dashboard_agentic.WriteRefused as refused:
            self.append(dashboard_agentic.refusal_entry(refused))
            return
        correction = dashboard_agentic.correction_entry(field, self.read())
        if correction is not None:
            self.append(correction)

    def answers(self) -> dict[str, list[str]]:
        return {group["field"]: group["corrected_to"] for group in self.read()["groups"]}


def test_a_correction_for_a_name_does_not_answer_a_longer_name_ending_in_it() -> None:
    book = _Book()
    book.write("Open items", 3)
    book.write("open_items", 3)
    book.write("items", 4)
    book.write("item_count", 4)

    assert book.answers() == {"Open items": ["open_items"], "items": ["item_count"]}
    shown = dashboard_agentic.fields_for_agent(_instance(), book.read())["mistakes"]
    assert {row["field"]: row["use_instead"] for row in shown} == {
        "Open items": "open_items",
        "items": "item_count",
    }


def test_a_correction_still_reaches_every_group_for_the_exact_name() -> None:
    book = _Book()
    book.append({"code": "unknown_field", "field": "Open items", "reason": "r"})
    book.append({"code": "field_not_agentic", "field": "Open items", "reason": "r"})
    book.append(
        {
            "code": entry_types.MISTAKE_CORRECTED_CODE,
            "field": "open_items",
            "corrects": ["Open items"],
        }
    )

    groups = book.read()["groups"]
    assert len(groups) == 2
    assert all(group["corrected_to"] == ["open_items"] for group in groups)


@pytest.fixture
def _slot_log(tmp_path, _floor_monkeypatch):
    """Own data home, crew log on, eager folder silenced, a savepoint after two entries."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    _floor_monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    _floor_monkeypatch.setattr(savepoints, "MIN_ADVANCE_ENTRIES", 2)
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    projection.forget_slot_folds()
    yield
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    projection.forget_slot_folds()


def _slot_answers() -> dict[str, list[str]]:
    """The mistake book as a read with the warm table cleared gets it."""
    projection.forget_slot_folds()
    folded = projection.fold_slot_warm(projection.MISTAKES_FOLD_NAME, (UNIT,), slot=SLOT)
    value = projection.projection_of(folded).value
    return {group["field"]: group["corrected_to"] for group in value["groups"]}


def test_a_savepoint_from_the_earlier_fold_version_is_folded_again(_slot_log) -> None:
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="kirocrew", slot=SLOT)
    corrected = entry_types.MISTAKE_CORRECTED_CODE
    for data in (
        {"code": "unknown_field", "field": "Open items", "reason": "r"},
        {"code": corrected, "field": "open_items", "corrects": ["Open items"]},
        {"code": "unknown_field", "field": "items", "reason": "r"},
        {"code": corrected, "field": "item_count", "corrects": ["items"]},
    ):
        assert crew_log_emit.on_dashboard_refused(UNIT, data)
        assert_drained()
    right = {"Open items": ["open_items"], "items": ["item_count"]}
    assert _slot_answers() == right

    path = savepoints.slot_checkpoint_path(lg.KIND_SESSION, UNIT, projection.MISTAKES_FOLD_NAME)
    payload = json.loads(path.read_text(encoding="utf-8"))
    # The file as the earlier version left it: that version's number and the misplaced answer.
    state = json.loads(payload["state"][savepoints._SLOT_STATE_JSON])
    state["groups"]["unknown_field Open items"]["corrected_to"].append("item_count")
    payload["state"] = {savepoints._SLOT_STATE_JSON: json.dumps(state)}
    payload["state_version"] = _FOLD_STATE_VERSION_BASE
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert _slot_answers() == right
