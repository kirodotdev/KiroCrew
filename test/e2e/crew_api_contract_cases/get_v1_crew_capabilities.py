"""``GET /v1/crew/capabilities``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

#: The features this gateway serves an app: POST /v1/files and background responses.
SERVED = {"file_uploads", "background"}
#: The owner's chat routes also carry what the engine said of each tool call, and the owner
#: can create a chat (POST /v1/crew/chats), change one (PATCH /v1/crew/chats/{chat_id}),
#: stop its running turn (POST /v1/crew/chats/{chat_id}/cancel), continue one
#: (POST /v1/crew/chats/{chat_id}/continue), close one, reopen one, and answer a question a turn waits on; its chat routes also serve the messages that wait
#: in a chat. Only the owner reads a Bot's health and its MCP servers, reads and changes the
#: gateway's settings, and sends files with a message.
OWNER_SERVED = SERVED | {
    "tool_call_details",
    "bot_health",
    "chat_create",
    "chat_edit",
    "chat_cancel",
    "chat_close",
    "chat_continue",
    "chat_message_files",
    "chat_queue",
    "gateway_settings",
    "gateway_settings_change",
    "inbound_webhooks",
    "mid_turn_question",
    "owner_bot_mcp_servers",
    "owner_bot_mcp_servers_change",
}


def _served(features: Any) -> set[str]:
    assert features, features
    return {name for name, on in features.items() if on}


def _reports_no_feature_it_does_not_serve(body: Any) -> None:
    assert _served(body["features"]) == OWNER_SERVED, body
    assert body["agents"], body


def _holds_only_the_grants_agents(body: Any) -> None:
    assert _served(body["features"]) == SERVED, body
    # A grant runs nothing today, so it is told of no agent.
    assert body["agents"] == {} and "quota" not in body, body


CASES = [
    Case(
        "the owner reads what this gateway serves",
        OWNER,
        200,
        check=_reports_no_feature_it_does_not_serve,
    ),
    Case(
        "an app reads what its grant can use, and no quota",
        APP,
        200,
        check=_holds_only_the_grants_agents,
    ),
]
