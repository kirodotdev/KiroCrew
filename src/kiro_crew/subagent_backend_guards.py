"""The guards of an agent's own file that a delegated session's backend does not run.

The guards are the agent file's enabled ``preToolUse`` hooks and its
``toolsSettings`` limits. :func:`start_guards` answers, for every start, which
agent it runs and which of them that agent's session runs without.

A delegated session (a sub-agent run, a workflow step) that loses a guard starts
with no prompt when its backend is one configuration gives
(:func:`configured_backends`); the first time for an (agent, backend, lost guards)
set one line says so where a person reads it (:func:`say_once`). On any other
backend a person confirms the run on the spawn approval card first: the hold rides
the gate's held reasons (``_parent_held_spawn``) as a :class:`BackendGuardHold`,
so no automatic rung starts the run and only a person answers its prompt; with
nobody to ask it is refused. An approval records what was approved on the run
(:func:`record_consent`), and a start covered by it goes on. The decision is made
where the session is really obtained: at the start of a sub-agent run
(:func:`check_start`, :func:`check_started`) and of each workflow step
(:func:`judge_step_session`). A run-time failover hop moves only onto a member
that loses nothing or is configured (:func:`failover_members`).

An agent whose file has no guards is never read as losing anything.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import weakref
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
from kiro_crew.requested_start_agent import requested_start_agent

logger = logging.getLogger(__name__)

#: The security-log ``reason`` of a start refused because nobody confirmed it.
REFUSED_REASON = "backend_guards_unapplied"
#: The security-log reason of a start a trusted chat could not approve for a guard.
HELD_REASON = "backend_guards_held"

GUARD_HOOK = "preToolUse hook"
GUARD_SHELL = "shell limits"
GUARD_FILES = "file limits"
GUARD_WEB = "web address limits"
#: A ``toolsSettings`` limit outside the shell, file and web keys.
GUARD_OTHER = "tool settings"
#: The agent file exists and cannot be read, so which guards it holds is unknown.
GUARD_UNREADABLE = "unreadable agent file"

#: The order guard names are said in.
_GUARD_ORDER = (GUARD_UNREADABLE, GUARD_HOOK, GUARD_SHELL, GUARD_FILES, GUARD_WEB, GUARD_OTHER)

#: The guard each folded ``toolsSettings`` key (``canonical_tools_settings``) limits.
_GUARD_OF_TOOL = {
    "shell": GUARD_SHELL,
    "execute_bash": GUARD_SHELL,
    "read": GUARD_FILES,
    "fs_read": GUARD_FILES,
    "glob": GUARD_FILES,
    "grep": GUARD_FILES,
    "write": GUARD_FILES,
    "fs_write": GUARD_FILES,
    "web_fetch": GUARD_WEB,
}

#: The agent a run that names none starts, as the harness launches it.
DEFAULT_AGENT = "kirocrew"

#: Session-key prefixes of a workflow run's step sessions, each ``<prefix><run_id>:``.
_WORKFLOW_STEP_PREFIXES = ("wf:", "wf-pool:", "wf-unpooled:", "wf-worker:")

#: Where the gateway records each (agent, backend, lost guards) set already said.
_SAID_FILE = "guard-lines.json"
#: How many said sets the record keeps; the oldest go first.
_SAID_CAP = 512
_said_lock = threading.Lock()

Consent = tuple[str, str, tuple[str, ...]]


# --- What is lost ----------------------------------------------------------------


def _runs_spec_hooks(backend: str) -> bool:
    """Whether a session on *backend* runs its agent file's ``preToolUse`` hooks."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    return backend == ACP_BACKEND_KIRO or capabilities_for(backend).crew_fires_spec_hooks


def _declares_pre_tool_use(spec: dict) -> bool:
    """Whether *spec* itself declares an enabled ``preToolUse`` hook.

    Read from the declaration (``kiro_hooks.declares_pre_tool_use_hook``), whatever
    Crew's own conversion keeps: only called for a backend that runs none of the
    file's hooks, where every declared entry is lost.
    """
    from kiro_crew.agent import declares_pre_tool_use_hook

    return declares_pre_tool_use_hook(spec.get("hooks"))


def _lost_limits(raw: Any, backend: str, *, handed: bool = True) -> list[str]:
    """The guard names of *raw* ``toolsSettings`` limits a session on *backend* runs without.

    Kiro CLI reads the field itself; KAS receives it translated
    (``spec_limit_loss.kas_lost_names``), or not at all when *handed* is false (a
    checkout-only agent), so every limit is lost; every other backend runs it as
    ``tools_settings_unapplied`` says, with Crew's gate applying the shell and write
    allowlists where ``ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS`` holds.
    """
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKEND_KAS,
        ACP_BACKEND_KIRO,
        ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS,
    )
    from kiro_crew.agent_sdk.spec_limit_loss import kas_lost_names, without_grants
    from kiro_crew.agent_sdk.tools_settings_reach import tools_settings_unapplied
    from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings

    if backend == ACP_BACKEND_KIRO or not raw:
        return []
    folded, _dropped = canonical_tools_settings(raw)
    if not isinstance(folded, dict):
        return [GUARD_OTHER]
    limits = without_grants(folded)
    if not limits:
        return []
    if backend == ACP_BACKEND_KAS:
        names = kas_lost_names(limits) if handed else ["toolsSettings"]
    else:
        enforced = backend in ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS
        names = tools_settings_unapplied(limits, gate_allowlists=enforced)
    if "toolsSettings" in names:
        tools = [tool for tool, entry in limits.items() if entry]
    else:
        tools = [n.split(".")[1].split(":")[0] for n in names if n.count(".") >= 1]
    guards = []
    for tool in tools:
        # The key the fold files an authored spelling under (``executeBash`` -> ``shell``).
        key = next(iter(canonical_tools_settings({tool: True})[0]), tool)
        guards.append(_GUARD_OF_TOOL.get(key, GUARD_OTHER))
    return guards


