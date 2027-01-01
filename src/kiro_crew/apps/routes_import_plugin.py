"""``POST /api/apps/import-plugin``: a Claude Code or Codex plugin folder installed as an app.

The dashboard's form of ``kirocrew app import --install``, and the first step of a
``plugin.import`` change card. The plugin folder must sit inside the folder the
request names as the chat's (``workspace``), reached through no link
(:func:`kiro_crew.apps.plugin_import_checks.contained_source`). The package is
converted into a fresh temporary folder, the app installed from there, and the
temporary folder removed. The app is installed turned OFF: nothing it brings is
registered and no MCP server it declares starts until the owner turns it on (the
card's last step, or the App Store's switch).

``expected_digest`` is what a card's preview listed: when it is sent and the
conversion now produces another app, nothing is installed (409
``changed_since_preview``). The install digests its copy again and installs nothing
when it is not the converted tree (``install_app``'s ``expected_tree``), and it
approves no permission (``shown_grants={}``): a converted plugin declares none.

A person's action only: the internal secret is refused (``human_only``), and the
owner gate (``app_import``) refuses an app token. A Shared Crew teammate passes it,
as on every route the owner-only table does not list.
"""

from __future__ import annotations

import asyncio
import logging
import re
from functools import partial
from typing import Any

from aiohttp import web

from kiro_crew.apps.manager import app_lifecycle_lock, install_app
from kiro_crew.apps.routes_lifecycle import (
    _announce_app_ui_changed,
    _refuse_while_startup_hook_runs,
    _suspend_app_for_session_approval_reconsent,
)
from kiro_crew.apps.routes_proxy import invalidate_app_secret_cache
from kiro_crew.executors import subprocess_executor
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.apps.routes")

_IMPORT_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
#: The longest folder path the route reads.
_IMPORT_PATH_MAX = 4096


def _import_refusal(code: str, message: str, status: int) -> web.Response:
    return web.json_response({"ok": False, "error": message, "code": code}, status=status)


def _import_fields(body: Any) -> tuple[str, str, str | None, str | None] | web.Response:
    """``(source_path, workspace, name, expected_digest)`` from *body*, or the refusal."""
    if not isinstance(body, dict):
        return _import_refusal("invalid_body", "body must be a JSON object", 400)
    unknown = sorted(set(body) - {"source_path", "workspace", "name", "expected_digest"})
    if unknown:
        return _import_refusal("invalid_body", f"unknown field '{unknown[0][:64]}'", 400)
    values: dict[str, str | None] = {}
    for key in ("source_path", "workspace", "name", "expected_digest"):
        value = body.get(key)
        if value is None and key in ("name", "expected_digest"):
            values[key] = None
            continue
        if (
            not isinstance(value, str)
            or not value
            or len(value) > _IMPORT_PATH_MAX
            or "\x00" in value
        ):
            return _import_refusal("invalid_field", f"'{key}' must be a non-empty string", 400)
        values[key] = value
    digest = values["expected_digest"]
    if digest is not None and not _IMPORT_DIGEST_RE.fullmatch(digest):
        return _import_refusal("invalid_field", "'expected_digest' must be a sha256 hex", 400)
    return (
        str(values["source_path"]),
        str(values["workspace"]),
        values["name"],
        digest,
    )


async def _stage_off_loop(source: str, name: str | None) -> Any:
    """:func:`~kiro_crew.apps.plugin_import_checks.stage` off the loop.

    A request cancelled meanwhile does not stop the conversion's thread; the folder it
    then makes is removed when it finishes.
    """
    from kiro_crew.apps import plugin_import_checks

    converting = asyncio.ensure_future(asyncio.to_thread(plugin_import_checks.stage, source, name))
    try:
        return await asyncio.shield(converting)
    except asyncio.CancelledError:
        converting.add_done_callback(_close_unclaimed_stage)
        raise


def _close_unclaimed_stage(converting: asyncio.Future) -> None:
    if converting.cancelled() or converting.exception() is not None:
        return
    staged = converting.result()
    asyncio.get_running_loop().run_in_executor(None, staged.close)


async def handle_import_plugin(request: web.Request) -> web.Response:
    """POST /api/apps/import-plugin — convert a plugin folder and install it, turned off."""
    # Call-time imports: the ``routes`` facade serves only what its owners bind.
    from kiro_crew import bot_chat_app_tools
    from kiro_crew.apps import card_install_grants
    from kiro_crew.apps.plugin_import import PluginImportError
    from kiro_crew.apps.plugin_import_checks import contained_source
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    if request.get("internal_auth"):
        sel().log_api_access(
            caller="internal", operation="app_import", outcome="denied", error="human_only"
        )
        return _import_refusal("human_only", "importing a plugin is the owner's action", 403)
    denied = await require_owner_dashboard_request(request, "app_import")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except (LookupError, RecursionError, ValueError):
        return _import_refusal("invalid_json", "invalid JSON", 400)
    fields = _import_fields(body)
    if isinstance(fields, web.Response):
        return fields
    source_path, workspace, name, expected_digest = fields
    try:
        source = await asyncio.to_thread(contained_source, source_path, workspace)
        staged = await _stage_off_loop(source, name)
    except PluginImportError as exc:
        sel().log_api_access(
            caller="dashboard", operation="app_import", outcome="denied", error=exc.code
        )
        return _import_refusal(exc.code, exc.message, 400)
    except (OSError, ValueError) as exc:
        return _import_refusal(
            "conversion_failed", f"the plugin could not be read: {type(exc).__name__}", 400
        )
    try:
        app_name = staged.report.app_name
        if expected_digest is not None and expected_digest != staged.digest:
            sel().log_api_access(
                caller="dashboard",
                operation="app_import",
                outcome="denied",
                resources=app_name,
                error="changed_since_preview",
            )
            return _import_refusal(
                "changed_since_preview", "the plugin changed since the card listed it", 409
            )
        async with app_lifecycle_lock(app_name):
            startup_refusal = await _refuse_while_startup_hook_runs(app_name, action="install")
            if startup_refusal is not None:
                return startup_refusal
            result = await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(),
                partial(
                    install_app,
                    str(staged.app_dir),
                    expected_name=app_name,
                    # A converted plugin declares no permission, so it is approved none.
                    shown_grants={},
                    # The temporary folder is writable by any process until the copy.
                    expected_tree=staged.digest,
                ),
            )
            if result.ok or result.record_written:
                invalidate_app_secret_cache(result.name)
            if not result.ok:
                sel().log_api_access(
                    caller="dashboard",
                    operation="app_import",
                    outcome="failed",
                    resources=app_name,
                    error=result.error,
                )
                if result.error_code == card_install_grants.CODE:
                    return _import_refusal(
                        card_install_grants.CODE,
                        "the plugin changed since it was converted; nothing was installed",
                        409,
                    )
                return web.json_response(
                    {
                        "ok": False,
                        "name": result.name,
                        "error": result.error,
                        "code": result.error_code or "install_failed",
                    },
                    status=400,
                )
            # Installed turned off, whatever the record says: the enable step decides.
            await _suspend_app_for_session_approval_reconsent(result.name)
        report = staged.report.to_dict()
    finally:
        await asyncio.to_thread(staged.close)
    sel().log_api_access(
        caller="dashboard", operation="app_import", outcome="completed", resources=result.name
    )
    _announce_app_ui_changed(request, result.name)
    await bot_chat_app_tools.after_app_change(request.app.get("state"))
    return web.json_response({**result.to_dict(), "enabled": False, "report": report}, status=201)


__all__ = ["handle_import_plugin"]
