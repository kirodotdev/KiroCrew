"""A workflow agent step's chat lifecycle hooks, as a sub-agent's turn fires them.

A ``ctx.agent()`` step runs through ``stream_and_collect`` with nobody watching, on
both executors (``agent_exec`` and ``agent_pool._run_step``). :class:`StepTurnHooks`
is the ``spec_hooks`` that turn is handed, and fires, for the Hooks page's hooks and
the step agent's own spec hooks alike, under the step's session key:

* ``AgentSpawn`` on a new session, then ``UserPromptSubmit`` with the step's own
  prompt (before its memory scope built context into it), into the prompt's
  ``[Hook context]`` block (:meth:`StepTurnHooks.open`);
* the spec's ``PreToolUse`` on each permission request, through
  :class:`~kiro_crew.channel_spec_hooks.SessionSpecGate`, unchanged; the Hooks
  page's informational ``PreToolUse`` stays ``stream_and_collect``'s own fire;
* ``PostToolUse`` on each call's terminal result
  (:class:`~kiro_crew.messaging.tool_hooks.ChannelTurnHooks`);
* ``Stop`` with the step's reply once the turn landed (``StepStopWatch.landed``).

On a backend whose harness runs the spec's hooks itself, the spec read is empty and
only the Hooks page's hooks fire here. A step of an app's run, or of an agent with a
profile of its own, fires none of these when that profile turns
``capabilities.script_hooks`` off, as the tool gate judges the step's calls under it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew import hooks as hooks_mod
from kiro_crew.agent_sdk import CONTEXT_EVENT_AGENT_CHANGED
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    EVENT_PERMISSION_REQUEST,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
)
from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
from kiro_crew.channel_spec_hooks import SessionSpecGate, turn_spec
from kiro_crew.messaging.script_hooks import ScriptHookTurn, with_hook_context
from kiro_crew.messaging.tool_hooks import ChannelTurnHooks


class StepTurnHooks:
    """One step turn's hooks, as ``stream_and_collect(spec_hooks=...)`` asks them."""

    def __init__(
        self, provider: Any, key: str, hooks: ChannelTurnHooks, *, off: bool = False
    ) -> None:
        self._provider = provider
        self._gate = SessionSpecGate(provider, key)
        self._hooks = hooks
        self._off = off
        self.gated = self._gate.gated

    @classmethod
    async def open(
        cls,
        provider: Any,
        key: str,
        prompt: Any,
        *,
        is_new: bool,
        request: Any = None,
        app: str = "",
        agent: str = "",
    ) -> tuple[StepTurnHooks, Any]:
        """The hooks of a step turn on *provider* under *key*, and the prompt to send.

        Fires ``AgentSpawn`` when *is_new*, then ``UserPromptSubmit`` with *request*,
        the step's own prompt before any context was built into *prompt* (it
        defaults to *prompt*); their output goes in front of *prompt*. *app* and
        *agent* are the run's app and the step's agent, whose profile the tool gate
        judges the step under; when it turns script hooks off, nothing fires.
        """
        text = prompt if request is None else request
        off = bool(app or agent) and (
            await asyncio.to_thread(
                hooks_mod._script_hooks_capability_denied, key, app=app, agent=agent
            )
            is not None
        )
        hooks = cls(provider, key, await cls._read(provider, key, text, off=off), off=off)
        injected = await hooks._hooks.prompt_context(is_new=is_new)
        return hooks, await with_hook_context(prompt, injected)

    @staticmethod
    async def _read(provider: Any, key: str, prompt: Any, *, off: bool) -> ChannelTurnHooks:
        if off:
            # No store and no spec hook: every fire below finds nothing to run.
            silent = ScriptHookTurn(key, str(prompt), store_hooks=False)
            return ChannelTurnHooks(provider, silent, TurnSpecHooks([], None, False, False))
        # The spec the gate reads too: the agent the live session runs.
        turn = ScriptHookTurn(key, str(prompt))
        return ChannelTurnHooks(provider, turn, await turn_spec(provider, ""))

    async def refusal(self, event: Any) -> tuple[str, bool] | None:
        return await self._gate.refusal(event)

    async def observe(self, event: Any) -> None:
        """Note each call's names, and fire ``PostToolUse`` on its terminal result."""
        kind = getattr(event, "kind", "")
        if kind == EVENT_TOOL_CALL:
            self._hooks.note_tool_call(event)
        elif kind == EVENT_PERMISSION_REQUEST:
            self._hooks.note_permission_request(event)
        elif kind == EVENT_TOOL_RESULT:
            await self._hooks.on_tool_result(event)
        elif kind == EVENT_SUBAGENT_ACTIVITY:
            await self._hooks.on_child_result(event)
        elif kind == CONTEXT_EVENT_AGENT_CHANGED:
            # The switched-to agent's hooks fire for the turn's later events.
            turn = self._hooks.turn
            self._hooks = await self._read(
                self._provider, turn.session_key, turn.prompt, off=self._off
            )

    async def stop(self, landed: bool, reply: str) -> None:
        """Fire ``Stop`` with *reply* (already redacted) when the turn *landed*.

        *landed* is ``StepStopWatch.landed()``: the rule that lets the step's text
        be its result.
        """
        if landed:
            await self._hooks.stop(reply)
