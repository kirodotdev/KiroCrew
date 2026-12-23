"""An app run that requires a harness guarantee: the pick, and the checks before the gate.

``ctx.spawn.run(task, agent, require=["tools_allowlist"])`` asks that the run start only
where its agent is held to the agent's ``tools`` list. The app names a property
(``providers.mirrors.registry.HarnessGuarantee``), never a harness. Design:
``docs/request-for-change/rfc-app-run-tool-enforcement.md``, sections 4 to 6.

The steps, each a refusal code the app sees and nothing more (the per-harness reasons go
only into the owner's audit row):

1. Every name is a ``HarnessGuarantee`` value, else :data:`UNKNOWN_REQUIREMENT`.
2. The owner approved every name for the app (``permissions.harnessRequirements``),
   else :data:`REQUIREMENT_NOT_ENABLED`.
3. The app agent's materialized spec breaks no ``spec_not_bounded`` rule
   (``providers.mirrors.guarantee_spec``), else :data:`SPEC_NOT_BOUNDED`.
4. The candidates: ``selectable_backends()``, less a harness the probe does not report
   ``installed`` and startable, a route with no claim for every name, and one whose
   pre-spawn engine version is below the claim's floor or unknown. A Bot's harness pin
   on the session the run starts from is the only candidate it leaves, and is never
   replaced (H17).
5. No candidate left: :data:`NO_ENFORCING_HARNESS`.
6. The pick: ``agent.acp_backend`` when it is a candidate, else the claim registry's
   order (``registry.pick_required_backend``). ``agent.acp_failover`` is never read.

Strict means no swap, and the refusal sits BEFORE the selection gate. The gate
(``members.select_provider_backend``) never raises and degrades an unselectable value
to the floor (H3), so :func:`required_backend_pick` re-runs steps 2-5 for the picked
harness at every cold start (a queued run's included, and a continue's), raises
:class:`RequiredHarnessUnavailable` before any process exists, and otherwise hands the
gate a :class:`StartableRequiredPick` that it returns as is, exactly as it does a
``crewmate_harness.StartableCrewPin``.

At session start the KAS harness runs the last three checks on the session itself
(:func:`check_session_engine`, :func:`check_session_spec`, :func:`check_sent_entry`),
and tells ``native_batch`` to mount nothing on the session agent's entry. The claude
client runs their Claude Code form (:func:`check_claude_session`) on the envelope it
is about to send.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

UNKNOWN_REQUIREMENT = "unknown_requirement"
REQUIREMENT_NOT_ENABLED = "requirement_not_enabled"
SPEC_NOT_BOUNDED = "spec_not_bounded"
NO_ENFORCING_HARNESS = "no_enforcing_harness"

#: Why a required run whose harness is a harness profile is refused (Phase 1).
PROFILE_REFUSED = "a harness profile cannot run a required run yet"

#: Every code a required run is refused with, in the order the steps run.
REFUSAL_CODES: tuple[str, ...] = (
    UNKNOWN_REQUIREMENT,
    REQUIREMENT_NOT_ENABLED,
    SPEC_NOT_BOUNDED,
    NO_ENFORCING_HARNESS,
)


class RequiredHarnessUnavailable(RuntimeError):
    """A required run cannot start: ``code`` is one of :data:`REFUSAL_CODES`.

    The message leads with the code, as every start refusal on a run's error row does.
    ``reasons`` maps each harness (or the rule, or the tool) to why it did not qualify:
    the owner's audit row reads it, the app never sees it.
    """

    def __init__(self, code: str, detail: str, reasons: Mapping[str, str] | None = None) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.reasons: dict[str, str] = dict(reasons or {})


@dataclass(frozen=True)
class StartableRequiredPick:
    """The harness a required run starts on, confirmed by the pre-gate check.

    The second value ``members.select_provider_backend`` takes before its own tiers,
    beside a Bot's ``StartableCrewPin``: the gate returns *backend* as is and has no
    refusal of its own.
    """

    backend: str
    #: ``registry.ROUTE_BUNDLE`` for KAS on Crew's engine bundle; ``""`` off KAS.
    route: str
    #: The guarantee names the run requires, as the app sent them (already checked).
    require: tuple[str, ...]
    #: The engine version the pre-spawn check read (``kas_bundle.pinned_version``).
    engine_version: str
    #: Why each harness that did not qualify was left out, for the audit row.
    passed_over: Mapping[str, str] = field(default_factory=dict)
    #: Who the check ran for, so a replacement session can run it again
    #: (:func:`recheck_replayed_pick`): the app, its agent, and the session the run
    #: started from (whose Bot pin, when it has one, is the only candidate).
    app: str = ""
    agent: str = ""
    origin_session_key: str = ""

    def audit_fields(self) -> dict[str, str]:
        """What a started run's audit row records about the pick."""
        return {
            "require": ",".join(self.require),
            "backend": self.backend,
            "route": self.route,
            "engine_version": self.engine_version,
        }


