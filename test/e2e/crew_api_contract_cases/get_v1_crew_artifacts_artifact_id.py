"""``GET /v1/crew/artifacts/{artifact_id}``: one artifact with its body."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _with_its_body(body: Any) -> None:
    assert body["content"] == "# notes", body


CASES = [
    Case(
        "the owner reads an artifact with its body",
        OWNER,
        200,
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        check=_with_its_body,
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
