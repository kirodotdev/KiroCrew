"""``POST /v1/crew/github/commands/{command_id}``: only an installed App's credential runs one.

The suite's app is a local grant, which can hold neither ``github:run`` nor ``github.run``,
and the owner has no App to run a command for. Neither starts ``gh``.
"""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

_PATH = {"command_id": "GET user"}
_BODY = {"args": ["api", "user"]}

CASES = [
    Case(
        "a local grant is refused the installed-only entitlement",
        APP,
        403,
        "entitlement_required",
        path=_PATH,
        json=_BODY,
    ),
    Case(
        "the owner has no App to run a command for", OWNER, 404, "not_found", path=_PATH, json=_BODY
    ),
]
