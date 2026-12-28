"""A cron turn's agent spec hooks, on a backend whose harness never runs them.

kiro-cli runs an agent spec's ``hooks`` on every session. On KAS Crew fires them
in its place: a dashboard chat, a sub-agent, the task runner and a channel turn
already do, and a cron turn does through :class:`CronTurnHooks`, which is the
channel seam (:class:`kiro_crew.messaging.tool_hooks.ChannelTurnHooks`) for a turn
nobody watches:

* ``AgentSpawn`` on a new session, then ``UserPromptSubmit`` with the job's own
  prompt, into the prompt's ``[Hook context]`` block;
* ``PreToolUse`` on each permission request, first: the Hooks page's saved
  hooks on every backend, as a channel turn's gate runs them, and the spec's own
  on a turn whose backend never receives the spec (``TurnSpecHooks.gated``). A
  delivered deny (exit 2) refuses the call with its reason, and so does any other
  nonzero exit of a Hooks-page hook (a gate with no verdict), as on a channel
  turn; no approval is asked;
* ``Stop`` with the reply once the turn landed.

The Hooks page's hooks on the events that cannot refuse a call do not run here.
This turn owns the Hooks page's PreToolUse fire on a tool-call frame
(:attr:`CronTurnHooks.owns_pre_tool_fire`), so each hook runs once per call.
Where the spec is gated (KAS) every call a PreToolUse hook covers reaches the
gate, so the frame fires nothing. Elsewhere (claude, codex) the harness approves
some calls itself, so the frame fires them and keeps their verdict: a call that
then asks is refused when the frame's fire blocked it, and is judged again only
when its request tells the hooks more than the frame did. A cron claim re-projects a stale KAS
batch (:func:`kiro_crew.agent_sdk.spec_hooks.reproject_unattended_claim`). When
the session is still stale for the agent it runs (a PreToolUse hook added since
covers a call it auto-approves, a registered sub-agent target keeps a hook the
agent's own spec does not carry, or its spec cannot be read), the turn is refused
as a dashboard chat's is: two resets that did not cure it refuse the run before its prompt
(:func:`kiro_crew.agent_sdk.spec_hooks_reproject.stale_turn_refusal`), and a
mid-turn switch to such a batch ends the turn
(:func:`kiro_crew.agent_sdk.spec_hooks.stop_stale_switch`). Either way the run
fails with that reason, and the next claim re-projects the session.
"""

from __future__ import annotations

import functools
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.messaging.tool_hooks import ChannelTurnHooks

logger = logging.getLogger("kiro_crew.cron")


def _hook_facts(event: Any) -> tuple[Any, ...]:
    """What a PreToolUse hook is told about *event*'s call: its title, input and tool."""
    return (
        str(getattr(event, "title", "") or ""),
        getattr(event, "tool_input", None),
        getattr(event, "raw_tool_params", None),
        str(getattr(event, "tool_name", "") or ""),
        str(getattr(event, "mcp_server_name", "") or ""),
    )


