"""Gateway startup: decide what each enabled app may do, and spawn a backend for one.

``vet_enabled_apps`` and ``start_enabled_app_backends`` sit on either side of the moment
the whole application answers.

``vet_enabled_apps`` runs before it and finishes every decision something else could act
on: it reaps a prior generation's orphans, scrubs the MCP entries of disabled apps,
vets each enabled app fail-closed, revokes the executable resources of one no activation
boundary admits any more, registers the resources of the rest, and re-derives the worker
spec those changed. It reserves the fixed ports of the admitted ones too.

``start_enabled_app_backends`` runs after it, when an app's start comes
(``apps.boot_start``, one app at a time): it vets each app it is given again right before
its spawn. ``start_dashboard`` exports ``KIROCREW_BOUND_PORT`` before either, so a
backend's ``KIROCREW_GATEWAY_ORIGIN`` is always set.
"""

from __future__ import annotations

import concurrent.futures
import functools
import logging
from collections.abc import Callable
from typing import Any

from kiro_crew.apps import boot_latch
from kiro_crew.apps.backend_runtime import _FACADE, _facade
from kiro_crew.apps.backend_runtime.ports import (
    _MAX_PORT,
    _MIN_PORT,
    PortUnavailableError,
    _claim_port,
)
from kiro_crew.apps.backend_runtime.registration import _app_enabled_state, _set_backend_health
from kiro_crew.apps.backend_runtime.stale_reap import _reap_stale_app_backends
from kiro_crew.apps.backend_runtime.tracking import _spawn_stopping
from kiro_crew.apps.bridges_mcp_config import loads_mcp_config
from kiro_crew.apps.manager import get_app_manifest, list_apps
from kiro_crew.apps.verdict import AppRefusal, app_refusal
from kiro_crew.sel import sel

logger = logging.getLogger(_FACADE)


def vet_enabled_apps() -> list[dict[str, Any]]:
    """Settle what every installed app may do, and return the enabled ones. Blocking.

    Runs once per gateway start, before the whole application answers (a staged start
    accepts earlier, and answers nothing that reaches an app), so no request, session,
    MCP probe or cron can meet a resource this start withdraws: it returns only once
    every orphaned backend is gone, a disabled app's MCP entries are scrubbed, a denied
    app's agents, skills and MCP servers are revoked, an admitted app's are registered,
    and the worker spec mirrors the result. It spawns no app, but reserves the fixed
    ports of the backends that may start: an app that starts first because somebody
    opened it takes none of them.

    One pass over all the apps, so its cost is what each app differs in, not what each
    app has: a file is written only where it does not already hold what registration
    derives, the agent config is read once and written at most once
    (``one_agent_config_write``), and a record, a manifest or a folder listing is read
    again only when it changed (``spec_rebuild_memo.one_rebuild``). Nothing of that
    outlives the pass.

    The reap runs beside the rest on its own thread: it touches no app resource, and
    nearly all of its time is the grace a SIGTERM is owed, which a start after a clean
    stop does not owe at all.
    """
    # circular import: platform.context reaches the app manager.
    from kiro_crew.apps.app_file_reads import installed_apps_state
    from kiro_crew.apps.registration_batch import registration_batch
    from kiro_crew.platform.context import PlatformCompositionError
    from kiro_crew.spec_rebuild_memo import one_rebuild

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="app-reap"
    ) as reaper:
        # App backends left running by a prior (e.g. SIGKILLed) gateway generation.
        # See the RFC, "Apps as supervised sandboxed children".
        reaped = reaper.submit(_reap_stale_app_backends)
        # One rebuild of the agent snapshot and of the skill link index for the whole
        # pass: each covers every app, so one per app would grow with apps x agents.
        with registration_batch(), one_rebuild():
            before = installed_apps_state()
            apps = list_apps(grant_rows=False)
            refused = _settle_app_resources(apps)
            _take_down_apps_turned_off_since(before, apps)
        on = sum(1 for app_info in apps if app_info.get("enabled"))
        logger.info("Settled %d installed app(s), %d turned on", len(apps), on)
        _rederive_stale_worker_spec()
        # An orphan still holds its app's secret, so none may outlive this pass.
        reaped.result()
    for refusal in refused.values():
        if isinstance(refusal.error, PlatformCompositionError):
            # A host that cannot compose its platform has no policy to vet against. Its
            # apps were denied above; the start itself must not go on either.
            raise refusal.error
    enabled = [app_info for app_info in apps if app_info.get("enabled")]
    fixed = [
        app_info.get("name", "")
        for app_info in enabled
        if (backend := (app_info.get("manifest") or {}).get("backend") or {}).get("entryPoint")
        and backend.get("port", "auto") != "auto"
    ]
    # Only for an app that may start: another one may declare the same port.
    _preclaim_fixed_ports(
        [name for name in fixed if name not in refused and _app_enabled_state(name) is True]
    )
    return enabled


