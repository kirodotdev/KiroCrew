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
  auto-approval; the one exception is a pooled task an app that declares
  ``permissions.unattended`` runs unattended, whose calls are approved only within
  its allowlist and work dir and never asked (``agent_turn_unattended``), and a turn an
  app runs on its own Bot runs a call on its installed grant's ``turns.unattended`` list
  unasked (``app_member_unattended``). A call the gate neither denies nor grants goes to
  the owner's
  approval prompt, the one cron jobs use (:func:`set_turn_approver`), never to
  the caller-less default approve; under the gateway's ``auto`` approval mode that
  prompt approves it without asking, as a channel turn's does, but only when the
  session runs one of the app's own agents (``<app>--<agent>.json``). That is
  judged once, when the SDK starts the session; a reused session keeps the
  verdict, and one the SDK did not start in this process is not own. On a
  backend where Crew fires the agent spec's own ``hooks``, its PreToolUse hooks
  are asked before all of that (:class:`kiro_crew.channel_spec_hooks.SessionSpecGate`).
* **Reply.** What :meth:`AgentTurnSDK.run` and :meth:`AgentTurnSDK.run_oneshot`
  return is model output the app's own code reads, and the model can repeat a
  secret it read, so the whole reply runs through the credential redactor first
  (:func:`kiro_crew.apps.app_redaction.redacted_for_app`), whatever the owner's
  redaction setting. The error a failed turn raises is a clean copy, masked the same way
  (:func:`kiro_crew.apps.app_redaction.masks_errors`).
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
* **A turn runs the registered spec, by its path.** Its session is opened by the
  agent's NAME, which kiro-cli resolves in its process directory's ``.kiro/agents``
  before ``~/.kiro/agents``, and a pooled turn works in a directory the app writes.
  So :meth:`AgentTurnSDK.run` and every pooled turn run the registered spec, as a
  palette-opened app agent does (``apps.agent_launch``), on the backend the claim
  lands on: on kiro-cli the process is asked for the launch copy and starts in the
  empty launch directory while the session works in its own cwd; on KAS, which takes
  the spec as written and gets no copy, the session is bound to the registered file
  before its claim. Its skill scope and Crew's injected prompt
  are pinned to that file (``skill_scope_pin``). A claimed session on a backend that
  launches no spec, or a kiro-cli session not started as the copy, is refused after
  one SEL denial row and reset.
* **A kept session keeps its agent.** The copy, the binding and the pin are those of
  the agent a session started as, so a turn on a key whose session runs another
  agent than the one asked is refused after one SEL denial row, and the session is
  left as it is (:meth:`AgentTurnSDK._require_session_agent`). A key's launch and
  claim run under one lock (:func:`_claim_lock`), so two turns racing for it never
  interleave a binding and a session start.
* **Session keys.** A key must be ``<app>-<id>``, where *id* is 1 to 400 of
  ``A-Z a-z 0-9 . _ -``. Any other key is refused with :class:`ValueError` before
  the session manager is touched, so an app cannot address a person's chat slot
  or a core session. The separator is a plain ``-``, so an app named ``x`` can
  still spell a key of an app named ``x-y``. The session map therefore records
  the app each conversation was opened under (``owning_app``, written beside the
  session id), and :meth:`AgentTurnSDK.run` refuses, before any session opens,
  a key whose entry names another app. An entry that names none predates the
  field: only the longest installed app whose prefix covers the key may resume
  it, and it is claimed that app's on disk first (:func:`_legacy_owner_denial`). The session
  allocation checks the owner again before it reads the saved session id and
  before it records a new one, so a race with another app's start refuses too.
  The SDK is not a boundary against the app's own in-gateway Python, which could
  reach the manager anyway.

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
import weakref
from collections.abc import Awaitable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from kiro_crew.apps.agent_turn_pool import AgentTurnPool
    from kiro_crew.apps.agent_turn_limits import TaskControls

from kiro_crew.apps.app_redaction import masks_errors, redacted_for_app_off_loop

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

