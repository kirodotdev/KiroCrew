"""Agent Turn SDK -- one gated agent turn on a session the app owns.

An app that drives background agents (a meeting's note taker, a one-line
translation) needs three things from the gateway: its shared session manager, the
PreToolUse gate every other turn passes through, and Shared Crew fair admission.
Each is private to the gateway. This SDK is the one public door to all three, and
it fixes the parts an app must not choose:

* **Identity.** Every turn carries ``app=<this app>``, so the gate resolves
  ``POLICY ∩ PROFILE`` with this app's profile. The app passes no app name, so it
  cannot borrow another app's (looser) profile.
* **Approval.** :meth:`AgentTurnSDK.run` approves tools only through the hook
  gate (``HOOK_BASED``); :meth:`AgentTurnSDK.run_oneshot` rejects every tool
  (``REJECT_ALL``). No method takes an approval policy, so an app cannot ask for
  auto-approval. A call the gate neither denies nor grants goes to the owner's
  approval prompt, the one cron jobs use (:func:`set_turn_approver`), never to
  the caller-less default approve; under the gateway's ``auto`` approval mode that
  prompt approves it without asking, as a channel turn's does, but only when the
  session runs one of the app's own agents (``<app>--<agent>.json``). That is
  judged once, when the SDK starts the session; a reused session keeps the
  verdict, and one the SDK did not start in this process is not own. On a
  backend where Crew fires the agent spec's own ``hooks``, its PreToolUse hooks
  are asked before all of that (:class:`kiro_crew.channel_spec_hooks.SessionSpecGate`).
* **Admission.** Every turn is admitted as Crew automation
  (``OperationKind.BACKGROUND``); a refusal raises ``TurnRefused`` and the work
  never runs. A one-shot made ``on_behalf_of`` a request is charged to the person
  who made that request instead, read from the request by the gateway's own rule.
* **One agent identity.** Every turn resolves its agent to one name (no agent
  means today's default template), asks ``capabilities.spawn`` under
  ``app=<this app>`` the two questions every other spawn entrypoint asks (is
  spawning on for this app, is that agent in its ``agents`` scope), and opens the
  session BY that name, so the agent that starts is the agent asked about. A
  refusal raises :class:`AgentTurnRefused` before any session is acquired. Once
  the session is held, the agent the turn carries is read back from the session
  manager's own record, on every path: a reused session answers with the agent it
  started as, which is asked about again when it differs, and a session whose
  record names no agent is refused. The hook gate is handed that recorded agent,
  so the ceiling, the process and the gate's profile never name different agents.
* **Session keys.** A key must be ``<app>-<id>``, where *id* is 1 to 400 of
  ``A-Z a-z 0-9 . _ -``. Any other key is refused with :class:`ValueError` before
  the session manager is touched, so an app cannot address a person's chat slot
  or a core session. The separator is a plain ``-``, so an app named ``x`` can
  still spell a key of an app named ``x-y``; the SDK is not a boundary against
  the app's own in-gateway Python, which could reach the manager anyway.

Present on ``ctx.turns`` only when the manifest declares
``permissions.agentTurns``. The session manager and the gate are looked up on
every call, so a context built before the gateway's state is ready still works
once it is.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import Awaitable
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: Seconds :meth:`AgentTurnSDK.run` waits for the provider to acknowledge a
#: cancellation before it resets the session instead.
DEFAULT_CANCEL_ACK_SECS = 5.0

#: The part of a session key after ``<app>-``.
_KEY_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,400}")
#: The middle part of a one-shot key, ``<app>-<label>-<hex>``.
_ONESHOT_LABEL_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
#: The tool-less, cheaper agent a one-shot turn runs on (``tools: []``).
_ONESHOT_AGENT = "kirocrew-lite"


class AgentTurnRefused(PermissionError):
    """The app's ``capabilities.spawn`` ceiling refuses the agent this turn runs."""


#: The gateway's approval prompt for app turns: called with the app's name and
#: whether the turn runs one of that app's own agents (``own_agent``), it returns
#: the ``on_tool_approval`` callback the turn asks. ``None`` until a gateway
#: registers one (a bare test application).
_turn_approver: Callable[..., Any] | None = None


