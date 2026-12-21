"""A cron turn's agent spec hooks, on a backend whose harness never runs them.

kiro-cli runs an agent spec's ``hooks`` on every session. On KAS Crew fires them
in its place: a dashboard chat, a sub-agent, the task runner and a channel turn
already do, and a cron turn does through :class:`CronTurnHooks`, which is the
channel seam (:class:`kiro_crew.messaging.tool_hooks.ChannelTurnHooks`) for a turn
nobody watches:

* ``AgentSpawn`` on a new session, then ``UserPromptSubmit`` with the job's own
  prompt, into the prompt's ``[Hook context]`` block;
* the spec's ``PreToolUse`` on each permission request, first, on a turn whose
  backend never receives the spec (``TurnSpecHooks.gated``) and whose spec has
  one, with no Hooks-page hook beside it;
* ``Stop`` with the reply once the turn landed.

The Hooks page's hooks keep the role they have on a cron turn: none of them
runs here, and their PreToolUse stays the informational fire on each tool call. A cron claim re-projects a stale KAS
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


class CronTurnHooks:
    """One cron turn's agent spec hooks, as ``stream_and_collect(spec_hooks=...)`` asks them."""

    def __init__(self, provider: Any, hooks: ChannelTurnHooks, agent: str, *, fresh: bool) -> None:
        self._provider = provider
        self._hooks = hooks
        self.agent = agent
        self._fresh = fresh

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
            functools.partial(hook_projection_stale, project_hooks=False, store_hooks=False),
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

    @property
    def gated(self) -> bool:
        """Whether the spec's PreToolUse hooks gate this turn's permission requests."""
        from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE

        spec = self._hooks.spec
        return spec.gated and (
            spec.unreadable or any(h.event == HOOK_EVENT_PRE_TOOL_USE for h in spec.hooks)
        )

    async def refusal(self, event: Any) -> tuple[str, bool] | None:
        """Why the spec's PreToolUse hooks refuse *event*'s permission request, or ``None``.

        Returns ``(reason, policy_refused)``: *policy_refused* is True when a
        policy refused to run the hook that blocks, so it never ran. The spec's
        hooks alone, through an empty store, so a Hooks-page hook keeps the
        informational role it has on a cron turn. Governed under the turn's own
        session key.
        """
        from kiro_crew.hooks import ScriptHookStore, permission_pre_tool_block

        spec = self._hooks.spec
        if spec.unreadable:
            # deferred: tool_permission imports llm_helpers, which reaches the cron path.
            from kiro_crew.tool_permission import SPEC_HOOKS_UNREADABLE

            return spec.unreadable_reason or SPEC_HOOKS_UNREADABLE, False
        sid = getattr(self._provider, "session_id", "")
        refused: list[bool] = []
        reason = await permission_pre_tool_block(
            ScriptHookStore(load=False),
            spec.hooks,
            spec.cwd,
            str(getattr(event, "title", "") or ""),
            getattr(event, "tool_input", None),
            tool_identity=str(getattr(event, "tool_name", "") or ""),
            mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
            harness_tool_id=str(getattr(event, "harness_tool_id", "") or ""),
            session_key=self._hooks.turn.session_key,
            acp_session_id=sid if isinstance(sid, str) and sid else None,
            raw_tool_params=getattr(event, "raw_tool_params", None),
            on_policy_refused=lambda: refused.append(True),
        )
        return None if reason is None else (reason, bool(refused))

    async def observe(self, event: Any) -> None:
        """Re-read the spec after a mid-turn agent switch; a stale one ends the turn."""
        from kiro_crew.agent_sdk import CONTEXT_EVENT_AGENT_CHANGED

        if getattr(event, "kind", "") != CONTEXT_EVENT_AGENT_CHANGED:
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