#: One lock per session key a turn is claiming, held from its launch's binding to the
#: claim's return, so two turns of one key never interleave a binding and a session
#: start: the session a claim starts is projected from its own agent's binding (the
#: palette path holds its slot's dispatch lock over the same span). A waiter waits no
#: longer than the claim ahead of it, the wait its own claim of a busy key would make,
#: and like that claim it is outside *timeout_secs* and ends when the caller cancels.
#: Weak, so an entry goes once no turn holds or waits on its lock: a pooled key is
#: random per task, and a strong map would keep one lock per task for the process.
_CLAIM_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def _claim_lock(key: str) -> asyncio.Lock:
    """The lock turns claiming session *key* take in turn (:data:`_CLAIM_LOCKS`)."""
    lock = _CLAIM_LOCKS.get(key)
    if lock is None:
        lock = _CLAIM_LOCKS[key] = asyncio.Lock()
    return lock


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


def _entry_owner(sessions: Any, key: str) -> str | None:
    """The app the session map records *key*'s conversation as belonging to.

    ``None`` when the map holds no entry for *key*, ``""`` for an entry that names no
    app (written before the field existed). Raises when the manager has no map that can
    say, so the caller refuses rather than guess. In memory: safe on the event loop.
    """
    probe = getattr(getattr(sessions, "_session_map", None), "app_owner", None)
    if not callable(probe):
        raise RuntimeError("the session map cannot say whose session key this is")
    owner = probe(key)
    if owner is not None and not isinstance(owner, str):
        raise RuntimeError("the session map's owner answer is not a name")
    return owner


async def _claim_entry(sessions: Any, key: str, app: str) -> bool:
    """Claim *key*'s entry, which names no app, as *app*'s, saved; whether *app* owns it.

    Raises when the claim could not be written (``SessionMap.claim_app_owner`` takes it
    back first), so the caller refuses.
    """
    claim = getattr(getattr(sessions, "_session_map", None), "claim_app_owner", None)
    return bool(callable(claim) and await claim(key, app))


def _covering_apps(key: str) -> list[str]:
    """Every app name *key* can be a session key of (``<name>-<id>``), shortest first."""
    from kiro_crew.apps.execution import APP_NAME_RE

    return [
        key[:i]
        for i, char in enumerate(key)
        if char == "-" and APP_NAME_RE.fullmatch(key[:i]) and _KEY_ID_RE.fullmatch(key[i + 1 :])
    ]


def _app_installed(name: str) -> bool:
    """Whether app *name* has an install record. Blocking; raises when that cannot be told.

    The record test ``apps.manager._recorded_app_names`` lists an app by: a
    regular ``installed.json`` in its folder. A missing record is no app; any other
    error reading it is not an answer.
    """
    import os
    import stat

    from kiro_crew.apps.manager import _MISSING_RECORD_ERRNOS, INSTALLED_META_FILENAME, app_dir

    try:
        record = os.stat(app_dir(name) / INSTALLED_META_FILENAME)
    except OSError as exc:
        if exc.errno in _MISSING_RECORD_ERRNOS:
            return False
        raise
    return stat.S_ISREG(record.st_mode)


def _legacy_owner_denial(app: str, key: str) -> str | None:
    """Why *app* may not resume *key*'s entry that names no app, or None when it may.

    Such an entry was written before the map recorded an owning app. Of the installed
    apps whose ``<name>-`` prefix covers *key*, only the longest may resume it: its name
    is the most specific reading of the key. *app* must be installed and none of the
    covering names longer than it may be. Blocking (a stat per covering name); run it
    in a thread. An install record that cannot be read refuses.
    """
    try:
        if not _app_installed(app):
            return f"app {app!r} has no install record, so it cannot claim session key {key!r}"
        for name in _covering_apps(key):
            if len(name) > len(app) and _app_installed(name):
                return f"session key {key!r} is read as a longer-named installed app's key"
    except (OSError, ValueError):
        logger.warning("%s: install records unreadable; refusing key %s", app, key, exc_info=True)
        return f"the installed apps could not be read to decide whose session key {key!r} is"
    return None


async def _turn_backend(sessions: Any, key: str, override: str | None = None) -> str | None:
    """The backend the claim of *key* would run on (``apps.agent_launch.app_agent_turn_backend``).

    *override* is the ``backend_override`` the claim is sent with (:func:`_unattended_backend`).
    """
    from kiro_crew.apps.agent_launch import app_agent_turn_backend

    return await app_agent_turn_backend(sessions, key, backend_override=override)


