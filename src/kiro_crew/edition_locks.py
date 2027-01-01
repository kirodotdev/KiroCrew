"""Local enables an LTS build ignores, for controls with no governance key yet.

RFC ``rfc-crew-lts-edition`` decision D3: in an LTS build only the
remote policy can turn a control on; local config, environment variables, profiles
and dashboard settings may only narrow it. A control that already has a governance
key gets that from the evaluator. The controls in :data:`UNKEYED_LOCKS` have no key
yet, so no remote rule can turn them on, and their local switch is ignored here: the
feature stays at its minimal set. A later change that adds a real key for one of them
replaces its row with a governance check.

Each feature calls :func:`local_enable_locked` where it reads its own switch. In the
``oss`` edition it returns ``False`` and nothing changes. In an LTS build it
returns ``True`` and logs once per control. A setting API reports a locked control
with :data:`LOCKED_BY_POLICY`.

The second half serves the RFC appendix "Red" rows, the controls governance cannot
reach: :func:`locked_off` (off in an LTS build), :func:`follows_policy` (for
a row the RFC writes as "follows ``<key>``; off by default") and the two sandbox
floors, so local config cannot lower the sandbox.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, Dict

from kiro_crew import edition

logger = logging.getLogger(__name__)

#: The reason a setting API reports for a local value an LTS build ignores.
LOCKED_BY_POLICY = "locked by policy"

#: Control id -> the local source that is ignored and what the feature does instead.
#: Ids follow the RFC appendix "Crew key" column.
UNKEYED_LOCKS: Dict[str, str] = {
    "tunnel": (
        "tunnel.enabled and tunnel.relay_enabled are ignored; no tunnel or relay is started, "
        "and the relay viewer stays off"
    ),
    "telemetry.otlp_hosts": (
        "telemetry.otlp_endpoint, telemetry.otlp_endpoints and the traces OTLP "
        "endpoint and headers (config and OTEL_EXPORTER_OTLP_* variables) are "
        "ignored; only endpoints this build ships or the policy names "
        "(capabilities.telemetry.otlp_endpoint) may receive metrics, and no "
        "spans leave the host"
    ),
    # Named for the RFC "developer_mode" policy term; the key that replaces this row
    # is separate work.
    "developer_mode": "KIROCREW_DEV_MODE is ignored; developer-only features stay off",
    # RFC D12: an LTS build ships no unreleased surface.
    "feature_previews": (
        "dashboard.feature_previews and agent.kas_workflows are ignored; every Feature Preview "
        "reads off"
    ),
    # RFC D12: the dashboard hides Settings > Developer > Debug tools. Browser-only;
    # the config read lists it in ``locked_controls`` so the dashboard learns of it.
    "debug_tools": "Settings > Developer > Debug tools is hidden; its overlays stay off",
    "trusted_front": (
        "KIROCREW_TRUSTED_FRONT_MODE is ignored; no trusted-front port is opened, so "
        "no caller is admitted on a front's word"
    ),
}

#: Config path prefix of every Feature Preview switch (``dashboard.feature_previews.<name>``).
FEATURE_PREVIEWS_PATH = "dashboard.feature_previews"

#: config.json path -> the control whose lock makes that local value inert.
CONFIG_PATH_LOCKS: Dict[str, str] = {
    "tunnel.enabled": "tunnel",
    "tunnel.relay_enabled": "tunnel",
    "slack.use_tunnel_url": "tunnel",
    "telemetry.otlp_endpoint": "telemetry.otlp_hosts",
    "telemetry.otlp_endpoints": "telemetry.otlp_hosts",
    "telemetry.traces_otlp_endpoint": "telemetry.otlp_hosts",
    "telemetry.traces_otlp_headers_secret": "telemetry.otlp_hosts",
    "telemetry.traces_otlp_headers_env": "telemetry.otlp_hosts",
    "agent.kas_workflows": "feature_previews",
}

_logged: "set[str]" = set()
_logged_lock = threading.Lock()


def local_enable_locked(control: str) -> bool:
    """True when this build ignores the local switch for *control*.

    Raises ``KeyError`` for a control not in :data:`UNKEYED_LOCKS`, so a misspelled
    id fails in tests instead of silently reading as unlocked.
    """
    reason = UNKEYED_LOCKS[control]
    from kiro_crew.edition import is_lts

    if not is_lts():
        return False
    with _logged_lock:
        first = control not in _logged
        _logged.add(control)
    if first:
        logger.warning("LTS build: %s (%s)", reason, LOCKED_BY_POLICY)
    return True


def relay_selected(cfg: Any) -> bool:
    """Whether ``tunnel.relay_enabled`` turns the Kiro relay path on in this build.

    The one rule for the relay switch: the public composition's tunnel slot, the
    dashboard app's relay ingress and the gateway's ingress publish all ask it.
    What config asks for is ``remote_control.hosting.relay_requested``: ``True`` is
    on, unset is on for a personal sign-in, a team key or a workload identity, anything else is
    off (a stand-in config object answers any attribute truthily). An LTS build
    ignores the switch with the rest of the ``tunnel`` control (RFC D3). It reads
    only *cfg* and the environment, and imports nothing from
    ``kiro_crew.relay_client``, so a process that asks it with the relay off never
    loads that package.
    """
    from kiro_crew.remote_control.hosting import relay_requested

    if not relay_requested(getattr(cfg, "tunnel", None)):
        return False
    return not local_enable_locked("tunnel")


def locked_controls() -> "tuple[str, ...]":
    """Every control this build locks, for a setting API to report. Empty on oss."""
    from kiro_crew.edition import is_lts

    return tuple(sorted(UNKEYED_LOCKS)) if is_lts() else ()


def config_path_locked(path: str) -> bool:
    """True when this build ignores the local value at config *path*. Never logs."""
    from kiro_crew.edition import is_lts

    in_previews = path == FEATURE_PREVIEWS_PATH or path.startswith(FEATURE_PREVIEWS_PATH + ".")
    return (path in CONFIG_PATH_LOCKS or in_previews) and is_lts()


def locked_by_edition(scope: str) -> bool:
    """True in an LTS build when no enterprise policy term can change *scope*.

    An LTS build takes its policy only from enterprise management, translated through
    ``enterprise_policy_translate.MANAGED``; a local tier can only narrow it. So a
    scope no ``MANAGED`` row lands on, inside or around keeps its baseline whatever an
    admin sets, and a setting API says so instead of naming a policy. A new term in
    ``MANAGED`` flips the answer with no change here. Always ``False`` on ``oss``.
    """
    if not edition.is_lts():
        return False
    from kiro_crew.platform.enterprise_policy_translate import MANAGED

    for row in MANAGED.values():
        for target in row.targets():
            path = ".".join(target.path)
            # On the scope, inside it (``channels.members``), or around it.
            if path == scope or path.startswith(scope + ".") or scope.startswith(path + "."):
                return False
    return True


def feature_previews(previews: Any) -> Any:
    """``dashboard.feature_previews`` as a reader must take it: ``{}`` in an LTS build.

    Every server reader of a preview switch goes through this, so a value written by
    hand, by the CLI or by an older build still reads as off there (RFC D12). The
    stored value is left alone. On ``oss`` it returns *previews* unchanged.
    """
    return {} if local_enable_locked("feature_previews") else previews


def _stored_previews(cfg: Any) -> Mapping[str, Any] | None:
    """``dashboard.feature_previews`` of *cfg* (``None``: the live snapshot, else the
    config file), read through :func:`feature_previews`; ``None`` when unreadable."""
    try:
        if cfg is None:
            from kiro_crew.config import live

            cfg = live.snapshot()
            if cfg is None:
                from kiro_crew.config.loader import KiroCrewConfig

                cfg = KiroCrewConfig.load()
        previews = effective_previews(cfg, getattr(cfg.dashboard, "feature_previews", None))
    except Exception:  # noqa: BLE001 -- unread means off
        logger.debug("feature previews: config unreadable; treating as off", exc_info=True)
        return None
    return previews if isinstance(previews, Mapping) else None


def effective_previews(cfg: Any, previews: Any) -> Any:
    """*previews*, the ``dashboard.feature_previews`` of *cfg*, as every reader takes it:
    :func:`feature_previews`, and without a ``FEATURE_PREVIEW_NEEDS_WHOLE_CONFIG`` preview
    when the load that built *cfg* could not read the stored switches, since what it could not read may hold the
    owner's ``false``. The dashboard's config view shows the same map the gateway acts on."""
    previews = feature_previews(previews)
    if not isinstance(previews, Mapping):
        return previews
    from kiro_crew.config.sections_dashboard import FEATURE_PREVIEW_NEEDS_WHOLE_CONFIG as whole

    if any(name in previews for name in whole) and _previews_unread(cfg):
        return {k: v for k, v in previews.items() if k not in whole}
    return previews


def _previews_unread(cfg: Any) -> bool:
    """Whether the load that built *cfg* could not read a config layer cleanly, so the
    owner's own value of a preview that needs the whole config is not known: the one
    answer every reader of such a preview takes (``effective_previews``).

    True when the base or local layer was present but unreadable or unparseable
    (``_base_unreadable`` / ``_overlay_unreadable``), when a layer exists as a name but
    read as absent, such as a link whose target is gone (``_config_layer_unread``: only
    a layer ``lstat`` does not find is absent), or when the dashboard section or its
    ``feature_previews`` was discarded. Reads only *cfg*,
    never the filesystem, so it is safe on the event loop. A non-boolean or non-object
    value is read as off by the loader itself (``loader_builders._feature_previews``)."""
    return section_unread(cfg, "dashboard", "dashboard.feature_previews")


def section_unread(cfg: Any, *names: str) -> bool:
    """:func:`_previews_unread` for any config section, by each name its loss is noted under."""
    degraded = getattr(cfg, "_read_degraded_sections", None)
    if degraded is None:
        degraded = getattr(cfg, "degraded_sections", ())
    try:
        dropped = set(names) & set(degraded or ())
    except TypeError:
        return True
    return bool(dropped) or bool(
        getattr(cfg, "_base_unreadable", False) is True
        or getattr(cfg, "_overlay_unreadable", False) is True
        or getattr(cfg, "_config_layer_unread", False) is True
    )


def preview_missing(name: str, cfg: Any = None) -> tuple[str, ...]:
    """The previews *name* requires (``FEATURE_PREVIEW_REQUIRES``) that are not on.

    Each is judged by :func:`preview_on`, so a prerequisite's own prerequisites
    count too. Never raises.
    """
    from kiro_crew.config.sections_dashboard import FEATURE_PREVIEW_REQUIRES

    previews = _stored_previews(cfg)
    return tuple(r for r in FEATURE_PREVIEW_REQUIRES.get(name, ()) if not _on(r, previews, (name,)))


def _on(name: str, previews: Mapping[str, Any] | None, seen: tuple[str, ...]) -> bool:
    from kiro_crew.config.sections_dashboard import FEATURE_PREVIEW_REQUIRES

    if previews is None or previews.get(name) is not True or name in seen:
        return False
    return all(_on(r, previews, (*seen, name)) for r in FEATURE_PREVIEW_REQUIRES.get(name, ()))


def preview_on(name: str, cfg: Any = None) -> bool:
    """Whether Feature Preview *name* is on: its stored switch is an exact ``True``,
    and so is every preview it requires (``FEATURE_PREVIEW_REQUIRES``).

    A dependent whose prerequisite is off reads as off here while its own stored
    switch is left as it is. *cfg* is a loaded configuration; ``None`` reads the
    live snapshot, else the config file (a CLI process has no watcher). Read through
    :func:`feature_previews`, so an LTS build reads every preview as off. An
    unreadable config is off. Never raises.
    """
    return _on(name, _stored_previews(cfg), ())


def preview_gate(name: str, cfg: Any, log: logging.Logger) -> bool:
    """:func:`preview_on` for a gateway boot, with one log line when *name* is
    saved on but stays off because a preview it requires is off."""
    if preview_on(name, cfg):
        return True
    previews = _stored_previews(cfg)
    if previews is not None and previews.get(name) is True:
        missing = preview_missing(name, cfg)
        if missing:
            log.info("feature preview %s is on but needs %s; not started", name, ", ".join(missing))
    return False


#: The Feature Preview that turns on the runtime fabric: many automated sessions on a
#: few shared engines, and every limit and default that goes with it. Off is main.
RUNTIME_FABRIC = "runtime_fabric"
#: How the gateway hands its frozen answer to the processes it starts with its own
#: environment (the MCP gateway daemon and its backends, a stub, an engine, a cron or
#: task-runner child): ``"1"`` on, anything else off. A harness that starts Crew's
#: servers with a cleared environment (codex) gets it on the session element
#: (``providers.mirrors.identity.control_plane_instance_env`` and the member mounts).
#: An app backend's children get an allowlisted environment, so they read off.
RUNTIME_FABRIC_ENV = "KIROCREW_RUNTIME_FABRIC"


def freeze_runtime_fabric(cfg: Any) -> bool:
    """Read :data:`RUNTIME_FABRIC` from *cfg* once, at gateway start, and freeze it.

    The answer goes into this process's environment, so it holds for the life of the
    process whatever a later config edit says, and every child inherits it at its
    start instead of reading the config itself. With the fabric off, a stored
    ``chat_runtime_sharing: true`` keeps main's meaning.
    """
    on = preview_on(RUNTIME_FABRIC, cfg)
    os.environ[RUNTIME_FABRIC_ENV] = "1" if on else "0"
    return on


#: What every element a gateway composes for a Crew server puts in its environment: the
#: port it serves on, its session key, its session token (``mcp_gateway.claim``).
_GATEWAY_LAUNCH_MARKS = (
    "KIROCREW_BOUND_PORT",
    "KIROCREW_SESSION_KEY",
    "KIROCREW_STUB_SESSION_TOKEN",
)


def adopt_stored_runtime_fabric() -> None:
    """Read the stored switch once in an MCP server no gateway started
    (:func:`read_stored_runtime_fabric`), so the process and its children give one answer.
    ``cli.main`` takes that step for a command that is no MCP server.

    A server a gateway launched through a launcher that clears the environment carries
    one of :data:`_GATEWAY_LAUNCH_MARKS`, and the switch only when that gateway runs with
    it on. Without the switch it reads its gateway's off, whatever is stored since."""
    if os.environ.get(RUNTIME_FABRIC_ENV) is not None:
        return
    if any(os.environ.get(mark) for mark in _GATEWAY_LAUNCH_MARKS):
        os.environ[RUNTIME_FABRIC_ENV] = "0"
        return
    read_stored_runtime_fabric()


