"""``GET /v1/crew/owner/chats``."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CASES = [
    Case("the owner reads the dashboard's chat list", OWNER, 200, query={"crew": "all"}),
    Case("an app is refused on an Owner route", APP, 403, "owner_only"),
]
