"""Switching an installed app on and off, and opening it.

``handle_enable_app`` and ``handle_disable_app`` with the built-in service sync they
drive, and ``handle_open_app`` with the desktop environment its ``openCommand``
launcher keeps. The ``setup.onEnable`` runner and its client-install platform check
are in ``routes_lifecycle``, shared with the update routes.

Part of the ``kiro_crew.apps.routes`` family: callers and tests reach every name here
as ``kiro_crew.apps.routes.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from typing import Any

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.apps import boot_start, permissions_waiting_note
from kiro_crew.apps.backend import start_app_backend, stop_app_backend
from kiro_crew.apps.dependencies import resolve_dependencies as _resolve_deps
from kiro_crew.apps.event_bus import build_broadcast_fn
from kiro_crew.apps.execution import app_execution_denied
from kiro_crew.apps.hooks_integration import on_app_enable
from kiro_crew.apps.manager import (
    app_enabled_state,
    app_lifecycle_lock,
    apps_dir,
    disable_app,
    enable_app,
    get_app,
    revoke_agent_tools,
)
from kiro_crew.apps.manifest import Dependencies
from kiro_crew.apps.point_grants import point_grant_families
from kiro_crew.apps.registry import _manifest_shell_platform_refusal, minimal_env
from kiro_crew.apps.routes_kiro import kiro_consent_refusal
from kiro_crew.apps.routes_lifecycle import (
    _backend_platform_refusal,
    _deregister_app_off_loop,
    _get_app_or_refuse,
    _redact_warning,
    _refuse_while_startup_hook_runs,
    _register_app_off_loop,
    _run_on_enable_script,
    _unregister_notification_channels,
)
from kiro_crew.apps.spawn_sdk import build_spawn_impl
from kiro_crew.apps.teardown import teardown_app_runtime
from kiro_crew.config.loader import ConfigReadError, config_path, update_config_locked
from kiro_crew.executors import subprocess_executor
from kiro_crew.sandbox import (
    app_backend_secret_mask_targets,
    cgroup_scope_argv,
    create_subprocess_limited,
    scrub_env,
    wrap_argv,
    wrap_argv_async,
)
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.apps.routes")


#: Variables an ``openCommand`` launcher needs in order to reach the running
#: desktop session, copied through on top of the :func:`minimal_env` allowlist
#: (which has none of them). Every name here is a LOCATION HINT -- a display
#: number, an X authority file path, a bus address, a session flavour -- so
#: copying them widens what the child can FIND, never what it can
#: authenticate as. Enumerated rather than pattern-matched: a prefix rule over
#: the parent environment is how a credential reaches an app-authored shell by
#: accident. ``XDG_RUNTIME_DIR`` is absent because the allowlist already
#: carries it.
#:
#: ``DBUS_SESSION_BUS_ADDRESS`` is listed so a launcher sees the gateway's value, but
#: the sandbox decides what the child reaches, not this list: :func:`handle_open_app`
#: wraps with ``wrap_argv``, and on Linux the sandbox hides the session and
#: accessibility bus sockets and the user manager's directory on every tier and sets
#: the bus address to ``disabled:`` inside. ``XDG_RUNTIME_DIR`` stays in
#: ``minimal_env``'s allowlist because the Wayland socket lives there. The positive
#: control in ``test/test_s29_spawn_env_regression.py`` pins the env and
#: ``test/test_open_command_bus_locators.py`` pins the argv chain; change this
#: comment and those tests together.
_OPEN_COMMAND_DESKTOP_ENV_KEYS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "DBUS_SESSION_BUS_ADDRESS",
    "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP",
)


# ---------------------------------------------------------------------------
# Builtin app helpers — sync config.json and stop/start live services
# ---------------------------------------------------------------------------


# Maps builtin app names to their config.json key and dashboard state
# restart callback attribute.  Only apps with a live gateway service
# (not just metadata) need entries here.  Empty in the open-source build —
# no bundled builtin ships a live gateway service.
_BUILTIN_SERVICE_APPS: dict[str, tuple[str, str]] = {}


def _sync_builtin_config(name: str, *, enabled: bool) -> None:
    """Update config.json for a builtin app so gateway reads the right state on restart.

    Blocking: performs a file-locked read-modify-write of config.json and then,
    on Windows, applies the owner-only lockdown (``restrict_to_owner``,
    in-process — but a possible SMB round-trip on a network-homed data home).
    Callers on the event loop must offload this through ``asyncio.to_thread``.
    """
    cfg_key, _ = _BUILTIN_SERVICE_APPS.get(name, (None, None))
    if cfg_key is None:
        return

    def _mutate(data: dict) -> dict:
        data.setdefault(cfg_key, {})["enabled"] = enabled
        return data

    # update_config_locked, the required path for new config.json mutations:
    # the whole read-modify-write runs under an advisory sidecar file lock, so
    # this write is serialized against every other converted writer and other
    # processes — not merely against itself, which is all an in-module lock
    # could offer. The write itself is mode-preserving (an operator's
    # tightened 0600 survives) and symlink-safe. A corrupt config fails
    # closed; it is re-raised as OSError because that is the failure type the
    # call sites catch and surface as a warning.
    try:
        update_config_locked(config_path(), mutate=_mutate)
    except ConfigReadError as exc:
        raise OSError(f"Could not read config.json: {exc}") from exc
    if not platform_compat.IS_POSIX:  # pragma: no cover — exercised on Windows CI
        # POSIX mode bits are meaningless on Windows, so the preserved mode
        # protects nothing there. update_config_locked's write path
        # (write_config_atomically) applies the owner-only DACL itself on a
        # LOCAL volume, but deliberately skips it on a network-homed data home
        # (it can be reached from the event loop, and a DACL write to a UNC or
        # mapped-drive path costs an unbounded SMB round-trip). This caller
        # runs off-loop (to_thread), so it can afford that round-trip and
        # applies the lockdown unconditionally — on a network-homed data home
        # this is the only lockdown config.json gets, and config.json can hold
        # inline credentials. Warn rather than raise — the settings write
        # itself succeeded, and the callers must still notify the service of
        # the new enabled state.
        try:
            platform_compat.restrict_to_owner(config_path())
        except OSError:
            logger.warning("could not restrict config.json permissions", exc_info=True)
    logger.info("Synced config.json %s.enabled = %s", cfg_key, enabled)


async def _notify_builtin_service(request: web.Request, name: str) -> str | None:
    """Stop/start a builtin service via its dashboard restart callback.

    Returns None on success, or a warning string on failure.
    The restart callback re-reads config.json, so calling _sync_builtin_config
    first ensures the service picks up the new enabled state.
    """
    _, restart_attr = _BUILTIN_SERVICE_APPS.get(name, (None, None))
    if restart_attr is None:
        return None
    state = request.app.get("state")
    if state is None:
        return "no gateway state available — restart gateway to apply"
    restart_fn = getattr(state, restart_attr, None)
    if restart_fn is None:
        return "no restart callback available — restart gateway to apply"
    try:
        result = await restart_fn()
        if result == "ok" or result == "init returned without service":
            return None
        # nosemgrep: python.flask.security.audit.directly-returned-format-string.directly-returned-format-string -- the warning text goes into a JSON response and is never rendered as HTML
        return f"restart returned: {result}"
    except Exception as exc:
        logger.warning("Builtin service restart failed for %s: %s", name, exc)
        return f"restart failed: {exc}"


#: The most ``agentToolsRevoke`` entries one request reads; a switch sends one.
MAX_AGENT_TOOLS_REVOKE = 16


async def _revoke_agent_tools(request: web.Request, name: str, raw: Any) -> web.Response:
    """``agentToolsRevoke``: a dashboard user turns approved agent tools off (``revoke_agent_tools``).

    The caller already passed ``handle_enable_app``'s gates: an app token is refused,
    and ``require_owner_dashboard_request`` admits only a signed-in dashboard user
    (the owner or a Shared Crew teammate). The app is not enabled or touched otherwise.
    """
    if (
        not isinstance(raw, list)
        or len(raw) > MAX_AGENT_TOOLS_REVOKE
        or not all(isinstance(e, str) for e in raw)
    ):
        return web.json_response(
            {
                "error": f"agentToolsRevoke must list at most {MAX_AGENT_TOOLS_REVOKE} entries",
                "code": "invalid_agent_tools_revoke",
            },
            status=400,
        )
    async with app_lifecycle_lock(name):
        result = await asyncio.to_thread(revoke_agent_tools, name, raw)
    if result.error_code == "agent_tools_not_saved":
        return web.json_response(
            {"error": result.error, "code": "agent_tools_not_saved"}, status=500
        )
    if not result.ok:
        return web.json_response(
            {"error": result.error, "code": "agent_tools_revoke_failed"}, status=400
        )
    return web.json_response(result.to_dict())


async def handle_enable_app(request: web.Request) -> web.Response:
    """POST /api/apps/{name}/enable — enable an app.

    Behavior depends on ``resources`` field:
    - ``gateway``: register_app() + start_backend() + run onEnable
    - ``app``: run onEnable only

    If onEnable fails, the enable is rolled back (app stays disabled) — EXCEPT
    for a ``platform.installMode: "client"`` app, whose script is advisory. For a
    server-install app the script is part of bringing the app up, so a failure
    means the app would be enabled but broken and rolling back is right. A client
    app's script instead launches a desktop application distributed SEPARATELY
    (an ``open "$HOME/Applications/<App>.app"``), so on
    a host where the user has not installed that application yet the script can
    only fail — and rolling back made the dashboard half of the app impossible to
    enable at all, reporting "onEnable script failed — app remains disabled" with
    no way forward. Enabling is also the step that reveals the app's own page,
    which is where a user learns how to get the desktop half.

    The script is skipped outright when the gateway's OS is not in the app's
    ``platform.os``: nothing else on the enable path consults that field, so a
    macOS-only app enabled on Linux/Windows would otherwise run a command that
    cannot succeed there.
    """
    # Dashboard-only. ``_app_owns_path`` grants an app token its own
    # ``/api/apps/{name}/**`` namespace, and ``disable_app`` only flips
    # ``enabled`` -- the token stays valid. Enabling is the user's consent
    # moment: ``app_can_manage_session_approvals`` reads ``enabled`` as the
    # live grant, and an update that widens the grant leaves the app disabled
    # precisely so the user re-enables it deliberately. An app that could POST
    # its own enable route would turn both into a formality, so refuse app
    # identities outright (mirrors ``handle_uninstall_preview``).
    if request.get("app"):
        sel().log_api_access(
            caller=request.get("app", ""),
            operation="app_enable_forbidden",
            outcome="denied",
            source="app_routes",
            resources=request.path,
            error="app token cannot enable an app",
        )
        return web.json_response(
            {
                "error": "app tokens cannot enable apps",
                "code": "app_token_forbidden",
            },
            status=403,
        )

    # local import: avoids a circular import with dashboard.handlers
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "app_enable")
    if denied is not None:
        return denied

    name = request.match_info["name"]
    info = await _get_app_or_refuse(name)
    if not info:
        return web.json_response({"error": f"app {name!r} not installed"}, status=404)
    from kiro_crew import bot_chat_app_tools

    body: dict[str, Any] = {}
    if request.can_read_body:
        try:
            parsed = await request.json()
            if isinstance(parsed, dict):
                body = parsed
        except (json.JSONDecodeError, web.HTTPBadRequest, UnicodeDecodeError, LookupError):
            # ``request.json()`` decodes the body with the declared charset
            # before parsing: a bad charset or invalid bytes must land on the
            # same "no body" path as malformed JSON, not a 500.
            pass
    if "agentToolsRevoke" in body:
        # The app page's switch: it only narrows, and does nothing else on this route.
        return await _revoke_agent_tools(request, name, body["agentToolsRevoke"])
    session_approval_consent = body.get("sessionApprovalConsent") is True
    # Whether the disclosure the owner confirmed named member threads. Consent
    # covers only what was shown, so it travels with the request rather than
    # being inferred from the manifest at write time (``enable_app``).
    member_threads_consent = session_approval_consent and body.get("memberThreadsConsent") is True
    # The entries the owner was shown, as {"api": [...], "events": [...], ...}.
    # Anything else approves nothing: a bare flag cannot say what was seen.
    raw_grants = body.get("grantsConsent")
    grants_consent: dict[str, list[str]] | None = None
    if isinstance(raw_grants, dict):
        grants_consent = {
            family: [e for e in raw_grants.get(family) or [] if isinstance(e, str)]
            for family in ("api", "events", *point_grant_families())
            if isinstance(raw_grants.get(family) or [], list)
        }
    # The grant id of each Connection the page showed, sent back with its approval.
    raw_calls = body.get("connectionCallGrants")
    connection_call_grants = (
        {k: v for k, v in raw_calls.items() if isinstance(k, str) and isinstance(v, str)}
        if isinstance(raw_calls, dict)
        else None
    )
    if session_approval_consent or grants_consent is not None:
        # Consent hands an app control of the OWNER's sessions, so only the
        # owner can give it. Same gate the other machine-global mutations use.
        # Approving held-back api/events entries widens the app the same way.
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        denied = await require_owner_dashboard_request(request, "app_enable_session_consent")
        if denied is not None:
            return denied
        # Kiro operations run with the host owner's own Kiro sign-in: the host owner only.
        denied = kiro_consent_refusal(request, grants_consent)
        if denied is not None:
            return denied
        # Connection tools spend the host owner's own sign-in: the host owner only.
        from kiro_crew.apps.connection_call_routes import connection_call_consent_refusal

        denied = connection_call_consent_refusal(request, grants_consent)
        if denied is not None:
            return denied

    resources = info.get("resources", "gateway")
    manifest = info.get("manifest", {})

    # Per-app lifecycle lock: enable mutates metadata, registers resources,
    # and starts the backend — must not interleave with a concurrent
    # install/update/uninstall of the same app (e.g. enabling while an
    # off-loop uninstall is deleting the app directory).
    async with app_lifecycle_lock(name):
        # A change card's step goes only while the app is as the card read it.
        from kiro_crew.dashboard.handlers.undo_identity_guard import app_card_refusal

        if (card_refusal := await app_card_refusal(request, name)) is not None:
            return card_refusal
        # A re-enable repeats every step but the Python hooks: the flag does not prove
        # onEnable ran (a file-only CLI enable skips it), while hook_reconcile loads hooks.
        was_enabled = await asyncio.to_thread(app_enabled_state, name) is True
        result = await asyncio.to_thread(
            enable_app,
            name,
            session_approval_consent=session_approval_consent,
            member_threads_consent=member_threads_consent,
            grants_consent=grants_consent,
            connection_call_grants=connection_call_grants,
        )
        if not result.ok:
            sel().log_api_access(
                caller="dashboard",
                operation="app_enable",
                outcome="failed",
                resources=name,
                error=result.error,
            )
            from kiro_crew.apps.connection_call_grants import CONSENT_REFUSAL_STATUS

            refused = CONSENT_REFUSAL_STATUS.get(result.error_code or "")
            if refused is not None:
                # A refused approval of Connection tools: the page reloads (409) or retries (503).
                return web.json_response(
                    {"ok": False, "name": name, "error": result.error, "code": result.error_code},
                    status=refused,
                )
            return web.json_response(result.to_dict(), status=400)

        # Enabling a replacement install can revoke an older running turn's grant.
        try:
            from kiro_crew.dashboard.crew_api_response_cancel import stop_turns_of_ended_grants

            await stop_turns_of_ended_grants(request)
        except Exception as exc:  # noqa: BLE001 - the enable is already committed
            logger.warning("could not stop ended Crew API turns (%s)", type(exc).__name__)

        resp: dict[str, Any] = result.to_dict()
        if result.warnings:
            resp["warnings"] = [_redact_warning(line) for line in result.warnings]
        if result.notice == "approval_not_in_effect":
            # ``enable_app`` puts this one last. The page shows it apart from the others.
            resp["approval_held"] = resp["warnings"][-1]
        if grants_consent and grants_consent.get("browserRecipeWatch"):
            # A watch with nothing to run has ended; the new yes starts it again.
            from kiro_crew.dashboard.handlers.browser_media_watch import (  # noqa: PLC0415
                watch_app_tabs,
            )

            try:
                watch_app_tabs(request.app.get("state"), name)
            except Exception:  # noqa: BLE001 - the approval is stored; a watch starts later
                logger.warning("could not restart the media watch of an app", exc_info=True)

        # Register resources if gateway-managed
        if resources == "gateway":
            reg = await _register_app_off_loop(name)
            backend = await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(), start_app_backend, name
            )
            # MCP re-registration is HEALTH-GATED and happens inside start_app_backend,
            # not here. register_app ran before the backend was up, so an HTTP MCP server
            # with backend.port:"auto" still carries the manifest's illustrative port; the
            # health-check loop rewrites it to the real allocated port once /health passes
            # (and scrubs it if the backend never becomes healthy — the dead-url shape
            # that broke kiro-cli). An ADOPTED instance runs no health loop, so the
            # adoption path registers it through the same serialized transition before
            # arming its watch. Re-registering here instead would race that watch: the
            # call is queued after this handler returns, so a demotion could scrub in
            # between and the queued write would restore the dead url.
            resp["registration"] = reg.to_dict()
            # A declared skill registration left out: the enable landed, so each is
            # a warning the dashboard and the CLI show, not only a log line.
            for line in reg.left_out:
                resp.setdefault("warnings", []).append(_redact_warning(line))
            if backend:
                resp["backend"] = backend.to_dict()
            # A native-Windows exec backend is refused with the same None as "no
            # backend"; name the refusal so the enable does not read as a clean start.
            backend_refused = await _backend_platform_refusal(name, backend)
            if backend_refused:
                resp["backend_refused"] = backend_refused

        # Resolve declared dependencies (if any)
        deps_data = manifest.get("dependencies")
        if deps_data and isinstance(deps_data, dict):
            deps = Dependencies.from_dict(deps_data)
            dep_result = await _resolve_deps(name, deps)
            sel().log_api_access(
                caller="dashboard",
                operation="app_enable_resolve_deps",
                outcome="partial_failure" if dep_result.failed else "success",
                resources=name,
                error=str(dep_result.failed) if dep_result.failed else "",
            )
            dep_info: dict[str, Any] = {}
            if dep_result.installed:
                dep_info["installed"] = dep_result.installed
            if dep_result.failed:
                dep_info["failed"] = dep_result.failed
            if dep_result.missing:
                dep_info["missing"] = dep_result.missing
            if dep_info:
                resp["dependencies"] = dep_info

        # Run onEnable script. A client-install app's script is advisory: it
        # addresses a separately-distributed desktop application, so it neither
        # gates nor rolls back the enable (see this handler's docstring).
        on_enable, roll_back = await _run_on_enable_script(name, manifest)
        if on_enable is not None:
            if roll_back:
                # Rollback: disable the app again
                if resources == "gateway":
                    await asyncio.get_running_loop().run_in_executor(
                        subprocess_executor(), stop_app_backend, name
                    )
                    await _deregister_app_off_loop(name)
                disabled = await asyncio.to_thread(disable_app, name)
                # `disable_app` fails closed (an unrecorded disable, an unrevoked
                # host-exec grant), so only its result may say the app is off.
                if disabled.ok:
                    try:
                        await stop_turns_of_ended_grants(request)
                    except Exception as exc:  # noqa: BLE001 - the disable is committed
                        logger.warning(
                            "could not stop ended Crew API turns (%s)", type(exc).__name__
                        )
                    error = "onEnable script failed — app remains disabled"
                else:
                    error = _redact_warning(
                        "onEnable script failed and the app could not be disabled: "
                        + (disabled.error or "unknown error")
                    )
                sel().log_api_access(
                    caller="dashboard",
                    operation="app_enable",
                    outcome="failed",
                    resources=name,
                    error="onEnable script failed" if disabled.ok else error,
                )
                # Rolled back to off, the app asks for nothing (``permissions_waiting_note``).
                await permissions_waiting_note.publish(request.app.get("state"), name)
                return web.json_response(
                    {
                        "ok": False,
                        "name": name,
                        "error": error,
                        "script_output": on_enable["output"],
                        "code": "on_enable_failed",
                    },
                    status=400,
                )
            resp["onEnable"] = on_enable

        # Invoke Python lifecycle hooks (routes + on_startup) — runs AFTER shell scripts
        try:
            state = request.app.get("state")
            # An explicit enable starts afresh: a backoff left by an earlier failed
            # load must neither delay the next attempt (this one, or the reconciler's
            # next tick for an app that was already on) nor keep its traceback out of
            # the log. Imported here so the ``kiro_crew.apps.routes`` facade, which
            # mirrors every module-level name of this owner, does not grow one for it.
            from kiro_crew.apps.hook_load_backoff import forget as forget_load_backoff

            forget_load_backoff(name)
            hooks_result = (
                None
                if was_enabled
                else await on_app_enable(
                    name,
                    info,
                    cron_service=getattr(state, "crons", None),
                    # state exposes broadcast_ws, not broadcast: the old
                    # getattr(state, "broadcast", None) always resolved to None, so an
                    # app enabled from the dashboard got NO event bus at all.
                    broadcast_fn=(
                        build_broadcast_fn(state.broadcast_ws) if state is not None else None
                    ),
                    spawn_impl=(
                        build_spawn_impl(getattr(state, "subagents", None))
                        if state is not None
                        else None
                    ),
                )
            )
            if hooks_result:
                # Redact any sensitive content in health_status issues
                if "health_status" in hooks_result:
                    hs = hooks_result["health_status"]
                    if "issues" in hs:
                        hs["issues"] = [_redact_warning(i) for i in hs["issues"]]
                # A cron entry registration refused: the enable landed, so each is
                # a warning the dashboard and the CLI show, not only a log line.
                for line in hooks_result.pop("crons_refused", ()):
                    resp.setdefault("warnings", []).append(_redact_warning(line))
                resp["hooks"] = hooks_result
        except Exception as exc:
            logger.warning("Hook execution failed for %s: %s", name, exc)
            resp.setdefault("warnings", []).append(_redact_warning(f"hooks failed: {exc}"))

        # Sync config.json and start live service for builtin apps
        origin = info.get("origin", "")
        if origin == "builtin" and name in _BUILTIN_SERVICE_APPS:
            try:
                # ``run_config_write``, not a bare ``to_thread``: the helper is a
                # read-modify-write of the SAME ``config.json`` the legacy dashboard
                # writers (agents endpoint, updates.py, security.py, messaging.py,
                # mcp.py, core.py STT) mutate while holding ONLY the loop-side
                # ``_get_config_lock``. ``update_config_locked`` inside the helper
                # takes only the sidecar advisory flock, which excludes nothing that
                # family respects -- so a settings PUT landing mid-write commits from
                # a snapshot taken before it and silently reverts this app's enabled
                # flag, or loses the user's settings. ``run_config_write`` is the one
                # entry point that holds BOTH generations, and it still hands the
                # blocking work (the flock wait, and on Windows the owner-only
                # lockdown's possible SMB round-trip) to a worker, so the loop never
                # stalls -- the property the previous ``to_thread`` was there for.
                #
                # Lock order is app_lifecycle_lock -> config lock, matching
                # ``_run_uninstall`` (routes_uninstall.py), which already nests them that way
                # for the same reason. Verified across the tree: 14 functions take
                # ``app_lifecycle_lock`` and none of them is reachable from inside a
                # config-lock block, so the reverse order does not exist.
                #
                # Call-time import for the layering reason documented at the
                # ``_get_config_lock`` import in routes.py: ``apps`` sits below
                # ``dashboard`` and must not depend on it at load time.
                from kiro_crew.dashboard.chat_utils import run_config_write

                await run_config_write(_sync_builtin_config, name, enabled=True)
            except OSError as exc:
                logger.warning("Failed to sync config.json for %s: %s", name, exc)
                resp.setdefault("warnings", []).append(
                    _redact_warning(f"config sync failed: {exc}")
                )
            else:
                svc_warn = await _notify_builtin_service(request, name)
                if svc_warn:
                    resp.setdefault("warnings", []).append(_redact_warning(svc_warn))

        # The record as enabled, not as read before the lock: a reinstall it waited on
        # may have changed the servers.
        enabled_info = await asyncio.to_thread(get_app, name) or {}
        reach_chats = enabled_info.get("resources", "gateway") == "gateway" and bool(
            enabled_info.get("manifest", {}).get("mcpServers")
        )
        sel().log_api_access(
            caller="dashboard", operation="app_enable", outcome="completed", resources=name
        )
        # Under the lock, so a disable that waits on it announces after this, never before.
        _announce_app_state(request, name, enabled=True)

    # After the lock: a gateway-managed app's MCP servers are in the agent spec, or will be
    # once its backend's health watch writes an HTTP one, so end as an MCP page write does
    # and a chat already open gets them too (app-kit-platform §1).
    if reach_chats:
        from kiro_crew.dashboard.handlers.template_server_request import _reach_sessions

        try:
            await _reach_sessions(request)
        except Exception:  # noqa: BLE001 - the enable has committed
            logger.warning("Open chats did not get %s's MCP change", name, exc_info=True)
    # A Bot chat the owner turned this app's server on for reconnects (``bot_chat_app_tools``).
    await bot_chat_app_tools.after_app_change(request.app.get("state"))
    if grants_consent is not None:
        # The approval: a note asking for what is now approved stops asking.
        await permissions_waiting_note.publish(request.app.get("state"), name)
    return web.json_response(resp)


async def _stop_crew_api_turns(request: web.Request, name: str) -> None:
    """Stop the running Crew API turns of *name*'s grant, which its disable paused."""
    from kiro_crew.apps.crew_api_grant import installed_grant_id
    from kiro_crew.dashboard.crew_api_response_cancel import stop_turns_of_grant

    grant_id = await asyncio.to_thread(installed_grant_id, name)
    if grant_id is None:
        return
    try:
        await stop_turns_of_grant(request, grant_id)
    except Exception as exc:  # noqa: BLE001 - the disable is done; its token is refused
        logger.warning("could not stop %s's Crew API turns (%s)", name, type(exc).__name__)


