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
* **Own agents only.** :meth:`AgentTurnSDK.run` runs only one of the app's own
  agents: the file a session of that name loads must be ``<app>--<agent>.json``
  in the user agents folder (:func:`_is_own_agent`), asked before any session is
  acquired and again of a reused session's recorded agent. A person's Bot, the
  host's default or another app's agent is refused with :class:`AgentTurnRefused`
  and one SEL denial row, and so is a name whose file cannot be resolved. Every
  session the SDK opens states ``crew_agent=""``, the template namespace, so a
  name a Bot's ``config.agents`` row shares never runs as that Bot.
  :meth:`AgentTurnSDK.run_oneshot` runs the SDK's own tool-less agent, never one
  the app names.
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
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from kiro_crew.apps.agent_turn_pool import AgentTurnPool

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
#: The session-open options a pooled turn may name (``agent_turn_pool``): its model, its
#: work dir and its reasoning effort. Never a start priority, an approval or an app.
_POOL_OPEN_KEYS = frozenset({"model", "cwd", "reasoning_effort_override"})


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
    file, and any error are not own. Asked before a turn's session is acquired (a
    turn on anything else is refused) and again when the SDK starts the session
    (the verdict that lets the turn follow the gateway's ``auto`` mode).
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


def _not_own_denial(app: str, agent: str) -> str | None:
    """Why an app turn may not run *agent*, or None when it is one of *app*'s own.

    Blocking (:func:`_is_own_agent` reads the agents folder); run it in a thread.
    A person's Bot, the host's default, another app's agent, a name no file
    declares and a resolver error are all refused alike.
    """
    if _is_own_agent(app, agent):
        return None
    return f"agent {agent!r} is not one of this app's own agents ({app}--<agent>.json)"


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

    __slots__ = ("_app", "_sessions", "_hooks", "_data_dir")

    def __init__(
        self,
        app_name: str,
        sessions: Callable[[], Any],
        hooks: Callable[[], Any] = lambda: None,
        data_dir: Path | None = None,
    ) -> None:
        """*sessions* and *hooks* return the gateway's session manager and hook manager.

        The hook manager may be ``None`` (a bare test application); the turn then
        keeps the always-enforced deny checks of ``stream_and_collect``, and every
        other call goes to the approver. *data_dir* is the app's own data directory,
        the only tree a pooled turn's work dir may sit in (:meth:`pool`); without it a
        pooled turn takes no work dir.
        """
        if not isinstance(app_name, str) or not app_name:
            raise ValueError("an agent turn SDK needs the app's name")
        self._app = app_name
        self._sessions = sessions
        self._hooks = hooks
        self._data_dir = data_dir

    @classmethod
    def for_http_app(
        cls, app_name: str, http_app: Any, *, data_dir: Path | None = None
    ) -> AgentTurnSDK:
        """An SDK that reads the managers off the gateway Application's state."""
        return cls(
            app_name,
            lambda: _state_attr(http_app, "sessions"),
            lambda: _hooks_of(http_app),
            data_dir=data_dir,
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

    def _refuse(self, agent: str, denial: str, *, by: str = "spawn policy") -> AgentTurnRefused:
        from kiro_crew.apps.spawn_sdk import _audit_spawn_denied

        _audit_spawn_denied(self._app, agent, denial, tool_name="agent_turn")
        return AgentTurnRefused(f"agent turn for app {self._app!r} refused by {by}: {denial}")

    async def _require_spawn_permit(self, key: str, agent: str, *, own_only: bool = True) -> str:
        """The agent asked about for *agent* (``""``: the default), once it may run.

        The ceiling must permit it, and with *own_only* (every turn but the SDK's
        one-shot, whose agent the app does not name) it must be one of the app's own
        agents (:func:`_not_own_denial`). Raises :class:`AgentTurnRefused` otherwise.
        """
        policy_agent, denial = await asyncio.to_thread(_spawn_denial, key, agent, self._app)
        if denial:
            raise self._refuse(agent, denial)
        if own_only:
            denial = await asyncio.to_thread(_not_own_denial, self._app, policy_agent)
            if denial:
                raise self._refuse(agent, denial, by="agent ownership")
        return policy_agent

    async def _require_recorded_agent(
        self, sessions: Any, key: str, asked: str, *, own_only: bool = True
    ) -> str:
        """The agent the held session *key* runs, by the manager's record, once permitted.

        *asked* is the agent already permitted and passed to ``get_or_create``. A
        session the call reused may run another; it is asked about in turn, under
        the same *own_only* rule. A session whose record names no agent is
        refused: what it runs cannot be asked.
        """
        get_agent = getattr(sessions, "get_agent", None)
        running = get_agent(key) if callable(get_agent) else ""
        if not isinstance(running, str) or not running:
            raise self._refuse("", "the agent this session runs is not recorded")
        if running != asked:
            await self._require_spawn_permit(key, running, own_only=own_only)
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

    def pool(self, max_concurrent: int = 0) -> AgentTurnPool:
        """This app's bounded pool of one-session-per-task turns (seam level 34).

        ``agent_turn_pool.AgentTurnPool``: each task runs on its own session, gated,
        admitted and asked of ``capabilities.spawn`` exactly as :meth:`run`, with a
        work dir inside the app's own data directory, its own model and reasoning
        effort and a tool-event callback, and the session is ended when the task
        does. Every pool of one app shares one bound: *max_concurrent* sets it, at
        most ``agent_turn_pool.MAX_CONCURRENT_CEILING``; ``0`` keeps the bound the
        app last set (``agent_turn_pool.DEFAULT_MAX_CONCURRENT`` at first).
        """
        from kiro_crew.apps.agent_turn_pool import AgentTurnPool

        return AgentTurnPool(self, max_concurrent)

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
        is the agent a new session starts as, and must be one of this app's own
        agents (``""`` is today's default, resolved to its name before the session
        opens and refused unless that is one of them). Tools are approved only by the
        hook gate, under this app's identity and the agent the session manager
        records for the session: a reused session's own agent, never *agent*. A
        directive only a person's turn may issue (``set_project``, ...) is refused,
        and its refusal leads the reply.

        Session acquisition is outside *timeout_secs*: a cold start cancelled
        half way would leave a session that never received the first message.
        When the budget runs out, or the caller is cancelled, the provider is
        asked to cancel (waiting *cancel_ack_secs* for its acknowledgement) and
        the session is reset when it does not acknowledge. Raises on failure,
        :class:`AgentTurnRefused` for the spawn ceiling or an agent that is not
        this app's own, ``asyncio.TimeoutError`` for the budget and ``TurnRefused``
        for admission.
        """
        reply, _provider = await self._gated_turn(
            self.check_key(key),
            text,
            agent=agent,
            timeout_secs=timeout_secs,
            cancel_ack_secs=cancel_ack_secs,
        )
        return reply

    async def _gated_turn(
        self,
        key: str,
        text: str,
        *,
        agent: str,
        timeout_secs: float | None,
        cancel_ack_secs: float,
        open_kwargs: dict[str, Any] | None = None,
        observer: Callable[[Any], Awaitable[None]] | None = None,
    ) -> tuple[str, Any]:
        """One gated, admitted turn on the checked key *key*; the reply and its provider.

        :meth:`run`'s whole path, shared with the pool (``agent_turn_pool``):
        *open_kwargs* adds the session-open options a pooled turn names (its model,
        work dir and reasoning effort, :data:`_POOL_OPEN_KEYS` and nothing else) to
        ``get_or_create``, and *observer* is awaited
        with every raw provider event after the person-only directive refuser. The
        turn lease is released on every path; the session is kept.
        """
        pool_options = dict(open_kwargs or {})
        if set(pool_options) - _POOL_OPEN_KEYS:
            raise ValueError(f"not a pooled turn's session option: {sorted(pool_options)}")
        sessions = self._manager()
        asked = await self._require_spawn_permit(key, agent)
        # ``owning_app`` is the app the gate below judges this session's calls
        # under, so the session's own governance reads (its KAS projection among
        # them) judge under the same app. ``crew_agent=""`` states the template
        # namespace: without it the crew-namespace fallback makes a name that is
        # also a ``config.agents`` key that Bot's session (resolve_crew_identity).
        provider, is_new, _resumed = await sessions.get_or_create(
            key, agent=asked, crew_agent="", owning_app=self._app, **pool_options
        )
        try:
            running = await self._require_recorded_agent(sessions, key, asked)
            # Only a turn on one of the app's own agents may follow the gateway's
            # ``auto`` mode. The name was asked before the session opened; the file
            # is judged again when the session starts, the moment it loads that
            # file, so a re-pin in between is not own. A reused session keeps that
            # verdict, because a later re-pin does not change what it runs. Inside
            # this guard, so a cancel during the read releases the lease.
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

        async def _run_turn() -> str:
            from kiro_crew.channel_spec_hooks import SessionSpecGate
            from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser
            from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
            from kiro_crew.session_directive import strip_quoted_markers

            # An app turn is not a person's, and no session applier reads its
            # stream: a person-only directive it calls is refused out loud.
            refusals: list[str] = []
            refuser = person_only_directive_refuser(key, refusals)

            async def _on_event(event: Any) -> None:
                await refuser(event)
                if observer is not None:
                    await observer(event)

            reply = await stream_and_collect(
                provider,
                text,
                approval_policy=ToolApprovalPolicy.HOOK_BASED,
                hooks=hooks,
                session_key=key,
                agent=running,
                app=app,
                on_tool_approval=approver,
                on_event=_on_event,
                # The session agent's own spec PreToolUse hooks, asked first.
                spec_hooks=SessionSpecGate(provider, key),
            )
            # A directive tool result the reply quotes is protocol, not reply text.
            return "\n\n".join([*refusals, strip_quoted_markers(reply)])

        from kiro_crew.shared_crew.admission import OperationKind
        from kiro_crew.shared_crew.turn_gate import run_admitted_or_raise

        turn_task = asyncio.create_task(
            run_admitted_or_raise(
                _run_turn(),
                session_key=key,
                text=text,
                automation=True,
                operation=OperationKind.BACKGROUND,
            )
        )
        try:
            if timeout_secs is None:
                return await asyncio.shield(turn_task), provider
            # Keep consuming ACP's terminal response while cancel() waits for it.
            # Unwinding the consumer first marks the turn done and makes cancel()
            # return no_turn without sending the native session/cancel.
            reply = await asyncio.wait_for(asyncio.shield(turn_task), timeout=timeout_secs)
            return reply, provider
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
        :meth:`run`. That agent is the SDK's, not one the app names, so it is not
        held to the own-agent rule; the session opens in the template namespace
        (``crew_agent=""``) as :meth:`run`'s does.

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
        await self._require_spawn_permit(key, _ONESHOT_AGENT, own_only=False)

        async def _call() -> str:
            from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect

            provider, _is_new, _resumed = await sessions.get_or_create(
                key, agent=_ONESHOT_AGENT, crew_agent="", **open_kwargs
            )
            await self._require_recorded_agent(sessions, key, _ONESHOT_AGENT, own_only=False)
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
