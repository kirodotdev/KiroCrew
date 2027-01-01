"""Installing an app from a local path, updating one in place, and registering an external app.

``handle_install_app``, ``handle_update_app`` and the :func:`apply_app_update` sequence it
shares with the automatic updater (with the cron resync an update drives), and
``handle_register_external``.

Part of the ``kiro_crew.apps.routes`` family: callers and tests reach every name here
as ``kiro_crew.apps.routes.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import json
import logging
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.apps import permissions_waiting_note
from kiro_crew.apps.backend import start_app_backend, stop_app_backend
from kiro_crew.apps.bridges import (
    register_app_crons_with_service,
    retire_app_crons_for_reload,
)
from kiro_crew.apps.manager import (
    app_lifecycle_lock,
    get_app,
    install_app,
    refresh_app_config_keys,
    register_external_app,
    update_app,
)
from kiro_crew.apps.registry import (
    git_unavailable_refusal,
    is_registry_source,
    registry_name_from_source,
)
from kiro_crew.apps.routes_lifecycle import (
    _announce_app_ui_changed,
    _app_may_run_after_install,
    _backend_platform_refusal,
    _check_min_version,
    _deregister_app_off_loop,
    _deregister_app_that_may_not_run,
    _prune_dropped_resources,
    _record_damaged_error,
    _redact_warning,
    _refuse_while_startup_hook_runs,
    _register_app_off_loop,
    _reinstall_from_registry,
    _rerun_on_enable_after_update_to,
    _restore_app_after_failed_update,
    _start_backend_after_install,
    _suspend_app_for_session_approval_reconsent,
)
from kiro_crew.apps.routes_proxy import invalidate_app_secret_cache
from kiro_crew.executors import subprocess_executor
from kiro_crew.sel import sel
from kiro_crew.user_json import loads_user_json

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger("kiro_crew.apps.routes")


async def handle_update_app(request: web.Request) -> web.Response:
    """POST /api/apps/{name}/update — update an installed app from its source path.

    ``source`` (optional) overrides the recorded source; ``registry:<name>``
    updates the app from the registry. ``trustRepository`` (optional, only with
    that source) is the consent proof from an ``app_trust_local_only`` refusal:
    the app's local-only grant is switched to that repository for the update and
    put back if the update fails before the new version is in place
    (:mod:`kiro_crew.apps.local_trust_switch`).

    A Bot chat whose app tools the update takes away or adds catches up on its next
    turn (``bot_chat_app_tools``).
    """
    from kiro_crew import bot_chat_app_tools

    name = request.match_info["name"]
    before = await permissions_waiting_note.snapshot(name)
    resp = await _update_app(request)
    await bot_chat_app_tools.after_app_change(request.app.get("state"))
    if resp.status < 400:
        await permissions_waiting_note.publish(request.app.get("state"), name, before=before)
    return resp


async def _update_app(request: web.Request) -> web.Response:
    """:func:`handle_update_app` itself."""
    from kiro_crew.dashboard.handlers._shared import (
        body_not_object_error,
        require_owner_dashboard_request,
        string_field_error,
    )

    denied = await require_owner_dashboard_request(request, "app_update")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except (LookupError, RecursionError, ValueError):
        body = {}
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object
    source = body.get("source")
    if "source" in body and (wrong_type := string_field_error("source", source)) is not None:
        return wrong_type
    in_place = body.get("inPlace", False)
    if not isinstance(in_place, bool):
        return web.json_response(
            {"error": "inPlace must be true or false", "code": "invalid_in_place"}, status=400
        )
    if body.get("trustRepository") is not None:
        # The switch moves the app's trust grant to that repository, which the Security
        # page keeps for the owner. An update that moves no grant stays a teammate's.
        denied = await require_owner_dashboard_request(
            request, "security_policy.write", host_only=True
        )
        if denied is not None:
            return denied
    state = request.app.get("state")

    async def _reach_open_chats() -> None:
        # Deferred: the dashboard handlers package imports this route family.
        from kiro_crew.dashboard.handlers.template_server_request import _reach_sessions

        await _reach_sessions(request)

    from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns_after

    try:
        status, payload = await apply_app_update(
            request.match_info["name"],
            source=source if isinstance(source, str) else None,
            cron_service=getattr(state, "crons", None) if state else None,
            state=state,
            trust_repository=body.get("trustRepository"),
            trust_caller=request.get("user", "dashboard"),
            reach_sessions=_reach_open_chats,
            permissions_consent=body.get("permissionsConsent"),
            in_place=in_place,
        )
    finally:
        # A committed update can revoke its grant by dropping its last scope, and one
        # that failed late or was cancelled can be committed too. The sweep reads each
        # grant as it stands, so an update that changed nothing stops nothing.
        await stop_ended_grant_turns_after(state, "app update", request)
    if status < 400:
        _announce_app_ui_changed(request, request.match_info["name"])
        return web.json_response(payload)
    # Every refusal carries a machine-readable ``code``; a manager error with
    # none of its own gets the generic one.
    return web.json_response(
        {**payload, "code": payload.get("code") or "app_update_failed"}, status=status
    )


async def _startup_refusal_body(name: str) -> tuple[int, dict[str, Any]] | None:
    """:func:`_refuse_while_startup_hook_runs` as a status and body, or ``None``."""
    refusal = await _refuse_while_startup_hook_runs(name, action="update")
    if refusal is None:
        return None
    return refusal.status, json.loads(refusal.text or "{}")


async def apply_app_update(
    name: str,
    *,
    source: str | None = None,
    cron_service: Any = None,
    state: Any = None,
    caller: str = "dashboard",
    refuse_permission_widening: bool = False,
    still_idle: Callable[[], Awaitable[str]] | None = None,
    trust_repository: Any = None,
    trust_caller: str = "dashboard",
    reach_sessions: Callable[[], Awaitable[None]] | None = None,
    permissions_consent: Any = None,
    in_place: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Update the installed app *name* and answer ``(http status, body)``.

    The one update sequence, shared by the Update button
    (:func:`handle_update_app`) and the automatic updater
    (``kiro_crew.apps.auto_update``), so an update nobody pressed takes the same
    steps a pressed one does: under the app lifecycle lock, the admission
    re-check, the backend stop and deregistration (for a registry app only right
    before its files are replaced), the copy that keeps ``data/``,
    re-registration including the running scheduler's crons, backend start, and
    restoring the old version when the copy fails.

    *source* overrides the recorded source (the route's request body). *state* is
    the gateway state, which the re-run ``setup.onEnable`` reports a failure
    through. With
    *refuse_permission_widening*, an update whose new version declares a
    permission the installed one does not is refused with
    ``app_update_needs_consent`` before any file moves.

    Without it, an update whose new version gains something the moment it lands is
    refused with 409 ``app_update_adds_permissions``, what is new (``added``) and its
    digest (``consent``), before the app is stopped. *permissions_consent* is the
    request's ``permissionsConsent``, that digest sent back (:mod:`kiro_crew.apps.update_ask`).

    *still_idle*, when given, is awaited under the lifecycle lock before anything
    changes, and for a registry app again as the take-down starts, after the clone
    and build; a non-empty answer (why the app is busy) puts the update off with a
    retryable 409 and changes nothing. The automatic updater passes its
    idle check here so work that started after its first look is not cut off.

    The installed record is read again under the lock: an uninstall or a source
    change that won the lock first ends the update there, so a queued update
    can never reinstall an app the owner just removed.

    *trust_repository* is the route's ``trustRepository``, the consent proof from an
    ``app_trust_local_only`` refusal: the app's local-only grant is switched to that
    repository for a registry update of this same app and put back if the update
    fails before the new version is in place (:mod:`kiro_crew.apps.local_trust_switch`). *trust_caller* is who the
    switch is audited as. The automatic updater passes neither.

    *reach_sessions*, when given, runs once a completed update registered MCP
    servers or took an enabled app's away, as an MCP page write ends, so a chat
    already open sees the change (app-kit-platform §1). The Update route passes
    it. The automatic updater does not: where the live sessions cannot apply the
    change in place that reach resets every open chat, which an update nobody
    pressed must not do.

    *in_place* updates the record of an app whose folder is a git checkout from the
    files already in it, with no *source* (``update_in_place``); the backend restarts
    as on a folder update.
    """
    # Local: it would otherwise become a name the routes facade serves.
    from kiro_crew.apps.manager import InstalledRecordShapeError

    try:
        info = await asyncio.to_thread(get_app, name)
    except InstalledRecordShapeError as exc:
        return 409, _record_damaged_error(name, exc)
    if not info:
        return 404, {"error": f"app {name!r} not installed", "code": "app_not_installed"}

    # Apps with lifecycle != "gateway" handle their own updates
    lifecycle = info.get("lifecycle", "gateway")
    if lifecycle != "gateway":
        return 400, {
            "error": f"app {name!r} has lifecycle={lifecycle!r} — cannot be updated via this endpoint",
            "code": "app_lifecycle_self_managed",
        }

    # Local: these two would otherwise become names the routes facade serves.
    from kiro_crew.apps import update_ask
    from kiro_crew.apps.update_consent import refusing_permission_widening

    if in_place and source is not None:
        return 400, {
            "error": "an in-place update reads the app's own folder and takes no source",
            "code": "invalid_in_place",
        }
    recorded = info.get("source", "")
    recorded = recorded if isinstance(recorded, str) else ""
    source = source or recorded

    # Consent to the repository a registry update installs. Valid only with a
    # registry source for this same app: the grant it records names this app and
    # the row this update installs.
    if trust_repository is not None and (
        not isinstance(trust_repository, str)
        or not trust_repository
        or not is_registry_source(source)
        or registry_name_from_source(source) != name
    ):
        return 400, {
            "error": (
                "trustRepository must be a repository string and is accepted only "
                "with source registry:<this app>"
            ),
            "code": "invalid_repository_consent",
        }

    # A marketplace app is never updated from a folder, whether the request names
    # its recorded source (``market:<ref>@<n>``, what the Update button and
    # ``kirocrew app update`` send) or a ``--source`` folder: refuse before anything
    # is stopped or deregistered. ``update_app`` refuses the same way.
    from kiro_crew.apps.market_source import MARKET_OVERWRITE_HINT, is_market_source

    if is_market_source(source) or is_market_source(recorded):
        error = f"{name!r} cannot be updated from a folder. {MARKET_OVERWRITE_HINT}"
        sel().log_api_access(
            caller=caller, operation="provenance", outcome="rejected", resources=name, error=error
        )
        return 400, {"ok": False, "name": name, "error": error, "code": "app_update_market_source"}

    scope = (
        refusing_permission_widening()
        if refuse_permission_widening
        else update_ask.asking(permissions_consent)
    )
    with scope:
        if in_place:
            status, body = await _update_from_path(
                name, "", cron_service, caller, still_idle, state=state, in_place=True
            )
        elif is_registry_source(source):
            status, body = await _update_from_registry(
                name,
                source,
                cron_service,
                caller,
                still_idle,
                state=state,
                recorded_source=recorded,
                trust_repository=trust_repository,
                trust_caller=trust_caller,
            )
        elif not source:
            return 400, {
                "error": "source path required (not found in installed metadata)",
                "code": "app_source_missing",
            }
        else:
            status, body = await _update_from_path(
                name, source, cron_service, caller, still_idle, state=state
            )

    # The take-down removed an enabled app's MCP servers from the agent spec and the
    # registration wrote the new version's. In place, ``info`` already reads the pulled
    # manifest, so the take-down's own count says what was removed.
    removed = body.pop("_mcp_removed", 0)
    registration = body.get("registration")
    registered = registration.get("mcp_servers") if isinstance(registration, dict) else None
    manifest = info.get("manifest")
    held = info.get("enabled") and isinstance(manifest, dict) and manifest.get("mcpServers")
    if status == 200 and reach_sessions is not None and (registered or held or removed):
        try:
            await reach_sessions()
        except Exception:  # noqa: BLE001 - the update has committed
            logger.warning("Open chats did not get %s's MCP change", name, exc_info=True)
    return status, body


