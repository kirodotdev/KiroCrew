"""An app, skill or plugin card in Slack and Discord: its own rows stay in the dashboard.

The dashboard words these cards in its own bodies: a state as a word, each
permission under the heading that says whether the install approves it, with what
it lets the app do, a file as added or running code. A channel draws only the rows
that read the same as plain text, says that the dashboard shows the rest, and offers
no Apply and no Undo, so nobody presses on rows they did not read. One waiting card
of each kind is drawn for both platforms through the real renderer.
"""

from __future__ import annotations

import copy
import html
import json
import re
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.dashboard import change_card_channel, change_card_channel_press
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard.change_card_channel import CardLinks
from kiro_crew.dashboard.change_card_channel_rows import DASHBOARD_WORDED_KINDS
from kiro_crew.messaging.cards import Platform, gateway_link

CHAT = gateway_link("http://127.0.0.1:7777/chat?slot=s1", "Open in dashboard")
PLATFORMS = [Platform.SLACK, Platform.DISCORD]
FIXTURE = Path(__file__).parent / "fixtures" / "change_cards_stored" / "stored_by_earlier_head.json"
#: Codes and field names the dashboard words, which a channel must never show.
CODES = ("not_installed", "added_runs_code", "app_grant", "app_state", "skill_state", "False")


def _cards() -> list[dict[str, Any]]:
    out = []
    for rec in json.loads(FIXTURE.read_text(encoding="utf-8")):
        loaded = cards.rebuild_record(rec)
        assert loaded is not None
        out.append(cards.CardStore(None).public(loaded))
    return out


CARDS = _cards()
ONE_OF_EACH = list({c["kind"]: c for c in CARDS}.values())


def _shown(drawn: change_card_channel.Drawn, platform: Platform) -> str:
    """The text a person reads, the platform's escapes taken off."""
    if platform is Platform.DISCORD:
        content = re.sub(r"\[([^\]]*)\]\(http[^)]*\)", r"\1", drawn.rendered.content)
        return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", content)
    texts = []
    for block in drawn.rendered.blocks:
        if block["type"] == "section":
            texts.append(block["text"]["text"])
        elif block["type"] == "context":
            texts.extend(e["text"] for e in block["elements"])
    return html.unescape(re.sub(r"<[^|>]+\|([^>]+)>", r"\1", "\n\n".join(texts)))


def test_the_fixture_holds_one_card_of_every_kind_the_dashboard_words():
    assert {c["kind"] for c in ONE_OF_EACH} == DASHBOARD_WORDED_KINDS


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
@pytest.mark.parametrize("card", ONE_OF_EACH, ids=lambda c: c["kind"])
def test_a_waiting_card_is_answered_in_the_dashboard(card, platform):
    drawn = change_card_channel.drawn(card, CardLinks(chat=CHAT), platform)
    assert drawn is not None
    shown = _shown(drawn, platform)

    assert drawn.ops == {"decline"}
    assert "Answer this card in the dashboard, which shows all of it: Open in dashboard" in shown
    assert "More details: Open in dashboard" in shown
    for code in CODES:
        assert code not in shown
    reason = change_card_channel_press._not_offered(card, "apply", platform.value)
    assert reason == change_card_channel_press.NEEDS_DASHBOARD_TEXT


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_the_rows_that_read_the_same_as_text_are_drawn(platform):
    install = next(c for c in CARDS if c["kind"] == "app.install")
    skill = next(c for c in CARDS if c["kind"] == "skill.install")
    plugin = next(c for c in CARDS if c["kind"] == "plugin.import")

    def shown(card: dict[str, Any]) -> str:
        drawn = change_card_channel.drawn(card, CardLinks(chat=CHAT), platform)
        assert drawn is not None
        return _shown(drawn, platform)

    assert "Version: 1.2.0" in shown(install)
    assert "Code from: https://example.invalid/notes-pad.git" in shown(install)
    assert "Description: A fake skill" in shown(skill)
    assert "App: demo-plugin" in shown(plugin)
    # A permission, a tool and a file are the dashboard's to word.
    assert "/api/notes" not in shown(install)
    assert "notes_pad_note" not in shown(install)
    assert "scripts/run.sh" not in shown(skill)


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_an_applied_card_offers_no_undo_there(platform):
    card = copy.deepcopy(next(c for c in CARDS if c["kind"] == "app.install"))
    card["status"] = "applied"
    card["plan"]["undo"] = [{"method": "DELETE", "path": "/api/apps/notes-pad"}]

    drawn = change_card_channel.drawn(card, CardLinks(chat=CHAT), platform)

    assert drawn is not None and drawn.ops == frozenset()
    assert "More details: Open in dashboard" in _shown(drawn, platform)
