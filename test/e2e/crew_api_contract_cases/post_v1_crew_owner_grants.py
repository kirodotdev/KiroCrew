"""``POST /v1/crew/owner/grants``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _shown_once(body: Any) -> None:
    assert body["grant"]["kind"] == "entry", body
    assert body["client_id"].startswith("ent_") and body["client_secret"].startswith("ecs_")


CASES = [
    Case(
        "the owner makes an entry grant",
        OWNER,
        201,
        json={"kind": "entry", "client_name": "Ticket desk", "scopes": ["responses:write"]},
        check=_shown_once,
    ),
    Case(
        "a scope that needs an entitlement is refused",
        OWNER,
        400,
        "invalid_request",
        json={"kind": "entry", "client_name": "Ticket desk", "scopes": ["memory:read"]},
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        json={"kind": "entry", "client_name": "x", "scopes": ["responses:write"]},
    ),
]
