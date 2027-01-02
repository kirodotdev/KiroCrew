"""App management REST API endpoints for the KiroCrew dashboard.

All endpoints are registered under ``/api/apps`` by the dashboard handler
setup. These are aiohttp-compatible handler functions.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac as _hmac
import importlib
import importlib as _importlib
import json
import logging
import mimetypes
import os
import re
import secrets  # noqa: F401
import stat
import sys
import sys as _sys
import threading
import time
from dataclasses import asdict, dataclass, field  # noqa: F401
from email.utils import formatdate
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
import yarl
from aiohttp import web

import kiro_crew._facade_mirror as _facade_mirror
from kiro_crew import platform_compat
from kiro_crew.apps import official_catalog
from kiro_crew.apps.app_web_origin import _NO_REDIRECTS
from kiro_crew.apps.backend import (
    get_app_backend_port,
    list_app_processes,
    recorded_backend_port,
    start_app_backend,
    stop_app_backend,
    unstopped_backend_port,
)
from kiro_crew.apps.bridges import (
    RegistrationResult,
    app_conversation_keys,
    deregister_app,
    deregister_app_crons_reporting_failures,
    register_app,
    register_app_crons_with_service,
    retire_app_crons_for_reload,
)
from kiro_crew.apps.dependencies import clean_dependencies
from kiro_crew.apps.dependencies import resolve_dependencies as _resolve_deps
from kiro_crew.apps.dependency_ledger import (
    canonical_dep_key,
    classify_and_clean_for_uninstall,
    classify_for_uninstall,
    declared_capability_keys,
    release_dependencies,
)
from kiro_crew.apps.dev_mode import dev_mode_granted_root, is_dev_mode_cached
from kiro_crew.apps.event_bus import build_broadcast_fn
from kiro_crew.apps.execution import app_execution_denied
from kiro_crew.apps.hooks_integration import (
    get_all_hook_health,
    on_app_enable,
    stop_retained_startup_hooks,
)

# Aliased to keep `routes._run_lifecycle_script` patchable, which several tests rely on.
from kiro_crew.apps.lifecycle_scripts import run_lifecycle_script as _run_lifecycle_script
from kiro_crew.apps.manager import (
    _credential_free_source_metadata,
    app_enabled_state,
    app_lifecycle_lock,
    apps_dir,
    disable_app,
    enable_app,
    get_app,
    get_app_manifest,
    install_app,
    is_app_enabled,
    list_apps,
    refresh_app_config_keys,
    register_external_app,
    resolve_mcp_backend_url,
    revoke_agent_tools,
    trust_grant_removal_blocked,
    uninstall_app,
    update_app,
)
from kiro_crew.apps.manifest import Dependencies, PlatformConfig, app_endpoint_allowed
from kiro_crew.apps.manifest_agent_tools import MAX_AGENT_TOOLS_PER_APP  # noqa: F401
from kiro_crew.apps.market_source import LISTING_REF_RE  # noqa: F401
from kiro_crew.apps.marketplace_install import (  # noqa: F401
    MarketInstallError,
    PreparedInstall,
    complete_market_install,
    market_staging_root,
    prepare_market_install,
)
from kiro_crew.apps.official_category_order import forget_cache as forget_category_order_cache
from kiro_crew.apps.official_category_order import load_category_order
from kiro_crew.apps.official_editorial import forget_cache as forget_editorial_cache
from kiro_crew.apps.official_editorial import load_sections
from kiro_crew.apps.official_usage_scores import forget_cache as forget_usage_scores_cache
from kiro_crew.apps.official_usage_scores import load_usage_scores
from kiro_crew.apps.proxy_auth import (
    PRINCIPAL_AGENT_TOOL,
    PRINCIPAL_APP_TOKEN,
    PRINCIPAL_NONE,
    PRINCIPAL_OWNER_SESSION,
    PROXY_PRINCIPAL_HEADER,
    sign_proxy_principal_claim,
    signed_proxy_headers,
)
from kiro_crew.apps.registry import (
    _ART_IMAGE_EXTENSIONS,
    _ART_MANIFEST_FIELDS,
    _ART_MANIFEST_LIST_FIELDS,
    _ART_MAX_BYTES,
    _REGISTRY_TRUST_TIERS,
    _SAFE_PATH_RE,
    _TRUST_INDEX,
    _TRUST_OWNER,
    _blob_cache_dir,
    _blob_cache_key,
    _context_clone_sandbox_mode,
    _effective_registries,
    _entry_git_url,
    _external_registry_fetch_status,
    _git_fetch_branch,
    _git_target_is_unsupported,
    _git_url_host,
    _loggable_git_transport_output,
    _manifest_shell_platform_refusal,
    _owner_designated_repo_target,
    _pinned_registries,
    _public_registry_name,
    _registry_identity_key,
    _registry_trust_tier_of,
    _repo_key_owner_count,
    _same_git_target,
    _sel_credential_grant,
    _strip_git_target_userinfo,
    anonymous_git_env,
    get_registry_app_by_repo,
    get_server_platform,
    git_unavailable_refusal,
    install_from_registry,
    is_registry_source,
    known_registry_repos,
    list_catalog_apps,
    list_registry,
    minimal_env,
    registry_name_from_source,
    resolve_installed_trust_repository,
)
from kiro_crew.apps.registry_pipeline.checkout import _HOOKS_NEUTRALIZER_ARGV
from kiro_crew.apps.registry_pipeline.subprocess_env import _proxy_env_has_credentials
from kiro_crew.apps.routes_art import handle_app_art_file, handle_blob_proxy
from kiro_crew.apps.routes_bot_grants import handle_bot_grants
from kiro_crew.apps.routes_enable import handle_disable_app, handle_enable_app, handle_open_app
from kiro_crew.apps.routes_import_plugin import handle_import_plugin
from kiro_crew.apps.routes_install import (
    apply_app_update,
    handle_install_app,
    handle_register_external,
    handle_update_app,
)
from kiro_crew.apps.routes_kiro import register_kiro_call_routes
from kiro_crew.apps.routes_listing import (
    handle_app_config,
    handle_get_app,
    handle_get_manifest,
    handle_list_apps,
    handle_publish_providers,
)
from kiro_crew.apps.routes_market_install import register_market_install_routes
from kiro_crew.apps.routes_market_registry import register_market_registry_routes
from kiro_crew.apps.routes_proxy import handle_app_api_proxy
from kiro_crew.apps.routes_registry import (
    handle_app_store_search,
    handle_registries,
    handle_registries_refresh,
    handle_registry,
    handle_registry_install,
    handle_registry_install_stream,
    handle_registry_refresh,
)
from kiro_crew.apps.routes_static import handle_app_dev_mode, handle_app_ui_file
from kiro_crew.apps.routes_uninstall import (
    handle_migrate_cleanup,
    handle_uninstall_app,
    handle_uninstall_preview,
)
from kiro_crew.apps.spawn_sdk import build_spawn_impl
from kiro_crew.apps.teardown import forget_app_hooks, teardown_app_runtime
from kiro_crew.apps.update_notify import (
    deliver_app_update_notes,
    prepare_app_update_notes,
    resolve_app_update_notes,
)
from kiro_crew.apps.update_status import attach_update, attach_updates
from kiro_crew.apps.version import check_min_version as _check_min_version_str
from kiro_crew.config.loader import (
    ConfigReadError,
    KiroCrewConfig,
    config_path,
    update_config_locked,
)
from kiro_crew.cron import CronStoreBusy, CronStoreUnreadable
from kiro_crew.dashboard.conditional_get import conditional_response, is_not_modified
from kiro_crew.executors import subprocess_executor
from kiro_crew.pinned_fs import (
    PinnedPathRefusal,
    fd_real_path,
    is_reparse_point,
    open_in_pinned_parent,
    supports_pinned_walk,
)
from kiro_crew.platform import redact_via_context  # noqa: F401
from kiro_crew.publish_governance import DEPLOY_WEB_PROVIDER_ID, publish_denied_reason
from kiro_crew.sandbox import (
    app_backend_secret_mask_targets,
    cgroup_scope_argv,
    create_subprocess_limited,
    scrub_env,
    wrap_argv,
    wrap_argv_async,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)


def register_app_routes(app: web.Application) -> None:
    """Register all app management routes on an aiohttp Application."""

    async def _start_proxy_session(app: web.Application) -> None:
        # No auto-decompress: the relay copies the backend's Content-Encoding and
        # Content-Length, so the body must stay the bytes those headers describe.
        # No cookie jar: a relayed answer's cookies belong to the browser that asked,
        # never to the next request this shared session makes for anyone else.
        # No redirects: the WebSocket relay dials through this session and
        # ws_connect cannot turn redirects off itself.
        app["_proxy_session"] = aiohttp.ClientSession(
            auto_decompress=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[_NO_REDIRECTS],
        )

    async def _close_proxy_session(app: web.Application) -> None:
        session = app.get("_proxy_session")
        if session and not session.closed:
            await session.close()

    app.on_startup.append(_start_proxy_session)
    app.on_cleanup.append(_close_proxy_session)

    app.router.add_get("/api/apps", handle_list_apps)
    app.router.add_get("/api/publish-providers", handle_publish_providers)
    app.router.add_get("/api/apps/registry", handle_registry)
    app.router.add_get("/api/apps/registries", handle_registries)
    app.router.add_put("/api/apps/registries", handle_registries)
    app.router.add_post("/api/apps/registries/refresh", handle_registries_refresh)
    app.router.add_get("/api/apps/blob", handle_blob_proxy)
    # Outside /api/apps/ on purpose: _app_owns_path would grant an app named
    # `registry` implicit ownership of /api/apps/registry/* -- see the
    # handler's docstring.
    app.router.add_post("/api/app-store/refresh", handle_registry_refresh)
    app.router.add_get("/api/app-store/search", handle_app_store_search)
    app.router.add_post("/api/apps/registry/install", handle_registry_install)
    app.router.add_post("/api/apps/registry/install-stream", handle_registry_install_stream)
    app.router.add_post("/api/apps/install", handle_install_app)
    # A Claude Code or Codex plugin folder from the chat's folder, installed turned off.
    app.router.add_post("/api/apps/import-plugin", handle_import_plugin)
    # Kiro Space install: prepare, then confirm. Registered before the
    # `/api/apps/{name}` catch-all; `market` is a reserved first segment.
    register_market_install_routes(app)
    # Kiro Space stores as App Store sources, and the install routes' factory.
    register_market_registry_routes(app)
    app.router.add_post("/api/apps/register", handle_register_external)
    app.router.add_get("/api/apps/{name}", handle_get_app)
    app.router.add_get("/api/apps/{name}/manifest", handle_get_manifest)
    app.router.add_get("/api/apps/{name}/config", handle_app_config)
    app.router.add_put("/api/apps/{name}/config", handle_app_config)
    app.router.add_get("/api/apps/{name}/uninstall/preview", handle_uninstall_preview)
    app.router.add_post("/api/apps/{name}/uninstall", handle_uninstall_app)
    app.router.add_post("/api/apps/{name}/update", handle_update_app)
    app.router.add_post("/api/apps/{name}/enable", handle_enable_app)
    app.router.add_post("/api/apps/{name}/disable", handle_disable_app)
    app.router.add_post("/api/apps/{name}/open", handle_open_app)
    app.router.add_post("/api/apps/{name}/dev", handle_app_dev_mode)
    app.router.add_get("/api/apps/{name}/bot-grants", handle_bot_grants)
    app.router.add_put("/api/apps/{name}/bot-grants", handle_bot_grants)
    # An app's calls to its approved Kiro operations (`permissions.kiroOperations`).
    register_kiro_call_routes(app)
    # An app's calls to its approved Connection tools (`permissions.connectionCalls`).
    from kiro_crew.apps.connection_call_routes import register_connection_call_routes

    register_connection_call_routes(app)
    # An app's delete of an artifact its own token created.
    from kiro_crew.apps.own_artifacts_routes import register_own_artifact_routes

    register_own_artifact_routes(app)
    # The owner's edits of the pages the app's own agent may browse.
    from kiro_crew.apps.browser_sites_routes import register_browser_sites_routes

    register_browser_sites_routes(app)
    # The owner turning off one watch recipe's run-by-itself yes.
    from kiro_crew.apps.browser_recipes_routes import register_browser_recipes_routes

    register_browser_recipes_routes(app)
    # The owner's read and save of the ceiling files an app declares (``ownerCeilings``).
    from kiro_crew.apps.owner_ceilings_routes import register_owner_ceiling_routes

    register_owner_ceiling_routes(app)
    app.router.add_delete("/api/apps/{name}/migrate-cleanup", handle_migrate_cleanup)
    app.router.add_get("/apps/{name}/ui/{path:.*}", handle_app_ui_file)
    app.router.add_get("/apps/{name}/art/{path:.*}", handle_app_art_file)
    # Reverse proxy: dashboard app UI → app backend (same-origin, avoids CORS)
    app.router.add_route("*", "/apps/{name}/api/{path:.*}", handle_app_api_proxy)
    # App frames (every frame-backed point): the sandboxed document, its mint and its fetch.
    from kiro_crew.apps.app_frame import register_app_frame_routes

    register_app_frame_routes(app)


# This module keeps only the route table. It is the facade of the app management route
# owners: every name is reached through it as ``kiro_crew.apps.routes.<name>``, a read is served by
# the owner that binds the name, and a write -- ``monkeypatch.setattr``, ``mock.patch``
# -- reaches every owner holding it (:mod:`kiro_crew._facade_mirror`). Owners never
# import this module, and each imports only the owners listed before it in ``_OWNERS``.
# New work goes to the owner of its responsibility:
#
#   ``routes_lifecycle`` -- Steps install, update, uninstall, enable and disable share.
#   ``routes_proxy`` -- The reverse proxy from an app's UI to its backend, and its secret cache.
#   ``routes_static`` -- An installed app's UI bundle and the dev-mode toggle.
#   ``routes_art`` -- The installed-art route, and the git blob proxy with its validators.
#   ``routes_listing`` -- The app list, one app, its manifest and config, the publish providers.
#   ``routes_bot_grants`` -- The Bots the owner ticked for an app (``permissions.bots``).
#   ``routes_kiro`` -- An app's calls to its approved Kiro operations (``permissions.kiroOperations``).
#   ``routes_install`` -- Installing from a local path, updating, and registering an external app.
#   ``routes_import_plugin`` -- A plugin folder from the chat's folder, converted and installed off.
#   ``routes_market_install`` -- Installing an app from Kiro Space: prepare, then confirm.
#   ``routes_market_registry`` -- Kiro Space stores as sources: add, sign in, list, one listing.
#   ``routes_uninstall`` -- The uninstall, its preview and cron retry, and migrated-app cleanup.
#   ``routes_enable`` -- Enable, disable and open an installed app.
#   ``routes_registry`` -- Browsing, refreshing and installing from the registry; its configured sources.
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.apps.routes_lifecycle",
    "kiro_crew.apps.routes_proxy",
    "kiro_crew.apps.routes_static",
    "kiro_crew.apps.routes_art",
    "kiro_crew.apps.routes_listing",
    "kiro_crew.apps.routes_bot_grants",
    "kiro_crew.apps.routes_kiro",
    "kiro_crew.apps.routes_install",
    "kiro_crew.apps.routes_import_plugin",
    "kiro_crew.apps.routes_market_install",
    "kiro_crew.apps.routes_market_registry",
    "kiro_crew.apps.routes_uninstall",
    "kiro_crew.apps.routes_enable",
    "kiro_crew.apps.routes_registry",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.apps import boot_start, permissions_waiting_note  # noqa: F401
    from kiro_crew.apps.app_call_callers import app_call_caller, is_host_owner  # noqa: F401
    from kiro_crew.apps.bot_grant_store import MAX_BOT_GRANTS  # noqa: F401
    from kiro_crew.apps.bot_grants import app_granted_bots, set_app_granted_bots  # noqa: F401
    from kiro_crew.apps.bridges import (  # noqa: F401
        _prune_stale_app_resources,
        _registration_source,
    )
    from kiro_crew.apps.host_exec_grants import (  # noqa: F401
        host_exec_granted,
    )
    from kiro_crew.apps.kiro_calls import (  # noqa: F401
        MAX_REQUEST_BYTES,
        KiroCallError,
        audit_kiro_call,
        call_kiro_operation,
        parse_json_body,
    )
    from kiro_crew.apps.kiro_operations import MAX_KIRO_OPERATIONS  # noqa: F401
    from kiro_crew.apps.market_registries import (  # noqa: F401
        MAX_ADDED,
        NEEDS_SIGN_IN,
        NO_ACCESS,
        SIGNED_IN,
        added_ids_from,
        fetch_listings,
        install_store,
        installed_by_name,
        listing_row,
        make_market_client_factory,
        normalize_status,
        offered,
        provider_of,
        require_usable_registry,
        sign_in_view,
        write_added_ids,
    )
    from kiro_crew.apps.point_grants import point_grant_families  # noqa: F401
    from kiro_crew.apps.registry_pipeline.checkout import (  # noqa: F401
        _local_checkout,
        _mkdtemp_settled,
        _transfer_env,
        _trusted_git,
    )
    from kiro_crew.apps.registry_pipeline.gh_credential import (  # noqa: F401
        _gh_access,
        _github_https_repo,
        _private_github_shaped,
    )
    from kiro_crew.apps.registry_pipeline.subprocess_env import transfer_home  # noqa: F401
    from kiro_crew.apps.routes_art import (  # noqa: F401
        _BLOB_FETCH_SEMAPHORE,
        _BLOB_FETCH_TIMEOUT,
        _SAFE_HTTPS_URL_RE,
        _SAFE_REF_RE,
        _SAFE_REPO_RE,
        _SAFE_SCP_URL_RE,
        _SAFE_SSH_URL_RE,
        _declared_art_paths,
        _fetch_git_blob,
        _is_safe_repo_identifier,
        _read_declared_art,
        _touch_served_blob,
    )
    from kiro_crew.apps.routes_bot_grants import _not_installed, _view  # noqa: F401
    from kiro_crew.apps.routes_enable import (  # noqa: F401
        _APP_STATE_BOOT,
        _APP_STATE_SEQ_LOCK,
        _BUILTIN_SERVICE_APPS,
        _OPEN_COMMAND_DESKTOP_ENV_KEYS,
        MAX_AGENT_TOOLS_REVOKE,
        _announce_app_state,
        _announce_app_state_to,
        _app_state_last_seq,
        _end_turned_off_app_views,
        _next_app_state_seq,
        _notify_builtin_service,
        _revoke_agent_tools,
        _stop_crew_api_turns,
        _sync_builtin_config,
    )
    from kiro_crew.apps.routes_import_plugin import (  # noqa: F401
        _IMPORT_DIGEST_RE,
        _IMPORT_PATH_MAX,
        _close_unclaimed_stage,
        _import_fields,
        _import_refusal,
        _stage_off_loop,
    )
    from kiro_crew.apps.routes_install import (  # noqa: F401
        _locked_preflight,
        _resync_app_crons_after_update,
        _startup_refusal_body,
        _update_app,
        _update_from_path,
        _update_from_registry,
    )
    from kiro_crew.apps.routes_kiro import (  # noqa: F401
        _KIRO_READ_CHUNK,
        _is_host_owner,
        _kiro_error,
        _read_kiro_body,
        handle_kiro_call,
        kiro_caller,
        kiro_consent_refusal,
    )
    from kiro_crew.apps.routes_lifecycle import (  # noqa: F401
        _announce_app_ui_changed,
        _announce_app_ui_changed_to,
        _app_may_enable_after_install,
        _app_may_run_after_install,
        _awaits_consent,
        _backend_platform_refusal,
        _check_min_version,
        _client_install_manifest,
        _deregister_app_off_loop,
        _deregister_app_that_may_not_run,
        _get_app_or_refuse,
        _note_on_enable_failed_after_update,
        _note_on_enable_failed_after_update_to,
        _prune_dropped_resources,
        _read_app_record,
        _record_damaged_error,
        _record_damaged_refusal,
        _redact_warning,
        _refuse_while_startup_hook_runs,
        _register_app_off_loop,
        _reinstall_from_registry,
        _rerun_on_enable_after_update,
        _rerun_on_enable_after_update_to,
        _restore_app_after_failed_update,
        _run_on_enable_script,
        _start_backend_after_install,
        _stop_backend_and_observe,
        _suspend_app_for_session_approval_reconsent,
        _unregister_notification_channels,
    )
    from kiro_crew.apps.routes_listing import (  # noqa: F401
        APP_RELEASED_CODE,
        _installed_app_detail,
        _listed_apps_with_trust,
        _provider_is_configured,
        _read_config_bytes,
        _stamp_installed_trust_repository,
        collect_publish_providers,
    )
    from kiro_crew.apps.routes_market_install import (  # noqa: F401
        _STAGING_ID_RE,
        MARKET_ACCOUNT_KEY,
        MARKET_CLIENT_FACTORY_KEY,
        MARKET_STAGING_KEY,
        MARKET_STORE_KEY,
        MAX_METADATA_BYTES,
        MAX_PENDING,
        STAGING_TTL_SECONDS,
        MarketStagingRegistry,
        _discard_off_loop,
        _Entry,
        _error,
        _metadata_bytes,
        _not_configured,
        _now,
        _read_body,
        _refuse_if_store_or_account_changed,
        _registry,
        _under_staging_root,
        handle_market_install_confirm,
        handle_market_install_prepare,
    )
    from kiro_crew.apps.routes_market_registry import (  # noqa: F401
        _install_account,
        _install_store_id,
        _store_added_ids,
        _store_audit,
        _store_begin,
        _store_client,
        _store_error,
        _store_gate,
        _store_installed,
        _store_off_loop,
        _store_read_failed,
        _store_sign,
        _store_status,
        _store_still,
        _store_unavailable,
        _store_usable,
        handle_market_listing,
        handle_market_listings,
        handle_market_registries_get,
        handle_market_registries_put,
        handle_market_registry_signin,
        handle_market_registry_signout,
        register_market_client_factory,
    )
    from kiro_crew.apps.routes_proxy import (  # noqa: F401
        _PROXY_HOP_HEADERS,
        _PROXY_IDLE_TIMEOUT,
        _PROXY_RESPONSE_DROPPED,
        _PROXY_STRIP_HEADERS,
        _PROXY_STRIP_QUERY_PARAMS,
        _PROXY_TIMEOUT,
        APP_RESPONSE_HEADERS_DROPPED,
        _app_secret_cache,
        _app_secret_generation,
        _app_secret_lock,
        _end_relay_midbody,
        _forwarded_query,
        _get_app_secret,
        _is_event_stream,
        _is_memory_provider_route,
        _proxy_principal,
        _proxy_refusal,
        _resolve_app_backend_url,
        invalidate_app_secret_cache,
    )
    from kiro_crew.apps.routes_registry import (  # noqa: F401
        _STORE_SEARCH_DEFAULT,
        _STORE_SEARCH_FIELDS,
        _STORE_SEARCH_MAX,
        _STORE_SEARCH_TEXT_MAX,
        _STORE_SEARCH_USE_CASES_MAX,
        _announce_app_updates,
        _clip_store_value,
        _derive_registry_name,
        _discover_shows,
        _held_mcp_servers,
        _hidden_builtin_names,
        _reach_bot_chats,
        _reach_open_chats,
        _registry_fetch_failures,
        _resolve_app_update_notes,
        _store_row_words,
        _store_search_words,
        _write_registries_config,
        agent_tools_consent,
        search_store_rows,
    )
    from kiro_crew.apps.routes_static import (  # noqa: F401
        _ALLOWED_EXTENSIONS,
        _CONTENT_TYPES,
        _GZIP_EXTENSIONS,
        _GZIP_LEVEL,
        _GZIP_MIN_BYTES,
        _UI_MAX_BYTES,
        _UI_STREAM_CHUNK,
        _UI_STREAM_SEMAPHORE,
        _UI_STREAM_TIMEOUT_DEFAULT,
        _accepts_gzip,
        _open_ui_file,
        _ui_stream_timeout_secs,
        served_ui_bytes,
    )
    from kiro_crew.apps.routes_uninstall import (  # noqa: F401
        _CRON_CLEANUP_ATTEMPTS,
        _CRON_CLEANUP_BACKOFF_SECS,
        _deregister_crons_with_retry,
        _InProcessRequest,
        _leave_attached_hosts,
        _run_uninstall,
        _run_uninstall_fenced,
        uninstall_app_in_process,
    )
    from kiro_crew.apps.startup_modules import (  # noqa: F401
        MODULE_SUFFIXES,
        approved_module,
    )
    from kiro_crew.apps.teardown import (  # noqa: F401
        stop_app_hooks_for_uninstall,
    )
    from kiro_crew.user_json import (  # noqa: F401
        loads_user_json,
    )