# ── step 1 ──────────────────────────────────────────────────────────────


def requirement_names(require: Iterable[object]) -> tuple[str, ...]:
    """*require* as guarantee names, once each in the order sent; raises step 1's code."""
    from kiro_crew.agent_sdk.harness_guarantees import HarnessGuarantee

    known = {g.value for g in HarnessGuarantee}
    names: list[str] = []
    for name in require:
        if not isinstance(name, str) or name not in known:
            raise RequiredHarnessUnavailable(
                UNKNOWN_REQUIREMENT,
                f"{name!r} is not a harness guarantee",
                {"requirement": repr(name)[:80]},
            )
        if name not in names:
            names.append(name)
    if not names:
        raise RequiredHarnessUnavailable(UNKNOWN_REQUIREMENT, "no guarantee was named")
    return tuple(names)


# ── step 2 ──────────────────────────────────────────────────────────────


def check_granted(app: str, names: Iterable[str]) -> None:
    """Raise step 2's code unless *app*'s owner approved every name. Blocking."""
    from kiro_crew.apps.harness_requirements import approved_requirements

    approved = approved_requirements(app) if app else frozenset()
    missing = [n for n in names if n not in approved]
    if missing:
        raise RequiredHarnessUnavailable(
            REQUIREMENT_NOT_ENABLED,
            f"app {app!r} is not approved for {', '.join(missing)}",
            {name: "not approved by the owner" for name in missing},
        )


# ── step 3 ──────────────────────────────────────────────────────────────


def check_session_spec(spec: Any) -> None:
    """Raise :data:`SPEC_NOT_BOUNDED` naming each ``spec_not_bounded`` rule *spec* breaks.

    Step 3 before spawn, and again at session start on the spec object the KAS harness
    projects, so an edit between the two cannot widen a run that passed.
    """
    from kiro_crew.agent_sdk.harness_guarantees import spec_not_bounded_rules

    broken = spec_not_bounded_rules(spec)
    if broken:
        raise RequiredHarnessUnavailable(
            SPEC_NOT_BOUNDED,
            "the agent spec widens its tools list",
            {rule: "rule broken" for rule in broken},
        )


def app_agent_spec(app: str, agent: str) -> dict[str, Any] | None:
    """*app*'s materialized agent *agent* (``<app>--*.json``), or ``None``. Blocking."""
    from kiro_crew.agent_discovery import _kiro_agents_dir, _read_agent_spec, list_agents

    prefix = f"{app}--"
    for info in list_agents():
        if info.name == agent and info.filename.startswith(prefix):
            spec = _read_agent_spec(
                _kiro_agents_dir() / info.filename,
                operation="required_harness",
                source="required_harness",
            )
            return spec if isinstance(spec, dict) else None
    return None


def check_app_spec(app: str, agent: str) -> dict[str, Any]:
    """Step 3 on *app*'s materialized *agent*, which it returns; an unreadable spec is
    not bounded. Blocking."""
    try:
        spec = app_agent_spec(app, agent)
    except Exception:  # noqa: BLE001 - a spec that cannot be read is not bounded
        logger.warning("required run: the spec of %r could not be read", agent, exc_info=True)
        spec = None
    if spec is None:
        raise RequiredHarnessUnavailable(
            SPEC_NOT_BOUNDED, f"the spec of agent {agent!r} could not be read", {"spec": "unread"}
        )
    check_session_spec(spec)
    return spec


# ── step 4 ──────────────────────────────────────────────────────────────