def set_turn_approver(factory: Callable[..., Any] | None) -> None:
    """Register the gateway's approval prompt for every app turn (``None`` clears it).

    Without one, a call the hook gate neither denies nor grants is refused; with
    one it asks the owner, as a cron job's call does. *factory* is called as
    ``factory(app, own_agent=...)``.
    """
    global _turn_approver
    _turn_approver = factory


#: Whether a session runs one of its app's own agents, judged once when this SDK
#: created the session: session key -> (app, recorded agent, verdict). The spec
#: file a live session loaded does not change when the owner re-pins the name
#: later, so a reused session keeps the verdict from its start. A key with no
#: entry (a session this process did not start through the SDK) is not own.
#: shortcut: an entry is dropped only when the SDK resets the session; a session
#: closed elsewhere leaves a small stale entry that its next new start replaces.
_own_agent_by_session: dict[str, tuple[str, str, bool]] = {}


def _recorded_own_agent(key: str, app: str, agent: str) -> bool:
    """The verdict stored for session *key*, or False when none matches *app* and *agent*."""
    entry = _own_agent_by_session.get(key)
    return entry is not None and entry[:2] == (app, agent) and entry[2]


def _approver_for(app: str, *, own_agent: bool) -> Any:
    factory = _turn_approver
    return factory(app, own_agent=own_agent) if factory is not None else None


def _is_own_agent(app: str, agent: str) -> bool:
    """Whether *agent* is one of *app*'s own agents. Blocking; fails closed.

    Asks ``session_agent_spec_path`` for the file a session of *agent* will load.
    That resolver reads the mate conductor and worker from the crewmate folder,
    follows ``agent.spec_pins``, refuses links, and raises when two files claim
    the name with no pin or the pin is broken. The agent is the app's own only
    when that file sits directly in the user agents folder and is named
    ``<app>--<agent>.json``, the name the app bridge writes. No file, any other
    file, and any error are not own.
    """
    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.apps.bridges import _namespace, _safe_link_name
    from kiro_crew.config.paths import kiro_agents_dir

    try:
        path = session_agent_spec_path(agent)
        if path is None:
            return False
        return (
            path.parent.resolve() == kiro_agents_dir().resolve()
            and path.name == _safe_link_name(_namespace(app, agent)) + ".json"
        )
    except Exception:
        logger.warning("%s: agent spec unresolved; app turn is not own-agent", app, exc_info=True)
        return False


#: Why a Bot's turn an app drives may not start or drive another session.
_DELEGATION_REFUSED = (
    "A Bot's turn that an app runs cannot start or drive another session: that session "
    "would run outside the app's governance."
)
#: The audit code of that refusal (``app_member_turn`` / ``denied``).
DELEGATION_REFUSED = "delegation_refused"
#: Kiro Crew's own tools, beside its sub-agent tools, that start or drive another session:
#: a sub-agent steered, a task or a workflow started, a job scheduled to run later.
_DELEGATING_CORE_TOOLS = frozenset(
    {"spawn_steer", "task_run", "workflow_run", "workflow_rerun_subtree", "cron_add"}
)