def read_stored_runtime_fabric() -> None:
    """The stored switch from the raw files, silently, into this process's environment. A
    value already there stands; an unreadable file leaves it unset (off)."""
    if os.environ.get(RUNTIME_FABRIC_ENV) is not None:
        return
    from kiro_crew.config import loader_locations as loc

    try:
        stored = loc.read_merged_config_files(loc.config_path(), loc.config_local_path())
        if runtime_fabric_on(stored):
            os.environ[RUNTIME_FABRIC_ENV] = "1"
    except Exception:  # noqa: BLE001 - unreadable reads off, silently
        pass


def runtime_fabric_on(document: Any = None) -> bool:
    """Whether the runtime fabric is on in this process: the value frozen at gateway
    start (:func:`freeze_runtime_fabric`), or the one a parent passed in the start
    environment. A process neither started nor told reads off, unless a config-load
    site that runs before any config object exists passes the raw *document* it is
    building from: then that document's stored switch. An LTS build reads off."""
    if local_enable_locked("feature_previews"):
        return False
    frozen = os.environ.get(RUNTIME_FABRIC_ENV)
    if frozen is not None or not isinstance(document, Mapping):
        return frozen == "1"
    dashboard = document.get("dashboard")
    previews = dashboard.get("feature_previews") if isinstance(dashboard, Mapping) else None
    return isinstance(previews, Mapping) and previews.get(RUNTIME_FABRIC) is True