def route_for(backend: str) -> str:
    """The claim route *backend*'s next spawn takes: the KAS bundle or relay, else ``""``.

    Blocking (``kas_route`` reads config and sign-in stores); never raises.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.harness_guarantees import ROUTE_BUNDLE, ROUTE_RELAY

    if backend == ACP_BACKEND_KAS:
        from kiro_crew.agent_sdk.kas_bundle import kas_route

        return ROUTE_BUNDLE if getattr(kas_route(), "bundle", False) else ROUTE_RELAY
    return ""


def pre_spawn_version(route: str, backend: str = "") -> str:
    """The engine version *backend* on *route* will run, when Crew knows it before spawn.

    The KAS bundle route: ``pinned_version()``, a ``KIROCREW_KAS_VERSION`` override
    included. Claude Code: the claude-agent-acp version its npm manifest names
    (``claude_adapter_disk_version``, a file read, never a run of the adapter), ``""``
    for a wrapper script or an override naming another file. ``""`` (unknown) for
    every other route. Blocking.
    """
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
    from kiro_crew.agent_sdk.harness_guarantees import ROUTE_BUNDLE

    if backend == ACP_BACKEND_CLAUDE:
        from kiro_crew.agent_sdk.drivers import acp as acp_driver

        return acp_driver.claude_adapter_disk_version()
    if route != ROUTE_BUNDLE:
        return ""
    return kas_bundle.pinned_version()


def pre_spawn_engine_missing(backend: str) -> str:
    """Why *backend*'s claimed engine build is missing before spawn, or ``""``.

    Claude Code: a required run runs the Claude Code build the claude-agent-acp
    adapter ships (``claude_required_run_build``), never the owner's ``claude``, so an
    adapter installed without it (``npm i --omit=optional``, a wrapper script) does
    not qualify. ``""`` for every other backend. Blocking (small file reads).
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE

    if backend == ACP_BACKEND_CLAUDE:
        from kiro_crew.agent_sdk.drivers import acp as acp_driver

        if not acp_driver.claude_required_run_build():
            return "the adapter ships no Claude Code build of its pinned SDK version"
    return ""


def version_qualifies(
    version: str, floor: tuple[int, int, int], ceiling: tuple[int, int, int] | None = None
) -> bool:
    """Whether *version* reads at or above *floor* and below *ceiling* (when there is
    one); unknown or unparsable does not."""
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version

    parsed = parse_kiro_cli_version(version) if isinstance(version, str) else None
    if parsed is None or parsed < floor:
        return False
    return ceiling is None or parsed < ceiling


def _claims_fail(
    backend: str, route: str, names: Iterable[str], version: str, spec: Any = None
) -> str:
    """Why (*backend*, *route*) does not hold every name at *version* for *spec*, or ``""``.

    *spec* is read only for a claim's ``refuses_rows``; ``None`` skips that check
    (the caller has no spec at hand). A spec it cannot read shows every limit.
    """
    from kiro_crew.agent_sdk.harness_guarantees import (
        HarnessGuarantee,
        claim_row_limits,
        guarantee_claim,
    )

    for name in names:
        claim = guarantee_claim(backend, route, HarnessGuarantee(name))
        if claim is None:
            return f"route {route or 'default'!r} has no {name} claim"
        if not version_qualifies(version, claim.min_version):
            floor = ".".join(str(p) for p in claim.min_version)
            return f"engine version {version or 'unknown'!r} is below the {name} floor {floor}"
        if not version_qualifies(version, claim.min_version, claim.max_version):
            ceiling = ".".join(str(p) for p in claim.max_version or ())
            return f"engine version {version!r} is at or above the {name} ceiling {ceiling}"
        if spec is not None:
            shown = claim_row_limits(spec, claim.refuses_rows)
            if shown:
                return f"the spec shows {', '.join(shown)}, which this harness does not bound"
    return ""


