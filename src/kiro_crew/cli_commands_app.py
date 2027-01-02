"""``kirocrew app``: install, import, list, enable, update, disable, uninstall and inspect apps.

``_handle_app`` dispatches every verb, ``dev``, ``info``, ``init`` and ``mcp`` (serve an
app's MCP server, ``_run_app_mcp_server``) included. An ``install`` source that is a git
URL is cloned first, with the operator's own git credentials (``_resolve_install_source``,
``apps.git_install``), and the checkout's app folder is installed like any directory. A lifecycle change goes through a
running gateway when one answers (``_apply_through_gateway``); otherwise it is applied
to the files alone (``update`` has no file-only form and refuses), ``enable`` and
``disable`` say so (``_print_file_only_app_result``),
and the backend, cron and hook follow-ups are applied or warned about here. ``config``
reads or sets an app's config through the gateway only (``_handle_app_config``).

An owner of the mirror facade ``kiro_crew.cli_commands``: callers and tests reach every
name here as ``kiro_crew.cli_commands.<name>``, and a patch through the facade reaches
this module. This module never imports the facade.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import shutil
import sys
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from kiro_crew import app_lifecycle_client
from kiro_crew.apps.backend import recorded_backend_port
from kiro_crew.apps.bridges import (
    SessionPointerCleanup,
    deregister_app,
    deregister_app_crons_from_service,
    discard_app_session_pointers,
    register_app,
    register_app_crons_with_service,
)
from kiro_crew.apps.manager import (
    disable_app,
    enable_app,
    get_app,
    get_app_manifest,
    install_app,
    list_apps,
    trust_grant_removal_blocked,
    uninstall_app,
)
from kiro_crew.apps.plugin_import import (
    PluginImportError,
    convert_plugin_package,
    find_plugin_manifest,
    normalize_app_name,
    read_manifest_name,
)
from kiro_crew.apps.scaffold import scaffold_app
from kiro_crew.config import config_dir
from kiro_crew.cron import CronService
from kiro_crew.sel import sel
from kiro_crew.terminal_safe import safe_terminal_line

if TYPE_CHECKING:
    from kiro_crew.apps.git_install import FetchedApp
    from kiro_crew.apps.manifest import AppManifest


# What a refused lifecycle verb tells the operator to use instead: the control on
# the dashboard that does the same thing, named for that verb.
_DASHBOARD_REMEDY_BY_ACTION = {
    "enable": "Toggle the app in the dashboard instead.",
    "disable": "Toggle the app in the dashboard instead.",
    "update": "Press Update (or Sync) on the app's page in the dashboard instead.",
    "uninstall": "Press Uninstall on the app's page in the dashboard instead.",
}


def _run_app_action_through_gateway(
    action: str, app_name: str, *, payload: dict[str, object] | None = None
) -> bool:
    """Return true when a live gateway handled an app lifecycle request."""
    return _apply_through_gateway(
        action,
        app_name,
        lambda: app_lifecycle_client.toggle_app(app_name, action, payload=payload),
        hint=_DASHBOARD_REMEDY_BY_ACTION[action],
    )


def _resolve_install_source(args: argparse.Namespace) -> tuple[str, FetchedApp | None]:
    """The directory ``app install`` installs from, cloning a git URL source first.

    The clone runs here, in the operator's shell, so it uses their git credentials;
    what it yields is a plain folder for the unchanged local-directory install.
    """
    # Call-time import: a module-level import would make this module serve these
    # names through the ``cli_commands`` facade it does not own.
    from kiro_crew.apps.git_install import (
        GitInstallError,
        fetch_app_from_git,
        is_git_install_source,
        validate_git_url,
    )

    source = args.source
    ref = getattr(args, "ref", None)
    subdirectory = getattr(args, "subdirectory", None)
    if not is_git_install_source(source):
        if ref is not None or subdirectory is not None:
            print(
                "❌ --ref and --subdirectory apply only when the source is a git URL",
                file=sys.stderr,
            )
            sys.exit(1)
        return source, None
    try:
        validate_git_url(source)
        print(f"Cloning {source} with your git credentials...", flush=True)
        fetched = fetch_app_from_git(source, ref=ref, subdirectory=subdirectory)
    except GitInstallError as exc:
        # The reason can quote the repository's own folder names, so it is printed
        # with no live terminal controls.
        print(f"❌ {safe_terminal_line(str(exc))}", file=sys.stderr)
        sys.exit(1)
    at_commit = f" at {fetched.commit[:12]}" if fetched.commit else ""
    print(f"   Fetched {fetched.name}{at_commit} into {fetched.checkout}")
    return str(fetched.app_dir), fetched


def _print_git_update_hint(fetched: FetchedApp | None) -> None:
    """Say how an app installed from a git URL is updated later."""
    if fetched is None:
        return
    # Call-time import, as in ``_resolve_install_source``: the ``cli_commands``
    # facade serves this module's names and does not own this one.
    import socket

    from kiro_crew.shell_quoting import shell_quoted

    # Quoted, so a data home with a space in its path still pastes as one argument.
    checkout = shell_quoted(str(fetched.checkout))
    # The same test as the `app update` refusal, so the hint never names a
    # command that refuses on this platform.
    if hasattr(socket, "AF_UNIX"):
        then = f"then kirocrew app update {fetched.name}"
    else:
        then = "then press Update (or Sync) on the app's page in the dashboard"
    if fetched.branch:
        print(f"   To update it later: git -C {checkout} pull, {then}")
        return
    # A tag clone fetches only that tag, so a pull would never move it.
    print(
        f"   It is pinned to a tag. To move it to another one: "
        f"git -C {checkout} fetch --depth 1 origin tag <tag>, "
        f"git -C {checkout} checkout <tag>, {then}"
    )


def _install_app_through_gateway(source: str) -> bool:
    """Return true when a live gateway installed the app directory *source*."""
    return _apply_through_gateway(
        "install",
        source,
        lambda: app_lifecycle_client.install_app(source),
        # The dashboard's install calls the same route, so pointing there would not
        # help; the gateway opens the directory and its app.json as its own user.
        hint="Nothing was installed; the gateway reads the app directory as its own user.",
    )


def _source_manifest(source: str) -> AppManifest | None:
    """The manifest of the app directory *source*, or None when it cannot be read."""
    from kiro_crew.apps.manifest import AppManifest  # noqa: PLC0415

    try:
        return AppManifest.from_json_file(Path(source) / "app.json")
    except Exception:  # noqa: BLE001 - only a note reads it; the install stands
        return None


def _print_not_given(manifest: AppManifest | None) -> None:
    """Say which scopes the install left not given: no box to tick is shown here."""
    from kiro_crew.apps.permissions import not_given_lines  # noqa: PLC0415

    for line in not_given_lines(manifest) if manifest is not None else []:
        print(line)


def _apply_through_gateway(
    action: str,
    subject: str,
    send: Callable[[], dict[str, object] | None],
    *,
    hint: str,
) -> bool:
    """Run one gateway lifecycle request and render its outcome for the CLI."""
    try:
        result = send()
    except app_lifecycle_client.AppGatewayTimeout as exc:
        # The outcome is unknown, not negative: the gateway may still be applying
        # the action, so this is neither a refusal nor an invitation to retry.
        print(f"⏳ {exc}", file=sys.stderr)
        sys.exit(1)
    except app_lifecycle_client.AppGatewayError as exc:
        if action == "enable" and exc.code == _SESSION_APPROVAL_CONSENT_REQUIRED:
            _refuse_session_approval_from_cli(subject)
        if exc.code == "bot_chat_stop_incomplete":
            # The action landed (or the app was already gone); only the Bot chats
            # running its tools did not stop. Say which, and how to stop them.
            lines = app_lifecycle_client.bot_chat_stop_lines(action, subject, exc.bots)
            for line in lines or [f"⚠  {str(exc).rstrip('.')}."]:
                print(line, file=sys.stderr)
            sys.exit(1)
        # A refusal that already ends its sentence would otherwise print "..".
        print(f"❌ gateway refused: {str(exc).rstrip('.')}. {hint}", file=sys.stderr)
        for line in app_lifecycle_client.gateway_version_lines(exc.gateway_version, refused=True):
            print(line, file=sys.stderr)
        sys.exit(1)
    if result is None:
        return False
    name = result.get("name")
    app_name = name if action == "install" and isinstance(name, str) and name else subject
    if not app_lifecycle_client.print_result(action, app_name, result):
        sys.exit(1)  # landed, but a Bot chat still runs the app's tools
    return True


def _print_file_only_app_result(app_name: str, *, enabled: bool) -> None:
    """Report a file-only lifecycle change: what a running gateway re-reads, and what waits."""
    state = "enabled" if enabled else "disabled"
    crons, backend = ("picks up", "start") if enabled else ("drops", "stop")
    message = (
        f"✅ Recorded {app_name} as {state}. No running gateway was reached, so this "
        "takes effect at the next gateway start, except that a gateway already running "
        "(on Windows and in sandboxed shells the CLI always uses this path) "
        f"{crons} the app's crons and hooks within a minute."
    )
    # Only an app with a backend process has anything a restart would change.
    if _app_declares_backend(app_name):
        # A backend the gateway start refuses (an exec one on native Windows) starts
        # at no restart: say why, as the dashboard enable's ``backend_refused`` does.
        # The enable is already recorded, so an unreadable manifest keeps today's line.
        # Call-time import: a module-level import would make this module serve the
        # name through the ``cli_commands`` facade it does not own.
        from kiro_crew.apps.backend import exec_backend_platform_refusal

        try:
            refusal = exec_backend_platform_refusal(app_name) if enabled else None
        except Exception:  # noqa: BLE001 - the message must not fail a recorded enable
            refusal = None
        if refusal:
            print(f"{message} {refusal}")
            return
        message += (
            f" Its backend process still {backend}s only at that next start; restart the "
            f"gateway to {backend} it now."
        )
    print(message)


def _audit_file_only_toggle(
    operation: str, app_name: str, *, host_exec: str, error: str | None = None
) -> None:
    """Write the ``app_enable``/``app_disable`` row the dashboard route writes for the same action.

    ``error`` None records ``completed``, naming the host-exec grant state the
    manager has just verified: ``enable_app`` fails when it could not mint the
    grant, and ``disable_app`` fails when the grant is still present. Any other
    value records ``failed`` with that error.
    """
    if error is None:
        outcome, resources = "completed", f"app={app_name} host_exec={host_exec}"
    else:
        outcome, resources = "failed", f"app={app_name}"
    sel().log_api_access(
        caller="cli",
        source="cli",
        operation=operation,
        outcome=outcome,
        resources=resources,
        error=error or "",
    )


def _register_unrecorded_builtin(app_name: str) -> None:
    """Write the shipped builtins' records when *app_name* is one that has none yet.

    Only a gateway start registers the shipped builtins, so in a data home no
    gateway has started in a builtin has no record, and a file-only enable or
    disable would call it not installed. This writes what that next start
    writes anyway, and nothing for a name no builtin ships under.
    """
    # Call-time import: a module-level import would make this module serve these
    # names through the ``cli_commands`` facade it does not own.
    from kiro_crew.apps.manager import register_builtin_apps, shipped_builtin_names

    if app_name in shipped_builtin_names() and get_app(app_name) is None:
        register_builtin_apps()


def _set_folded_app_switch(app_name: str, *, on: bool) -> bool:
    """Answer ``app enable``/``app disable`` for a built-in that folded into a setting.

    True when *app_name* was such a built-in and its setting was written, so the
    command is done. A running gateway reads the file through its live config
    watcher, which refreshes every open dashboard.
    """
    # Call-time import: a module-level import would make this module serve the
    # name through the ``cli_commands`` facade it does not own.
    from kiro_crew.apps.builtin_fold import set_folded_switch

    try:
        path = set_folded_switch(app_name, on)
    except Exception as exc:  # noqa: BLE001 - reported, never a traceback
        print(f"❌ Could not save the setting that replaced {app_name}: {exc}", file=sys.stderr)
        sys.exit(1)
    if path is None:
        return False
    print(
        f"✅ {app_name} is part of Kiro Crew now, switched by the {path} setting; "
        f"turned it {'on' if on else 'off'}."
    )
    return True


def _refuse_unsafe_app_name(app_name: str) -> None:
    """Exit 1 when *app_name* is not a single app directory name.

    Runs before any cleanup step. The crons, skills and agents an app owns are
    found by joining its name onto a data-home path, so an empty name, ``.`` or a
    name with a separator or ``..`` would point that cleanup at the wrong place.
    """
    # Call-time imports: a module-level import would make this module serve
    # these names through the ``cli_commands`` facade it does not own.
    from pathlib import PurePosixPath, PureWindowsPath

    from kiro_crew.apps.manager import _check_path_safety

    # Both path flavours, whatever this host is: a Windows drive spec such as
    # ``C:`` has no separator, yet joining it changes the drive.
    one_component = all(
        flavour(app_name).name == app_name for flavour in (PurePosixPath, PureWindowsPath)
    )
    if app_name in ("", ".") or not one_component or not _check_path_safety(app_name):
        print(f"❌ unsafe app name: {app_name!r}", file=sys.stderr)
        sys.exit(1)


def _deregister_or_report(app_name: str) -> bool:
    """Deregister *app_name*'s resources; print each failure and return False on any."""
    reg = deregister_app(app_name)
    for err in reg.errors:
        print(f"❌ {app_name}: {err}", file=sys.stderr)
    return not reg.errors