async def _locked_preflight(
    name: str, still_idle: Callable[[], Awaitable[str]] | None, *, in_place: bool = False
) -> tuple[int, dict[str, Any]] | None:
    """The checks an update makes once it holds the lifecycle lock, before it stops anything.

    The app must still be installed, its folder must not be a git checkout (unless
    the update is *in_place*, which needs one), no retained startup hook may be
    running, and *still_idle* (when given) must answer ``""``.
    """
    if await asyncio.to_thread(get_app, name) is None:
        return 404, {"error": f"app {name!r} not installed", "code": "app_not_installed"}
    # Local: these two would otherwise become names the routes facade serves.
    from kiro_crew.apps.manager import app_dir, git_checkout_obstruction

    checkout = await asyncio.to_thread(git_checkout_obstruction, app_dir(name))
    if in_place and not checkout:
        from kiro_crew.apps.update_in_place import NOT_A_CHECKOUT_CODE, not_a_checkout

        error = not_a_checkout(app_dir(name))
        return 400, {"ok": False, "name": name, "error": error, "code": NOT_A_CHECKOUT_CODE}
    if checkout and not in_place:
        return 409, {
            "ok": False,
            "name": name,
            "error": checkout,
            "code": "app_update_git_checkout",
        }
    startup_refusal = await _startup_refusal_body(name)
    if startup_refusal is not None:
        return startup_refusal
    if still_idle is not None:
        busy = await still_idle()
        if busy:
            return 409, {
                "error": f"cannot update {name!r} now: {busy}",
                "code": "app_busy",
                "retryable": True,
                "app": name,
            }
    return None