def qualifying(
    names: tuple[str, ...], backends: Iterable[str], spec: Any = None
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """Step 4 over *backends*: ``({backend: (route, version)}, {backend: why not})``.

    *spec* is the app agent's materialized spec, for a claim's ``refuses_rows``.
    Blocking: reads the 30-second ``probe_backend`` cache, ``kas_route`` and the
    claude adapter's manifest.
    """
    from kiro_crew.agent_sdk.backend_install import probe_backend, startable_now

    ok: dict[str, tuple[str, str]] = {}
    reasons: dict[str, str] = {}
    for backend in backends:
        state = probe_backend(backend)
        if not startable_now(state, unknown_blocks=True):
            reasons[backend] = (
                "installed, but the gateway must restart"
                if state.restart_required
                else f"probe reads {state.installed}"
            )
            continue
        route = route_for(backend)
        version = pre_spawn_version(route, backend)
        why = _claims_fail(backend, route, names, version, spec) or pre_spawn_engine_missing(
            backend
        )
        if why:
            reasons[backend] = why
            continue
        ok[backend] = (route, version)
    return ok, reasons


def _crew_pin_backend(config: Any, session_key: str) -> str | None:
    """The backend a Bot's pin on *session_key* runs on; raises step 5 when it cannot start."""
    if not session_key:
        return None
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable, crewmate_backend_pin

    try:
        pin = crewmate_backend_pin(config, session_key)
    except CrewmateHarnessUnavailable as exc:
        raise RequiredHarnessUnavailable(
            NO_ENFORCING_HARNESS, "the Bot's pinned harness cannot start", {"pin": str(exc)}
        ) from None
    if pin is None:
        return None
    from kiro_crew.agent_sdk.harness_profiles import profile

    if profile(pin.stored) is not None:
        raise RequiredHarnessUnavailable(
            NO_ENFORCING_HARNESS, PROFILE_REFUSED, {"pin": f"{pin.stored!r} is a harness profile"}
        )
    return pin.backend


def _candidates(
    names: tuple[str, ...], backends: Iterable[str], config: Any, session_key: str, spec: Any
) -> tuple[dict[str, tuple[str, str]], dict[str, str], bool]:
    """Steps 4-5 over *backends*, and whether a Bot pin chose the one candidate.

    Raises :data:`NO_ENFORCING_HARNESS` when none is left.
    """
    backends = list(backends)
    reasons: dict[str, str] = {}
    pinned = _crew_pin_backend(config, session_key)
    if pinned is not None:
        reasons.update(
            {b: f"the Bot's harness pin names {pinned!r}" for b in backends if b != pinned}
        )
        backends = [pinned]
    ok, why = qualifying(names, backends, spec)
    reasons.update(why)
    if not ok:
        raise RequiredHarnessUnavailable(
            NO_ENFORCING_HARNESS, "no harness here holds the required guarantee", reasons
        )
    return ok, reasons, pinned is not None


def _refuse_lts(backend: str, reasons: dict[str, str]) -> None:
    """The LTS per-session KAS refusal, read as :data:`NO_ENFORCING_HARNESS`."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    if backend == ACP_BACKEND_KAS:
        from kiro_crew.crewmate_harness import KasUnavailable
        from kiro_crew.lts_boot import refuse_unstartable_kas

        try:
            refuse_unstartable_kas()
        except KasUnavailable as exc:
            raise RequiredHarnessUnavailable(
                NO_ENFORCING_HARNESS,
                "KAS cannot start on this host",
                {**reasons, backend: str(exc)},
            ) from None


def _load_config(config: Any) -> Any:
    if config is not None:
        return config
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load()


# ── the two entry points ────────────────────────────────────────────────


def plan_required_run(
    require: Iterable[object],
    *,
    app: str,
    agent: str,
    session_key: str = "",
    config: Any = None,
) -> StartableRequiredPick:
    """Steps 1-6 for a new run: the harness it starts on, or raise. Blocking.

    What ``ctx.spawn.run(require=...)`` and ``ctx.spawn.can_require`` run before any
    spawn. *session_key* is the session the run starts from ("" for none), whose Bot
    pin, when it has one, is the only candidate.
    """
    from kiro_crew.agent_sdk.backends import selectable_backends
    from kiro_crew.agent_sdk.harness_guarantees import pick_required_backend
    from kiro_crew.agent_sdk.harness_profiles import noted_choice, profile

    names = requirement_names(require)
    check_granted(app, names)
    spec = check_app_spec(app, agent)
    cfg = _load_config(config)
    ok, reasons, pinned = _candidates(names, sorted(selectable_backends()), cfg, session_key, spec)
    agent_cfg = getattr(cfg, "agent", None)
    preferred = str(getattr(agent_cfg, "acp_backend", "") or "")
    # The loader resolves a profile default to its base; the stored spelling is noted.
    held = profile(noted_choice(agent_cfg, "acp_backend"))
    if pinned or (held is not None and held.base != preferred):
        # A Bot pin chose the harness, or the stored profile did not land (its base
        # degraded): the default profile is not what the run would start on.
        held = None
    backend = pick_required_backend(frozenset(ok), preferred)
    if backend is None:  # unreachable: ``ok`` is not empty
        raise RequiredHarnessUnavailable(NO_ENFORCING_HARNESS, "no pick", reasons)
    if held is not None and backend == held.base:
        # The run would start on the base's own sign-in, not the profile's.
        raise RequiredHarnessUnavailable(
            NO_ENFORCING_HARNESS,
            PROFILE_REFUSED,
            {**reasons, backend: f"the default {held.id!r} is a harness profile"},
        )
    _refuse_lts(backend, reasons)
    route, version = ok[backend]
    return StartableRequiredPick(backend, route, names, version, reasons, app, agent, session_key)


def required_backend_pick(
    require: Iterable[object],
    backend: str,
    *,
    app: str,
    agent: str,
    session_key: str = "",
    config: Any = None,
) -> StartableRequiredPick:
    """The pre-gate check: steps 2-5 again for *backend*, the run's own harness. Blocking.

    Called at every cold start of a required run (a queued run when it leaves the
    queue, and a continue after a restart), before any process exists. It never
    moves the run: *backend* qualifies now or the run is refused. A harness made
    unselectable since the pick raises here, so the gate is never asked to degrade it.
    """
    from kiro_crew.agent_sdk.backends import selectable_backends

    names = requirement_names(require)
    check_granted(app, names)
    spec = check_app_spec(app, agent)
    if backend not in selectable_backends():
        raise RequiredHarnessUnavailable(
            NO_ENFORCING_HARNESS,
            "the run's harness is no longer selectable",
            {backend: "not selectable"},
        )
    cfg = _load_config(config)
    ok, reasons, _pinned = _candidates(names, [backend], cfg, session_key, spec)
    _refuse_lts(backend, reasons)
    route, version = ok[backend]
    return StartableRequiredPick(backend, route, names, version, reasons, app, agent, session_key)


async def cold_start_pick(info: Any, agent: str) -> StartableRequiredPick | None:
    """The pre-gate check for sub-agent run *info* at its cold start, or ``None``.

    ``None`` when the run requires nothing. Otherwise :func:`required_backend_pick`
    for the run's own harness (``info.backend``), off the event loop, from the session
    the run started from. A refusal sets ``info.error_code`` to its code and raises
    :class:`RequiredHarnessUnavailable` (a ``RuntimeError``) before any process exists;
    the run's error row leads with the code, and the owner's audit gets the same denied
    row a refusal at spawn writes (:func:`audit_refusal`).
    """
    require = tuple(getattr(info, "require", ()) or ())
    if not require:
        return None
    backend = info.backend if isinstance(info.backend, str) else ""
    app = str(getattr(info, "app", "") or "")
    try:
        return await asyncio.to_thread(
            required_backend_pick,
            require,
            backend,
            app=app,
            agent=agent,
            session_key=str(getattr(info, "parent_session_key", "") or ""),
        )
    except RequiredHarnessUnavailable as exc:
        info.error_code = exc.code
        await asyncio.to_thread(audit_refusal, app, agent, exc, "spawn_cold_start")
        raise


async def recheck_replayed_pick(session_kwargs: dict[str, Any]) -> StartableRequiredPick | None:
    """Run the pre-gate check again for the pick a session allocation is handed.

    Every session start of a required run goes through the allocation with its pick:
    the cold start (``run_turn``), and each replacement that replays a live session's
    identity (a reset or turn-stop successor, a compaction or held restart, a tier
    recycle). The gate returns a pick as is, so the pick is checked HERE, on every
    start, off the event loop: :func:`required_backend_pick` for the pick's own harness,
    app, agent and origin session. A harness made unselectable, a grant revoked or a
    widened spec since the pick raises :class:`RequiredHarnessUnavailable`, audited,
    before the provider is built, so the successor never starts and never degrades.
    The fresh pick replaces the old one in *session_kwargs*. ``None`` when there is none.
    """
    pick = session_kwargs.get("required_pick")
    if pick is None:
        return None
    if not isinstance(pick, StartableRequiredPick):
        raise RequiredHarnessUnavailable(NO_ENFORCING_HARNESS, "the run's pick is unreadable")
    try:
        fresh = await asyncio.to_thread(
            required_backend_pick,
            pick.require,
            pick.backend,
            app=pick.app,
            agent=pick.agent,
            session_key=pick.origin_session_key,
        )
    except RequiredHarnessUnavailable as exc:
        await asyncio.to_thread(audit_refusal, pick.app, pick.agent, exc, "session_restart")
        raise
    session_kwargs["required_pick"] = fresh
    return fresh


def can_require(
    require: Iterable[object], *, app: str, agent: str, session_key: str = "", config: Any = None
) -> str:
    """``"ok"`` when :func:`plan_required_run` would pick a harness, else its code. Blocking."""
    try:
        plan_required_run(require, app=app, agent=agent, session_key=session_key, config=config)
    except RequiredHarnessUnavailable as exc:
        return exc.code
    return "ok"


# ── session start ───────────────────────────────────────────────────────


def check_session_engine(pick: StartableRequiredPick, *, bundle: bool, engine_version: str) -> None:
    """The session-start version check: the session's own route and engine.

    A session on the relay route, or whose bundle engine version is unknown or below
    every required claim's floor, raises :data:`NO_ENFORCING_HARNESS`.
    """
    from kiro_crew.agent_sdk.harness_guarantees import ROUTE_BUNDLE, ROUTE_RELAY

    route = ROUTE_BUNDLE if bundle else ROUTE_RELAY
    why = _claims_fail(pick.backend, route, pick.require, engine_version if bundle else "")
    if why:
        raise RequiredHarnessUnavailable(
            NO_ENFORCING_HARNESS, "the session's engine holds no required claim", {route: why}
        )


def check_sent_entry(batch: Any, agent: str, projected: Any) -> None:
    """The sent-entry check: the session agent's final entry holds only *projected* tools.

    *batch* is the final ``customAgents`` list, after ``native_batch``; *projected* is
    what ``kas_agents._project_tools`` returned for the spec. Any tool id outside it
    (``invoke_sub_agent``, a per-agent ``subagent_<id>``, any later engine-mounted
    tool) raises :data:`SPEC_NOT_BOUNDED` naming the tools. An entry that is missing or
    whose ``tools`` is not a list is not bounded either.
    """
    entry = next(
        (a for a in batch or () if isinstance(a, dict) and a.get("id") == agent),
        None,
    )
    tools = entry.get("tools") if isinstance(entry, dict) else None
    allowed = set(projected) if isinstance(projected, list) else set()
    if not isinstance(tools, list) or not isinstance(projected, list):
        raise RequiredHarnessUnavailable(
            SPEC_NOT_BOUNDED, "the session agent's entry has no tools list", {"entry": "unread"}
        )
    extra = sorted({t for t in tools if t not in allowed}, key=str)
    if extra:
        raise RequiredHarnessUnavailable(
            SPEC_NOT_BOUNDED,
            "the session agent's entry holds tools outside its projected list",
            {str(t): "outside the projected set" for t in extra},
        )


def _claude_granted_servers(spec: Any) -> set[str]:
    """The MCP servers *spec*'s ``tools`` rows grant (``@server``, ``@server/<tool>``)."""
    from kiro_crew.agent_sdk.harness_guarantees import ENGINE_TAG_NAMES

    rows = spec.get("tools") if isinstance(spec, Mapping) else None
    granted: set[str] = set()
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, str) and row.startswith("@"):
            name = row[1:].partition("/")[0]
            if name and name not in ENGINE_TAG_NAMES:
                granted.add(name)
    return granted


