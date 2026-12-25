"""``DELETE /v1/crew/bot-messaging/conversations/{conversation_id}/members/{member}``."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CASES = [
    # The contract gateway runs with the bot_messaging Feature Preview off.
    Case("the owner finds no route while the preview is off", OWNER, 404, "not_found"),
    # The suite's app holds no bots:chat, which an app needs here.
    Case("an app that holds no bots:chat is refused", APP, 403, "insufficient_scope"),
]
