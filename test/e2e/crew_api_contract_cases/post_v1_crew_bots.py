"""``POST /v1/crew/bots``: only an installed App's credential makes a Bot from its own agent.

The suite's app is a local grant, which can hold neither ``bots:create`` nor ``bots.create``,
and the owner has no App whose agent could be the template. Neither makes a Bot.
"""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

_BODY = {"template": "helper", "name": "Helper"}

CASES = [
    Case(
        "a local grant is refused the installed-only entitlement",
        APP,
        403,
        "entitlement_required",
        json=_BODY,
    ),
    Case(
        "the owner has no App to make a Bot from",
        OWNER,
        422,
        "capability_unavailable",
        json=_BODY,
    ),
]
