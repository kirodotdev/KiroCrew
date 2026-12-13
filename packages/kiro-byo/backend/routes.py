"""KiroCrew App routes for Kiro BYO.

The app page is the preferred provider/API-key configuration surface.  Secrets
stay in the OS credential store; the routes only expose configured/missing
state. Optional legacy-style Crew integration is explicit, source-audited,
and transactionally reversible; unverified host variants refuse to install.
"""
from __future__ import annotations

import asyncio
import os
import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from aiohttp import web
from .status_cache import StatusCache, state_revision
from kiro_crew.apps.route_registry import AppRoute

# Gateway startup must only register route definitions.  It must not import the
# provider catalogue, credentials, Crew patch manager or telemetry store.  Those
# dependencies are loaded on the first BYO request, outside the gateway event loop.
_runtime_dependencies_loaded = False
_preview_dependencies_loaded = False
_runtime_dependencies_lock = threading.Lock()
_preview_dependencies_lock = threading.Lock()
if TYPE_CHECKING:
    from ._runtime_dependencies import (
        ConfigError, CredentialStoreError, DiscoveryError, DurableRunStore,
        IntegrationError, RuntimeTraceStore, TurnTelemetryStore, account_statuses,
        advertised_native_tool_names, backend_id, background_execution_snapshot, build_overview_snapshot,
        build_routing_dashboard, capability_report, check_deployment_capability, check_member_sync,
        clear_provider_configuration, clear_record_history, full_clear_timestamp, crew_schedule_status_view, configure_provider, conformance_report,
        default_credential_store, delete_provider, error_code, explicit_background_model, inspect_provider_model_inventory,
        install_from_app, integration_status, linkage_change_plan, linkage_snapshot,
        list_provider_presets, list_providers, read_status_catalog, load_config, load_mode_registry,
        locale_messages, migrate_legacy_data, migrate_plaintext_credentials, mode_settings,
        model_capability_vocabulary, model_pin_allowed, normalize_ui_language, parse_type_selection,
        probe_observations, summarize_probe_evidence, probe_provider_connection, quick_integration_status, reasoning_language_settings,
        records_snapshot, refresh_provider_models, response_language_settings, role_pin,
        running_crew, set_mode_pack, set_mode_selection, set_model_capability_override,
        set_model_thinking_preference, set_model_display_name, reorder_provider_models, set_provider_model_visibility, set_reasoning_language_preference, set_response_language_preference,
        set_ui_language_preference, type_selection_id, ui_language_settings, uninstall_from_app,
        update_provider_credential, use_app_home, work_trace_snapshot,
    )


# Only these legacy public route exports may trigger request-time dependency loading.
# Unknown attributes can be inspected by the Crew Gateway and must not cause
# a full provider/credential import as a side effect of hasattr/getattr.
_RUNTIME_PUBLIC_EXPORTS = frozenset(
    (
        'ConfigError CredentialStoreError DiscoveryError DurableRunStore IntegrationError '
        'RuntimeTraceStore TurnTelemetryStore account_statuses advertised_native_tool_names backend_id '
        'background_execution_snapshot build_overview_snapshot build_routing_dashboard '
        'capability_report check_deployment_capability check_member_sync clear_provider_configuration '
        'clear_record_history configure_provider conformance_report crew_schedule_status_view '
        'default_credential_store delete_provider error_code explicit_background_model full_clear_timestamp '
        'inspect_provider_model_inventory install_from_app integration_status linkage_change_plan '
        'linkage_snapshot list_provider_presets list_providers read_status_catalog load_config load_mode_registry '
        'locale_messages migrate_legacy_data migrate_plaintext_credentials mode_settings '
        'model_capability_vocabulary model_pin_allowed normalize_ui_language parse_type_selection '
        'probe_observations probe_provider_connection quick_integration_status '
        'reasoning_language_settings records_snapshot refresh_provider_models reorder_provider_models '
        'response_language_settings role_pin running_crew set_mode_pack set_mode_selection '
        'set_model_capability_override set_model_display_name set_model_thinking_preference '
        'set_provider_model_visibility set_reasoning_language_preference '
        'set_response_language_preference set_ui_language_preference summarize_probe_evidence '
        'type_selection_id ui_language_settings uninstall_from_app update_provider_credential '
        'use_app_home work_trace_snapshot'
    ).split()
)


def _load_preview_dependencies() -> None:
    """Load only read-only preview exports, never the full app runtime.

    Publish only after the preview module is fully imported. The full loader
    publishes the same exports and may run concurrently.
    """
    global _preview_dependencies_loaded
    if _preview_dependencies_loaded or _runtime_dependencies_loaded:
        return
    with _preview_dependencies_lock:
        if _preview_dependencies_loaded or _runtime_dependencies_loaded:
            return
        from . import _preview_dependencies
        exports = {name: getattr(_preview_dependencies, name)
                   for name in _preview_dependencies.PREVIEW_EXPORTS}
        globals().update(exports)
        _preview_dependencies_loaded = True


def _load_runtime_dependencies() -> None:
    global _runtime_dependencies_loaded, _preview_dependencies_loaded
    if _runtime_dependencies_loaded:
        return
    with _runtime_dependencies_lock:
        if _runtime_dependencies_loaded:
            return
        from . import _runtime_dependencies

        # Validate the full export contract before publishing any names.
        # Never inject future helper imports into this module's namespace.
        exports = {name: getattr(_runtime_dependencies, name)
                   for name in _RUNTIME_PUBLIC_EXPORTS}
        globals().update(exports)
        _preview_dependencies_loaded = True
        _runtime_dependencies_loaded = True


def __getattr__(name: str) -> Any:
    """Compatibility for existing host checks and tests accessing route exports."""
    if name in _RUNTIME_PUBLIC_EXPORTS:
        _load_runtime_dependencies()
        if name in globals():
            return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


APP_ROOT = Path(__file__).resolve().parent.parent

# Pure in-memory cache, filled only after a user requests /status. The Crew
# Gateway startup remains lazy; writes invalidate both in-flight and stored reads.
_STATUS_CACHE = StatusCache(ttl=20.0, max_homes=8)
# Concurrent UI mounts previously all missed the short-lived cache and each
# repeated the installed runtime fingerprint, credential catalogue, and host
# checks. Only serialize cold /status builds; mutations still invalidate the
# revision and all actual host/security validations remain mandatory.
_STATUS_COLD_LOCK = asyncio.Lock()
# A bounded early projection unlocks provider/model and seven-form navigation
# while the slow installed host fingerprint continues in the authoritative
# /status request.  It does not claim host readiness or authorization.
_STATUS_PREVIEW_CACHE = StatusCache(ttl=10.0, max_homes=8)
_STATUS_PREVIEW_LOCK = asyncio.Lock()

from .record_cache import RecordResponseCache
_RECORDS_RESPONSE_CACHE = RecordResponseCache(ttl=10.0, max_homes=4, max_payload_bytes=4 * 1024 * 1024)
_RECORDS_COLD_LOCK = asyncio.Lock()