_SESSION_APPROVAL_CONSENT_REQUIRED = "session_approval_consent_required"
# Same sentence the dashboard's app detail page shows for ``permissions.sessionApproval``
# (``pages.appDetailPage.session_approval_desc``), so both surfaces disclose the same grant.
_SESSION_APPROVAL_DESC = (
    "Can send messages and choose response options in your chats, approve or deny "
    "tool prompts, and switch a chat's approval mode."
)
# The dashboard's line for ``permissions.memberThreads``
# (``pages.appDetailPage.session_approval_member_threads``), shown only when the manifest
# declares that scope beside the grant.
_MEMBER_THREADS_DESC = (
    "This includes your own chats with your Bots. "
    "The app can send your Bots messages in your name."
)
# The dashboard's two lines for an app whose ``permissions.api`` entries admit the channel
# agent approve route (``components.appstore.trustAppModal.session_approval_channels`` and
# ``session_approval_channels_lasting``), shown only for such an app.
_CHANNELS_DESC = (
    "Where its paths reach Channels, it can approve or deny agents' tool prompts and, "
    "when it answers one, trust that command or that program's commands for that agent, "
    "or, unless a policy forbids Trust, turn on Trust for that channel."
)
_CHANNELS_LASTING_DESC = (
    "That trust stays after the app is turned off or removed. For a command or a program "
    "it ends when Kiro Crew restarts, at the latest. For a channel it lasts across restarts."
)
# The channel agent approve route, its two ids left open.
_CHANNEL_APPROVE_ROUTE = ("", "api", "channels", None, "agents", None, "approve")


