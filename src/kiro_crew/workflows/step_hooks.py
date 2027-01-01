"""The hook events a workflow step's agent turn fires beside its PreToolUse gate.

``stream_and_collect`` gates a step's tool calls and fires the Hooks page's
PreToolUse, and the caller fires the rest. A step is a turn like a chat's, so it
fires ``AgentSpawn`` on a new session, ``UserPromptSubmit`` with the step's prompt,
``PostToolUse`` on each call's result and ``Stop`` with its reply, for the Hooks
page's hooks and the step agent's own spec hooks, through
:class:`~kiro_crew.messaging.tool_hooks.ChannelTurnHooks`.

Every fire runs inside :func:`~kiro_crew.hook_event_governance.governed_as` for the
agent the session runs at that moment and the run's app, so the hook runner, just
before each hook runs, asks as on any fire (``deciding_agents``) and then the profiles
bound to that agent, that app and the surface of the session that launched the run,
where they name the row; any refusal refuses, so they only narrow.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Any, TypeVar

from kiro_crew.channel_spec_hooks import SessionSpecGate
from kiro_crew.hook_event_governance import governed_as, regovern
from kiro_crew.hook_output import keep_post_tool_input
from kiro_crew.messaging.script_hooks import ScriptHookTurn, with_hook_context
from kiro_crew.messaging.tool_hooks import ChannelTurnHooks

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


class StepTurnHooks:
    """``stream_and_collect(spec_hooks=...)`` for one step: the spec gate plus the other events."""

    def __init__(
        self,
        provider: Any,
        key: str,
        hooks: ChannelTurnHooks,
        context: list[str],
        *,
        agent: str = "",
        app: str = "",
        origin: str = "",
    ) -> None:
        self._provider = provider
        self._agent = agent
        self._app = app
        self._origin = origin
        self._context = context
        self._gate = SessionSpecGate(provider, key)
        self._hooks = hooks
        # A terminal result whose PostToolUse waits for the next event (``observe``).
        self._held: tuple[str, Any, ChannelTurnHooks, str] | None = None
        self.gated = self._gate.gated
        #: The assistant's own reply, before the executor adds its refusal lines;
        #: what ``Stop`` receives (``agent_pool._run_step`` sets it).
        self.reply = ""

    async def with_context(self, prompt: str) -> str:
        """*prompt* behind the context ``AgentSpawn`` and ``UserPromptSubmit`` returned."""
        return await with_hook_context(prompt, self._context)

    async def _governed(self, fire: Awaitable[_T]) -> _T:
        return await _as(self._provider, self._agent, self._app, fire, self._origin)

    @asynccontextmanager
    async def streaming(self) -> AsyncIterator[None]:
        """The block a step's turn streams in.

        The Hooks page's PreToolUse fires in it, judged as the step's agent and app.
        On the way out, a cancel or a timeout included, a result still held for its
        title gets its ``PostToolUse``: the tool ran, so its audit hook hears of it.
        """
        from kiro_crew.agent_sdk.spec_hooks import running_agent

        try:
            with governed_as(running_agent(self._provider, self._agent), self._app, self._origin):
                yield
        finally:
            try:
                await self._release()
            except Exception:
                logger.warning("workflow step hook observer failed", exc_info=True)

    async def refusal(self, event: Any) -> tuple[str, bool] | None:
        return await self._governed(self._gate.refusal(event))

    async def observe(self, event: Any) -> None:
        """Name each call and fire its ``PostToolUse``; a hook's failure never ends the turn."""
        from kiro_crew.agent_sdk.context import (
            CONTEXT_EVENT_AGENT_CHANGED,
            CONTEXT_EVENT_TOOL,
            CONTEXT_EVENT_TOOL_RESULT,
        )
        from kiro_crew.agent_sdk.drivers.acp_vocab import (
            EVENT_PERMISSION_REQUEST,
            EVENT_SUBAGENT_ACTIVITY,
            EVENT_TOOL_CALL_UPDATE,
        )

        kind = getattr(event, "kind", "")
        call_id = str(getattr(event, "tool_call_id", "") or "")
        try:
            held = self._held
            if held is not None and kind == EVENT_TOOL_CALL_UPDATE and call_id == held[0]:
                # The same frame's refinement comes right after its result: the result's
                # PostToolUse meets the title and, for a call with no earlier frame,
                # the arguments it names.
                self._retitle(event, held=True)
                if call_id not in held[2]._inputs:
                    keep_post_tool_input(held[2]._inputs, event)
                await self._release()
                return
            await self._release()
            if kind == CONTEXT_EVENT_TOOL:
                # ``stream_and_collect`` fires the Hooks page's PreToolUse itself.
                await self._hooks.on_tool_call(event, fire_pre=False)
            elif kind == EVENT_TOOL_CALL_UPDATE:
                self._retitle(event)
            elif kind == EVENT_PERMISSION_REQUEST:
                self._hooks.note_permission_request(event)
            elif kind == CONTEXT_EVENT_AGENT_CHANGED and not getattr(
                event, "runtime_global", False
            ):
                # An ownerless switch on a shared runtime is a co-tenant's, not this step's.
                await self._switch(event)
            elif kind == CONTEXT_EVENT_TOOL_RESULT and call_id:
                # Held for one event: the parser emits a frame's result before its title.
                # Kept with the hooks and agent it belongs to: a switch may come between.
                self._held = (call_id, event, self._hooks, self._agent)
            elif kind == EVENT_SUBAGENT_ACTIVITY:
                await self._governed(self._hooks.on_child_result(event))
        except Exception:
            logger.warning("workflow step hook observer failed", exc_info=True)

    def _retitle(self, event: Any, *, held: bool = False) -> None:
        """Keep a pending call's latest title, which its PostToolUse matcher meets.

        *held* is the refinement of the result being held, which may be the only
        frame that call ever had (a completion-only update), so it is kept either way.
        """
        call_id = str(getattr(event, "tool_call_id", "") or "")
        title = str(getattr(event, "title", "") or "").removeprefix("Running: ")
        hooks = self._held[2] if held and self._held is not None else self._hooks
        if call_id and title and (held or call_id in hooks._titles):
            hooks._titles[call_id] = title

    async def _release(self) -> None:
        """Fire the held result's ``PostToolUse``."""
        held, self._held = self._held, None
        if held is not None:
            _, event, hooks, agent = held
            with governed_as(agent, self._app, self._origin):
                await hooks.on_tool_result(event)

    async def _switch(self, event: Any) -> None:
        """Read the spec of the agent a mid-turn switch moved to, keeping the calls in flight."""
        from kiro_crew.agent_sdk.spec_hooks import running_agent, session_agent

        old = self._hooks
        self._agent = session_agent(self._provider, str(getattr(event, "text", "") or ""))
        # The stream's later fires (the Hooks page's PreToolUse) are the new agent's.
        regovern(running_agent(self._provider, self._agent), self._app)
        renewed = await ChannelTurnHooks.prepare(self._provider, self._agent, old.turn)
        # The calls the old agent started still end in this turn: keep their names.
        renewed._titles = old._titles
        renewed._named = old._named
        renewed._identity = old._identity
        renewed._inputs = old._inputs
        self._hooks = renewed

    async def stop(self, reply: str) -> None:
        """Fire ``Stop`` with *reply*, redacted as every other Stop hook's is."""
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        try:
            await self._release()
        except Exception:
            logger.warning("workflow step hook observer failed", exc_info=True)
        await self._governed(
            self._hooks.stop(redact_credentials(redact_exfiltration_urls(reply)[0])[0])
        )


