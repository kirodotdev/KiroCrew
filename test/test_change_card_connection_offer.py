"""What the agent is told about a ``connection.connect`` card.

The card is how a service gets connected from a chat, so the agent has to learn
two things without guessing: which slugs have a card, and that the card is
proposed in the turn the user asks for the service.
"""

from __future__ import annotations

import copy
from pathlib import Path

import kiro_crew
from kiro_crew import change_card_catalog as catalog
from kiro_crew.change_card_catalog_kinds import KINDS
from kiro_crew.connections.registry import get_visible_providers


def _connect_kind() -> dict:
    return next(k for k in catalog.list_kinds() if k["id"] == "connection.connect")


def test_the_listed_slugs_are_the_providers_that_have_a_card():
    slugs = _connect_kind()["params_schema"]["properties"]["slug"]["enum"]
    assert slugs == sorted(str(p["slug"]) for p in get_visible_providers())
    # A pre-registered provider has a card before its OAuth app is entered: the
    # card itself takes the app.
    assert "gmail" in slugs and "google-docs" in slugs


def test_every_listed_slug_passes_the_kind_s_own_validation():
    for slug in _connect_kind()["params_schema"]["properties"]["slug"]["enum"]:
        assert catalog.validate_params("connection.connect", {"slug": slug}) == {"slug": slug}


def test_listing_the_slugs_leaves_the_registered_schema_alone():
    before = copy.deepcopy(KINDS["connection.connect"].params_schema)
    _connect_kind()["params_schema"]["properties"]["slug"]["enum"].append("not-a-provider")
    assert KINDS["connection.connect"].params_schema == before
    assert "enum" not in before["properties"]["slug"]
    assert "not-a-provider" not in _connect_kind()["params_schema"]["properties"]["slug"]["enum"]


def test_the_kind_says_when_to_propose_it():
    summary = _connect_kind()["summary"]
    assert "in the turn the user asks" in summary
    assert "OAuth app" in summary


def test_the_agent_prompt_names_the_card_for_a_service_with_no_tools():
    prompt = (Path(kiro_crew.__file__).parent / "config" / "prompt.md").read_text(encoding="utf-8")
    line = next(ln for ln in prompt.splitlines() if "`connection.connect`" in ln)
    assert "`propose_change`" in line and "`list_change_kinds`" in line
    assert "never send the user to Settings" in line
