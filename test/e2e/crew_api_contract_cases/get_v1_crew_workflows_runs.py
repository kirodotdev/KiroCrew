"""``GET /v1/crew/workflows/runs``: the owner lists every run; an app needs ``workflows.run``.

The suite's app is a local grant given no entitlement, so it is refused before the
handler runs.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _lists_the_run(body: Any) -> None:
    assert body["object"] == "list" and body["data"], body
    assert all(row["id"].startswith("wfr_") for row in body["data"]), body


CASES = [
    Case(
        "the owner lists the runs",
        OWNER,
        200,
        before=lambda gateway: gateway.workflow_run(),
        check=_lists_the_run,
    ),
    Case(
        "a cursor that is not an id of the list is refused",
        OWNER,
        400,
        "invalid_request",
        query={"after": "wfr_999999999"},
    ),
    Case("an app without the entitlement is refused", APP, 403, "entitlement_required"),
]
