"""``GET /v1/crew/approvals``.

An app's read of the approval its own turn waits on is in
``test/test_crew_api_public_approvals_app.py``.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, APP_WITH_BOTS, OWNER, Case

# The approval the first case raised: the list must hold it.
_raised: dict[str, str] = {}


def _raise_one(gateway: Any) -> None:
    _raised["id"] = gateway.pending_approval()


def _holds_the_one_that_waits(body: Any) -> None:
    rows = [row for row in body["data"] if row["id"] == _raised["id"]]
    assert len(rows) == 1, body
    (row,) = rows
    assert row["state"] == "pending" and row["answerable_by_you"] is True, row
    assert row["conversation"].startswith("conv_") and row["response"].startswith("resp_"), row


def _does_not_hold_the_owners(body: Any) -> None:
    assert _raised["id"] not in [row["id"] for row in body["data"]], body


CASES = [
    Case(
        "the owner lists the approval a turn waits on",
        OWNER,
        200,
        before=_raise_one,
        check=_holds_the_one_that_waits,
    ),
    Case(
        "a state the API does not know is refused",
        OWNER,
        400,
        "invalid_request",
        query={"state": "waiting"},
    ),
    Case(
        "the approval the owner's turn waits on is not in an app's list",
        APP,
        200,
        check=_does_not_hold_the_owners,
    ),
    Case(
        "an app without conversations:read is refused",
        APP_WITH_BOTS,
        403,
        "insufficient_scope",
    ),
]