def _take_down(name: str, *, copy_edits: bool = False) -> list[tuple[str, Exception]]:
    """Remove the agents, skills and MCP servers registered for *name*.

    One kind that cannot be removed skips neither of the others. *copy_edits* copies each
    agent file first (``bridges_agents._deregister_agents``). Answers what could not be
    removed, and why.
    """
    # circular import: bridges imports from backend, so defer to call time.
    from kiro_crew.apps.bridges import (
        _deregister_agents,
        _deregister_mcp_servers,
        _deregister_skills,
    )

    copying = functools.partial(_deregister_agents, copy_edits=True)
    failed: list[tuple[str, Exception]] = []
    for resource_kind, deregister in (
        ("agents", copying if copy_edits else _deregister_agents),
        ("skills", _deregister_skills),
        ("MCP servers", _deregister_mcp_servers),
    ):
        try:
            deregister(name)
        except Exception as exc:  # noqa: BLE001 - boot must never crash on reconcile
            failed.append((resource_kind, exc))
    return failed


def _settle_app_resources(apps: list[dict[str, Any]]) -> dict[str, AppRefusal]:
    """Scrub, revoke and register for every app, with one write of the agent config.

    Returns the enabled apps that may not run, each with why.
    """
    # circular import: bridges imports from backend, so defer to call time.
    try:
        from kiro_crew.apps.bridges import one_agent_config_write
    except Exception as exc:  # noqa: BLE001 - boot must never crash on reconcile
        logger.warning("Boot resource reconcile unavailable: %s", exc)
        return {}

    refused: dict[str, AppRefusal] = {}
    try:
        with one_agent_config_write():
            _scrub_disabled_app_servers(apps)
            keep_something = _reconcile_enabled_apps(apps, refused)
    except Exception as exc:  # noqa: BLE001 - boot must never crash on reconcile
        logger.error(
            "Boot resource reconcile: the MCP servers of the apps could not be written to "
            "the agent config; it keeps what it held%s: %s",
            f", also of the denied app(s) {', '.join(refused)}" if refused else "",
            exc,
        )
        return refused
    else:
        try:
            _mark_entries_left(apps, refused, keep_something)
        except Exception:  # noqa: BLE001 - settled() is not reached: nothing is healed
            logger.warning("Boot: could not check what is left of apps", exc_info=True)
    for name, refusal in refused.items():
        if name not in keep_something:
            logger.warning(
                "Boot resource reconcile: revoked executable resources for denied app %s: %s",
                name,
                refusal.reason,
            )
    return refused


def _mark_entries_left(
    apps: list[dict[str, Any]], refused: dict[str, AppRefusal], failed: set[str]
) -> None:
    """Latch every app whose entries a session could still start (``boot_latch``), then
    let the heal claim the others. Reached only once the agent config is written."""
    from kiro_crew.apps.bridges import _mcp_json_path
    from kiro_crew.apps.bridges_mcp import _LEGACY_SHARED_MCP_PATH

    # Read back from both files: a removal that failed quietly shows only there.
    servers: list[str] = []
    unreadable = False
    # The shared file is the person's own: comments and trailing commas are fine there.
    for path, jsonc in ((_LEGACY_SHARED_MCP_PATH, True), (_mcp_json_path(), False)):
        try:
            config = loads_mcp_config(path.read_text(encoding="utf-8"), jsonc=jsonc)
            servers.extend(config.get("mcpServers", {}))
        except FileNotFoundError:
            pass
        except Exception:  # noqa: BLE001 - cannot tell is left
            unreadable = True
    running = {a.get("name", "") for a in apps if a.get("enabled")} - set(refused)
    # A held app the listing left out (an unreadable record) is checked too.
    for name in ({a.get("name", "") for a in apps} | set(boot_latch.held() or ())) - running:
        if unreadable or name in failed or any(n.startswith(f"{name}:") for n in servers):
            boot_latch.mark(name)
    boot_latch.settled()


