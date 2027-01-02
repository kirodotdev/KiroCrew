"""``PATCH /v1/crew/artifacts/{artifact_id}``: a change, and a change of content is a new version."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _changed(body: Any) -> None:
    assert (body["name"], body["version"]) == ("Renamed", 2), body
    assert "content" not in body, body


CASES = [
    Case(
        "the owner changes an artifact's name and content",
        OWNER,
        200,
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        json={"name": "Renamed", "content": "# second"},
        check=_changed,
    ),
    Case(
        "a change made from content that changed since is a conflict",
        OWNER,
        409,
        "artifact_conflict",
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        json={"content": "# second", "expected_token": "0" * 64},
    ),
    Case(
        "a change of kind is refused",
        OWNER,
        400,
        "invalid_request",
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        json={"kind": "html"},
    ),
    Case(
        "an id no artifact has is not found",
        OWNER,
        404,
        "not_found",
        path={"artifact_id": "app-ffffffffffffffff"},
        json={"name": "x"},
    ),
    # The suite's app does not hold artifacts:write.
    Case(
        "an app that does not hold artifacts:write is refused",
        APP,
        403,
        "insufficient_scope",
        path={"artifact_id": "app-ffffffffffffffff"},
        json={"name": "x"},
    ),
]