async def _update_from_registry(
    name: str,
    source: str,
    cron_service: Any,
    caller: str,
    still_idle: Callable[[], Awaitable[str]] | None = None,
    *,
    state: Any = None,
    recorded_source: str | None = None,
    trust_repository: str | None = None,
    trust_caller: str = "dashboard",
) -> tuple[int, dict[str, Any]]:
    """Re-clone a registry-installed app and swap it in.

    *recorded_source* is the installed record's source as read before the lock,
    which the locked re-read is compared with. It differs from *source* when the
    request names a source override; ``None`` means *source* is the recorded one.

    ``_reinstall_from_registry`` takes the app down only right before the new
    files are copied in, so a refusal or a failed clone, build or ``onInstall``
    leaves it running, and it restores the app when the copy fails. The consent
    scope of :func:`apply_app_update` refuses at admission, before the take-down;
    ``update_app`` checks again after it, and the restore undoes the take-down.
    *still_idle* runs at the preflight and again as the take-down starts, since
    the clone and build in between can take minutes.
    """
    # Local: it would otherwise become a name the routes facade serves.
    from kiro_crew.apps import update_ask

    registry_name = registry_name_from_source(source)
    async with app_lifecycle_lock(name):
        # Preflight so a retryable refusal leaves app state untouched
        # (app-kit-platform: refusal "without mutating app state").
        # ``install_from_registry`` re-checks at its own replacement boundary.
        refusal = await _locked_preflight(name, still_idle)
        if refusal is not None:
            return refusal
        # Re-read under the lock: an earlier holder may have moved the app to a
        # different source, and this update must not act on the stale one.
        current = await asyncio.to_thread(get_app, name)
        expected = source if recorded_source is None else recorded_source
        now_source = current.get("source", "") if current else ""
        # Coerced as ``recorded_source`` was, so a non-string field compares equal.
        now_source = now_source if isinstance(now_source, str) else ""
        if not current or now_source != expected:
            return 409, {
                "error": f"app {name!r} changed while this update waited; nothing was updated",
                "code": "app_changed",
                "retryable": True,
            }
        # A host without git keeps the app running and reads the missing tool.
        git_refusal = await asyncio.to_thread(git_unavailable_refusal, name)
        if git_refusal is not None:
            return 400, {
                "ok": False,
                "name": name,
                "code": git_refusal["code"],
                "error": git_refusal["error"],
                "downloadUrl": git_refusal["downloadUrl"],
            }

        # The local-to-repository trust switch is checked and written BEFORE the
        # install, so a refused consent leaves the app untouched, and the grant is
        # in place before ``install_from_registry`` fetches or runs any repository
        # code.
        switched_to = None
        if trust_repository is not None:
            # Deferred: the switch reaches the trust writer in the dashboard
            # handlers package, which imports this route family.
            from kiro_crew.apps import local_trust_switch

            switched = await local_trust_switch.switch_cancel_safe(
                name, trust_repository, caller=trust_caller
            )
            if isinstance(switched, local_trust_switch.SwitchRefusal):
                return switched.status, {
                    "ok": False,
                    "name": name,
                    "error": switched.error,
                    "code": switched.code,
                }
            switched_to = switched
        revert_task: asyncio.Future[None] | None = None

        async def _revert_switch() -> None:
            # One revert per request, shielded so a cancellation cannot stop it
            # halfway. A later call awaits the same revert, so the lifecycle
            # lock is not released while it is still writing.
            nonlocal revert_task
            if switched_to is None:
                return
            if revert_task is None:
                from kiro_crew.apps import local_trust_switch

                revert_task = asyncio.ensure_future(
                    local_trust_switch.revert_switch(name, switched_to, caller=trust_caller)
                )
            await asyncio.shield(revert_task)

        failed_before_take_down = False

        async def _after_failure(taken_down: bool) -> None:
            nonlocal failed_before_take_down
            failed_before_take_down = not taken_down
            await _revert_switch()

        # The whole install is one rollback scope: a failed result, a step that
        # raises, or a cancelled request must not leave the repository grant over
        # the local code that is still there. A failed install reverts through
        # ``after_failure`` BEFORE the restore starts the old local code again,
        # so it starts under the grant that covered it.
        try:
            reg_install = await _reinstall_from_registry(
                name, registry_name, after_failure=_after_failure, still_idle=still_idle
            )
        except BaseException:
            await _revert_switch()
            raise
        if not reg_install.get("ok") and not reg_install.get("version_landed"):
            await _revert_switch()
            if (
                switched_to is not None
                and failed_before_take_down
                and await _app_may_run_after_install(name)
            ):
                # The old app kept running through the clone and build under the
                # repository grant, which does not cover its local code, so the
                # health watch can have stopped it. Start it again under the
                # restored grant. This does nothing while it still runs.
                restart_refused = await _start_backend_after_install(name)
                if restart_refused and not reg_install.get("backend_refused"):
                    reg_install["backend_refused"] = restart_refused
        if reg_install.get("code") in ("app_busy", update_ask.ASK_CODE):
            # Put off at the take-down, or waiting for a yes: nothing was replaced.
            return 409, reg_install
        if not reg_install.get("ok"):
            sel().log_api_access(
                caller=caller,
                operation="app_update",
                outcome="failed",
                resources=name,
                error=reg_install.get("error", ""),
            )
            return 400, reg_install
        # Live read, not a pre-update snapshot: ``update_app`` drops ``enabled``
        # when the new version adds ``permissions.sessionApproval``, and a
        # backend started here would run an app the UI shows as disabled.
        if not await _app_may_run_after_install(name):
            # The take-down kept the agent specs for the re-registration; an app
            # that may not run gets none (as on the registry install routes).
            await _suspend_app_for_session_approval_reconsent(name)
        else:
            reg_result = await _register_app_off_loop(name)
            # Same promotion as the local-source branch: the re-install
            # rewrote app-crons.json, and only this call carries a changed
            # cron field into the RUNNING scheduler before the next start.
            if refused := await _resync_app_crons_after_update(cron_service, name, caller):
                reg_install.setdefault("warnings", []).extend(refused)
            backend = await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(), start_app_backend, name
            )
            reg_install["registration"] = reg_result.to_dict()
            backend_refused = await _backend_platform_refusal(name, backend)
            if backend_refused:
                reg_install["backend_refused"] = backend_refused
            reg_install.update(await _rerun_on_enable_after_update_to(state, name))
            for line in reg_result.left_out:
                reg_install.setdefault("warnings", []).append(_redact_warning(line))
    sel().log_api_access(caller=caller, operation="app_update", outcome="completed", resources=name)
    return 200, reg_install


