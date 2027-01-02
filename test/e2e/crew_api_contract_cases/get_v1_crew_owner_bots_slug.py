"""``GET /v1/crew/owner/bots/{slug}``: one Bot's configuration."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_bot_row(body: Any) -> None:
    assert isinstance(body["name"], str) and isinstance(body["slug"], str), body
    assert isinstance(body["approval_mode"], str) and isinstance(body["model"], str), body


CASES = [
    Case(
        "the owner reads a Bot's configuration",
        OWNER,
        200,
        path=lambda gateway: {"slug": gateway.owner_bot[0]},
        check=_a_bot_row,
    ),
    Case("a Bot no one has is not found", OWNER, 404, "not_found", path={"slug": "no-such-bot"}),
    Case(
        "an app is refused on an Owner route", APP, 403, "owner_only", path={"slug": "no-such-bot"}
    ),
]
