"""The model and reasoning effort a Side Chat turn or a thread reply takes from its chat.

Both run in a session of their own, so ``get_or_create`` is told what was picked in the
chat, else set on its Bot. A chat with neither passes nothing, and the session starts on
the configured defaults.

The Bot's values are passed as values, never as ``crew_agent``. For a Bot whose
capabilities are managed, that argument makes the allocation load the Bot's own agent spec
(``session_capabilities.prepare_runtime``) in place of the ``<agent>--readonly`` spec the
turn asked for, and with it the tools the Bot may run without asking.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.acp_backends import resolve_selected_backend
from kiro_crew.agent_sdk.backends import launch_effort_supported
from kiro_crew.agent_sdk.capabilities import SessionCapabilities
from kiro_crew.config.loader import KiroCrewConfig, normalize_agent_model, resolve_agent_bindings
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.session_agent_selection import resolve_session_agent_bindings

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)


class ChatModelPick(NamedTuple):
    """What was picked for the chat; ``""`` is Default, which is never passed."""

    model: str = ""
    effort: str = ""

    def start_kwargs(self) -> dict[str, Any]:
        """The ``get_or_create`` arguments that start a session on this pick."""
        named = {"model": self.model, "reasoning_effort_override": self.effort}
        return {name: value for name, value in named.items() if value}

    def binding(self) -> tuple[str, ...]:
        """The parts of a side session's binding: a change of either restarts it."""
        return tuple(f"{name}={value}" for name, value in self.start_kwargs().items())

    async def settle(self, provider: Any, key: str) -> None:
        """Finish an Auto pick on the session just started for *key* (a KAS start drops it)."""
        if self.model == "auto":
            from kiro_crew.apps.agent_turn_sdk import start_on_auto  # only this pick loads it

            await start_on_auto(provider, key)


async def chat_model_pick(
    state: DashboardState, slot: _ChatSlot, config: KiroCrewConfig | None
) -> ChatModelPick:
    """The model and effort picked for *slot*'s chat, for a session on ``agent.acp_backend``.

    Empty when the chat runs on another harness, whose model names and levels mean
    nothing here, and when *config* did not load or the chat's harness cannot be told.
    """
    if config is None:
        return ChatModelPick()
    caps = getattr(state.sessions.get_provider(effective_session_key(slot)), "capabilities", None)
    live = caps.backend if isinstance(caps, SessionCapabilities) else None
    try:
        harness, bot = await asyncio.to_thread(_chat_harness_and_bot_pick, slot, config, live)
    except Exception:
        logger.warning(
            "Could not read what chat %s runs on; its side session starts on the defaults",
            slot.key,
            exc_info=True,
        )
        return ChatModelPick()
    if harness != config.agent.acp_backend:
        return ChatModelPick()
    return ChatModelPick(slot.model or bot.model, slot.reasoning_effort or bot.effort)


def _chat_harness_and_bot_pick(
    slot: _ChatSlot, config: KiroCrewConfig, live: str | None
) -> tuple[str, ChatModelPick]:
    """The harness *slot*'s chat runs on, and what its Bot sets.

    *live* is its live session's harness. Without one it is the harness a new session
    starts on, resolved as turn admission resolves the chat's own turn. Reads files, so
    it runs off the event loop.
    """
    # circular import: both load the chat runner, which imports this package.
    from kiro_crew.dashboard.chat_handlers import configured_backend_for_session
    from kiro_crew.dashboard.chat_runner import _slot_backend_allocation_kwargs

    session_key = effective_session_key(slot)
    # First: it also publishes a Bot's worker, whose harness is then read below.
    bindings = resolve_session_agent_bindings(
        resolve_agent_bindings,
        config,
        session_key,
        slot.agent or None,
        slot.project or None,
        agent_kind=slot.agent_kind,
    )
    if live is not None:
        harness = live
    elif (picked := _slot_backend_allocation_kwargs(slot).get("backend_override")) is not None:
        # Not the session key alone: a local grant's chat runs on KAS whatever is configured.
        harness = resolve_selected_backend(picked)
    else:
        harness = configured_backend_for_session(session_key, config)
    # A harness that takes its effort at launch is given only a level picked in the
    # chat, never the Bot's: the provider factory keeps the main chat to the same rule.
    effort = config.crew_pinned_effort(None, bindings.resolved_alias)
    if launch_effort_supported(harness, effort):
        effort = ""
    return harness, ChatModelPick(normalize_agent_model(bindings.model), effort)