def check_claude_session(
    pick: StartableRequiredPick,
    *,
    agent_version: str,
    options: Mapping[str, Any],
    mcp_server_names: Iterable[str],
    spec: Any,
    claude_code: str = "",
) -> None:
    """The session-start checks on Claude Code, before ``session/new`` or ``session/load``.

    *agent_version* is the claude-agent-acp version the handshake reported (the
    launch's read before one); *options* the ``_meta.claudeCode.options`` the
    envelope carries; *mcp_server_names* the names on its ``mcpServers`` array; *spec*
    the spec the client projected the session from; *claude_code* the Claude Code
    build the launch named for the adapter process (the adapter's own build, which
    ``ClaudeLaunch`` pins for a required run). Raises
    :class:`RequiredHarnessUnavailable`:

    * :data:`NO_ENFORCING_HARNESS` when the version is outside the claim's range or
      unknown, the spec shows a shape the claim refuses (``refuses_rows``), or no
      launch pinned the adapter's own Claude Code build for the process (the
      ``tools`` and ``strictMcpConfig`` limits are Claude Code's, and only that build
      was captured);
    * :data:`SPEC_NOT_BOUNDED` when the spec breaks a ``spec_not_bounded`` rule or
      cannot be read, or the envelope is wider than the spec: ``strictMcpConfig`` is
      not ``True`` (Claude Code would add the user's, the project's and plugins'
      servers), ``tools`` is not a list of the built-ins the spec keeps
      (``claude_agent_builtin_tools``; a narrower list passes), or the array names a
      server no ``tools`` row grants.
    """
    from kiro_crew.agent_sdk.claude_worker_tools import claude_agent_builtin_tools
    from kiro_crew.agent_sdk.harness_guarantees import ROUTE_DEFAULT

    if not isinstance(spec, Mapping):
        raise RequiredHarnessUnavailable(
            SPEC_NOT_BOUNDED, "the session's spec could not be read", {"spec": "unread"}
        )
    why = _claims_fail(pick.backend, ROUTE_DEFAULT, pick.require, agent_version, spec)
    if why:
        raise RequiredHarnessUnavailable(
            NO_ENFORCING_HARNESS, "the session's adapter holds no required claim", {"default": why}
        )
    if not claude_code:
        raise RequiredHarnessUnavailable(
            NO_ENFORCING_HARNESS,
            "the session's Claude Code is not the adapter's own build",
            {"default": "no pinned Claude Code build"},
        )
    check_session_spec(spec)
    outside: dict[str, str] = {}
    if options.get("strictMcpConfig") is not True:
        outside["strictMcpConfig"] = "not set: the harness's own MCP config would load"
    tools = spec.get("tools")
    kept = () if tools == [] else claude_agent_builtin_tools(tools)
    sent = options.get("tools")
    if not isinstance(sent, list) or kept is None:
        outside["tools"] = "the envelope does not limit the built-ins"
    else:
        outside.update({f"tools:{t}": "outside the projected set" for t in sent if t not in kept})
    granted = _claude_granted_servers(spec)
    outside.update(
        {f"server:{n}": "not granted by a tools row" for n in mcp_server_names if n not in granted}
    )
    if outside:
        raise RequiredHarnessUnavailable(
            SPEC_NOT_BOUNDED, "the session's envelope is wider than its spec", outside
        )