def _take_down_apps_turned_off_since(
    before: dict[str, tuple[object, ...]], apps: list[dict[str, Any]]
) -> None:
    """Take down what this pass registered for an app turned off while it ran.

    ``kirocrew app disable`` runs in another process, and one that landed after *apps* was
    listed took down files this pass may have put back. Only an app whose files are not
    the ones *before* names is asked, and one that cannot be read is left as it is, as is
    an app that registers its own resources.
    """
    from kiro_crew.apps.app_file_reads import installed_apps_state

    now = installed_apps_state()
    for app_info in apps:
        name = app_info.get("name", "")
        if not app_info.get("enabled") or app_info.get("resources") == "app":
            continue
        if now.get(name) == before.get(name) or _app_enabled_state(name) is not False:
            continue
        logger.info("Boot: app %s was turned off meanwhile; taking its resources down", name)
        for resource_kind, exc in _take_down(name):
            boot_latch.mark(name)
            logger.error("Boot: could not take down the %s of app %s: %s", resource_kind, name, exc)


def _scrub_disabled_app_servers(apps: list[dict[str, Any]]) -> None:
    """Remove the MCP entries of every installed app that is not enabled.

    A disabled app's backend is not running, so its HTTP MCP url points at a dead port;
    left in the agent config it breaks EVERY kiro session (connect failure → "transient
    5xx" → 3 retries → hard error). Enable's deregister can be missed (crash mid-enable,
    a resources-mismatch branch), so boot reconciles it. Enabled apps are (re)registered
    with their live port via the health gate.
    """
    for app_info in apps:
        if app_info.get("enabled"):
            continue
        name = app_info.get("name", "")
        manifest = app_info.get("manifest", {})
        if not name or not manifest.get("mcpServers"):
            continue
        try:
            # circular import: bridges imports from backend, so defer to call time.
            from kiro_crew.apps.bridges import _deregister_mcp_servers

            removed = _deregister_mcp_servers(name)
            if removed:
                logger.info(
                    "Boot reconcile: scrubbed %d stale MCP server(s) for disabled app %s",
                    removed,
                    name,
                )
        except Exception as exc:  # noqa: BLE001 — boot must never crash on reconcile
            boot_latch.mark(name)
            logger.warning("Boot MCP reconcile failed for disabled app %s: %s", name, exc)


def _reconcile_enabled_apps(apps: list[dict[str, Any]], refused: dict[str, AppRefusal]) -> set[str]:
    """Register an admitted app's executable resources, revoke a denied one's.

    Agents, skills, cron definitions and MCP config are restored only for apps admitted
    by every activation boundary. A policy tightened after install must revoke stale
    derivative resources, not merely decline to start the backend.

    Puts each denied app in *refused*, with why, and returns those of them with something
    that could not be removed. The others are revoked once the agent config is written.
    """
    from kiro_crew.apps.bridges import (
        _scrub_legacy_shared_mcp,
        discard_agent_copies,
        reconcile_app_skills,
        reconcile_enabled_app_resources,
    )
    from kiro_crew.apps.execution import audit_admitted_apps

    keep_something: set[str] = set()
    admitted: dict[str, int] = {}
    for app_info in apps:
        if not app_info.get("enabled"):
            continue
        name = app_info.get("name", "")
        # Governance/admission/execution vetting is deny-by-default. Builtins
        # remain exempt from signature/allowlist admission, but their execution
        # exemption still requires immutable shipped name + path provenance.
        refusal = app_refusal(
            name,
            action="boot",
            origin=app_info.get("origin", ""),
            execution_action="resource_boot_reconcile",
            admitted=admitted,
        )
        if refusal is not None:
            refused[name] = refusal
            # The owner took nothing away when only a read failed: keep their edits.
            failed = _take_down(name, copy_edits=refusal.unread)
            if not refusal.unread:
                discard_agent_copies(name)
            for resource_kind, exc in failed:
                logger.error(
                    "Boot resource reconcile: FAILED to revoke resources (%s) for "
                    "denied app %s: %s",
                    resource_kind,
                    name,
                    exc,
                )
            if failed:
                keep_something.add(name)
            # _deregister_mcp_servers leaves the legacy shared mcp.json alone; the
            # boot reconcile is where every enabled app's entries leave it.
            _scrub_legacy_shared_mcp(name)
            continue

        try:
            registration = reconcile_enabled_app_resources(name)
            if registration.errors:
                logger.warning(
                    "Boot resource reconcile for app %s completed with errors: %s",
                    name,
                    registration.errors,
                )
            # A registration without errors linked the declared skills.
            reconcile_app_skills(name, relink=bool(registration.errors))
        except Exception as exc:  # noqa: BLE001 — boot must never crash on reconcile
            logger.warning("Boot resource reconcile failed for app %s: %s", name, exc)
    audit_admitted_apps(admitted, action="resource_boot_reconcile")
    return keep_something