def lost_guards(agent: str, folder: str, backend: str, session_key: str = "") -> tuple[str, ...]:
    """The guards of *agent*'s own file a session on *backend* does not run.

    Read through the reader the session uses (``spec_hooks._agent_spec``): the
    project scope of *folder* where *backend* resolves specs project-nearest first,
    under its own trust decision, and a bot's worker as *session_key*'s merged spec.
    Kiro CLI reads its own file, so nothing is read and nothing is lost there. A
    file that exists and cannot be read answers ``(GUARD_UNREADABLE,)``. Empty when
    the agent has no file or every guard runs there. Blocking file reads.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO, overlay_project_scope
    from kiro_crew.agent_sdk.spec_hooks import _agent_spec

    if backend == ACP_BACKEND_KIRO:
        return ()
    work_dir = overlay_project_scope(backend, folder).get("work_dir") if folder else None
    project_dir = work_dir if isinstance(work_dir, str) and work_dir else None
    try:
        guards = _lost_in(_agent_spec(agent, project_dir, session_key), backend)
    except Exception:  # noqa: BLE001 - an unreadable file is treated as a loss
        logger.warning("agent file of %r could not be read for its guards", agent, exc_info=True)
        return (GUARD_UNREADABLE,)
    return tuple(g for g in _GUARD_ORDER if g in guards)


def checkout_lost_limits(agent: str, folder: str, backend: str) -> tuple[str, ...]:
    """The limit guards of *agent*'s checkout-only file a session on *backend* runs without.

    For the line only (:func:`_tell_checkout_loss`): never part of :func:`lost_guards`,
    so it never holds, refuses or narrows a start or a failover hop. A mirrored host
    runs the checkout's ``toolsSettings``; KAS is handed none of it. Empty when the
    user level or a Crew folder declares *agent*
    (``checkout_agent_limits.checkout_only_tools_settings``). Blocking file reads.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.agent_sdk.checkout_agent_limits import checkout_only_tools_settings
    from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings

    if backend == ACP_BACKEND_KIRO or not folder:
        return ()
    raw = checkout_only_tools_settings(agent, folder, backend)
    if not raw:
        return ()
    try:  # Crew's spawn gate applies subagent.availableAgents on every backend: not lost.
        folded = dict(canonical_tools_settings(raw)[0])
        spawn = {k: v for k, v in folded.pop("subagent", {}).items() if k != "availableAgents"}
        raw = {**folded, "subagent": spawn} if spawn else folded
    except Exception:  # noqa: BLE001 - unfiltered, the line is said as before
        logger.debug("checkout agent %r: spawn allowlist not filtered", agent, exc_info=True)
    try:
        # Not handed: KAS gets none of a checkout-only spec, and the other backends'
        # branch of _lost_limits never reads it.
        guards = _lost_limits(raw, backend, handed=False)
    except Exception:  # noqa: BLE001 - the line is left out, the start is not touched
        logger.debug("checkout agent %r: lost limits not read", agent, exc_info=True)
        return ()
    return tuple(g for g in _GUARD_ORDER if g in guards)


def _lost_in(spec: dict, backend: str) -> list[str]:
    guards = [GUARD_HOOK] if not _runs_spec_hooks(backend) and _declares_pre_tool_use(spec) else []
    guards.extend(_lost_limits(spec.get("toolsSettings"), backend))
    return guards


def worker_lost_guards(member_id: str, backend: str) -> tuple[str, ...]:
    """As :func:`lost_guards`, for a bot's worker whose session is not opened yet.

    Read as *member_id*'s merged worker spec (``mate_worker.mate_service_scope_spec``),
    the one its session will run. Blocking file reads.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.mate_worker import MATE_WORKER_AGENT, mate_service_scope_spec

    if backend == ACP_BACKEND_KIRO:
        return ()
    try:
        scoped = mate_service_scope_spec(MATE_WORKER_AGENT, "", member_id=member_id)
        if scoped is not None and scoped[0] is None:
            return (GUARD_UNREADABLE,)
        guards = _lost_in(scoped[0] or {} if scoped is not None else {}, backend)
    except Exception:  # noqa: BLE001 - an unreadable file is treated as a loss
        logger.warning(
            "worker spec of %r could not be read for its guards", member_id, exc_info=True
        )
        return (GUARD_UNREADABLE,)
    return tuple(g for g in _GUARD_ORDER if g in guards)


def start_guards(
    backend: str,
    folder: str = "",
    *,
    agent: str | None = None,
    execution: Any = None,
    member_id: str = "",
    session_key: str = "",
    provider: Any = None,
    fallback: str = "",
    default: str = DEFAULT_AGENT,
) -> tuple[str, tuple[str, ...]]:
    """``(agent, lost guards)`` of a start on *backend*; every start is judged here.

    The agent: on a session's *provider*, as :func:`_started_agent` names it; else
    as the start runs it (``requested_start_agent``), else *default*.
    A bot's own worker is read as its merged spec: by *session_key* once the
    session exists, else by *member_id* or the worker execution's. Every other
    agent is read by name in *folder*. Blocking file reads.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT, is_own_worker_execution
    from kiro_crew.mate_worker import spawn_worker_execution as as_worker

    if provider is not None:
        name = _started_agent(provider, agent, default)
    else:
        name = requested_start_agent(agent, execution, fallback) or default
    worker: Any = as_worker(execution) or execution
    if not member_id and name == MATE_WORKER_AGENT and is_own_worker_execution(worker):
        member_id = str(worker.member_id)
    if member_id and not session_key:
        return name, worker_lost_guards(member_id, backend)
    return name, lost_guards(name, folder, backend, session_key)


# --- What configuration gives ----------------------------------------------------


def run_origin(session_key: str, state: Any = None) -> str:
    """The chat a delegated session's work came from.

    A workflow step's key names its run, whose registry entry records the chat that
    started it (as ``subagent_wiring._spawn_parent_slot`` reads it); any other key
    is its own origin. ``""`` when the run is unknown. The run is read from *state*,
    else from the dashboard state ``slack.handler`` holds, which only a gateway with
    Slack installs.
    """
    if not session_key.startswith(_WORKFLOW_STEP_PREFIXES):
        return session_key
    from kiro_crew.slack.handler import get_dashboard_state

    run_id = session_key.split(":", 2)[1]
    try:
        source = state if state is not None else get_dashboard_state()
        service = getattr(source, "workflow_service", None)
        registry = getattr(service, "registry", None)
        handle = registry.get(run_id) if run_id and registry is not None else None
    except Exception:  # noqa: BLE001 - an unknown run has no origin
        logger.debug("origin of workflow run %s unknown", run_id, exc_info=True)
        return ""
    return str(getattr(handle, "session_key", "") or "")


def allowed_cwd_roots(config: Any) -> list[str]:
    """The ``allowed_roots`` ``validate_cwd`` takes, from a *config* the caller loaded.

    A config file that does not parse loads as the declared defaults
    (``config.unparsed.read_as_defaults``), and the default here is the shipped
    roots, so an owner's ``[]`` (overrides off) would read as on for the length of
    the tear. Such a load answers ``[]``, as every caller already does when the
    load raises: no ``cwd`` override is admitted until the file parses again.
    """
    from kiro_crew.config.unparsed import read_as_defaults

    if read_as_defaults(config):
        return []
    return list(config.agent.subagent_cwd_allowed_roots or [])


def _config_or_none() -> Any:
    """The configuration, or ``None`` when it cannot be read.

    Every reader here takes ``None``: it gives no configured backend and no planned
    one, so an agent with no guards is never failed by it, and one with a lost guard
    is judged on a backend nothing configures.
    """
    from kiro_crew.config import KiroCrewConfig

    try:
        return KiroCrewConfig.load()
    except Exception:  # noqa: BLE001 - an unreadable config configures nothing
        logger.warning("configuration could not be read for the backend guards", exc_info=True)
        return None


def _configured_for(session_key: str, config: Any) -> str | None:
    """The backend configuration gives *session_key*: a bot's pin, the member route, the default.

    Not the session's own pick (``members.session_backend_pick``): a pick is written
    only for the ``backend`` a ``session_create`` / ``work_dispatch`` caller named
    (``session_create.create_session``), so it is the calling agent's choice and never
    a person's. shortcut: every pick is a tool caller's today; when a person can pick
    a chat's backend, record who picked and count a person's pick here.
    """
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import select_provider_backend

    if config is None:
        return None
    try:
        return select_provider_backend(
            session_key,
            config.agent.member_acp_backend,
            config.agent.acp_backend,
            crew_backend=crewmate_backend_pin(config, session_key),
            required_pick=None,
        )
    except Exception:  # noqa: BLE001 - a backend that cannot start is no configured one
        logger.debug("configured backend of %s unknown", session_key, exc_info=True)
        return None


