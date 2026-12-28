"""``POST /v1/crew/schedules/{schedule_id}/run``: run one schedule once, now."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _started(body: Any) -> None:
    assert body["schedule"].startswith("sch_") and body["response"].startswith("resp_"), body


CASES = [
    Case(
        "the owner runs a schedule once",
        OWNER,
        202,
        path=lambda gateway: {"schedule_id": gateway.schedule()},
        check=_started,
    ),
    Case(
        "an id no schedule has is not found",
        OWNER,
        404,
        "not_found",
        path={"schedule_id": "sch_ffffffff"},
    ),
    Case(
        "an app without the entitlement is refused",
        APP,
        403,
        "entitlement_required",
        path={"schedule_id": "sch_ffffffff"},
    ),
]