async def handle_disable_app(request: web.Request) -> web.Response:
    """POST /api/apps/{name}/disable — disable an app.

    Behavior depends on ``resources`` field:
    - ``gateway``: run onDisable + stop_backend() + deregister_app()
    - ``app``: run onDisable only
    If onDisable fails, disable proceeds anyway (with warnings).
    """
    # local import: avoids a circular import with dashboard.handlers
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "app_disable")
    if denied is not None:
        return denied
    name = request.match_info["name"]
    info = await _get_app_or_refuse(name)
    if not info:
        # No installed record, but a Bot chat may still run the app's tools: stop
        # those from the Bot tracking tables before answering.
        from kiro_crew.bot_chat_ending_fence import stop_tracked_bot_chats

        failed = await stop_tracked_bot_chats(request.app.get("state"), name)
        if failed:
            return web.json_response(
                {
                    "error": f"app {name!r} is not installed, but its Bot chats could not be stopped",
                    "code": "bot_chat_stop_incomplete",
                    "bot_chat_stop_failed": failed,
                    "retryable": True,
                },
                status=409,
            )
        return web.json_response({"error": f"app {name!r} not installed"}, status=404)

    warnings: list[str] = []
    _disable_bot_stop_failures: list[str] = []
    from kiro_crew.bot_chat_app_tools import app_stop_fence

    # Per-app lifecycle lock: disable stops the backend and deregisters
    # resources — must not interleave with a concurrent install/update/
    # uninstall/enable of the same app. The stop fence spans the teardown and
    # the disabled-state write, so no Bot chat mounts the app in between. A gateway
    # still starting the app holds that lock, and gives it up for as long as this lasts.
    async with boot_start.given_up(name), app_lifecycle_lock(name), app_stop_fence(name):
        # A change card's step goes only while the app is as the card read it.
        from kiro_crew.dashboard.handlers.undo_identity_guard import app_card_refusal

        if (card_refusal := await app_card_refusal(request, name)) is not None:
            return card_refusal
        startup_refusal = await _refuse_while_startup_hook_runs(name, action="disable")
        if startup_refusal is not None:
            return startup_refusal
        # Teardown decides whether app code may run from `enabled`; read it under the lock.
        if (enabled := await asyncio.to_thread(app_enabled_state, name)) is not None:
            info = {**info, "enabled": enabled}

        # `onDisable` is NOT run here: it runs inside `teardown_app_runtime`
        # below, so that revoking an app's execution grant runs it too. Keeping it
        # handler-only would make revoke weaker than disable — see the ordering
        # rationale in apps/teardown.py. Running it here as well would run the
        # app's script twice per disable.
        #
        # Invoke Python lifecycle hooks, stop the backend PROCESS, and deregister
        # resources through the ONE shared teardown that revoking an app's
        # third-party execution grant also calls — see apps/teardown.py. Keeping a
        # second copy here is how the revoke path came to miss steps.
        teardown = await teardown_app_runtime(name, info, state=request.app.get("state"))
        # This handler's documented contract is that disable proceeds even when a
        # step fails, so both lists become user-visible warnings rather than an
        # abort. (Trust revocation treats `failures` as fatal instead — it must not
        # claim an app was stopped when its crons may still fire.)
        for note in (*teardown.warnings, *teardown.failures):
            warnings.append(_redact_warning(note))
        # Bot-chat stop failures go in their own key, which the Apps page shows
        # as the stop-failed notice with the Bots' names and a retry, the same
        # notice uninstall and trust revoke get; they are not repeated as raw
        # warnings, which would name the Bots by slug.
        _disable_bot_stop_failures = teardown.bot_stop_failures
        if teardown.bot_stop_errored and not _disable_bot_stop_failures:
            # stop_app_bot_chat_servers raised: which Bot chats still run is unknown.
            _disable_bot_stop_failures = ["unknown"]

        result = await asyncio.to_thread(disable_app, name)
        if not result.ok:
            sel().log_api_access(
                caller="dashboard",
                operation="app_disable",
                outcome="failed",
                resources=name,
                error=result.error,
            )
            return web.json_response(result.to_dict(), status=400)
        _unregister_notification_channels(request, name)
        await _stop_crew_api_turns(request, name)

        # Sync config.json and stop live service for builtin apps
        origin = info.get("origin", "")
        if origin == "builtin" and name in _BUILTIN_SERVICE_APPS:
            try:
                # ``run_config_write``, not a bare ``to_thread``: the helper is a
                # read-modify-write of the SAME ``config.json`` the legacy dashboard
                # writers (agents endpoint, updates.py, security.py, messaging.py,
                # mcp.py, core.py STT) mutate while holding ONLY the loop-side
                # ``_get_config_lock``. ``update_config_locked`` inside the helper
                # takes only the sidecar advisory flock, which excludes nothing that
                # family respects -- so a settings PUT landing mid-write commits from
                # a snapshot taken before it and silently reverts this app's enabled
                # flag, or loses the user's settings. ``run_config_write`` is the one
                # entry point that holds BOTH generations, and it still hands the
                # blocking work (the flock wait, and on Windows the owner-only
                # lockdown's possible SMB round-trip) to a worker, so the loop never
                # stalls -- the property the previous ``to_thread`` was there for.
                #
                # Lock order is app_lifecycle_lock -> config lock, matching
                # ``_run_uninstall`` (routes_uninstall.py), which already nests them that way
                # for the same reason. Verified across the tree: 14 functions take
                # ``app_lifecycle_lock`` and none of them is reachable from inside a
                # config-lock block, so the reverse order does not exist.
                #
                # Call-time import for the layering reason documented at the
                # ``_get_config_lock`` import in routes.py: ``apps`` sits below
                # ``dashboard`` and must not depend on it at load time.
                from kiro_crew.dashboard.chat_utils import run_config_write

                await run_config_write(_sync_builtin_config, name, enabled=False)
            except OSError as exc:
                logger.warning("Failed to sync config.json for %s: %s", name, exc)
                warnings.append(_redact_warning(f"config sync failed: {exc}"))
            else:
                svc_warn = await _notify_builtin_service(request, name)
                if svc_warn:
                    warnings.append(_redact_warning(svc_warn))

        sel().log_api_access(
            caller="dashboard", operation="app_disable", outcome="completed", resources=name
        )
        resp = result.to_dict()
        if warnings:
            resp["warnings"] = warnings
        if _disable_bot_stop_failures:
            resp["bot_chat_stop_failed"] = _disable_bot_stop_failures
        # Under the lock, so an enable that waits on it announces after this, never
        # before: a late "off" would otherwise overwrite that "on" in every tab.
        await _end_turned_off_app_views(request, name)

    # After the lock: the teardown removed an enabled, gateway-managed app's MCP servers
    # from the agent spec, so end as an MCP page write does and a chat already open
    # drops them too (app-kit-platform §1).
    gateway_managed = info.get("resources", "gateway") == "gateway"
    if info.get("enabled") and gateway_managed and (info.get("manifest") or {}).get("mcpServers"):
        from kiro_crew.dashboard.handlers.template_server_request import _reach_sessions

        try:
            await _reach_sessions(request)
        except Exception:  # noqa: BLE001 - the disable has committed
            logger.warning("Open chats did not get %s's MCP change", name, exc_info=True)
    # Bot chat stop and after_app_change are handled inside teardown_app_runtime
    # (called with state= above) so session_consent.py and other non-handler paths
    # are covered too.  No separate calls here.
    # Off, the app asks for nothing, so a permissions-waiting note for it goes.
    await permissions_waiting_note.publish(request.app.get("state"), name)
    return web.json_response(resp)


