"""``GET /v1/crew/bots/{bot_id}/reports``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _is_a_list(body: Any) -> None:
    assert body["object"] == "list" and isinstance(body["data"], list), body
    assert body["has_more"] is False, body


def _the_bot(gateway: Any) -> dict[str, str]:
    return {"bot_id": gateway.bot}


CASES = [
    Case("the owner lists a Bot's reports", OWNER, 200, path=_the_bot, check=_is_a_list),
    Case(
        "the owner lists them with their bodies",
        OWNER,
        200,
        path=_the_bot,
        query={"include": "content"},
        check=_is_a_list,
    ),
    Case(
        "a value include does not take is refused",
        OWNER,
        400,
        "invalid_request",
        path=_the_bot,
        query={"include": "everything"},
    ),
    Case("a name no Bot has is not found", OWNER, 404, "not_found", path={"bot_id": "no-such-bot"}),
    # The suite's app does not hold bots:read.
    Case("an app that does not hold bots:read is refused", APP, 403, "insufficient_scope"),
]
