"""``GET /v1/crew/inbound-webhooks``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _no_secret(body: Any) -> None:
    assert body["data"] and body["has_more"] is False, body
    assert not any({"token", "signing_secret"} & set(row) for row in body["data"]), body


CASES = [
    Case(
        "the owner lists the inbound webhooks",
        OWNER,
        200,
        before=lambda gateway: gateway.inbound_webhook(),
        check=_no_secret,
    ),
    Case("an app credential is refused", APP, 403, "owner_only"),
]