def _calls_channel_approve(entries: object) -> bool:
    """Whether a declared ``permissions.api`` entry admits the channel agent approve route.

    The website's ``callsChannelApprove`` is the same rule. It asks for a channel and an
    agent the gateway can have: both ids are eight lowercase hex digits
    (``uuid4().hex[:8]``). One path is tried per entry: the route with, in each id's place,
    the entry's own part when it is such an id, the stem of a ``*`` that ends the entry
    filled up to one, else a placeholder of that form. An entry that admits the route only
    for another id, such as ``/api/channels/presets``, reaches no channel and is not counted.
    """
    from kiro_crew.dashboard.token_auth_app_scope import (
        _URL_PATH_SEP,
        EXACT_API_ENTRY_MARK,
        _api_pattern_matches,
    )

    for entry in entries if isinstance(entries, (list, tuple)) else ():
        if not isinstance(entry, str):
            continue
        pattern = entry.strip()
        exact = pattern.startswith(EXACT_API_ENTRY_MARK)
        parts = (pattern[len(EXACT_API_ENTRY_MARK) :] if exact else pattern).split(_URL_PATH_SEP)
        segments = []
        for i, fixed in enumerate(_CHANNEL_APPROVE_ROUTE):
            if fixed is not None:
                segments.append(fixed)
                continue
            part = parts[i] if i < len(parts) else ""
            if not exact and i == len(parts) - 1 and part.endswith("*"):
                part = part[:-1].ljust(8, "0")
            issued = len(part) == 8 and set(part) <= set("0123456789abcdef")
            segments.append(part if issued else "0" * 8)
        if _api_pattern_matches(pattern, _URL_PATH_SEP.join(segments)):
            return True
    return False


def _refuse_session_approval_from_cli(app_name: str) -> NoReturn:
    """Say what *app_name* asks for and where a person allows it, then exit 1.

    The CLI never gives this consent: there is no flag and no prompt, and it never
    sends ``sessionApprovalConsent``. An agent with a shell could pass a flag or
    answer a prompt itself, so only the dashboard can grant control of the owner's
    chats. The app stays off.
    """
    from kiro_crew.apps.permissions import format_permissions_summary
    from kiro_crew.dashboard.urls import resolve_dashboard_host
    from kiro_crew.port_resolution import resolve_client_port

    shown = safe_terminal_line(app_name)
    print(f"❌ {shown} asks to control your chats. Nothing was enabled.", file=sys.stderr)
    print(f"   Chats:     {_SESSION_APPROVAL_DESC}", file=sys.stderr)
    try:
        manifest = get_app_manifest(app_name)
    except Exception:  # noqa: BLE001 - an unreadable manifest must not hide the link
        manifest = None
    if manifest is not None and manifest.permissions.memberThreads:
        # A second line of the Chats entry, as the dashboard shows it inside the
        # same box: the scope widens that grant and is not a grant of its own.
        print(f"              {_MEMBER_THREADS_DESC}", file=sys.stderr)
    if manifest is not None and _calls_channel_approve(manifest.permissions.api):
        # What the same grant reaches in Channels, for an app whose paths admit that route.
        print(f"   Channels:  {_CHANNELS_DESC}", file=sys.stderr)
        print(f"              {_CHANNELS_LASTING_DESC}", file=sys.stderr)
    if manifest is not None:
        # Manifest text is app-authored, so every line goes through the sanitizer.
        for line in format_permissions_summary(manifest).splitlines():
            print(f"   {safe_terminal_line(line.strip())}", file=sys.stderr)
    host = resolve_dashboard_host(local_only=True)
    port = resolve_client_port(None)
    link = f"http://{host}:{port}/apps/detail/{urllib.parse.quote(app_name, safe='')}"
    print(f"   To allow it, open the app in the dashboard: {link}", file=sys.stderr)
    sys.exit(1)


def _app_declares_backend(app_name: str) -> bool:
    """Whether *app_name*'s manifest declares a backend process.

    One of the two positive signals the file-only uninstall's warning fires on, and
    sound only as one of two. A DECLARATION is a positive property of the app, so
    record-absence must not silence the warning: an app with no persisted record is
    exactly the case where nothing may be concluded. But this answer is read from
    the app's own ``app.json``, writable by any app trusted to run code, so
    manifest-absence must not silence it either — an app that drops its
    ``entryPoint`` would otherwise hide the process it is still running. The caller
    therefore also reads the gateway-owned recorded port, which the app cannot
    reach, and warns on either. An unreadable or missing manifest answers ``True``
    for the same reason both halves exist: not knowing is not the same as knowing
    there is nothing to stop.
    """
    try:
        manifest = get_app_manifest(app_name)
    except Exception:  # noqa: BLE001 - a malformed manifest must not fail an uninstall
        return True
    if manifest is None:
        return True
    return bool(getattr(getattr(manifest, "backend", None), "entryPoint", ""))


def _release_app_dependencies(app_name: str) -> None:
    """Only the gateway uninstalls dependencies, so an app removed out here keeps them all."""
    from kiro_crew.apps.dependency_ledger import release_dependencies

    warning = release_dependencies(app_name)
    if warning:
        print(
            f"⚠️  {warning} To retry, run this command again with no gateway running.",
            file=sys.stderr,
        )


def _leave_attached_hosts(app_name: str) -> None:
    """Tell of the machines attached for the removed app: the gateway's sweep detaches them."""
    from kiro_crew.apps.hosts_attach import RETRIES, ask_to_detach
    from kiro_crew.cloud.launch_job import LaunchJobStore

    try:
        told = ask_to_detach(LaunchJobStore(), app_name, write=False)
    except Exception as exc:  # noqa: BLE001 - the app is gone; the uninstall stands
        told = [f"Machines attached for {app_name}: {exc}. {RETRIES}"]
    for text in told:
        # A label is the page's text.
        print(f"⚠️  {safe_terminal_line(text)}", file=sys.stderr)


def _warn_backend_not_stopped(app_name: str) -> None:
    """Report that a file-only uninstall could not stop the app's backend."""
    print(
        f"⚠️  No running gateway was reached, so {app_name}'s backend was not "
        "stopped: signalling a process another gateway started is not something "
        "the CLI can do from out here (on Windows and in sandboxed shells the CLI "
        "always uses this path, so a gateway may well be running). If one is still "
        "running it holds its port until the next gateway start, which terminates "
        "backends left behind by a previous generation. To stop it now, restart the "
        "gateway, or uninstall from the dashboard instead.",
        file=sys.stderr,
    )


