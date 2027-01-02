"""The public names of the Crew API chat list, in one place.

``GET /v1/crew/chats`` lists the user's dashboard chats to an app as metadata
(``crew_api_chats``, rows from ``crew_api_chat_rows``). Every name an app sees for it
is defined here and imported where it is used, so renaming one is an edit to this
file, the OpenAPI operation and the docs that quote it. Pure data: no import of
another Kiro Crew module, so ``local_authorization`` can read the scope name.
"""

from __future__ import annotations

from typing import Final

#: The route's path.
PATH: Final = "/v1/crew/chats"
#: The OpenAPI ``operationId`` of the route's ``GET``.
OPERATION_ID: Final = "get_v1_crew_chats"
#: The OpenAPI ``operationId`` of its ``POST``, served to the machine owner alone.
CREATE_OPERATION_ID: Final = "post_v1_crew_chats"
#: The path of one chat, whose ``PATCH`` (``crew_api_chat_edit``) serves the machine owner.
CHAT_PATH: Final = "/v1/crew/chats/{chat_id}"
#: The OpenAPI ``operationId`` of that path's ``PATCH``.
EDIT_OPERATION_ID: Final = "patch_v1_crew_chats_chat_id"
#: The path of one chat's items (``crew_api_chat_items``), served to no app.
ITEMS_PATH: Final = "/v1/crew/chats/{chat_id}/items"
#: The OpenAPI ``operationId`` of that path's ``GET``.
ITEMS_OPERATION_ID: Final = "get_v1_crew_chats_chat_id_items"
#: The path a message is sent to one chat with (``crew_api_chat_send``), the machine owner only.
MESSAGES_PATH: Final = "/v1/crew/chats/{chat_id}/messages"
#: The OpenAPI ``operationId`` of that path's ``POST``.
MESSAGES_OPERATION_ID: Final = "post_v1_crew_chats_chat_id_messages"
#: The paths that close one chat and open a closed one again (``crew_api_chat_close``),
#: served to the machine owner.
CLOSE_PATH: Final = "/v1/crew/chats/{chat_id}/close"
REOPEN_PATH: Final = "/v1/crew/chats/{chat_id}/reopen"
#: The path one chat's running turn is stopped with (``crew_api_chat_cancel``), the machine
#: owner only.
CANCEL_PATH: Final = "/v1/crew/chats/{chat_id}/cancel"
#: The OpenAPI ``operationId`` of that path's ``POST``.
CANCEL_OPERATION_ID: Final = "post_v1_crew_chats_chat_id_cancel"
#: The path one chat is continued with (``crew_api_chat_continue``), the machine owner only.
CONTINUE_PATH: Final = "/v1/crew/chats/{chat_id}/continue"
#: The OpenAPI ``operationId`` of that path's ``POST``.
CONTINUE_OPERATION_ID: Final = "post_v1_crew_chats_chat_id_continue"
#: The path of one chat's waiting messages (``crew_api_chat_queue``), the machine owner only,
#: and those of one of them. The last is run with a ``POST``.
QUEUE_PATH: Final = PATH + "/{chat_id}/queue"
QUEUED_PATH: Final = QUEUE_PATH + "/{message_id}"
RUN_QUEUED_PATH: Final = QUEUED_PATH + "/run"
#: The scope a delegated credential needs to call it.
SCOPE: Final = "chats:list"
#: The OpenAPI schema of one row.
SCHEMA: Final = "ChatSummary"
#: Every row's ``object`` value.
OBJECT: Final = "chat"
#: What every chat ``id`` starts with.
ID_PREFIX: Final = "chat_"
#: The grant field that says whether rows carry titles.
TITLES_FIELD: Final = "chat_titles"
