"""``GET /v1/crew/artifacts``: the artifacts a caller may see, paged."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_page(body: Any) -> None:
    assert body["object"] == "list" and isinstance(body["data"], list), body
    assert all("content" not in row for row in body["data"]), body


CASES = [
    Case("the owner lists artifacts", OWNER, 200, check=_a_page),
    Case(
        "an order the contract does not name is refused",
        OWNER,
        400,
        "invalid_request",
        query={"order": "up"},
    ),
    # The suite's app does not hold artifacts:read.
    Case("an app that does not hold artifacts:read is refused", APP, 403, "insufficient_scope"),
]
