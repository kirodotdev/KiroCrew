"""``PUT /v1/crew/owner/bots/{slug}/goals/key-results``: replace the key results and their readings."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_goal_record(body: Any) -> None:
    assert isinstance(body["goals"], list) and isinstance(body["key_results"], list), body
    assert isinstance(body["slug"], str) and isinstance(body["member"], str), body


def _set(gateway: Any) -> dict[str, Any]:
    record = gateway.bot_goal_record()
    items = [
        {"id": k["id"], "text": k["text"], "target": k["target"], "current": "2"}
        for k in record["key_results"]
    ]
    return {"member": gateway.owner_bot[1], "items": items}


CASES = [
    Case(
        "the owner takes a reading",
        OWNER,
        200,
        json=_set,
        path=lambda gateway: {"slug": gateway.owner_bot[0]},
        check=_a_goal_record,
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        json={"member": "no-such-bot", "items": []},
        path={"slug": "no-such-bot"},
    ),
]
