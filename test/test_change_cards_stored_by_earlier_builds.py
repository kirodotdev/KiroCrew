"""A waiting card an earlier build stored survives this build's reload.

The fixtures are the records ``CardStore.propose`` wrote for one waiting card of each
kind on two earlier builds: ``main`` before the app, skill and plugin cards (a trust
card, and the kinds this change gives an Undo), and the head of this change before an
app card left out a permission its manifest asks nothing of (``"network": false``).
A reload rebuilds every record (``rebuild_record``) and drops one whose shown rows or
press differ, so each one must come back: as it was, or showing this build's rows
with the same press.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard import change_card_channel
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard.change_card_channel import CardLinks
from kiro_crew.messaging.cards import Platform, gateway_link

FIXTURES = Path(__file__).parent / "fixtures" / "change_cards_stored"


def _records(name: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _rows_now(rec: dict[str, Any]) -> list[dict[str, Any]]:
    p = catalog.validate_params(rec["kind"], rec["params"])
    return catalog.build_preview(rec["kind"], p, rec["before"], {})["changes"]


def _labels(rows: list[dict[str, Any]]) -> list[str]:
    return [r["label"] for r in rows]


MAIN = _records("stored_by_main.json")
EARLIER_HEAD = _records("stored_by_earlier_head.json")
#: The earlier head's install card for an app whose manifest names families that ask
#: for nothing: ``network`` false, an empty ``memory`` and ``cron``, and an empty
#: ``mcpTools``, which asks for every tool.
UNASKED = next(r for r in EARLIER_HEAD if "network" in _labels(r["changes"]))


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


def test_an_install_card_stored_with_a_permission_asked_for_nothing_lists_it_no_more():
    loaded = cards.rebuild_record(copy.deepcopy(UNASKED))

    assert loaded is not None
    labels = _labels(loaded["changes"])
    assert {"network", "memory", "cron"}.isdisjoint(labels)
    # An empty mcpTools is every tool, so it stays.
    assert {"api", "events", "unattended", "mcpTools"} <= set(labels)


def test_a_stored_install_card_with_any_other_changed_row_is_still_dropped():
    added = copy.deepcopy(UNASKED)
    added["changes"].append({"field": "app_grant_install", "label": "spawn", "after": "yes"})
    changed = copy.deepcopy(UNASKED)
    api = next(c for c in changed["changes"] if c["label"] == "api")
    api["after"] = "/api/everything"

    assert cards.rebuild_record(added) is None
    assert cards.rebuild_record(changed) is None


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


#: What the app of :func:`_launch_card` asks ``chatLaunch`` for.
LAUNCH = {"agents": ["notes-writer"], "folder": "Notes", "keyPrefix": "notes-"}


def _launch_card(text: str) -> dict[str, Any]:
    """The earlier head's install card for an app that also asks for :data:`LAUNCH`,
    with that row's text *text*: a build that wrote an object grant as Python's
    ``str`` stored ``str(LAUNCH)``."""
    rec = copy.deepcopy(
        next(
            r
            for r in EARLIER_HEAD
            if r["kind"] == "app.install" and "network" not in _labels(r["changes"])
        )
    )
    rec["before"]["row"]["grants"]["chatLaunch"] = LAUNCH
    install = next(s for s in rec["plan"]["apply"] if s["path"] == "/api/apps/registry/install")
    install["body"]["shownGrants"]["permissions"]["chatLaunch"] = LAUNCH
    at = _labels(rec["changes"]).index("events")
    rec["changes"].insert(at, {"after": text, "field": "app_grant_install", "label": "chatLaunch"})
    return rec


def test_an_install_card_stored_with_a_chat_launch_in_python_text_shows_it_as_json():
    stored = _launch_card(str(LAUNCH))

    loaded = cards.rebuild_record(copy.deepcopy(stored))

    assert loaded is not None, "an upgrade must not drop a card still awaiting its press"
    assert loaded["status"] == "pending"
    row = next(c for c in loaded["changes"] if c["label"] == "chatLaunch")
    assert json.loads(row["after"]) == LAUNCH
    assert loaded["changes"] == _rows_now(stored)
    assert loaded["plan"]["apply"] == stored["plan"]["apply"]


def test_an_install_card_stored_with_another_chat_launch_is_still_dropped():
    other = _launch_card(str({**LAUNCH, "folder": "Elsewhere"}))

    assert cards.rebuild_record(other) is None


@pytest.mark.parametrize("platform", [Platform.SLACK, Platform.DISCORD], ids=lambda p: p.value)
def test_an_install_card_stored_with_a_chat_launch_in_python_text_is_drawn_on_a_channel(
    platform,
):
    loaded = cards.rebuild_record(_launch_card(str(LAUNCH)))
    assert loaded is not None
    card = cards.CardStore(None).public(loaded)
    chat = gateway_link("http://127.0.0.1:7777/chat?slot=s1", "Open in dashboard")

    drawn = change_card_channel.drawn(card, CardLinks(chat=chat), platform)

    assert drawn is not None
    assert drawn.ops == {"decline"}
