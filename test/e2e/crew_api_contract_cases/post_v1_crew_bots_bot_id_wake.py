"""``POST /v1/crew/bots/{bot_id}/wake``.

The suite's two apps hold neither ``bots:wake`` nor a Bot it covers, so each is refused
by scope before anything is read. The owner wakes the seeded Bot; the turn runs on the
packaged fake engine.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, APP_WITH_BOTS, OWNER, Case

_REF = {"ref": "msg_8121"}


def _a_wake(body: Any) -> None:
    assert body["object"] == "bot.wake" and body["id"].startswith("wake_"), body
    assert (body["ref"], body["status"]) == ("msg_8121", "started"), body
    usage = body["usage"]
    assert usage["bot_wakes_this_hour"] == 1, body
    assert usage["credits_used_today"] is None and usage["daily_credits"] is None, body


CASES = [
    Case(
        "the owner wakes a Bot with a ref",
        OWNER,
        202,
        path=lambda gateway: {"bot_id": gateway.bot},
        json=_REF,
        check=_a_wake,
    ),
    Case(
        "a name no Bot has is not found",
        OWNER,
        404,
        "not_found",
        path={"bot_id": "no-such-bot"},
        json=_REF,
    ),
    Case(
        "a body with text beside the ref is refused",
        OWNER,
        400,
        "invalid_request",
        path=lambda gateway: {"bot_id": gateway.bot},
        json={"ref": "msg_1", "text": "do this"},
    ),
    Case(
        "an app that does not hold bots:wake is refused",
        APP,
        403,
        "insufficient_scope",
        json=_REF,
    ),
    Case(
        "an app with bots:chat alone is refused",
        APP_WITH_BOTS,
        403,
        "insufficient_scope",
        path=lambda gateway: {"bot_id": gateway.granted_bot},
        json=_REF,
    ),
]