def configured_backends(origin_key: str, execution: Any, config: Any) -> frozenset[str]:
    """The backends configuration gives a sub-agent run.

    What it gives the chat the work came from (:func:`_configured_for`: a bot's
    pin, the member route, the default; never the chat's own pick), with a
    workflow step's key resolved to its run's origin (:func:`run_origin`); and what
    it gives this run when the run names no backend (``subagent_start_backend``).
    An origin that cannot be established adds nothing, and a config that could not
    be read (``None``) gives nothing.
    """
    from kiro_crew.mate_worker import subagent_start_backend

    if config is None:
        return frozenset()
    out: set[str] = set()
    origin = run_origin(origin_key) if origin_key else ""
    if origin:
        chosen = _configured_for(origin, config)
        if chosen is not None:
            out.add(chosen)
    try:
        out.add(subagent_start_backend(config, execution, None))
    except Exception:  # noqa: BLE001 - a pin that cannot start gives nothing
        logger.debug("configured start backend unknown", exc_info=True)
    return frozenset(out)


def step_configured_backends(origin_key: str, step_key: str, config: Any) -> frozenset[str]:
    """The backends configuration gives a workflow step: its run's chat's, and its own key's."""
    out = {_configured_for(key, config) for key in (run_origin(origin_key), step_key) if key}
    return frozenset(b for b in out if b is not None)


# --- The words -------------------------------------------------------------------


def _label(backend: str) -> str:
    """The name the backend picker shows for *backend*."""
    from kiro_crew.agent_sdk.backends import backend_to_stored
    from kiro_crew.crewmate_harness import harness_label

    return harness_label(backend_to_stored(backend))


def _joined(names: tuple[str, ...]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


#: A guard as a person reads it, where its own name is an agent-file term.
_GUARD_WORDS = {GUARD_HOOK: "check before each tool call"}

#: Where the install's harness is chosen, by its on-screen labels.
PLACE_SETTINGS = "Settings > Agent Harness"
#: Where a bot's own harness is chosen, by its on-screen labels.
PLACE_BOT = "the bot's Profile > Agent harness"

#: ``meta.kind`` of a notice row whose dashboard copy links to where the harness is chosen.
NOTICE_KIND = "backend_guards"
#: ``meta.place`` of that row: Settings > Agent Harness (``website/src/pages/chat/BackendGuardNotice.tsx``).
NOTICE_PLACE_SETTINGS = "agent_harness"


def guard_sentence(agent: str, lost: tuple[str, ...], backend: str) -> str:
    """What does not run for *agent* on *backend*, as a person reads it."""
    where = _label(backend)
    if GUARD_UNREADABLE in lost:
        return (
            f"{agent}'s agent file can't be read, so its checks and limits may not apply "
            f"on {where}."
        )
    words = tuple(_GUARD_WORDS.get(name, name) for name in lost)
    if lost == (GUARD_HOOK,):
        return f"{agent}'s {words[0]} doesn't run on {where}."
    return f"{agent}'s {_joined(words)} don't apply on {where}."


def _runs_elsewhere(lost: tuple[str, ...], other: str | None) -> str:
    """Which installed harness runs *lost* (:func:`harness_that_runs`); ``""`` when unknown."""
    if other is None:
        return ""
    if lost == (GUARD_HOOK,):
        return f"The check runs on {other}." if other else "No installed agent harness runs it."
    return f"They apply on {other}." if other else ""


def _approving(lost: tuple[str, ...]) -> str:
    """What approving the prompt does: this one run goes ahead, the next is asked again."""
    what = "the check" if lost == (GUARD_HOOK,) else "them"
    return (
        f"Approving lets only this sub-agent run go ahead without {what}; the next one asks again."
    )


def guard_prompt(agent: str, lost: tuple[str, ...], backend: str, other: str | None = None) -> str:
    """The line on an approval prompt: :func:`guard_sentence`, the harness that runs *lost*,
    then what approving does (:func:`_approving`)."""
    sentence = guard_sentence(agent, lost, backend)
    if GUARD_UNREADABLE in lost:
        return f"{sentence} {_approving(lost)}"
    parts = (sentence, _runs_elsewhere(lost, other), _approving(lost))
    return " ".join(part for part in parts if part)


def guard_notice(
    agent: str,
    lost: tuple[str, ...],
    backend: str,
    other: str | None = None,
    place: str = PLACE_SETTINGS,
) -> str:
    """The line said once on a configured backend: :func:`guard_sentence`, then the way forward.

    The harness that runs *lost*, and when one is named, where to switch (*place*);
    ``place=""`` ends the line before it, for a row that links to the place.
    """
    sentence = guard_sentence(agent, lost, backend)
    if GUARD_UNREADABLE in lost:
        return f"{sentence} Fix the agent file."
    parts = [sentence, _runs_elsewhere(lost, other)]
    if other and place:
        parts.append(f"Switch in {place}.")
    return " ".join(part for part in parts if part)


def notice_meta(agent: str, lost: tuple[str, ...], backend: str, other: str) -> dict[str, str]:
    """The ``meta`` of a chat's notice row that links to Settings > Agent Harness.

    ``copy`` is the text the dashboard draws before the link; the row's own text
    names the place in words, for a host with no link and for channel mirrors.
    """
    return {
        "kind": NOTICE_KIND,
        "place": NOTICE_PLACE_SETTINGS,
        "copy": guard_notice(agent, lost, backend, other, place=""),
    }


def harness_that_runs(lost: tuple[str, ...], backend: str, config: Any) -> str | None:
    """The picker label of one installed harness that runs what *backend* loses.

    A harness runs it when the loss is only the ``preToolUse`` hook and it runs the
    agent file's hooks (:func:`_runs_spec_hooks`), or when the loss includes a
    limit and it is Kiro CLI, which reads the agent file itself. Candidates are the
    harnesses this deployment may select that can start on this machine (the spawn
    probe's set, ``acp_failover_chain._available_backends``), never *backend*. Of
    those: the install's default harness (``agent.acp_backend``), else Kiro Agent,
    else the first by its picker label. ``""`` when none runs a lost hook; ``None``
    when it is not known (an unreadable agent file, a probe that failed, a lost
    limit with Kiro CLI not among the candidates).
    Blocking: probes the machine.
    """
    from kiro_crew.acp_failover_chain import _available_backends
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKEND_KAS,
        ACP_BACKEND_KIRO,
        resolve_selected_backend,
    )

    if not lost or GUARD_UNREADABLE in lost:
        return None
    try:
        # ``""`` (no choice) runs KAS, so it is the same harness as ``kas``, never
        # another one to switch to.
        runs_on = resolve_selected_backend(backend)
        available = [b for b in _available_backends() if resolve_selected_backend(b) != runs_on]
        if lost == (GUARD_HOOK,):
            runs = [b for b in available if _runs_spec_hooks(b)]
        elif ACP_BACKEND_KIRO in available:
            runs = [ACP_BACKEND_KIRO]
        else:
            # shortcut: for a lost limit only Kiro CLI is checked, so without it the answer is
            # not known; naming another needs the agent's file at this point
            return None
        default = str(config.agent.acp_backend) if config is not None else ACP_BACKEND_KAS
        for preferred in (default, ACP_BACKEND_KAS):
            if preferred in runs:
                return _label(preferred)
        return min((_label(b) for b in runs), default="")
    except Exception:  # noqa: BLE001 - an unknown answer leaves the sentence out
        logger.debug("harness that runs the lost guards unknown", exc_info=True)
        return None