class CronTurnHooks:
    """One cron turn's agent spec hooks, as ``stream_and_collect(spec_hooks=...)`` asks them."""

    def __init__(self, provider: Any, hooks: ChannelTurnHooks, agent: str, *, fresh: bool) -> None:
        self._provider = provider
        self._hooks = hooks
        self.agent = agent
        self._fresh = fresh
        # tool_call_id -> what the frame told the Hooks page's PreToolUse hooks, and
        # their verdict (None: allowed).
        self._frame_verdicts: dict[str, tuple[tuple[Any, ...], str | None]] = {}

    @classmethod
    async def prepare(
        cls, provider: Any, agent: str, session_key: str, prompt: str, *, fresh_session: bool
    ) -> CronTurnHooks:
        """The hooks for a turn on *provider* running *agent* (``""``: the session's).

        Raises :class:`~kiro_crew.agent_sdk.spec_hooks.StaleProjectionError` when the
        session is still stale for that agent, so the run is refused, not run unguarded.
        """
        from kiro_crew.agent_sdk.spec_hooks_reproject import stale_turn_refusal

        hooks, stale = await cls._build(provider, agent, session_key, prompt, fresh_session)
        if stale:
            raise stale_turn_refusal(hooks.agent)
        return hooks

    @classmethod
    async def _build(
        cls, provider: Any, agent: str, session_key: str, prompt: str, fresh_session: bool
    ) -> tuple[CronTurnHooks, bool]:
        """:meth:`prepare`'s hooks, and whether the session is stale for their agent."""
        # Deferred: the agent_sdk package reaches acp.client, which is still
        # initializing when the gateway loads the cron modules.
        from kiro_crew.agent_sdk.spec_hooks import hook_projection_stale, running_agent
        from kiro_crew.messaging.script_hooks import ScriptHookTurn
        from kiro_crew.messaging.tool_hooks import ChannelTurnHooks

        agent = running_agent(provider, agent)
        turn = ScriptHookTurn(session_key, prompt, store_hooks=False)
        # Cron is unchanged by a folder's project-hooks choice: its turn never
        # reads a KAS folder agent's own hooks; a user-level or crewmate spec's fire.
        hooks = await ChannelTurnHooks.prepare(provider, agent, turn, project_hooks=False)
        stale = await cls._stale(
            provider,
            agent,
            hooks.spec,
            # The Hooks page's PreToolUse hooks gate here too, so a batch that
            # auto-approves what only one of them covers is stale for this turn.
            functools.partial(hook_projection_stale, project_hooks=False),
        )
        return cls(provider, hooks, agent, fresh=fresh_session), stale

    @staticmethod
    async def _stale(provider: Any, agent: str, spec: Any, stale_check: Any) -> bool:
        # The same check the chat path asks (``refuse_stale_switch``), whatever the
        # spec holds: a mode with no hooks of its own is still stale when a
        # registered native target keeps one. The claim re-projected the batch for
        # every hook, so only a session still stale after it is refused here.
        if not spec.gated:
            return False
        if not await stale_check(provider, agent):
            return False
        logger.warning(
            "agent %r: its session's batch predates its PreToolUse hooks; "
            "the cron turn is refused",
            agent,
        )
        return True

    #: The PreToolUse hooks gate every permission request: the Hooks page's on
    #: every backend, as on a channel turn, so :meth:`refusal` is always asked.
    gated = True
    #: This turn fires the Hooks page's PreToolUse on a tool-call frame itself
    #: (:meth:`observe`), so ``stream_and_collect`` skips its own fire there.
    owns_pre_tool_fire = True

    async def _fire_on_frame(self, event: Any) -> None:
        """Run the Hooks page's PreToolUse on *event*'s tool-call frame, and keep its verdict.

        Only where the harness runs the spec's hooks (claude, codex): it approves
        some calls itself, so the frame is the only fire such a call gets. A call
        that then asks keeps this verdict at :meth:`refusal`: a deny here refuses it
        whatever its request says, and an allow stands only for a request that
        names the call as the frame did (title, input, tool); one that tells the
        hooks more (claude's ``Read File`` frame, then ``Read .env``) runs them again
        on what it says. On KAS every call a PreToolUse hook covers reaches the
        gate, so the gate alone runs them.
        """
        from kiro_crew.hooks import get_global_hook_store, permission_pre_tool_block

        call_id = str(getattr(event, "tool_call_id", "") or "")
        reason = await permission_pre_tool_block(
            get_global_hook_store(),
            [],
            None,
            str(getattr(event, "title", "") or ""),
            getattr(event, "tool_input", None),
            tool_identity=str(getattr(event, "tool_name", "") or ""),
            mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
            session_key=self._hooks.turn.session_key,
            raw_tool_params=getattr(event, "raw_tool_params", None),
        )
        if reason is not None:
            logger.info("cron PreToolUse hook blocked a call on its tool-call frame: %s", reason)
        if call_id:
            # Turn-local, bounded by the turn's tool calls; a call that asks pops it.
            self._frame_verdicts[call_id] = (_hook_facts(event), reason)

    async def refusal(self, event: Any) -> tuple[str, bool] | None:
        """Why the spec's PreToolUse hooks refuse *event*'s permission request, or ``None``.

        Returns ``(reason, policy_refused)``: *policy_refused* is True when a
        policy refused to run the hook that blocks, so it never ran. The Hooks
        page's saved hooks and the spec's run together, as on a channel turn
        (``ChannelTurnHooks.pre_tool_refusal``); with no store registered in this
        process the saved hooks are read from disk, and unreadable ones block.
        Governed under the turn's own session key.
        """
        from kiro_crew.hooks import (
            ScriptHookStore,
            get_global_hook_store,
            permission_pre_tool_block,
        )

        spec = self._hooks.spec
        if spec.unreadable:
            # deferred: tool_permission imports llm_helpers, which reaches the cron path.
            from kiro_crew.tool_permission import SPEC_HOOKS_UNREADABLE

            return spec.unreadable_reason or SPEC_HOOKS_UNREADABLE, False
        sid = getattr(self._provider, "session_id", "")
        refused: list[bool] = []
        # The spec's own gate only where Crew fires them; elsewhere the harness does.
        gate_hooks = spec.hooks if spec.gated else []
        call_id = str(getattr(event, "tool_call_id", "") or "")
        store: Any = get_global_hook_store()
        if call_id in self._frame_verdicts:
            # The Hooks page's hooks already ran on this call's frame (``_fire_on_frame``).
            facts, framed = self._frame_verdicts.pop(call_id)
            if framed is not None:
                return framed, False
            if facts == _hook_facts(event):
                # Nothing new to judge: they allowed this very call.
                if not gate_hooks:
                    return None
                store = ScriptHookStore(load=False)
        reason = await permission_pre_tool_block(
            store,
            gate_hooks,
            spec.cwd,
            str(getattr(event, "title", "") or ""),
            getattr(event, "tool_input", None),
            tool_identity=str(getattr(event, "tool_name", "") or ""),
            mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
            harness_tool_id=str(getattr(event, "harness_tool_id", "") or ""),
            session_key=self._hooks.turn.session_key,
            acp_session_id=sid if gate_hooks and isinstance(sid, str) and sid else None,
            raw_tool_params=getattr(event, "raw_tool_params", None),
            on_policy_refused=lambda: refused.append(True),
        )
        return None if reason is None else (reason, bool(refused))

    async def observe(self, event: Any) -> None:
        """Fire a tool-call frame's PreToolUse where the gate does not run it, and
        re-read the spec after a mid-turn agent switch; a stale one ends the turn."""
        from kiro_crew.agent_sdk import CONTEXT_EVENT_AGENT_CHANGED
        from kiro_crew.agent_sdk import CONTEXT_EVENT_TOOL as EVENT_TOOL_CALL

        kind = getattr(event, "kind", "")
        if kind == EVENT_TOOL_CALL:
            if not self._hooks.spec.gated:
                await self._fire_on_frame(event)
            return
        if kind != CONTEXT_EVENT_AGENT_CHANGED:
            return
        from kiro_crew.agent_sdk.spec_hooks import session_agent, stop_stale_switch

        turn = self._hooks.turn
        agent = session_agent(self._provider, str(getattr(event, "text", "") or ""))
        switched, stale = await CronTurnHooks._build(
            self._provider, agent, turn.session_key, turn.prompt, False
        )
        if stale:
            await stop_stale_switch(self._provider, switched.agent)
        self._hooks, self.agent = switched._hooks, switched.agent

    async def prompt_context(self) -> list[str]:
        return await self._hooks.prompt_context(is_new=self._fresh)

    async def stop(self, reply: str) -> None:
        """Fire ``Stop`` with *reply*, redacted as the dashboard's Stop hook gets it."""
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        await self._hooks.stop(redact_credentials(redact_exfiltration_urls(reply)[0])[0])

    def notices(self) -> str:
        """The notices this turn's result leads with, or ``""``."""
        from kiro_crew.agent_sdk.spec_hooks import spec_keys_notice

        lost = self._hooks.spec.lost
        return spec_keys_notice(self.agent, list(lost)) if lost else ""
