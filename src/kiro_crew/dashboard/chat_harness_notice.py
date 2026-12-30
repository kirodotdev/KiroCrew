"""The one notice a live chat gives when new chats start on another harness.

A chat's session keeps the harness it started on while it lives: a change of
``agent.acp_backend``, ``agent.member_acp_backend`` or a Bot's pin rebuilds the
provider factory and leaves live sessions running
(``session_parts.config_apply``). An open chat can then run another harness than
the one a new session on it, and so every new chat, starts on. Each such chat is
told once per pair of harnesses with a ``notice`` row naming both (``meta.kind``
:data:`NEW_CHAT_HARNESS_NOTICE_KIND`, localized by the dashboard from its
``gateway_notice`` token). Nothing here moves a chat onto another harness.

Two callers tell a chat, through one claim:

* the config watcher's ``agent.acp_backend`` applier, which schedules
  :func:`surface_new_chat_harness_notices` off its cycle for every chat whose
  session is live;
* turn admission, which hands each turn's claimed session to
  :func:`surface_on_start`, so a start that began on the old harness before the
  change and registered after the sweep, and a chat the sweep passed by because
  its turn was running, are told at their turn.

Both harnesses are read the way ``GET /api/chat/slots/{slot}/selection-capabilities``
reports them to the composer's model chip: the live session's own, and the one
``configured_backend_for_session`` picks for a new session on that chat. "Once" is
a compare-and-set of :data:`NEW_CHAT_HARNESS_NOTICE_FIELD` on the chat transcript's
metadata line, so a reload, a resume, a restart or the second caller does not
repeat it, and a later change to another pair is told again. A chat with no live
session says nothing: its next session starts on the harness new chats get. A
Bot's own chat and its workers say nothing either, as the Bot harness notice
(``member_harness_notice``) tells neither: their next session starts on the Bot's
harness, not the one new chats get (a Bot's own chat moves onto it at its next
turn), and a Bot's chat draws no notice row (the decision record "the crewmate
chat draws messages only").
Nor does a chat with a harness of its own (a pick, a local grant).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: ``meta.kind`` of the notice row.
NEW_CHAT_HARNESS_NOTICE_KIND = "new_chat_harness"
#: The metadata-line field naming the pair of harnesses this chat was last told about.
NEW_CHAT_HARNESS_NOTICE_FIELD = "new_chat_harness_notice"


def harnesses_apart(session_key: str, live: str, config: Any) -> tuple[str, str] | None:
    """``(chat, new)`` runtime ids when a new session on *session_key* would not run *live*.

    ``None`` for a Bot's own chat or worker, when both are the same harness, or
    when that start would be refused (a Bot pin this gateway cannot start, which
    its own chat reports). Never raises. Blocking: a Bot's landing rules may read
    its worker spec.
    """
    from kiro_crew import members
    from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

    if members.is_member_session_key(session_key) or members.is_crewmate_worker_session(
        session_key
    ):
        return None
    try:
        new = configured_backend_for_session(session_key, config)
    except Exception:  # noqa: BLE001 - an unstartable pin or a bad read tells nothing
        return None
    if not isinstance(new, str) or new == live:
        return None
    return live, new


def _stored_pair(chat: str, new: str) -> dict[str, str]:
    """The metadata value naming the pair *chat*, *new* (runtime ids), in the stored spelling."""
    from kiro_crew.acp_backends import backend_to_stored

    return {"chat": backend_to_stored(chat), "new": backend_to_stored(new)}


def claim_notice(
    conversation_log: Any, transcript_key: str, chat: str, new: str
) -> tuple[bool, Any]:
    """Record that the chat transcript at *transcript_key* is told about *chat*, *new*.

    ``(True, replaced)`` only for the first claim: *replaced* is the value the
    claim wrote over, read under the lock the write holds, so putting it back
    (:func:`release_claim`) undoes this claim and no other. A chat with no
    transcript, or a line that cannot be written, claims nothing, so it is told
    nothing. Blocking file I/O.
    """
    pair = _stored_pair(chat, new)
    replaced: list[Any] = [None]

    def unclaimed(metadata: dict) -> bool:
        replaced[0] = metadata.get(NEW_CHAT_HARNESS_NOTICE_FIELD)
        return replaced[0] != pair

    claimed = conversation_log.update_metadata_if(
        transcript_key,
        {NEW_CHAT_HARNESS_NOTICE_FIELD: pair},
        unclaimed,
        require_existing=True,
        require_write=True,
    )
    return bool(claimed), replaced[0]


def notice_text(chat_harness: str, new_harness: str) -> str:
    """The notice row's English, read by channel mirrors.

    The dashboard draws its own copy from the row's token (:func:`notice_meta`).
    """
    return f"ℹ This chat runs on {chat_harness}. Start a new chat to use {new_harness}."


def notice_meta(chat_harness: str, new_harness: str) -> dict[str, object]:
    """The notice row's ``meta``: its kind, and the token and names the dashboard words it from."""
    from kiro_crew.dashboard import gateway_notice as gn

    return {
        "kind": NEW_CHAT_HARNESS_NOTICE_KIND,
        **gn.gateway_notice_meta(
            gn.GATEWAY_NOTICE_NEW_CHAT_HARNESS,
            chat_harness=chat_harness,
            new_harness=new_harness,
        ),
    }


def release_claim(
    conversation_log: Any, transcript_key: str, apart: tuple[str, str], before: Any
) -> None:
    """Put back the value at *transcript_key* before a claim of *apart* that was not told.

    Only while the claim is still the one recorded, so a later claim is never undone.
    Blocking file I/O.
    """
    pair = _stored_pair(*apart)
    conversation_log.update_metadata_if(
        transcript_key,
        {NEW_CHAT_HARNESS_NOTICE_FIELD: before},
        lambda metadata: metadata.get(NEW_CHAT_HARNESS_NOTICE_FIELD) == pair,
        require_existing=True,
        require_write=True,
    )


