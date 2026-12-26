"""``POST /v1/crew/artifacts/{artifact_id}/comments``: a comment on an artifact."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _is_new(body: Any) -> None:
    assert (body["text"], body["status"], body["author"]["kind"]) == ("a note", "open", "user")


CASES = [
    Case(
        "the owner adds a comment",
        OWNER,
        201,
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        json={"text": "a note"},
        check=_is_new,
    ),
    Case(
        "a field the contract does not name is refused",
        OWNER,
        400,
        "invalid_request",
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        json={"text": "x", "status": "resolved"},
    ),
    Case(
        "an id no artifact has is not found",
        OWNER,
        404,
        "not_found",
        path={"artifact_id": "app-ffffffffffffffff"},
        json={"text": "x"},
    ),
    # The suite's app does not hold artifacts:write.
    Case(
        "an app that does not hold artifacts:write is refused",
        APP,
        403,
        "insufficient_scope",
        path={"artifact_id": "app-ffffffffffffffff"},
        json={"text": "x"},
    ),
]