def _version() -> str:
    try:
        return (APP_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"




def _app_build_id() -> str:
    import json
    try:
        return str(json.loads((APP_ROOT / "BUILD_INFO.json").read_text(encoding="utf-8")).get("build_id") or _version())
    except (OSError, ValueError, TypeError, AttributeError):
        return _version()


def _sha256_file(path: Path) -> str:
    import hashlib

    try:
        return hashlib.sha256(path.read_bytes()).hexdigest().lower()
    except OSError:
        return ""


def _deployment_info() -> dict[str, Any]:
    """Describe the exact App bundle serving this backend/UI.

    Kiro BYO intentionally has two different installed surfaces: the KiroCrew
    App bundle (backend + Web UI) and the copied ACP runtime in Python
    site-packages.  Exposing the App root and UI fingerprint makes stale-copy
    problems diagnosable without guessing which local checkout KiroCrew loaded.
    """
    ui_entry = APP_ROOT / "ui" / "index.mjs"
    return {
        "app_root": str(APP_ROOT),
        "ui_entry": str(ui_entry),
        "ui_sha256": _sha256_file(ui_entry),
    }

def _data_dir(ctx: Any) -> Path:
    raw = getattr(ctx, "data_dir", None)
    if raw:
        return Path(raw).expanduser().resolve()
    return (APP_ROOT / "data" / "app").resolve()



_prepared_data_homes: set[Path] = set()
_app_state_lock = threading.Lock()


def _ensure_app_state(ctx: Any) -> Path:
    """Prepare BYO data once per home, never during gateway route registration.

    The legacy import may involve a large on-disk session archive and Windows
    credential APIs. Only the first BYO request needs to initialize it.
    """
    home = _data_dir(ctx)
    if home in _prepared_data_homes:
        return home
    with _app_state_lock:
        if home in _prepared_data_homes:
            return home
        home.mkdir(parents=True, exist_ok=True)
        try:
            _version_, _crew_package, site_packages = running_crew()
            migrate_legacy_data(home, site_packages)
        except IntegrationError:
            pass
        # Removing BYOM must not migrate or rewrite saved provider credentials.
        if _cardinal_module_installed("byom"):
            with use_app_home(home):
                try:
                    migrate_plaintext_credentials(store=default_credential_store())
                except (ConfigError, CredentialStoreError):
                    pass
        _prepared_data_homes.add(home)
    return home


async def _app_home(ctx: Any) -> Path:
    """Run initial legacy migration off the KiroCrew gateway event loop."""
    home = _data_dir(ctx)
    if home in _prepared_data_homes:
        return home
    return await asyncio.to_thread(_ensure_app_state, ctx)


def _native_engine_snapshot(selected_backend: str = "") -> dict[str, Any]:
    """Only describes *this Gateway's* process environment; never certifies ACP.

    Existing patched installations remain explicitly marked as legacy. A
    configured launcher file does not prove that the desktop inherited its env.
    """
    raw = os.environ.get("KIROCREW_KIRO_BIN", "").strip()
    exe = Path(raw) if raw else None
    exists = bool(exe and exe.is_absolute() and exe.is_file() and not exe.is_symlink())
    return {
        "strategy": "kiro-cli-executable-override",
        "host_files_modified_by_this_mode": 0,
        "override_present": bool(raw),
        "override_path": raw,
        "override_executable_exists": exists,
        "kiro_family_selected": selected_backend == "kiro",
        "active_candidate": exists and selected_backend == "kiro",
        "verified_by_session": False,
        "doctor_verified": False,
        "actual_engine": "unverified",
        "evidence_requirement": "doctor + host-correlated ACP initialize/session/new",
        "warning": "This checks the Gateway environment only; ACP/Bot/approvals require live validation.",
    }


def _harness_state() -> dict[str, Any]:
    """Report the configured backend and BYO path, not the spawned ACP child."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig, config_path
        cfg = KiroCrewConfig.load()
        selected = str(getattr(cfg.agent, "acp_backend", "") or "").strip()
        member = str(getattr(cfg.agent, "member_acp_backend", "") or "").strip()
        native = _native_engine_snapshot(selected)
        try:
            local_override = _known_local_agent_override(config_path(), "acp_backend")
            blocker = "config_local_override" if local_override else ""
        except (OSError, ValueError) as exc:
            local_override = None
            blocker = "config_local_unreadable"
        if not native["override_executable_exists"]:
            blocker = blocker or "byo_launcher_missing"
        return {
            "selected_backend": selected or "默认（通常为 KAS）",
            "configured_backend": selected,
            "selected_member_backend": member or "继承 / Crew 默认",
            "configured_member_backend": member,
            "member_follows_if_kiro": member in ("", "kiro"),
            "kiro_byo_selected": native["active_candidate"],
            "native_engine": native,
            "local_backend_override": local_override,
            "switch_blocker": blocker,
            "readable": True,
            "session_backend_verified": False,
        }
    except Exception as exc:  # pragma: no cover - host diagnostic path
        return {"selected_backend": "未知", "configured_backend": None,
                "kiro_byo_selected": False, "native_engine": _native_engine_snapshot(),
                "readable": False, "switch_blocker": "host_config_unavailable",
                "error": type(exc).__name__, "session_backend_verified": False}


def _select_harness_sync(target: str, expected_backend: str) -> dict[str, Any]:
    """Explicit new-session selection via Crew's own config API.

    Changing Crew's user configuration does NOT restart a gateway, switch an
    existing Session, or certify BYO/Bot support. In particular KiroCrew may
    route its kiro-cli choice through KAS on some official builds.
    """
    from .harness_guard import HarnessSelectionError, selected_backend_for, check_selection_preconditions
    from kiro_crew.config.loader import config_path as crew_config_path, update_config_locked

    if not isinstance(target, str) or not isinstance(expected_backend, str):
        raise HarnessSelectionError("引擎选择参数格式错误", "HARNESS_INVALID_INPUT")
    state = _harness_state()
    if not state.get("readable"):
        raise HarnessSelectionError("无法读取 Crew 当前后端配置，已取消操作", "HARNESS_HOST_UNAVAILABLE")
    if state.get("switch_blocker") == "config_local_unreadable":
        raise HarnessSelectionError("无法安全检查 config.local.json，已取消操作", "HARNESS_LOCAL_UNREADABLE")
    try:
        main, _ = _registered_linkage_backends()
    except (ImportError, AttributeError, TypeError, ValueError) as exc:
        raise HarnessSelectionError("无法核验 Crew 后端注册表，本次不更改配置", "HARNESS_REGISTRY_UNAVAILABLE") from exc
    desired = selected_backend_for(
        target, available=main,
        has_byo_executable=bool(state["native_engine"]["override_executable_exists"]),
    )
    current = state["configured_backend"]
    local_override = _known_local_agent_override(crew_config_path(), "acp_backend")
    should_write = check_selection_preconditions(
        expected=expected_backend, effective=current,
        local_override=local_override, desired=desired,
    )
    previous_base: dict[str, Any] = {}
    if should_write:
        # The Crew config lock is the only writer. Compare the BASE value under
        # that lock as well, so a concurrent UI change is not overwritten.
        # An explicit config.local.json shadow was already rejected above.
        def mutate(document: dict) -> dict:
            agent = document.get("agent")
            if not isinstance(agent, dict):
                agent = {}
                document["agent"] = agent
            base = str(agent.get("acp_backend") or "").strip()
            if base != current:
                raise HarnessSelectionError("Crew 配置已被其他操作修改，请刷新后重试", "HARNESS_CONCURRENT_CHANGE")
            previous_base["present"] = "acp_backend" in agent
            previous_base["value"] = agent.get("acp_backend")
            agent["acp_backend"] = desired
            # Deliberately leave member_acp_backend and its host approval policy
            # untouched. A pinned member may stay on a different backend.
            return document

        update_config_locked(crew_config_path(), mutate=mutate)
    after = _harness_state()
    effective = after.get("configured_backend") == desired
    if not effective:
        # Roll back only our own unchanged field, under Crew's configuration
        # lock. Never restore an entire document or overwrite a concurrent edit.
        if should_write and previous_base:
            def restore_if_unchanged(document: dict) -> dict:
                agent = document.get("agent")
                if isinstance(agent, dict) and agent.get("acp_backend") == desired:
                    if previous_base["present"]:
                        agent["acp_backend"] = previous_base["value"]
                    else:
                        agent.pop("acp_backend", None)
                return document
            try:
                update_config_locked(crew_config_path(), mutate=restore_if_unchanged)
            except (OSError, ValueError):
                # The API still fails closed; the operator may need to review
                # its config if the host's own rollback attempt failed.
                raise HarnessSelectionError("更高优先级配置覆盖了选择，且自动恢复失败；请检查 Crew 用户设置。", "HARNESS_ROLLBACK_FAILED")
        raise HarnessSelectionError("Crew 的更高优先级配置覆盖了选择，已恢复本次配置修改；请检查 Crew 设置。", "HARNESS_ROLLED_BACK")
    return {
        "changed": should_write,
        "selection_effective": True,
        "session_backend_verified": False,
        "new_session_required": True,
        "gateway_restart_performed": False,
        "harness": after,
        "warning": "仅更新后续会话的后端选择；当前 ACP/Bot 会话与模型缓存不会被强制迁移。",
    }


def _activate_kiro_byo_harness_sync() -> dict[str, Any]:
    """Compatibility entry point; no longer write first and validate later."""
    state = _harness_state()
    if not state.get("readable") or not isinstance(state.get("configured_backend"), str):
        raise ValueError("无法读取当前 Crew 后端配置")
    return _select_harness_sync("byo", state["configured_backend"])["harness"]



def _ok(payload: Any, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status)


def _err(exc: Exception, status: int = 400) -> web.Response:
    message=str(exc)
    code=getattr(exc, "code", None) or globals().get("error_code", lambda _: None)(message)
    return web.json_response({"error": message, **({"code": code} if code else {})}, status=status)


def _cardinal_module_installed(name: str) -> bool:
    # App is embedded under Crew's package; standalone developer tests use
    # backend.routes. Match the existing app-local runtime namespace.
    if __package__ == "backend":
        from kiro_byo.cardinal_modules.catalog import installed
    else:
        from ..src.kiro_byo.cardinal_modules.catalog import installed
    return installed(name)


def guarded(fn: Callable):
    async def wrapped(request: web.Request, ctx: Any) -> web.Response:
        # The optional provider surface cannot make requests or mutate saved
        # connections when BYOM is physically absent. Core status/preferences remain.
        if fn.__name__ in {"test_provider", "save_provider", "replace_credential", "refresh_models",
                            "inspect_model_catalog", "get_model_probe_observations", "get_model_runtime_evidence",
                            "run_model_capability_probe", "add_provider_models", "update_provider_enabled",
                            "update_model_visibility", "update_model_capability", "update_model_thinking",
                            "update_model_display_name", "reorder_models", "remove_provider"}:
            if not _cardinal_module_installed("byom"):
                return _ok({"error": "Cardinal BYOM module is not installed"}, 409)
        # Every App mutation invalidates on entry AND exit. An in-flight read
        # cannot publish stale state after a write; external edits expire by TTL.
        changing = str(getattr(request, "method", "GET")).upper() not in ("GET", "HEAD", "OPTIONS")
        home = _data_dir(ctx) if changing else None
        if changing:
            _STATUS_CACHE.invalidate(home)
            _STATUS_PREVIEW_CACHE.invalidate(home)
            _RECORDS_RESPONSE_CACHE.invalidate(home)
        try:
            # Avoid an unnecessary thread hop on every warm navigation.
            start_dependencies = time.perf_counter()
            if not _runtime_dependencies_loaded:
                if fn.__name__ == "get_status_preview":
                    if not _preview_dependencies_loaded:
                        await asyncio.to_thread(_load_preview_dependencies)
                elif fn.__name__ not in {"get_locale", "get_records_quick", "get_records_revision", "get_records_dashboard"}:
                    # A read-only Turn preview does not need the full runtime,
                    # OS credentials, or Crew integration migration first.
                    await asyncio.to_thread(_load_runtime_dependencies)
            dependency_ms = max(0.0, (time.perf_counter() - start_dependencies) * 1000.0)
            response = await fn(request, ctx)
            # First Gateway visit may import many modules before /status starts.
            # Keep that time visible without exposing paths, credentials or bodies.
            if getattr(request, "method", "GET").upper() == "GET" and getattr(
                    getattr(request, "rel_url", None), "path", "").endswith(("/status", "/status/preview")):
                value = response.headers.get("Server-Timing", "")
                response.headers["Server-Timing"] = (
                    f"byo_dependencies;dur={dependency_ms:.1f}"
                    + (", " + value if value else "")
                )
            return response
        except (ValueError, web.HTTPBadRequest) as exc:
            return _err(exc, 400)
        except Exception as exc:
            known = tuple(globals()[name] for name in (
                "ConfigError", "CredentialStoreError", "DiscoveryError", "IntegrationError"
            ) if name in globals())
            if known and isinstance(exc, known):
                return _err(exc, 400)
            # Avoid leaking API keys/provider response bodies through the UI.
            logging.getLogger(__name__).error(
                "Kiro BYO App backend failed in %s (%s)", fn.__name__, type(exc).__name__
            )
            return _ok({"error": "Kiro BYO internal error; see local diagnostics"}, 500)
        finally:
            if changing:
                _STATUS_CACHE.invalidate(home)
                _STATUS_PREVIEW_CACHE.invalidate(home)
                # A read-only GET must never evict Record snapshots or bump
                # their in-flight generation. Only mutating requests invalidate.
                _RECORDS_RESPONSE_CACHE.invalidate(home)
    return wrapped


def _attach_execution_status(providers: list[dict], store: Any) -> None:
    """Use one runtime eligibility gate in both /status and /providers.

    The UI's normal model list reads /status. Never promote an unavailable
    runtime projection into a verified/paid execution claim.
    """
    from ..src.kiro_byo.models.model_execution_coverage import model_execution_coverage
    from ..src.kiro_byo.config import load_catalog_config

    # Execution eligibility depends on installed adapters and model metadata,
    # not on API secrets. The catalogue-only path avoids a second round of
    # Windows Credential Manager reads already performed by list_providers.
    try:
        coverage = model_execution_coverage(load_catalog_config())
    except (ConfigError, CredentialStoreError):
        coverage = {}
    for provider in providers:
        for model in provider.get("models", []):
            if model.get("hidden"):
                model["execution"] = {"state": "hidden", "protocols": [], "live_api_verified": False}
            else:
                model["execution"] = coverage.get(
                    (provider["id"], model["id"]),
                    {"state": "unavailable", "protocols": [], "live_api_verified": False},
                )


@guarded
async def get_status_preview(request: web.Request, ctx: Any) -> web.Response:
    """Early, explicitly UNVERIFIED page data; no installed-host audit claim.

    The full /status is still required and is the only authority for Crew
    installation, permissions, security, ACP readiness and dashboard health.
    No background tasks, timers, credential writes or model API requests.
    """
    home = _data_dir(ctx)
    # Reuse the authoritative response if already warm; don't downgrade it.
    final = _STATUS_CACHE.read(home)
    if final is not None:
        return web.Response(body=final, content_type="application/json",
                            headers={"Cache-Control": "no-store", "Server-Timing": 'byo_preview;dur=0;desc="FULL_HIT"'})
    cached = _STATUS_PREVIEW_CACHE.read(home)
    if cached is not None:
        return web.Response(body=cached, content_type="application/json",
                            headers={"Cache-Control": "no-store", "Server-Timing": 'byo_preview;dur=0;desc="HIT"'})
    async with _STATUS_PREVIEW_LOCK:
        t_preview_start = time.perf_counter()
        final = _STATUS_CACHE.read(home)
        if final is not None:
            return web.Response(body=final, content_type="application/json",
                                headers={"Cache-Control": "no-store"})
        cached = _STATUS_PREVIEW_CACHE.read(home)
        if cached is not None:
            return web.Response(body=cached, content_type="application/json",
                                headers={"Cache-Control": "no-store"})
        revision = _STATUS_PREVIEW_CACHE.revision(home)
        # The authoritative /status owns migration. Paint the current App
        # data without waiting on legacy copy or model capability checks.
        t_preview_home = time.perf_counter()
        with use_app_home(home):
            store = default_credential_store() if _cardinal_module_installed("byom") else None
            providers, mode, reasoning, response, language = await asyncio.to_thread(
                read_status_catalog, store=store, verify_credentials=False,
            )
            t_preview_catalog = time.perf_counter()
        from ..src.kiro_byo import mode_plugin_install
        with use_app_home(home):
            mode_plugins = mode_plugin_install.status()
        from ..src.kiro_byo.diagnostics.overview_state import count_enabled_models
        # Unknown host status is NOT false. Avoid an incorrect "please install"
        # prompt while the exact host and ACP verification is still running.
        result = _ok({
            "partial": True, "ready": False, "version": _version(),
            "providers": providers, "provider_count": sum(p.get("enabled") is not False for p in providers),
            "mode": mode, "mode_plugins": mode_plugins,
            "model_capability_vocabulary": model_capability_vocabulary(),
            "reasoning_language": reasoning, "response_language": response,
            "ui_language": language,
            "overview": {"provider_count": sum(p.get("enabled") is not False for p in providers),
                         "model_count": count_enabled_models(providers),
                         "health": {"state": "checking", "label": "Verifying KiroCrew", "tone": "warning"}},
        })
        result.headers["Cache-Control"] = "no-store"
        t_preview_end = time.perf_counter()
        points = (
            ("home", t_preview_home - t_preview_start),
            ("catalog", t_preview_catalog - t_preview_home),
            ("plugins", t_preview_end - t_preview_catalog),
            ("total", t_preview_end - t_preview_start),
        )
        # No paths, model names, token data or credential values are exposed.
        result.headers["Server-Timing"] = ", ".join(
            f"byo_preview_{name};dur={max(0.0, seconds * 1000.0):.1f}"
            for name, seconds in points
        )
        _STATUS_PREVIEW_CACHE.store_if_unchanged(home, revision, result.body)
        return result


def _management_diagnostics_summary():
    from ..src.kiro_byo.accounts.usage import retained_usage_projection
    from ..src.kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    store = TurnTelemetryStore()
    rows = store.recent(store.max_records)
    summary = store.summary(store.max_records, rows=rows)
    summary["usage_summary"] = retained_usage_projection(rows, RuntimeTraceStore().retained_snapshot())["total"]
    return summary


@guarded
async def get_status(request: web.Request, ctx: Any) -> web.Response:
    # The second and subsequent visits can reuse a short-lived read-only
    # projection without scanning providers/telemetry/host again. This does not
    # cache or authorize the mutating 17-seam host integration preflight.
    cache_home = _data_dir(ctx)
    refresh = getattr(request, "query", {}).get("refresh") == "1"
    cached = None if refresh else _STATUS_CACHE.read(cache_home)
    if cached is not None:
        return web.Response(body=cached, content_type="application/json", headers={
            "Server-Timing": 'byo_cache;dur=0;desc="HIT"',
            "Cache-Control": "no-store",
        })
    async with _STATUS_COLD_LOCK:
        # Recheck after acquiring: one cold build serves all concurrent readers.
        cached = None if refresh else _STATUS_CACHE.read(cache_home)
        if cached is not None:
            return web.Response(body=cached, content_type="application/json", headers={
                "Server-Timing": 'byo_cache;dur=0;desc="COALESCED"',
                "Cache-Control": "no-store",
            })
        revision = _STATUS_CACHE.revision(cache_home)
        state_stamp = await asyncio.to_thread(state_revision, cache_home, revision)
        # Server-Timing is visible in DevTools; no user paths or provider names.
        t_start = time.perf_counter()
        home = await _app_home(ctx)
        t_home = time.perf_counter()
        # Both independent host projections can be slow on Windows (especially
        # the installed runtime fingerprint). Start them in parallel with model
        # discovery; only the immutable response waits for all actual evidence.
        # This is request-scoped: no Gateway startup worker, timer or auth cache.
        host_task = asyncio.create_task(asyncio.to_thread(quick_integration_status, APP_ROOT, home))
        harness_task = asyncio.create_task(asyncio.to_thread(_harness_state))
        try:
            with use_app_home(home):
                store = default_credential_store() if _cardinal_module_installed("byom") else None
                # Independent, read-only snapshots can run concurrently. Keep provider
                # eligibility checks after provider discovery, and keep all mutations
                # exclusively in their existing write routes. asyncio.to_thread carries
                # the App-home context to each worker without blocking the Crew loop.
                catalog, diagnostics = await asyncio.gather(
                    asyncio.to_thread(read_status_catalog, store=store),
                    asyncio.to_thread(_management_diagnostics_summary),
                )
                providers, mode, reasoning_language, response_language, ui_language = catalog
                t_catalog = time.perf_counter()
                await asyncio.to_thread(_attach_execution_status, providers, store)
                t_eligibility = time.perf_counter()
            # No host preflight is skipped: the two real results must arrive before
            # the status response can claim installation or active ACP state.
            integ, harness = await asyncio.gather(host_task, harness_task)
        except BaseException:
            # Failed catalogues or cancelled requests must not leave unrelated
            # host projections queued after this request ends. No host write occurs.
            host_task.cancel()
            harness_task.cancel()
            raise
        t_integration = time.perf_counter()
        native = harness["native_engine"]
        from .engine_panel import project_host_and_native_status
        integ = project_host_and_native_status(integ, native, APP_ROOT)
        runtime_capabilities = capability_report()
        native_tools = advertised_native_tool_names()
        overview = build_overview_snapshot(
            version=_version(),
            app_home=str(home),
            credential_backend=store.backend_name if store is not None else "module_not_installed",
            providers=providers,
            runtime_capabilities=runtime_capabilities,
            native_tools=native_tools,
            integration=integ,
            diagnostics=diagnostics,
        )
        from ..src.kiro_byo import mode_plugin_install
        with use_app_home(home):
            mode_plugins = mode_plugin_install.status()
        result = _ok({
            "mode_plugins": mode_plugins,
            "ready": True,
            "version": _version(),
            "state_revision": state_stamp,
            "build_id": _app_build_id(),
            "target_client": "KiroCrew",
            "app_home": str(home),
            "deployment": _deployment_info(),
            "credential_backend": store.backend_name if store is not None else "module_not_installed",
            "providers": providers,
            "model_capability_vocabulary": model_capability_vocabulary(),
            "provider_count": sum(p.get("enabled") is not False for p in providers),
            "mode": mode,
            "reasoning_language": reasoning_language,
            "response_language": response_language,
            "ui_language": ui_language,
            "runtime_capabilities": runtime_capabilities,
            "backend_card": {
                "source": "KiroCrew",
                "note": "KiroCrew Settings → Agent Harness is authoritative for backend parity.",
            },
            "harness": harness,
            "native_engine": native,
            "native_tools": native_tools,
            "integration": integ,
            "diagnostics": diagnostics,
            "overview": overview,
        })
        t_end = time.perf_counter()
        points = (
            ("home", t_home - t_start),
            ("catalog", t_catalog - t_home),
            ("eligibility", t_eligibility - t_catalog),
            ("host", t_integration - t_eligibility),
            ("projection", t_end - t_integration),
            ("total", t_end - t_start),
        )
        result.headers["Server-Timing"] = ", ".join(
            f"byo_{name};dur={max(0.0, seconds * 1000.0):.1f}" for name, seconds in points
        )
        result.headers["Cache-Control"] = "no-store"
        _STATUS_CACHE.store_if_unchanged(cache_home, revision, result.body)
        return result


@guarded
async def get_mode_sync(request: web.Request, ctx: Any) -> web.Response:
    """Read-only comparison of App mode and the host model catalog's source.

    /api/models runs in KiroCrew's agents handler, while the BYO App writes
    ctx.data_dir. Different config roots or an older host patch can therefore
    make the UI show Dyna and the chat picker offer only Tiga. Report evidence
    without touching sessions, secrets, or model selections.
    """
    from ..src.kiro_byo.config import load_catalog_config
    from ..src.kiro_byo.paths import use_app_home as scoped_home

    home = _data_dir(ctx)
    app_path = home / "config" / "providers.json"
    result: dict[str, Any] = {
        "app_config_exists": app_path.is_file(),
        "app_config_sha256": _sha256_file(app_path),
        "app_config_path": str(app_path),
        "host": _harness_state(),
        "app_bundle": _deployment_info(),
        "catalogue_comparison": "unavailable",
    }
    try:
        from kiro_crew.apps.manager import app_dir
        crew_path = app_dir("kiro-byo") / "data" / "config" / "providers.json"
        result["crew_catalog_path"] = str(crew_path)
        result["crew_catalog_exists"] = crew_path.is_file()
        result["crew_catalog_sha256"] = _sha256_file(crew_path)
        result["same_config_file"] = app_path.resolve() == crew_path.resolve()
        with scoped_home(home):
            app_cfg = await asyncio.to_thread(load_catalog_config, app_path)
        with scoped_home(crew_path.parents[1]):
            crew_cfg = await asyncio.to_thread(load_catalog_config, crew_path)
        result["app_mode"] = {
            "pack": str(app_cfg.mode_pack or "").lower(),
            "type": str(app_cfg.mode_type or "").lower(),
            "models_present": bool(app_cfg.models),
        }
        result["crew_catalog_mode"] = {
            "pack": str(crew_cfg.mode_pack or "").lower(),
            "type": str(crew_cfg.mode_type or "").lower(),
            "models_present": bool(crew_cfg.models),
        }
        same = result["app_mode"] == result["crew_catalog_mode"]
        result["catalogue_comparison"] = "match" if same else "mismatch"
        # These are immutable-on-read markers, not a claim that the browser
        # actually loaded this HTML or that its React Query state is current.
        _, _, site_packages = running_crew()
        crew_package = Path(site_packages) / "kiro_crew"
        agents = crew_package / "dashboard" / "handlers" / "agents.py"
        index = crew_package / "static" / "dist" / "index.html"
        agent_source = agents.read_text(encoding="utf-8", errors="replace") if agents.is_file() else ""
        index_source = index.read_text(encoding="utf-8", errors="replace") if index.is_file() else ""
        result["installed_host_patches"] = {
            "byo_catalogue_handler": "async def _kiro_byo_models(" in agent_source,
            "mode_watch_script": "kiro-byo:mode-refresh-attempt:v3" in index_source,
            "dashboard_label_marker": "kiro-byo:crew11-type-labels:v1" in index_source,
        }
    except Exception as exc:
        result["probe_error"] = type(exc).__name__
    return _ok(result)

@guarded
async def get_presets(request: web.Request, ctx: Any) -> web.Response:
    return _ok({"presets": list_provider_presets() if _cardinal_module_installed("byom") else []})


@guarded
async def get_routing_dashboard(request: web.Request, ctx: Any) -> web.Response:
    """Read-only active Mode adaptive-routing observability for the Modes page."""
    home = await _app_home(ctx)
    with use_app_home(home):
        store = default_credential_store()
        config = await asyncio.to_thread(load_config, store)
        payload = await asyncio.to_thread(
            build_routing_dashboard,
            config,
            telemetry=TurnTelemetryStore(),
            trace=RuntimeTraceStore(),
            durable=DurableRunStore(),
            compact=request.query.get("compact") == "1",
        )
    return _ok(payload)


@guarded
async def get_providers(request: web.Request, ctx: Any) -> web.Response:
    if not _cardinal_module_installed("byom"):
        return _ok({"providers": []})
    from ..src.kiro_byo.cardinal.management_composition import ConnectionReadPorts, read_connections
    home = await _app_home(ctx)
    with use_app_home(home):
        if request.query.get("model_metadata") == "1":
            from ..src.kiro_byo.models.model_metadata_sources import public_model_references
            providers, *_ = await asyncio.to_thread(read_status_catalog, verify_credentials=False)
            return _ok(await asyncio.to_thread(public_model_references, providers))
        providers = await asyncio.to_thread(read_connections,
            ConnectionReadPorts(default_credential_store, list_providers), _attach_execution_status)
    return _ok({"providers": providers})

@guarded
async def test_provider(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    home = await _app_home(ctx)
    with use_app_home(home):
        result = await asyncio.to_thread(
            probe_provider_connection,
            auto_detect=body.get("auto_detect", True) is not False,
            allow_inference_probe=body.get("allow_inference_probe") is True,
            base_url=str(body.get("base_url") or ""),
            api_key=str(body.get("api_key") or ""),
            preset_id=str(body.get("preset_id") or "custom"),
            transport=str(body.get("transport") or ""),
        )
    return _ok(result)


@guarded
async def save_provider(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    home = await _app_home(ctx)
    manual_raw = body.get("models") or []
    if isinstance(manual_raw, str):
        manual_models = [part.strip() for part in manual_raw.replace("\n", ",").split(",") if part.strip()]
    elif isinstance(manual_raw, list):
        manual_models = [str(x).strip() for x in manual_raw if str(x).strip()]
    else:
        raise ValueError("models must be an array or comma-separated string")
    with use_app_home(home):
        provider = await asyncio.to_thread(
            configure_provider,
            auto_detect=body.get("auto_detect", True) is not False,
            allow_inference_probe=body.get("allow_inference_probe") is True,
            base_url=str(body.get("base_url") or ""),
            api_key=str(body.get("api_key") or ""),
            provider_name=str(body.get("name") or ""),
            preset_id=str(body.get("preset_id") or "custom"),
            transport=str(body.get("transport") or ""),
            manual_models=manual_models or None,
            instance_id=str(body.get("instance_id") or ""),
            create_new=bool(body.get("create_new", False)),
            store=default_credential_store(),
        )
    return _ok({"provider": provider})


def _provider_id(request: web.Request) -> str:
    value = str(request.match_info.get("provider_id") or "").strip()
    if not value:
        raise ValueError("provider_id is required")
    return value


@guarded
async def replace_credential(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict) or not isinstance(body.get("api_key"), str) or not body.get("api_key"):
        raise ValueError("api_key is required")
    home = await _app_home(ctx)
    with use_app_home(home):
        provider = await asyncio.to_thread(
            update_provider_credential,
            _provider_id(request),
            body["api_key"],
            store=default_credential_store(),
        )
    return _ok({"provider": provider})


@guarded
async def refresh_models(request: web.Request, ctx: Any) -> web.Response:
    home = await _app_home(ctx)
    with use_app_home(home):
        provider = await asyncio.to_thread(
            refresh_provider_models,
            _provider_id(request),
            store=default_credential_store(),
        )
    return _ok({"provider": provider})


@guarded
async def inspect_model_catalog(request: web.Request, ctx: Any) -> web.Response:
    """Opt-in, read-only discovery of all model task types.

    This does not perform completions or alter the model pool routed by Types.
    """
    home = await _app_home(ctx)
    with use_app_home(home):
        inventory = await asyncio.to_thread(
            inspect_provider_model_inventory,
            _provider_id(request),
            store=default_credential_store(),
        )
    return _ok({"inventory": inventory})


@guarded
async def get_model_probe_observations(request: web.Request, ctx: Any) -> web.Response:
    """Historical, sanitized deployment observations; never routing truth."""
    home = await _app_home(ctx)
    model_id = str(request.match_info.get("model_id") or request.query.get("model_id") or "").strip()
    if not model_id:
        raise ValueError("model_id is required")
    with use_app_home(home):
        observations = await asyncio.to_thread(probe_observations, _provider_id(request), model_id,
                                                store=default_credential_store())
        verification = summarize_probe_evidence(observations)
    return _ok({"observations": observations, "verification": verification})


@guarded
async def get_model_runtime_evidence(request: web.Request, ctx: Any) -> web.Response:
    """Read-only, lazy evidence for the model drawer; never probes or promotes claims."""
    if __package__ == "backend":
        from kiro_byo.models.model_runtime_evidence import model_runtime_evidence
        from kiro_byo.models.deployment_binding import execution_binding
        from kiro_byo.models.model_delegation_readiness import delegation_readiness
    else:
        from ..src.kiro_byo.models.model_runtime_evidence import model_runtime_evidence
        from ..src.kiro_byo.models.deployment_binding import execution_binding
        from ..src.kiro_byo.models.model_delegation_readiness import delegation_readiness
    model_id = str(request.query.get("model_id") or "").strip()
    if not model_id or len(model_id) > 512:
        raise ValueError("model_id is required")
    provider_id = _provider_id(request)
    home = await _app_home(ctx)
    with use_app_home(home):
        store = default_credential_store()
        config = await asyncio.to_thread(load_config, store)
        provider = next((p for p in config.providers if p.id == provider_id), None)
        if provider is None or not any(m.model_id == model_id for m in provider.models):
            raise ValueError("model is not configured for this provider instance")
        configured_model = next(m for m in provider.models if m.model_id == model_id)
        binding = execution_binding(provider, configured_model)
        runtime_trace = RuntimeTraceStore()
        events = await asyncio.to_thread(runtime_trace.retained_snapshot)
        result = await asyncio.to_thread(
            model_runtime_evidence, events, provider_id=provider_id,
            model_id=model_id, trace_mode=runtime_trace.mode, deployment_binding=binding,
        )
    return _ok({"evidence": result, "delegation": delegation_readiness(config, configured_model, evidence=result)})


@guarded
async def run_model_capability_probe(request: web.Request, ctx: Any) -> web.Response:
    """One explicit, cost-bearing check; no background probes or tool execution."""
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    model_id = str(request.match_info.get("model_id") or body.get("model_id") or "").strip()
    if not model_id:
        raise ValueError("model_id is required")
    home = await _app_home(ctx)
    with use_app_home(home):
        observation = await asyncio.to_thread(
            check_deployment_capability, _provider_id(request), model_id,
            str(body.get("kind") or ""), level=str(body.get("level") or ""),
            confirm_paid=body.get("confirm_paid") is True,
            store=default_credential_store(),
        )
    return _ok({"observation": observation})


@guarded
async def add_provider_models(request: web.Request, ctx: Any) -> web.Response:
    """Bulk-register exact model IDs; no paid probe or implicit Agent eligibility."""
    body = await request.json()
    if not isinstance(body, dict) or set(body) != {"model_ids"} or not isinstance(body["model_ids"], list):
        raise ValueError("expected model_ids array")
    home = await _app_home(ctx)
    with use_app_home(home):
        from ..src.kiro_byo.models.provider_admin import register_provider_models
        provider = await asyncio.to_thread(
            register_provider_models, _provider_id(request), body["model_ids"],
            store=default_credential_store(),
        )
    return _ok({"provider": provider})


@guarded
async def update_provider_enabled(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict) or set(body) != {"enabled"} or not isinstance(body["enabled"], bool):
        raise ValueError("expected enabled boolean")
    home = await _app_home(ctx)
    with use_app_home(home):
        from ..src.kiro_byo.models.provider_admin import set_provider_enabled
        provider = await asyncio.to_thread(set_provider_enabled, _provider_id(request), body["enabled"], store=default_credential_store())
    return _ok({"provider": provider})


@guarded
async def update_model_visibility(request: web.Request, ctx: Any) -> web.Response:
    """Atomically hide/restore models in a single configured provider instance."""
    body = await request.json()
    if not isinstance(body, dict) or set(body) != {"model_ids", "hidden"}:
        raise ValueError("expected model_ids and hidden")
    if not isinstance(body["hidden"], bool) or not isinstance(body["model_ids"], list):
        raise ValueError("invalid visibility payload")
    home = await _app_home(ctx)
    with use_app_home(home):
        provider = await asyncio.to_thread(
            set_provider_model_visibility, _provider_id(request), body["model_ids"],
            hidden=body["hidden"], store=default_credential_store(),
        )
    return _ok({"provider": provider})


@guarded
async def update_model_capability(request: web.Request, ctx: Any) -> web.Response:
    """One atomic set of manual declarations, never a paid probe."""
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("invalid capability edit payload")
    batch = "changes" in body
    model_from_body = "model_id" in body
    if batch:
        if set(body) - ({"changes", "model_id", "profile_changes", "expected_revision"} if model_from_body else {"changes", "profile_changes", "expected_revision"}):
            raise ValueError("invalid capability edit payload")
    elif set(body) - {"field", "mode", "value", "model_id", "expected_revision"}:
        raise ValueError("invalid capability edit payload")
    model_id = str(request.match_info.get("model_id") or body.get("model_id") or "").strip()
    if not model_id:
        raise ValueError("model_id is required")
    if "model_id" in body and request.match_info.get("model_id") and body["model_id"] != model_id:
        raise ValueError("model_id mismatch")
    home = await _app_home(ctx)
    with use_app_home(home):
        if batch:
            provider = await asyncio.to_thread(
                set_model_capability_override, _provider_id(request), model_id,
                body["changes"], profile_changes=body.get("profile_changes"), store=default_credential_store(),
                expected_revision=body.get("expected_revision"),
            )
        else:
            provider = await asyncio.to_thread(
                set_model_capability_override, _provider_id(request), model_id,
                body.get("field"), mode=body.get("mode"), value=body.get("value"),
                store=default_credential_store(), expected_revision=body.get("expected_revision"),
            )
    return _ok({"provider": provider})


@guarded
async def update_model_thinking(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    provider_id = _provider_id(request)
    model_id = str(request.match_info.get("model_id") or body.get("model_id") or "").strip()
    if not model_id:
        raise ValueError("model_id is required")
    home = await _app_home(ctx)
    with use_app_home(home):
        provider = await asyncio.to_thread(
            set_model_thinking_preference,
            provider_id,
            model_id,
            str(body.get("mode") or body.get("preference") or ""),
            store=default_credential_store(),
        )
    return _ok({"provider": provider})


@guarded
async def update_model_display_name(request: web.Request, ctx: Any) -> web.Response:
    """Set or clear one model's user-chosen display name (does not touch id/wire)."""
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    provider_id = _provider_id(request)
    model_id = str(request.match_info.get("model_id") or body.get("model_id") or "").strip()
    if not model_id:
        raise ValueError("model_id is required")
    home = await _app_home(ctx)
    with use_app_home(home):
        provider = await asyncio.to_thread(
            set_model_display_name,
            provider_id,
            model_id,
            str(body.get("display_name") or body.get("name") or ""),
            store=default_credential_store(),
        )
    return _ok({"provider": provider})


@guarded
async def reorder_models(request: web.Request, ctx: Any) -> web.Response:
    """Reorder one provider's models; the runtime list (and picker) follow it."""
    body = await request.json()
    if not isinstance(body, dict) or not isinstance(body.get("model_ids"), list):
        raise ValueError("model_ids must be a list")
    provider_id = _provider_id(request)
    home = await _app_home(ctx)
    with use_app_home(home):
        provider = await asyncio.to_thread(
            reorder_provider_models,
            provider_id,
            [str(mid) for mid in body["model_ids"]],
            expected_model_ids=body.get("expected_model_ids"),
            store=default_credential_store(),
        )
    return _ok({"provider": provider})


@guarded
async def get_locale(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo.i18n import locale_messages
    locale = str(request.match_info.get("locale") or "")
    if locale not in ("zh-CN", "zh-TW", "en", "ja", "ko"):
        raise ValueError("unsupported UI locale")
    return _ok({"locale": locale, "messages": locale_messages(locale)})


@guarded
async def update_ui_language(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    home = await _app_home(ctx)
    with use_app_home(home):
        settings = await asyncio.to_thread(set_ui_language_preference, str(body.get("value") or "auto"))
    return _ok(settings)


@guarded
async def update_response_language(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    home = await _app_home(ctx)
    with use_app_home(home):
        settings = await asyncio.to_thread(set_response_language_preference, str(body.get("value") or "auto"))
    return _ok(settings)


@guarded
async def get_context_settings(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo.cardinal.cardinal_context import configured_context_limit
    from .context_settings import read_crew_context
    home = await _app_home(ctx)
    with use_app_home(home):
        limit = await asyncio.to_thread(configured_context_limit)
    crew = await asyncio.to_thread(read_crew_context)
    result = _ok({"value": str(limit) if limit is not None else "auto", "crew": crew})
    result.headers["Cache-Control"] = "no-store"
    return result


@guarded
async def update_context_limit(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo.models.provider_admin import set_context_limit
    body = await request.json()
    if not isinstance(body, dict) or set(body) != {"value"}:
        raise ValueError("value is required")
    home = await _app_home(ctx)
    with use_app_home(home):
        return _ok(await asyncio.to_thread(set_context_limit, body["value"]))


@guarded
async def update_crew_context(request: web.Request, ctx: Any) -> web.Response:
    from .context_settings import write_crew_context
    from kiro_crew.dashboard.chat_utils import run_config_write
    await _app_home(ctx)
    body = await request.json()
    if not isinstance(body, dict) or set(body) != {"key", "value", "expected", "revision"}:
        raise ValueError("key, value, expected and revision are required")
    return _ok(await run_config_write(write_crew_context, body["key"], body["value"], body["expected"], body["revision"]))


@guarded
async def get_exploration_preference(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo.models.provider_admin import exploration_settings
    home = await _app_home(ctx)
    with use_app_home(home):
        result = _ok(await asyncio.to_thread(exploration_settings))
    result.headers["Cache-Control"] = "no-store"
    return result


@guarded
async def update_exploration_preference(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo.models.provider_admin import set_exploration_preference
    body = await request.json()
    if not isinstance(body, dict) or set(body) != {"value"}:
        raise ValueError("value is required")
    home = await _app_home(ctx)
    with use_app_home(home):
        return _ok(await asyncio.to_thread(set_exploration_preference, body["value"]))


@guarded
async def update_reasoning_language(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    home = await _app_home(ctx)
    with use_app_home(home):
        settings = await asyncio.to_thread(
            set_reasoning_language_preference,
            str(body.get("value") or body.get("language") or "auto"),
        )
    return _ok({"reasoning_language": settings})


async def _reconcile_mode_change_with_crew(request: web.Request, pack: str = "") -> tuple[str, int]:
    """Notify cold Crew slots after a committed BYO mode change.

    A running ACP session keeps its existing routing plan. This is best-effort:
    the App may run without the patched Crew dashboard, so a missing host seam
    must never undo an already committed BYO configuration update.
    """
    try:
        state = request.app.get("state")
        if state is None:
            return "host_unavailable", 0
        from kiro_crew.dashboard.chat_api import slot_effort
        reconcile = getattr(slot_effort, "_kiro_byo_reconcile_slot_routing", None)
        if not callable(reconcile):
            return "host_unavailable", 0
        changed = await reconcile(state)
        # Never report success when real slots still carry the previous Mode.
        # In-flight/linked sessions intentionally defer, so this is a pending
        # count, not an error and not permission to reset them unsafely.
        outstanding = 0
        if pack:
            for slot in list(getattr(state, "_slots", {}).values()):
                model = str(getattr(slot, "model", "") or "").strip().lower()
                parts = model.split(":")
                if len(parts) == 3 and parts[0] == "kiro-byo-type" and parts[1] != pack:
                    outstanding += 1
        return ("pending" if outstanding else "updated" if changed else "unchanged"), outstanding
    except Exception:
        # The host integration must remain non-authoritative over mode config,
        # but do not hide a failed cross-surface sync from diagnostics.
        logging.getLogger(__name__).warning(
            "Kiro BYO mode saved, but Crew cold-slot synchronization failed", exc_info=True
        )
        return "host_sync_unavailable", 0


@guarded
async def update_mode(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    home = await _app_home(ctx)
    with use_app_home(home):
        pack = str(body.get("mode") or body.get("pack") or "").strip()
        policy = str(body.get("type") or body.get("policy") or "").strip()
        if policy:
            mode = await asyncio.to_thread(set_mode_selection, policy, pack)
        else:
            mode = await asyncio.to_thread(set_mode_pack, pack)
    host_sync, pending_slots = await _reconcile_mode_change_with_crew(
        request, str(mode.get("pack") or "").lower()
    )
    return _ok({"mode": mode, "host_sync": host_sync, "host_sync_pending_slots": pending_slots})


@guarded
async def remove_provider(request: web.Request, ctx: Any) -> web.Response:
    home = await _app_home(ctx)
    provider_id = _provider_id(request)
    warnings: list[str] = []
    with use_app_home(home):
        await asyncio.to_thread(delete_provider, provider_id,
                                store=default_credential_store(), warnings=warnings)
    payload = {"deleted": provider_id}
    if warnings:
        payload["warnings"] = warnings
    return _ok(payload)


@guarded
async def get_accounts(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo.cardinal.management_composition import ConnectionReadPorts, read_accounts
    from ..src.kiro_byo.accounts.usage import local_usage_snapshot
    from ..src.kiro_byo.accounts.service import account_status_payload
    local_only = request.query.get("local_only") == "1"
    connections = None
    if not local_only and _cardinal_module_installed("byom"):
        connections = ConnectionReadPorts(default_credential_store, list_providers)
    if not local_only and connections is None:
        return _ok(await asyncio.to_thread(read_accounts, local_only=False, local_usage=local_usage_snapshot,
                   project=account_status_payload, query=account_statuses))
    home = await _app_home(ctx)
    with use_app_home(home):
        result = await asyncio.to_thread(read_accounts, local_only=local_only, local_usage=local_usage_snapshot,
                   project=account_status_payload, query=account_statuses, connections=connections)
    response = _ok(result)
    if local_only:
        response.headers["Cache-Control"] = "no-store"
    return response


def _known_local_agent_override(config_file: Path, *keys: str) -> bool:
    """Refuse writes shadowed by Crew's documented config.local.json layer.

    This is not claimed to discover every environment/runtime override.
    """
    import json

    local_path = config_file.with_name("config.local.json")
    if not local_path.is_file():
        return False
    try:
        document = json.loads(local_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise IntegrationError("Cannot safely inspect Crew config.local.json") from exc
    if not isinstance(document, dict):
        raise IntegrationError("Crew config.local.json is not an object")
    current = document.get("agent", {})
    for key in keys:
        if not isinstance(current, dict) or key not in current:
            return False
        current = current[key]
    return True


def _crew_linkage_sync() -> dict[str, Any]:
    from kiro_crew.config.loader import KiroCrewConfig

    declared = None
    try:
        from kiro_crew.config.loader_document import member_acp_backend_declared
        declared = bool(member_acp_backend_declared())
    except Exception:
        # Diagnostics stay available even if Crew moves the declaration helper;
        # writes remain capability-gated below.
        declared = None
    return linkage_snapshot(KiroCrewConfig.load().agent, member_declared=declared)


def _linkage_write_supported() -> bool:
    """Native mode does not author BYO backend IDs in KiroCrew configuration."""
    return False


def _require_linkage_write_supported() -> None:
    if not _linkage_write_supported():
        raise IntegrationError(
            "This Crew build has not verified Kiro BYO for Mate 2.0 Conductor/Worker projection; "
            "backend linkage writes are disabled."
        )


@guarded
async def get_task_linkage(request: web.Request, ctx: Any) -> web.Response:
    """Show effective defaults for future Crew work, not active-session claims."""
    await _app_home(ctx)
    linkage = await asyncio.to_thread(_crew_linkage_sync)
    try:
        main, members = _registered_linkage_backends()
    except (ImportError, AttributeError, TypeError):
        main, members = set(), set()
    supported = _linkage_write_supported()
    linkage["mate_2_0"] = {
        "scope": "conductor_worker",
        "runtime_backend": linkage.get("members", {}).get("configured_backend", "unknown"),
        "byo_worker_kit": supported,
    }
    return _ok({
        "linkage": linkage,
        "available_main": sorted(main),
        "available_members": sorted(members) if supported else [],
        "linkage_write_supported": supported,
    })


@guarded
async def sync_member_backend(request: web.Request, ctx: Any) -> web.Response:
    """Explicitly align Crew's shared member backend with its main default.

    No global follow hook is installed and no existing sessions are restarted.
    Optimistic preconditions guard against edits made in the Crew UI between
    inspection and this user-confirmed action.
    """
    await _app_home(ctx)
    _require_linkage_write_supported()
    body = await request.json()
    if not isinstance(body, dict) or set(body) != {"expected_main", "expected_member"}:
        raise ValueError("expected_main and expected_member are required")
    expected_main = str(body["expected_main"]).strip()
    expected_member = str(body["expected_member"]).strip()

    def _sync() -> dict[str, Any]:
        from kiro_crew.config.loader import KiroCrewConfig, config_path, update_config_locked
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MEMBER_DISPATCH

        before = _crew_linkage_sync()
        target = check_member_sync(
            expected_main, expected_member,
            before["main"]["configured_backend"], before["members"]["configured_backend"],
        )
        if target != "kiro-byo":
            raise IntegrationError("member follow-sync is only needed when the main harness is Kiro BYO")
        if target not in ACP_BACKENDS_MEMBER_DISPATCH:
            raise IntegrationError(f"Crew has not registered {target!r} for member dispatch")
        if before["members"]["configured_backend"] == target and before["members"].get("declared") is not True:
            return {"linkage": before, "changed": False}
        if _known_local_agent_override(config_path(), "member_acp_backend"):
            raise IntegrationError("Crew config.local.json overrides member_acp_backend; edit it in Crew first")

        # Recheck inside the locked write. A higher-priority config overlay is
        # detected before writing; don't claim that writing was effective.
        def mutate(doc: dict) -> dict:
            agent = doc.get("agent")
            if not isinstance(agent, dict):
                agent = {}
                doc["agent"] = agent
            original_main = backend_id(agent.get("acp_backend"))
            if original_main != target:
                raise ValueError("Crew main backend changed; refresh before syncing")
            # Follow is represented by absence, not an explicit BYO pin.
            agent.pop("member_acp_backend", None)
            return doc

        update_config_locked(config_path(), mutate=mutate)
        after = _crew_linkage_sync()
        # A config.local/environment override may obscure the write. Surface
        # the real effective value rather than lying about a successful sync.
        return {"linkage": after, "changed": True, "effective": after["members"]["configured_backend"] == target}

    return _ok(await asyncio.to_thread(_sync))


def _registered_linkage_backends() -> tuple[set[str], set[str]]:
    """Read current Crew capabilities; full Mate backends need the worker kit."""
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKENDS_KNOWN, ACP_BACKENDS_MEMBER_DISPATCH, ACP_BACKENDS_MATE_WORKER_KIT,
        ACP_BACKEND_LAUNCH,
    )

    if not isinstance(ACP_BACKEND_LAUNCH, dict):
        raise ValueError("Crew backend launch registry is unavailable")
    known = {backend_id(item) for item in ACP_BACKENDS_KNOWN}
    launched = {backend_id(item) for item in ACP_BACKEND_LAUNCH}
    main = known & (launched | {"kiro"})
    members = (
        {backend_id(item) for item in ACP_BACKENDS_MEMBER_DISPATCH}
        & {backend_id(item) for item in ACP_BACKENDS_MATE_WORKER_KIT}
        & main
    )
    return main, members


async def _linkage_plan_from_request(request: web.Request, ctx: Any, body: dict) -> dict[str, Any]:
    await _app_home(ctx)
    _require_linkage_write_supported()
    allowed = {"target_main", "member_mode", "fixed_member"}
    if not isinstance(body, dict) or not set(body) <= allowed:
        raise ValueError("invalid linkage switch request")
    if "target_main" not in body or "member_mode" not in body:
        raise ValueError("target_main and member_mode are required")
    for key in body:
        if not isinstance(body[key], str):
            raise ValueError("linkage fields must be strings")
    main_backends, member_backends = _registered_linkage_backends()
    snapshot = await asyncio.to_thread(_crew_linkage_sync)
    service = _cron_service(request)
    jobs = await service.list_jobs_async(include_disabled=True)
    rows = [
        {"id": str(getattr(job, "id", "") or ""),
         "model": str(getattr(job, "model", "") or ""),
         "execution_kind": _task_execution_kind(job)}
        for job in jobs
    ]
    home = await _app_home(ctx)
    with use_app_home(home):
        config = await asyncio.to_thread(load_config, default_credential_store())
        known_models = {public_id for public_id, _ in config.public_models}
    plan = linkage_change_plan(
        snapshot, target_main=body["target_main"], member_mode=body["member_mode"],
        fixed_member=body.get("fixed_member", ""), main_backends=main_backends,
        member_backends=member_backends, cron_models=rows, byo_models=known_models,
    )
    # Snapshot binds the preview to the current actual Crew defaults and pinned
    # Cron model set, not to a rendered UI label. Never echo private job contents.
    import hashlib
    import json

    facts = {"plan": plan, "cron_models": sorted(rows, key=lambda x: (x["id"], x["model"]))}
    plan["preview_id"] = hashlib.sha256(json.dumps(facts, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()
    plan["available_main"] = sorted(main_backends)
    plan["available_members"] = sorted(member_backends)
    return plan


@guarded
async def preview_linkage_switch(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    return _ok({"preview": await _linkage_plan_from_request(request, ctx, body)})


@guarded
async def apply_linkage_switch(request: web.Request, ctx: Any) -> web.Response:
    """One atomic config update, with optimistic replay and rollback on mismatch.

    Only agent.acp_backend and agent.member_acp_backend are touched. No hook,
    background auto-follow daemon, job edit, session restart or model pin edit.
    """
    body = await request.json()
    if not isinstance(body, dict) or set(body) - {"target_main", "member_mode", "fixed_member", "preview_id"}:
        raise ValueError("invalid linkage switch request")
    token = body.get("preview_id")
    if not isinstance(token, str) or len(token) != 64:
        raise ValueError("preview_id is required; preview first")
    plan = await _linkage_plan_from_request(request, ctx, {k: v for k, v in body.items() if k != "preview_id"})
    if token != plan["preview_id"]:
        raise ValueError("Crew configuration or job pins changed; refresh the preview")

    def _write() -> dict[str, Any]:
        from kiro_crew.config.loader import KiroCrewConfig, config_path, update_config_locked

        path = config_path()
        if _known_local_agent_override(path, "acp_backend") or _known_local_agent_override(path, "member_acp_backend"):
            raise IntegrationError("Crew config.local.json overrides an ACP backend; edit it in Crew")
        fresh = _crew_linkage_sync()
        if (fresh["main"]["configured_backend"] != plan["before"]["main"] or
                fresh["members"]["configured_backend"] != plan["before"]["member"] or
                (plan.get("before_member_declared") is not None and
                 fresh["members"].get("declared") != plan.get("before_member_declared"))):
            raise ValueError("Crew defaults changed after preview")
        if not plan["changes"]:
            return {"changed": False, "effective": True, "linkage": fresh}
        old = {}
        to_write = {"acp_backend": "" if plan["after"]["main"] == "kiro" else plan["after"]["main"],
                    "member_acp_backend": "" if plan["after"]["member"] == "kiro" else plan["after"]["member"]}
        clear_member_override = plan.get("member_action") == "inherit"
        # Both fields are checked and written under ONE Crew config lock.
        def mutate(doc: dict) -> dict:
            agent = doc.get("agent")
            if not isinstance(agent, dict):
                agent = {}
                doc["agent"] = agent
            # Effective values were rechecked immediately before this locked
            # write. Preserve raw fields for rollback, then apply only planned
            # keys. Follow clears the member override instead of pinning BYO.
            for key, value in to_write.items():
                old[key] = (key in agent, agent.get(key))
                if key == "acp_backend" and "agent.acp_backend" not in plan["changes"]:
                    continue
                if key == "member_acp_backend" and "agent.member_acp_backend" not in plan["changes"]:
                    continue
                if key == "member_acp_backend" and clear_member_override:
                    agent.pop(key, None)
                else:
                    agent[key] = value
            return doc
        update_config_locked(path, mutate=mutate)
        result = _crew_linkage_sync()
        if result["main"]["configured_backend"] == plan["after"]["main"] and result["members"]["configured_backend"] == plan["after"]["member"]:
            return {"changed": True, "effective": True, "linkage": result}
        # A higher-priority or asynchronous change may have obscured the write.
        # Roll back only exact values we wrote; never overwrite a concurrent edit.
        def rollback(doc: dict) -> dict:
            agent = doc.get("agent")
            if not isinstance(agent, dict):
                raise ValueError("Crew config changed before safe rollback")
            for key, value in to_write.items():
                if key not in old:
                    continue
                if ((key == "acp_backend" and "agent.acp_backend" not in plan["changes"]) or
                        (key == "member_acp_backend" and "agent.member_acp_backend" not in plan["changes"])):
                    continue
                if key == "member_acp_backend" and clear_member_override:
                    if key in agent:
                        raise ValueError("Concurrent edit detected; automatic rollback refused")
                elif agent.get(key) != value:
                    raise ValueError("Concurrent edit detected; automatic rollback refused")
            for key, (present, original) in old.items():
                if ((key == "acp_backend" and "agent.acp_backend" not in plan["changes"]) or
                        (key == "member_acp_backend" and "agent.member_acp_backend" not in plan["changes"])):
                    continue
                if present:
                    agent[key] = original
                else:
                    agent.pop(key, None)
            return doc
        try:
            update_config_locked(path, mutate=rollback)
        except Exception as exc:
            raise IntegrationError("Crew effective backend mismatch; automatic rollback could not be verified; inspect Crew config") from exc
        raise IntegrationError("Crew effective backend mismatch; configuration rolled back")

    return _ok(await asyncio.to_thread(_write))


def _cron_service(request: web.Request) -> Any:
    try:
        state = request.app["state"]
        service = getattr(state, "crons", None)
    except Exception as exc:
        raise IntegrationError("KiroCrew cron service is unavailable") from exc
    if service is None:
        raise IntegrationError("KiroCrew cron service is unavailable")
    return service


def _task_execution_kind(job: Any) -> str:
    """Cron Script/Command do not run an ACP model (Crew-owned fields)."""
    if str(getattr(job, "script", "") or "").strip():
        return "script"
    if str(getattr(job, "command", "") or "").strip():
        return "command"
    return "agent"


def _require_byo_in_locked_document(document: dict, config_file: Path) -> None:
    """Recheck the main Harness inside Crew's locked config mutation.

    A preflight ``KiroCrewConfig.load`` may become stale while the request is
    validating BYO model choices.  The document passed to ``mutate`` is the
    latest locked state, so a concurrent main-backend switch must abort here.
    Config.local.json overrides are deliberately rejected: writing the base
    document while a higher-priority mode is active is never safe.
    """
    if _known_local_agent_override(config_file, "acp_backend"):
        raise IntegrationError(
            "Crew config.local.json overrides agent.acp_backend; "
            "BYO model editing is unavailable"
        )
    agent = document.get("agent")
    if not isinstance(agent, dict) or str(agent.get("acp_backend") or "").strip() != "kiro-byo":
        raise IntegrationError("Crew main Harness changed; refresh before saving a BYO model")


def _selection_rows(config: Any) -> list[dict[str, str]]:
    """Selections Crew may persist while BYO is the active Harness.

    Keep wire ids stable in Crew config, but expose friendly labels to the App.
    Enabled Mode Types and concrete provider models share one list because Crew
    stores both in the same ``model`` string fields.
    """
    rows: list[dict[str, str]] = []
    # Crew's /api/models and the ACP runtime only expose Mode Types when
    # there is at least one executable concrete model. Keep the task console
    # and its write-time whitelist consistent with that same invariant.
    public_models = list(config.public_models)
    try:
        registry = load_mode_registry()
        plugin = registry.get(str(getattr(config, "mode_pack", "") or ""))
        if public_models and plugin is not None and plugin.enabled and plugin.id != "core":
            for policy in plugin.pack.policies:
                rows.append({
                    "id": type_selection_id(plugin.id, policy.id),
                    "name": f"{getattr(plugin.pack, 'short_name', '') or plugin.pack.display_name} · {policy.display_name}",
                    "kind": "type",
                })
    except Exception:
        pass
    # Display the real invocation ID, not the catalogue friendly name, and
    # group by configured connection so same-named models on different
    # platforms stay distinguishable. Presentation only; selection ids stable.
    from collections import Counter
    _provider_names = Counter(str(p.name) for p in config.providers)
    _provider_groups = {
        str(p.id): (f"{p.name} ({p.id})" if _provider_names[str(p.name)] > 1 else str(p.name))
        for p in config.providers
    }
    rows.extend(
        {
            "id": public_id,
            "name": model.name,
            "kind": "concrete",
            "display_name": model.wire_model_id,
            "provider_group": _provider_groups.get(str(model.provider_id), ""),
        }
        for public_id, model in public_models
    )
    return rows


def _selection_ids(config: Any) -> set[str]:
    return {row["id"] for row in _selection_rows(config)}


def _require_byo_main_backend() -> dict[str, Any]:
    selected = _crew_linkage_sync()
    if selected["main"]["configured_backend"] != "kiro-byo":
        raise IntegrationError("Kiro BYO must be Crew's main Harness before changing unified model settings")
    return selected


def _task_schedule_text(job: Any) -> str:
    schedule = getattr(job, "schedule", None)
    if schedule is None:
        return "—"
    try:
        from kiro_crew.cron_service.schedule import format_schedule

        return str(format_schedule(schedule, str(getattr(job, "timezone", "") or "")) or "—")
    except Exception:
        kind = str(getattr(schedule, "kind", "") or "")
        if kind == "cron":
            return str(getattr(schedule, "cron_expr", "") or "—")
        if kind == "every":
            secs = int(getattr(schedule, "every_secs", 0) or 0)
            return f"每 {secs} 秒" if secs else "—"
        if kind == "at":
            return "单次"
        return kind or "—"


def _task_schedule_spec(job: Any) -> dict[str, Any]:
    schedule = getattr(job, "schedule", None)
    kind = getattr(schedule, "kind", None)
    if kind == "cron" and getattr(schedule, "cron_expr", None):
        return {"kind": kind, "expression": str(schedule.cron_expr)}
    if kind == "every":
        seconds = getattr(schedule, "every_secs", None)
        if type(seconds) is int and seconds > 0:
            return {"kind": kind, "seconds": seconds}
    if kind == "at":
        stamp = getattr(schedule, "at_ts", None)
        if type(stamp) in (int, float) and 0 < stamp < 253402300800:
            timezone = str(getattr(job, "timezone", "") or "")
            try:
                from kiro_crew.cron_service.schedule import resolve_timezone_name

                timezone = resolve_timezone_name(timezone)
            except Exception:
                # Rendering an older host's schedule must not block Tasks.
                pass
            return {"kind": kind, "timestamp": stamp, "timezone": timezone}
    return {}


@guarded
async def get_tasks(request: web.Request, ctx: Any) -> web.Response:
    """Read Crew's live model configuration for chat, mates, schedules and background.

    The Crew config / Cron store is the only source of truth.  This endpoint
    deliberately holds no mirrored BYO settings, so changes made in Crew are
    visible here on the next refresh and writes from this page are immediately
    visible in Crew's native editors.
    """
    home = await _app_home(ctx)
    service = _cron_service(request)
    jobs = await service.list_jobs_async(include_disabled=True)
    with use_app_home(home):
        byo_config = await asyncio.to_thread(load_config, default_credential_store())
        model_rows = [row for row in _selection_rows(byo_config) if row["kind"] == "concrete"]
        from ..src.kiro_byo.models.provider_admin import form_decision_settings
        form_decision = await asyncio.to_thread(form_decision_settings)
    # Native Crew Cron status is independent of BYO logs. Full BYO history
    # clear is a view boundary; never mutate Crew's authoritative job state.
    with use_app_home(home):
        cleared_at = await asyncio.to_thread(full_clear_timestamp)
    payload = []
    for job in jobs:
        try:
            from kiro_crew.dashboard.goal_reminder import is_reminder_job
            if is_reminder_job(job):
                continue
        except Exception:
            pass
        status = str(getattr(job, "last_status", "") or "")
        try:
            last_run = float(getattr(job, "last_run_ts", 0.0) or 0.0)
        except (TypeError, ValueError, OverflowError):
            last_run = 0.0
        view = crew_schedule_status_view(status, last_run, cleared_at)
        name = str(getattr(job, "name", "") or "")
        payload.append({
            "id": str(getattr(job, "id", "") or ""),
            "name": name or "未命名任务",
            "name_missing": not name,
            "execution_kind": _task_execution_kind(job),
            "enabled": bool(getattr(job, "enabled", True)),
            "schedule": _task_schedule_text(job),
            "schedule_spec": _task_schedule_spec(job),
            "timezone": str(getattr(job, "timezone", "") or ""),
            "model": str(getattr(job, "model", "") or ""),
            **_task_execution_settings(job),
            "last_status": status,  # Native Crew fact is not erased.
            "last_status_visible": view["last_status_visible"],
            "last_history_cleared": view["last_history_cleared"],
            "last_error": str(getattr(job, "last_error", "") or ""),
            "last_run_ts": last_run,
        })
    # An unreadable config cannot be used as the basis for a compare-and-set.
    from kiro_crew.config.loader import KiroCrewConfig
    try:
        crew_config = await asyncio.to_thread(KiroCrewConfig.load)
        snapshot = linkage_snapshot(crew_config.agent)
    except Exception as exc:
        raise IntegrationError("Crew model configuration could not be read; model editing is unavailable") from exc
    bg = snapshot["background"]
    configured_background = explicit_background_model(bg["configured_model"])
    background = {
        "model": configured_background,
        "resolved_model": explicit_background_model(bg["resolved_model"]),
        "selection_source": "pinned" if configured_background else "unset",
        "runtime_backend": snapshot["background"]["runtime_backend"],
    }
    # A concrete pin is a preference, not entitlement for unattended work.
    # Report the existing execution guard without mutating Crew configuration
    # or silently replacing the connection with a usage-billed product.
    from ..src.kiro_byo.provider_products import commercial_execution_rejection
    resolved_background = byo_config.resolve_model(background["resolved_model"]) if background["resolved_model"] else None
    background["commercial_scope_blocked"] = bool(
        resolved_background and commercial_execution_rejection(resolved_background[0], "unspecified")
    )
    # The Crew config and Cron store remain the only model configuration
    # authorities. BYO's telemetry is strictly a separate execution audit.
    with use_app_home(home):
        recent = await asyncio.to_thread(TurnTelemetryStore().recent, 30)
    execution = background_execution_snapshot(recent)
    return _ok({
        "tasks": payload, "models": model_rows, "background": background, "form_decision": form_decision,
        "execution": execution, "config_source": "kirocrew_native",
        "main_backend": snapshot["main"]["configured_backend"],
    })


@guarded
async def update_form_decision(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo.models.provider_admin import set_form_decision_settings
    body = await request.json()
    if not isinstance(body, dict) or set(body) != {"mode", "model", "expected"}:
        raise ValueError("mode, model and expected are required")
    await asyncio.to_thread(_require_byo_main_backend)
    home = await _app_home(ctx)
    with use_app_home(home):
        result = await asyncio.to_thread(set_form_decision_settings, body["mode"], body["model"], body["expected"])
    return _ok({"form_decision": result})


@guarded
async def update_chat_model(request: web.Request, ctx: Any) -> web.Response:
    """Write Crew's native ``agent.model`` while BYO is the main Harness."""
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    requested = str(body.get("model") or "auto").strip() or "auto"
    _require_byo_main_backend()
    home = await _app_home(ctx)
    with use_app_home(home):
        config = await asyncio.to_thread(load_config, default_credential_store())
        valid = _selection_ids(config)
    if requested != "auto" and requested not in valid:
        raise ValueError(f"unknown Kiro BYO selection: {requested}")

    def _write() -> dict[str, str | bool]:
        from kiro_crew.config.loader import KiroCrewConfig, config_path, update_config_locked
        path = config_path()
        if _known_local_agent_override(path, "model"):
            raise IntegrationError("Crew config.local.json overrides agent.model; edit it in Crew first")
        def mutate(doc: dict) -> dict:
            _require_byo_in_locked_document(doc, path)
            agent = doc.get("agent")
            if not isinstance(agent, dict):
                agent = {}
                doc["agent"] = agent
            agent["model"] = requested
            return doc
        update_config_locked(path, mutate=mutate)
        stored = str(getattr(KiroCrewConfig.load().agent, "model", "auto") or "auto")
        return {"model": stored, "verified": stored == requested}
    result = await asyncio.to_thread(_write)
    if not result["verified"]:
        raise IntegrationError("Crew effective chat model differs after write; another config layer may override it")
    return _ok({"chat": result})


@guarded
async def update_member_model(request: web.Request, ctx: Any) -> web.Response:
    """Write one Crew mate's native conductor or Worker model pin."""
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    field = str(body.get("field") or "model").strip()
    if field not in {"model", "worker_model"}:
        raise ValueError("field must be model or worker_model")
    requested = str(body.get("model") or "").strip()
    _require_byo_main_backend()
    home = await _app_home(ctx)
    with use_app_home(home):
        config = await asyncio.to_thread(load_config, default_credential_store())
        valid = _selection_ids(config)
    if requested and requested != "auto" and requested not in valid:
        raise ValueError(f"unknown Kiro BYO selection: {requested}")
    if field == "model" and requested == "auto":
        # Crew's mate model uses empty for inheritance; keep its native semantics.
        requested = ""
    member = str(request.match_info.get("member") or "").strip()
    if not member:
        raise ValueError("member is required")

    def _write() -> dict[str, str | bool]:
        from kiro_crew.config.loader import KiroCrewConfig, config_path, update_config_locked
        path = config_path()
        def mutate(doc: dict) -> dict:
            _require_byo_in_locked_document(doc, path)
            agents = doc.get("agents")
            if not isinstance(agents, dict) or member not in agents or not isinstance(agents.get(member), dict):
                raise ValueError(f"Crew mate not found: {member}")
            agents[member][field] = requested
            return doc
        update_config_locked(path, mutate=mutate)
        row = (KiroCrewConfig.load().agents or {}).get(member)
        if row is None:
            raise ValueError(f"Crew mate not found after write: {member}")
        stored = str(getattr(row, field, "") or "")
        return {"member": member, "field": field, "model": stored, "verified": stored == requested}
    result = await asyncio.to_thread(_write)
    if not result["verified"]:
        raise IntegrationError("Crew effective mate model differs after write; another config layer may override it")
    return _ok({"member": result})


@guarded
async def update_background_model(request: web.Request, ctx: Any) -> web.Response:
    """Pin KiroCrew's lightweight background role to an explicit BYO selection.

    This is deliberately a host-owned setting (``agent.role_models.background``),
    not a BYO pseudo task.  Title/status-card/summary workers share that role.
    """
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    requested = explicit_background_model(body.get("model"))
    if not requested:
        raise ValueError("Choose a specific BYO background model")
    expected = body.get("expected_model")
    if expected is not None and not isinstance(expected, str):
        raise ValueError("expected_model must be a string")
    home = await _app_home(ctx)
    with use_app_home(home):
        config = await asyncio.to_thread(load_config, default_credential_store())
        valid = _selection_ids(config)
    if requested not in valid or parse_type_selection(requested) is not None:
        raise ValueError(f"unknown or non-concrete BYO background selection: {requested}")
    selected = await asyncio.to_thread(_crew_linkage_sync)
    if selected["main"]["configured_backend"] != "kiro-byo":
        raise IntegrationError("BYO background model editing is disabled when Crew uses an official Harness")

    def _write() -> dict[str, str | bool]:
        from kiro_crew.config.loader import KiroCrewConfig, config_path, update_config_locked

        path = config_path()
        def mutate(doc: dict) -> dict:
            _require_byo_in_locked_document(doc, path)
            agent = doc.get("agent")
            if not isinstance(agent, dict):
                agent = {}
                doc["agent"] = agent
            role_models = agent.get("role_models")
            if not isinstance(role_models, dict):
                role_models = {}
                agent["role_models"] = role_models
            current = explicit_background_model(role_models.get("background"))
            if expected is not None and current != explicit_background_model(expected):
                raise ValueError("Crew background model changed; refresh before saving")
            role_models["background"] = requested
            return doc

        if _known_local_agent_override(path, "role_models", "background"):
            raise IntegrationError("Crew config.local.json overrides the background model; edit it in Crew first")
        update_config_locked(path, mutate=mutate)
        agent = KiroCrewConfig.load().agent
        stored = explicit_background_model(role_pin(agent, "background"))
        effective = explicit_background_model(agent.resolve_model("background"))
        return {"model": stored, "resolved_model": effective, "verified": stored == requested}

    result = await asyncio.to_thread(_write)
    if not result["verified"]:
        raise IntegrationError("Crew background model mismatch after save; verify native config overrides")
    return _ok({"background": result})


# Only serializes this App's requests within one Gateway event loop. It cannot
# make Crew's independent scheduler/dashboard mutations atomic; a native Cron
# CAS API is required for full cross-surface conflict safety.
_CRON_APP_WRITE_LOCK = asyncio.Lock()


async def _native_cron_job(service: Any, job_id: str) -> Any:
    """Read Cron's authoritative job instead of trusting a mutation response.

    This is a post-write verification, NOT a compare-and-swap transaction:
    a concurrent native Crew update can still occur between any two awaits.
    """
    jobs = await service.list_jobs_async(include_disabled=True)
    return next((row for row in jobs if str(getattr(row, "id", "")) == job_id), None)


async def _verify_byo_after_cron_write() -> None:
    """Detect a host switch while an asynchronous Cron write was in flight.

    A failed postcondition is deliberately *not* rolled back: native Crew may
    already have applied the write, and a rollback could erase another edit.
    """
    selected = await asyncio.to_thread(_crew_linkage_sync)
    if selected["main"]["configured_backend"] != "kiro-byo":
        raise IntegrationError(
            "Crew main Harness changed during the Cron update; the change may "
            "already have been saved. Refresh and inspect the native task"
        )


@guarded
async def update_task_model(request: web.Request, ctx: Any) -> web.Response:
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    job_id = str(request.match_info.get("job_id") or "").strip()
    if not job_id:
        raise ValueError("job_id is required")
    if set(body) != {"model", "expected_model"} or not all(
        isinstance(body[field], str) for field in ("model", "expected_model")
    ):
        raise ValueError("model and expected_model must be explicit strings")
    requested = body["model"].strip()
    expected = body["expected_model"]
    home = await _app_home(ctx)
    with use_app_home(home):
        config = await asyncio.to_thread(load_config, default_credential_store())
        valid = _selection_ids(config)
    if requested and (requested not in valid or parse_type_selection(requested) is not None):
        raise ValueError(f"unknown or non-concrete BYO scheduled selection: {requested}")
    selected = await asyncio.to_thread(_crew_linkage_sync)
    if selected["main"]["configured_backend"] != "kiro-byo":
        raise IntegrationError("BYO schedule model editing is disabled when Crew uses an official Harness")
    if not model_pin_allowed(selected_backend=selected["main"]["configured_backend"], model=requested, byo_models=valid):
        raise IntegrationError("Unknown BYO scheduled-task selection")
    async with _CRON_APP_WRITE_LOCK:
        _require_byo_main_backend()
        service = _cron_service(request)
        # Read the actual Crew job before every edit, including clearing a pin.
        # Otherwise a script job or a stale BYO browser tab can be overwritten.
        job = await _native_cron_job(service, job_id)
        if job is None:
            raise ValueError(f"scheduled task not found: {job_id}")
        if _task_execution_kind(job) != "agent":
            raise ValueError("Script/Command Cron does not execute an AI model")
        current = str(getattr(job, "model", "") or "")
        if current != expected:
            raise ValueError("Crew scheduled task model changed; refresh before saving")
        updated = await service.update_job_async(job_id, model=requested)
        if updated is None:
            raise ValueError(f"scheduled task not found: {job_id}")
        # Check Crew's stored result, not merely the object returned by the
        # update API. Never report successful synchronization for a failed or
        # lost Cron persistence operation.
        persisted = await _native_cron_job(service, job_id)
        if persisted is None:
            raise IntegrationError("Crew scheduled task vanished after update; inspect the native task")
        stored = str(getattr(persisted, "model", "") or "")
        if stored != requested:
            raise IntegrationError("Crew scheduled task model mismatch after saving; refresh the native task")
        await _verify_byo_after_cron_write()
    return _ok({"task": {"id": job_id, "model": stored, "verified": True}})


def _task_execution_settings(job: Any) -> dict[str, Any]:
    """Project native values only; unknown/missing fields are not editable."""
    approval = getattr(job, "approval_mode", None)
    hidden = getattr(job, "hide_in_chat", None)
    return {
        "approval_mode": approval if approval in ("", "auto") else None,
        "hide_in_chat": hidden if isinstance(hidden, bool) else None,
    }


@guarded
async def update_task_execution(request: web.Request, ctx: Any) -> web.Response:
    """Patch one or both native Cron settings, never the old context flags."""
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    job_id = str(request.match_info.get("job_id") or "").strip()
    if not job_id:
        raise ValueError("job_id is required")
    fields = ("approval_mode", "hide_in_chat")
    changes = {field: body[field] for field in fields if field in body}
    allowed = set(changes) | {"expected_" + field for field in changes}
    if not changes or set(body) - allowed:
        raise ValueError("Only approval_mode and hide_in_chat may be updated")
    expected = {}
    for field, value in changes.items():
        key = "expected_" + field
        previous = body.get(key)
        valid = (lambda v: isinstance(v, str) and v in ("", "auto")) if field == "approval_mode" else (lambda v: isinstance(v, bool))
        if not valid(value) or not valid(previous):
            raise ValueError(f"Invalid {field} or missing/invalid {key}")
        expected[field] = previous

    async with _CRON_APP_WRITE_LOCK:
        _require_byo_main_backend()
        service = _cron_service(request)
        job = await _native_cron_job(service, job_id)
        if job is None:
            raise ValueError(f"scheduled task not found: {job_id}")
        if _task_execution_kind(job) != "agent":
            raise ValueError("Script/Command Cron does not execute an AI session")
        current = _task_execution_settings(job)
        for field, previous in expected.items():
            if current[field] is None:
                raise IntegrationError(f"Crew does not expose a supported {field} value")
            if current[field] != previous:
                raise ValueError("Crew scheduled task settings changed; refresh before saving")
        updated = await service.update_job_async(job_id, **changes)
        if updated is None:
            raise ValueError(f"scheduled task not found: {job_id}")
        persisted = await _native_cron_job(service, job_id)
        if persisted is None:
            raise IntegrationError("Crew scheduled task vanished after update; inspect the native task")
        stored = _task_execution_settings(persisted)
        if any(stored[field] != value for field, value in changes.items()):
            raise IntegrationError("Crew scheduled task settings mismatch after saving; refresh the native task")
        await _verify_byo_after_cron_write()
    return _ok({"task": {"id": job_id, **stored, "verified": True}})


@guarded
async def get_record_center(request: web.Request, ctx: Any) -> web.Response:
    """Read-only timeline and retained counts. Never changes ledger state."""
    home = await _app_home(ctx)
    try:
        limit = int(request.query.get("limit", "100"))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid records limit") from exc
    with use_app_home(home):
        result = await asyncio.to_thread(
            records_snapshot, limit=limit,
            kind=str(request.query.get("kind", "")),
            mode=str(request.query.get("mode", "")),
        )
    return _ok(result)


@guarded
async def get_records_revision(request: web.Request, ctx: Any) -> web.Response:
    """Small, no-ledger-scan marker polled only while Records is visible."""
    from ..src.kiro_byo.paths import use_app_home
    home = _data_dir(ctx)
    from ..src.kiro_byo.diagnostics.record_center import records_revision_snapshot
    with use_app_home(home):
        result = await asyncio.to_thread(records_revision_snapshot)
        result["state_revision"] = await asyncio.to_thread(state_revision, home, _STATUS_CACHE.revision(home))
    response = _ok(result)
    response.headers["Cache-Control"] = "no-store"
    return response


@guarded
async def get_records_quick(request: web.Request, ctx: Any) -> web.Response:
    """Show recent Provider turns without waiting for Run/Trace directory scans.

    This is an optional, read-only first paint. The authoritative dashboard
    still follows and is the only source of cross-ledger counts. No model or
    private content is read, and no migration or Crew credential work is done.
    """
    from ..src.kiro_byo.paths import use_app_home
    from ..src.kiro_byo.diagnostics.record_quick import quick_turn_snapshot
    home = _data_dir(ctx)
    with use_app_home(home):
        result = await asyncio.to_thread(quick_turn_snapshot)
    response = _ok(result)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Server-Timing"] = 'byo_records_quick;desc="TURNS_ONLY"'
    return response


@guarded
async def get_records_dashboard(request: web.Request, ctx: Any) -> web.Response:
    """Read the shared Records view, reusing an unchanged sanitized response."""
    from ..src.kiro_byo.paths import use_app_home
    home = _data_dir(ctx)
    try:
        limit = int(request.query.get("limit", "100"))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid records limit") from exc
    limit = max(1, min(limit, 200))
    from ..src.kiro_byo.diagnostics.record_center import records_revision_snapshot
    from ..src.kiro_byo.cardinal.management_composition import records_dashboard_snapshot
    async with _RECORDS_COLD_LOCK:
        generation = _RECORDS_RESPONSE_CACHE.generation()
        with use_app_home(home):
            revision = await asyncio.to_thread(records_revision_snapshot)
            marker = str(revision.get("revision") or "")
            body = _RECORDS_RESPONSE_CACHE.read(home, limit, marker, generation=generation)
            if body is not None:
                return web.Response(body=body, content_type="application/json", headers={
                    "Cache-Control": "no-store",
                    "Server-Timing": 'byo_records;dur=0;desc="REUSED"',
                })
            result = await asyncio.to_thread(records_dashboard_snapshot, limit=limit)
        response = _ok(result)
        response.headers["Cache-Control"] = "no-store"
        if not result.get("unstable") and marker == result.get("revision"):
            _RECORDS_RESPONSE_CACHE.store(home, limit, marker, response.body, generation=generation)
        return response


@guarded
async def clear_records(request: web.Request, ctx: Any) -> web.Response:
    """Clear BYO ledgers; full purge requires an explicit confirmation token."""
    home = await _app_home(ctx)
    scope = str(request.query.get("scope", ""))
    confirm_full = str(request.query.get("confirm", "")) == "erase-all-byo-history"
    with use_app_home(home):
        result = await asyncio.to_thread(clear_record_history, scope=scope, confirm_full=confirm_full)
    return _ok(result)


@guarded
async def get_work_traces(request: web.Request, ctx: Any) -> web.Response:
    """Read-only Crew/Worker execution correlation, not a task-control API."""
    home = await _app_home(ctx)
    try:
        limit = int(request.query.get("limit", "50"))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid work trace limit") from exc
    task_id = str(request.query.get("taskId", ""))
    with use_app_home(home):
        result = await asyncio.to_thread(work_trace_snapshot, limit=limit, task_id=task_id)
    return _ok(result)


@guarded
async def get_diagnostics(request: web.Request, ctx: Any) -> web.Response:
    """Return only the bounded history consumed by the Records surface.

    Agent/team/workspace control stays on the live ACP process.  The management
    App deliberately does not mirror those mutable control planes into a second
    HTTP API.
    """
    home = await _app_home(ctx)
    try:
        limit = max(1, min(int(request.query.get("limit", "50")), 100))
    except ValueError:
        limit = 50
    with use_app_home(home):
        store = TurnTelemetryStore()
        turns = await asyncio.to_thread(store.recent, limit)
        summary = await asyncio.to_thread(_management_diagnostics_summary)
        runs = await asyncio.to_thread(DurableRunStore().list, limit=min(limit, 50))
    from ..src.kiro_byo.diagnostics.resource_attribution import public_attribution
    return _ok({
        "summary": summary,
        "turns": [public_attribution(row) for row in turns],
        "runs": [DurableRunStore.public_record(record) for record in runs],
        "retention_limit": store.max_records,
    })



@guarded
async def get_acp_conformance(request: web.Request, ctx: Any) -> web.Response:
    await _app_home(ctx)
    return _ok(conformance_report())


@guarded
async def clear_diagnostics(request: web.Request, ctx: Any) -> web.Response:
    home = await _app_home(ctx)
    with use_app_home(home):
        result = await asyncio.to_thread(clear_record_history, scope="turns")
        # Clearing requests resets adaptive turn evidence but preserves runtime
        # events and protected recovery-linked turns.
    return _ok({"cleared": True, "removed": result["removed"]["turns"], "removed_trace": 0,
                "retained_protected_runs": result["retained_protected_runs"]})




@guarded
async def get_runtime_trace(request: web.Request, ctx: Any) -> web.Response:
    home = await _app_home(ctx)
    try:
        limit = max(1, min(int(request.query.get("limit", "100")), 500))
    except ValueError:
        limit = 100
    session_id = str(request.query.get("session_id", "") or "").strip()
    turn_id = str(request.query.get("turn_id", "") or "").strip()
    run_id = str(request.query.get("run_id", "") or "").strip()
    event = str(request.query.get("event", "") or "").strip()
    if len(event) > 128:
        raise ValueError("event filter is too long")
    with use_app_home(home):
        store = RuntimeTraceStore()
        events = await asyncio.to_thread(store.recent, limit, session_id=session_id, turn_id=turn_id, run_id=run_id, event=event)
        status = store.status()
    return _ok({"status": status, "events": events})


@guarded
async def clear_runtime_trace(request: web.Request, ctx: Any) -> web.Response:
    home = await _app_home(ctx)
    with use_app_home(home):
        result = await asyncio.to_thread(clear_record_history, scope="trace")
    return _ok({"cleared": True, "removed": result["removed"]["trace_events"],
                "retained_protected_runs": result["retained_protected_runs"]})

@guarded
async def get_integration(request: web.Request, ctx: Any) -> web.Response:
    home = await _app_home(ctx)
    if (APP_ROOT / "integration" / "kiro_crew" / "current" / "overlay").is_dir():
        # Only this settings request runs the expensive 17-seam read-only audit.
        # Never perform it during Gateway startup / route registration.
        payload = await asyncio.to_thread(integration_status, APP_ROOT, home)
        payload["deployment_mode"] = "source-guarded-acp-gateway"
        payload["host_install_requires_confirmation"] = True
        payload["gateway_provider_routing_owned_by"] = "BYO Core"
        payload["legacy_patches_present"] = bool(payload.get("has_recorded_state"))
    else:
        payload = await asyncio.to_thread(quick_integration_status, APP_ROOT, home)
        payload["deployment_mode"] = "native-executable-override"
        payload["legacy_patches_present"] = bool(payload.get("has_recorded_state"))
    payload["harness"] = await asyncio.to_thread(_harness_state)
    payload["native_engine"] = payload["harness"]["native_engine"]
    return _ok(payload)


def engine_panel_guarded(fn: Callable):
    """No provider/credential migrations during a simple engine UI request."""
    async def wrapped(request: web.Request, ctx: Any) -> web.Response:
        from .engine_panel import EnginePanelError
        try:
            return await fn(request, ctx)
        except EnginePanelError as exc:
            return _err(exc, 409 if exc.code.endswith("UNVERIFIED") else 400)
        except (ValueError, web.HTTPBadRequest) as exc:
            return _err(exc, 400)
        except Exception:
            logging.getLogger(__name__).exception("Engine panel request failed")
            return _ok({"error": "引擎管理不可用", "code": "ENGINE_INTERNAL_ERROR"}, 500)
    return wrapped


@engine_panel_guarded
async def get_engine_panel(request: web.Request, ctx: Any) -> web.Response:
    """Truthful App-owned installer status, never a live ACP certification."""
    from .engine_panel import source_patch_snapshot
    return _ok(await asyncio.to_thread(source_patch_snapshot, APP_ROOT))


@engine_panel_guarded
async def install_engine_component(request: web.Request, ctx: Any) -> web.Response:
    """Retired 0.5.5 EXE installer: no executable installation in patch mode.

    Preserve the endpoint as a NON-WRITING compatibility refusal for old UI
    bundles which may still attempt this request after an App update.
    """
    from .engine_panel import EnginePanelError
    # Even retired write endpoints must not leak host details to untrusted callers.
    owner_gate = getattr(ctx, 'require_owner', None)
    if not callable(owner_gate):
        return _err(EnginePanelError(
            'ENGINE_OWNER_UNAVAILABLE', '宿主没有提供所有者校验，拒绝安装请求。'), 403)
    refusal = await owner_gate(request, 'native_install')
    if refusal is not None:
        return refusal
    return _err(EnginePanelError(
        "ENGINE_SOURCE_PATCH_REQUIRED",
        "已停用独立 EXE 安装。请在 BYO → 宿主集成运行源码兼容性检测，"
        "通过后由所有者确认安装补丁。",
    ), 409)


@engine_panel_guarded
async def select_harness(request: web.Request, ctx: Any) -> web.Response:
    # Retired public write endpoint: a host config edit cannot change a running
    # engine and violates the UI-only, BYO-owned settings contract.
    from .engine_panel import EnginePanelError
    return _err(EnginePanelError("ENGINE_HOST_RESTART_UNVERIFIED",
                  "BYO 不负责选择宿主后端；请到 KiroCrew 设置 → 代理运行框架中切换。"), 409)


@engine_panel_guarded
async def activate_harness(request: web.Request, ctx: Any) -> web.Response:
    from .engine_panel import EnginePanelError
    return _err(EnginePanelError("ENGINE_HOST_RESTART_UNVERIFIED",
                  "BYO 不负责切换宿主后端；请到 KiroCrew 设置 → 代理运行框架选择，并在 ACP 会话实证后确认生效。"), 409)


@guarded
async def install_integration(request: web.Request, ctx: Any) -> web.Response:
    """Explicit opt-in 17-seam semantic adapter; always preflight before edits.

    KiroCrew still owns Bot/member, tool approvals and runtime permissions.
    BYO Core supplies the multi-Provider/model ACP gateway behind that identity.
    """
    owner_gate = getattr(ctx, "require_owner", None)
    if not callable(owner_gate):
        return _err(IntegrationError("KiroCrew owner approval interface is unavailable"), 403)
    refusal = await owner_gate(request, "host_integration_install")
    if refusal is not None:
        return refusal
    body = await request.json()
    if not isinstance(body, dict) or body != {"confirm": True}:
        raise IntegrationError("Explicit host source modification confirmation is required")
    home = await _app_home(ctx)
    # Installer's resolve_target performs the strict source/permission audit
    # again immediately before construction of the transaction plans.
    result = await asyncio.to_thread(
        install_from_app, APP_ROOT, home, version=_version(),
        confirm_host_modification=True,
    )
    result["data_purged"] = False
    result["gateway_provider_routing_owned_by"] = "BYO Core"
    return _ok(result)


@guarded
async def uninstall_integration(request: web.Request, ctx: Any) -> web.Response:
    owner_gate = getattr(ctx, "require_owner", None)
    if not callable(owner_gate):
        return _err(IntegrationError("KiroCrew owner approval interface is unavailable"), 403)
    refusal = await owner_gate(request, "host_integration_uninstall")
    if refusal is not None:
        return refusal
    body = await request.json()
    if not isinstance(body, dict) or body != {"confirm": True}:
        raise IntegrationError("Explicit host integration restoration confirmation is required")
    home = await _app_home(ctx)
    result = await asyncio.to_thread(uninstall_from_app, APP_ROOT, home)
    result["data_purged"] = False
    return _ok(result)

@guarded
async def get_mode_plugins(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo import mode_plugin_install
    home = await _app_home(ctx)
    return _ok(await asyncio.to_thread(mode_plugin_install.status, home))


@guarded
async def install_mode_plugin(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo import mode_plugin_install
    from ..src.kiro_byo.cardinal.management_composition import run_mode_operation
    from ..src.kiro_byo.plugin_archive_names import require_archive_name
    mode_id = str(request.match_info.get('mode_id') or '')
    require_archive_name(mode_id, request.headers.get('X-BYO-Plugin-Filename'))
    home = await _app_home(ctx)
    from .plugin_upload import read_bounded_zip
    payload = await read_bounded_zip(
        request, limit=mode_plugin_install._MAX_UPLOAD,
        too_large='Mode ZIP cannot exceed 1 MB',
    )
    return _ok(await asyncio.to_thread(run_mode_operation, mode_id, mode_plugin_install.install, payload, home))


@guarded
async def enable_mode_plugin(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo import mode_plugin_install
    from ..src.kiro_byo.cardinal.management_composition import run_mode_operation
    home = await _app_home(ctx)
    body = await request.json()
    if not isinstance(body, dict) or type(body.get('enabled')) is not bool:
        raise ValueError('enabled must be a boolean')
    mode_id = str(request.match_info.get('mode_id') or '')
    return _ok(await asyncio.to_thread(run_mode_operation, mode_id, mode_plugin_install.set_enabled, body['enabled'], home))


@guarded
async def uninstall_mode_plugin(request: web.Request, ctx: Any) -> web.Response:
    from ..src.kiro_byo import mode_plugin_install
    from ..src.kiro_byo.cardinal.management_composition import run_mode_operation
    home = await _app_home(ctx)
    mode_id = str(request.match_info.get('mode_id') or '')
    return _ok(await asyncio.to_thread(run_mode_operation, mode_id, mode_plugin_install.uninstall, home))


@guarded
async def get_video_jobs(request: web.Request, ctx: Any) -> web.Response:
    """Read-only KiroCrew App projection of BYO video journals.

    No create/poll/download endpoint lives in the App: paid operations must
    flow through the Crew-authenticated ACP native tool approval boundary.
    """
    if not _cardinal_module_installed("tool_layer"):
        return _ok({"jobs": [], "has_more": False, "scan_truncated": False,
                    "scanned_count": 0, "unreadable_count": 0,
                    "source": "tool_module_not_installed", "remote_polled": False, "read_only": True})
    from ..src.kiro_byo.specialized_video import video_job_snapshot
    home = await _app_home(ctx)
    snapshot = await asyncio.to_thread(video_job_snapshot, home, limit=40)
    return _ok(snapshot)


@guarded
async def get_cardinal_modules(request: web.Request, ctx: Any) -> web.Response:
    """Read-only delivery and contract inventory; never claims live ACP health."""
    if __package__ == "backend":
        from kiro_byo.cardinal.module_manager import delivery_snapshot
    else:
        from ..src.kiro_byo.cardinal.module_manager import delivery_snapshot
    home = _data_dir(ctx)  # read-only: never run migration from inventory
    with use_app_home(home):
        snapshot = await asyncio.to_thread(delivery_snapshot)
    return _ok(snapshot)


def register_routes(ctx: Any) -> list[AppRoute]:
    from .owner_route import owner_protected, protect_owner_route
    routes = [
        AppRoute("GET", "/status", get_status),
        AppRoute("GET", "/cardinal/modules", get_cardinal_modules),
        AppRoute("GET", "/status/preview", get_status_preview),
        AppRoute("GET", "/locales/{locale}", get_locale),
        AppRoute("GET", "/presets", get_presets),
        AppRoute("GET", "/providers", get_providers),
        AppRoute("GET", "/routing", get_routing_dashboard),
        AppRoute("GET", "/mode-sync", get_mode_sync),
        AppRoute("POST", "/providers/test", test_provider),
        AppRoute("POST", "/providers", save_provider),
        AppRoute("PUT", "/providers/{provider_id}/credential", replace_credential),
        AppRoute("POST", "/providers/{provider_id}/refresh", refresh_models),
        AppRoute("POST", "/providers/{provider_id}/models/manual", add_provider_models),
        AppRoute("POST", "/providers/{provider_id}/inspect-catalog", inspect_model_catalog),
        # Canonical routes keep model IDs in query/body, not the URL path:
        # KiroCrew's AppRoute matcher (0.12.0-rc.10) supports only {param},
        # not aiohttp's {param:regex}, and encoded model IDs may contain '/'.
        AppRoute("GET", "/providers/{provider_id}/model-probe-observations", get_model_probe_observations),
        AppRoute("GET", "/providers/{provider_id}/model-runtime-evidence", get_model_runtime_evidence),
        AppRoute("POST", "/providers/{provider_id}/model-probe", run_model_capability_probe),
        AppRoute("PUT", "/providers/{provider_id}/enabled", update_provider_enabled),
        AppRoute("PUT", "/providers/{provider_id}/model-visibility", update_model_visibility),
        AppRoute("PUT", "/providers/{provider_id}/model-capabilities", update_model_capability),
        AppRoute("PUT", "/providers/{provider_id}/model-thinking", update_model_thinking),
        AppRoute("PUT", "/providers/{provider_id}/model-display-name", update_model_display_name),
        AppRoute("PUT", "/providers/{provider_id}/models-reorder", reorder_models),
        # Backward-compatible legacy paths for model IDs without a slash.
        AppRoute("GET", "/providers/{provider_id}/models/{model_id}/probe-observations", get_model_probe_observations),
        AppRoute("POST", "/providers/{provider_id}/models/{model_id}/probe", run_model_capability_probe),
        AppRoute("PUT", "/providers/{provider_id}/models/{model_id}/capabilities", update_model_capability),
        AppRoute("PUT", "/providers/{provider_id}/models/{model_id}/thinking", update_model_thinking),
        AppRoute("PUT", "/providers/{provider_id}/models/{model_id}/display-name", update_model_display_name),
        AppRoute("PUT", "/providers/{provider_id}/models/reorder", reorder_models),
        AppRoute("PUT", "/mode", update_mode),
        AppRoute("GET", "/preferences/exploration", get_exploration_preference),
        AppRoute("PUT", "/preferences/exploration", update_exploration_preference),
        AppRoute("GET", "/preferences/context", get_context_settings),
        AppRoute("PUT", "/preferences/context", update_context_limit),
        AppRoute("PUT", "/preferences/crew-context", update_crew_context),
        AppRoute("PUT", "/preferences/reasoning-language", update_reasoning_language),
        AppRoute("PUT", "/preferences/ui-language", update_ui_language),
        AppRoute("PUT", "/preferences/response-language", update_response_language),
        AppRoute("DELETE", "/providers/{provider_id}", remove_provider),
        AppRoute("GET", "/accounts", get_accounts),
        AppRoute("GET", "/tasks", get_tasks),
        AppRoute("GET", "/video-jobs", get_video_jobs),
        AppRoute("GET", "/tasks/linkage", get_task_linkage),
        AppRoute("PUT", "/tasks/chat-model", update_chat_model),
        AppRoute("PUT", "/tasks/members/{member}/model", update_member_model),
        AppRoute("POST", "/tasks/linkage/member/sync", sync_member_backend),
        AppRoute("POST", "/tasks/linkage/preview", preview_linkage_switch),
        AppRoute("POST", "/tasks/linkage/apply", apply_linkage_switch),
        AppRoute("PUT", "/tasks/background-model", update_background_model),
        AppRoute("PUT", "/tasks/form-decision", update_form_decision),
        AppRoute("PUT", "/tasks/{job_id}/model", update_task_model),
        AppRoute("PUT", "/tasks/{job_id}/execution", update_task_execution),
        AppRoute("GET", "/records", get_record_center),
        AppRoute("GET", "/records/revision", get_records_revision),
        AppRoute("GET", "/records/quick", get_records_quick),
        AppRoute("GET", "/records/dashboard", get_records_dashboard),
        AppRoute("DELETE", "/records", clear_records),
        AppRoute("GET", "/work-traces", get_work_traces),
        AppRoute("GET", "/diagnostics", get_diagnostics),
        AppRoute("DELETE", "/diagnostics", clear_diagnostics),
        AppRoute("GET", "/runtime-trace", get_runtime_trace),
        AppRoute("DELETE", "/runtime-trace", clear_runtime_trace),
        AppRoute("GET", "/acp-conformance", get_acp_conformance),
        AppRoute("GET", "/mode-plugins", get_mode_plugins),
        AppRoute("POST", "/mode-plugins/{mode_id}/install", install_mode_plugin),
        AppRoute("PUT", "/mode-plugins/{mode_id}/enabled", enable_mode_plugin),
        AppRoute("POST", "/mode-plugins/{mode_id}/uninstall", uninstall_mode_plugin),
        AppRoute("GET", "/integration", get_integration),
        AppRoute("GET", "/engine-panel", get_engine_panel),
        AppRoute("POST", "/engine-panel/install", install_engine_component),
        AppRoute("POST", "/harness/activate", activate_harness),
        AppRoute("POST", "/harness/select", select_harness),
        AppRoute("POST", "/integration/install", install_integration),
        AppRoute("POST", "/integration/uninstall", uninstall_integration),
    ]
    # All non-Gaia administrative surfaces are globally owned by Crew's owner.
    # Gate before the handler can load providers, perform requests or mutate caches.
    return [AppRoute(route.method, route.path, protect_owner_route(
        route.handler, 'admin.' + route.method.lower() + '.' +
        route.path.strip('/').replace('/', '.').replace('{', '').replace('}', '')[:45])
        if owner_protected(route.method, route.path) else route.handler) for route in routes]
