"""What a new chat of the Ask Kiro Crew panel starts with: model, effort and approval mode.

The person's ``agent.role_models.ask_panel`` and ``agent.role_efforts.ask_panel`` come first,
then the shipped preference where the account is offered it, then today's default.

Read once, when the panel's ask opens the chat; the shipped preference once more by its first
turn, where no list named it yet (:func:`settle_model`). They are plain values of that chat: what
the person picks there replaces them, and no other chat reads them. A routine opens its own chat
(``desktop_routine``) and takes none of this.

All that takes time comes before the chat exists (:func:`opening`): the reads, and the save of
the mode, which is on record before it takes effect. The chat is then made with its mode in one
step, so nobody finds it without. The lock of the All chats presses is held for all of it: a
press that came before is in the config by then, and one that comes later finds the chat.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from typing import Any

from kiro_crew.config.sections_agent_fields import ASK_PANEL_ROLE, DEFAULT_MODEL

logger = logging.getLogger(__name__)

#: The effort that goes with ``model_registry.ASK_PANEL_MODEL``, and with no other model.
EFFORT = "low"


@dataclass(frozen=True)
class Start:
    """What the new chat starts with; ``""`` is today's default (for *mode*, Normal)."""

    model: str = ""
    effort: str = ""
    mode: str = ""
    #: Its place among the changes of a mode (``late_press.arrive``).
    order: int = 0
    #: The key its mode is saved under, held for it (``begin_slot_construction``) so that no
    #: other chat gets it; ``""`` with no mode.
    key: str = ""
    #: What all of it rests on (:func:`basis`), as it was before anything was read.
    basis: Any = None
    #: No list named the shipped preference yet, and the person set no model: the chat's first
    #: turn asks again (:func:`settle_model`).
    model_due: bool = False


def basis() -> tuple[int, Any]:
    """The policy and the profiles in force, and the config the gateway runs on, the harness
    in it. A memory read, for :func:`still_holds`."""
    from kiro_crew.config import live as config_live
    from kiro_crew.platform.governance_profiles import governance_answer_generation

    return governance_answer_generation(), config_live.snapshot()


def still_holds(start: Start) -> bool:
    """Whether what *start* rests on is what is in force, asked as the chat is made.

    The config must be the same object: a reload that only finds a section unreadable gives
    one with equal values, and with a mark that equality leaves out.
    """
    generation, cfg = basis()
    return bool(start.basis[0] == generation and start.basis[1] is cfg)


@dataclass(frozen=True)
class Asked:
    """What decides a new chat's model: the harness, and the person's role values."""

    backend: str = ""
    #: ``""``: nothing chosen. ``"auto"``: the chat default, chosen.
    model: str = DEFAULT_MODEL
    effort: str = ""


@contextlib.asynccontextmanager
async def opening(state: Any, request: Any) -> AsyncIterator[Start]:
    """The :class:`Start` of the chat to make inside the block, with nothing awaited between
    the block's start and the chat but what the ask checks."""
    from kiro_crew.dashboard import mode_scope
    from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread

    async with mode_scope._all_chats_lock(state):
        rests_on = basis()
        start, asked = await read(state, request)
        releases: list[Callable[[], None]] = []
        try:
            if start.key:
                # The worker keeps the release itself: a cancelled ask still gives it back.
                await drained_to_thread(_save_mode, state, start, releases)
                if not releases:
                    state.end_slot_construction(start.key)
                    start = replace(start, mode="", key="")
            # Last, so that it is the list of the account signed in as the chat is made.
            model, effort = await _model_and_effort(state, request, asked)
            due = not (model or asked.model)
            yield replace(start, model=model, effort=effort, basis=rests_on, model_due=due)
        finally:
            if start.key:
                state.end_slot_construction(start.key)
            for release in releases:  # the record follows the chats from here on
                await drained_to_thread(release)


async def read(state: Any, request: Any) -> tuple[Start, Asked]:
    """The mode part of what :func:`opening` starts with, and what its model comes from.
    Never raises: what cannot be read is today's default."""
    from kiro_crew.dashboard import chat_default_mode, late_press, owed_tabs

    order = late_press.arrive()
    asked = Asked()
    try:
        asked, mode = await asyncio.to_thread(_read_blocking)
        if not chat_default_mode.panel_may_hold(request, mode):
            return Start(), asked
        state._slot_counter += 1
        key = f"chat-{state._slot_counter}-{int(time.time())}"
        # In the first moments of a start no chat may be made under a name of ours.
        taken = key in state._slots or key in state._slots_under_construction
        if taken or owed_tabs.refuses_create(state, key):
            return Start(), asked
        state.begin_slot_construction(key)
        return Start(mode=mode, order=order, key=key), asked
    except Exception:
        logger.warning("the panel chat starts on Normal", exc_info=True)
        return Start(), asked


