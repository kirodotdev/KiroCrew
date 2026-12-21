"""``GET /v1/crew/owner/bots/{slug}/goals``: the goal record, the twin of GET /api/members/{slug}/goals."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_goal_record(body: Any) -> None:
    assert isinstance(body["goals"], list) and isinstance(body["key_results"], list), body
    assert isinstance(body["slug"], str) and isinstance(body["member"], str), body


CASES = [
    Case(
        "the owner reads a Bot's goal record",
        OWNER,
        200,
        path=lambda gateway: {"slug": gateway.owner_bot[0]},
        query=lambda gateway: {"member": gateway.owner_bot[1]},
        before=lambda gateway: gateway.bot_goal_record(),
        check=_a_goal_record,
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        path={"slug": "no-such-bot"},
        query={"member": "no-such-bot"},
    ),
]
