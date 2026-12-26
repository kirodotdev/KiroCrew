"""``DELETE /v1/crew/owner/bots/{slug}/goals/key-results/{kr_id}``: remove one key result."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_goal_record(body: Any) -> None:
    assert isinstance(body["goals"], list) and isinstance(body["key_results"], list), body
    assert isinstance(body["slug"], str) and isinstance(body["member"], str), body


def _kr(gateway: Any) -> dict[str, str]:
    return {
        "slug": gateway.owner_bot[0],
        "kr_id": gateway.bot_goal_record()["key_results"][0]["id"],
    }


CASES = [
    Case(
        "the owner removes a key result",
        OWNER,
        200,
        path=_kr,
        query=lambda gateway: {"member": gateway.owner_bot[1]},
        check=_a_goal_record,
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        path={"slug": "no-such-bot", "kr_id": "k1"},
        query={"member": "no-such-bot"},
    ),
]