def limit_lifted(name: str, *, gateway: bool = False) -> bool:
    """Whether the runtime fabric lifts main's limit *name* (``limits_off``) for the session
    arriving here, or with *gateway* for the whole gateway. The one place main's code asks.

    Off, False, with none of our modules loaded. What becomes of each limit once the fabric
    is the only path: ``limits_off.DELETED_AT_GRADUATION`` and ``KEPT_AT_GRADUATION``."""
    if not runtime_fabric_on():
        return False
    from kiro_crew import limits_off  # noqa: PLC0415 - off loads none of our modules

    return limits_off.gateway_lifted(name) if gateway else limits_off.lifted(name)


def reset_logged() -> None:
    """Forget which locks have logged.  Test helper."""
    with _logged_lock:
        _logged.clear()


# ── Red controls (RFC appendix "Red") ──

#: Said by a refused action, so the reason names the build rather than a setting.
LOCKED_REASON = "turned off in the LTS edition"

#: Said when a "follows" row is refused because no policy turned its key on.
UNNAMED_REASON = "off by default in the LTS edition until a policy enables it"

#: Decision layers that carry a policy answer (``evaluator.resolve``). ``default``
#: (nothing governs the scope) and ``profile`` (a profile alone) are not.
_POLICY_LAYERS = frozenset({"policy", "both"})


