"""``POST /v1/crew/owner/grants/{grant_id}/resume``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _active(body: Any) -> None:
    assert (body["status"], body["pause"]) == ("active", None), body


CASES = [
    Case(
        "the owner resumes a paused grant",
        OWNER,
        200,
        path=lambda gateway: {"grant_id": gateway.paused_grant()},
        check=_active,
    ),
    Case(
        "resuming an active grant answers it as it is",
        OWNER,
        200,
        path=lambda gateway: {"grant_id": gateway.revocable_grant()},
        check=_active,
    ),
    Case("a grant nobody has is not found", OWNER, 404, "not_found"),
    Case("an app is refused on an Owner route", APP, 403, "owner_only"),
]