def start_enabled_app_backends(
    apps: list[dict[str, Any]],
    *,
    stopping: Callable[[str], bool] = lambda _name: False,
) -> list[str]:
    """Start the backends of *apps*, ``list_apps`` rows of enabled apps. Blocking.

    Runs once the gateway answers (``apps.boot_start``), so a failure here costs the
    apps it concerns and never the gateway. Returns the names of the apps started.

    Each is handed the gateway's loopback origin (``KIROCREW_GATEWAY_ORIGIN``, built from
    ``KIROCREW_BOUND_PORT``). Once *stopping* answers True for an app its spawn does not
    begin, and one in flight ends its own child.
    """
    with_backend = [
        app_info
        for app_info in apps
        if app_info.get("manifest", {}).get("backend", {}).get("entryPoint")
    ]
    if not with_backend:
        return []

    admitted: list[str] = []
    for app_info in with_backend:
        name = app_info.get("name", "")
        if not _boot_spawn_refused(name, origin=app_info.get("origin", "")):
            admitted.append(name)

    # *apps* is a snapshot, and seconds can pass between it and here, long enough for
    # `kirocrew app disable` to land. Re-read enablement right before the spawn,
    # fail-closed: ``True`` only, since an unreadable state (None) is not a licence to
    # spawn.
    still_enabled = [n for n in admitted if _app_enabled_state(n) is True]
    for name in admitted:
        if name not in still_enabled:
            logger.info("Boot: %s is no longer enabled — not started", name)
    started = _start_backends(still_enabled, stopping=stopping)
    _rederive_stale_worker_spec()
    return started


def _boot_spawn_refused(name: str, *, origin: str) -> bool:
    """Vet one enabled app right before its boot spawn; log and audit a refusal.

    Governance: the ``apps`` allowlist is an activation ceiling, so it must gate startup
    re-activation too, not just the manual enable transition. A policy tightened AFTER
    an app was enabled would otherwise let the app load on the next restart (its
    persisted enabled=true bypasses the enable_app gate).

    Admission: an app enabled before a policy tightened (banned / allowlist-removed /
    now-unsigned) must NOT keep running across restarts. Built-ins whose copy ships here
    are trusted first-party code shipped unsigned, so they are exempt (same carve-out as
    enable_app); a require_signature policy would strand every core app otherwise.

    Fails CLOSED: a vet that itself errors (transient I/O, a bug in the admission logic)
    refuses this app and leaves the others to be judged on their own.
    """
    refusal = app_refusal(name, action="boot", origin=origin)
    if refusal is None:
        return False
    if refusal.asked == "governance":
        logger.warning("App %s not started: blocked by governance policy: %s", name, refusal.reason)
        return True
    if refusal.error is not None:
        logger.error(
            "Boot admission re-vet failed for app %s: %s; treating as denied (fail-closed)",
            name,
            refusal.error,
        )
    logger.warning(
        "Boot: skipping enabled app %s, blocked by admission policy: %s",
        name,
        refusal.reason,
    )
    try:
        sel().log_api_access(
            caller="gateway",
            operation="app_backend_boot",
            outcome="denied",
            resources=name,
            error=refusal.reason,
        )
    except Exception as exc:
        logger.debug("SEL audit failed for app %s boot deny: %s", name, exc)
    return True


