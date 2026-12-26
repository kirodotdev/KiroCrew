"""``PUT /v1/crew/owner/bots/{slug}``: register a Bot by name, once.

The suite's other cases share the gateway's one Bot, so the case here registers that
Bot again, which writes nothing. ``test_crew_api_owner_bot_register.py`` creates one.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _unchanged(body: Any) -> None:
    assert body["created"] is False, body
    assert isinstance(body["name"], str) and isinstance(body["slug"], str), body


CASES = [
    Case(
        "the owner registers a Bot that is already there and nothing is written",
        OWNER,
        200,
        json={"kiro_agent": "kirocrew"},
        path=lambda gateway: {"slug": gateway.owner_bot[0]},
        check=_unchanged,
    ),
    Case(
        "a field the route does not know is refused",
        OWNER,
        400,
        "invalid_request",
        json={"kiro_agent": "kirocrew", "modle": "auto"},
        path={"slug": "no-such-bot"},
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        json={"kiro_agent": "kirocrew"},
        path={"slug": "no-such-bot"},
    ),
]
