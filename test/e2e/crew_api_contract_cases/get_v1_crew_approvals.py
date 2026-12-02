"""``GET /v1/crew/approvals``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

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
    Case("an app is refused while the route serves the owner alone", APP, 403, "owner_only"),
]
