"""``GET /v1/crew/owner/bots/{slug}/health``: whether one Bot's own chat is moving."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _an_idle_bot(body: Any) -> None:
    assert body["status"] == "idle" and body["turn"] is None, body
    assert "workers" not in body, body
    assert body["queued"] == 0 and body["stall_after_seconds"] > 0, body


CASES = [
    Case(
        "the owner reads whether a Bot is stuck",
        OWNER,
        200,
        path=lambda gateway: {"slug": gateway.owner_bot[0]},
        check=_an_idle_bot,
    ),
    Case("a Bot no one has is not found", OWNER, 404, "not_found", path={"slug": "no-such-bot"}),
    Case(
        "an app is refused on an Owner route", APP, 403, "owner_only", path={"slug": "no-such-bot"}
    ),
]
