"""``GET /v1/crew/chats``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

from kiro_crew.dashboard.crew_api_chat_rows import FIELDS


def _is_a_list_of_chats(body: Any) -> None:
    assert body["object"] == "list", body
    assert all(row["object"] == "chat" for row in body["data"]), body
    # Every row carries exactly the allowlist: nothing the dashboard's row has leaks.
    assert all(set(row) == set(FIELDS) for row in body["data"]), body
    assert [entry["state"] for entry in body["instances"]] == ["ok"], body


def _is_a_page_of_one(body: Any) -> None:
    _is_a_list_of_chats(body)
    assert len(body["data"]) <= 1, body


CASES = [
    Case("the owner lists the chats", OWNER, 200, check=_is_a_list_of_chats),
    Case(
        "the owner reads a page of one", OWNER, 200, query={"limit": "1"}, check=_is_a_page_of_one
    ),
    Case(
        "an after that names no chat is refused",
        OWNER,
        400,
        "invalid_request",
        query={"after": "chat_" + "0" * 32},
    ),
    # The suite's app does not hold chats:list.
    Case("an app that does not hold the scope is refused", APP, 403, "insufficient_scope"),
]
