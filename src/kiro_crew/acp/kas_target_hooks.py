"""Whether the hooks an agent declares run on its calls as a native sub-agent.

On KAS Kiro Crew fires an agent spec's hooks at its own permission path, and only
those of the agent the session runs (``agent_sdk.spec_hooks.crew_fired_spec_hooks``).
An agent registered in the session's batch runs natively inside that agent's turn
when it is handed work, so the hooks its own spec declares never fire there, and
a target that declares a ``preToolUse`` hook is left out of the batch.

One case is no loss: every ``preToolUse`` hook the target declares is one the
session agent's own spec carries as the same entry. The turn fires that entry on
every permission request it raises, a native sub-agent's included, with that
call's own tool name and input, and an exit 2 refuses the call
(``turn_spec_hooks._fire``). The target's entry asks for what the entry covers,
as its own projection writes it, so no covered call is decided without a
request. Such a target is registered (:func:`hooks_left_out`).

The Hooks page's hooks and the ``~/.kiro/hooks`` files are no part of a spec.
They fire on every agent's turn, for a native sub-agent's requests too
(``ScriptHookStore.fire``, ``spec_hooks.merge_user_hook_files``), so they need
no cover.

The same entry is the whole record the hook runner reads: its event, matcher and
matcher mode, command, skills, timeout and output cap, that it is enabled, and
the kind of folder its spec came from (``spec_origin``), which decides how the
runner vets it. A hook runs in its session's directory and environment, which
are the session's for a native sub-agent as well. Left out of the comparison
(``_HOOK_NAMING_FIELDS``): ``id`` and ``name``, which carry the agent's name and
the entry's place in its file; ``spec_name``, a hook document's own label; and
the run statistics, which no spec sets. Matchers are compared as written: a wider
matcher on the session agent's entry is not counted as cover.

The policy's ``hooks`` list judges a hook by its agent's name, so the session
agent's entry being permitted says nothing about the target's. Each target hook
must be one the list lets run under the target's own name, numbered or stable,
stamped with ``spec_origin`` as its own turn stamps it, and on its event as the
target's own profile judges it (``hook_event_governance.hook_refusal_without_audit``).
An entry the two agents' profiles judge differently is two records. A refusal, or an answer
that cannot be had, leaves the target out. With no ``hooks`` list and the
capability on, every name is permitted. The projection and the claim-time check
ask without writing a decision row per hook.

The target's hooks must appear in the session agent's list in the same order,
each matched by an entry of its own, so a hook the target lists twice needs two
there. A hook on another event (``agentSpawn``, ``userPromptSubmit``,
``postToolUse``, ``stop``) does not keep a target out: nothing fires it for a
sub-agent's own start, prompt, calls or stop, but none of those can refuse a call
(``hooks.ScriptHook``: only a ``preToolUse`` exit 2 denies). :func:`declared_hooks`
names them, so the session-start notice can say which hooks such a target starts
without; the bundled shell-audit hook is not named.

A mode switch moves the session to another entry of the batch, and the turn then
fires that agent's hooks. So the question is asked from each registered target's
side too (:func:`unfired_under`): an agent of the batch whose hooks that target's
turn would not fire is denied to its sub-agent tool.

A live session keeps its batch, so the same question is asked again at each
turn's claim (:func:`native_targets_stale`): an agent the running agent may hand
work to, with a hook the running agent's spec does not carry, in either file's
present state, makes the session stale and it is re-projected before the turn
runs.
"""

from __future__ import annotations

import contextvars
import dataclasses
import functools
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.spec_hooks import CarriedNames

logger = logging.getLogger(__name__)

#: An agent's own enabled hooks as :func:`declared_hooks` reads them: its
#: ``preToolUse`` records and their own-name policy permissions in order, and
#: the other events it declares a hook on, as its file spells them, sorted; and
#: whether the policy lets each of those hooks run in a chat of its own.
OwnHooks = tuple[list[dict[str, Any]], tuple[str, ...], bool]

