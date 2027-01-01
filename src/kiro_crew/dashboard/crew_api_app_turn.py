"""A session that belongs to a local grant.

An app credential from local authorization carries ``local-grant:<grant id>`` as its
request's app (``crew_api_auth``). A session whose owner is that claim is the grant's:
the app wrote its prompts. A turn on it is started as a Dashboard card's turn is
(``_ChatTurn._card_origin``), so it takes no auto-approval (the one exception is a
call on the list of an installed grant that holds ``turns.unattended``,
``crew_api_unattended``), and its session is not given the Profile Permissions of a Bot. It runs as a Bot only when its grant may run
that Bot (:func:`runs_listed_bot`); every other selection, including a template,
agent or no selection, is refused before a memory store is attached or an execution
record is written (``chat_turn.app_agent_binding``). Its prompt is the app's
text, so nothing marks it as the person's words or act: its first word runs no
dashboard command, its ``@prompt`` and ``$skill`` mentions stay text, it goes out as
injected text, and its turn has no person, owner or channel origin and the actor
``app`` (``chat_runner._run_chat``). ``POST /v1/responses`` creates such a session
for an app credential (``crew_api_responses``).

A tool call such a session's agent makes reaches the gateway as an internal request
whose ``request["app"]`` is that same claim (``token_auth_callers.derive_caller_app``).
The two refusals here read it: the knowledge library takes a document only under the
``read_write`` memory setting, and a message goes to the owner's notification and
nowhere else. Each refusal writes one ``denied`` SEL event.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

from aiohttp import web

#: What an app credential's request carries as ``request["app"]``, followed by the
#: grant id. The ``:`` keeps it from being an installed app's name, which holds none.
LOCAL_GRANT_APP_PREFIX: Final = "local-grant:"

APP_ROW_REPLAY_MESSAGE: Final = "This message came from an app. Start a new message instead."
APP_ROW_REPLAY_CODE: Final = "app_message_replay_refused"


def app_row_replay_refused(slot: Any, row: Any) -> bool:
    """Whether stored app text would run outside a grant's session.

    A slot that names a grant keeps its grant-turn checks. Otherwise all four
    grant marks refuse replay on any session; on a grant-prefixed session,
    either textInjected or cardOrigin alone also refuses it. An unmarked row
    and an ordinary session with only those partial marks stay allowed.
    """
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY
    from kiro_crew.dashboard.crew_api_responses import _GRANT_ROW_MARKS

    meta = row.get("meta") if isinstance(row, dict) else None
    return (
        not grant_of(slot)
        and isinstance(meta, dict)
        and (
            all(meta.get(key) is True for key in _GRANT_ROW_MARKS)
            or bool(gone_grant_claim(slot.key))
            and (meta.get(TEXT_INJECTED_META_KEY) is True or meta.get(CARD_ORIGIN_META_KEY) is True)
        )
    )


def app_request_replay_refused(slot: Any, marks: Any) -> bool:
    """:func:`app_row_replay_refused` for a Continue, which runs a whole request again: the
    prompt that opened its turn and every steer that joined it (``RequestMarks``).

    When that prompt was not found, a session whose key is a grant's that is gone refuses;
    any other session does not.
    """
    return marks.app or bool(not marks.opened and not grant_of(slot) and gone_grant_claim(slot.key))


def app_row_replay_refusal(slot: Any, row: Any) -> web.Response | None:
    """The dashboard's 409 for stored app text outside a grant's session."""
    return app_replay_response() if app_row_replay_refused(slot, row) else None


def app_replay_response() -> web.Response:
    """That 409."""
    return web.json_response(
        {"error": APP_ROW_REPLAY_MESSAGE, "code": APP_ROW_REPLAY_CODE}, status=409
    )


def grant_of(slot: Any) -> str:
    """The id of the local grant *slot* belongs to, or ``""`` for any other session."""
    owner = str(getattr(slot, "_app", "") or "")
    if not owner.startswith(LOCAL_GRANT_APP_PREFIX):
        return ""
    return owner[len(LOCAL_GRANT_APP_PREFIX) :]


async def runs_listed_bot(slot: Any, bindings: Any, config: Any) -> bool:
    """Whether the grant *slot* belongs to may run a turn as the Bot *bindings* name.

    True only for a member selection whose name the grant may run now
    (``LocalAuthorization.bots_a_turn_may_run``; for a wake's session, the Bots the
    grant may wake, ``crew_api_bot_wake.bots_a_wake_may_run``) and, when the session already has an
    execution record, whose record holds that Bot's member id. A session that works in a folder
    of its grant runs only while the grant still gives that folder. A session of no
    grant, a config that was not read and a grant record that cannot be read answer
    False, so the caller refuses.
    """
    grant_id = grant_of(slot)
    if not grant_id or bindings is None or config is None:
        return False
    if getattr(bindings, "selection_kind", "") != "member":
        return False
    name = str(getattr(bindings, "resolved_alias", "") or "")
    if not name:
        return False
    from kiro_crew import session_mounts
    from kiro_crew.dashboard import crew_api_app_chats, crew_api_bot_wake, crew_api_grant_turn
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.chat_utils import session_key_for

    workspace = session_mounts.workspace_of(session_key_for(slot.key, ""))

    door = slot.key.startswith(crew_api_app_chats.KEY_PREFIX)
    if door:
        # Which refusal the owner sees in an app's own chat (``crew_api_app_chats.refusal``),
        # set fresh for every turn from the saved record.
        slot._grant_stop = ""

    def may_run(now_is: Any) -> list[str]:
        if door:
            slot._grant_stop = crew_api_app_chats.grant_stop(grant_id)
        if workspace is not None and not crew_api_grant_turn.gives_folder(grant_id, workspace):
            return []
        if crew_api_bot_wake.is_grant_wake_slot(slot.key):
            return crew_api_bot_wake.bots_a_wake_may_run(grant_id, now_is)
        return la.gateway_local_authorization().bots_a_turn_may_run(grant_id, now_is)

    try:
        now_is = la.bot_identities(config)
        # The store is built off the loop too: building it reads the data home.
        allowed = await asyncio.to_thread(may_run, now_is)
    except Exception:  # noqa: BLE001 - an unreadable record or roster gives no Bot
        return False
    if name not in allowed:
        return False
    execution = getattr(bindings, "execution_context", None)
    return execution is None or getattr(execution, "member_id", None) == now_is.get(name)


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


def is_grants(app: str) -> bool:
    """Whether *app*, the app a session, a stored job or a hook names, is a local grant's
    claim. What such a session may not leave behind is refused by this one test."""
    return app.startswith(LOCAL_GRANT_APP_PREFIX)


def grant_of_request(request: Any) -> str:
    """The grant id an internal request's calling session belongs to, or ``""``."""
    owner = str(request.get("app") or "")
    if not is_grants(owner):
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


async def grant_allows_knowledge_change(request: Any) -> bool:
    """Whether the calling session may change the knowledge library: it is no local
    grant's, or its grant's memory setting is ``read_write``. A grant that cannot be
    read may not."""
    grant_id = grant_of_request(request)
    if not grant_id:
        return True
    from kiro_crew.dashboard import local_authorization as la

    try:
        setting = await asyncio.to_thread(
            lambda: la.gateway_local_authorization().memory_setting(grant_id)
        )
    except Exception:
        return False
    return setting == "read_write"


async def knowledge_document_refusal(
    request: Any,
    tool_name: str = "knowledge.agent_document.add",
    change: str = "add a document to",
) -> web.Response | None:
    """Refuse a knowledge change a local grant's session makes, unless its grant says ``read_write``.

    *tool_name* and *change* name the change in the audit line and the refusal:
    adding a document by default, removing a source for ``knowledge_remove_source``.
    ``None`` for any other caller. A grant that cannot be read is refused.
    """
    if await grant_allows_knowledge_change(request):
        return None
    return _refused(
        tool_name,
        grant_of_request(request),
        "grant_memory_read_only",
        "This conversation was started by an app whose grant does not let it change "
        f"the Bot's memory, so it cannot {change} the knowledge library.",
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