async def _as(provider: Any, agent: str, app: str, fire: Awaitable[_T], origin: str = "") -> _T:
    """Await *fire* judged as the agent the session runs now, *app* and *origin*."""
    from kiro_crew.agent_sdk.spec_hooks import running_agent

    with governed_as(running_agent(provider, agent), app, origin):
        return await fire


async def open_step_hooks(
    provider: Any,
    key: str,
    agent: str,
    prompt: str,
    *,
    is_new: bool,
    app: str = "",
    origin: str = "",
) -> StepTurnHooks:
    """The hooks for one step turn; fires ``AgentSpawn`` and ``UserPromptSubmit`` now.

    *prompt* is the step's own prompt, which ``UserPromptSubmit`` receives.
    *agent* is the one the step runs (``""``: the session's), *app* the app whose run
    it belongs to (``""``: none), *origin* the session that launched the run
    (``""``: none), whose surface the worker key *key* does not name; each hook is
    judged as all three too (``hook_event_governance.governed_asks``).
    """
    from kiro_crew.agent_sdk.spec_hooks import running_agent

    agent = running_agent(provider, agent)
    hooks = await ChannelTurnHooks.prepare(provider, agent, ScriptHookTurn(key, prompt))
    context = await _as(provider, agent, app, hooks.prompt_context(is_new=is_new), origin)
    return StepTurnHooks(provider, key, hooks, context, agent=agent, app=app, origin=origin)
