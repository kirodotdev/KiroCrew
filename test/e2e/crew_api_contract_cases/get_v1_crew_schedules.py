"""``GET /v1/crew/schedules``: the caller's own schedules."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _listed(body: Any) -> None:
    assert body["object"] == "list" and isinstance(body["data"], list), body


CASES = [
    Case("the owner lists its schedules", OWNER, 200, check=_listed),
    Case("a limit out of range is refused", OWNER, 400, "invalid_request", query={"limit": "0"}),
    # The suite's app is a local grant given no entitlement.
    Case("an app without the entitlement is refused", APP, 403, "entitlement_required"),
]
