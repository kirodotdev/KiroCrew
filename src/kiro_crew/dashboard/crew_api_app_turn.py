"""A session that belongs to a local grant.

An app credential from local authorization carries ``local-grant:<grant id>`` as its
request's app (``crew_api_auth``). A session whose owner is that claim is the grant's:
the app wrote its prompts. A turn on it is started as a Dashboard card's turn is
(``_ChatTurn._card_origin``), so it takes no auto-approval, and its session is not
given the Profile Permissions of a Bot. Like an installed app's session it does not
run as a Bot (``chat_turn.app_agent_binding``). No route creates such a session yet.

A tool call such a session's agent makes reaches the gateway as an internal request
whose ``request["app"]`` is that same claim (``token_auth_callers.derive_caller_app``).
The two refusals here read it: the knowledge library takes a document only under the
``read_write`` memory setting, and a message goes to the owner's notification and
nowhere else. Each refusal writes one ``denied`` SEL event.
"""

from __future__ import annotations

from typing import Any, Final

from aiohttp import web

#: What an app credential's request carries as ``request["app"]``, followed by the
#: grant id. The ``:`` keeps it from being an installed app's name, which holds none.
LOCAL_GRANT_APP_PREFIX: Final = "local-grant:"


def grant_of(slot: Any) -> str:
    """The id of the local grant *slot* belongs to, or ``""`` for any other session."""
    owner = str(getattr(slot, "_app", "") or "")
    if not owner.startswith(LOCAL_GRANT_APP_PREFIX):
        return ""
    return owner[len(LOCAL_GRANT_APP_PREFIX) :]


#: The slot key of a turn a local grant started: ``resp-g-<id>``, where every other
#: Crew API turn's is ``resp-<id>``. The key says whose the session was after its
#: slot is gone.
GRANT_SLOT_PREFIX: Final = "resp-g-"
#: What :func:`gone_grant_claim` answers: a grant's claim that names no grant, so
#: every check on ``request["app"]`` refuses it and none takes it for the owner.
GONE_GRANT_CLAIM: Final = LOCAL_GRANT_APP_PREFIX + "gone"


def gone_grant_claim(session_key: str) -> str:
    """:data:`GONE_GRANT_CLAIM` for a session key that names a grant's turn, else ``""``.

    For a caller whose slot is not in the registry: its turn has ended, so nothing
    else says the session was a grant's.
    """
    name = session_key.split(":", 1)[-1] if ":" in session_key else session_key
    return GONE_GRANT_CLAIM if name.startswith(GRANT_SLOT_PREFIX) else ""


#: The grant's memory setting -> the memory mode its session runs in.
_SESSION_MODES: Final = {"read": "incognito", "none": "temporary", "read_write": "persistent"}


def session_memory_mode(setting: str) -> str:
    """The memory mode of a session whose grant has memory setting *setting*.

    ``read`` reads the Bot's memory and writes none (``incognito``), ``none`` does
    neither (``temporary``), ``read_write`` is an ordinary session. A setting this
    does not know runs as ``none``.
    """
    return _SESSION_MODES.get(setting, "temporary")


def grant_of_request(request: Any) -> str:
    """The grant id an internal request's calling session belongs to, or ``""``."""
    owner = str(request.get("app") or "")
    if not owner.startswith(LOCAL_GRANT_APP_PREFIX):
        return ""
    return owner[len(LOCAL_GRANT_APP_PREFIX) :]


def _refused(tool_name: str, grant_id: str, code: str, message: str) -> web.Response:
    """The 403 for a refusal here, after one ``denied`` SEL event naming the grant and
    the code. The event carries neither the message nor the document."""
    from kiro_crew.sel import sel

    sel().log_tool_invocation(
        session_key="dashboard",
        tool_name=tool_name,
        outcome="denied",
        resources=f"grant={grant_id} code={code}",
    )
    return web.json_response({"error": message, "code": code}, status=403)


async def knowledge_document_refusal(request: Any) -> web.Response | None:
    """Refuse a document a local grant's session adds, unless its grant says ``read_write``.

    ``None`` for any other caller. A grant that cannot be read is refused.
    """
    grant_id = grant_of_request(request)
    if not grant_id:
        return None
    import asyncio

    from kiro_crew.dashboard import local_authorization as la

    try:
        setting = await asyncio.to_thread(
            lambda: la.gateway_local_authorization().memory_setting(grant_id)
        )
    except Exception:
        setting = "none"
    if setting == "read_write":
        return None
    return _refused(
        "knowledge.agent_document.add",
        grant_id,
        "grant_memory_read_only",
        "This conversation was started by an app whose grant does not let it change "
        "the Bot's memory, so it cannot add a document to the knowledge library.",
    )


def message_target_refusal(request: Any, *targets: Any) -> web.Response | None:
    """Refuse a message a local grant's session sends anywhere but the owner's notification.

    *targets* are what the send names besides its text: a channel, a person, another
    session, a channel transport. ``None`` when none is set, and for any other caller.
    """
    grant_id = grant_of_request(request)
    if not grant_id or not any(targets):
        return None
    return _refused(
        "send_message",
        grant_id,
        "grant_message_target_refused",
        "This conversation was started by an app, so its message can only go to "
        "your notifications.",
    )