#: :func:`hooks_left_out`'s answers: every hook that needs to runs; a
#: ``preToolUse`` hook has no entry of its own; the hook policy refused one, or
#: its permission could not be checked.
RUN = ""
NOT_FIRED = "not-fired"
POLICY_REFUSED = "policy-refused"


#: The ``agents_dir_revision`` the outermost :func:`one_profile_snapshot` took before any read.
_SPEC_PIN: "contextvars.ContextVar[object]" = contextvars.ContextVar("kas_spec_pin")


def one_profile_snapshot(fn: Any) -> Any:
    """*fn* builds and compares its records under one ``pinned_profile_snapshot``, and
    one spec revision pinned before it reads a spec."""

    @functools.wraps(fn)
    def pinned(*args: Any, **kwargs: Any) -> Any:
        from kiro_crew import platform_compat
        from kiro_crew.agent_discovery import fresh_agents_dir_revision
        from kiro_crew.config.paths import kiro_agents_dir
        from kiro_crew.platform.governance_profiles import pinned_profile_snapshot

        outer = _SPEC_PIN.get("") == ""
        walk = None if platform_compat.IS_WINDOWS else fresh_agents_dir_revision  # never widens
        token = _SPEC_PIN.set(walk and walk(kiro_agents_dir())) if outer else None
        try:
            with pinned_profile_snapshot():
                return fn(*args, **kwargs)
        finally:
            if token is not None:
                _SPEC_PIN.reset(token)

    return pinned


@one_profile_snapshot
def declared_hooks(
    agent: str,
    spec: dict[str, Any],
    *,
    origin: str = "",
    folder: Path | None = None,
    session_key: str,
    carried: CarriedNames = frozenset(),
    checkout: str | None = None,
    spec_file: Path | None = None,
) -> OwnHooks:
    """*spec*'s own enabled ``preToolUse`` hooks, in order, each as the record the
    hook runner reads without its naming fields; and the other events it declares
    an enabled hook on, less the bundled shell-audit hook, and whether the policy
    lets each of those run.

    Each record carries where the spec came from (``spec_origin``): *origin*, or
    the one of the *folder* the spec was read from (``spec_hooks._user_dir_origin``).
    The hook runner vets a hook by it, so the same entry from another kind of
    folder is another hook. *carried* names hooks as the turn names them
    (``spec_hooks.spec_script_hooks``): only :func:`session_hooks` passes any.
    """
    from kiro_crew.acp.kas_parent_grants import _HOOK_NAMING_FIELDS
    from kiro_crew.agent_sdk.spec_hooks import (
        _OBJECT_EVENT_TO_HOOK_EVENT,
        _user_dir_origin,
        bundled_audit_hook_ids,
        fold_hook_files,
        mark_host_imports,
        spec_script_hooks,
    )
    from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE

    hooks = spec_script_hooks(agent, spec, carried=carried)
    hooks = [h for h in hooks if h.enabled and h.command.strip()]
    bundled = bundled_audit_hook_ids(agent, spec.get("hooks"), _OBJECT_EVENT_TO_HOOK_EVENT)
    pre = [h for h in hooks if h.event == HOOK_EVENT_PRE_TOOL_USE]
    spelled = {v: k for k, v in _OBJECT_EVENT_TO_HOOK_EVENT.items()}
    other = [h for h in hooks if h.event != HOOK_EVENT_PRE_TOOL_USE and h.id not in bundled]
    others = tuple(sorted({spelled.get(h.event, h.event) for h in other}))
    if folder is not None:
        origin = _user_dir_origin(folder)
    # Whether a chat of the agent's own would run them: the notice offers that chat only then.
    runs = all(
        _policy_permitted(each, session_key)
        and _surface_event(each, agent, session_key) is not False
        for each in (dataclasses.replace(h, spec_origin=origin) for h in other)
    )
    if not pre:
        return [], others, runs
    pre = mark_host_imports(pre, bundled, spec_file, spec.get("hooks"))
    try:  # with the hook files the runner folds into each (``joined``)
        pre, unread = fold_hook_files(pre, checkout)[: len(pre)], False
    except Exception:  # noqa: BLE001 - an unread hook file leaves each hook unproven
        unread = True
    omitted = _HOOK_NAMING_FIELDS | {"joined"}
    revision = _SPEC_PIN.get(None)
    pin = (revision, spec_file.name) if revision is not None and spec_file is not None else None
    stamped = [dataclasses.replace(h, spec_origin=origin, spec_revision=pin) for h in pre]
    records = [
        {
            **{k: v for k, v in dataclasses.asdict(h).items() if k not in omitted},
            "spec_origin": origin,
            "policy_permitted": not unread and _policy_permitted(each, session_key),
            "surface_event": _surface_event(each, agent, session_key),
        }
        for h, each in zip(pre, stamped)
    ]
    return records, others, runs