def _rederive_stale_worker_spec() -> None:
    """Re-derive ``kirocrew-worker.json`` when a boot app pass changed what it mirrors.

    The boot rebuild derived it from ``kirocrew.json`` before the reconcile wrote each
    app's MCP servers there again; a gateway that now runs from another interpreter moves
    an app's stdio server to it. The start wave then registers an adopted backend's live
    URL, so each pass checks after its own writes. Left to the first worker spawn, the
    MCP broker's first rewrite after the bind would build the worker's overlay from the
    old entries. The check is the
    spawn gate's (``_derived_spec_matches_default``), so a boot that changed nothing
    writes nothing; a default it cannot read is the spawn gate's to refuse.
    """
    # Deferred: a name this owner binds at module level becomes a backend facade export.
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_files import WORKER_AGENT_FILENAME

    try:
        if agent_mod._derived_spec_matches_default(WORKER_AGENT_FILENAME.removesuffix(".json")):
            return
    except Exception:  # noqa: BLE001 — boot must never crash on this check
        logger.debug("Boot: the worker spec could not be checked", exc_info=True)
        return
    agent_mod.rederive_worker_agent("the boot app pass")


def _preclaim_fixed_ports(names: list[str]) -> None:
    """Reserve every declared fixed port before concurrent spawns are submitted.

    Best-effort and non-fatal: an unreadable manifest or an out-of-range/duplicate
    port is simply left to the spawn itself, which already validates and reports
    it. This only removes the ordering hazard; it never decides whether an app may
    start.
    """

    for name in names:
        try:
            manifest = get_app_manifest(name)
            if manifest is None:
                continue
            port_str = str(manifest.backend.port)
            if not port_str or port_str == "auto":
                continue
            port = int(port_str)
        except (AttributeError, TypeError, ValueError):
            continue
        if not (_MIN_PORT <= port <= _MAX_PORT):
            continue
        try:
            _claim_port(name, port)
        except PortUnavailableError as exc:
            # Two apps declaring the same fixed port: a real conflict the spawn
            # path reports per app. Log once here for the boot-time picture.
            logger.warning("Boot: fixed-port pre-claim for app %s skipped: %s", name, exc)


def _start_backends(names: list[str], *, stopping: Callable[[str], bool]) -> list[str]:
    """Spawn the backend of each of *names* in turn; return those that started.

    How many apps start side by side is decided by ``apps.boot_start``, which has each app
    started by a call of its own. *stopping* is :func:`start_enabled_app_backends`'s.

    A spawn that raises or returns ``None`` costs its own app: it must never take down
    the gateway (Slack, dashboard, every session) or another app.
    """
    started: list[str] = []
    for name in names:
        if stopping(name):
            continue
        # The spawn itself asks this, right before it launches its child and while it
        # watches it.
        asked = _spawn_stopping.set(lambda name=name: stopping(name))  # type: ignore[misc]
        try:
            ap = _facade().start_app_backend(name)
        except Exception as exc:  # noqa: BLE001 - a start must never crash on one app
            # Such as ``sandbox.wrap_argv``, which refuses where there is no OS-level
            # sandbox backend (macOS 26 removed sandbox-exec).
            logger.error(
                "Boot: failed to start backend for app %s: %s — skipping (gateway continues)",
                name,
                exc,
            )
            try:
                sel().log_api_access(
                    caller="gateway",
                    operation="app_backend_boot",
                    outcome="error",
                    resources=name,
                    error=str(exc),
                )
            except Exception as sel_exc:
                logger.debug("SEL audit failed for app %s boot error: %s", name, sel_exc)
            continue
        finally:
            _spawn_stopping.reset(asked)
        if ap is None:
            continue
        started.append(name)
        logger.info("Auto-started backend for app %s on port %d", name, ap.port)
        # MCP re-registration is HEALTH-GATED: the health-check loop started by
        # start_app_backend calls _gate_mcp_registration once /health passes, writing the
        # HTTP MCP url with the real allocated port (which may differ from the manifest's
        # illustrative port). Registering here, before health, is exactly what could leave
        # a dead url for an enabled-but-never-healthy app and break every kiro-cli session.
        # EXCEPTION: an adopted already-healthy instance runs no health loop, so register
        # it synchronously now. Routed through the shared transition so this shares one
        # order with the watch that _start_adopted_health_watch has by now armed on the
        # same record: the two must not interleave their mcp.json writes.
        if ap.healthy:
            _set_backend_health(ap, healthy=True)
    return started
