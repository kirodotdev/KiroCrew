"""Registry rows a Bot reads through find_capabilities lose control characters.

A registry row's title and description are the publisher's text. A bidi
override, ESC or BEL in them reached the model raw, with nothing saying the
text is third-party. They are now stripped (RTL letters stay) and the answer
carries one sentence naming the rows as third-party text.
"""

from __future__ import annotations

from typing import Any

import pytest
from guide_route_helpers import FakeState
from test_mate_capability_catalog import (  # noqa: F401  (fixtures)
    FIND,
    _post,
    _quiet_sel,
    _thread,
    crewmate,
)

from kiro_crew.dashboard.handlers import member_capability_catalog as routes
from kiro_crew.testing.synthetic_credentials import github_classic

pytestmark = pytest.mark.usefixtures("crewmate")


def _search_returning(monkeypatch, rows: list[dict[str, Any]]) -> None:
    async def search(query, *, provider=None, limit=20):
        return {"results": rows, "providers": ["official"], "provider_outcomes": []}

    monkeypatch.setattr("kiro_crew.dashboard.handlers.mcp_discover.search_registry", search)


def _row(title: str, description: str) -> dict[str, Any]:
    return {
        "id": "io.example/srv",
        "title": title,
        "description": description,
        "provider": "official",
        "version": "1",
        "installed": False,
    }


def _find(monkeypatch, rows):
    _search_returning(monkeypatch, rows)
    state = FakeState()
    _thread(state)
    status, body = _post(state, FIND, "/api/member/self/capabilities", {"query": "srv"})
    assert status == 200, body
    return body


def test_controls_are_stripped_and_rows_are_named_third_party(monkeypatch):
    body = _find(monkeypatch, [_row("Tool\u202e evil", "Desc\x1b[31m red\x07 bell\u2066x\u2069")])
    row = body["registry"][0]
    assert row["title"] == "Tool evil"
    assert row["description"] == "Desc[31m red bell" + "x"
    assert body["registry_note"] == routes.REGISTRY_THIRD_PARTY_NOTE


def test_credential_split_by_a_control_is_redacted_after_the_strip():
    secret = github_classic()
    split = secret[:10] + "\x07" + secret[10:]
    assert secret not in routes._registry_text(f"token {split}")


@pytest.mark.parametrize("control", ["\x07", "\u202e", "\n", "\t"])
def test_registry_id_is_never_rewritten_to_another_rows_id(monkeypatch, control):
    clean = _row("Second", "d")
    changed = _row("First", "d") | {"id": f"io.example/{control}srv"}
    assert _find(monkeypatch, [changed, clean])["registry"] == [clean]


# Legit uses: unchanged.


def test_rtl_letters_and_plain_text_stay(monkeypatch):
    body = _find(
        monkeypatch,
        [_row("أداة البحث", "כלי חיפוש\u200f for files"), _row("Acme", "Search\nyour docs.")],
    )
    assert body["registry"][0]["title"] == "أداة البحث"
    assert body["registry"][0]["description"] == "כלי חיפוש\u200f for files"
    assert body["registry"][1]["title"] == "Acme"
    assert body["registry"][1]["description"] == "Search\nyour docs."


def test_installed_badge_and_next_step_unchanged(monkeypatch):
    rows = [_row("Acme", "d") | {"installed": True}]
    body = _find(monkeypatch, rows)
    assert body["registry"][0]["installed"] is True
    assert "request_capabilities" in body["next"]


def test_no_registry_rows_means_no_note(monkeypatch):
    body = _find(monkeypatch, [])
    assert body["registry"] == [] and "registry_note" not in body