def _way_forward(lost: tuple[str, ...], backend: str, origin_key: str) -> tuple[str | None, str]:
    """``(harness that runs lost, place to switch)`` for the line said to *origin_key*.

    The place is a bot's own setting when configuration gives the origin chat a
    bot's harness (``crewmate_backend_pin``), else Settings. Blocking reads.
    """
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable, crewmate_backend_pin

    config = _config_or_none()
    origin = run_origin(origin_key) if origin_key else ""
    place = PLACE_SETTINGS
    try:
        if origin and config is not None and crewmate_backend_pin(config, origin) is not None:
            place = PLACE_BOT
    except CrewmateHarnessUnavailable:  # a bot's pin that cannot start is still the bot's
        place = PLACE_BOT
    except Exception:  # noqa: BLE001 - an unknown source keeps the install's place
        logger.debug("harness source of %s unknown", origin, exc_info=True)
    return harness_that_runs(lost, backend, config), place


def guard_refusal(agent: str, lost: tuple[str, ...], backend: str) -> str:
    """What the calling agent reads when nobody could confirm the start."""
    reason = guard_sentence(agent, lost, backend).removesuffix(".")
    return (
        f"spawn refused: {reason}, and nobody could be asked to confirm it. "
        f"Start {agent} on a backend that runs its guards."
    )


def guard_chat_refusal(agent: str, lost: tuple[str, ...], backend: str) -> str:
    """What the calling agent reads when a new chat of *agent* on *backend* is refused."""
    return (
        f"{guard_sentence(agent, lost, backend)} Leave out `backend` to open it on the "
        f"configured backend, or start {agent} with spawn_run from a chat where a person "
        "can approve it."
    )


class BackendGuardHold(str):
    """The sentence the person reads, as one of the spawn gate's held reasons.

    ``refusal`` is the text the calling agent reads when nobody could be asked;
    ``consent`` is what an approval of it records on the run; ``other`` is the
    harness that runs what is lost (:func:`harness_that_runs`), read off the loop
    with the reading, or ``None`` when it was not. Found among the held
    reasons by type (:func:`guard_hold_in`), so it is never read as a bot's held
    limit; copies and pickles keep the type and every field.
    """

    refusal: str
    consent: Consent
    other: str | None

    def __new__(
        cls, agent: str, backend: str, lost: tuple[str, ...], other: str | None = None
    ) -> "BackendGuardHold":
        hold = super().__new__(cls, guard_prompt(agent, lost, backend, other))
        hold.refusal = guard_refusal(agent, lost, backend)
        hold.consent = (agent, backend, lost)
        hold.other = other
        return hold

    def __getnewargs__(  # type: ignore[override]
        self,
    ) -> tuple[str, str, tuple[str, ...], str | None]:
        return (*self.consent, self.other)


class _GuardReadings(str):
    """Readings of :func:`lost_guards` made off the loop, carried in the held reasons.

    Keyed by the starting agent, admitted folder and backend, each ``(agent, lost,
    harness that runs lost)``; the gate takes the one for the placement it plans and
    reads again on a miss. Empty text, and never a held reason itself.
    """

    readings: dict[tuple[str, str, str], tuple[str, tuple[str, ...], str | None]]

    def __new__(cls) -> "_GuardReadings":
        made = super().__new__(cls, "")
        made.readings = {}
        return made

    def __getnewargs__(self) -> tuple[()]:  # type: ignore[override]
        return ()


def guard_hold_in(held: Any) -> BackendGuardHold | None:
    """The backend guard hold among the gate's *held* reasons, or ``None``."""
    return next((h for h in held or () if isinstance(h, BackendGuardHold)), None)


def consent_covers(consent: Any, agent: str, backend: str, lost: tuple[str, ...]) -> bool:
    """Whether an approval of *consent* covers *agent* on *backend* losing *lost*.

    The same agent and backend, and nothing lost outside the approved guards.
    """
    if not isinstance(consent, (tuple, list)) or len(consent) != 3:
        return False
    approved_agent, approved_backend, approved = consent
    return (
        approved_agent == agent
        and approved_backend == backend
        and isinstance(approved, (tuple, list))
        and set(lost) <= set(approved)
    )


def recorded_consent(value: Any) -> Consent | None:
    """A consent as a run's record holds it (``[agent, backend, [guards]]``), or ``None``."""
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    agent, backend, guards = value
    if not (
        isinstance(agent, str) and isinstance(backend, str) and isinstance(guards, list | tuple)
    ):
        return None
    return agent, backend, tuple(str(g) for g in guards)


# --- At admission ----------------------------------------------------------------


def _pool_cwd(manager: Any) -> str:
    return str(getattr(manager._sessions, "_pool_cwd", "") or "")


def _host_backend(manager: Any, parent_session_key: str) -> str | None:
    """The backend of the parent's live process a shared start is placed on, or ``None``."""
    from kiro_crew.apps.agent_launch import launch_provider_backend
    from kiro_crew.subagent_manager.turn_session import _parent_provider

    try:
        provider = _parent_provider(manager, parent_session_key)
    except Exception:  # noqa: BLE001 - an unknown placement is judged at the start
        logger.debug("parent process of %s unknown", parent_session_key, exc_info=True)
        return None
    return launch_provider_backend(provider) if provider is not None else None


def _dedicated_backend(config: Any, execution: Any, backend: str | None) -> str | None:
    from kiro_crew.mate_worker import subagent_start_backend

    try:
        return subagent_start_backend(config, execution, backend)
    except Exception:  # noqa: BLE001 - the run's own start refuses a pin that cannot start
        logger.debug("start backend of a spawn unknown", exc_info=True)
        return None


def _admitted_agent_and_folder(
    manager: Any, parent: str, agent: str, execution: Any, cwd: str
) -> tuple[str, str]:
    """The starting agent and effective folder of a spawn with an admitted cwd."""
    import os

    live = str(manager._sessions.get_agent(parent) or "") if parent else ""
    folder = cwd or _pool_cwd(manager)
    folder = os.path.normpath(folder) if folder else ""
    return requested_start_agent(agent, execution, live) or DEFAULT_AGENT, folder