async def _end_turned_off_app_views(request: web.Request, name: str) -> None:
    """Stop the live browser views of *name*'s slots and tell every open dashboard.

    The ``app_state`` frame lets a tab that shows the app (or its view) re-read the
    app list at once instead of on its next focus. Best effort: the disable has
    committed, and every live-view route refuses an off app's slot anyway. The caller
    holds ``app_lifecycle_lock(name)`` (see ``_announce_app_state``).
    """
    state = request.app.get("state")
    try:
        from kiro_crew.dashboard.handlers.browser_live import end_app_browser_views  # noqa: PLC0415

        await end_app_browser_views(state, name)
    except Exception:  # noqa: BLE001 - the disable has committed
        logger.warning("Live browser views of %s did not end", name, exc_info=True)
    _announce_app_state(request, name, enabled=False)


#: This gateway process, for ``app_state`` frames (see ``_announce_app_state``).
_APP_STATE_BOOT = os.urandom(16).hex()
_APP_STATE_SEQ_LOCK = threading.Lock()
_app_state_last_seq = 0


def _next_app_state_seq() -> int:
    """A strictly increasing ``seq``. ``monotonic_ns`` never goes back but can repeat:
    on Windows (about 15 ms a tick) two frames can read the same value."""
    global _app_state_last_seq
    with _APP_STATE_SEQ_LOCK:
        _app_state_last_seq = max(time.monotonic_ns(), _app_state_last_seq + 1)
        return _app_state_last_seq


