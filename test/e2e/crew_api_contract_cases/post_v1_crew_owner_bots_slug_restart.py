"""``POST /v1/crew/owner/bots/{slug}/restart``: Stop, then Reload session, on a Bot's chat."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CASES = [
    Case("a Bot no one has is not found", OWNER, 404, "not_found", path={"slug": "no-such-bot"}),
    Case(
        "an app is refused on an Owner route", APP, 403, "owner_only", path={"slug": "no-such-bot"}
    ),
]