def spawn_holds(
    manager: Any, parent: str, live_agent: str, params: dict, *, probe: bool = True
) -> tuple[str, ...]:
    """The held reasons of a spawn admitted with *params*, read off the loop.

    The parent bot's held ``subagent`` limits, and :func:`lost_guards` read for the
    run's agent on each backend it may be placed on (its dedicated start, and the
    parent's live process), with the harness that runs what is lost
    (:func:`harness_that_runs`; not read when *probe* is false), carried as one
    :class:`_GuardReadings` for the gate's :func:`admission_holds`. Blocking file
    I/O and probes: event-loop callers run it on a worker thread.
    """
    from kiro_crew.execution_context import execution_from_record
    from kiro_crew.mate_held_rules import held_spawn_limits
    from kiro_crew.platform.governance_profiles import poll_profiles_fresh

    # The gate reads the profiles from memory (``dashboard.approve_for_me.owner_allows``).
    poll_profiles_fresh()
    held: list[str] = []
    if parent:
        held.extend(held_spawn_limits(parent, manager._sessions.get_agent(parent) or live_agent))
    record = params.get("_execution_context")
    execution = execution_from_record({"execution_context": record}) if record else None
    agent, cwd = str(params.get("agent") or ""), str(params.get("cwd") or "")
    readings = _GuardReadings()
    backend = params.get("backend")
    config = _config_or_none()
    if cwd:
        from kiro_crew.subagent import validate_cwd

        resolved, error = validate_cwd(cwd, allowed_cwd_roots(config) if config else [])
        if error and params.get("conversation_key"):
            from kiro_crew.session_work_dir import conversation_run_dir

            resolved = conversation_run_dir(cwd, params["conversation_key"])
        if not resolved:
            return (*held, readings)
        cwd = resolved
    name, folder = _admitted_agent_and_folder(manager, parent, agent, execution, cwd)
    candidates = {
        _dedicated_backend(config, execution, backend),
        _host_backend(manager, parent) if backend is None and parent else None,
    }
    for candidate in candidates - {None}:
        assert candidate is not None
        started, lost = start_guards(candidate, folder, agent=name, execution=execution)
        other = harness_that_runs(lost, candidate, config) if lost and probe else None
        readings.readings[(name, folder, candidate)] = (started, lost, other)
    return (*held, readings)


def admission_holds(
    manager: Any,
    info: Any,
    starts_shared: bool,
    held: tuple[str, ...] | None,
    live_agent: str,
    config: Any,
) -> tuple[str, ...]:
    """The spawn gate's held reasons for *info*, with the backend guard hold when due.

    The placement is the one the run plans (*starts_shared*: the parent's process,
    else ``subagent_start_backend``). A hold when its agent loses a guard there, the
    backend is not one configuration gives (:func:`configured_backends`) and no
    consent on the run covers it. *held* is the entry's off-loop read
    (:func:`spawn_holds`); ``None`` reads it here, as a synchronous caller does.
    """
    if held is None:
        params = {
            "agent": info.agent,
            "cwd": info.cwd,
            "backend": info.backend,
            "_execution_context": info.execution_context.to_record(),
        }
        held = spawn_holds(manager, info.parent_session_key, live_agent, params, probe=False)
    if config is None:
        config = _config_or_none()
    found = next((h for h in held if isinstance(h, _GuardReadings)), None)
    reasons = tuple(h for h in held if not isinstance(h, _GuardReadings))
    execution = info.execution_context
    backend = (
        _host_backend(manager, info.parent_session_key)
        if starts_shared
        else _dedicated_backend(config, execution, info.backend)
    )
    if backend is None:
        # Unknown placement: the start judges the session it really obtains.
        return reasons
    name, folder = _admitted_agent_and_folder(
        manager, info.parent_session_key, info.agent, execution, info.cwd
    )
    judged = found.readings.get((name, folder, backend)) if found is not None else None
    if judged is None:
        # Read here with no probe: the hold then names no harness that runs it.
        judged = (*start_guards(backend, folder, agent=name, execution=execution), None)
    agent, lost, other = judged
    if not lost or consent_covers(info.guard_consent, agent, backend, lost):
        return reasons
    if backend in configured_backends(
        info.root_session_key or info.parent_session_key, execution, config
    ):
        return reasons
    return (*reasons, BackendGuardHold(agent, backend, lost, other))


def refused(info: Any, held: Any, reason: str) -> dict[str, str]:
    """The security-log metadata of a spawn refused for want of an approver.

    With a backend guard hold among *held*, *info*'s error becomes the hold's
    refusal and the reason :data:`REFUSED_REASON`; otherwise *reason* is kept.
    """
    hold = guard_hold_in(held)
    if hold is not None:
        info.error = hold.refusal
        reason = REFUSED_REASON
    return {"subagent_id": info.id, "reason": reason}


def rejection_meta(
    info: Any, held: Any, no_surface_error: str, by: str, cause: str
) -> dict[str, str]:
    """The security-log metadata of a held spawn prompt that ended unapproved.

    A prompt under a backend guard hold that nobody could be asked (no surface, or
    the host deciding with nobody asked) is refused with the hold's refusal. One
    shown to a person whose window closed (*cause* ``DENY_CAUSE_APPROVAL_TIMEOUT``)
    ends as any timed-out spawn prompt does.
    """
    nobody_asked = by == "host" and cause != DENY_CAUSE_APPROVAL_TIMEOUT
    if guard_hold_in(held) is not None and (no_surface_error or nobody_asked):
        return refused(info, held, "no_approval_surface")
    meta = {"subagent_id": info.id}
    if no_surface_error:
        meta["reason"] = "no_approval_surface"
    return meta


def host_answer(answer: Any, held: Any) -> tuple[bool, str, str]:
    """``(approved, by, cause)`` for a host's own decision on a spawn prompt.

    A prompt held for a backend guard is a person's to answer, so a host decision
    on it is a refusal whatever it says, and records no consent. *cause* is
    ``DENY_CAUSE_APPROVAL_TIMEOUT`` when the prompt was shown and its window closed.
    """
    return bool(answer.approved) and guard_hold_in(held) is None, "host", answer.cause


def with_hold_sentence(description: str, held: Any) -> str:
    """The approval prompt's *description*, after the hold's sentence when there is one.

    The sentence comes first, on the same line: the dashboard reads the task as the
    text after the first ``spawn_run(`` (``website/src/utils/spawnApprovalText.ts``)
    and shows what precedes it on the pending card.
    """
    hold = guard_hold_in(held)
    return f"{hold} {description}" if hold is not None else description


async def record_consent(manager: Any, info: Any, held: Any) -> None:
    """Keep the person's approval on *info* even if its ``state.json`` cannot be written.

    The run's folder lies under the ``subagents`` leaf, which sandboxed code cannot
    write. A continuation and a retry carry it on (``_guard_consent``).
    """
    hold = guard_hold_in(held)
    if hold is None:
        return
    info.guard_consent = hold.consent
    agent, backend, lost = hold.consent
    try:
        await manager._write_state_off_loop(
            info, "guard consent", guard_consent=[agent, backend, list(lost)]
        )
    except Exception:  # noqa: BLE001 - the run writes its consent again at session start
        logger.warning("guard consent could not be saved at approval", exc_info=True)


# --- At the start ----------------------------------------------------------------


async def check_start(
    coord: Any, info: Any, session_key: str, agent: str, backend: str | None
) -> None:
    """Refuse a sub-agent start planned on *backend* that needs a person and has no consent.

    Called before the session is asked for, on each arm ``acquire_session`` takes.
    """
    if backend is None:
        return
    await _judge_run(coord, info, agent, backend, session_key=session_key, say=False)


async def planned_dedicated_backend(info: Any) -> str | None:
    """The backend a dedicated start of *info* is planned on (``subagent_start_backend``)."""

    def _read() -> str | None:
        return _dedicated_backend(_config_or_none(), info.execution_context, info.backend)

    return await asyncio.to_thread(_read)


