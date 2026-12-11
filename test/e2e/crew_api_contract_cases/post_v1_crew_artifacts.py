"""``POST /v1/crew/artifacts``: an artifact saved into the user's library."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _is_new(body: Any) -> None:
    assert (body["name"], body["kind"], body["version"]) == ("Notes", "markdown", 1), body
    assert "content" not in body, body


CASES = [
    Case(
        "the owner saves an artifact",
        OWNER,
        201,
        json={"name": "Notes", "content": "# notes"},
        check=_is_new,
    ),
    Case(
        "a kind outside the contract is refused",
        OWNER,
        400,
        "invalid_request",
        json={"name": "Notes", "content": "{}", "kind": "webapp"},
    ),
    Case(
        "a field the contract does not name is refused",
        OWNER,
        400,
        "invalid_request",
        json={"name": "Notes", "content": "x", "slug": "chosen"},
    ),
    # The suite's app does not hold artifacts:write.
    Case(
        "an app that does not hold artifacts:write is refused",
        APP,
        403,
        "insufficient_scope",
        json={"name": "Notes", "content": "x"},
    ),
]