async def model_now(state: Any, request: Any, start: Start) -> tuple[str, str] | None:
    """The model and effort that :func:`opening` would give now, when they are not *start*'s:
    for a chat made ahead of its first ask, whose account's list came in since. The model is
    ``""`` when that list lacks the one the person set. ``None``: the same, or no list to say
    so. For a *start* that :func:`still_holds`, in a chat whose model the person did not pick.
    It reads what is recorded and waits for no session. Never raises.
    """
    try:
        asked, _mode_then = await asyncio.to_thread(_read_blocking)
        model, effort = await _model_and_effort(state, request, asked)
    except Exception:
        logger.warning("the panel chat keeps the model it was made with", exc_info=True)
        return None
    # With none set by the person, no model is also the answer of a list that is not there.
    known = bool(model or asked.model)
    return (model, effort) if known and (model, effort) != (start.model, start.effort) else None


async def settle_model(slot: Any, client: Any, turn: Any) -> None:
    """Put the chat *slot*, whose :class:`Start` left its model due, on the shipped preference
    where the account is offered it. Its *turn* calls this before the question goes out: the
    start of *client*, its session, brought the account's list. Milliseconds on a running session.
    What the person picked in the chat meanwhile stays, and so does the default where the session
    does not take the model. It is asked once. Only where no list was there yet, or a cancellation
    (all that this raises) came first, the next turn asks again.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.llm_helpers import slot_switch_session_lock

    due = False
    try:
        # The locks of a person's pick, in its order.
        async with slot_switch_session_lock(effective_session_key(slot)), slot._model_pick_lock:
            if not (slot.model or slot._model_pick_gen or slot._effort_pick_gen):
                due = not await _take_preference(slot, client, turn)
    except Exception:
        logger.warning("the panel chat stays on the default model", exc_info=True)
    slot._panel_model_due = due


async def _take_preference(slot: Any, client: Any, turn: Any) -> bool:
    """False where no list is there yet."""
    from kiro_crew.dashboard.chat_handlers import _sync_served_model, _wire_model_id
    from kiro_crew.llm_helpers import provider_model_pin_refused

    backend = client.client.backend
    offered = await asyncio.to_thread(_recorded, backend)
    if offered is None:
        offered = _listed([client], backend)
    model, level = _preferred(offered, backend)
    if not model:
        return bool(offered)
    await client.client.set_model(_wire_model_id(client, model))
    if provider_model_pin_refused(client):
        return True
    _sync_served_model(slot, client)
    level = slot.reasoning_effort or level
    try:
        if not level:  # the new model takes the default level, as after a person's pick
            await client.reapply_live_effort("")
        elif await client.change_effort(level):
            turn._applied_turn_effort = slot.reasoning_effort = level
    except Exception:
        logger.warning("the panel chat runs at its model's own effort", exc_info=True)
    slot.model = model  # last, so that the next turn asks again after a Stop before this
    return True


async def _model_and_effort(state: Any, request: Any, asked: Asked) -> tuple[str, str]:
    """The model and effort of a new chat. Never raises."""
    from kiro_crew.agent_sdk.drivers.acp import resolve_usable_model

    if asked.model == DEFAULT_MODEL:
        return "", asked.effort
    try:
        offered = await asyncio.to_thread(_recorded, asked.backend)
        if offered is None:
            offered = _listed(await _own_providers(state, request), asked.backend)
        if asked.model:
            # As any pin of the person's: with no list yet, the session's start judges it.
            theirs = resolve_usable_model(asked.model, offered, backend=asked.backend)
            return theirs, asked.effort if theirs else ""  # the level is for that model
        model, level = _preferred(offered, asked.backend)
        return model, asked.effort or level
    except Exception:
        logger.warning("the panel chat starts on the default model", exc_info=True)
        return "", asked.effort


def _save_mode(state: Any, start: Start, releases: list[Callable[[], None]]) -> None:
    """BLOCKING. Put *start*'s mode on record for its key, as a pick is before it takes effect
    (``mode_scope.save_widening``). *releases* gets what ends that entry, nothing when the
    record could not be saved."""
    from kiro_crew.dashboard.chat_trust_restart import propose
    from kiro_crew.dashboard.state import _ChatSlot

    try:
        # Stands for the chat to come: the record reads its key and that it is a plain one.
        chat = _ChatSlot(start.key)
        release = propose(state, [chat], start.mode, owner_set=True, own_pick=False, to_come=True)
    except Exception:
        logger.warning("the panel chat's mode was not saved", exc_info=True)
        return
    if release is not None:
        releases.append(release)


def _read_blocking() -> tuple[Asked, str]:
    """BLOCKING. By the config on disk: the harness a new chat starts on (no session has picked
    one yet) with the person's role values, and the mode."""
    from kiro_crew import approval_mode_policy, edition_locks
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

    # A policy that is being replaced denies for a moment: that is not its answer.
    approval_mode_policy.ensure_resolved()
    cfg = KiroCrewConfig.load()
    backend = configured_backend_for_session(None, cfg)
    if edition_locks.section_unread(cfg, "agent"):
        return Asked(backend), ""  # it may hold the person's harness, agent and model
    chosen = cfg.agent.role_models.get(ASK_PANEL_ROLE, "")
    effort = cfg.agent.role_efforts.get(ASK_PANEL_ROLE, "")
    return Asked(backend, chosen, effort), _mode(cfg, backend)