def planned_host_backend(coord: Any, info: Any) -> str | None:
    """The backend of the parent's process a shared start of *info* is placed on."""
    return _host_backend(coord._manager, info.parent_session_key)


def _started_agent(provider: Any, agent: str | None, default: str) -> str:
    from kiro_crew.agent_sdk.spec_hooks import running_agent

    if not agent:
        # Only an unnamed claim inherits the agent of the warm ACP process.
        launched = getattr(getattr(provider, "client", None), "_agent", None)
        agent = launched if isinstance(launched, str) else None
    return running_agent(provider, agent or default)


async def check_started(coord: Any, info: Any, session_key: str, agent: str, client: Any) -> None:
    """Judge the backend of the session a sub-agent run obtained, before its first prompt.

    Refuses (the run fails, and its teardown closes the session) when the start
    needs a person; writes the line once when the backend is a configured one.
    A provider that names no backend is judged on the backend its arm planned.
    """
    from kiro_crew.apps.agent_launch import launch_provider_backend

    backend = launch_provider_backend(client)
    if backend is None:
        backend = (
            planned_host_backend(coord, info)
            if getattr(info, "_session_sharing", False)
            else await planned_dedicated_backend(info)
        )
    if backend is None:
        return
    cwd = getattr(client, "cwd", "")
    folder = cwd if isinstance(cwd, str) else ""
    await _judge_run(
        coord,
        info,
        agent,
        backend,
        session_key=session_key,
        say=True,
        folder=folder,
        provider=client,
    )


async def _judge_run(
    coord: Any,
    info: Any,
    agent: str,
    backend: str,
    *,
    session_key: str,
    say: bool,
    folder: str = "",
    provider: Any = None,
) -> None:
    folder = folder or info.cwd or _pool_cwd(coord._manager)

    def _read() -> tuple[str, tuple[str, ...], bool]:
        name, lost = start_guards(
            backend, folder, agent=agent, session_key=session_key, provider=provider
        )
        if not lost:
            return name, lost, False
        configured = backend in configured_backends(
            info.root_session_key or info.parent_session_key,
            info.execution_context,
            _config_or_none(),
        )
        return name, lost, configured

    agent, lost, configured = await asyncio.to_thread(_read)
    if not lost:
        if say:
            _tell_checkout_loss(
                agent, folder, backend, info.root_session_key or info.parent_session_key, info
            )
        return
    if configured:
        if say:
            await say_once(
                agent, backend, lost, info.root_session_key or info.parent_session_key, info
            )
        return
    if consent_covers(info.guard_consent, agent, backend, lost):
        if say:
            # The run's record now exists: a continuation after a restart reads it there.
            approved_agent, approved_backend, approved = info.guard_consent
            await coord._manager._write_state_off_loop(
                info,
                "guard consent",
                guard_consent=[approved_agent, approved_backend, list(approved)],
            )
        return
    from kiro_crew.sel import sel

    sel().log_tool_invocation(
        session_key=info.parent_session_key,
        source="subagent",
        tool_name="spawn_run",
        outcome="rejected_spawn",
        metadata={"subagent_id": info.id, "reason": REFUSED_REASON},
    )
    raise RuntimeError(guard_refusal(agent, lost, backend))


def _step_verdict(
    provider: Any, agent: str | None, folder: str, backend: str, key: str, origin_key: str
) -> tuple[str, tuple[str, ...], bool]:
    """``(agent, lost, configured)`` of a workflow step on *backend*. Blocking reads.

    What is lost is read first (:func:`start_guards`); the configuration only when
    something is.
    """
    from kiro_crew.workflows.shared_nodes import _DEDICATED_DEFAULT_AGENT as default

    name, lost = start_guards(
        backend, folder, agent=agent, session_key=key, provider=provider, default=default
    )
    if not lost:
        return name, lost, False
    return name, lost, backend in step_configured_backends(origin_key, key, _config_or_none())


def _planned_step_backend(key: str, backend_kwargs: dict | None) -> str | None:
    """The backend a dedicated start of step *key* takes: its override, else the gate's pick.

    ``None`` when neither is known, a config that cannot be read included.
    """
    override = (backend_kwargs or {}).get("backend_override")
    return override if override is not None else _configured_for(key, _config_or_none())


async def _end_step_session(sessions: Any, key: str, opened: bool) -> None:
    """Give back a refused step's lease; close the session when it is the step's own.

    *opened* is false for a named session (``session=``): its conversation outlives
    the step, so only the lease is returned and its resume record stays.
    The lease is released here, in the task that holds the claim
    (``SessionManager.release`` settles the calling task's attempt). Only the close
    is shielded, so a cancellation does not stop it once it began.
    """
    from kiro_crew.workflows.shared_nodes import forget

    forget(key)
    try:
        sessions.release(key, cleanup=opened)
    except Exception:  # noqa: BLE001 - the close below is still attempted
        logger.debug("workflow step %s: release after a guard refusal failed", key)
    if opened:
        try:
            await asyncio.shield(sessions.destroy(key))
        except Exception:  # noqa: BLE001 - the refusal stands whatever the teardown does
            logger.debug("workflow step %s: teardown after a guard refusal failed", key)


async def judge_step_session(
    sessions: Any,
    key: str,
    provider: Any,
    *,
    agent: str | None,
    cwd: str | None,
    origin_key: str,
    opened: bool,
    backend_kwargs: dict | None = None,
    on_notice: Callable[[str], None] | None = None,
) -> None:
    """Judge the session a workflow step obtained, before its first prompt.

    A step has nobody to ask: on a backend configuration gives, the line is written
    once; on any other backend that loses a guard the step fails with
    ``WorkflowSpawnRefused``. The agent is the one the session really runs, so an
    unnamed step on a warm pooled process is judged as the pool's agent. A provider
    that names no backend is judged on the planned one (:func:`_planned_step_backend`).
    On a refusal, and on any exit while the judgement runs (a cancellation
    included), the step's lease is given back in this task and the step's own session
    (*opened*) is closed; a named session stays, and its next step is judged again.
    """
    from kiro_crew.apps.agent_launch import launch_provider_backend

    def _read(
        asked: str | None, folder: str, named: str | None
    ) -> tuple[str | None, str, tuple[str, ...], bool]:
        backend = named if named is not None else _planned_step_backend(key, backend_kwargs)
        if backend is None:
            return None, "", (), False
        return (backend, *_step_verdict(provider, asked, folder, backend, key, origin_key))

    try:
        get_agent = getattr(sessions, "get_agent", None)
        claimed = get_agent(key) if callable(get_agent) else ""
        asked = (claimed if isinstance(claimed, str) else "") or agent
        own_cwd = getattr(provider, "cwd", "")
        folder = (own_cwd if isinstance(own_cwd, str) else "") or cwd or ""
        named = launch_provider_backend(provider)
        backend, name, lost, configured = await asyncio.to_thread(_read, asked, folder, named)
        if backend is not None and not lost:
            _tell_checkout_loss(name, folder, backend, origin_key, on_notice=on_notice)
        if backend is None or not lost:
            return
        if configured:
            await say_once(name, backend, lost, origin_key, on_notice=on_notice)
            return
    except BaseException:
        await _end_step_session(sessions, key, opened)
        raise
    from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused

    logger.warning("workflow agent step refused: its backend runs without its guards")
    await _end_step_session(sessions, key, opened)
    raise WorkflowSpawnRefused(guard_refusal(name, lost, backend))


