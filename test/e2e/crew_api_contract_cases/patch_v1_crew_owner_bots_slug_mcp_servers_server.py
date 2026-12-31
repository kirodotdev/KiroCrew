"""``PATCH /v1/crew/owner/bots/{slug}/mcp-servers/{server}``.

The suite's one Bot shares an agent template, so it has no file of its own to write.
``test_crew_api_owner_bot_mcp_write.py`` drives a Bot that has one.
"""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CASES = [
    Case(
        "a Bot with no agent file of its own cannot be written",
        OWNER,
        409,
        "bot_file_required",
        json={"revision": "x", "command": "t"},
        path=lambda gateway: {"slug": gateway.owner_bot[0], "server": "tickets"},
    ),
    Case(
        "a Bot no one has is not found",
        OWNER,
        404,
        "not_found",
        json={"revision": "x", "command": "t"},
        path={"slug": "no-such-bot", "server": "tickets"},
    ),
    Case(
        "an app is refused on an Owner route",
        APP,
        403,
        "owner_only",
        json={"revision": "x", "command": "t"},
        path={"slug": "no-such-bot", "server": "tickets"},
    ),
]
