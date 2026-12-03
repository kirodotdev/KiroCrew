"""A session that belongs to a local grant.

An app credential from local authorization carries ``local-grant:<grant id>`` as its
request's app (``crew_api_auth``). A session whose owner is that claim is the grant's:
the app wrote its prompts. A turn on it is started as a Dashboard card's turn is
(``_ChatTurn._card_origin``), so it takes no auto-approval, and its session is not
given the Profile Permissions of a Bot. Like an installed app's session it does not
run as a Bot (``chat_turn.app_agent_binding``). No route creates such a session yet.
"""

from __future__ import annotations

from typing import Any, Final

#: What an app credential's request carries as ``request["app"]``, followed by the
#: grant id. The ``:`` keeps it from being an installed app's name, which holds none.
LOCAL_GRANT_APP_PREFIX: Final = "local-grant:"


def grant_of(slot: Any) -> str:
    """The id of the local grant *slot* belongs to, or ``""`` for any other session."""
    owner = str(getattr(slot, "_app", "") or "")
    if not owner.startswith(LOCAL_GRANT_APP_PREFIX):
        return ""
    return owner[len(LOCAL_GRANT_APP_PREFIX) :]
