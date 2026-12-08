"""``GET /v1/crew/artifacts/{artifact_id}/comments``: the comments on an artifact."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_list(body: Any) -> None:
    assert body["object"] == "list" and isinstance(body["data"], list), body


CASES = [
    Case(
        "the owner lists an artifact's comments",
        OWNER,
        200,
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        check=_a_list,
    ),
    Case(
        "a cursor outside the list is refused",
        OWNER,
        400,
        "invalid_request",
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        query={"after": "no-such-comment"},
    ),
    Case(
        "an id no artifact has is not found",
        OWNER,
        404,
        "not_found",
        path={"artifact_id": "app-ffffffffffffffff"},
    ),
    # The suite's app does not hold artifacts:read.
    Case(
        "an app that does not hold artifacts:read is refused",
        APP,
        403,
        "insufficient_scope",
        path={"artifact_id": "app-ffffffffffffffff"},
    ),
]