def locked_off() -> bool:
    """True when this build hardcodes the Red control off."""
    return edition.is_lts()


def follows_policy(decision: object) -> bool:
    """Whether a PERMITTING *decision* may stand for a "follows ``<key>``" row.

    Always true in an ``oss`` build. In an LTS build only a permit the policy
    layer gave counts, so the feature is off by default and follows its key once a
    policy names it. Which policy tier may widen a key is the RFC's D3 work, not this.
    """
    if not locked_off():
        return True
    return getattr(decision, "layer", "") in _POLICY_LAYERS


def policy_governs(scope: str) -> bool:
    """Whether a policy answers *scope* here: always in an LTS build (the
    baseline fills an unnamed scope), otherwise when the installed policy names it.

    Fail-closed: a context that cannot be composed answers ``True``.
    """
    if locked_off():
        return True
    try:
        from kiro_crew.platform.context import current_context, installed_context

        ctx = installed_context()
        if ctx is None:
            ctx = current_context()
        ceiling = getattr(ctx, "governance", None)
    except Exception:
        logger.debug("could not read the %s ceiling; treating it as governed", scope)
        return True
    return ceiling is not None and ceiling.get(scope) is not None


#: The scopes :func:`policy_permits` answers, each from the ceiling alone: no
#: enforcing call reads a profile row for one, so the governance viewer reports
#: the policy control for them, never a profile's. A new scope passed to
#: :func:`policy_permits` joins this set;
#: ``test_governance_policy_viewer_policy_only.py`` fails until it does.
POLICY_ONLY_SCOPES = frozenset(
    {
        "bind_address",
        "capabilities.computer_use",
        "capabilities.keep_screen_awake",
        "capabilities.milestones",
        "capabilities.tailnet_origin",
        "dashboard_origins",
        "memory.embedding_sources",
        "unattended_web_tools",
    }
)


