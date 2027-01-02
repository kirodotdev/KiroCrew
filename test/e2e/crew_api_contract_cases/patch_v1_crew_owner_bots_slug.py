"""``PATCH /v1/crew/owner/bots/{slug}``: change one Bot's configuration."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _saved(body: Any) -> None:
    assert body["ok"] is True and isinstance(body["name"], str), body


CASES = [
    Case(
        "the owner changes a Bot's description",
        OWNER,
        200,
        json={"description": "Checks the Crew API contract"},
        path=lambda gateway: {"slug": gateway.owner_bot[0]},
        check=_saved,
    ),
    Case(
        "a field the route does not know is refused",
        OWNER,
        400,
        "invalid_request",
        json={"modle": "auto"},
        path=lambda gateway: {"slug": gateway.owner_bot[0]},
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        json={"description": "x"},
        path={"slug": "no-such-bot"},
    ),
]
