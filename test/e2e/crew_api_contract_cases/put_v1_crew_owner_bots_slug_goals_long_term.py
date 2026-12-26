"""``PUT /v1/crew/owner/bots/{slug}/goals/long-term``: add or change one goal."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_goal_record(body: Any) -> None:
    assert isinstance(body["goals"], list) and isinstance(body["key_results"], list), body
    assert isinstance(body["slug"], str) and isinstance(body["member"], str), body


CASES = [
    Case(
        "the owner adds a goal",
        OWNER,
        200,
        json=lambda gateway: {"member": gateway.owner_bot[1], "long_term": "Write the docs"},
        path=lambda gateway: {"slug": gateway.owner_bot[0]},
        check=_a_goal_record,
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        json={"member": "no-such-bot", "long_term": "x"},
        path={"slug": "no-such-bot"},
    ),
]
