"""``GET /v1/responses/{response_id}/input_items``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, APP_WITH_BOTS, OWNER, Case


def _is_the_one_item_sent(body: Any) -> None:
    (item,) = body["data"]
    assert item["role"] == "user", body
    assert item["content"] == [{"type": "input_text", "text": "hello"}], body
    assert body["has_more"] is False, body


CASES = [
    Case(
        "the owner reads a turn's input back",
        OWNER,
        200,
        path=lambda gateway: {"response_id": gateway.kept_response()},
        check=_is_the_one_item_sent,
    ),
    Case(
        "a response nobody ran is not found",
        OWNER,
        404,
        "not_found",
        path={"response_id": "resp_" + "0" * 32},
    ),
    Case(
        "an app whose grant holds no conversations:read reads no input",
        APP_WITH_BOTS,
        403,
        "insufficient_scope",
        path=lambda gateway: {"response_id": gateway.bot_app_kept_response()},
    ),
    Case(
        "the owner's turn is not found to an app",
        APP,
        404,
        "not_found",
        path=lambda gateway: {"response_id": gateway.kept_response()},
    ),
]