def _policy_permitted(hook: object, session_key: str) -> bool:
    """Whether the policy's events and ``hooks`` lists would let *hook* run under its own name.

    Asked as the hook runner asks it, without the decision row a run writes: the
    projection and each claim ask, and neither runs the hook. An answer that
    cannot be had reads as a refusal.
    """
    from kiro_crew.hook_event_governance import hook_agent, hook_refusal_without_audit, task_decided

    copies = (hook, *getattr(hook, "joined", ()))
    kept = getattr(hook, "command", "")  # the one command the runner checks and runs
    try:
        if len(copies) > 1 and task_decided(copies):  # the runner judges each copy
            return all(
                hook_refusal_without_audit(
                    session_key,
                    dataclasses.replace(c, command=kept),
                    hook_agent(c),
                    every_event=True,
                )
                is None
                for c in copies
            )
        return hook_refusal_without_audit(session_key, hook, hook_agent(hook)) is None
    except Exception:  # noqa: BLE001 - an unproven permission covers nothing
        logger.warning("sub-agent hook policy could not be checked; it covers no sub-agent")
        return False


@one_profile_snapshot
def session_hooks(agent: str, session_key: str, checkout: str | None = None) -> OwnHooks | None:
    """The hooks a turn fires from session agent *agent*'s own spec, or ``None``
    when that spec cannot be read.

    Read as the turn reads them (``spec_hooks._agent_spec_with_origin``, a
    crewmate's worker as its session's merged spec, named as the Bot-move ledger
    names them), less a folder agent's consented hooks: whether those fire follows
    the kind of turn.
    """
    from kiro_crew.agent_files import LITE_AGENT_FILENAME
    from kiro_crew.agent_sdk.spec_hooks import _agent_spec_with_origin
    from kiro_crew.mate_restriction_carry import session_hook_names

    if not agent:
        return [], (), True
    try:
        # These are KAS sessions, and KAS is sent Crew's own template for the
        # background helper, so its hooks are read as sent (``kas_folder`` set).
        lite = agent == Path(LITE_AGENT_FILENAME).stem
        read_from: list[Path] = []
        spec, origin = _agent_spec_with_origin(
            agent, None, session_key, kas_folder="" if lite else None, read_from=read_from
        )
        carried = session_hook_names(agent, session_key)
        return declared_hooks(
            agent,
            spec,
            origin=origin,
            session_key=session_key,
            carried=carried,
            checkout=checkout,
            spec_file=read_from[0] if read_from else None,
        )
    except Exception:  # noqa: BLE001 - the callers read ``None`` toward refusing
        logger.warning("spec hooks of %r could not be read; they cover no sub-agent", agent)
        return None


def session_cover(
    agent: str, session_key: str, checkout: str | None = None
) -> list[dict[str, Any]]:
    """The ``preToolUse`` records a turn fires from session agent *agent*'s own spec
    (:func:`session_hooks`), *checkout*'s hook files folded in. An unread spec covers nothing."""
    own = session_hooks(agent, session_key, checkout)
    return own[0] if own is not None else []


