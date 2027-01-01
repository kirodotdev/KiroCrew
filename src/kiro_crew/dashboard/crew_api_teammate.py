"""Who, besides the machine owner, reads the user's chats through the Crew API.

A Shared Crew teammate (``shared_crew.teammate_access``: a person the owner let in by
an SSM invite, over Tailscale or through the Kiro relay) may call two routes:
``GET /v1/crew/chats`` and one chat's ``/items``. They are known by the dashboard
session they already hold; no credential is made for them. Both handlers ask
:func:`chat_reader_refusal`. The other chat routes, a chat's ``/stream`` included, ask
``_host_owner_refusal`` alone and still answer a teammate ``403 owner_only``.

What a teammate gets differs from the machine owner's answer in two ways:

* **Which chats.** Every chat the list may name, whoever started it
  (``crew_api_chat_rows.listed`` with ``any_creator``): the dashboard shows a teammate
  the live chats of every person. Private, temporary, app-owned and channel-born chats
  and an API turn's short-lived chat stay out, and an id the list leaves out is the same
  ``404`` as an id nobody made.
* **What texts.** Each saved row's texts are redacted one by one, whatever the owner's
  redaction setting (``crew_api_chat_items._redacted``). The fields of a tool call that
  only the owner's Crew API gives (``crew_tool_data.FIELDS``) are ``null``, as the
  dashboard sends a teammate none of them. A tool call's ``output`` is ``null`` and its
  ``arguments`` are empty, whether it had them or not, as an app is given them: a long
  one is cut before it is saved, which can leave half a credential. Its ``name`` is the
  tool's recorded name, or :data:`NO_NAME`, never the call's title, and its ``error``
  is :data:`REFUSED`: a shell call's title is its command. Any other text of a call that
  holds a cut mark, its id included, is given as that mark alone. A chat title
  that may have been cut is ``null`` (``crew_api_chat_rows.maybe_cut``).

Every request is judged anew by token auth, so a person who lost access is refused at
their next read.
"""

from __future__ import annotations

import re
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_chat_names import ITEMS_PATH, PATH
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_tool_data import FIELDS

#: The chat routes a teammate is served.
ROUTES: Final = frozenset({("GET", PATH), ("GET", ITEMS_PATH)})

#: The texts of an ``mcp_call`` item a teammate is given.
_CALL_TEXTS: Final = ("server_label", "name")
#: What ``chat_utils._redact_tool_field`` puts where it cut a text. A row can hold a cut
#: title before other words, so it is looked for anywhere.
_CUT_MARK: Final = re.compile(r"… \[truncated at [0-9][0-9,]* bytes\]")
#: A call's ``name`` when no tool name was recorded, and a refused call's ``error``.
NO_NAME: Final = "tool"
REFUSED: Final = "refused"


def is_teammate(request: web.Request) -> bool:
    """Whether *request* is a teammate's, on a route a teammate may have."""
    from kiro_crew.shared_crew.teammate_access import teammate_passes_owner_gate

    return teammate_passes_owner_gate(request)


async def chat_reader_refusal(request: web.Request, operation: str) -> web.Response | None:
    """The 403 for a caller that is neither a teammate nor the machine owner."""
    if is_teammate(request):
        return None
    return await _host_owner_refusal(request, operation)


def _uncut(text: Any) -> Any:
    """*text*, or only its cut mark when it was cut before it was saved: the cut can fall
    inside a credential, and half of one is not recognised."""
    mark = _CUT_MARK.search(text) if isinstance(text, str) else None
    return mark.group(0) if mark else text


def _call(item: dict[str, Any]) -> dict[str, Any]:
    """The ``mcp_call`` *item* as a teammate is given it."""
    call_id = item["crew"]["tool_call_id"]
    texts = {name: _uncut(item[name]) for name in _CALL_TEXTS}
    if item["error"] is not None:
        texts["error"] = REFUSED
    return {
        **item,
        **texts,
        "arguments": "",
        "output": None,
        "crew": {**item["crew"], **dict.fromkeys(FIELDS), "tool_call_id": _uncut(call_id)},
    }


def for_teammate(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*items* as a teammate is given them: a tool call has no arguments, no output,
    none of the ``crew`` fields only the owner is given, and no text that was cut."""
    return [_call(item) if item["type"] == "mcp_call" else item for item in items]