def delegation_refused(tool_name: str, call: dict[str, Any]) -> str:
    """What *tool_name* with gate kwargs *call* would start or drive, or ``""``.

    Every tool of the session control a Bot's thread mounts
    (``members.MEMBER_DISPATCH_SERVER``), Kiro Crew's own sub-agent, task, workflow and
    scheduling tools (``tool_silence.CORE_SUBAGENT_TOOLS`` and
    :data:`_DELEGATING_CORE_TOOLS` on ``kirocrew-core``), an engine sub-agent spawn
    (``spawn_target``) and a harness's own sub-agent tool
    (``tool_silence.HARNESS_SUBAGENT_TOOLS``). Read from the call's identity and from its
    title alike, so either names it.
    """
    from kiro_crew.acp.tool_silence import (
        CORE_SUBAGENT_TOOLS,
        HARNESS_SUBAGENT_TOOLS,
        _bare_tool_name,
    )
    from kiro_crew.members import MEMBER_DISPATCH_SERVER
    from kiro_crew.session_directive import CORE_MCP_SERVER

    server = str(call.get("mcp_server_name") or "")
    names = {
        _bare_tool_name(n)
        for n in (str(call.get("mcp_tool_name") or ""), str(tool_name or ""))
        if n
    }
    if server == MEMBER_DISPATCH_SERVER or MEMBER_DISPATCH_SERVER in str(tool_name or ""):
        return "session control"
    core = CORE_SUBAGENT_TOOLS | _DELEGATING_CORE_TOOLS
    if server in ("", CORE_MCP_SERVER) and names & core:
        return sorted(names & core)[0]
    if call.get("spawn_target"):
        return "sub-agent"
    if names & HARNESS_SUBAGENT_TOOLS or call.get("harness_builtin_tool") in HARNESS_SUBAGENT_TOOLS:
        return "sub-agent"
    return ""