def policy_permits(scope: str, item: str = "", *, audit_tool: str = "") -> bool:
    """Whether the POLICY layer permits *item* in *scope*, for a process-wide switch.

    For a control with no session behind it (the bind address, the origin set, the
    tailnet, the desktop-control opt-in). The question is asked of the installed
    ceiling alone (``resolve(ceiling, None, ...)``): a profile is per surface, and
    an unprimed store answers a transient deny-all, so no profile is read. That is
    also pure in-memory work, safe on the event loop. In an LTS build a
    permit must come from the policy layer (:func:`follows_policy`), except for an
    open control (``BASELINE_UNGATED``), which keeps Crew's default; with no policy
    loaded the baseline answers. Fail-closed: an evaluation error, or a context that
    cannot be composed, answers ``False``. An ``oss`` build whose INSTALLED policy
    does not name *scope* permits without evaluating anything, as before the key
    existed; with no context installed it evaluates through ``current_context()``.

    Pass *audit_tool* from an enforcement call so the decision this returns is
    written to SEL (``log_governance_decision``), including the ``oss`` shortcut's
    permit (layer ``default``); a pure read passes nothing.
    """
    decision: object = None
    try:
        if not locked_off():
            from kiro_crew.platform.context import installed_context

            ctx = installed_context()
            if ctx is not None:
                ceiling = getattr(ctx, "governance", None)
                if ceiling is None or ceiling.get(scope) is None:
                    if audit_tool:
                        _audit_policy_decision(audit_tool, scope, item, True, _NOT_GOVERNED)
                    return True
        from kiro_crew.platform.context import current_context
        from kiro_crew.platform.governance import resolve
        from kiro_crew.platform.governance_parts.baseline import BASELINE_UNGATED

        decision = resolve(getattr(current_context(), "governance", None), None, scope, item)
        # An open control (RFC D3) keeps Crew's default when the policy is silent, so
        # its ``default``-layer permit stands; every other scope needs a policy permit.
        permitted = bool(getattr(decision, "permitted", False)) and (
            scope in BASELINE_UNGATED or follows_policy(decision)
        )
    except Exception:
        logger.debug("governance probe for %s failed; denying", scope, exc_info=True)
        permitted = False
    if audit_tool:
        _audit_policy_decision(audit_tool, scope, item, permitted, decision)
    return permitted