def _announce_app_state(request: web.Request, name: str, *, enabled: bool) -> None:
    """Tell every open dashboard that *name* was turned on or off (``app_state``).

    An app page reads its app once, so without this a tab keeps showing an app that
    another tab turned off. Callers hold ``app_lifecycle_lock(name)``, so frames of one
    app go out in the order the changes committed. ``seq`` says that order to a tab
    that gets them out of order anyway (a reconnect): it is strictly increasing
    within one process (``_next_app_state_seq``). ``boot`` is drawn once per process,
    so a tab takes any ``seq`` from a gateway that restarted (a pid can repeat, and
    the clock can restart lower). Best effort: the change has committed.
    """
    _announce_app_state_to(request.app.get("state"), name, enabled=enabled)


def _announce_app_state_to(state: Any, name: str, *, enabled: bool) -> None:
    """:func:`_announce_app_state` for a caller that holds the gateway state."""
    broadcast = getattr(state, "broadcast_ws", None) if state is not None else None
    if broadcast is None:
        return
    frame = {"app": name, "enabled": enabled, "seq": _next_app_state_seq(), "boot": _APP_STATE_BOOT}
    try:
        broadcast("app_state", frame)
    except Exception:  # noqa: BLE001 - best effort
        logger.debug("app_state broadcast for %s failed", name, exc_info=True)


