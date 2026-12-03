"""``DELETE /v1/crew/artifacts/{artifact_id}``: an artifact removed with its versions."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _says_it_is_deleted(body: Any) -> None:
    assert (body["object"], body["deleted"]) == ("artifact.deleted", True), body


CASES = [
    Case(
        "the owner deletes an artifact",
        OWNER,
        200,
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        check=_says_it_is_deleted,
    ),
    Case(
        "an id no artifact has is not found",
        OWNER,
        404,
        "not_found",
        path={"artifact_id": "app-ffffffffffffffff"},
    ),
    # The suite's app does not hold artifacts:write.
    Case(
        "an app that does not hold artifacts:write is refused",
        APP,
        403,
        "insufficient_scope",
        path={"artifact_id": "app-ffffffffffffffff"},
    ),
]