#: What :func:`policy_permits` records when no installed policy names the scope.
_NOT_GOVERNED = SimpleNamespace(rule="default", layer="default", reason="not governed")


def audit_refusal(tool_name: str, scope: str, item: str, reason: str) -> None:
    """SEL record of a refusal decided before the evaluator was asked. Never raises."""
    _audit_policy_decision(
        tool_name, scope, item, False, SimpleNamespace(rule="shape", layer="policy", reason=reason)
    )


def audit_decision(tool_name: str, scope: str, item: str, permitted: bool, reason: str) -> None:
    """SEL record of a decision the caller already took from :func:`policy_permits`
    unaudited, written once where it acted on it. Never raises."""
    _audit_policy_decision(
        tool_name,
        scope,
        item,
        permitted,
        SimpleNamespace(rule="policy", layer="policy", reason=reason),
    )


def _audit_policy_decision(
    tool_name: str, scope: str, item: str, permitted: bool, decision: object
) -> None:
    """Best-effort SEL record of the answer :func:`policy_permits` gave. Never raises."""
    try:
        from kiro_crew.sel import sel

        sel().log_governance_decision(
            session_key="",
            tool_name=tool_name,
            scope=scope,
            item=item,
            outcome="allowed" if permitted else "denied",
            rule=getattr(decision, "rule", "") or "",
            layer=getattr(decision, "layer", "") or "",
            reason=getattr(decision, "reason", "") or "governance error; denied (fail-closed)",
            critical=decision is None,
        )
    except Exception:
        logger.debug("could not audit the %s decision", scope, exc_info=True)


def sandbox_mode_floor(mode: Any, default: Any) -> Any:
    """``agent.sandbox`` as read, except an LTS build cannot read ``off``.

    There ``off`` reads as the shipped *default*, so local config cannot go below
    Crew's own sandbox; ``strict`` still narrows ("Minimum sandbox level", RFC D7). An
    ``oss`` build returns *mode* unchanged. Read by
    ``sandbox_tiers._clamp_sandbox_mode_to_floor``, the clamp every spawn path shares.
    """
    if mode == "off" and locked_off():
        return default
    return mode


def unsandboxed_exec_floor(allow: bool, platform_default: bool) -> bool:
    """``sandbox_allow_unsandboxed_exec`` as read; an LTS build cannot widen it.

    There a declared ``true`` reads as *platform_default* (fail-closed where a
    backend can exist), for the same reason as :func:`sandbox_mode_floor`; a
    declared ``false`` still narrows. An ``oss`` build returns *allow* unchanged.
    Read by ``sandbox_unavailable._allow_unsandboxed_exec``, the one gate.
    """
    if allow and locked_off():
        return platform_default
    return allow
