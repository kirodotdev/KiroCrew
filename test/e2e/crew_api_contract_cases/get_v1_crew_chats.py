"""``GET /v1/crew/chats``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _is_a_list_of_chats(body: Any) -> None:
    assert body["object"] == "list", body
    assert all(row["object"] == "chat" for row in body["data"]), body
    assert [entry["state"] for entry in body["instances"]] == ["ok"], body


CASES = [
    Case("the owner lists the chats", OWNER, 200, check=_is_a_list_of_chats),
    # The suite's app does not hold chats:list.
    Case("an app that does not hold the scope is refused", APP, 403, "insufficient_scope"),
]
