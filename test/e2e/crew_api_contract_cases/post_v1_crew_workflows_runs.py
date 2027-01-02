"""``POST /v1/crew/workflows/runs``: the owner starts a saved workflow; an app needs
``workflows.run`` and the owner's tick on that workflow.

The suite's app is a local grant given no entitlement, so it is refused before the
handler runs.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_run(body: Any) -> None:
    assert body["object"] == "workflow.run" and body["id"].startswith("wfr_"), body


CASES = [
    Case(
        "the owner starts a saved workflow",
        OWNER,
        202,
        json=lambda gateway: {"workflow": gateway.saved_workflow},
        check=_a_run,
    ),
    Case(
        "a workflow nobody saved is not found",
        OWNER,
        404,
        "not_found",
        json={"workflow": "no-such-workflow"},
    ),
    Case(
        "a body with a field the request does not name is refused",
        OWNER,
        400,
        "invalid_request",
        json={"workflow": "nightly", "source": "print(1)"},
    ),
    Case(
        "an app without the entitlement is refused",
        APP,
        403,
        "entitlement_required",
        json={"workflow": "nightly"},
    ),
]
