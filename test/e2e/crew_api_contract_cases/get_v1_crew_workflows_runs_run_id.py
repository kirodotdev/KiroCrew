"""``GET /v1/crew/workflows/runs/{run_id}``: one run's status and result."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CASES = [
    Case(
        "the owner reads a run",
        OWNER,
        200,
        path=lambda gateway: {"run_id": gateway.workflow_run()},
    ),
    Case(
        "an id no run has is not found",
        OWNER,
        404,
        "not_found",
        path={"run_id": "wfr_999999999"},
    ),
    Case(
        "an app without the entitlement is refused",
        APP,
        403,
        "entitlement_required",
        path={"run_id": "wfr_999999999"},
    ),
]