def hooks_left_out(own: OwnHooks, cover: list[dict[str, Any]]) -> str:
    """Why an agent's *own* ``preToolUse`` hooks would not all fire in a turn that
    fires *cover* (:func:`session_cover`), or :data:`RUN`.

    :data:`RUN` for an agent with no such hook. Otherwise each ``preToolUse`` hook
    must be one the hook policy is known to let run (:data:`POLICY_REFUSED`)
    and meet an entry of *cover* of its own, in order (:data:`NOT_FIRED`). A hook
    on another event refuses no call, so it is not asked about.
    """
    records = own[0]
    if not records:
        return RUN
    if any(not record["policy_permitted"] for record in records):
        return POLICY_REFUSED
    fired = iter(cover)
    return RUN if all(any(_covers(e, r) for e in fired) for r in records) else NOT_FIRED


def _covers(entry: dict[str, Any], record: dict[str, Any]) -> bool:
    """Whether *entry* covers *record*: the same hook, and where one is judged by the
    surface alone and the other by a task profile, each passing its event check. Where a
    copy came from (``host_import``) is already judged in its own checks, so not compared."""
    a, b = entry.get("surface_event"), record.get("surface_event")
    blank = {"surface_event": None, "host_import": None}
    if {**entry, **blank} != {**record, **blank}:
        return False
    return (a is None) == (b is None) or all(x is not False for x in (a, b))


def _surface_event(hook: Any, agent: str, session_key: str) -> "bool | None":
    """``None`` when a task profile decides *hook*, else whether the surface's events list allows it."""
    from kiro_crew.hook_event_governance import _event_refusal, deciding_agents, hook_origin

    origin = hook_origin(hook)
    if deciding_agents(agent, origin) != ("",):
        return None
    try:
        return not _event_refusal(session_key, hook.event, agent, origin, fail_closed=True)
    except Exception:  # noqa: BLE001 - an unproven permission covers nothing
        return False


@one_profile_snapshot
def unfired_under(
    agent: str, batch: dict[str, OwnHooks | None], session_key: str, checkout: str | None = None
) -> list[str]:
    """The agents of *batch* whose own ``preToolUse`` hooks a turn of *agent* would
    not fire, sorted. *batch* maps each agent to its :func:`declared_hooks`, or
    ``None`` for one whose hooks could not be read, which is always named."""
    others = {name: own for name, own in batch.items() if name != agent}
    if all(own is not None and not own[0] for own in others.values()):
        return []
    cover = session_cover(agent, session_key, checkout)
    return sorted(name for name, own in others.items() if own is None or hooks_left_out(own, cover))


@one_profile_snapshot
def native_targets_stale(
    provider: Any, agent: str, session_key: str, *, project_hooks: bool = True
) -> bool:
    """Whether an agent *provider*'s live session may hand work to declares, as its
    file stands now, a ``preToolUse`` hook that running agent *agent*'s turn does
    not fire.

    Asked of each entry of the registered batch that *agent*'s own entry does not
    deny to its sub-agent tool (``kas_subagent_rules.refuses_agent``): it is read again as the
    projection reads it and judged by :func:`hooks_left_out` against *agent*'s
    spec as it stands now. So the running agent losing or changing a hook, and a
    target gaining one, answer True, before and after a switch to another entry.
    A target whose file is gone declares nothing; one that cannot be read answers
    True, and the re-projection then leaves it out. With *project_hooks* False a
    target is read without its folder's consented hooks, as a turn that applies
    none reads it, whatever the batch kept. A running agent with no entry
    of its own (a KAS built-in mode) is not asked. Any other failure answers True:
    re-projecting is the safe direction. Blocking file I/O.
    """
    try:
        return _targets_stale(provider, agent, session_key, project_hooks)
    except Exception:  # noqa: BLE001 - re-projecting is the safe direction
        logger.warning("sub-agent hooks under %r could not be checked; re-projecting", agent)
        return True


