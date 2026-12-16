"""``GET /v1/crew/owner/artifacts/{artifact_id}/versions``: every version, in one answer."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _one_version(body: Any) -> None:
    assert body["versions"] == [1], body


CASES = [
    Case(
        "the owner reads an artifact's versions",
        OWNER,
        200,
        path=lambda gateway: {"artifact_id": gateway.artifact()},
        check=_one_version,
    ),
    Case(
        "an id no artifact has is not found",
        OWNER,
        404,
        "not_found",
        path={"artifact_id": "no-such-artifact"},
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        path={"artifact_id": "no-such-artifact"},
    ),
]