#: Session key -> (the required pick of the run whose session runs on that key, the
#: provider that holds it). Set around ``provider.start()`` in the session allocation
#: (:func:`session_start_mark`) and kept for the provider's whole life, so every
#: projection the KAS harness builds for the session -- its start, an MCP re-injection
#: and any other ``session/load`` -- runs the checks. The holder is the provider
#: ``get_or_create`` built (the outer ``AcpProvider``). Cleared when that provider shuts
#: down (:func:`release_picks_held_by`) or its start fails, and replaced by the next
#: start on the key. In this process only.
_SESSION_PICKS: dict[str, tuple[StartableRequiredPick, object]] = {}
_SESSION_PICKS_LOCK = threading.Lock()


def note_session_pick(session_key: str, pick: StartableRequiredPick, holder: object = None) -> None:
    """Mark *session_key*'s session, held by *holder*, as a required run's."""
    with _SESSION_PICKS_LOCK:
        _SESSION_PICKS[session_key] = (pick, holder)


def forget_session_pick(session_key: str) -> None:
    """Drop *session_key*'s mark, whoever holds it."""
    with _SESSION_PICKS_LOCK:
        _SESSION_PICKS.pop(session_key, None)


def release_session_pick(session_key: str, holder: object) -> None:
    """Drop *session_key*'s mark if *holder* holds it: its session has ended.

    A successor that started on the key first keeps its own mark.
    """
    with _SESSION_PICKS_LOCK:
        held = _SESSION_PICKS.get(session_key)
        if held is not None and held[1] is holder:
            del _SESSION_PICKS[session_key]