def _recorded(backend: str) -> list[str] | None:
    """BLOCKING. The ids of the signed-in account's KAS ``model`` select, empty before a KAS
    session of that account reported one that names a model: with its list still on the way,
    the engine names ``auto`` alone. KAS names its models there and nowhere else, and
    no other list says what this account has. ``None`` for another harness."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.kas_model_catalog import (
        recorded_catalog_snapshot,
        rows_name_a_model,
        vault_identity,
    )

    if backend == ACP_BACKEND_KAS:
        rows = recorded_catalog_snapshot(vault_identity()) or []
        return [row["model_id"] for row in rows] if rows_name_a_model(rows) else []
    return None


async def _own_providers(state: Any, request: Any) -> list[Any]:
    """The live sessions of the signed-in account."""
    from kiro_crew.dashboard.kiro_readiness import providers_for_live_account

    live = state.sessions.active_providers()
    return await providers_for_live_account(request, live) if live else []


def _listed(providers: list[Any], backend: str) -> list[str]:
    """The list of the newest of *providers* that has one, else empty. A list a harness saved
    earlier is no evidence: it does not say whose account it was."""
    from kiro_crew import model_registry
    from kiro_crew.agent_sdk.capabilities import capabilities_for, capabilities_of

    namespace = capabilities_for(backend).model_id_namespace
    for provider in reversed(providers):
        if capabilities_of(provider).model_id_namespace != namespace:
            continue
        listed = getattr(provider, "available_models", None)
        # Under the picker's own bounds, so the chat gets no model that the picker leaves out.
        rows = model_registry.live_advertised_model_rows(listed() or []) if callable(listed) else []
        if rows:
            return [row["model_name"] for row in rows]
    return []


def _preferred(offered: list[str], backend: str) -> tuple[str, str]:
    """The shipped preference with its effort, where *offered* holds it, else ``""`` for both."""
    model = _spelling(offered)
    return model, EFFORT if _takes_effort(model, backend) else ""


def _spelling(offered: list[str]) -> str:
    """The shipped preference as *offered* spells it, also as ``<provider>/<model>`` where one provider
    alone has it: which of two is meant is the person's to say."""
    from kiro_crew.agent_sdk.drivers.acp import resolve_pin_spelling
    from kiro_crew.model_registry import ASK_PANEL_MODEL

    if plain := resolve_pin_spelling(ASK_PANEL_MODEL, offered):
        return plain
    # By provider, the model's name to the whole id.
    named: dict[str, dict[str, str]] = {}
    for full in offered:
        provider, _, name = full.rpartition("/")
        if provider and resolve_pin_spelling(ASK_PANEL_MODEL, [name]):
            named.setdefault(provider, {})[name] = full
    if len(named) != 1:
        return ""
    (names,) = named.values()
    return names[resolve_pin_spelling(ASK_PANEL_MODEL, list(names))]


def _takes_effort(model: str, backend: str) -> bool:
    """Whether a session of *backend* on *model* surely takes a level. No where only the
    session's own start says it (OpenCode, Pi and others), nor on MiMo Code, whose levels
    are models of their own: a level that does not apply would stand on the chat for nothing."""
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.effort import model_supports_effort

    if not model or backend in ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION:
        return False
    if not (
        capabilities_for(backend).effort_via_config_option
        or capabilities_for(backend).effort_via_slash_command
    ):
        return False
    return model_supports_effort(model)


def _mode(cfg: Any, backend: str) -> str:
    """BLOCKING. The start mode the owner chose for the panel, Approve for me with no choice,
    or what is stricter.

    Normal turned on for all chats, and Reads, are the owner's choices for every chat and win
    where they are stricter. A
    config that cannot be read may hold one, so the chat is then on Normal, as it is on a
    harness without Approve for me and where a governance profile judges its calls.
    """
    from kiro_crew import edition_locks
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_APPROVE_FOR_ME
    from kiro_crew.config.loader_agents import resolve_agent_bindings
    from kiro_crew.config.sections_dashboard import ALL_CHATS_NORMAL
    from kiro_crew.dashboard.approve_for_me import profile_binds

    if edition_locks.section_unread(cfg, "dashboard", "computer_use"):
        return ""
    panel = cfg.computer_use.desktop_agent.start_mode
    every_chat = cfg.dashboard.default_approval_mode
    if panel == "normal" or every_chat == ALL_CHATS_NORMAL:
        return ""
    # As every other new chat of the owner's, also under a profile.
    if every_chat == "trust_reads":
        return every_chat
    # The chat names no agent, so it runs the default one, which a profile may be bound to.
    agent = resolve_agent_bindings(cfg, validate_memory_files=False).kiro_agent
    if profile_binds("dashboard:chat", agent or ""):
        return ""
    if panel == "approve_for_me" and backend not in ACP_BACKENDS_APPROVE_FOR_ME:
        return ""
    return panel
