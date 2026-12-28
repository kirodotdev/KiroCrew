"""``POST /v1/crew/notifications``: the owner sends; an app needs ``notifications.send``.

The suite's app is a local grant given no entitlement, so it is refused before the
handler runs.
"""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_note(body: dict) -> None:
    assert body["object"] == "notification" and body["id"].startswith("ntf_")


CASES = [
    Case(
        "an app without the entitlement is refused",
        APP,
        403,
        "entitlement_required",
        json={"title": "Build done"},
    ),
    Case(
        "the owner's note is accepted",
        OWNER,
        201,
        json={"title": "Build done"},
        check=_a_note,
    ),
    Case(
        "a body with a field the request does not name is refused",
        OWNER,
        400,
        "invalid_request",
        json={"title": "Build done", "source": "system"},
    ),
]
