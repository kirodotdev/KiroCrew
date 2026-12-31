"""``GET /v1/crew/owner/questions``.

The question that waits is an MCP server's form, raised by a turn of the fake backend.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _lists_one_that_waits(body: Any) -> None:
    # A row must be there for the schema check to have held one.
    assert [row["state"] for row in body["data"]] == ["pending"], body


CASES = [
    Case(
        "the owner lists the question that waits",
        OWNER,
        200,
        before=lambda gateway: gateway.pending_question(),
        check=_lists_one_that_waits,
    ),
    Case(
        "a state the API does not know is refused",
        OWNER,
        400,
        "invalid_request",
        query={"state": "maybe"},
    ),
    Case("an app is refused on an Owner route", APP, 403, "owner_only"),
]