#: The checkout-agent lines being worked out (:func:`_tell_checkout_loss`), held so a
#: pending one is not collected before it is said.
_telling: set["asyncio.Task[None]"] = set()
#: The (agent, backend, folder) each pending line is for: a start of one already
#: pending adds no line task, so racing or repeated starts add no read and no probe.
_telling_for: dict[tuple[str, str, str], "asyncio.Task[None]"] = {}
#: How many line tasks may be pending at once, over every (agent, backend, folder);
#: a start past it adds none, so its line is dropped.
LINE_TASKS_MAX = 16
#: How many of the lines' blocking reads (the checkout read, the said check, the
#: harness probe) run at once, each on a daemon thread of its own and never on the
#: event loop's default executor, which every start shares. A read past it is
#: dropped, not queued.
LINE_THREADS_MAX = 2
#: How long a line task waits for one blocking read before it gives the line up. A
#: read that never returns keeps its thread, one of :data:`LINE_THREADS_MAX`.
LINE_READ_TIMEOUT_S = 30.0
_line_threads = threading.BoundedSemaphore(LINE_THREADS_MAX)
#: When each (agent, backend, folder) last had its line worked out to the end (said,
#: already said, or nothing lost), on the monotonic clock: a start within
#: :data:`LINE_REPEAT_S` of it adds no line task. At most :data:`LINE_PAIRS_MAX`
#: pairs are kept, the oldest dropped first.
_told_at: dict[tuple[str, str, str], float] = {}
LINE_REPEAT_S = 60.0
LINE_PAIRS_MAX = 256


class _LineDropped(Exception):
    """Every line thread is busy, so this read is not run."""


async def _line_read(fn: Callable[..., Any], *args: Any) -> Any:
    """*fn(*args)* on a line thread (:data:`LINE_THREADS_MAX`), awaited for at most
    :data:`LINE_READ_TIMEOUT_S`. Raises :class:`_LineDropped` when every line thread is
    busy and :class:`TimeoutError` when the read takes longer.

    A daemon thread, so a read that never returns holds up no gateway exit.
    """
    if not _line_threads.acquire(blocking=False):
        raise _LineDropped
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    def _settle(result: Any, error: BaseException | None) -> None:
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)

    def _run() -> None:
        try:
            try:
                result, error = fn(*args), None
            except BaseException as exc:  # noqa: BLE001 - handed to the awaiting task
                result, error = None, exc
        finally:
            _line_threads.release()
        try:
            loop.call_soon_threadsafe(_settle, result, error)
        except RuntimeError:  # the loop closed meanwhile: nobody waits for it
            pass

    try:
        threading.Thread(target=_run, name="checkout-line", daemon=True).start()
    except BaseException:
        _line_threads.release()
        raise
    return await asyncio.wait_for(future, LINE_READ_TIMEOUT_S)


async def _said_read(fn: Callable[..., Any], *args: Any) -> Any:
    """:func:`_line_read` for :func:`say_once`'s said check and mark; a mark that finds
    every line thread busy runs on the default executor, so a written line is always
    marked and never said twice."""
    try:
        return await _line_read(fn, *args)
    except _LineDropped:
        if fn is not mark_said:
            raise
        return await asyncio.to_thread(fn, *args)


def _tell_checkout_loss(
    agent: str,
    folder: str,
    backend: str,
    origin_key: str,
    info: Any = None,
    *,
    on_notice: Callable[[str], None] | None = None,
) -> None:
    """Say a checkout-only agent's lost limits (:func:`checkout_lost_limits`) once.

    Beside the start, never in its way: the read and the line run as their own task,
    so the start neither waits for them nor fails with them. One task per (agent,
    backend, folder) is pending at a time and at most :data:`LINE_TASKS_MAX` in all; a
    start past either adds none. The checkout read, the said check and the harness probe
    run on the line threads (:func:`_line_read`) before :func:`say_once`'s lock,
    which then covers only the said check and the write. When every line thread is
    busy, or the checkout read or said check outlasts :data:`LINE_READ_TIMEOUT_S`, the
    line is dropped; a probe that outlasts it leaves the line naming no harness.
    """
    pair = (agent, backend, folder)
    if pair in _telling_for or len(_telling_for) >= LINE_TASKS_MAX:
        return
    told_at = _told_at.get(pair)
    if told_at is not None and time.monotonic() - told_at < LINE_REPEAT_S:
        return

    def _worked_out() -> None:
        _told_at.pop(pair, None)
        _told_at[pair] = time.monotonic()
        while len(_told_at) > LINE_PAIRS_MAX:
            del _told_at[next(iter(_told_at))]

    async def _tell() -> None:
        try:
            told = await _line_read(checkout_lost_limits, agent, folder, backend)
            if not told:
                _worked_out()
                return
            if getattr(info, "done", False):
                return
            place = _line_place(origin_key, info, on_notice)
            if place is None:
                return
            if await _line_read(already_said, agent, backend, told, place[0]):
                _worked_out()
                return
            try:
                way = await _line_read(_way_forward, told, backend, origin_key)
            except asyncio.TimeoutError:  # the loss is known; only the harness to name is not
                way = (None, PLACE_SETTINGS)
            # shortcut: a run that already ended has reported; one ending during
            # say_once's own reads keeps the line off its report and unsaid until a
            # restart. Upgrade by settling the line before the run's report if that shows.
            if not getattr(info, "done", False):
                await say_once(
                    agent,
                    backend,
                    told,
                    origin_key,
                    info,
                    on_notice=on_notice,
                    way=way,
                    off_loop=_said_read,
                )
                _worked_out()
        except (_LineDropped, asyncio.TimeoutError):
            logger.debug("checkout agent line for %r on %s dropped", agent, backend)
        except Exception:  # noqa: BLE001 - the line never stops a start
            logger.warning("checkout agent line could not be said", exc_info=True)

    task = asyncio.get_running_loop().create_task(_tell())
    _telling.add(task)
    _telling_for[pair] = task

    def _done(done: "asyncio.Task[None]") -> None:
        _telling.discard(done)
        if _telling_for.get(pair) is done:
            del _telling_for[pair]

    task.add_done_callback(_done)


def failover_members(info: Any, members: list[str]) -> list[str]:
    """The members of *members* a run-time failover hop may move *info* onto.

    Nobody is asked at a hop, so a member qualifies only when the run's agent loses
    nothing there or the member is a backend configuration gives. What is lost is
    read first; the configuration only when a member loses something. Blocking reads.
    """
    # shortcut: a hop reads a bot's worker as its stock file, not its merged spec, so
    # the respawned start can refuse a member this kept; pass the execution to
    # start_guards when a hop should be judged as its start is.
    agent = (
        requested_start_agent(info.agent, getattr(info, "execution_context", None)) or DEFAULT_AGENT
    )
    losing = {m for m in members if start_guards(m, info.cwd or "", agent=agent)[1]}
    if not losing:
        return list(members)
    configured = configured_backends(
        info.root_session_key or info.parent_session_key, info.execution_context, _config_or_none()
    )
    return [member for member in members if member not in losing or member in configured]


# --- Said once -------------------------------------------------------------------


