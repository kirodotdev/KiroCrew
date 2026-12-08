"""``GET /v1/crew/owner/grants``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

#: The grant the paused cases made, so their checks can find its row.
_PAUSED: dict[str, str] = {}


def _lists_a_grant(body: Any) -> None:
    # A row must be there for the schema check to have held one.
    assert body["data"], body


def _pause_one(gateway: Any) -> None:
    _PAUSED["id"] = gateway.paused_grant()


def _holds_the_paused_grant(body: Any) -> None:
    rows = [row for row in body["data"] if row["id"] == _PAUSED["id"]]
    assert [(row["status"], row["pause"]["by"]) for row in rows] == [("paused", "user")], body


def _only_paused(body: Any) -> None:
    _holds_the_paused_grant(body)
    assert {row["status"] for row in body["data"]} == {"paused"}, body


def _only_active(body: Any) -> None:
    assert body["data"] and {row["status"] for row in body["data"]} == {"active"}, body
    assert all(row["pause"] is None for row in body["data"]), body


CASES = [
    Case(
        "the owner lists the grants",
        OWNER,
        200,
        before=lambda gateway: gateway.app_grant(),
        check=_lists_a_grant,
    ),
    Case(
        "without status the list holds a paused grant",
        OWNER,
        200,
        query={"limit": "100"},
        before=_pause_one,
        check=_holds_the_paused_grant,
    ),
    Case(
        "status paused lists the paused grants alone",
        OWNER,
        200,
        query={"status": "paused", "limit": "100"},
        before=_pause_one,
        check=_only_paused,
    ),
    Case(
        "status active lists no paused grant",
        OWNER,
        200,
        query={"status": "active", "limit": "100"},
        before=lambda gateway: gateway.app_grant(),
        check=_only_active,
    ),
    Case("an app is refused on an Owner route", APP, 403, "owner_only"),
]