async def _unattended_backend(sessions: Any, key: str) -> str | None:
    """The backend an unattended task's claim of *key* is sent to, or None to keep its own.

    A live session under *key* is reused as it is, judged by its own harness. A cold claim
    on a harness whose permission requests are not known goes to KAS
    (``agent_turn_unattended.unattended_backend_override``), so the task runs while every
    chat stays on the owner's harness.
    """
    # Deferred: gateway boot imports this module.
    from kiro_crew.apps.agent_turn_unattended import unattended_backend_override

    get_provider = getattr(sessions, "get_provider", None)
    if callable(get_provider) and get_provider(key) is not None:
        return None
    return unattended_backend_override(await _turn_backend(sessions, key))


async def start_on_auto(provider: Any, key: str) -> None:
    """Move a KAS session that started on a concrete model onto its Auto pin.

    A start sends nothing for ``auto`` (``acp_effective_model`` reads it as nothing
    pinned), so a KAS start inherits kiro-cli's ``chat.defaultModel``; a hand-off's slot
    moves it back before its first prompt (``model_fallback._reassert_explicit_auto``).
    Here too, only when the ids that judge the pick list ``auto`` (``session_lists_auto``).
    Best effort: a failed switch leaves the turn on the model it has. A Side Chat turn and
    a thread reply call it too (``dashboard.side_model_pick``).
    """
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.agent_sdk.kas_model_catalog import session_lists_auto
    from kiro_crew.llm_helpers import provider_raw_model
    from kiro_crew.platform import redact_log_via_context

    if not capabilities_of(provider).model_auto_switches_in_place:
        return
    client = getattr(provider, "client", None)
    running = provider_raw_model(client)
    if not running or running == "auto" or not session_lists_auto(client):
        return
    try:
        await provider.set_model("auto")
    except Exception as exc:  # noqa: BLE001 - the turn runs on the model it has
        logger.warning(
            "Session %s is pinned to auto but stays on %s: %s",
            key,
            running,
            redact_log_via_context(str(exc)),
        )


def _launch_plan(
    app: str, agent: str, backend: str | None, **unattended: bool
) -> tuple[str | None, str]:
    """``(refusal, launch copy)`` for a turn on *app*'s own *agent* on *backend*. Blocking.

    ``apps.agent_launch.app_agent_launch_plan``: the registered spec is the only one
    declaring the name, and on kiro-cli the turn asks for its launch copy, an
    unattended task's own one when ``unattended=True`` is passed.
    """
    from kiro_crew.apps.agent_launch import app_agent_launch_plan

    return app_agent_launch_plan(app, agent, backend, **unattended)


def _claim_refusal(app: str, provider: Any, launch: str) -> str | None:
    """Why the claimed *provider* must not run *app*'s agent, or None. Blocking.

    ``apps.agent_launch.claimed_launch_refusal``: a backend that launches its agent
    from the spec, and on kiro-cli the launch copy *launch* and nothing else.
    """
    from kiro_crew.apps.agent_launch import claimed_launch_refusal

    return claimed_launch_refusal(app, provider, launch)