def _refuse_sandboxed_app_cron_write(app_name: str, command: str, *, enabling: bool) -> None:
    """Refuse a file-only app command whose cron step would write the sealed store.

    Runs before the command changes anything, so a refusal never leaves an app
    half-enabled. Only an app that has cron jobs to register or remove is refused;
    one with none touches no store.
    """
    from kiro_crew.apps.bridges import _admitted_app_cron_defs
    from kiro_crew.cron_service.store import _read_job_records
    from kiro_crew.cron_service.store_location import sandbox_store_refusal, store_path

    refusal = sandbox_store_refusal(
        command,
        "Start the gateway so this goes through it, or run it from your own terminal.",
    )
    if refusal is None:
        return
    if enabling:
        owns = bool(_admitted_app_cron_defs(app_name)[0])
    else:
        records = _read_job_records(store_path(config_dir()))[0]
        owns = any(r.get("created_by") == f"app:{app_name}" for r in records)
    if owns:
        print(refusal, file=sys.stderr)
        sys.exit(1)


def _cleanup_app_crons_from_scheduler(app_name: str) -> int:
    """Remove app-owned cron jobs from the shared scheduler store before disable/uninstall.

    Mirrors the cleanup that ``hooks_integration.on_app_disable`` does for the
    HTTP disable path. Returns count removed.
    """
    svc = CronService(base_dir=config_dir())
    svc._load()
    try:
        # deregister_app_crons_from_service is async (routes through the async
        # CronSDK mutators). The CLI is a loop-less process, so drive it with a
        # one-shot event loop. No scheduler is running here, so nothing is armed.
        removed = asyncio.run(deregister_app_crons_from_service(app_name, svc))
        sel().log_api_access(
            caller="cli",
            operation="app_crons_deregister",
            outcome="completed",
            resources=f"app={app_name} removed={removed}",
        )
    except Exception as exc:
        sel().log_api_access(
            caller="cli",
            operation="app_crons_deregister",
            outcome="failed",
            resources=app_name,
            error=str(exc),
        )
        raise
    if removed:
        print(f"  removed {removed} cron job(s) from scheduler")
    return removed


def _register_app_crons_to_scheduler(app_name: str) -> list[str]:
    """Promote the enabled app's cron definitions into the shared scheduler store.

    Mirrors ``_cleanup_app_crons_from_scheduler`` for the enable direction: the
    HTTP enable route promotes app crons into the running CronService via
    ``hooks_integration.on_app_enable``, but the CLI runs in a separate process
    with no handle on the gateway's service — so without a store write here, an
    app enabled from the CLI has its crons lie dormant until the next gateway
    restart. Writing through a store-backed CronService closes that gap: the
    running gateway's timer tick re-syncs ``crons.json`` by content digest at
    least every ``_TIMER_POLL_SECS``, picking up externally-added jobs by
    design. ``register_app_crons_with_service`` applies the same trust gate and
    command/script vetting as the gateway paths and is idempotent (jobs already
    present by name are skipped). Returns the newly registered job names; each
    entry it refused is printed to stderr with its reason, as a gateway enable's
    warnings are.
    """
    svc = CronService(base_dir=config_dir())
    svc._load()
    refused: list[str] = []
    try:
        # register_app_crons_with_service is async (routes through the async
        # CronSDK mutators). The CLI is a loop-less process, so drive it with a
        # one-shot event loop. No scheduler is running here, so nothing is armed.
        registered = asyncio.run(register_app_crons_with_service(app_name, svc, refused))
        sel().log_api_access(
            caller="cli",
            operation="app_crons_register",
            outcome="completed",
            resources=f"app={app_name} crons={registered}",
        )
    except Exception as exc:
        sel().log_api_access(
            caller="cli",
            operation="app_crons_register",
            outcome="failed",
            resources=app_name,
            error=str(exc),
        )
        raise
    if registered:
        print(f"  registered {len(registered)} cron job(s) with scheduler")
    for line in refused:
        print(f"⚠️  {safe_terminal_line(line)}", file=sys.stderr)
    return registered


def _warn_hooks_need_restart(app_name: str) -> bool:
    """Tell the operator how a CLI enable's backend-hook change reaches a gateway.

    Everything else a CLI enable writes is re-read by a running gateway:
    ``enable_app`` writes ``installed.json``, ``register_app`` writes agent and
    skill files, and ``_register_app_crons_to_scheduler`` writes through the
    shared cron store that the gateway's timer tick re-syncs by content digest.
    Backend hooks are Python modules imported INTO the gateway process, and only
    the gateway can replace them (``on_app_enable`` ->
    ``RouteRegistry.register_app_routes`` -> ``load_app_module``, reached by the
    HTTP enable route and by ``on_gateway_startup``). This CLI process has no
    handle on that one's ``sys.modules``, so it cannot load them directly --
    and it does not need to: the gateway runs a hook reconciler
    (``apps/hook_reconcile.py``) that notices an on-disk hook change this CLI
    made and reloads it in-process within a poll interval. A
    stopped gateway loads the new code on its next start.

    Printing only "enabled <app>" reads as though the change were already live in
    a running gateway, when in fact it lands a few seconds later. This notice
    states the actual timing so an operator does not verify a hook change against
    stale code and draw the wrong conclusion.

    Deliberately NOT gated on a live-gateway probe. ``_marker_port`` is the only
    verified one available here, and it writes its own multi-gateway warning to
    stderr, which would surface out of context on an app enable. The notice is
    phrased conditionally instead, so it stays true whether or not a gateway is
    up.

    Only for apps that declare ``backend.hooks``: there is nothing to say
    otherwise. Returns whether the notice was printed.
    """
    info = get_app(app_name)
    manifest = info.get("manifest") if isinstance(info, dict) else None
    backend = manifest.get("backend") if isinstance(manifest, dict) else None
    hooks = backend.get("hooks") if isinstance(backend, dict) else None
    if not isinstance(hooks, dict) or not hooks:
        return False
    declared = ", ".join(sorted(str(k) for k in hooks))
    print(
        f"  note: this app declares backend hooks ({declared}).\n"
        "  A gateway that is already running reloads them automatically within a\n"
        "  few seconds (the gateway reconciles hook changes it did not perform\n"
        "  itself); if the gateway is stopped, they load on its next start."
    )
    return True


def _run_app_mcp_server(app_name: str) -> None:
    """Run the named app's stdio MCP server in this process.

    Resolved by convention (``<app package>.mcp_server:run_mcp_server``) rather
    than a manifest field: the manifest already names the server via
    ``mcpServers.<name>.command``, and a second declaration of the same fact is
    one more thing to drift.

    Errors go to stderr and exit non-zero — stdout carries JSON-RPC, so a
    diagnostic written there would corrupt the stream kiro-cli is parsing.
    """
    module_name = f"kiro_crew.apps.builtins.{app_name.replace('-', '_')}.mcp_server"
    try:
        mod = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        # Only the TARGET module (or one of its parent packages) missing means
        # "this app has no MCP server". A missing dependency imported INSIDE
        # mcp_server.py — or any other ImportError — is a real defect and must
        # keep its traceback rather than exit with a misleading diagnosis.
        if exc.name and (exc.name == module_name or module_name.startswith(exc.name + ".")):
            print(f"App {app_name!r} has no MCP server ({module_name}): {exc}", file=sys.stderr)
            sys.exit(1)
        raise
    runner = getattr(mod, "run_mcp_server", None)
    if runner is None:
        print(f"{module_name} defines no run_mcp_server()", file=sys.stderr)
        sys.exit(1)
    runner()


