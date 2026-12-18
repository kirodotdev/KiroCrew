"""``PATCH /v1/crew/owner/grants/{grant_id}``."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _own(gateway: Any) -> dict[str, str]:
    return {"grant_id": gateway.revocable_grant()}


def _is(status: str) -> Callable[[Any], None]:
    def check(body: Any) -> None:
        assert body["status"] == status, body
        assert (body["pause"] is None) == (status != "paused"), body

    return check


CASES = [
    Case(
        "the owner pauses a grant",
        OWNER,
        200,
        json={"status": "paused"},
        path=_own,
        check=_is("paused"),
    ),
    Case(
        "the owner removes a grant's Bots",
        OWNER,
        200,
        json={"bots": {"ids": []}},
        path=_own,
        check=_is("active"),
    ),
    Case(
        "a field that is not served yet changes nothing",
        OWNER,
        422,
        "capability_unavailable",
        json={"status": "paused", "notify_per_hour": 0},
        path=_own,
    ),
    Case("an empty update is refused", OWNER, 400, "invalid_request", json={}, path=_own),
    Case(
        "adding a Bot needs a new consent",
        OWNER,
        403,
        "insufficient_scope",
        json={"bots": {"ids": ["helper"]}},
        path=_own,
    ),
    Case("a grant nobody has is not found", OWNER, 404, "not_found", json={"status": "paused"}),
    Case("an app is refused on an Owner route", APP, 403, "owner_only", json={"status": "paused"}),
]
