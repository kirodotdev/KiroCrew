"""``POST /v1/crew/knowledge/search``: the owner searches; an app needs ``knowledge.read``.

The suite's app is a local grant given no entitlement, so it is refused before the
handler runs. The booted gateway's knowledge library is empty, so the owner's search
matches nothing.
"""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _no_results(body: dict) -> None:
    assert body == {"results": []}


CASES = [
    Case(
        "an app without the entitlement is refused",
        APP,
        403,
        "entitlement_required",
        json={"query": "release notes"},
    ),
    Case(
        "the owner's search of an empty library matches nothing",
        OWNER,
        200,
        json={"query": "release notes"},
        check=_no_results,
    ),
    Case(
        "a body with a field the request does not name is refused",
        OWNER,
        400,
        "invalid_request",
        json={"query": "release notes", "q": "x"},
    ),
]
