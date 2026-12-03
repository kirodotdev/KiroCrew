"""``PATCH /v1/crew/artifacts/{artifact_id}``: a change of an artifact; content makes a version."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _is_version_two(body: Any) -> None:
    assert (body["name"], body["version"], body["kind"]) == (
        "Renamed",
        2,
        "markdown",
    ), body
    assert "content" not in body, body


CASES = [
    Case(
        "the owner changes the content and the name of an artifact",
        OWNER,
        200,
        json={"name": "Renamed", "content": "# changed"},
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        check=_is_version_two,
    ),
    Case(
        "a kind is not a field of a change",
        OWNER,
        400,
        "invalid_request",
        json={"kind": "html"},
        path=lambda gateway: {"artifact_id": gateway.artifact()},
    ),
    Case(
        "an empty change is refused",
        OWNER,
        400,
        "invalid_request",
        json={},
        path=lambda gateway: {"artifact_id": gateway.artifact()},
    ),
    Case(
        "an id no artifact has is not found",
        OWNER,
        404,
        "not_found",
        json={"name": "x"},
        path={"artifact_id": "app-ffffffffffffffff"},
    ),
    # The suite's app does not hold artifacts:write.
    Case(
        "an app that does not hold artifacts:write is refused",
        APP,
        403,
        "insufficient_scope",
        json={"name": "x"},
        path={"artifact_id": "app-ffffffffffffffff"},
    ),
]