def release_picks_held_by(holder: object) -> None:
    """Drop every mark *holder* holds: the provider that started those sessions has
    shut down. A mark a successor holds on the same key is kept.

    Called from the outer provider's shutdown (``providers.acp_lifecycle.shutdown``),
    the same object ``get_or_create`` marked the start with.
    """
    if holder is None:
        return
    with _SESSION_PICKS_LOCK:
        for key in [k for k, (_, h) in _SESSION_PICKS.items() if h is holder]:
            del _SESSION_PICKS[key]


@contextlib.contextmanager
def session_start_mark(session_key: str, pick: Any, holder: object = None) -> Iterator[None]:
    """Mark *session_key*'s session as *pick*'s from its start on; no-op for ``None``.

    Wraps ``provider.start()`` in the session allocation, so every start of a required
    run's session, a reset successor's and a compaction restart's included, is checked.
    The mark outlives the block: it is dropped when *holder* (the provider) shuts down,
    or here when the start fails. A start without a pick leaves a mark it finds alone,
    so it is checked as the required run it replaces rather than freed of the checks.
    """
    if not isinstance(pick, StartableRequiredPick) or not session_key:
        yield
        return
    note_session_pick(session_key, pick, holder)
    try:
        yield
    except BaseException:
        release_session_pick(session_key, holder)
        raise