def _handle_app_import(args: argparse.Namespace) -> None:
    """Convert a manifest-declared plugin package into an app directory.

    Conversion reads and copies only: nothing in the source package is imported or
    executed while this command runs. It says nothing about later -- a converted
    MCP server entry names a command, and enabling the emitted app launches it
    like any other app's. See ``kiro_crew.apps.plugin_import``.
    """
    source = Path(args.source).expanduser()
    try:
        manifest_path, _ = find_plugin_manifest(source)
        # The manifest is foreign input, and the module that owns its contract
        # does the parsing: it refuses a document that is not a JSON object and
        # reads a non-string `name` as absent. Parsing it here instead loses both
        # checks, and every refusal it raises is a PluginImportError the arm
        # below already prints.
        manifest_name = read_manifest_name(manifest_path)
        derived = normalize_app_name(
            getattr(args, "name", None) or (manifest_name or source.resolve().name)
        )
    except PluginImportError as exc:
        # Every refusal message in this command embeds a path taken from the
        # package under conversion -- a declared resource, a missing file, the
        # source root -- and that text lands after a ``❌`` prefix on the operator's
        # terminal. Untouched, a crafted package name could carry escapes that
        # repaint the screen, or a newline that opens an unprefixed line reading as
        # this tool's own output. ``exc.code`` is an internal literal, so only the
        # message needs the repo's shared one-line sanitizer.
        print(f"❌ {exc.code}: {safe_terminal_line(exc.message)}", file=sys.stderr)
        sys.exit(1)
    except (OSError, json.JSONDecodeError) as exc:
        # str() of either carries the offending filename, which is package-supplied.
        print(
            f"❌ cannot read the plugin manifest: {safe_terminal_line(str(exc))}",
            file=sys.stderr,
        )
        sys.exit(1)

    out_dir = Path(args.out).expanduser() if getattr(args, "out", None) else Path(f"{derived}-app")
    try:
        report = convert_plugin_package(source, out_dir, name_override=derived)
    except PluginImportError as exc:
        print(f"❌ {exc.code}: {safe_terminal_line(exc.message)}", file=sys.stderr)
        sys.exit(1)

    print(report.render_text())
    # out_dir needs no sanitizing on either line below: when it is derived it comes
    # from normalize_app_name, which folds every non-alphanumeric character to a
    # hyphen and then requires a full kebab-case match, so no control character
    # survives it; when it is given it was typed by the operator reading this line.
    print(f"\n✅ wrote {out_dir / 'app.json'}")

    if not getattr(args, "install", False):
        # Call-time import: the ``cli_commands`` facade does not own this name.
        from kiro_crew.shell_quoting import shell_quoted

        print(f"\n   Run: kirocrew app install {shell_quoted(str(out_dir))}")
        return

    result = install_app(str(out_dir))
    if not result.ok:
        print(f"❌ {safe_terminal_line(result.error)}", file=sys.stderr)
        sys.exit(1)
    print(f"✅ {safe_terminal_line(result.message)}")
    # NOT registered here. Installing writes the app's files; it does not turn the
    # app on, and this path leaves it disabled -- the line below is what tells the
    # operator so. Registering at this point activates the app's executable
    # resources (its agents, its MCP servers) for a disabled app, so the next agent
    # session launches a command from a third-party package that nobody enabled.
    # The enable path registers, which is where the decision to run it is made.
    print(f"\n   Run: kirocrew app enable {result.name}")


def _app_already_gone(result: object) -> bool:
    """Whether an uninstall failed only because the app is not installed.

    Matched on the message `uninstall_app` produces for that case rather than on a
    code, because `AppResult` carries no code; kept narrow on purpose — every other
    failure leaves the app whole, and clearing the pointers its slots are still
    entitled to resume would be the bug this whole path exists to prevent.
    """
    return "is not installed" in str(getattr(result, "error", "") or "")


def _print_pointer_cleanup(name: str, cleanup: SessionPointerCleanup) -> None:
    """Say what happened to the app's resume pointers, including nothing.

    A clear that did not happen cannot stay quiet, whether it declined or failed.
    Either way it leaves a pointer keyed by a name a reinstall reuses, so the next
    installation's first turn resumes the removed app's transcript — and the
    operator who would have to notice that is standing right here, at a command
    that otherwise printed a success tick. The two get different text because they
    need different actions: stop the gateway, versus fix the storage or lock-file
    error the log names.
    """
    if cleanup.dropped:
        print(f"   dropped {cleanup.dropped} conversation pointer(s) — a reinstall starts fresh")
    elif cleanup.declined:
        print(
            f"   ⚠️  left {name}'s conversation pointers in place: a running gateway owns "
            f"session_map.json, and a second writer would drop rows it has not flushed. "
            f"Reinstalling under this name may resume the removed app's transcript. "
            f"Stop the gateway and run `kirocrew app uninstall {name}` again to clear them.",
            file=sys.stderr,
        )
    elif cleanup.failed:
        print(
            f"   ⚠️  could not clear {name}'s conversation pointers: the session map "
            f"or its lock file could not be used (see the log for the error). Reinstalling "
            f"under this name may resume the removed app's transcript. Fix the cause "
            f"and run `kirocrew app uninstall {name}` again to clear them.",
            file=sys.stderr,
        )


def _config_get_phase(app_name: str, *, setting: bool) -> tuple[object, str]:
    """GET the app's config through the gateway, or exit 1 saying why it was not read.

    *setting* adds that nothing was set, since a failed read sends no write.
    """
    tail = " Nothing was set." if setting else ""
    try:
        answer = app_lifecycle_client.app_config_request(app_name, "GET")
    except app_lifecycle_client.AppGatewayTimeout as exc:
        print(f"⏳ {str(exc).rstrip('.')}.{tail}", file=sys.stderr)
        sys.exit(1)
    except app_lifecycle_client.AppGatewayError as exc:
        print(
            f"❌ could not read the config of {app_name}: {str(exc).rstrip('.')}.{tail}",
            file=sys.stderr,
        )
        sys.exit(1)
    if answer is None:
        done = "nothing was set" if setting else "nothing was read"
        print(
            f"❌ No running gateway answered, so {done}. Start it (kirocrew gateway) and "
            "run this again.",
            file=sys.stderr,
        )
        sys.exit(1)
    return answer


