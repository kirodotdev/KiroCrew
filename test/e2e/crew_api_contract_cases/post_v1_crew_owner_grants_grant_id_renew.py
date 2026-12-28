"""``POST /v1/crew/owner/grants/{grant_id}/renew``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _shown_once(body: Any) -> None:
    assert body["grant"]["kind"] == "owner_remote", body
    assert body["client_id"].startswith("ent_") and body["client_secret"].startswith("ecs_")


CASES = [
    Case(
        "the owner renews their remote credential",
        OWNER,
        200,
        path=lambda gateway: {"grant_id": gateway.remote_grant()},
        json={"expires_in_days": 60},
        check=_shown_once,
    ),
    Case(
        "a grant of another kind is refused",
        OWNER,
        400,
        "invalid_request",
        path=lambda gateway: {"grant_id": gateway.revocable_grant()},
        json={},
    ),
    Case("a grant nobody has is not found", OWNER, 404, "not_found", json={}),
    Case("an app is refused on an Owner route", APP, 403, "owner_only", json={}),
]