def _audit_delegation_refused(app: str, what: str, session_key: str) -> None:
    """The refusal's Security Event Log row, under the app. Best effort."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app}",
            operation="app_member_turn",
            outcome="denied",
            source="app_context",
            resources=f"session={session_key} delegation={what}",
            error=DELEGATION_REFUSED,
        )
    except Exception:  # noqa: BLE001 - the refusal stands whether or not it is logged
        logger.debug("app member delegation audit failed", exc_info=True)


class _BotAndAgentGate:
    """The hook gate a Bot's turn is judged by: the stricter answer under its two names.

    A Bot's turn runs an agent (the conductor every Bot chats on) under the Bot's own
    name, and the operator may bind a profile to either. The gateway's own gate is
    asked under both, and the stricter verdict holds: a deny under either name denies,
    and a call is approved without asking only when both names approve it; otherwise it
    asks. So neither the name an app gives its Bot nor the agent it runs can loosen what
    the other is held to. Every other attribute is the gateway's hook manager, unchanged.

    It is built for one turn ``ctx.members.run`` runs, and that turn is the app's, so it
    starts and drives no other session: a call :func:`delegation_refused` names is
    refused before the gate is asked, with a ``delegation_refused`` row under the app,
    since that session would run outside the app's governance. Nothing is recorded on
    the Bot's thread, so the person's own turns there dispatch as before.
    """

    __slots__ = ("_hooks", "_bot", "_agent", "_app")

    def __init__(self, hooks: Any, bot: str, agent: str, app: str) -> None:
        self._hooks = hooks
        self._bot = bot
        self._agent = agent
        self._app = app

    def __getattr__(self, name: str) -> Any:
        return getattr(self._hooks, name)

    def on_tool_call(self, tool_name: str, **kwargs: Any) -> Any:
        from kiro_crew.hooks import TOOL_AUTO_APPROVE, TOOL_DENY, ToolHookResult

        what = delegation_refused(tool_name, kwargs)
        if what:
            _audit_delegation_refused(self._app, what, str(kwargs.get("session_key") or ""))
            return ToolHookResult.deny_policy(_DELEGATION_REFUSED)
        verdicts = []
        for agent in (self._bot, self._agent):
            verdict = self._hooks.on_tool_call(tool_name, **{**kwargs, "agent": agent})
            if verdict.action == TOOL_DENY:
                return verdict
            verdicts.append(verdict)
        asks = [v for v in verdicts if v.action != TOOL_AUTO_APPROVE]
        return asks[0] if asks else verdicts[0]


async def _refuse_unsettled(_event: Any) -> bool:
    """The approver of a turn with no gateway prompt: a call nobody can ask about is refused."""
    return False


def _default_agent() -> str:
    """The agent a session created with no agent starts as, as kiro-cli declares it.

    Called off the event loop: :func:`dispatch_kiro_agent` reads the materialized
    snapshot and only warms a cold one off-loop.
    """
    from kiro_crew.config.loader import KiroCrewConfig, default_template, dispatch_kiro_agent

    return dispatch_kiro_agent(default_template(KiroCrewConfig.load()))


def _spawn_denial(key: str, agent: str, app: str) -> tuple[str, str | None]:
    """The agent asked about for *agent*, and why ``capabilities.spawn`` refuses it.

    The denial is None when the ceiling permits. Blocking (a config load for an
    empty *agent*); run it in a thread. Fails closed: a default agent that cannot
    be resolved is a refusal, and ``_vet_spawn_governance`` already denies on an
    evaluation error.
    """
    from kiro_crew.subagent import _vet_spawn_governance

    try:
        policy_agent = agent or _default_agent()
    except Exception:
        logger.warning("%s: default agent unresolvable; refusing the turn", app, exc_info=True)
        return "", "the default agent could not be resolved for the spawn policy"
    if not policy_agent:
        return "", "the default agent could not be resolved for the spawn policy"
    return policy_agent, _vet_spawn_governance(key, policy_agent, app=app)


def _charge_for(request: Any) -> tuple[str, dict[str, Any]]:
    """The admission budget and session-open keywords of a one-shot made for *request*.

    ``("", {})`` for ``None``: the turn is Crew automation and opens at the default
    background priority. Otherwise the budget of the person who made *request* and
    the start priority the dashboard gives it, both read from the request by the
    gateway's own rules, so an app cannot charge another person or claim a priority
    the request does not carry. Anything but an aiohttp request is ``TypeError``.
    """
    if request is None:
        return "", {}
    # Call-time imports: this module stays aiohttp-free to import.
    from aiohttp import web

    if not isinstance(request, web.Request):
        raise TypeError("on_behalf_of must be the aiohttp request the app's route is answering")
    from kiro_crew.dashboard.request_priority import owner_start_priority
    from kiro_crew.shared_crew.admission_gate import actor_budget

    return actor_budget(request), {"start_priority": owner_start_priority(request)}


def _state_attr(http_app: Any, name: str) -> Any:
    getter = getattr(http_app, "get", None)
    state = getter("state") if callable(getter) else None
    return getattr(state, name, None) if state is not None else None


def _hooks_of(http_app: Any) -> Any:
    builder = _state_attr(http_app, "context_builder")
    return getattr(builder, "hooks", None) if builder is not None else None


class AgentTurnSDK:
    """Run agent turns for one app, on sessions under that app's own key prefix."""

    __slots__ = ("_app", "_sessions", "_hooks")

    def __init__(
        self,
        app_name: str,
        sessions: Callable[[], Any],
        hooks: Callable[[], Any] = lambda: None,
    ) -> None:
        """*sessions* and *hooks* return the gateway's session manager and hook manager.

        The hook manager may be ``None`` (a bare test application); the turn then
        keeps the always-enforced deny checks of ``stream_and_collect``, and every
        other call goes to the approver.
        """
        if not isinstance(app_name, str) or not app_name:
            raise ValueError("an agent turn SDK needs the app's name")
        self._app = app_name
        self._sessions = sessions
        self._hooks = hooks

    @classmethod
    def for_http_app(cls, app_name: str, http_app: Any) -> AgentTurnSDK:
        """An SDK that reads the managers off the gateway Application's state."""
        return cls(
            app_name,
            lambda: _state_attr(http_app, "sessions"),
            lambda: _hooks_of(http_app),
        )

    @property
    def app_name(self) -> str:
        return self._app

    def check_key(self, key: object) -> str:
        """*key* when it is one of this app's session keys; else :class:`ValueError`."""
        prefix = f"{self._app}-"
        if (
            isinstance(key, str)
            and key.startswith(prefix)
            and _KEY_ID_RE.fullmatch(key[len(prefix) :])
        ):
            return key
        raise ValueError(f"session key {key!r} is not a {self._app!r} key ({prefix}<id>)")

    def _refuse(self, agent: str, denial: str) -> AgentTurnRefused:
        from kiro_crew.apps.spawn_sdk import _audit_spawn_denied

        _audit_spawn_denied(self._app, agent, denial, tool_name="agent_turn")
        return AgentTurnRefused(
            f"agent turn for app {self._app!r} refused by spawn policy: {denial}"
        )

    async def _require_spawn_permit(self, key: str, agent: str) -> str:
        """The agent asked about for *agent* (``""``: the default), once the ceiling permits it.

        Raises :class:`AgentTurnRefused` when it does not.
        """
        policy_agent, denial = await asyncio.to_thread(_spawn_denial, key, agent, self._app)
        if denial:
            raise self._refuse(agent, denial)
        return policy_agent

    async def _require_recorded_agent(self, sessions: Any, key: str, asked: str) -> str:
        """The agent the held session *key* runs, by the manager's record, once permitted.

        *asked* is the agent already permitted and passed to ``get_or_create``. A
        session the call reused may run another; it is asked about in turn. A
        session whose record names no agent is refused: what it runs cannot be asked.
        """
        get_agent = getattr(sessions, "get_agent", None)
        running = get_agent(key) if callable(get_agent) else ""
        if not isinstance(running, str) or not running:
            raise self._refuse("", "the agent this session runs is not recorded")
        if running != asked:
            await self._require_spawn_permit(key, running)
        return running

    def _manager(self) -> Any:
        sessions = self._sessions()
        if sessions is None:
            raise RuntimeError("session manager unavailable")
        return sessions

    def has_session(self, key: str) -> bool:
        """Whether a live session exists for *key*, one of this app's keys."""
        sessions = self._sessions()
        return bool(sessions is not None and sessions.has_session(self.check_key(key)))

    async def run(
        self,
        key: str,
        text: str,
        *,
        agent: str = "",
        timeout_secs: float | None = None,
        cancel_ack_secs: float = DEFAULT_CANCEL_ACK_SECS,
    ) -> str:
        """Send *text* to the session *key* and return the reply.

        The session is created on first use and kept: each call adds to the same
        conversation, and the turn lease is released, never the session. *agent*
        is the agent a new session starts as (``""`` for today's default, resolved
        to its name before the session opens). Tools are approved only by the
        hook gate, under this app's identity and the agent the session manager
        records for the session: a reused session's own agent, never *agent*. A
        directive only a person's turn may issue (``set_project``, ...) is refused,
        and its refusal leads the reply.

        Session acquisition is outside *timeout_secs*: a cold start cancelled
        half way would leave a session that never received the first message.
        When the budget runs out, or the caller is cancelled, the provider is
        asked to cancel (waiting *cancel_ack_secs* for its acknowledgement) and
        the session is reset when it does not acknowledge. Raises on failure,
        :class:`AgentTurnRefused` for the spawn ceiling, ``asyncio.TimeoutError``
        for the budget and ``TurnRefused`` for admission.
        """
        key = self.check_key(key)
        return await self._run_turn(
            key,
            text,
            agent=agent,
            timeout_secs=timeout_secs,
            cancel_ack_secs=cancel_ack_secs,
        )

    async def _run_turn(
        self,
        key: str,
        text: str,
        *,
        agent: str,
        timeout_secs: float | None,
        cancel_ack_secs: float,
        crew_agent: str = "",
        before_open: Callable[[], Awaitable[None]] | None = None,
        verify_open: Callable[[Any], Awaitable[None]] | None = None,
    ) -> str:
        """:meth:`run`'s turn on the checked *key*, and the turn ``ctx.members`` runs a Bot on.

        ``ctx.members`` passes the Bot's own thread key, which :meth:`check_key` never
        admits, so no app reaches it through :meth:`run`. *crew_agent* opens the session
        as that Bot (``get_or_create(crew_agent=...)``), and the hook gate judges the
        turn's calls under both that name and the agent the session runs
        (:class:`_BotAndAgentGate`), the stricter answer winning. *before_open* is
        awaited once the spawn ceiling permits the agent and before the session is
        acquired, so a refusal there acquires nothing; *verify_open* is awaited with the
        session manager once the session is held, and a refusal there releases it.
        :meth:`run` passes none of them: an app reaches a Bot only through
        ``apps/app_members_sdk.py``, which checks that the Bot is the app's own.
        """
        sessions = self._manager()
        asked = await self._require_spawn_permit(key, agent)
        if before_open is not None:
            await before_open()
        # A Bot's session names the Bot it runs as, and nothing else: never a priority.
        member = {"crew_agent": crew_agent} if crew_agent else {}
        # ``owning_app`` is the app the gate below judges this session's calls
        # under, so the session's own governance reads (its KAS projection among
        # them) judge under the same app.
        provider, is_new, _resumed = await sessions.get_or_create(
            key, agent=asked, owning_app=self._app, **member
        )
        try:
            if verify_open is not None:
                await verify_open(sessions)
            running = await self._require_recorded_agent(sessions, key, asked)
            # Only a turn on one of the app's own agents may follow the gateway's
            # ``auto`` mode: the host default agent or another app's agent asked
            # by an app is the escalation ``ctx.spawn`` refuses, so it is asked.
            # The file is judged when the session starts, the moment it loads that
            # file; a reused session keeps that verdict, because a later re-pin
            # does not change what it runs. Inside this guard, so a cancel during
            # the read releases the lease.
            if is_new:
                own_agent = await asyncio.to_thread(_is_own_agent, self._app, running)
                _own_agent_by_session[key] = (self._app, running, own_agent)
            else:
                own_agent = _recorded_own_agent(key, self._app, running)
        except BaseException:
            sessions.release(key)
            raise
        app = self._app
        hooks = self._hooks()
        approver = _approver_for(app, own_agent=own_agent) or _refuse_unsettled
        # A Bot's calls are judged under its own name AND the agent it runs, the
        # stricter answer winning, so a profile bound to either holds, and the app's turn
        # starts no other session; every other turn is judged as the agent it runs.
        gate_agent = crew_agent or running
        if crew_agent and hooks is not None:
            hooks = _BotAndAgentGate(hooks, crew_agent, running, app)

        async def _stream_turn() -> str:
            from kiro_crew.channel_spec_hooks import SessionSpecGate
            from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser
            from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
            from kiro_crew.session_directive import strip_quoted_markers

            # An app turn is not a person's, and no session applier reads its
            # stream: a person-only directive it calls is refused out loud.
            refusals: list[str] = []
            reply = await stream_and_collect(
                provider,
                text,
                approval_policy=ToolApprovalPolicy.HOOK_BASED,
                hooks=hooks,
                session_key=key,
                agent=gate_agent,
                app=app,
                on_tool_approval=approver,
                on_event=person_only_directive_refuser(key, refusals),
                # The session agent's own spec PreToolUse hooks, asked first.
                spec_hooks=SessionSpecGate(provider, key),
            )
            # A directive tool result the reply quotes is protocol, not reply text.
            return "\n\n".join([*refusals, strip_quoted_markers(reply)])

        from kiro_crew.shared_crew.admission import OperationKind
        from kiro_crew.shared_crew.turn_gate import run_admitted_or_raise

        turn_task = asyncio.create_task(
            run_admitted_or_raise(
                _stream_turn(),
                session_key=key,
                text=text,
                automation=True,
                operation=OperationKind.BACKGROUND,
            )
        )
        try:
            if timeout_secs is None:
                return await asyncio.shield(turn_task)
            # Keep consuming ACP's terminal response while cancel() waits for it.
            # Unwinding the consumer first marks the turn done and makes cancel()
            # return no_turn without sending the native session/cancel.
            return await asyncio.wait_for(asyncio.shield(turn_task), timeout=timeout_secs)
        except asyncio.TimeoutError:
            if timeout_secs is None:
                # A provider-originated TimeoutError on an ordinary turn is a regular
                # failure. Only an explicit caller budget asks for native cancellation.
                raise
            await self._cancel_or_reset(provider, sessions, key, cancel_ack_secs)
            raise asyncio.TimeoutError(f"agent turn exceeded {timeout_secs:.0f}s") from None
        except asyncio.CancelledError:
            # A caller can cancel an otherwise unbounded turn. Keep the consumer
            # alive until native cancellation is requested, as on the budget path.
            await self._cancel_or_reset(provider, sessions, key, cancel_ack_secs)
            raise
        finally:
            # After the acknowledgement window, retire any remaining consumer before
            # releasing its turn lease, including when the caller itself was cancelled.
            if not turn_task.done():
                turn_task.cancel()
            await asyncio.gather(turn_task, return_exceptions=True)
            try:
                sessions.release(key)
            except Exception:
                logger.debug("%s: session release failed for %s", app, key, exc_info=True)

    async def _cancel_or_reset(
        self, provider: Any, sessions: Any, key: str, cancel_ack_secs: float
    ) -> None:
        """Cancel the live provider turn, resetting its session unless acknowledged."""
        cancel_outcome = "error"
        try:
            cancel_outcome = await provider.cancel(wait_ack_timeout=cancel_ack_secs)
        except Exception:
            logger.debug("%s: agent turn cancellation failed for %s", self._app, key, exc_info=True)
        if cancel_outcome != "acked":
            try:
                await sessions.reset(key)
            except Exception:
                logger.warning(
                    "%s: could not reset unacknowledged agent turn %s",
                    self._app,
                    key,
                    exc_info=True,
                )
            # The next turn starts a new session, which is judged again then.
            _own_agent_by_session.pop(key, None)

    async def run_oneshot(
        self, prompt: str, *, label: str = "oneshot", on_behalf_of: Any = None
    ) -> str:
        """One tool-less model call in a throwaway session; the raw reply.

        The session ``<app>-<label>-<random hex>`` runs the ``kirocrew-lite``
        agent, which has no tools and a cheaper model than the interactive
        default, and every tool request is rejected even if one were offered. It
        is released and destroyed afterwards, so no ``kiro-cli`` child outlives
        the call. *label* is 1 to 32 of ``a-z 0-9 _ -``, starting with a letter
        or digit; anything else is :class:`ValueError`. The spawn ceiling is asked
        about ``kirocrew-lite``, and the session's recorded agent checked, as for
        :meth:`run`.

        *on_behalf_of* (seam level 26) is the aiohttp request the app's route is
        answering, for a call a person's click waits on. The turn is then charged
        to the person who made that request (``admission_gate.actor_budget``), and
        its session start takes the priority the dashboard gives that request
        (``request_priority.owner_start_priority``: the owner's own request starts
        ahead of background work, an app token or an internal caller does not).
        Both answers are read from the request, never chosen by the app, and the
        spawn ceiling, the tool rejection and admission are the same as without it.
        Anything but an aiohttp request is :class:`TypeError`, before any session
        is touched. ``None`` (the default) charges Crew automation, as before.
        """
        if not isinstance(label, str) or not _ONESHOT_LABEL_RE.fullmatch(label):
            raise ValueError(f"one-shot label {label!r} is not 1-32 of a-z 0-9 _ -")
        budget_key, open_kwargs = _charge_for(on_behalf_of)
        key = self.check_key(f"{self._app}-{label}-{uuid.uuid4().hex}")
        sessions = self._manager()
        await self._require_spawn_permit(key, _ONESHOT_AGENT)

        async def _call() -> str:
            from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect

            provider, _is_new, _resumed = await sessions.get_or_create(
                key, agent=_ONESHOT_AGENT, **open_kwargs
            )
            await self._require_recorded_agent(sessions, key, _ONESHOT_AGENT)
            return await stream_and_collect(
                provider, prompt, approval_policy=ToolApprovalPolicy.REJECT_ALL
            )

        from kiro_crew.shared_crew.admission import OperationKind
        from kiro_crew.shared_crew.turn_gate import run_admitted_or_raise

        try:
            return await run_admitted_or_raise(
                _call(),
                session_key=key,
                text=prompt,
                budget_key=budget_key,
                automation=True,
                operation=OperationKind.BACKGROUND,
            )
        finally:
            try:
                sessions.release(key)
            except Exception:
                logger.debug("%s: one-shot session release failed", self._app, exc_info=True)
            try:
                await sessions.destroy(key)
            except Exception:
                logger.debug("%s: one-shot session destroy failed", self._app, exc_info=True)
