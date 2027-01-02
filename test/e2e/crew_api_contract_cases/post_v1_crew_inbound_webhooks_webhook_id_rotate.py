"""``POST /v1/crew/inbound-webhooks/{webhook_id}/rotate``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _rotated(body: Any) -> None:
    assert body["token"] and body["webhook"]["rotated_at"], body


CASES = [
    Case(
        "the owner gives one a new token",
        OWNER,
        200,
        path=lambda gateway: {"webhook_id": gateway.inbound_webhook()},
        json={"overlap_seconds": 60},
        check=_rotated,
    ),
    Case(
        "an overlap past an hour is refused",
        OWNER,
        400,
        "invalid_request",
        path=lambda gateway: {"webhook_id": gateway.inbound_webhook()},
        json={"overlap_seconds": 3601},
    ),
    Case("an unknown id is not found", OWNER, 404, "not_found", path={"webhook_id": "wht_none"}),
    Case("an app credential is refused", APP, 403, "owner_only", path={"webhook_id": "wht_none"}),
]