def _targets_stale(provider: Any, agent: str, session_key: str, project_hooks: bool) -> bool:
    from kiro_crew.acp.kas_engine_subagent_target import KAS_HELPER_AGENT
    from kiro_crew.acp.kas_subagent_rules import refuses_agent
    from kiro_crew.agent_files import kas_wire_agent_id

    registered = getattr(provider, "kas_registered_agents", None)
    entries = [e for e in (registered if isinstance(registered, list) else ()) if _named(e)]
    running = next((e for e in entries if e["id"] == agent), None)
    runtime = getattr(provider, "_client", provider)
    # Only the helper this registration built for the running agent has no file
    # (``kas_shipped_helper_parent``); any other entry of its name is a target.
    handle = getattr(runtime, "_handle", None)
    helper_parent = getattr(handle, "kas_shipped_helper_parent", None)
    targets = [
        e["id"]
        for e in entries
        if running is not None
        and e["id"] != agent
        and not (e["id"] == KAS_HELPER_AGENT and helper_parent == agent)
        # A deny names the id the engine registered the agent under.
        and not refuses_agent(running, kas_wire_agent_id(e["id"]))
    ]
    if not targets:
        return False
    from kiro_crew.acp.harness.kas_spec_projection import resolve_projected_spec
    from kiro_crew.acp.kas_agents import KasAgentSpecAbsent
    from kiro_crew.config import paths as paths_mod

    cover: list[dict[str, Any]] | None = None
    agents_dir = paths_mod.kiro_agents_dir()
    # The folder the batch projected its targets from, which a shared runtime
    # keeps apart from the session's (``kas_project_hooks.person_turn_reprojects``).
    cwd = getattr(provider, "cwd", "")
    work_dir = str(getattr(runtime, "_work_dir", "") or (cwd if isinstance(cwd, str) else ""))
    project_hooks = project_hooks and _folder_hooks_projected(provider, session_key)
    for name in targets:
        try:
            read_from: list[Path] = []
            spec, folder = resolve_projected_spec(
                agents_dir, name, work_dir or None, project_hooks=project_hooks, read_from=read_from
            )
            checkout = work_dir if work_dir and project_hooks else None
            own = declared_hooks(
                name,
                spec,
                folder=folder,
                session_key=session_key,
                checkout=checkout,
                spec_file=read_from[0] if read_from else None,
            )
            if not own[0]:
                continue
            if cover is None:
                cover = session_cover(agent, session_key, checkout)
            why = hooks_left_out(own, cover)
            if why:
                logger.info(
                    "sub-agent %r declares a preToolUse hook %s; re-projecting the session",
                    name,
                    (
                        "the hook policy did not allow, or whether it may run could not be checked"
                        if why == POLICY_REFUSED
                        else f"the turn of {agent!r} is not known to run"
                    ),
                )
                return True
        except KasAgentSpecAbsent:
            continue
        except Exception:  # noqa: BLE001 - re-projecting is the safe direction
            logger.warning("spec of sub-agent %r could not be read; re-projecting", name)
            return True
    return False


def _folder_hooks_projected(provider: Any, session_key: str) -> bool:
    """Whether the batch *provider*'s session registered kept a folder agent's own hooks.

    As the projection decided it (``kas_spec_projection.session_projects_folder_hooks``):
    always, except on a ``cron:`` key, where it follows the kind of turn the batch
    was projected for. That kind is recorded on the session's handle
    (``kas_folder_hooks_projected``), which a shared session's provider holds
    without forwarding the field, so the handle is read as well.
    """
    from kiro_crew.agent_sdk.kas_project_hooks import CRON_SESSION_KEY_PREFIX

    if not session_key.startswith(CRON_SESSION_KEY_PREFIX):
        return True
    return any(
        getattr(holder, "kas_folder_hooks_projected", False) is True
        for holder in (provider, getattr(provider, "_handle", None))
    )


def _named(entry: Any) -> bool:
    """Whether *entry* is a batch entry with an id."""
    return isinstance(entry, dict) and isinstance(entry.get("id"), str) and bool(entry["id"])
