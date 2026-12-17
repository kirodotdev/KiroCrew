"""The chat items the server makes of a transcript, held against the fixture the
dashboard's client twin reads too.

``website/src/test/fixtures/crewApiChatItemsTwin.json`` is the one copy: this file
proves ``crew_api_chat_items._items`` turns its ``rows`` into exactly its ``items``
(ids aside); ``crewApiChatItemsTwin.test.ts`` proves the dashboard's twin
(``store/chat/crewApiOverlay``) lines the same rows up with the same items with no
gap. A change to which rows become items fails one side or the other.
"""

from __future__ import annotations

import json
from pathlib import Path

from kiro_crew.dashboard import crew_api_chat_items as items_mod

FIXTURE = json.loads(
    (
        Path(__file__).resolve().parents[1] / "website/src/test/fixtures/crewApiChatItemsTwin.json"
    ).read_text(encoding="utf-8")
)


def test_items_of_the_fixture_rows_are_the_fixture_items() -> None:
    items = items_mod._items(FIXTURE["rows"], b"k" * 32, "history")
    assert all(item.pop("id").startswith(("msg_", "mcp_")) for item in items)
    assert items == FIXTURE["items"]
