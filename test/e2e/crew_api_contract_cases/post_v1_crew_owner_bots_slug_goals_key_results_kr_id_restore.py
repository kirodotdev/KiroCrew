"""``POST /v1/crew/owner/bots/{slug}/goals/key-results/{kr_id}/restore``: put back the key result removed last."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_goal_record(body: Any) -> None:
    assert isinstance(body["goals"], list) and isinstance(body["key_results"], list), body
    assert isinstance(body["slug"], str) and isinstance(body["member"], str), body


CASES = [
    Case(
        "the owner puts back the key result removed last",
        OWNER,
        200,
        json=lambda gateway: {"member": gateway.owner_bot[1]},
        path=lambda gateway: {
            "slug": gateway.owner_bot[0],
            "kr_id": gateway.removed_bot_item("key-results"),
        },
        check=_a_goal_record,
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        json={"member": "no-such-bot"},
        path={"slug": "no-such-bot", "kr_id": "k1"},
    ),
]