async def _refuse_unsettled(_event: Any) -> bool:
    """The approver of a turn with no gateway prompt: a call nobody can ask about is refused."""
    from kiro_crew.llm_helpers import note_host_declined

    note_host_declined()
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

    __slots__ = ("_app", "_sessions", "_hooks", "_data_dir", "_bell")

    def __init__(
        self,
        app_name: str,
        sessions: Callable[[], Any],
        hooks: Callable[[], Any] = lambda: None,
        data_dir: Path | None = None,
        bell: Callable[[], Any] = lambda: None,
    ) -> None:
        """*sessions* and *hooks* return the gateway's session manager and hook manager.

        The hook manager may be ``None`` (a bare test application); the turn then
        keeps the always-enforced deny checks of ``stream_and_collect``, and every
        other call goes to the approver. *data_dir* is the app's own data directory,
        the only tree a pooled turn's work dir may sit in (:meth:`pool`); without it a
        pooled turn takes no work dir. *bell* returns the gateway state whose
        bell takes the KAS notice, or ``None`` without one (``unattended_harness_notice``).
        """
        if not isinstance(app_name, str) or not app_name:
            raise ValueError("an agent turn SDK needs the app's name")
        self._app = app_name
        self._sessions = sessions
        self._hooks = hooks
        self._data_dir = data_dir
        self._bell = bell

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
            # Read only once a claim found its session manager on the same state.
            bell=lambda: http_app.get("state"),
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

    async def _require_key_owner(self, sessions: Any, key: str, agent: str) -> None:
        """Refuse *key* unless its conversation is this app's, before any session opens.

        The session map's entry for *key* names the app the conversation was opened
        under (:func:`_entry_owner`): another app's is refused, and so is a map that
        cannot be read. No entry is a new conversation, which the session's start
        stamps this app's. An entry that names no app is refused unless this app is the
        longest installed one covering the key (:func:`_legacy_owner_denial`), and is
        then claimed this app's, on disk, before the session opens; a claim that cannot
        be saved refuses, and so does a call that meets another call's claim still being
        saved. Each refusal raises :class:`AgentTurnRefused` after one SEL denial row.
        """
        try:
            owner = _entry_owner(sessions, key)
        except Exception:
            logger.warning("%s: session map unreadable for %s", self._app, key, exc_info=True)
            owner = None
            denial = f"whose session key {key!r} is could not be read from the session map"
        else:
            denial = ""
        from kiro_crew.session_map_selection import PENDING_OWNER

        if not denial and owner == PENDING_OWNER:
            # Another call's claim on this unowned entry is still being written.
            denial = f"a claim on session key {key!r} is still being saved"
        if not denial and owner not in (None, "", PENDING_OWNER, self._app):
            denial = f"session key {key!r} belongs to another app"
        if not denial and owner == "":
            legacy = await asyncio.to_thread(_legacy_owner_denial, self._app, key)
            denial = legacy or ""
            if not denial:
                try:
                    claimed = await _claim_entry(sessions, key, self._app)
                except Exception:
                    logger.warning("%s: claim on %s not saved", self._app, key, exc_info=True)
                    denial = f"the claim on session key {key!r} could not be saved"
                else:
                    if not claimed:
                        denial = f"session key {key!r} was claimed by another app"
        if denial:
            raise self._refuse(agent, denial, by="key ownership")

    async def _require_session_agent(self, sessions: Any, key: str, asked: str) -> str:
        """The agent *key*'s session runs (:meth:`_require_recorded_agent`): *asked*, or refused.

        A session keeps the agent it started as, and its launch copy, KAS binding and
        skill pin are that agent's, so a turn asked as another agent would run under
        them as though they were its own. It is refused after one SEL denial row and the
        session is left as it is, its KAS binding naming the agent it runs (a claim that
        raced this turn's may have moved it). Asked of a live session before anything
        is bound, and of the claimed one.
        """
        running = await self._require_recorded_agent(sessions, key, asked)
        if running != asked:
            from kiro_crew.apps.agent_launch import bind_session_app_agent

            bind_session_app_agent(key, self._app, running)
            raise self._refuse(
                asked,
                f"session key {key!r} runs agent {running!r}, not {asked!r}",
                by="session agent",
            )
        return running

    async def _require_launch(
        self,
        sessions: Any,
        key: str,
        agent: str,
        *,
        unattended: bool = False,
        backend_override: str | None = None,
    ) -> str:
        """The launch copy a turn on the app's own *agent* runs as (``""`` off kiro-cli's).

        The session is opened by the agent's NAME, which kiro-cli resolves in its
        process directory's ``.kiro/agents`` before ``~/.kiro/agents``, and a turn's
        session may work in a directory the app writes. So the turn runs the app's
        registered file, read by its path: on kiro-cli as its launch copy, started in
        the empty launch directory, published only when the claim would land there
        (``apps.agent_launch.app_agent_turn_backend``); on KAS, with no copy, through
        the session's binding to that file (``apps.agent_launch.bind_session_app_agent``),
        set before the claim. A live
        session under *key* is asked first which agent it runs
        (:meth:`_require_session_agent`), so one running another is refused before its
        binding is touched; one running *agent* that the claimed-session check would
        refuse (started under the bare name) is reset, so the claim cold-starts. Raises
        :class:`AgentTurnRefused` after one SEL denial row when the turn cannot launch.
        *backend_override* is the backend the claim is sent with, if any.
        """
        from kiro_crew.apps.agent_launch import bind_session_app_agent

        # The copy is kiro-cli's alone, so the backend the claim lands on decides it,
        # read as the palette path reads it; the claimed session is checked again.
        backend = await _turn_backend(sessions, key, backend_override)
        # Only an unattended task names its own copy; every other turn asks as before.
        own_copy = {"unattended": True} if unattended else {}
        refusal, launch = await asyncio.to_thread(
            _launch_plan, self._app, agent, backend, **own_copy
        )
        if refusal:
            raise self._refuse(agent, refusal, by="agent launch")
        get_provider = getattr(sessions, "get_provider", None)
        live = get_provider(key) if callable(get_provider) else None
        if live is not None:
            await self._require_session_agent(sessions, key, agent)
            # It runs *agent*, so the copy it is judged against is its own: *launch*.
            stale = await asyncio.to_thread(_claim_refusal, self._app, live, launch)
            if stale:
                await sessions.reset(key)
        bind_session_app_agent(key, self._app, agent, unattended=unattended)
        return launch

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
        """This app's bounded pool of one-session-per-task turns (seam level 38).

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

    @masks_errors
    async def run(
        self,
        key: str,
        text: str,
        *,
        agent: str = "",
        timeout_secs: float | None = None,
        cancel_ack_secs: float = DEFAULT_CANCEL_ACK_SECS,
    ) -> str:
        """Send *text* to the session *key* and return the reply, credentials masked.

        The session is created on first use and kept: each call adds to the same
        conversation, and the turn lease is released, never the session. *agent*
        is the agent a new session starts as, and must be one of this app's own
        agents (``""`` is today's default, resolved to its name before the session
        opens and refused unless that is one of them). Tools are approved only by the
        hook gate, under this app's identity and the agent the session manager
        records for the session. A kept session keeps the agent it started as: a call
        whose *agent* (or today's default) is another than the one the key's session
        runs is refused, and that session left as it is. A directive only a person's
        turn may issue (``set_project``, ...) is refused, and its refusal leads the
        reply.

        Session acquisition is outside *timeout_secs*: a cold start cancelled
        half way would leave a session that never received the first message.
        When the budget runs out, or the caller is cancelled, the provider is
        asked to cancel (waiting *cancel_ack_secs* for its acknowledgement) and
        the session is reset when it does not acknowledge. Raises on failure,
        :class:`AgentTurnRefused` for the spawn ceiling, an agent that is not this
        app's own, one whose registered spec cannot launch, a backend that launches no
        spec, a key whose session runs another agent or a key whose conversation is
        another app's, ``asyncio.TimeoutError`` for the budget and ``TurnRefused`` for
        admission.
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
        controls: TaskControls | None = None,
    ) -> tuple[str, Any]:
        """One gated, admitted turn on the checked key *key*; the reply and its provider.

        :meth:`run`'s whole path, shared with the pool (``agent_turn_pool``):
        *open_kwargs* adds the session-open options a pooled turn names (its model,
        work dir and reasoning effort, :data:`_POOL_OPEN_KEYS` and nothing else) to
        ``get_or_create``, and *observer* is awaited
        with every raw provider event after the person-only directive refuser. A pooled
        task's *controls* (``agent_turn_limits``: its allowlist, budget and unattended
        approval) are bound to the claimed session and asked by :meth:`_drive`. The
        turn lease is released on every path; the session is kept.

        The turn runs the agent's registered spec by its path: the launch copy on
        kiro-cli, the KAS binding, the skill pin and the claimed-session check
        (:meth:`_require_launch`, :func:`_claim_refusal`), each that of the agent the
        session runs, which must be the one asked (:meth:`_require_session_agent`).
        """
        pool_options = dict(open_kwargs or {})
        if set(pool_options) - _POOL_OPEN_KEYS:
            raise ValueError(f"not a pooled turn's session option: {sorted(pool_options)}")
        sessions = self._manager()
        asked = await self._require_spawn_permit(key, agent)
        await self._require_key_owner(sessions, key, agent)
        # ``owning_app`` is the app the gate below judges this session's calls
        # under, so the session's own governance reads (its KAS projection among
        # them) judge under the same app. ``crew_agent=""`` states the template
        # namespace: without it the crew-namespace fallback makes a name that is
        # also a ``config.agents`` key that Bot's session (resolve_crew_identity).
        from kiro_crew.session_map_selection import AppConversationRefused

        unattended = bool(controls is not None and controls.unattended)
        async with _claim_lock(key):
            # Judged, launched and claimed on one harness: KAS when the selected one's
            # permission requests are not known.
            override = await _unattended_backend(sessions, key) if unattended else None
            launch = await self._require_launch(
                sessions, key, asked, unattended=unattended, backend_override=override
            )
            if controls is not None and controls.needs_spec:
                # The spec a task's limits are judged by is the one this turn launches,
                # read once its copy is published and while the key's claim is held.
                harness = await _turn_backend(sessions, key, override) if unattended else None
                over_limits = await asyncio.to_thread(
                    controls.spec_refusal, asked, launch, harness=harness, at_launch=True
                )
                if over_limits:
                    raise self._refuse(asked, over_limits, by="task limits")
                # Not when a policy lands the claim on another harness than the note names.
                if override is not None and harness == override:
                    # Deferred: gateway boot imports this module.
                    from kiro_crew.apps.unattended_harness_notice import NOTE_ID, deliver

                    # Of first tasks that start together one tells it; the rest find its marker.
                    async with _claim_lock(NOTE_ID):
                        await deliver(self._bell(), self._app)
            # On kiro-cli the process runs the app's launch copy, from the empty launch
            # directory, while the session works in its own cwd (``apps.agent_launch``).
            try:
                provider, is_new, _resumed = await sessions.get_or_create(
                    key,
                    agent=asked,
                    crew_agent="",
                    owning_app=self._app,
                    **({"app_launch_agent": launch} if launch else {}),
                    **({"backend_override": override} if override is not None else {}),
                    **pool_options,
                )
            except AppConversationRefused as exc:
                # The allocation's own check: another app's session took the key after
                # the one above, or the map stopped being readable.
                raise self._refuse(agent, str(exc), by="key ownership") from exc
        try:
            # Before the claimed-session check, so another agent's session is never reset.
            running = await self._require_session_agent(sessions, key, asked)
            refused = await asyncio.to_thread(_claim_refusal, self._app, provider, launch)
            if not refused and controls is not None and controls.needs_spec:
                # The session has loaded its spec: a write to it since the limits read
                # it means the agent may run a spec nobody judged.
                refused = await asyncio.to_thread(controls.spec_moved)
            if refused:
                # Started off the registered spec: never serves a turn, so the next
                # claim of the key cold-starts.
                await sessions.reset(key)
                raise self._refuse(asked, refused, by="agent launch")
            from kiro_crew.apps.agent_launch import registered_spec_path
            from kiro_crew.skill_scope_pin import pin_session_skill_spec

            # This turn holds the session: its skills and Crew's injected prompt are
            # read from the registered file of the agent it runs, by its path.
            pin_session_skill_spec(key, registered_spec_path(self._app, running))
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
            if controls is not None:
                controls.bind(provider, key, running)
        except BaseException:
            sessions.release(key)
            raise
        reply, _billed = await self._drive(
            provider,
            sessions,
            key,
            text,
            running=running,
            own_agent=own_agent,
            timeout_secs=timeout_secs,
            cancel_ack_secs=cancel_ack_secs,
            observer=observer,
            controls=controls,
        )
        return reply, provider

    async def run_member_turn(
        self,
        key: str,
        text: str,
        *,
        bot: str,
        agent: str,
        cwd: str,
        before_open: Callable[[], Awaitable[None]],
        verify_open: Callable[[Any], Awaitable[None]],
        timeout_secs: float | None,
        cancel_ack_secs: float,
        model: str = "",
        reasoning_effort: str = "",
        remote_mark: int | None = None,
    ) -> tuple[str, Any]:
        """The turn ``ctx.members.run`` runs for one of this app's own Bots; the reply and
        the ``TurnUsage`` the engine reported for it, read before the session ends.

        Not an app's door: *key* is a host-derived Bot turn key
        (``members.member_app_turn_session_key``), which :meth:`check_key` never admits,
        and ``apps/app_members_sdk.py`` calls this only once the Bot is the app's own.
        *agent* is the agent the Bot's work runs on (its worker), asked of the spawn
        ceiling under this app like any turn's agent but not held to the own-agent rule,
        since the app does not choose it. *cwd* is the folder the session works in (the
        Bot's own workspace). *model* and *reasoning_effort* are what the session starts
        on (the Bot's worker pair), ``""`` the default. *before_open* is awaited once the ceiling
        permits it and before the session is acquired (the Bot's execution is bound
        there); *verify_open* is awaited with the session manager once the session is
        held, and a refusal there releases it. Each call has a session of its own: whatever
        the key held is ended before it opens (a turn a crash cut off left its session
        mapped), and it is ended when the turn ends, whatever its outcome, so nothing one
        turn was granted or said reaches another. The hook gate judges every call under the Bot's name *bot* and the agent
        the session runs, the stricter verdict holding (``also_agent``), and a call it
        does not settle asks the owner, never following the ``auto`` approval mode,
        unless it is on the ``turns.unattended`` list of the app's installed grant
        (``app_member_unattended``): that call runs unasked, as a Crew API turn of that
        grant runs it.
        """
        sessions = self._manager()
        asked = await self._require_spawn_permit(key, agent, own_only=False)
        # Whatever a turn the gateway lost (a crash, a kill) left on the key ends first,
        # so this turn opens fresh and never resumes that conversation.
        await self._end(sessions, key, release=False)
        await before_open()
        try:
            provider, _is_new, _resumed = await sessions.get_or_create(
                key,
                agent=asked,
                crew_agent="",
                owning_app=self._app,
                cwd=cwd,
                model=model or None,
                reasoning_effort_override=reasoning_effort or None,
            )
        except BaseException:
            await self._end(sessions, key, release=False)
            raise
        try:
            running = await self._require_recorded_agent(sessions, key, asked, own_only=False)
            if running != asked:
                raise self._refuse(running, "the session does not run the Bot's worker")
            await verify_open(sessions)
            if model == "auto":
                await start_on_auto(provider, key)
        except BaseException:
            await self._end(sessions, key)
            raise
        unattended = None
        try:
            from kiro_crew.apps import app_member_unattended

            unattended = await app_member_unattended.for_turn(
                self._app,
                session_key=key,
                agent=bot,
                hooks=self._hooks(),
                remote_mark=remote_mark,
            )
            # The session is this turn's alone (ended before it opened), so its billing
            # is this turn's: the total its usage row read, before the session ends. A
            # second read would find that total consumed and get the last attempt only.
            result = await self._drive(
                provider,
                sessions,
                key,
                text,
                running=running,
                own_agent=False,
                timeout_secs=timeout_secs,
                cancel_ack_secs=cancel_ack_secs,
                gate_agent=bot,
                release=False,
                member_unattended=unattended,
            )
        except BaseException:
            try:
                if unattended is not None:
                    # An unattended approval in flight when the turn is cancelled or fails
                    # is recorded as withdrawn, as a Crew API turn of the grant records it.
                    # Awaited here, not in a task a stopping gateway could cancel unstarted.
                    await unattended.settle(ended_early=True)
            finally:
                await self._end(sessions, key)
            raise
        try:
            if unattended is not None:
                await unattended.settle()
        finally:
            await self._end(sessions, key)
        return result

    async def _end(self, sessions: Any, key: str, *, release: bool = True) -> None:
        """Release *key*'s lease (when held) and end its session. Never raises."""
        if release:
            try:
                sessions.release(key)
            except Exception:
                logger.debug("%s: session release failed for %s", self._app, key, exc_info=True)
        try:
            await sessions.destroy(key)
        except Exception:
            logger.warning("%s: could not end session %s", self._app, key, exc_info=True)
        _own_agent_by_session.pop(key, None)

    async def _drive(
        self,
        provider: Any,
        sessions: Any,
        key: str,
        text: str,
        *,
        running: str,
        own_agent: bool,
        timeout_secs: float | None,
        cancel_ack_secs: float,
        gate_agent: str = "",
        release: bool = True,
        observer: Callable[[Any], Awaitable[None]] | None = None,
        controls: TaskControls | None = None,
        member_unattended: Any = None,
    ) -> tuple[str, Any]:
        """Stream *text* on the held session *key* through the gate, admitted; the reply
        and the ``TurnUsage`` the turn's usage row read (the turn's whole billed total).

        *gate_agent* is the name the hook gate judges each call under, with *running*
        (the agent the session runs) judged too when it differs; empty is *running*
        alone. With *release* the turn lease is released at the end, never the session.
        *observer* (a pooled turn's tool feed) is awaited with every raw provider event,
        after the person-only directive refuser.

        A pooled task's *controls* add their floor to every permission request
        (``stream_and_collect``'s ``turn_floor``) and read what the turn was billed. An
        unattended one has no approver: the hook gate's own verdict stands, a call only a
        person may approve is refused, the rest is approved (``_resolve_permission``'s
        headless path), and with no hook manager to judge it every call is refused.
        """
        app = self._app
        hooks = self._hooks()
        if controls is not None and controls.unattended:
            approver = _refuse_unsettled if hooks is None else None
        else:
            approver = _approver_for(app, own_agent=own_agent) or _refuse_unsettled
        # A member turn of an app whose installed grant holds ``turns.unattended``: a
        # listed call the gate left to the owner runs unasked, and the gate fails closed.
        unattended_options: dict[str, Any] = {}
        # Only on a transport that can withdraw an approval under its write lock.
        if member_unattended is not None and getattr(
            type(provider), "approval_withdrawable", False
        ):
            approver = member_unattended.approver(approver)
            unattended_options = {
                "unattended": True,
                "turn_floor": member_unattended.floor,
                "turn_withdrawal": member_unattended.withdrawal,
                "turn_approval_answered": member_unattended.answered,
            }
        also_agent = running if gate_agent and gate_agent != running else ""

        async def _run_turn() -> tuple[str, Any]:
            from kiro_crew.channel_spec_hooks import SessionSpecGate
            from kiro_crew.dashboard.handlers.usage import turn_usage_row
            from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser
            from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
            from kiro_crew.session_directive import strip_quoted_markers
            from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG

            # An app turn is not a person's, and no session applier reads its
            # stream: a person-only directive it calls is refused out loud.
            refusals: list[str] = []
            refuser = person_only_directive_refuser(key, refusals)

            async def _on_event(event: Any) -> None:
                await refuser(event)
                if observer is not None:
                    await observer(event)

            async with turn_usage_row(
                key, provider, surface="app", trigger="app", agent=running, app=app
            ) as billed:
                reply = await stream_and_collect(
                    provider,
                    text,
                    approval_policy=ToolApprovalPolicy.HOOK_BASED,
                    hooks=hooks,
                    session_key=key,
                    agent=gate_agent or running,
                    # A Bot's turn only; a plain turn's is empty, judged under one name.
                    also_agent=also_agent,
                    app=app,
                    on_tool_approval=approver,
                    on_event=_on_event,
                    # The session agent's own spec PreToolUse hooks, asked first.
                    spec_hooks=SessionSpecGate(provider, key),
                    request_limit_continue=_TRANSIENT_CONTINUE_MSG,
                    **(controls.stream_options() if controls is not None else {}),
                    **unattended_options,
                )
                # A directive tool result the reply quotes is protocol, not reply text.
                reply = "\n\n".join([*refusals, strip_quoted_markers(reply)])
                billed.delivered = bool(reply)
            if controls is not None:
                controls.settle()
            # The app's code is never the owner alone: a secret the model repeats is masked.
            return await redacted_for_app_off_loop(reply), billed.usage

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
            if release:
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

    @masks_errors
    async def run_oneshot(
        self, prompt: str, *, label: str = "oneshot", on_behalf_of: Any = None
    ) -> str:
        """One tool-less model call in a throwaway session; the reply, credentials masked.

        The session ``<app>-<label>-<random hex>`` runs the ``kirocrew-lite``
        agent, which has no tools and a cheaper model than the interactive
        default, and every tool request is rejected even if one were offered. It
        is released and destroyed afterwards, so no ``kiro-cli`` child outlives
        the call. *prompt* is sent as text only: it is the app's own composition,
        quoting what the app was handed, so a picture path in it stays a path.
        *label* is 1 to 32 of ``a-z 0-9 _ -``, starting with a letter or digit;
        anything else is :class:`ValueError`. The spawn ceiling is asked about
        ``kirocrew-lite``, and the session's recorded agent checked, as for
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
            from kiro_crew.dashboard.handlers.usage import turn_usage_row
            from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect

            provider, _is_new, _resumed = await sessions.get_or_create(
                key, agent=_ONESHOT_AGENT, crew_agent="", **open_kwargs
            )
            await self._require_recorded_agent(sessions, key, _ONESHOT_AGENT, own_only=False)
            async with turn_usage_row(
                key,
                provider,
                surface="bg:app_oneshot",
                trigger="app",
                agent=_ONESHOT_AGENT,
                app=self._app,
            ):
                reply = await stream_and_collect(
                    provider,
                    prompt,
                    approval_policy=ToolApprovalPolicy.REJECT_ALL,
                    allow_image=False,
                )
            return await redacted_for_app_off_loop(reply)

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
