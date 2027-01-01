"""A waiting card an earlier build stored survives this build's reload.

The fixtures are the records ``CardStore.propose`` wrote for one waiting card of each
kind on two earlier builds: ``main`` before the app, skill and plugin cards (a trust
card, and the kinds that gained an Undo with them), and an unreleased build of those
cards that named every Undo "undo". A reload rebuilds every record (``rebuild_record``)
and drops one whose shown rows or press differ, so each one must come back: as it
was, or showing this build's rows with the same press.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard import change_cards as cards

FIXTURES = Path(__file__).parent / "fixtures" / "change_cards_stored"


def _records(name: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _rows_now(rec: dict[str, Any]) -> list[dict[str, Any]]:
    p = catalog.validate_params(rec["kind"], rec["params"])
    return catalog.build_preview(rec["kind"], p, rec["before"], {})["changes"]


MAIN = _records("stored_by_main.json")
EARLIER_HEAD = _records("stored_by_earlier_head.json")


@pytest.mark.parametrize("rec", MAIN, ids=lambda r: r["kind"])
def test_a_waiting_card_main_stored_is_kept_as_it_was(rec):
    loaded = cards.rebuild_record(copy.deepcopy(rec))

    assert loaded is not None, "an upgrade must not drop a card still awaiting its press"
    assert loaded["status"] == "pending"
    assert loaded["changes"] == rec["changes"]
    assert loaded["plan"]["apply"] == rec["plan"]["apply"]


@pytest.mark.parametrize("rec", EARLIER_HEAD, ids=lambda r: r["kind"])
def test_a_waiting_card_the_earlier_head_stored_shows_this_builds_rows_with_its_press(rec):
    loaded = cards.rebuild_record(copy.deepcopy(rec))

    assert loaded is not None, "an upgrade must not drop a card still awaiting its press"
    assert loaded["status"] == "pending"
    assert loaded["changes"] == _rows_now(rec)
    assert loaded["plan"]["apply"] == rec["plan"]["apply"]


#: What each kind's Undo is called now; the earlier head stored every one as "undo".
_UNDO_LABEL_NOW = {
    "app.install": "uninstall_app",
    "plugin.import": "uninstall_app",
    "app.uninstall": "reinstall_app",
    "app.enable": "turn_off_app",
    "app.disable": "turn_on_app",
    "skill.install": "remove_skill",
    "app.update": "undo",
    "skill.remove": "undo",
}


@pytest.mark.parametrize("rec", EARLIER_HEAD, ids=lambda r: r["kind"])
def test_a_card_the_earlier_head_stored_takes_this_builds_undo_name(rec):
    assert rec["undo_label"] == "undo"

    loaded = cards.rebuild_record(copy.deepcopy(rec))

    assert loaded is not None, "a renamed Undo must not drop a card"
    assert loaded["undo_label"] == _UNDO_LABEL_NOW[rec["kind"]]