async def handle_open_app(request: web.Request) -> web.Response:
    """POST /api/apps/{name}/open — launch an app using its openCommand.

    For apps that run outside the dashboard (e.g. Electron apps),
    the manifest can declare an ``openCommand`` shell string that
    launches the app.  This endpoint executes it in the background.

    On cloud/remote environments (no display, and on Linux no desktop session
    the user's systemd manager names), returns the command for the user to run
    locally instead of executing it. On native Windows, which has no
    ``/bin/sh``, answers 409 ``app_open_unsupported_platform``. An app the host's
    policy excludes answers 403 ``app_policy_denied`` on every other host.
    """
    # local import: avoids a circular import with dashboard.handlers
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "app_open")
    if owner_denied is not None:
        return owner_denied
    name = request.match_info["name"]
    info = await _get_app_or_refuse(name)
    if not info:
        return web.json_response({"error": f"app {name!r} not found"}, status=404)

    if not info.get("enabled", False):
        error = f"app {name!r} is disabled"
        sel().log_api_access(
            caller="dashboard",
            operation="app_open",
            outcome="denied",
            resources=name,
            error=error,
        )
        return web.json_response({"error": error, "code": "app_disabled"}, status=409)

    manifest = info.get("manifest", {})
    open_cmd = manifest.get("openCommand", "")
    if not open_cmd:
        return web.json_response({"error": "app has no openCommand"}, status=400)

    # Off-loop: a granted app's admission reads its installed row (``get_app``).
    denied = await asyncio.to_thread(
        app_execution_denied,
        name,
        action="open_command",
        app_root=apps_dir() / name,
        caller="dashboard",
    )
    if denied:
        return web.json_response({"error": denied, "code": "app_execution_denied"}, status=403)

    # Native Windows has no /bin/sh to launch the command through. Refuse here,
    # before the display test below: a Windows desktop sets no DISPLAY, so it would
    # read as a remote host and be handed a POSIX command to "run locally".
    platform_refusal = _manifest_shell_platform_refusal()
    if platform_refusal:
        error = f"openCommand not run: {platform_refusal}"
        sel().log_api_access(
            caller="dashboard",
            operation="app_open",
            outcome="denied",
            resources=name,
            error=error,
        )
        return web.json_response(
            {"error": error, "code": "app_open_unsupported_platform"}, status=409
        )

    # The host's policy (the governance ``apps`` scope and the admission policy), the
    # question a restart of the app's backend asks. Enabling asked it once, and nothing
    # turns the app off when the policy changes after that. Off-loop: it reads both.
    # This check and the read of ``openCommand`` above are not one step: an update that
    # lands between them is judged by the update route's own admission check, and the
    # answer here is never looser than it was without this check. No lifecycle lock is
    # taken for it, because Open would then wait for a running update.
    # Local: the routes facade does not serve it.
    from kiro_crew.apps.backend_runtime.restart import boot_refusal
    from kiro_crew.apps.execution import UnreadDenial

    try:
        excluded = await asyncio.to_thread(boot_refusal, name)
    except Exception as exc:  # noqa: BLE001 - a policy that cannot be asked refuses
        excluded = f"it could not be asked ({type(exc).__name__})"
    if excluded:
        error = shown = f"blocked by the host's policy: {excluded}"
        if isinstance(excluded, UnreadDenial):
            # A policy file that does not read is refused in the words of an allow list
            # that leaves the app out. The log row says what happened instead, and the
            # answer gives no reason.
            error = "blocked by the host's policy: the admission policy could not be read"
            shown = "blocked by the host's policy"
        sel().log_api_access(
            caller="dashboard",
            operation="app_open",
            outcome="denied",
            resources=name,
            error=error,
        )
        return web.json_response({"error": shown, "code": "app_policy_denied"}, status=403)

    # Detect cloud/remote — no DISPLAY and not macOS desktop
    import platform

    is_local = (
        platform.system() == "Darwin"
        or os.environ.get("DISPLAY")
        or os.environ.get("WAYLAND_DISPLAY")
    )
    # The installed Linux service is a system unit, so its own environment
    # names no display server even on a desktop host. The checked session the
    # user's systemd manager names decides there instead (the same lookup the
    # file manager uses), and it holds no bus address.
    session: dict[str, str] = {}
    if not is_local:
        session = await asyncio.to_thread(platform_compat._user_manager_desktop_session)

    if not (is_local or session):
        return web.json_response(
            {
                "ok": False,
                "name": name,
                "remote": True,
                "command": open_cmd,
                "message": f"Kiro Crew is running remotely. Run this on your local machine: {open_cmd}",
            }
        )

    try:
        base_cmd = ["/bin/sh", "-c", open_cmd]
        sandboxed_cmd, _cleanup = await wrap_argv_async(
            base_cmd,
            mode="standard",
            _prepare=wrap_argv,
            extra_hidden_dirs=await asyncio.to_thread(app_backend_secret_mask_targets),
        )
        sandboxed_cmd = cgroup_scope_argv(sandboxed_cmd)  # cgroup DoS ceiling
        # The manifest's own shell string runs here, and an installed app is
        # untrusted content, so this child gets the same ALLOWLIST the install
        # and build commands from that same manifest get. An allowlist rather
        # than a denied-key scrub because the set to withhold is open-ended: the
        # gateway's own model credential is not a channel token and is not named
        # by any scrub list, so a subtract-the-known-bad environment handed it
        # straight to the app.
        #
        # The allowlist alone cannot launch a desktop app -- it carries no
        # display, authority-file or bus address -- and this endpoint only
        # reaches the spawn on a host that HAS a display, so the location hints
        # in ``_OPEN_COMMAND_DESKTOP_ENV_KEYS`` are copied on top, each only
        # when the parent defines it or, when the parent names no display,
        # when the desktop session does.
        # The allowlist is shared with the install and build commands, which run
        # git against the owner's own repositories, so it carries the SSH agent
        # socket. A launcher does not need it, and an app-authored shell holding
        # it authenticates as the operator wherever their keys reach. ``scrub_env``
        # takes it back out, together with the AWS secret/session pair, the GPG
        # home and the askpass hook.
        launch_env = scrub_env(minimal_env())
        for desktop_key in _OPEN_COMMAND_DESKTOP_ENV_KEYS:
            desktop_value = session.get(desktop_key, os.environ.get(desktop_key))
            if desktop_value is not None:
                launch_env[desktop_key] = desktop_value
        proc = await create_subprocess_limited(
            *sandboxed_cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=launch_env,
        )
        # Don't wait — launch is fire-and-forget
        sel().log_api_access(
            caller="dashboard",
            operation="app_open",
            outcome="launched",
            resources=f"{name} pid={proc.pid}",
        )
        return web.json_response({"ok": True, "name": name, "pid": proc.pid})
    except Exception as exc:
        sel().log_api_access(
            caller="dashboard",
            operation="app_open",
            outcome="failed",
            resources=name,
            error=str(exc),
        )
        return web.json_response({"error": f"failed to launch: {exc}"}, status=500)