def _set_app_config_value(app_name: str, key: str, raw_value: str) -> None:
    """Set one top-level *key* of the host-stored config of *app_name*, or exit 1."""
    # Call-time import: a module-level import would make this module serve the
    # name through the ``cli_commands`` facade it does not own.
    from kiro_crew.cli_config import _parse_value

    if not key:
        print("❌ the key is empty; nothing was set", file=sys.stderr)
        sys.exit(1)
    value = _parse_value(raw_value)
    config, etag = _config_get_phase(app_name, setting=True)
    if not etag:
        print(
            "❌ this app's config is not answered by the host's app config store (the app "
            "serves its own config route, or the running gateway is older than this "
            "command; restart it to use `set`). Nothing was set.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not isinstance(config, dict):
        print("❌ the app's config is not a JSON object. Nothing was set.", file=sys.stderr)
        sys.exit(1)
    merged = {**config, key: value}
    try:
        json.dumps(merged, allow_nan=False)
    except ValueError:
        print(
            "❌ the config would hold a non-finite number (NaN or Infinity), which JSON "
            "cannot store. Nothing was set.",
            file=sys.stderr,
        )
        sys.exit(1)
    check = f" Run `kirocrew app config {app_name} get` to see the current value."
    try:
        answer = app_lifecycle_client.app_config_request(
            app_name, "PUT", config=merged, if_match=etag
        )
    except app_lifecycle_client.AppGatewayTimeout as exc:
        print(
            f"⏳ {str(exc).rstrip('.')}, so the value may or may not have been set.{check}",
            file=sys.stderr,
        )
        sys.exit(1)
    except app_lifecycle_client.AppGatewayError as exc:
        print(f"❌ {str(exc).rstrip('.')}.{check}", file=sys.stderr)
        sys.exit(1)
    if answer is None:
        # No secret or socket at the PUT's own mint: no request was built.
        print("❌ No running gateway answered; nothing was set.", file=sys.stderr)
        sys.exit(1)
    result, _etag = answer
    if not (isinstance(result, dict) and result.get("ok") is True):
        print(f"❌ the gateway's answer did not confirm the change.{check}", file=sys.stderr)
        sys.exit(1)
    print(safe_terminal_line(f"✅ {app_name}: {key} = {json.dumps(value)}"))


def _handle_app_config(args: argparse.Namespace) -> None:
    """``kirocrew app config NAME [get | set KEY VALUE]``, through the gateway only."""
    _refuse_unsafe_app_name(args.name)
    import socket

    if not hasattr(socket, "AF_UNIX"):
        # The requests travel only over the dashboard's Unix socket.
        print(
            "❌ `kirocrew app config` is not available on native Windows (it needs the "
            "dashboard's Unix socket). Edit the app's apps/<name>/data/config.json under "
            "the data home instead.",
            file=sys.stderr,
        )
        sys.exit(1)
    if getattr(args, "config_action", None) == "set":
        _set_app_config_value(args.name, args.key, args.value)
        return
    config, _etag = _config_get_phase(args.name, setting=False)
    print(json.dumps(config, indent=2))


def _handle_app(args: argparse.Namespace) -> None:
    """Dispatch app subcommands: install, list, enable, disable, uninstall, info."""
    action = getattr(args, "app_action", None)

    if action == "mcp":
        # Spawned by kiro-cli as a stdio MCP server (declared in the app's
        # manifest mcpServers). stdout is the JSON-RPC channel — never print to
        # it here, or the handshake breaks.
        _run_app_mcp_server(args.name)
        return

    if action == "import":
        _handle_app_import(args)
        return

    if action == "config":
        _handle_app_config(args)
        return

    if action == "install":
        install_source, fetched = _resolve_install_source(args)
        # Ask a running gateway first, as enable, disable and uninstall do. Only
        # the gateway can start the new app's backend and publish it to the
        # dashboard it is serving; installing from files alone leaves a running
        # gateway unaware of the app until it restarts.
        if _install_app_through_gateway(install_source):
            _print_not_given(_source_manifest(install_source))
            _print_git_update_hint(fetched)
            return
        result = install_app(install_source)
        if result.ok:
            print(f"✅ {safe_terminal_line(result.message)}")
            _print_not_given(get_app_manifest(result.name))
            # NOT registered here, the gateway install route's rule
            # (``apps.routes_lifecycle._app_may_run_after_install``): the record is
            # written disabled, and registering a disabled app publishes its
            # agents, skills, MCP servers and crons for an app nobody enabled.
            # ``app enable`` registers them. An app that waits for session-approval
            # consent can only be enabled from the dashboard, which gives it.
            info = get_app(result.name)
            if info and info.get("sessionApprovalConsentPending"):
                print(
                    "   This app asks for session approval, so it stays off until "
                    "enabled from the dashboard."
                )
            print(f"\n   Run: kirocrew app enable {result.name}")
            _print_git_update_hint(fetched)
        else:
            # Manifest validation quotes the app's own fields, which for a git URL
            # install come from a remote repository.
            print(f"❌ {safe_terminal_line(str(result.error))}", file=sys.stderr)
            sys.exit(1)

    elif action == "list":
        apps = list_apps()
        if not apps:
            print("No apps installed.")
            return
        from kiro_crew import sandbox_launch_mark
        from kiro_crew.apps.permissions_waiting_note import has_permissions_waiting
        from kiro_crew.sandbox_unavailable import agent_confinement_evidence

        # The agent sandbox hides the owner's approvals, so every declared entry
        # would read as waiting there: the column says it cannot tell instead.
        masked = (
            sandbox_launch_mark.launched_in_sandbox() or agent_confinement_evidence() is not None
        )
        print(f"{'NAME':<25} {'VERSION':<10} {'STATUS':<10} {'PERMISSIONS':<12} {'DISPLAY NAME'}")
        cell = {True: "waiting", False: "-", None: "?"}
        seen: set[bool | None] = set()
        for app in apps:
            status = "enabled" if app.get("enabled") else "disabled"
            waiting = None if masked else has_permissions_waiting(str(app["name"]))
            seen.add(waiting)
            # Every cell prints the same way, on one line, so a stored value
            # holding a newline or control character cannot break the table.
            print(
                f"{safe_terminal_line(str(app['name'])):<25} "
                f"{safe_terminal_line(str(app.get('version', '?'))):<10} "
                f"{status:<10} {cell[waiting]:<12} "
                f"{safe_terminal_line(str(app.get('displayName', '')))}"
            )
        # On stderr, so stdout stays one row per app for a script reading it.
        if True in seen:
            print(
                "\nApps marked waiting have permissions that stay off until you review "
                "and approve them on the app's page in the dashboard.",
                file=sys.stderr,
            )
        if None in seen:
            print(
                "\nApps marked ? could not be checked from this shell (an agent's "
                "sandbox hides the owner's approvals, or the read failed); the "
                "dashboard's Library marks each app with permissions waiting.",
                file=sys.stderr,
            )

    elif action == "enable":
        if _set_folded_app_switch(args.name, on=True):
            return
        if _run_app_action_through_gateway("enable", args.name):
            return
        _refuse_sandboxed_app_cron_write(args.name, "kirocrew app enable", enabling=True)
        _register_unrecorded_builtin(args.name)
        result = enable_app(args.name)
        if result.ok:
            # The row follows the registrations, as the dashboard route's does.
            try:
                reg = register_app(args.name)
                _print_file_only_app_result(args.name, enabled=True)
                for warning in result.warnings:
                    print(f"⚠️  {safe_terminal_line(warning)}", file=sys.stderr)
                if reg.agents:
                    print(f"   Agents registered: {len(reg.agents)}")
                if reg.skills:
                    print(f"   Skills registered: {len(reg.skills)}")
                _register_app_crons_to_scheduler(args.name)
            except Exception as exc:
                _audit_file_only_toggle("app_enable", args.name, host_exec="", error=str(exc) or "")
                raise
            _audit_file_only_toggle("app_enable", args.name, host_exec="granted")
            _warn_hooks_need_restart(args.name)
        else:
            _audit_file_only_toggle("app_enable", args.name, host_exec="", error=result.error or "")
            if getattr(result, "error_code", "") == _SESSION_APPROVAL_CONSENT_REQUIRED:
                _refuse_session_approval_from_cli(args.name)
            else:
                print(f"❌ {result.error}", file=sys.stderr)
                sys.exit(1)

    elif action == "update":
        source = getattr(args, "source", None)
        if source is not None and not source.strip():
            # `--source "$DIR"` with the variable unset. Resolving "" would read
            # the current directory, so it is refused rather than read as either
            # a directory or "use the recorded source".
            print("❌ --source is empty; pass the app directory or omit the flag", file=sys.stderr)
            sys.exit(1)
        import socket

        if not hasattr(socket, "AF_UNIX"):
            # The request travels only over the dashboard's Unix socket, the test
            # `unix_socket_urlopen` fails on, so no running gateway can take it here.
            print(
                "❌ `kirocrew app update` is not available on native Windows (it needs "
                "the dashboard's Unix socket); nothing was updated. Press Update (or "
                "Sync) on the app's page in the dashboard.",
                file=sys.stderr,
            )
            sys.exit(1)
        # The gateway resolves a source against its OWN working directory, not
        # this shell's, so a given path is made absolute here as install does.
        # With no --source the request carries no body and the gateway updates
        # from the app's recorded source: where it was installed from, or the
        # last --source an update used.
        payload: dict[str, object] | None = None
        if getattr(args, "in_place", False):
            if source is not None:
                print("❌ --in-place reads the app's own folder; drop --source", file=sys.stderr)
                sys.exit(1)
            payload = {"inPlace": True}
        elif source is not None:
            payload = {"source": str(Path(source).expanduser().resolve())}
        # Gateway only, with no file-only fallback. An update stops the app's
        # backend, swaps its tree and restarts it, and re-registers its crons
        # with the running scheduler; from a separate process the backend
        # would keep running the old tree and the scheduler the old jobs.
        # Local: this module's names are served by the ``cli_commands`` facade.
        from kiro_crew import cli_app_update

        approved = bool(getattr(args, "approve_permissions", False))
        if _apply_through_gateway(
            "update",
            args.name,
            lambda: cli_app_update.update(args.name, payload, approved=approved),
            hint=_DASHBOARD_REMEDY_BY_ACTION["update"],
        ):
            return
        print(
            "❌ No running gateway answered, so nothing was updated. Start it "
            "(kirocrew gateway) and run this again, or press Update on the app's page.",
            file=sys.stderr,
        )
        sys.exit(1)

    elif action == "disable":
        _refuse_unsafe_app_name(args.name)
        if _set_folded_app_switch(args.name, on=False):
            return
        if _run_app_action_through_gateway("disable", args.name):
            return
        _refuse_sandboxed_app_cron_write(args.name, "kirocrew app disable", enabling=False)
        _register_unrecorded_builtin(args.name)
        _cleanup_app_crons_from_scheduler(args.name)
        # Flip the authoritative flag BEFORE tearing resources down. A running gateway
        # is a DIFFERENT process: it watches this app's backend and re-registers its MCP
        # servers and agents on a health recovery, gated on the enabled flag it reads
        # from installed.json. Deregistering first leaves a window where that flag still
        # says enabled and the resources are already gone — and a recovery landing there
        # puts them back for an app the operator is disabling. The gateway's own disable
        # path has no such window because it stops the backend first, which ends the
        # watch; the CLI cannot do that from out here, so it closes the window by
        # ordering instead.
        #
        # If the deregistration below then fails, the app is still correctly marked
        # disabled and the failure is reported to an operator already at the terminal —
        # which is the better of the two error shapes, because the alternative is a
        # silent re-registration nobody sees.
        result = disable_app(args.name)
        deregistered = _deregister_or_report(args.name)
        # The row follows the teardown, as the dashboard route's does.
        if not result.ok:
            audit_error: str | None = result.error or ""
        elif not deregistered:
            audit_error = "some of its resources could not be removed"
        else:
            audit_error = None
        _audit_file_only_toggle("app_disable", args.name, host_exec="revoked", error=audit_error)
        if not result.ok:
            print(f"❌ {result.error}", file=sys.stderr)
            sys.exit(1)
        if not deregistered:
            print(
                f"❌ {args.name} is marked disabled, but some of its resources could "
                f"not be removed (see above). Clear the cause and run "
                f"`kirocrew app disable {args.name}` again.",
                file=sys.stderr,
            )
            sys.exit(1)
        _print_file_only_app_result(args.name, enabled=False)

    elif action == "uninstall":
        # Ask a running gateway first, exactly as enable and disable do above.
        # Uninstall has to stop the app's backend, and out here it cannot: the
        # gateway is a DIFFERENT process and holds the only live handle on that
        # child. Doing the whole uninstall locally deleted the app's files while
        # its backend kept running -- holding its port, its app secret and its
        # proxied routes -- and still printed success. The gateway's own handler
        # runs the same trust-grant and cron preconditions before anything
        # destructive, so nothing is skipped by handing the work over.
        #
        # The purge flag travels in the body because the handler defaults an
        # absent one to "preserve data"; without it a delegated `--purge-data`
        # would quietly keep the data it was told to destroy.
        _refuse_unsafe_app_name(args.name)
        if _run_app_action_through_gateway(
            "uninstall",
            args.name,
            payload={"purge_data": bool(getattr(args, "purge_data", False))},
        ):
            return
        _refuse_sandboxed_app_cron_write(args.name, "kirocrew app uninstall", enabling=False)
        # Precondition before anything destructive: the same reason the dashboard
        # handler checks here rather than inside uninstall_app. deregister_app()
        # below is irreversible, so a grant that cannot be dropped has to abort
        # while the app is still whole.
        blocked = trust_grant_removal_blocked(args.name)
        if blocked:
            print(
                f"❌ not uninstalling {args.name!r}: its third-party execution "
                f"grant could not be removed ({blocked}). The grant is keyed on "
                f"the name, so removing the app while it stands would let any "
                f"future app installed under this name run code without asking. "
                f"Nothing has been changed — clear the cause and retry.",
                file=sys.stderr,
            )
            sys.exit(1)
        # Function-local, so the cli_commands facade serves no new name.
        from kiro_crew.apps.manager import kept_data_refusal

        refusal = "" if getattr(args, "purge_data", False) else kept_data_refusal(args.name)
        if refusal:
            print(f"❌ not uninstalling {args.name!r}: {refusal}", file=sys.stderr)
            sys.exit(1)
        _cleanup_app_crons_from_scheduler(args.name)
        # A failed deregistration does not stop the uninstall: there is no
        # `--force`, so stopping here would leave an app whose deregistration
        # keeps failing impossible to remove from the CLI. The errors are printed
        # now and the exit code says so once the files are gone.
        deregistered = _deregister_or_report(args.name)
        keep_data = not getattr(args, "purge_data", False)
        # Read BEFORE the uninstall, and read BOTH: either one alone can be made to
        # say "no backend here" when there is one. The declaration is the app's own
        # `app.json`, writable by any app trusted to run code, so an app that drops
        # its `entryPoint` would silence the warning about the process it is still
        # running. The recorded port is gateway-owned -- the pidfile lives under
        # KIROCREW_HOME, not in the app directory -- but its ABSENCE proves nothing,
        # since a backend this gateway never tracked leaves no row. So the warning
        # fires on either positive signal, and stays quiet only when neither says a
        # backend exists.
        declares_backend = _app_declares_backend(args.name)
        recorded_port = recorded_backend_port(args.name)
        result = uninstall_app(args.name, keep_data=keep_data)
        if result.ok:
            # AFTER success, matching this function's trust-grant reasoning: a
            # failed uninstall leaves nothing changed, so a still-installed app
            # keeps the pointers its slots are still entitled to resume.
            cleanup = discard_app_session_pointers(args.name)
            print(f"✅ {result.message}")
            _print_pointer_cleanup(args.name, cleanup)
            _release_app_dependencies(args.name)
            _leave_attached_hosts(args.name)
            if declares_backend or recorded_port is not None:
                _warn_backend_not_stopped(args.name)
            if not deregistered:
                print(
                    f"❌ {args.name} was uninstalled, but some of its resources could "
                    f"not be removed (see above).",
                    file=sys.stderr,
                )
                sys.exit(1)
        else:
            # The pointers outlive the app, so "already gone" is the one failure
            # whose bookkeeping half is still worth doing. It is also the residual's
            # only self-correction: the clear runs under `GatewayLock` and declines
            # while a gateway owns `session_map.json`, so an uninstall done with the
            # gateway up leaves pointers behind — and re-running this command with
            # the gateway stopped is what clears them. That recovery only exists if
            # the clear does not require the app to still be installed, which is why
            # it runs here rather than only on the success path.
            if _app_already_gone(result):
                _print_pointer_cleanup(args.name, discard_app_session_pointers(args.name))
                _release_app_dependencies(args.name)
                _leave_attached_hosts(args.name)
            print(f"❌ {result.error}", file=sys.stderr)
            sys.exit(1)

    elif action == "dev":
        from kiro_crew.apps.dev_mode import set_dev_mode

        enabled = not getattr(args, "off", False)
        confirm_root = getattr(args, "confirm_out_of_install_root", False)
        if confirm_root and not enabled:
            # The confirmation only applies to enabling: a disable never
            # grants. Say so rather than silently ignoring the flag — an
            # operator who reaches for it on the wrong invocation would
            # otherwise read the exit-0 as "confirmed".
            print(
                "⚠️  --confirm-out-of-install-root has no effect with --off "
                "(disabling grants nothing)",
                file=sys.stderr,
            )
        dev_result = set_dev_mode(
            args.name,
            enabled,
            confirm_out_of_install_root=confirm_root,
        )
        if "error" in dev_result:
            print(f"❌ {dev_result['error']}", file=sys.stderr)
            sys.exit(1)
        if enabled:
            print(f"✅ {args.name} is now in dev mode")
            print("   UI files served with no-store; edits under ui/ trigger a live reload")
            print("   in the dashboard within ~1s (picked up by the gateway watcher).")
            if sys.platform == "win32":
                # A directory symlink on Windows needs Developer Mode or an
                # elevated shell; a junction needs neither.
                from kiro_crew.apps.manager import apps_dir

                ui_path = apps_dir() / args.name / "ui"
                print("   Tip: link the installed ui/ to your source tree for zero-copy edits.")
                print("   On Windows use a directory junction (no admin needed), from cmd:")
                print(f'     ren "{ui_path}" ui.bak')
                print(f'     mklink /J "{ui_path}" "<source>\\ui"')
                print(f"     kirocrew app dev {args.name} --confirm-out-of-install-root")
                print("   The installed ui/ is kept as ui.bak. The last step binds the dev")
                print("   grant to the link target. The junction target must be a")
                print("   local absolute path. A directory symlink there needs")
                print("   Developer Mode or an elevated shell.")
            else:
                print("   Tip: symlink the installed ui/ to your source tree for zero-copy edits.")
            print(f"   Turn off with: kirocrew app dev {args.name} --off")
        else:
            print(f"✅ {args.name} dev mode off (normal caching restored)")

    elif action == "startup":
        from kiro_crew.apps.startup_modules import set_approval

        approve = not getattr(args, "revoke", False)
        startup_result = set_approval(args.name, approve)
        if "error" in startup_result:
            print(f"❌ {startup_result['error']}", file=sys.stderr)
            sys.exit(1)
        if not approve:
            print(f"✅ {args.name}: startup approval withdrawn; it stops at each tab's next load")
        elif startup_result["state"] == "admitted":
            print(f"✅ {args.name}: {startup_result['entry']} runs in every dashboard tab")
            print("   from each tab's next load. Withdraw with:")
            print(f"   kirocrew app startup {args.name} --revoke")
        else:
            # Approved, but something else keeps it from running; say what.
            print(
                f"⚠️  {args.name}: approved, but {startup_result['state']}: "
                f"{startup_result['reason']}"
            )

    elif action == "info":
        info = get_app(args.name)
        if not info:
            print(f"App '{args.name}' is not installed.", file=sys.stderr)
            sys.exit(1)

        print(json.dumps(info, indent=2))

    elif action == "init":
        output = Path(args.dir).expanduser().resolve()
        include_backend = getattr(args, "backend", False)
        include_ui = getattr(args, "ui", False)
        include_cron = getattr(args, "cron", False)
        try:
            app_dir = scaffold_app(
                output,
                args.name,
                include_backend=include_backend,
                include_ui=include_ui,
                include_cron=include_cron,
            )
        except ValueError as exc:
            # scaffold_app raises when a write path escapes the app directory
            # (traversal in the name, a symlink in the tree). Match the clean
            # error contract of the sibling app actions, not a raw traceback.
            print(f"❌ {exc}", file=sys.stderr)
            sys.exit(1)
        except OSError as exc:
            # A --dir that is a file, or one this user cannot write to.
            print(
                f"❌ cannot write {exc.filename or output / args.name}: {exc.strerror or exc}",
                file=sys.stderr,
            )
            sys.exit(1)
        print(f"✅ Scaffolded app: {app_dir}")
        print("   Edit app.json, add agents and skills, then:")
        # Call-time import: the ``cli_commands`` facade does not own this name.
        from kiro_crew.shell_quoting import shell_quoted

        # Quoted, so a folder with a space in its path still pastes as one argument.
        if include_ui:
            if shutil.which("npm") is None:
                print(
                    "   ⚠️  npm is not on PATH. The UI build needs Node.js and npm: "
                    "install Node.js (npm comes with it) from https://nodejs.org"
                )
            # One command per line: Windows PowerShell 5.1 rejects `&&`.
            print(f"   cd {shell_quoted(f'{app_dir}/ui')}")
            print("   npm install")
            print("   npm run build")
        print(f"   kirocrew app install {shell_quoted(str(app_dir))}")

    else:
        # No sub-action (the subparser is not `required`, matching every CLI
        # subparser) or an unknown one: a usage error. Print to stderr and exit
        # 2, the argparse convention, so `kirocrew app && …` stops instead of
        # proceeding on a 0 after a typo.
        print(
            "Usage: kirocrew app {install|list|enable|update|disable|uninstall|info|startup|init}",
            file=sys.stderr,
        )
        sys.exit(2)