def session_pick(session_key: str) -> StartableRequiredPick | None:
    """The required pick *session_key*'s session start must honour, or ``None``."""
    if not session_key:
        return None
    with _SESSION_PICKS_LOCK:
        held = _SESSION_PICKS.get(session_key)
    return None if held is None else held[0]


def audit_refusal(
    app: str, agent: str, exc: RequiredHarnessUnavailable, tool_name: str = "spawn_run"
) -> None:
    """One owner-only audit row for a refused required run: the code and every reason."""
    try:
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key="",
            source="app_spawn_sdk",
            tool_name=tool_name,
            outcome="denied",
            error=exc.code,
            metadata={
                "app": app,
                "agent": agent or "default",
                "require_refusal": exc.code,
                "require_detail": exc.detail,
                "require_reasons": dict(exc.reasons),
            },
        )
    except Exception:  # noqa: BLE001 - auditing must never break the refusal
        logger.warning("Failed to audit a refused required run for app %r", app)


def audit_started(
    app: str, agent: str, run_id: str, pick: StartableRequiredPick, tool_name: str = "spawn_run"
) -> None:
    """One audit row for a started required run: require, pick, route, engine version."""
    try:
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=f"subagent:{run_id}" if run_id else "",
            source="app_spawn_sdk",
            tool_name=tool_name,
            outcome="allowed",
            metadata={"app": app, "agent": agent or "default", **pick.audit_fields()},
        )
    except Exception:  # noqa: BLE001 - auditing must never break the start
        logger.warning("Failed to audit a required run for app %r", app)


__all__ = [
    "NO_ENFORCING_HARNESS",
    "REFUSAL_CODES",
    "REQUIREMENT_NOT_ENABLED",
    "SPEC_NOT_BOUNDED",
    "UNKNOWN_REQUIREMENT",
    "RequiredHarnessUnavailable",
    "StartableRequiredPick",
    "app_agent_spec",
    "audit_refusal",
    "audit_started",
    "can_require",
    "check_app_spec",
    "check_claude_session",
    "check_granted",
    "check_sent_entry",
    "check_session_engine",
    "check_session_spec",
    "cold_start_pick",
    "forget_session_pick",
    "note_session_pick",
    "plan_required_run",
    "pre_spawn_engine_missing",
    "pre_spawn_version",
    "qualifying",
    "recheck_replayed_pick",
    "release_picks_held_by",
    "release_session_pick",
    "required_backend_pick",
    "requirement_names",
    "route_for",
    "session_pick",
    "session_start_mark",
    "version_qualifies",
]