def _said_path() -> Any:
    from kiro_crew.subagent_persistence import _subagents_dir

    return _subagents_dir() / _SAID_FILE


#: Where a set was said: a notice row in a chat, or a note on a result or a run's log.
SAID_IN_CHAT = "chat"
SAID_ON_RESULT = "result"


def _said_key(agent: str, backend: str, lost: Iterable[str], where: str) -> list[Any]:
    return [agent, backend, sorted(lost), where]


def _read_said() -> list[list[Any]]:
    try:
        data = json.loads(_said_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    said = data.get("said") if isinstance(data, dict) else None
    return [s for s in said if isinstance(s, list)] if isinstance(said, list) else []


def already_said(agent: str, backend: str, lost: Iterable[str], where: str) -> bool:
    """Whether the line for this set needs no saying *where*.

    A row in a chat ends it for every place; a note on a result (or a run's log)
    ends only more notes. A record that cannot be read says no.
    """
    lost = tuple(lost)
    try:
        said = _read_said()
    except Exception:  # noqa: BLE001 - an unreadable record means the line is written again
        logger.debug("guard line record unreadable", exc_info=True)
        return False
    places = {SAID_IN_CHAT, where}
    return any(_said_key(agent, backend, lost, place) in said for place in places)


def mark_said(agent: str, backend: str, lost: Iterable[str], where: str) -> None:
    """Record that the line for this set was written *where*. Never raises."""
    from kiro_crew import platform_compat
    from kiro_crew.atomic_write import atomic_write

    key = _said_key(agent, backend, lost, where)
    try:
        with _said_lock:
            try:
                said = _read_said()
            except Exception:  # noqa: BLE001 - a broken record is replaced
                said = []
            said = [s for s in said if s != key][-(_SAID_CAP - 1) :] + [key]
            path = _said_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            platform_compat.make_owner_only_dir(path.parent)
            atomic_write(path, json.dumps({"said": said}), restrict_to_owner=True)
    except Exception:  # noqa: BLE001 - a write that failed means the line is said again
        logger.warning("guard line record not written", exc_info=True)


def _line_place(
    origin_key: str, info: Any, on_notice: Callable[[str], None] | None
) -> tuple[str, Callable[[str, dict | None], object]] | None:
    """Where the line goes and how it is written, or ``None`` when there is no place.

    Into the origin chat as a notice row (with its ``meta``) when an open dashboard
    tab shows it (``_displaying_slot``, so a Task Runner result chat and a workflow
    result tab are found too); else on the sub-agent run's own result
    (``SubagentInfo.guard_note``, which its completion and ``spawn_status`` carry),
    or a workflow run's log (*on_notice*).
    """
    from kiro_crew.slack.handler import get_dashboard_state

    state: Any = get_dashboard_state()
    origin = run_origin(origin_key) if origin_key else ""
    slot = None
    if origin and state is not None:
        from kiro_crew.dashboard.state import _displaying_slot

        slot = _displaying_slot(state, origin)
    if slot is not None:
        from kiro_crew.dashboard.state import append_and_surface

        return SAID_IN_CHAT, lambda text, meta: append_and_surface(
            state, slot, "notice", text, "msg msg-info", meta=meta
        )
    if info is not None:
        return SAID_ON_RESULT, lambda text, _meta: setattr(info, "guard_note", text)
    if on_notice is not None:
        return SAID_ON_RESULT, lambda text, _meta: on_notice(text)
    return None


#: One lock per event loop: "was it said", the write and the mark happen under it,
#: so starts of the same set at once write one line.
_say_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)

#: Sets whose note is on a run that has not reported to its parent yet. Kept in
#: memory only: a restart before that report loses the note, so the next run says it.
_unreached: set[tuple[str, str, tuple[str, ...]]] = set()


async def say_once(
    agent: str,
    backend: str,
    lost: tuple[str, ...],
    origin_key: str,
    info: Any = None,
    *,
    on_notice: Callable[[str], None] | None = None,
    way: tuple[str | None, str] | None = None,
    off_loop: Callable[..., Awaitable[Any]] | None = None,
) -> None:
    """Write the line for (*agent*, *backend*, *lost*) unless it was said there before.

    Marked only after the line was really written, with where it was written and
    one security-log entry. *way* is :func:`_way_forward`'s answer when the caller
    worked it out before this lock, so its probe holds up no other line. *off_loop*
    runs the said check and the mark instead of ``asyncio.to_thread`` (the checkout
    line's own threads, :func:`_said_read`), so a lock it holds never waits behind
    the default executor's queue.
    """
    run_off_loop = off_loop if off_loop is not None else asyncio.to_thread
    loop = asyncio.get_running_loop()
    lock = _say_locks.setdefault(loop, asyncio.Lock())
    async with lock:
        try:
            place = _line_place(origin_key, info, on_notice)
        except Exception:  # noqa: BLE001 - no place to say it means it is said next time
            logger.warning("guard line has no place", exc_info=True)
            return
        if place is None:
            return
        where, write = place
        on_run = where == SAID_ON_RESULT and info is not None
        key = (agent, backend, tuple(sorted(lost)))
        if on_run and key in _unreached:
            return
        if await run_off_loop(already_said, agent, backend, lost, where):
            return
        if way is None:
            way = await asyncio.to_thread(_way_forward, lost, backend, origin_key)
        other, switch = way
        linked = where == SAID_IN_CHAT and switch == PLACE_SETTINGS
        try:
            write(
                guard_notice(agent, lost, backend, other, switch),
                notice_meta(agent, lost, backend, other) if linked and other else None,
            )
        except Exception:  # noqa: BLE001 - a line that could not be written is said next time
            logger.warning("guard line could not be written", exc_info=True)
            return
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=origin_key or "",
            operation="subagent.backend_guards_unapplied",
            outcome="ok",
            source="subagent",
            resources=f"agent={agent},backend={backend},guards={'|'.join(lost)},in={where}",
        )
        if on_run:
            # The note lives on the run until its outcome reaches the parent. A
            # later line on the same run (a failover hop) replaced the earlier one.
            note_unreached(info)
            _unreached.add(key)
            info._guard_said = key
            return
        await run_off_loop(mark_said, agent, backend, lost, where)


def note_reached(info: Any) -> "asyncio.Future[None] | None":
    """Record that *info*'s guard note reached its parent, off the loop. Never raises.

    Not awaited by the terminal report, so a cancellation there cannot skip the
    report's own settling. ``None`` when the run carries no unrecorded note.
    """
    key = getattr(info, "_guard_said", None)
    if key is None:
        return None
    info._guard_said = None
    agent, backend, lost = key
    try:
        done = asyncio.get_running_loop().run_in_executor(
            None, mark_said, agent, backend, lost, SAID_ON_RESULT
        )
    except Exception:  # noqa: BLE001 - not recorded means the next start says it again
        logger.warning("guard line record not written", exc_info=True)
        _unreached.discard(key)
        return None
    done.add_done_callback(lambda _done: _unreached.discard(key))
    return done


def note_unreached(info: Any) -> None:
    """Forget *info*'s guard note, which did not reach its parent: the next run says it.

    A wave member held for its digest keeps it, since the digest carries the note.
    """
    key = getattr(info, "_guard_said", None)
    if key is None or getattr(info, "_digest_held", False):
        return
    info._guard_said = None
    _unreached.discard(key)
