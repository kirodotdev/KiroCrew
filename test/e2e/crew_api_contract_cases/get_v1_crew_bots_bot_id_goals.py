"""``GET /v1/crew/bots/{bot_id}/goals``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_bots_goals(body: Any) -> None:
    assert isinstance(body["bot"], str) and body["bot"], body
    assert isinstance(body["goals"], list) and isinstance(body["key_results"], list), body


CASES = [
    Case(
        "the owner reads a Bot's goals",
        OWNER,
        200,
        path=lambda gateway: {"bot_id": gateway.bot},
        check=_a_bots_goals,
    ),
    Case("a name no Bot has is not found", OWNER, 404, "not_found", path={"bot_id": "no-such-bot"}),
    # The suite's app does not hold bots:read.
    Case("an app that does not hold bots:read is refused", APP, 403, "insufficient_scope"),
]
