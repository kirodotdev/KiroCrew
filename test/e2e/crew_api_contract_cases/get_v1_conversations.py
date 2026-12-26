"""``GET /v1/conversations``: the owner's conversations, paged."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, APP_WITH_BOTS, OWNER, Case


def _lists_a_conversation(body: Any) -> None:
    assert body["data"], body
    assert body["first_id"] == body["data"][0]["id"], body


CASES = [
    Case(
        "the owner lists conversations",
        OWNER,
        200,
        before=lambda gateway: gateway.conversation(),
        check=_lists_a_conversation,
    ),
    Case(
        "an app lists the conversations of its own grant",
        APP,
        200,
        before=lambda gateway: gateway.app_conversation(),
        check=_lists_a_conversation,
    ),
    Case(
        "an app whose grant holds no conversations:read lists none",
        APP_WITH_BOTS,
        403,
        "insufficient_scope",
    ),
]