def _claimed(
    conversation_log: Any,
    session_key: str,
    transcript_key: str,
    live: str,
    config: Any,
) -> tuple[tuple[str, str], tuple[str, str], Any] | None:
    """Once this chat claimed its notice: the two names, the runtime pair and the value it held.

    ``None`` when it is owed nothing or another claim got there first. Blocking.
    """
    from kiro_crew.dashboard.member_harness_notice import harness_name

    apart = harnesses_apart(session_key, live, config)
    if apart is None:
        return None
    claimed, before = claim_notice(conversation_log, transcript_key, *apart)
    if not claimed:
        return None
    return (harness_name(apart[0]), harness_name(apart[1])), apart, before


def _new_sessions_config(state: Any, fallback: Any) -> Any:
    """The config a new session starts under: the provider factory's, else *fallback*.

    The session manager adopts a harness change into its factory unless a section it
    reads did not load, and until then new sessions keep the old harness.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    config = getattr(getattr(state, "sessions", None), "_factory_cfg", None)
    return config if isinstance(config, KiroCrewConfig) else fallback


async def _tell(state: Any, slot: Any, session_key: str, provider: Any, config: Any) -> bool:
    """Tell *slot* once that *provider*, its live session, runs another harness than a new one would."""
    from kiro_crew.agent_sdk.capabilities import UNKNOWN_BACKEND_CAPABILITIES, capabilities_of
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.crew_api_app_turn import grant_of
    from kiro_crew.dashboard.state import append_and_surface

    caps = capabilities_of(provider)
    if caps is UNKNOWN_BACKEND_CAPABILITIES:
        # No live session, or one that names no harness: nothing to compare.
        return False
    if getattr(slot, "backend", "") or grant_of(slot):
        # A chat with a harness of its own (a pick, a local grant) starts on it
        # whatever new chats get, as the turn's allocation asks for it.
        return False
    config = _new_sessions_config(state, config)
    if config is None:
        return False
    log = state.conversation_log
    transcript_key = slot_history_key(slot)

    async def claim_and_append() -> bool:
        claimed = await asyncio.to_thread(
            _claimed, log, session_key, transcript_key, caps.backend, config
        )
        if claimed is None:
            return False
        names, apart, before = claimed
        # The session can end or be replaced (a reset), or the factory take another
        # config, while the claim runs: the claim is then put back untold. A replaced
        # session has no harness left to name, a newer harness change tells for
        # itself, and any other change leaves this chat to its next turn. Nothing
        # awaits between this check and the row.
        holds = (
            _new_sessions_config(state, config) is config
            and state.sessions.get_provider(session_key) is provider
        )
        if not holds:
            await asyncio.to_thread(release_claim, log, transcript_key, apart, before)
            return False
        append_and_surface(
            state, slot, "notice", notice_text(*names), "msg msg-info", meta=notice_meta(*names)
        )
        return True

    # A cancel (a Stop during admission, the watcher's bound) waits for the row:
    # the claim's worker thread commits whatever its awaiter does, so a claim with
    # no row would leave this chat never told about this pair.
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

    return bool(await run_to_completion(claim_and_append()))


async def surface_new_chat_harness_notices(state: Any, config: Any) -> int:
    """Tell each live chat once that new chats now start on another harness than it runs.

    *config* is the watcher's new configuration; each chat is judged against the
    config new sessions start under (:func:`_new_sessions_config`). Returns how many
    chats were told. Never raises: a notice that fails leaves the chat as it was.
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key

    told = 0
    for slot in list(getattr(state, "_slots", {}).values()):
        try:
            session_key = effective_session_key(slot)
            provider = state.sessions.get_provider(session_key)
            busy = getattr(provider, "has_active_turn", None)
            if callable(busy) and busy() is True:
                # The claim rewrites the transcript's first line under the lock the
                # running turn appends under: this chat is told at its next turn.
                continue
            if await _tell(state, slot, session_key, provider, config):
                told += 1
        except Exception:  # noqa: BLE001 - an informational notice must never fail a config apply
            logger.warning(
                "new-chat harness notice for %s could not be given",
                getattr(slot, "key", "?"),
                exc_info=True,
            )
    return told


def schedule_new_chat_harness_notices(state: Any, config: Any) -> asyncio.Task[int]:
    """Run :func:`surface_new_chat_harness_notices` for *config* in a tracked background task.

    Off the applier, so no later applier waits on it. Returns the sweep's task.
    """
    task = asyncio.create_task(
        surface_new_chat_harness_notices(state, config), name="new-chat-harness-notices"
    )
    tasks = getattr(state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    return task


async def surface_on_start(state: Any, slot: Any, session_key: str, provider: Any) -> bool:
    """Tell *slot* once, as its turn starts, when *provider* runs another harness than new chats.

    Judged against the config new sessions start under now (the provider factory's,
    else the watcher's snapshot), so a start
    that began before a harness change and registered after the applier's sweep,
    and a chat the sweep passed by mid-turn, are told through the sweep's own
    claim. Never raises.
    """
    from kiro_crew.config import live

    try:
        return await _tell(state, slot, session_key, provider, live.snapshot())
    except Exception:  # noqa: BLE001 - an informational notice must never fail a turn
        logger.warning(
            "new-chat harness notice for %s could not be given at its start",
            getattr(slot, "key", "?"),
            exc_info=True,
        )
        return False
