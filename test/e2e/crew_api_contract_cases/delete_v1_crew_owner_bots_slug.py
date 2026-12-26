"""``DELETE /v1/crew/owner/bots/{slug}``: remove one Bot.

The suite's other cases use the gateway's one Bot, so no case here removes it.
``test_crew_api_owner_bot_config.py`` removes a Bot through the route.
"""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CASES = [
    Case("a Bot no one has is not found", OWNER, 404, "not_found", path={"slug": "no-such-bot"}),
    Case(
        "an app is refused on an Owner route", APP, 403, "owner_only", path={"slug": "no-such-bot"}
    ),
]
