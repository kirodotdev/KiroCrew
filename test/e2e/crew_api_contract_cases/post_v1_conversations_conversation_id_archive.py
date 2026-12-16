"""``POST /v1/conversations/{conversation_id}/archive``: the chat an app opened with
``crew.chat``, closed. Opening one needs an app that holds ``chats:write`` and the
feature preview, which this suite's gateway has neither of, so these cases hold the
refusals; ``test/test_crew_api_chat_conversations.py`` holds the archive itself."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CASES = [
    Case(
        "a conversation nobody made is not found",
        OWNER,
        404,
        "not_found",
        path={"conversation_id": "conv_" + "0" * 32},
    ),
    Case(
        "the owner's conversation has no chat, so there is none to archive",
        OWNER,
        404,
        "not_found",
        path=lambda gateway: {"conversation_id": gateway.conversation()},
    ),
    # The suite's app does not hold chats:write.
    Case(
        "an app that does not hold chats:write is refused",
        APP,
        403,
        "insufficient_scope",
        path=lambda gateway: {"conversation_id": gateway.app_conversation()},
    ),
]
