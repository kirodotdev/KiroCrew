"""``DELETE /v1/crew/bot-messaging/conversations/{conversation_id}/messages/{message_id}/reactions/{name}``."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CASES = [
    # The contract gateway runs with the bot_messaging Feature Preview off.
    Case("the owner finds no route while the preview is off", OWNER, 404, "not_found"),
    Case("an app finds no route while the preview is off", APP, 404, "not_found"),
]