async def _update_from_path(
    name: str,
    source: str,
    cron_service: Any,
    caller: str,
    still_idle: Callable[[], Awaitable[str]] | None = None,
    *,
    state: Any = None,
    in_place: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Copy a local source directory over the installed app, or *in_place* update its record."""
    # Per-app lifecycle lock: the stop → deregister → copy → re-register
    # sequence must not interleave with another update/install/uninstall of
    # the same app — install and uninstall work in the app folder beside the
    # user's kept ``data/``, so an interleaving can destroy it.
    import contextvars
    from contextlib import AsyncExitStack

    from kiro_crew.apps.checkout_activation import checkout_context

    async with app_lifecycle_lock(name), AsyncExitStack() as activation:
        refusal = await _locked_preflight(name, still_idle, in_place=in_place)
        if refusal is not None:
            return refusal
        from kiro_crew.apps import update_ask

        if in_place:
            from kiro_crew.apps.manager import app_dir

            source = str(app_dir(name))
        else:
            asks = await asyncio.to_thread(update_ask.folder_question, name, source)
            if asks is not None:
                return 409, update_ask.refusal(name, asks)

        mcp_removed = 0

        async def stop_and_deregister() -> None:
            nonlocal mcp_removed
            await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(), stop_app_backend, name
            )
            taken = await _deregister_app_off_loop(name, keep_agents=True)
            count = getattr(taken, "mcp_removed", 0)
            mcp_removed = count if isinstance(count, int) else 0

        if not in_place:
            await stop_and_deregister()

        # Off-loop: blocking filesystem copy (see handle_install_app).
        # expected_name makes update_app itself reject a source whose
        # manifest names a different app than the one this lock guards.
        # ``copy_context`` carries the permission-widening scope into the
        # executor thread, which ``run_in_executor`` alone would not.
        ctx = contextvars.copy_context()
        mode: dict[str, Any] = {"in_place": True} if in_place else {}
        up_result = await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), lambda: ctx.run(update_app, source, expected_name=name, **mode)
        )
        if in_place and up_result.checked_manifest is not None:
            from kiro_crew.apps.checkout_activation import activating_checkout
            from kiro_crew.apps.manager import APP_MANIFEST_FILENAME

            activation.enter_context(
                activating_checkout(
                    Path(source) / APP_MANIFEST_FILENAME, up_result.checked_manifest
                )
            )
            await stop_and_deregister()
        if not up_result.ok:
            if up_result.record_written:
                await _prune_dropped_resources(name)
            restore_refused = None
            if not in_place or up_result.checked_manifest is not None:
                restore_refused = await _restore_app_after_failed_update(name)
            sel().log_api_access(
                caller=caller,
                operation="app_update",
                outcome="failed",
                resources=name,
                error=up_result.error,
            )
            failed_body = up_result.to_dict()
            if restore_refused:
                failed_body["backend_refused"] = restore_refused
            return 409 if up_result.error_code == update_ask.ASK_CODE else 400, failed_body

        # Re-register with the new manifest only if the app is STILL enabled.
        # ``update_app`` drops ``enabled`` when the new version adds
        # ``permissions.sessionApproval``, so the pre-update ``info`` snapshot
        # would start a backend the user has not re-consented to.
        up_reg = None
        backend_refused = None
        cron_refused: list[str] = []
        on_enable: dict[str, Any] = {}
        still_enabled = await _app_may_run_after_install(name)
        if not still_enabled:
            # An app that may not run keeps none of the agent configs kept above.
            await _deregister_app_that_may_not_run(name)
        else:
            await _prune_dropped_resources(name)
            up_reg = await _register_app_off_loop(name)
            # Promote the rewritten app-crons.json into the RUNNING scheduler
            # now. register_app_crons_with_service re-applies a changed entry to
            # the job it already registered, but its other callers are enable,
            # gateway start and the CLI -- so without this call an updated
            # cron field kept its old value until the next gateway start, with
            # nothing saying so. Async: it awaits the CronSDK mutators, which
            # offload each store-lock spin, so the loop is never parked. A
            # failure is logged and audited, never a failed update: the files
            # and registry are already current, and the next registration
            # pass applies the same definitions.
            cron_refused = await _resync_app_crons_after_update(cron_service, name, caller)
            backend = await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(), checkout_context().run, start_app_backend, name
            )
            backend_refused = await _backend_platform_refusal(name, backend)
            on_enable = await _rerun_on_enable_after_update_to(state, name)

    sel().log_api_access(caller=caller, operation="app_update", outcome="completed", resources=name)
    resp: dict[str, Any] = up_result.to_dict()
    if up_reg:
        resp["registration"] = up_reg.to_dict()
    if backend_refused:
        resp["backend_refused"] = backend_refused
    if warned := [_redact_warning(line) for line in up_result.warnings] + cron_refused:
        resp["warnings"] = warned
    resp.update(on_enable)
    if up_reg:
        for line in up_reg.left_out:
            resp.setdefault("warnings", []).append(_redact_warning(line))
    if in_place and mcp_removed:
        resp["_mcp_removed"] = mcp_removed
    return 200, resp


async def _resync_app_crons_after_update(cron_service: Any, name: str, caller: str) -> list[str]:
    """Bring the running scheduler's jobs for *name* in line with its updated manifest.

    Every path that replaces an installed, still-enabled app's files calls it
    after re-registering: both update branches of :func:`apply_app_update`, and
    a registry install or install-stream over an app already installed
    (``routes_registry``). A fresh install does not: it leaves the app disabled,
    and enabling it registers the crons. Split out so the no-service case (a
    test app with no ``state.crons``, a gateway booting without a scheduler) and
    the audit shape stay readable at each caller. Mirrors
    ``hooks_integration.on_app_enable``: the same bridge call, the same
    ``app_crons_register`` SEL rows.

    Before registering it removes the jobs the new manifest does not declare
    (``retire_app_crons_for_reload`` with ``dropped_only``); a still-declared job
    keeps its id, history and pause state. A removal that fails is logged and
    answered as one warning line, and registration still runs.

    Returns one redacted line per cron entry the pass refused, which an update
    answers as ``warnings`` so Sync and ``kirocrew app update`` show them.
    """
    if cron_service is None:
        return []
    refused: list[str] = []
    try:
        # Registration walks only the new manifest's entries, so a job the new
        # version dropped would stay registered and keep firing.
        await retire_app_crons_for_reload(name, cron_service, dropped_only=True)
    except Exception as exc:
        logger.warning("Could not remove the crons %s's new version dropped: %s", name, exc)
        refused.append(f"the cron jobs this version dropped were not removed: {exc}")
    try:
        registered = await register_app_crons_with_service(name, cron_service, refused)
        sel().log_api_access(
            caller=caller,
            operation="app_crons_register",
            outcome="completed",
            resources=f"app={name} crons={registered}",
        )
    except Exception as exc:
        logger.warning("Cron registration after updating %s failed: %s", name, exc)
        sel().log_api_access(
            caller=caller,
            operation="app_crons_register",
            outcome="failed",
            resources=name,
            error=str(exc),
        )
    return [_redact_warning(line) for line in refused]


async def handle_register_external(request: web.Request) -> web.Response:
    """POST /api/apps/register — register a self-managed app.

    Self-managed apps handle their own agent/skill/MCP registration.
    Kiro Crew only tracks metadata so the dashboard can display them.
    Idempotent — calling again with a newer version updates the entry.

    Body: { name, version, displayName, source?, manifest? }
    """
    # local import: avoids a circular import with dashboard.handlers
    from kiro_crew.dashboard.handlers._shared import (
        body_not_object_error,
        require_owner_dashboard_request,
        string_field_error,
    )

    denied = await require_owner_dashboard_request(request, "app_register_external")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except (LookupError, RecursionError, ValueError):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object

    name = body.get("name", "")
    version = body.get("version", "")
    display_name = body.get("displayName", "")
    if (wrong_type := string_field_error("name", name)) is not None:
        return wrong_type
    if not name or not version or not display_name:
        return web.json_response(
            {"error": "name, version, and displayName are required"},
            status=400,
        )

    # Registry provenance is server-owned. A self-registering process may
    # refresh its display metadata, but it cannot mint the marker that makes a
    # later update resolve by registry name or claim a registry origin. Existing
    # registry installs are already identified by their durable sourceUrl, which
    # register_external_app preserves independently of these request fields.
    source = body.get("source", "")
    source = source if isinstance(source, str) else ""
    if source == "builtin" or is_registry_source(source):
        source = ""

    # Share the install/update/uninstall lock across the complete metadata
    # transaction. Without it, this read-modify-write could restore a stale
    # sourceUrl/provenance snapshot over a concurrent registry transition.
    # The manager call performs blocking filesystem and secret-store I/O, so it
    # belongs in the subprocess executor while the loop owns the lock.
    ui_copy_error = ""
    async with app_lifecycle_lock(name):
        # Read before the registration writes the app: only a re-registration is an update.
        before = await permissions_waiting_note.snapshot(name)
        # Imported here so the routes facade gains none of these names.
        from kiro_crew.apps.manager import apps_dir
        from kiro_crew.apps.registry import _probe_settled
        from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns_after

        try:
            # A cancel is held until the worker ends: a thread cannot be stopped, and only
            # then is it known what the grant came to.
            result, cancelled = await _probe_settled(
                lambda _apps_dir: register_external_app(
                    name=name,
                    version=version,
                    display_name=display_name,
                    source=source,
                    manifest_data=body.get("manifest"),
                    origin="external",
                    resources=body.get("resources", "app"),
                    lifecycle=body.get("lifecycle", "app"),
                ),
                # Not the app's own folder: the registration refuses an unsafe name itself.
                apps_dir(),
                executor=subprocess_executor(),
            )
        finally:
            # Each grant is read again, so a registration that changed nothing stops nothing.
            await stop_ended_grant_turns_after(
                request.app.get("state"), "external registration", request
            )
        if result.ok or result.record_written:
            # The manifest just written can declare config_keys; republish the
            # snapshot config validation reads, as install and update do. A
            # directory scan, so it runs in the same executor.
            await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(), refresh_app_config_keys
            )
            # The scripts the dashboard runs for this app are the ones in its folder
            # now, at the owner's registration (``protected_app_ui``). Imported here
            # so the routes facade, which serves this module's names, gains none.
            from kiro_crew.apps import protected_app_ui

            try:
                await asyncio.get_running_loop().run_in_executor(
                    subprocess_executor(),
                    partial(protected_app_ui.record_folder, apps_dir(), name),
                )
            except (OSError, ValueError) as exc:
                # The registration itself is committed, so it still answers as one;
                # only the scripts are not served until the copy succeeds.
                logger.warning("could not copy app %s's UI scripts", name, exc_info=True)
                ui_copy_error = (
                    f"registered {name}, but could not keep a copy of its UI scripts "
                    f"({exc}); its UI does not load until it is registered again"
                )
            else:
                # Its scripts were just replaced: an open dashboard reloads them.
                _announce_app_ui_changed(request, name)
        if cancelled:
            # Only now: what follows a landed registration does not wait for the next one.
            raise asyncio.CancelledError()
    if not result.ok:
        sel().log_api_access(
            caller="dashboard",
            operation="app_register_external",
            outcome="failed",
            resources=name,
            error=result.error,
        )
        return web.json_response(result.to_dict(), status=400)
    sel().log_api_access(
        caller="dashboard", operation="app_register_external", outcome="completed", resources=name
    )
    if before is not None:
        # A re-registration holds back what its manifest adds, as an update does.
        await permissions_waiting_note.publish(request.app.get("state"), name, before=before)
    resp = result.to_dict()
    # Include the generated app secret so the caller can use it for auth
    if result.secret:
        resp["secret"] = result.secret
    if ui_copy_error:
        resp["code"] = "app_ui_copy_failed"
        resp["warning"] = ui_copy_error
    return web.json_response(resp, status=201)


async def handle_install_app(request: web.Request) -> web.Response:
    """POST /api/apps/install — install an app from a local path."""
    from kiro_crew.dashboard.handlers._shared import (
        body_not_object_error,
        require_owner_dashboard_request,
        string_field_error,
    )

    denied = await require_owner_dashboard_request(request, "app_install")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except (LookupError, RecursionError, ValueError):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object

    source = body.get("source", "")
    if (wrong_type := string_field_error("source", source)) is not None:
        return wrong_type
    if not source:
        return web.json_response({"error": "source path required"}, status=400)

    # Check minKiroCrewVersion before installing
    try:
        source_path = await asyncio.to_thread(Path(source).expanduser().resolve)
        source_is_dir = await asyncio.to_thread(source_path.is_dir)
    except (OSError, RuntimeError, ValueError):  # NUL byte, unknown ~user, symlink loop, stat error
        source_path, source_is_dir = Path(source), False
    if not source_is_dir:
        detail = f"source is not a directory: {source_path}"
        sel().log_api_access(
            caller="dashboard",
            operation="app_install",
            outcome="failed",
            resources=str(source_path),
            error=detail,
        )
        return web.json_response(
            {
                "ok": False,
                "name": "",
                "error": detail,
                "code": "source_not_directory",
            },
            status=400,
        )

    manifest_path = source_path / "app.json"
    lock_name: str | None = None
    if await asyncio.to_thread(manifest_path.is_file):
        try:
            manifest_data = loads_user_json(
                await asyncio.to_thread(manifest_path.read_text, encoding="utf-8")
            )
            if not isinstance(manifest_data, dict):
                # Valid JSON that is not an object is a settled invalid manifest,
                # not a manifest caught mid-write, so it gets install_app's own
                # invalid-manifest answer instead of the retryable 409 below.
                detail = (
                    "invalid app.json: app.json must be a JSON object, "
                    f"got {type(manifest_data).__name__}"
                )
                sel().log_api_access(
                    caller="dashboard",
                    operation="app_install",
                    outcome="failed",
                    resources=str(source_path),
                    error=detail,
                )
                return web.json_response(
                    {"ok": False, "name": "", "error": detail, "code": "manifest_not_object"},
                    status=400,
                )
            ver_err = _check_min_version(manifest_data)
            if ver_err:
                # Call-time import: the ``routes`` facade mirrors this module's names.
                from kiro_crew.apps.version import MIN_VERSION_REFUSAL_CODE

                return web.json_response(
                    {"error": ver_err, "code": MIN_VERSION_REFUSAL_CODE}, status=400
                )
            raw_name = manifest_data.get("name")
            if isinstance(raw_name, str) and raw_name:
                lock_name = raw_name
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            pass

    # A path is not an app identity: install_app may observe a manifest created
    # or replaced after this preflight and target a different lifecycle lock.
    if lock_name is None:
        detail = "app manifest identity is unavailable or unreadable"
        sel().log_api_access(
            caller="dashboard",
            operation="app_install",
            outcome="denied",
            resources=str(source_path),
            error=detail,
        )
        return web.json_response(
            {
                "error": (
                    "cannot install while app.json has no readable app identity; "
                    "retry after the source manifest is stable"
                ),
                "code": "app_identity_unavailable",
                "retryable": True,
            },
            status=409,
        )

    # Per-app lifecycle lock (shared with registry installs), held across
    # the whole install transaction — copy, registration, and backend start —
    # so a concurrent uninstall cannot deregister between our copy and our
    # register, leaving a running backend for a removed app.
    async with app_lifecycle_lock(lock_name):
        startup_refusal = await _refuse_while_startup_hook_runs(lock_name, action="install")
        if startup_refusal is not None:
            return startup_refusal

        # Off-loop: the copy in install_app is blocking filesystem I/O that can
        # take minutes on large source trees — running it on the loop would trip
        # the loop-stall watchdog and kill the gateway.
        result = await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(),
            partial(install_app, source, expected_name=lock_name),
        )
        if result.ok or result.record_written:
            invalidate_app_secret_cache(result.name)
        if not result.ok:
            sel().log_api_access(
                caller="dashboard",
                operation="app_install",
                outcome="failed",
                resources=source,
                error=result.error,
            )
            return web.json_response(result.to_dict(), status=400)

        # Same gate as the registry paths: the live record decides. ``install_app``
        # writes it disabled, so the app's resources are not registered and its
        # backend does not start until the user enables it (from the disclosure
        # surface when the manifest declares ``permissions.sessionApproval``).
        if await _app_may_run_after_install(result.name):
            # Auto-register resources
            reg = await _register_app_off_loop(result.name)
            # Spawn the backend now so the app is reachable without a gateway
            # reboot (see _start_backend_after_install). No-op for backend-less apps.
            backend_refused = await _start_backend_after_install(result.name)
        else:
            reg = await _suspend_app_for_session_approval_reconsent(result.name)
            backend_refused = None
    sel().log_api_access(
        caller="dashboard", operation="app_install", outcome="completed", resources=result.name
    )
    install_body: dict[str, Any] = {**result.to_dict(), "registration": reg.to_dict()}
    if backend_refused:
        install_body["backend_refused"] = backend_refused
    _announce_app_ui_changed(request, result.name)
    # As every other lifecycle route: a Bot chat whose app tools this moves catches up.
    from kiro_crew import bot_chat_app_tools

    await bot_chat_app_tools.after_app_change(request.app.get("state"))
    return web.json_response(install_body, status=201)
