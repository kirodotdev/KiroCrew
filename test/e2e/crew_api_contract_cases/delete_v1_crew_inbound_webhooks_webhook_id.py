"""``DELETE /v1/crew/inbound-webhooks/{webhook_id}``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _deleted(body: Any) -> None:
    assert body["deleted"] is True and body["id"].startswith("wht_"), body


CASES = [
    Case(
        "the owner deletes one",
        OWNER,
        200,
        path=lambda gateway: {"webhook_id": gateway.inbound_webhook()},
        check=_deleted,
    ),
    Case("an unknown id is not found", OWNER, 404, "not_found", path={"webhook_id": "wht_none"}),
    Case("an app credential is refused", APP, 403, "owner_only", path={"webhook_id": "wht_none"}),
]
