"""Safe provider configuration and credential administration.

This module is shared by the CLI and the localhost management UI.  Secrets are
never included in returned provider dictionaries and are never written back to
``providers.json`` after migration.
"""

from __future__ import annotations

from .. import secure_http

import errno
import hmac
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from functools import wraps
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from types import SimpleNamespace
from .model_intelligence import agent_chat_exclusion, resource_model_exclusion

from ..resource_contracts import ConfigError
from ..provider_catalog import official_endpoint_for_preset
from ..config import config_path, read_raw_config as _read_raw, find_provider_row as _find_provider_row, settings_from_preferences
from ..state_io import _file_transaction_lock
from ..credential_store import (
    CredentialStore,
    CredentialStoreError,
    ProviderSecrets,
    decode_provider_secrets,
    default_credential_store,
    encode_provider_secrets,
    is_sensitive_header,
    provider_credential_ref,
)
from .discovery import DiscoveryError, DiscoveredModel, discover_models, filter_agent_models, infer_provider_identity, profile_official_discovered_models
from ..provider_catalog import (
    connection_identity, connection_record, credential_connection_profile, discovered_model_record, connection_default_transport, restrict_product_model_transport,
    credential_rejection_message, merge_official_model_profile,
    migrate_official_base_url, model_capability_from_row, model_routing_from_row, model_reasoning_fields, model_routing_fields, provider_preset, discard_legacy_bundled_capabilities,
    public_platforms, public_presets, transport_label,
)
from ..provider_products import ConnectionIdentity, ProviderProductCatalogError, credential_kind_hint
from ..policy_packs import PolicyPackError, configured_mode_selection, default_pack, get_policy_pack, public_policy_packs, resolve_policy
from ..cardinal.reasoning_control import normalize_thinking_preference
from .model_catalog_inspection import inspect_provider_model_inventory, _discover_for_preset, _is_official_base, _profile_discovered_models
from ..cardinal.reasoning_language import normalize_reasoning_language
from .model_manual_overrides import bound_manual_capabilities, read_deployment_credential, write_manual_overrides
from .model_profile_notes import public_profile, write_profile_changes, validate_profile_changes
from ..i18n import normalize_ui_language


_LOGGER = logging.getLogger(__name__)
_UNREAD_CREDENTIAL = object()
_CONFIG_MUTATION_LOCK = threading.RLock()
_CONFIG_MUTATION_CONTEXT = threading.local()
_IS_WINDOWS = os.name == "nt"
# Windows antivirus/indexers and readers may briefly hold a handle without
# FILE_SHARE_DELETE, causing os.replace to fail even for a writable destination.
# Bounded retry only: permanent ACL/read-only errors must still be surfaced.
_WINDOWS_REPLACE_BACKOFF = (0.05, 0.12, 0.25, 0.5)


def _replace_provider_config(tmp: Path, destination: Path) -> None:
    for attempt in range(len(_WINDOWS_REPLACE_BACKOFF) + 1):
        try:
            os.replace(tmp, destination)
            return
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if not _IS_WINDOWS or not (
                winerror in (5, 32, 33) or
                (winerror is None and exc.errno in (errno.EACCES, errno.EBUSY))
            ):
                raise
            if attempt >= len(_WINDOWS_REPLACE_BACKOFF):
                raise
            time.sleep(_WINDOWS_REPLACE_BACKOFF[attempt])


def _serialized_config_mutation(func):
    """Serialize config read-modify-write across threads *and* processes.

    The stable sidecar lock covers the entire transaction, not just os.replace.
    Nested credential migration reuses the outer lock on the same thread;
    acquiring a second OS lock on the same file could self-deadlock.
    """
    @wraps(func)
    def wrapped(*args, **kwargs):
        with _CONFIG_MUTATION_LOCK:
            if getattr(_CONFIG_MUTATION_CONTEXT, "active_path", None) is not None:
                requested = kwargs.get("path")
                if requested is not None and Path(requested) != _CONFIG_MUTATION_CONTEXT.active_path:
                    raise ConfigError("nested provider transaction cannot switch config paths")
                return func(*args, **kwargs)
            target = Path(kwargs.get("path") or config_path())
            with _file_transaction_lock(target):
                _CONFIG_MUTATION_CONTEXT.active_path = target
                try:
                    return func(*args, **kwargs)
                finally:
                    del _CONFIG_MUTATION_CONTEXT.active_path
    return wrapped


@dataclass(frozen=True)
class MigrationReport:
    changed: bool
    migrated_providers: tuple[str, ...]
    migrated_secret_headers: int
    sanitized_backup_files: tuple[str, ...]
    credential_backend: str


def _normalize_instance_id(value: str) -> str:
    """Return a config-safe provider *instance* id.

    ``id`` is the routing/credential identity of one configured account/endpoint,
    while ``preset_id`` describes the provider family (openai, deepseek, custom,
    ...).  Keeping those concepts separate lets multiple accounts from the same
    vendor coexist without changing the runtime routing contract.
    """
    text = str(value or "").strip().lower()
    text = re.sub(r"[^a-z0-9._-]+", "-", text).strip("-._")
    if not text:
        return "provider"
    if "/" in text:
        raise ConfigError("provider instance id may not contain '/'")
    return text[:80]


def _unique_instance_id(base: str, providers: list[Any], *, exclude_id: str = "") -> tuple[str, int]:
    base = _normalize_instance_id(base)
    used = {
        str(row.get("id") or "")
        for row in providers
        if isinstance(row, dict) and str(row.get("id") or "") != exclude_id
    }
    if base not in used:
        return base, 1
    n = 2
    while f"{base}-{n}" in used:
        n += 1
    return f"{base}-{n}", n


def _provider_family_name(provider: dict[str, Any]) -> str:
    preset = provider_preset(str(provider.get("preset_id") or "custom"))
    return preset.display_name if preset is not None else str(provider.get("preset_id") or "custom")



def _write_raw(raw: dict[str, Any], path: Path | None = None) -> None:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    fd = -1
    tmp: Path | None = None
    try:
        fd, raw_tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        tmp = Path(raw_tmp)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            fd = -1
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_provider_config(tmp, path)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _tool_credential_refs() -> set[str]:
    """Inspect persisted ownership, even while Tool Module is uninstalled.

    No vault access or tool-module import. Tool configuration is maintained
    offline while Crew is stopped, as required by the existing install contract.
    Ambiguous metadata fences destructive credential operations.
    """
    path = config_path().parent / "tool_layer" / "providers.json"
    if path.is_symlink() or path.parent.is_symlink() or any(
        getattr(p, "is_junction", lambda: False)() for p in (path, path.parent)
    ):
        raise ConfigError("linked tool layer configuration is not supported")
    if not path.exists():
        return set()
    raw = _read_raw(path)
    refs = set()
    for row in raw.get("providers", []):
        if not isinstance(row, dict) or not isinstance(row.get("credential_ref", ""), str):
            raise ConfigError("invalid tool layer credential ownership metadata")
        ref = row.get("credential_ref", "").strip()
        if ref:
            refs.add(ref)
    return refs


def _require_main_credential_write(ref: str) -> None:
    if ref in _tool_credential_refs():
        raise ConfigError("credential is shared with the tool layer; configure an independent reference before changing it")


def _store() -> CredentialStore:
    return default_credential_store()


def _hidden_model_ids(provider: dict[str, Any]) -> set[str]:
    """Scoped, persistent BYO visibility; does not alter the provider catalogue."""
    raw = provider.get("hidden_model_ids", [])
    return {mid for mid in raw if isinstance(mid, str) and mid.strip()} if isinstance(raw, list) else set()


def _provider_enabled(provider: dict[str, Any]) -> bool:
    """Provider instances are enabled by default; only an explicit False disables one."""
    return provider.get("enabled") is not False


def _report_default_rewrite(warnings: list[str], scope: str, previous: str, replacement: str) -> None:
    """Publish one default-model repair on the diagnostics channel."""
    if replacement:
        message = (f"{scope}: default model {previous!r} is no longer available; "
                   f"reset to {replacement!r}")
    else:
        message = (f"{scope}: default model {previous!r} is no longer available and "
                   f"no usable model remains; cleared")
    warnings.append(message)
    _LOGGER.warning("%s", message)


def _with_repair_warnings(result: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    """Return a provider response carrying repair warnings only when present."""
    if warnings:
        result["warnings"] = warnings
    return result


def _repair_default_models(raw: dict[str, Any], warnings: list[str] | None = None) -> list[str]:
    """Keep existing provider/root defaults valid after catalogue changes.

    Defaults are repaired only when the user/config already had one; this must
    not manufacture a concrete-model preference for a fresh Type-routed setup.
    Every rewrite is appended to ``warnings`` (and logged), so callers can report
    the repair instead of silently changing a saved default.
    """
    collected = warnings if warnings is not None else []
    providers = raw.get("providers") if isinstance(raw.get("providers"), list) else []
    valid_root: set[str] = set()
    fallback_key = ""
    for provider in providers:
        if not isinstance(provider, dict):
            continue
        pid = str(provider.get("id") or "").strip()
        models = provider.get("models") if isinstance(provider.get("models"), list) else []
        hidden = _hidden_model_ids(provider)
        ids = [str(row.get("id") or "").strip() for row in models
               if isinstance(row, dict) and str(row.get("id") or "").strip()
               and not agent_chat_exclusion(SimpleNamespace(
                   agent_candidate=row.get("agent_candidate"), task_types=row.get("task_types") or (),
                   output_modalities=row.get("output_modalities") or (), wire_model_id=row.get("invocation_target") or row.get("id")))
               and str(row.get("id") or "").strip() not in hidden]
        current = str(provider.get("default_model") or "").strip()
        if current and current not in ids:
            replacement = ids[0] if ids else ""
            if replacement:
                provider["default_model"] = replacement
            else:
                provider.pop("default_model", None)
            _report_default_rewrite(collected, f"provider {pid!r}", current, replacement)
            current = replacement
        for mid in ids:
            key = f"{pid}/{mid}" if pid else ""
            if key:
                valid_root.add(key)
        if not fallback_key and pid and ids and _provider_enabled(provider):
            fallback_key = f"{pid}/{current if current in ids else ids[0]}"

    root = str(raw.get("default_model") or "").strip()
    if root and root not in valid_root:
        if fallback_key:
            raw["default_model"] = fallback_key
        else:
            raw.pop("default_model", None)
        _report_default_rewrite(collected, "root", root, fallback_key)
    return collected


def _sanitize_config_copy(path: Path) -> bool:
    """Remove plaintext secrets from a legacy config backup without reading them into a store."""

    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(raw, dict) or not isinstance(raw.get("providers"), list):
        return False
    changed = False
    for provider in raw["providers"]:
        if not isinstance(provider, dict):
            continue
        provider_id = str(provider.get("id") or "").strip()
        removed_secret = False
        if "api_key" in provider:
            provider.pop("api_key", None)
            removed_secret = True
            changed = True
        headers = provider.get("headers")
        if isinstance(headers, dict):
            public = {k: v for k, v in headers.items() if isinstance(k, str) and isinstance(v, str) and not is_sensitive_header(k)}
            if public != headers:
                removed_secret = True
                changed = True
                if public:
                    provider["headers"] = public
                else:
                    provider.pop("headers", None)
        if removed_secret and provider_id and not str(provider.get("credential_ref") or "").strip():
            provider["credential_ref"] = provider_credential_ref(provider_id)
    if raw.get("credential_schema_version") != 1:
        raw["credential_schema_version"] = 1
        changed = True
    if changed:
        _write_raw(raw, path)
    return changed


@_serialized_config_mutation
def migrate_plaintext_credentials(
    *,
    store: CredentialStore | None = None,
    path: Path | None = None,
) -> MigrationReport:
    """Move plaintext API keys/secret headers into the OS credential store.

    The config file is replaced only after all credential writes succeed.  No
    plaintext backup file is created, because such a backup would defeat the
    migration's purpose.
    """

    store = store or _store()
    raw = _read_raw(path)
    providers = raw.get("providers", [])
    changed = False
    migrated: list[str] = []
    header_count = 0

    # Preflight all legacy writes before modifying any vault entry.
    if path is None or Path(path) == config_path():
        for row in providers:
            if not isinstance(row, dict):
                continue
            headers = row.get("headers") or {}
            if row.get("api_key") or (isinstance(headers, dict) and any(is_sensitive_header(k) for k in headers)):
                provider_id = str(row.get("id") or "").strip()
                if provider_id:
                    ref = str(row.get("credential_ref") or "").strip() or provider_credential_ref(provider_id)
                    _require_main_credential_write(ref)

    for provider in providers:
        if not isinstance(provider, dict):
            continue
        provider_id = str(provider.get("id") or "").strip()
        if not provider_id:
            continue

        legacy_key = provider.get("api_key", "")
        if legacy_key is None:
            legacy_key = ""
        if not isinstance(legacy_key, str):
            raise ConfigError(f"provider {provider_id}.api_key must be a string")

        headers_raw = provider.get("headers", {})
        if headers_raw is None:
            headers_raw = {}
        if not isinstance(headers_raw, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in headers_raw.items()
        ):
            raise ConfigError(f"provider {provider_id}.headers must be a string-to-string object")

        public_headers: dict[str, str] = {}
        secret_headers: dict[str, str] = {}
        for name, value in headers_raw.items():
            if is_sensitive_header(name):
                secret_headers[name] = value
            else:
                public_headers[name] = value

        existing_ref_raw = provider.get("credential_ref", "")
        existing_ref = existing_ref_raw.strip() if isinstance(existing_ref_raw, str) else ""
        has_plaintext_secret = bool(legacy_key or secret_headers)

        if has_plaintext_secret:
            ref = existing_ref or provider_credential_ref(provider_id)
            current = decode_provider_secrets(store.get(ref))
            # Explicit plaintext values from the legacy config win during the
            # one-time migration; otherwise preserve an already-stored value.
            merged = ProviderSecrets(
                api_key=legacy_key if legacy_key else current.api_key,
                headers={**current.headers, **secret_headers},
            )
            store.set(ref, encode_provider_secrets(merged))
            provider["credential_ref"] = ref
            migrated.append(provider_id)
            header_count += len(secret_headers)
            changed = True

        if "api_key" in provider:
            del provider["api_key"]
            changed = True
        if public_headers != headers_raw:
            if public_headers:
                provider["headers"] = public_headers
            else:
                provider.pop("headers", None)
            changed = True

    active_path = path or config_path()
    if raw.get("credential_schema_version") != 1:
        raw["credential_schema_version"] = 1
        changed = True
    if changed:
        _write_raw(raw, active_path)

    sanitized_backups: list[str] = []
    # Earlier configure.ps1 releases created a plaintext .bak before replacing config.
    # Scrub the known backup names after the active credential has safely landed
    # in the OS store; otherwise upgrading would leave the old key on disk.
    for suffix in (".bak", ".backup"):
        backup = active_path.with_name(active_path.name + suffix)
        if backup.exists() and _sanitize_config_copy(backup):
            sanitized_backups.append(str(backup))

    return MigrationReport(
        changed=changed,
        migrated_providers=tuple(migrated),
        migrated_secret_headers=header_count,
        sanitized_backup_files=tuple(sanitized_backups),
        credential_backend=store.backend_name,
    )


def _model_dict(model: Any) -> dict[str, Any]:
    return discovered_model_record(model)


def _public_model_review_history(model: dict[str, Any]) -> list[dict[str, Any]]:
    history = model.get("model_review_history")
    if not isinstance(history, list):
        return []
    return [
        {"date": str(event.get("date") or ""), "source": "agent-proposed-user-confirmed-unverified",
         "fields": [field for field in (event.get("fields") if isinstance(event.get("fields"), list) else [])
                    if isinstance(field, str) and len(field) <= 80],
         "evidence": [url for url in (event.get("evidence") if isinstance(event.get("evidence"), list) else [])
                      if isinstance(url, str) and len(url) <= 500 and url.startswith("https://")]}
        for event in history[-10:] if isinstance(event, dict)
    ]


def _public_unlisted_models(provider: dict[str, Any]) -> list[dict[str, str]]:
    saved = provider.get("unlisted_model_preferences")
    if not isinstance(saved, dict):
        return []
    return [{"id": mid, "name": str(pref.get("display_name") or pref.get("name") or mid), "status": "not_listed"}
            for mid, pref in saved.items() if isinstance(mid, str) and isinstance(pref, dict)]


def _public_model_rows(provider: dict[str, Any], models: list[Any], *,
                       effective_type: str, official_endpoint: bool,
                       hidden_ids: set[str], credential_record: Any
                       ) -> tuple[list[dict[str, Any]], set[str]]:
    """Project each configured model once with shared runtime/drawer evidence."""
    from .model_review_proposals import _review_revision
    from .model_deployment_probe import supported_probe_kinds

    model_rows: list[dict[str, Any]] = []
    model_transports: set[str] = set()
    for raw_model in models:
        if isinstance(raw_model, str):
            raw_model = {"id": raw_model, "name": raw_model}
        if not isinstance(raw_model, dict):
            continue
        model = merge_official_model_profile(str(provider.get("preset_id") or "custom"), raw_model) if official_endpoint else dict(raw_model)
        from ..bailian_contract import restrict_connection_model_transport
        model = restrict_product_model_transport(str(provider.get("preset_id") or "custom"), str(provider.get("base_url") or ""), restrict_connection_model_transport(str(provider.get("base_url") or ""), model))
        model_transport = str(model.get("transport") or effective_type or "openai-compatible").strip().lower()
        automatic_capabilities = model_capability_from_row(
            model, native_anthropic=official_endpoint and model_transport == "anthropic-messages")
        # The model ID in a catalogue is not necessarily the actual invocation target.
        bound_model = dict(raw_model)
        bound_model["invocation_target"] = model.get("invocation_target") or model.get("id")
        effective_capabilities, effective_tasks, manual_state = bound_manual_capabilities(
            provider, bound_model, model_transport, credential_record, automatic_capabilities)
        from ..bailian_contract import effective_chat_transport, reasoning_contract, project_reasoning
        base_url = str(provider.get("base_url") or "")
        chat_path = str(provider.get("chat_completions_path") or "/chat/completions")
        wire_id = str(bound_model.get("invocation_target") or "")
        bound_transport = effective_chat_transport(base_url, chat_path, effective_type,
            str(model.get("transport") or "").strip().lower(), wire_id)
        contract = reasoning_contract(base_url, chat_path, bound_transport, wire_id)
        automatic_capabilities = project_reasoning(automatic_capabilities, contract)
        effective_capabilities = project_reasoning(effective_capabilities, contract)
        profile = public_profile(provider, bound_model, model_transport, credential_record)
        active_profile = tuple((name, value) for name, value in profile["fields"].items()
                               if profile["field_status"].get(name) == "active")
        # Resource ownership is distinct from current ACP execution.
        admission_model = SimpleNamespace(
                agent_candidate=model.get("agent_candidate"), task_types=effective_tasks,
                output_modalities=effective_capabilities["output_modalities"],
                active_profile=active_profile, manual_capability_fields=tuple(manual_state.get("sources", {})),
                wire_model_id=wire_id)
        if resource_model_exclusion(admission_model):
            continue
        chat_exclusion = agent_chat_exclusion(admission_model)
        model_transports.add(model_transport)
        stored_thinking = normalize_thinking_preference(model.get("thinking_preference"))
        model_rows.append({
            "id": str(model.get("id") or ""),
            "edit_revision": _review_revision(raw_model, provider, credential_record=credential_record),
            "name": str(model.get("name") or model.get("id") or ""),
            "display_name": str(model.get("display_name") or "").strip(),
            "provider_name": str(model.get("name") or model.get("id") or ""),
            "hidden": str(model.get("id") or "") in hidden_ids,
            "thinking_preference": "on" if contract is not None and not contract.can_disable else stored_thinking,
            "stored_thinking_preference": stored_thinking,
            "effective_transport": bound_transport,
            "transport": model_transport,
            "transport_label": transport_label(model_transport),
            "native_transport": model_transport not in {"openai-compatible", "openai-chat-completions"},
            "probe_support": supported_probe_kinds(bound_transport),
            "invocation_target": str(model.get("invocation_target") or model.get("id") or ""),
            "invocation_target_kind": str(model.get("invocation_target_kind") or "model"),
            "lifecycle": str(model.get("lifecycle") or "active"),
            "catalog_source": str(model.get("catalog_source") or model.get("capability_source") or "provider"),
            "task_types": list(model.get("task_types") or ["unknown"]),
            "agent_candidate": model.get("agent_candidate"),
            "acp_chat_exclusion": chat_exclusion,
            "classification_evidence": str(model.get("classification_evidence") or "unknown"),
            "classification_conflict": bool(model.get("classification_conflict", False)),
            "capability_evidence": dict(model.get("capability_evidence") or {}),
            "capability_conflicts": list(model.get("capability_conflicts") or ()),
            "native_reasoning_options": list(model.get("native_reasoning_options") or ()),
            "native_reasoning_default": str(model.get("native_reasoning_default") or ""),
            "capabilities": automatic_capabilities,
            "capabilities_preview": effective_capabilities,
            "task_types_preview": effective_tasks,
            "manual_capabilities": manual_state,
            "profile_notes": profile,
            "model_review_history": _public_model_review_history(raw_model),
        })
    return model_rows, model_transports


def _safe_provider(provider: dict[str, Any], store: CredentialStore, *,
                   credential_record: Any = _UNREAD_CREDENTIAL) -> dict[str, Any]:
    provider_id = str(provider.get("id") or "")
    ref = str(provider.get("credential_ref") or "").strip()
    if credential_record is _UNREAD_CREDENTIAL:
        try:
            credential_record = store.get(ref) if ref else ""
        except CredentialStoreError:
            credential_record = None
    configured = bool(ref and credential_record is not None)
    raw_models = provider.get("models") if isinstance(provider.get("models"), list) else []
    hidden_ids = _hidden_model_ids(provider)
    preset_id = str(provider.get("preset_id") or "custom")
    preset = provider_preset(preset_id)
    credential_required = bool(preset.requires_api_key) if preset is not None else True
    base_url = str(provider.get("base_url") or "")
    official_endpoint = official_endpoint_for_preset(preset, base_url)
    inferred_identity = connection_identity(preset_id, base_url)
    from ..provider_catalog import saved_connection_identity
    saved_identity = saved_connection_identity(preset_id, base_url, str(provider.get("product_id") or ""), str(provider.get("profile_id") or "")) if official_endpoint else None
    identity = (saved_identity or inferred_identity) if official_endpoint else ConnectionIdentity("custom", "compatible-endpoint", "default", "relay")
    platform_id, product_id, profile_id, entitlement = identity.platform_id, identity.product_id, identity.profile_id, identity.entitlement

    raw_type = str(provider.get("type") or "openai-compatible").strip().lower()
    effective_type = raw_type
    if official_endpoint and preset is not None and raw_type in {"openai-compatible", "openai-chat-completions", preset.transport}:
        effective_type = connection_default_transport(preset, base_url)
    elif (preset is not None and preset.id != "custom" and not official_endpoint
          and raw_type == preset.transport and raw_type not in {"openai-compatible", "openai-chat-completions"}):
        effective_type = "openai-compatible"

    model_rows, model_transports = _public_model_rows(
        provider, raw_models, effective_type=effective_type,
        official_endpoint=official_endpoint, hidden_ids=hidden_ids,
        credential_record=credential_record)
    if len(model_transports) > 1 or (model_transports and next(iter(model_transports)) != effective_type):
        strategy_label = "按模型优化"
    else:
        strategy_label = transport_label(effective_type)
    return {
        "id": provider_id,
        "enabled": _provider_enabled(provider),
        "instance_id": provider_id,
        "connection_revision": str(provider.get("connection_revision") or ""),
        "name": str(provider.get("name") or provider_id),
        "provider_family": _provider_family_name(provider),
        "type": effective_type,
        "transport_label": strategy_label,
        "provider_transport_label": transport_label(effective_type),
        "transport_modes": [transport_label(value) for value in sorted(model_transports)] or [transport_label(effective_type)],
        "native_transport": effective_type not in {"openai-compatible", "openai-chat-completions"} or any(row["native_transport"] for row in model_rows),
        "base_url": base_url,
        "model_count": len(model_rows),
        "legacy_excluded_model_count": len(raw_models) - len(model_rows),
        "active_model_count": sum(1 for row in model_rows if not row["hidden"]) if _provider_enabled(provider) else 0,
        "hidden_model_count": sum(1 for row in model_rows if row["hidden"]),
        "unlisted_models": _public_unlisted_models(provider),
        "preset_id": preset_id,
        "platform_id": platform_id,
        "product_id": product_id,
        "profile_id": profile_id,
        "entitlement": entitlement,
        "credential_kind_hint": str(provider.get("credential_kind_hint") or "unknown"),
        "connection_evidence": str(provider.get("connection_evidence") or "unverified"),
        "official_endpoint": official_endpoint,
        "models": model_rows,
        "credential": {"configured": configured, "required": credential_required, "ref": ref},
    }


def read_status_catalog(*, store: CredentialStore | None = None, verify_credentials: bool = True) -> tuple[
        list[dict[str, Any]], dict[str, Any], dict[str, Any],
        dict[str, str], dict[str, str]]:
    """Read one coherent on-disk configuration for the App's status views.

    A single initial dashboard visit used to open the same JSON file once for
    providers and four more times for display preferences. Credential state is
    still checked via the OS store, exactly once per configured provider; no
    secrets are included in the returned projection. This remains read-only.
    """
    raw = _read_raw()
    from ..cardinal_modules.catalog import installed
    if not installed("byom"):
        providers = []
    elif verify_credentials:
        providers = list_providers(store=store, raw=raw)
    else:
        store = store or _store()
        providers = [_safe_provider(p, store, credential_record=None)
                     for p in raw.get("providers", []) if isinstance(p, dict)]
        for provider in providers:
            provider["credential"]["configured"] = None
    return (
        providers,
        mode_settings(raw=raw),
        reasoning_language_settings(raw=raw),
        response_language_settings(raw=raw),
        ui_language_settings(raw=raw),
    )


def list_providers(*, store: CredentialStore | None = None, raw: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    from ..cardinal_modules.catalog import installed
    if not installed("byom"):
        return []
    store = store or _store()
    raw = _read_raw() if raw is None else raw
    return [_safe_provider(p, store) for p in raw.get("providers", []) if isinstance(p, dict)]


def mode_settings(*, raw: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = _read_raw() if raw is None else raw
    router = raw.get("mode") if isinstance(raw.get("mode"), dict) else {}
    try:
        fallback = default_pack()
    except PolicyPackError as exc:
        return {"pack": "", "policy": "", "pack_label": "", "policy_label": "", "catalog": public_policy_packs(), "error": str(exc)}
    pack_id, requested_policy = configured_mode_selection(router, fallback)
    pack = get_policy_pack(pack_id)
    if pack is not None and not pack.enabled:
        raise ConfigError(f"policy pack {pack.id!r} is not available yet")
    if pack is None:
        pack = fallback
        pack_id = pack.id
    policy_id = requested_policy or pack.default_policy
    policy = pack.policy(policy_id) or pack.policy(pack.default_policy)
    if policy is None:
        raise ConfigError(f"policy pack {pack.id!r} has no usable policy")
    prefs = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
    decision_mode, decision_model = settings_from_preferences(prefs)
    return {
        "form_decision": {"mode": decision_mode, "model": decision_model},
        "pack": pack.id,
        "pack_label": pack.display_name,
        "pack_short_name": pack.short_name,
        "policy": policy.id,
        "policy_label": policy.display_name,
        "policy_short_name": policy.display_name.removesuffix(" Type"),
        "max_agents": int(policy.orchestration.max_agents),
        "max_parallel": int(policy.orchestration.max_parallel),
        "worker_mode": str(policy.orchestration.worker_mode),
        "single_writer": bool(policy.orchestration.single_writer),
        "secondary_enabled": policy.secondary is not None,
        "secondary_always": bool(policy.secondary and policy.secondary.trigger.always),
        "catalog": public_policy_packs(),
    }


@_serialized_config_mutation
def set_mode_selection(policy: str, pack: str = "") -> dict[str, Any]:
    raw = _read_raw()
    router = raw.get("mode") if isinstance(raw.get("mode"), dict) else {}
    try:
        fallback = default_pack()
    except PolicyPackError as exc:
        raise ConfigError(str(exc)) from exc
    pack_id = str(pack).strip().lower() if pack else configured_mode_selection(router, fallback)[0]
    selected_pack = get_policy_pack(pack_id)
    if selected_pack is None:
        raise ConfigError(f"policy pack {pack_id!r} is not installed")
    if not selected_pack.enabled:
        raise ConfigError(f"policy pack {selected_pack.id!r} is not available yet")
    value = str(policy or selected_pack.default_policy).strip().lower()
    try:
        selected_pack, selected_policy = resolve_policy(pack_id, value)
    except PolicyPackError as exc:
        raise ConfigError(str(exc)) from exc
    selected_mode = {"id": selected_pack.id, "type": selected_policy.id}
    # Re-selecting an already active Type must not rewrite providers.json.
    # In particular, avoid a pointless Windows replace race on repeated clicks.
    if raw.get("mode") == selected_mode:
        return mode_settings()
    raw["mode"] = selected_mode
    # Mode/Type policy and concrete-model defaults are independent axes. Changing
    # the active Mode must not erase provider/model preferences that may be used
    # by explicit concrete-model sessions or fallback control surfaces.
    _write_raw(raw)
    return mode_settings()


def set_mode_pack(pack: str) -> dict[str, Any]:
    """Switch packs atomically, selecting the new pack's declared default."""
    selected = get_policy_pack(str(pack or "").strip().lower())
    if selected is None:
        raise ConfigError(f"policy pack {pack!r} is not installed")
    return set_mode_selection(selected.default_policy, selected.id)


def reasoning_language_settings(*, raw: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the global reasoning-presentation language preference."""
    raw = _read_raw() if raw is None else raw
    preferences = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
    value = normalize_reasoning_language(preferences.get("reasoning_language", "auto"))
    return {
        "reasoning_language": value,
        "options": [
            {"value": "auto", "label": "自动（跟随用户）"},
            {"value": "zh-CN", "label": "简体中文"},
            {"value": "zh-TW", "label": "繁體中文"},
            {"value": "en", "label": "English"},
            {"value": "ja", "label": "日本語"},
            {"value": "ko", "label": "한국어"},
        ],
    }


def _save_language_preference(key: str, normalized: str) -> None:
    raw = _read_raw()
    prefs = dict(raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {})
    prefs[key] = normalized
    raw["preferences"] = prefs
    _write_raw(raw)


@_serialized_config_mutation
def set_reasoning_language_preference(value: str) -> dict[str, Any]:
    """Persist provider-neutral reasoning-presentation language."""
    _save_language_preference("reasoning_language", normalize_reasoning_language(value))
    return reasoning_language_settings()



@_serialized_config_mutation
def set_context_limit(value: Any) -> dict[str, Any]:
    from ..cardinal.cardinal_context import normalize_context_limit
    limit = normalize_context_limit(value)
    raw = _read_raw()
    prefs = dict(raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {})
    prefs["context_limit"] = limit if limit is not None else "auto"
    raw["preferences"] = prefs
    _write_raw(raw)
    return {"value": str(limit) if limit is not None else "auto"}

def exploration_settings() -> dict[str, bool]:
    raw = _read_raw()
    prefs = raw.get("preferences")
    return {"value": isinstance(prefs, dict) and prefs.get("exploration_enabled") is True}


@_serialized_config_mutation
def set_exploration_preference(value: Any) -> dict[str, bool]:
    if type(value) is not bool:
        raise ValueError("Exploration consent must be a boolean")
    raw = _read_raw()
    prefs = dict(raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {})
    prefs["exploration_enabled"] = value
    raw["preferences"] = prefs
    _write_raw(raw)
    return {"value": value}


def form_decision_settings() -> dict[str, str]:
    raw = _read_raw()
    prefs = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
    mode, model = settings_from_preferences(prefs)
    return {"mode": mode, "model": model}


@_serialized_config_mutation
def set_form_decision_settings(mode: Any, model: Any, expected: Any) -> dict[str, str]:
    if mode not in ("local", "ai") or not isinstance(model, str) or len(model) > 512:
        raise ValueError("Invalid form decision configuration")
    if mode == "local":
        model = ""
    elif not model.strip() or model.strip().lower() == "auto":
        raise ValueError("An explicit decision model is required")
    current = form_decision_settings()
    if not isinstance(expected, dict) or expected != current:
        raise ValueError("Form decision settings changed; refresh before saving")
    if mode == "ai":
        from ..config import load_config
        config = load_config()
        if model not in {public_id for public_id, _ in config.public_models}:
            raise ValueError("Decision model must be an available general model")
    raw = _read_raw()
    prefs = dict(raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {})
    prefs.update(form_decision_mode=mode, form_decision_model=model)
    raw["preferences"] = prefs
    _write_raw(raw)
    return form_decision_settings()


def ui_language_settings(*, raw: dict[str, Any] | None = None) -> dict[str, str]:
    raw = _read_raw() if raw is None else raw
    prefs = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
    try:
        value = normalize_ui_language(prefs.get("ui_language", "auto"))
    except ValueError:
        value = "auto"
    return {"value": value}


@_serialized_config_mutation
def set_ui_language_preference(value: str) -> dict[str, str]:
    normalized = normalize_ui_language(value)
    _save_language_preference("ui_language", normalized)
    return {"value": normalized}


@_serialized_config_mutation
def set_response_language_preference(value: str) -> dict[str, str]:
    from ..cardinal.reasoning_language import normalize_supported_language
    normalized = normalize_supported_language(value)
    _save_language_preference("response_language", normalized)
    return {"value": normalized}


def response_language_settings(*, raw: dict[str, Any] | None = None) -> dict[str, str]:
    from ..cardinal.reasoning_language import normalize_supported_language
    raw = _read_raw() if raw is None else raw
    prefs = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
    try:
        value = normalize_supported_language(prefs.get("response_language", "auto"))
    except ValueError:
        value = "auto"
    return {"value": value}


def list_provider_presets() -> list[dict[str, Any]]:
    return public_presets()


def list_provider_platforms() -> list[dict[str, Any]]:
    """Return the structured Platform -> Product -> Profile catalogue."""
    return public_platforms()


def _saved_manual_ids(provider: dict[str, Any]) -> list[str]:
    """Include pre-r41 manual entries when migrating an existing connection."""
    rows = provider.get("models") if isinstance(provider.get("models"), list) else []
    legacy = [row["id"] for row in rows if isinstance(row, dict)
              and row.get("catalog_source") == "manual" and isinstance(row.get("id"), str)]
    explicit = provider.get("manual_model_ids")
    saved = explicit if isinstance(explicit, list) else []
    return list(dict.fromkeys(mid for mid in [*saved, *legacy] if isinstance(mid, str)))[:300]


def _merge_manual_catalogue(models: list[DiscoveredModel], model_ids: list[str]) -> list[DiscoveredModel]:
    """Keep explicit catalogue entries when live /models is partial.

    Live metadata wins for matching IDs. Unknown manually named models do not
    inherit the capability/verification of any other model or provider.
    """
    from .model_intelligence import classify_model_record

    seen = {model.id for model in models}
    result = list(models)
    for raw in model_ids[:300]:
        if not isinstance(raw, str):
            continue
        mid = raw.strip()
        if not mid or len(mid) > 256 or any(ord(ch) < 32 for ch in mid) or mid in seen:
            continue
        classification = classify_model_record({"id": mid})
        result.append(DiscoveredModel(
            mid, mid, capability_source="manual", invocation_target=mid,
            catalog_source="manual", task_types=classification.task_types,
            agent_candidate=classification.agent_candidate,
            classification_evidence="manual-id-unverified",
        ))
        seen.add(mid)
    return result


def _cached_discovered_models(provider: dict[str, Any] | None) -> list[DiscoveredModel]:
    """Use the last successful saved catalogue when live discovery is down."""
    if not isinstance(provider, dict):
        return []
    result: list[DiscoveredModel] = []
    for raw in provider.get("models") or []:
        if not isinstance(raw, dict) or not str(raw.get("id") or "").strip():
            continue
        safe_raw = discard_legacy_bundled_capabilities(raw, preset_id=str(provider.get("preset_id") or ""))
        cap = model_capability_from_row(safe_raw)
        reasoning = cap["reasoning"]
        cached_row = dict(safe_raw)
        cached_row["catalog_source"] = "cache"
        cached_routing = dict(raw.get("routing") or {}) if isinstance(raw.get("routing"), dict) else {}
        cached_routing.pop("source", None)
        cached_routing.pop("confidence", None)
        cached_routing.pop("provenance", None)
        if cached_routing:
            cached_row["routing"] = cached_routing
        routing = model_routing_from_row(cached_row)
        model_id = str(raw.get("id") or "").strip()
        result.append(DiscoveredModel(
            id=model_id,
            name=str(raw.get("name") or model_id),
            context_window=cap.get("context_window"),
            max_output_tokens=cap.get("max_output_tokens"),
            input_modalities=tuple(cap.get("input_modalities") or ()),
            output_modalities=tuple(cap.get("output_modalities") or ()),
            **model_reasoning_fields(reasoning),
            capability_source=str(safe_raw.get("capability_source") or reasoning.get("source") or "cache"),
            tool_use=cap.get("tool_use") if isinstance(cap.get("tool_use"), bool) else None,
            transport=str(raw.get("transport") or "").strip().lower(),
            invocation_target=str(raw.get("invocation_target") or model_id),
            invocation_target_kind=str(raw.get("invocation_target_kind") or "model"),
            lifecycle=str(raw.get("lifecycle") or "active"),
            catalog_source="cache",
            task_types=tuple(raw.get("task_types") or ("unknown",)),
            agent_candidate=raw.get("agent_candidate") if isinstance(raw.get("agent_candidate"), bool) else None,
            classification_evidence=str(raw.get("classification_evidence") or "cache"),
            classification_conflict=bool(raw.get("classification_conflict", False)),
            capability_evidence=tuple(sorted((safe_raw.get("capability_evidence") or {}).items())),
            capability_conflicts=tuple(raw.get("capability_conflicts") or ()),
            native_reasoning_options=tuple(raw.get("native_reasoning_options") or ()),
            native_reasoning_default=str(raw.get("native_reasoning_default") or ""),
            **model_routing_fields(routing),
        ))
    return result


def _cached_provider_candidate(preset_id: str, base_url: str, instance_id: str) -> dict[str, Any] | None:
    raw = _read_raw()
    providers = raw.get("providers") if isinstance(raw.get("providers"), list) else []
    if str(instance_id or "").strip():
        wanted = _normalize_instance_id(instance_id)
        return _find_provider_row(raw, wanted)
    current = str(base_url or "").rstrip("/")
    return next((
        p for p in providers
        if isinstance(p, dict)
        and str(p.get("preset_id") or "custom") == str(preset_id or "custom")
        and str(p.get("base_url") or "").rstrip("/") == current
    ), None)


def _preserve_model_thinking_preferences(existing: dict[str, Any] | None, models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep user choices when IDs disappear from (and return to) a live catalogue.

    A missing /models entry is *not* evidence of retirement. Only explicit user
    choices are archived, never the entire automatic catalogue. Archived IDs are
    excluded from runtime routing because only `models` is the active catalogue.
    """
    if not isinstance(existing, dict):
        return models
    old = {str(row.get("id")): row for row in existing.get("models", [])
           if isinstance(row, dict) and str(row.get("id") or "")}
    saved = existing.get("unlisted_model_preferences")
    archive = {mid: dict(row) for mid, row in saved.items()
               if isinstance(mid, str) and isinstance(row, dict)} if isinstance(saved, dict) else {}
    ids = {str(row.get("id") or "") for row in models}
    for mid, row in old.items():
        if mid not in ids:
            choices = {key: row[key] for key in ("manual_capabilities", "profile_notes")
                       if isinstance(row.get(key), (dict, list)) and row[key]}
            preference = normalize_thinking_preference(row.get("thinking_preference"))
            if preference != "auto":
                choices["thinking_preference"] = preference
            if isinstance(row.get("display_name"), str) and row["display_name"].strip():
                choices["display_name"] = row["display_name"].strip()
            if choices:
                archive[mid] = {"name": str(row.get("name") or mid), **choices}
    for row in models:
        mid = str(row.get("id") or "")
        previous = old.get(mid) or archive.get(mid)
        if isinstance(previous, dict):
            row["thinking_preference"] = normalize_thinking_preference(previous.get("thinking_preference"))
            if isinstance(previous.get("display_name"), str) and previous["display_name"].strip():
                row["display_name"] = previous["display_name"].strip()
            for key in ("manual_capabilities", "profile_notes"):
                if isinstance(previous.get(key), (dict, list)) and previous[key]:
                    row[key] = previous[key]
        archive.pop(mid, None)
    if archive:
        existing["unlisted_model_preferences"] = archive
    else:
        existing.pop("unlisted_model_preferences", None)
    return models


@_serialized_config_mutation
def set_model_capability_override(
    provider_id: str, model_id: str, field: str | list[dict[str, Any]], *,
    mode: str = "auto", value: Any = None, store: CredentialStore | None = None,
    profile_changes: list[dict[str, Any]] | None = None,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """Atomically save routed claims and supplementary profile notes."""
    store = store or _store()
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError("unknown provider")
    credential_record = read_deployment_credential(provider, store)
    if expected_revision is not None:
        from .model_review_proposals import _review_revision
        target = next((m for m in provider.get("models", ()) if isinstance(m, dict) and m.get("id") == model_id), None)
        if target is None or not isinstance(expected_revision, str) or expected_revision != _review_revision(target, provider, credential_record=credential_record):
            raise ConfigError("model was changed; reload before saving")
    public = _safe_provider(provider, store, credential_record=credential_record)
    changes = field if isinstance(field, list) else [
        {"field": field, "mode": mode, **({"value": value} if mode == "manual" else {})}
    ]
    extra = validate_profile_changes(profile_changes or [])
    if changes:
        write_manual_overrides(provider, model_id, changes, store=store, public=public,
                               credential_record=credential_record)
    if extra:
        write_profile_changes(provider, model_id, extra, public=public,
                              credential_record=credential_record)
    if not changes and not extra:
        raise ConfigError("empty capability and profile changes")
    _write_raw(raw)
    return _safe_provider(provider, store, credential_record=credential_record)


set_model_capability_overrides = set_model_capability_override


def _editable_model_row(provider: dict[str, Any], provider_id: str, model_id: str) -> dict[str, Any]:
    """Locate a model without changing editor error messages or stored order."""
    rows = provider.get("models") if isinstance(provider.get("models"), list) else []
    target = next((m for m in rows if isinstance(m, dict) and str(m.get("id") or "") == model_id), None)
    if not isinstance(target, dict):
        raise ConfigError(f"unknown model {model_id!r} for provider {provider_id!r}")
    return target


@_serialized_config_mutation
def set_model_thinking_preference(
    provider_id: str, model_id: str, preference: str, *, store: CredentialStore | None = None
) -> dict[str, Any]:
    """Persist one model's BYO deep-thinking policy (auto/on/off)."""
    store = store or _store()
    value = str(preference or "").strip().lower()
    if value not in {"auto", "on", "off"}:
        raise ConfigError("thinking preference must be one of: auto, on, off")
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    target = _editable_model_row(provider, provider_id, model_id)
    # Use the same deployment-bound effective capability view as the drawer and
    # ACP runtime. A user declaration may narrow or expand a discovered fact;
    # stale declarations must not authorize a control on a new deployment.
    public_model = next(
        (row for row in _safe_provider(provider, store)["models"] if row["id"] == model_id),
        None,
    )
    thinking = (public_model or {}).get("capabilities_preview", {}).get("reasoning", {}).get("thinking", {})
    if value != "auto" and (thinking.get("supported") is not True or thinking.get("can_disable") is not True):
        raise ConfigError(f"model {model_id!r} does not support a user-selectable deep-thinking switch")
    target["thinking_preference"] = value
    _write_raw(raw)
    return _safe_provider(provider, store)


# Longest allowed custom model display name, matched by the frontend input.
_MODEL_DISPLAY_NAME_MAX = 80


@_serialized_config_mutation
def set_model_display_name(
    provider_id: str, model_id: str, display_name: str, *, store: CredentialStore | None = None
) -> dict[str, Any]:
    """Persist one model's user-chosen display name (empty string clears it).

    The provider-reported ``name`` and the model ``id``/invocation target are
    never touched, so clearing the display name restores the original label and
    neither wire routing nor manual-capability bindings are disturbed.
    """
    store = store or _store()
    value = str(display_name or "").strip()
    if len(value) > _MODEL_DISPLAY_NAME_MAX:
        raise ConfigError(f"display name must be at most {_MODEL_DISPLAY_NAME_MAX} characters")
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    target = _editable_model_row(provider, provider_id, model_id)
    if value:
        target["display_name"] = value
    else:
        target.pop("display_name", None)
    _write_raw(raw)
    return _safe_provider(provider, store)


@_serialized_config_mutation
def reorder_provider_models(
    provider_id: str, model_ids: list[str], *, expected_model_ids: list[str] | None = None,
    store: CredentialStore | None = None
) -> dict[str, Any]:
    """Reorder one provider's models to the given id sequence.

    ``model_ids`` must be exactly the provider's current model ids, as a
    permutation. The runtime model list (and therefore the right-bottom picker
    order) follows the stored array order, so rewriting it reorders every
    human-facing surface. Any id not supplied, or an unknown/duplicate id, is
    rejected so no model is silently dropped.
    """
    store = store or _store()
    if not isinstance(model_ids, list) or not all(isinstance(mid, str) for mid in model_ids):
        raise ConfigError("model order must be a list of model ids")
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    rows = provider.get("models") if isinstance(provider.get("models"), list) else []
    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not str(row.get("id") or ""):
            raise ConfigError("provider contains an invalid model; cannot safely reorder")
        mid = str(row["id"])
        if mid in by_id:
            raise ConfigError("provider contains duplicate model ids; cannot safely reorder")
        by_id[mid] = row
    if expected_model_ids is not None:
        if (not isinstance(expected_model_ids, list)
                or not all(isinstance(mid, str) for mid in expected_model_ids)
                or expected_model_ids != [str(row['id']) for row in rows]):
            raise ConfigError('model order changed on disk; reload before reordering')
    requested = [mid for mid in model_ids]
    if sorted(requested) != sorted(by_id):
        raise ConfigError("model order must list every current model id exactly once")
    provider["models"] = [by_id[mid] for mid in requested]
    _write_raw(raw)
    return _safe_provider(provider, store)


def _discover_with_root_fallback(
    preset: Any, base_url: str, api_key: str, *, refresh_public_metadata: bool = False,
    include_non_agent: bool = False,
) -> tuple[str, str, str, list[DiscoveredModel]]:
    """Keep working root APIs, but recognize New API/One API's /v1 model path.

    Only a root-level *custom* endpoint gets a second same-origin probe; a
    user-specified non-root base is never silently rewritten.
    """
    from urllib.parse import urlsplit
    try:
        identity, name, models = _discover_for_preset(
            preset, base_url, api_key, refresh_public_metadata=refresh_public_metadata,
            include_non_agent=include_non_agent,
        )
        return base_url, identity, name, models
    except DiscoveryError as first_error:
        parts = urlsplit(base_url)
        if str(getattr(preset, "id", "")) != "custom" or parts.path.rstrip("/") or parts.query or parts.fragment:
            raise
        alternative = base_url.rstrip("/") + "/v1"
        try:
            identity, name, models = _discover_for_preset(
                preset, alternative, api_key, refresh_public_metadata=refresh_public_metadata,
                include_non_agent=include_non_agent,
            )
            return alternative, identity, name, models
        except DiscoveryError as second_error:
            raise DiscoveryError(
                f"{first_error}; also tried {alternative}/models: {second_error}"
            ) from second_error


def _prepare_provider_connection(
    preset_id: str, base_url: str, api_key: str, *, transport: str = "",
) -> tuple[Any, str, Any]:
    """Validate one connection and resolve its selected/default product endpoint.

    Both the read-only probe and the saved connection must apply these same
    credential and endpoint admission rules before attempting discovery.
    """
    from ..provider_catalog import retired_connection_message
    retired = retired_connection_message(base_url)
    if retired:
        raise ConfigError(retired)
    preset = provider_preset(preset_id) or provider_preset("custom")
    assert preset is not None
    if not preset.available:
        raise ConfigError(preset.note or f"provider preset {preset.id} is not available in this release")
    base_url = str(base_url or preset.default_base_url or "").strip().rstrip("/")
    if not base_url:
        raise ConfigError("base_url is required")
    if not isinstance(api_key, str):
        raise ConfigError("api_key must be a string")
    if preset.requires_api_key and not api_key:
        raise ConfigError(f"{preset.display_name} requires an API key")

    rejection = credential_rejection_message(preset.id, api_key)
    if rejection:
        raise ConfigError(rejection)
    try:
        credential_profile = credential_connection_profile(preset.id, api_key, base_url)
    except ProviderProductCatalogError as exc:
        raise ConfigError(str(exc)) from exc
    if credential_profile is not None:
        base_url = credential_profile[2].base_url.rstrip("/")
    if official_endpoint_for_preset(preset, base_url):
        base_url = migrate_official_base_url(preset, base_url)
    if preset.transport == "bedrock-converse" and not official_endpoint_for_preset(preset, base_url):
        raise ConfigError("Bedrock requires an official regional runtime HTTPS endpoint")
    if transport:
        selected = transport.strip().lower()
        if selected not in (preset.transport, *preset.alternative_transports):
            raise ConfigError("selected protocol is not available for this provider")
        if selected != preset.transport:
            if not official_endpoint_for_preset(preset, base_url):
                raise ConfigError("alternate native protocol requires an official endpoint")
            preset = replace(preset, transport=selected)
    return preset, base_url, credential_profile


def _resolved_commercial_identity(preset: Any, base_url: str, hint: Any) -> ConnectionIdentity:
    if not _is_official_base(preset, base_url):
        return ConnectionIdentity("custom", "compatible-endpoint", "default", "relay")
    if hint is not None and hint[2].base_url.rstrip("/") == base_url.rstrip("/"):
        platform, product, profile = hint
        return ConnectionIdentity(platform.id, product.id, profile.id, profile.entitlement)
    return connection_identity(preset.id, base_url)


def _subscription_validation_request(base_url: str, api_key: str, model: str, *, interactive_test: dict | None = None) -> bool:
    """Return false only on explicit authentication rejection. Never retry uncertain work."""
    import urllib.request
    import urllib.error
    from http.client import HTTPException
    from ..provider_products import COMMERCIAL_SCOPE_ENFORCED, interactive_plan_endpoint
    if COMMERCIAL_SCOPE_ENFORCED and interactive_plan_endpoint(base_url) and interactive_test is None:
        raise ConfigError("该官方套餐限制非交互生成调用；请使用官方 Base URL 与目录或手工模型配置。")
    test = interactive_test or {}
    payload = {"model": model, "messages": [{"role": "user", "content": "Reply OK."}],
               test.get("token_field", "max_tokens"): 32, "stream": False, **test.get("extra_body", {})}
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if test.get("auth") == "api-key":
        headers["api-key"] = api_key
    else:
        headers["Authorization"] = "Bearer " + api_key
    request = urllib.request.Request(base_url + "/chat/completions", data=json.dumps(payload).encode(),
        headers=headers, method="POST")
    try:
        with secure_http.open_request(request, timeout=10) as response:
            raw = response.read(131073)
        if len(raw) > 131072:
            raise ValueError("response too large")
        body = json.loads(raw)
        choice = body["choices"][0]
        message = choice["message"]
        if body.get("error") or message.get("role") != "assistant" or not (message.get("content") or message.get("reasoning_content")):
            raise ValueError("invalid completion")
        return True
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return False
        raise ConfigError(f"官方套餐验证返回 HTTP {exc.code}；未保存凭据，未继续探测其他付费路径。") from None
    except (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise ConfigError("官方套餐验证结果不确定；未保存凭据，未重复生成请求。请检查网络、套餐地区及配额后重试。") from None


def _subscription_validation(preset_id, base_url, api_key, *, auto_detect, allowed, eligible=None):
    if not allowed or not isinstance(api_key, str):
        return None
    from ..provider_catalog import subscription_probe_candidates
    candidates = subscription_probe_candidates(preset_id, api_key, str(base_url or ""), auto_detect)
    if eligible is not None:
        candidates = tuple((record, test) for record, test in candidates if record in eligible)
    if not candidates:
        return None
    for record, test in candidates:
        profile = record[2]
        model = test["model"]
        # Explicit interactive Test/Add only, with immutable first-party policy.
        # A failed GET does not establish entitlement. No pay-as-you-go probe.
        if _subscription_validation_request(profile.base_url, api_key, model, interactive_test=test):
            tested = DiscoveredModel(model, model, input_modalities=("text",), output_modalities=("text",),
                catalog_source="inference-probe", agent_candidate=True, task_types=("agent_chat",),
                classification_evidence="inference-response")
            models = [tested] + [DiscoveredModel(mid, mid, catalog_source="bundled-fallback",
                agent_candidate=True, task_types=("agent_chat",), classification_evidence="official-plan-snapshot")
                for mid in profile.static_model_ids if mid != model]
            return profile.base_url, record, (record[0].id, record[0].display_name, models)
    raise ConfigError("官方套餐候选端点均拒绝认证；未保存凭据。请检查套餐专用 Key 及所属地区。")


def _connection_evidence(models):
    if any(m.catalog_source == "inference-probe" for m in models):
        return "inference-response"
    if any(m.catalog_source == "provider-discovery" for m in models):
        return "catalogue-response"
    return "unverified"


def _auto_detect_connection(preset_id: str, base_url: str, api_key: str, *, allow_inference_probe=False, auto_detect=True):
    """Shared read-only-first identification, with bounded interactive plan fallback."""
    if not isinstance(api_key, str):
        raise ConfigError("api_key must be a string")
    from concurrent.futures import ThreadPoolExecutor
    from ..provider_catalog import automatic_connection_candidates, regional_catalog_endpoint
    from .discovery import strict_catalog_requests
    candidates = automatic_connection_candidates(preset_id, api_key, str(base_url or "")) if auto_detect else ()
    # Single ordinary endpoint already has the normal native catalogue path;
    # explicit plan endpoints may need an authorized fallback after discovery.
    if not candidates:
        return base_url, None, None
    if len(candidates) == 1 and candidates[0][2].entitlement != "subscription":
        return base_url, None, None

    def discover(record):
        _, product, profile = record
        return discover_models(profile.base_url, api_key, timeout_seconds=5,
            endpoint=regional_catalog_endpoint(product.adapter_transport, profile.base_url) or profile.discovery_url,
            auth_style=profile.discovery_auth, extra_headers=dict(profile.discovery_headers), include_non_agent=True)

    def probe(record):
        try:
            with strict_catalog_requests():
                discovered = discover(record)
            return record if discovered[2] else None
        except (DiscoveryError, OSError, ValueError):
            return None
    with ThreadPoolExecutor(max_workers=min(4, len(candidates))) as pool:
        matches = [r for r in pool.map(probe, candidates) if r is not None]
    # Same product across multiple regions: the declared default wins if it
    # responded; otherwise use the first responding official region. Never
    # use region ordering to silently choose between distinct billing products.
    if matches and len({r[1].id for r in matches}) == 1:
        for record in matches:
            try:
                discovered = discover(record)
                if not discovered[2]:
                    raise DiscoveryError("empty model catalogue")
                return record[2].base_url, record, discovered
            except (DiscoveryError, OSError, ValueError):
                # GET is safe to retry on another matching region. Never save a
                # partial catalogue as complete.
                continue
    # No speculative paid fallback if a different billing family responded.
    eligible = matches or candidates
    if all(r[2].entitlement == "subscription" for r in eligible):
        validated = _subscription_validation(preset_id, base_url, api_key, auto_detect=auto_detect,
                                             allowed=allow_inference_probe, eligible=eligible)
        if validated is not None:
            return validated
    if matches and len({r[1].id for r in matches}) == 1:
        raise ConfigError("已识别官方接入方式，但无法完整读取模型目录；未保存凭据。")
    options = " / ".join(r[2].base_url for r in (matches or candidates))
    raise ConfigError("官方接入未能确认（可能不支持模型列表、凭据无效或商业权益不明确）；未保存凭据。候选：" + options)


_TEST_PROOF_LOCK = threading.Lock()
_TEST_PROOF_SECRET = secrets.token_bytes(32)
_TEST_PROOFS: dict[tuple, tuple] = {}


def _test_proof_key(preset_id, base_url, api_key, transport):
    return (str(config_path()), preset_id, str(base_url).rstrip("/"), transport,
            hmac.digest(_TEST_PROOF_SECRET, api_key.encode(), "sha256"))


def _remember_test_proof(preset_id, base_url, api_key, transport, record, models):
    with _TEST_PROOF_LOCK:
        now = time.monotonic()
        for key, value in list(_TEST_PROOFS.items()):
            if value[0] <= now:
                del _TEST_PROOFS[key]
        if len(_TEST_PROOFS) >= 32:
            _TEST_PROOFS.pop(next(iter(_TEST_PROOFS)))
        _TEST_PROOFS[_test_proof_key(preset_id, base_url, api_key, transport)] = (now + 120, record, models)


def _consume_test_proof(preset_id, base_url, api_key, transport):
    with _TEST_PROOF_LOCK:
        proof = _TEST_PROOFS.pop(_test_proof_key(preset_id, base_url, api_key, transport), None)
    return proof[1:] if proof and proof[0] > time.monotonic() else (None, None)


def probe_provider_connection(*, base_url: str, api_key: str, preset_id: str = "custom", transport: str = "", auto_detect: bool = True, allow_inference_probe: bool = False) -> dict[str, Any]:
    """Validate one Provider connection without persisting config or credentials."""
    if isinstance(api_key, str):
        api_key = api_key.strip()
    base_url, detected, detected_models = _auto_detect_connection(preset_id, base_url, api_key, allow_inference_probe=allow_inference_probe, auto_detect=auto_detect)
    preset, base_url, credential_profile = _prepare_provider_connection(preset_id, base_url, api_key, transport=transport)
    if detected and base_url != detected[2].base_url:
        raise ConfigError("Automatic endpoint conflicts with local provider profile; use explicit settings.")
    credential_profile = detected or credential_profile

    try:
        if detected_models is not None:
            discovered_id, discovered_name, models = detected_models
        else:
            base_url, discovered_id, discovered_name, models = _discover_with_root_fallback(
                preset, base_url, api_key, include_non_agent=True,
            )
        if not models:
            raise DiscoveryError("model catalogue returned no usable models")
    except DiscoveryError as exc:
        validated = _subscription_validation(preset_id, base_url, api_key, auto_detect=False, allowed=allow_inference_probe)
        if validated is None:
            message = str(exc)
            if api_key:
                message = message.replace(api_key, "[REDACTED]")
            raise DiscoveryError(message) from exc
        base_url, detected, (discovered_id, discovered_name, models) = validated
        credential_profile = detected
    if not models:
        raise DiscoveryError("model catalogue returned no usable models")

    effective_transport = connection_default_transport(preset, base_url) if _is_official_base(preset, base_url) else "openai-compatible"
    identity = _resolved_commercial_identity(preset, base_url, credential_profile)
    if detected is not None and _connection_evidence(models) == "inference-response":
        _remember_test_proof(preset_id, base_url, api_key, transport, detected, (discovered_id, discovered_name, models))
    return {
        "ok": True,
        "platform_id": identity.platform_id, "product_id": identity.product_id,
        "profile_id": identity.profile_id, "entitlement": identity.entitlement,
        "credential_kind_hint": credential_kind_hint(identity.platform_id, api_key) if identity.entitlement != "relay" else "unknown",
        "provider_id": identity.platform_id if identity.entitlement != "relay" else (discovered_id or preset.id),
        "provider_name": discovered_name or preset.display_name,
        "base_url": base_url,
        "connection_evidence": _connection_evidence(models),
        "transport_label": transport_label(effective_transport),
        "model_count": len(models),
        "agent_model_count": sum(1 for model in models if model.agent_candidate),
        "specialist_model_count": sum(1 for model in models if model.agent_candidate is False),
        "unknown_model_count": sum(1 for model in models if model.agent_candidate is None),
    }


def configure_provider(
    *,
    base_url: str,
    api_key: str,
    store: CredentialStore | None = None,
    provider_name: str = "",
    preset_id: str = "custom",
    manual_models: list[str] | None = None,
    instance_id: str = "",
    create_new: bool = False,
    transport: str = "",
    auto_detect: bool = True,
    allow_inference_probe: bool = False,
) -> dict[str, Any]:
    """Discover/save a provider instance using its safest verified transport.

    Official endpoints use their provider-native adapter when Kiro BYO has one.
    A user-edited endpoint falls back to OpenAI-compatible transport instead of
    assuming a relay implements the vendor's native protocol.
    """

    store = store or _store()
    if isinstance(api_key, str):
        api_key = api_key.strip()
    detected, detected_models = (None, None)
    if allow_inference_probe and not auto_detect and isinstance(api_key, str):
        detected, detected_models = _consume_test_proof(preset_id, base_url, api_key, transport)
    if detected is None:
        base_url, detected, detected_models = _auto_detect_connection(preset_id, base_url, api_key, allow_inference_probe=allow_inference_probe, auto_detect=auto_detect)
    preset, base_url, credential_profile = _prepare_provider_connection(preset_id, base_url, api_key, transport=transport)
    if detected and base_url != detected[2].base_url:
        raise ConfigError("Automatic endpoint conflicts with local provider profile; use explicit settings.")
    credential_profile = detected or credential_profile

    cached_candidate = None if create_new and not instance_id else _cached_provider_candidate(preset.id, base_url, instance_id)
    if isinstance(cached_candidate, dict):
        cached_ref = str(cached_candidate.get("credential_ref") or "")
        cached_type = connection_default_transport(preset, base_url) if _is_official_base(preset, base_url) else "openai-compatible"
        if (str(cached_candidate.get("base_url") or "").rstrip("/") != base_url
                or str(cached_candidate.get("preset_id") or "custom") != preset.id
                or str(cached_candidate.get("type") or "openai-compatible") != cached_type
                or decode_provider_secrets(store.get(cached_ref) if cached_ref else None).api_key != api_key):
            cached_candidate = None
    models: list[DiscoveredModel] = []
    discovered_id = ""
    discovered_name = ""
    discovery_error: DiscoveryError | None = None
    try:
        if detected_models is not None:
            discovered_id, discovered_name, models = detected_models
            profiled = {m.id: m for m in _profile_discovered_models(preset.id, [m for m in models if m.agent_candidate])}
            models = [profiled.get(m.id, m) for m in models]
        else:
            base_url, discovered_id, discovered_name, models = _discover_with_root_fallback(
                preset, base_url, api_key, refresh_public_metadata=False,
                include_non_agent=True,
            )
    except DiscoveryError as exc:
        discovery_error = exc
        models = _cached_discovered_models(cached_candidate)
        if models:
            discovered_id, discovered_name = infer_provider_identity(base_url)

    if not models and not manual_models:
        validated = _subscription_validation(preset_id, base_url, api_key, auto_detect=False, allowed=allow_inference_probe)
        if validated is not None:
            base_url, credential_profile, (discovered_id, discovered_name, models) = validated
    if manual_models:
        # A partially successful /models response must not discard user IDs.
        models = _merge_manual_catalogue(models, manual_models)
        if not discovered_id:
            discovered_id, discovered_name = infer_provider_identity(base_url)
    if not models:
        discovery_error = discovery_error or DiscoveryError("model catalogue returned no usable models")
        message = str(discovery_error)
        if api_key:
            message = message.replace(api_key, "[REDACTED]")
        raise DiscoveryError(message + "; provide model ids manually if this provider does not expose a compatible model catalogue") from discovery_error

    return _commit_configured_provider(
        base_url=base_url, api_key=api_key, store=store,
        provider_name=provider_name, preset=preset, instance_id=instance_id,
        create_new=create_new, credential_profile=credential_profile,
        discovered_id=discovered_id, discovered_name=discovered_name,
        models=models, manual_model_ids=manual_models or [],
    )


@_serialized_config_mutation
def _commit_configured_provider(
    *, base_url: str, api_key: str, store: CredentialStore,
    provider_name: str, preset: Any, instance_id: str,
    create_new: bool, credential_profile: Any,
    discovered_id: str, discovered_name: str, models: list[DiscoveredModel],
    manual_model_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Commit an already-discovered catalogue under the shared config lock.

    Re-read the latest persisted configuration here so model discovery never
    holds the cross-process config lock or overwrites unrelated changes.
    """
    # Normalize older configs before marking the config as schema v1.
    migrate_plaintext_credentials(store=store)
    raw = _read_raw()
    providers = raw.setdefault("providers", [])
    if not isinstance(providers, list):
        raise ConfigError("providers must be an array")

    # ``preset_id`` is the vendor/transport family; ``id`` is one concrete
    # configured instance. Existing configs already satisfy this because their
    # ids are unique, so the migration is additive and backwards compatible.
    requested_instance = _normalize_instance_id(instance_id) if instance_id.strip() else ""
    existing = None
    if requested_instance:
        existing = next(
            (p for p in providers if isinstance(p, dict) and str(p.get("id") or "") == requested_instance),
            None,
        )
        if existing is None:
            raise ConfigError(f"unknown provider instance {requested_instance!r}")
        provider_id = requested_instance
        ordinal = 1
    elif not create_new:
        # Legacy configure-provider semantics: re-running setup for the same
        # family + endpoint updates that instance instead of creating duplicates.
        existing = next(
            (
                p for p in providers
                if isinstance(p, dict)
                and str(p.get("preset_id") or "custom") == preset.id
                and str(p.get("base_url") or "").rstrip("/") == base_url
            ),
            None,
        )
        if isinstance(existing, dict):
            provider_id = str(existing.get("id") or "")
            ordinal = 1
        else:
            base_id = preset.id if preset.id != "custom" else (discovered_id or "provider")
            provider_id, ordinal = _unique_instance_id(base_id, providers)
    else:
        base_id = preset.id if preset.id != "custom" else (discovered_id or "provider")
        provider_id, ordinal = _unique_instance_id(base_id, providers)

    base_display = preset.display_name if preset.id != "custom" else (discovered_name or "自定义 / 中转站")
    if provider_name.strip():
        display_name = provider_name.strip()
    elif isinstance(existing, dict) and str(existing.get("name") or "").strip():
        display_name = str(existing.get("name") or "").strip()
    else:
        # Make multiple accounts/endpoints visually distinguishable without
        # forcing the user to type a label. The first keeps the familiar name.
        same_family = [
            p for p in providers
            if isinstance(p, dict) and str(p.get("preset_id") or "custom") == preset.id
        ]
        number = len(same_family) + 1 if create_new or existing is None else max(1, ordinal)
        display_name = base_display if number <= 1 else f"{base_display} #{number}"

    ref = str(existing.get("credential_ref") or "").strip() if isinstance(existing, dict) else ""
    old_key = decode_provider_secrets(store.get(ref)).api_key if ref else ""
    changed_connection = bool(existing) and (
        str(existing.get("base_url") or "").rstrip("/") != base_url.rstrip("/")
        or str(existing.get("type") or "") != (connection_default_transport(preset, base_url) if _is_official_base(preset, base_url) else "openai-compatible")
        or old_key != api_key
    )
    if api_key:
        if not ref or ref.startswith("env:"):
            ref = provider_credential_ref(provider_id)
        current = decode_provider_secrets(store.get(ref))
        if not existing or current.api_key != api_key or ref != str(existing.get("credential_ref") or "").strip():
            _require_main_credential_write(ref)
            store.set(ref, encode_provider_secrets(ProviderSecrets(api_key=api_key, headers=current.headers)))
    elif preset.requires_api_key:
        raise ConfigError(f"{preset.display_name} requires an API key")

    transport = connection_default_transport(preset, base_url) if _is_official_base(preset, base_url) else "openai-compatible"
    identity = _resolved_commercial_identity(preset, base_url, credential_profile)
    platform_id, product_id, profile_id, entitlement = (
        identity.platform_id, identity.product_id, identity.profile_id, identity.entitlement
    )
    retained_manual = (
        _saved_manual_ids(existing)
        if isinstance(existing, dict) and not changed_connection else []
    )
    explicit_manual = list(dict.fromkeys(retained_manual + list(manual_model_ids or [])))[:300]
    models = _merge_manual_catalogue(models, explicit_manual)
    provider: dict[str, Any] = {
        "id": provider_id,
        "enabled": True,
        "name": display_name,
        "type": transport,
        "preset_id": preset.id,
        "platform_id": platform_id,
        "product_id": product_id,
        "profile_id": profile_id,
        "entitlement": entitlement,
        "credential_kind_hint": credential_kind_hint(platform_id, api_key) if entitlement != "relay" else "unknown",
        "base_url": base_url,
        "stream": True,
        "timeout_seconds": 120,
        "models": _preserve_model_thinking_preferences(existing, [_model_dict(model) for model in models]),
        "manual_model_ids": explicit_manual,
        "auto_discover_models": not all(str(getattr(model, "catalog_source", "")) == "manual" for model in models),
        "connection_evidence": _connection_evidence(models),
        "catalog_status": (models[0].catalog_source if models and len({m.catalog_source for m in models}) == 1 else "mixed"),
        "metadata_schema_version": 7,
        "connection_revision": (
            secrets.token_hex(12) if (changed_connection or existing is None) else
            str(existing.get("connection_revision") or "") if isinstance(existing, dict) else ""
        ),
    }
    if ref:
        provider["credential_ref"] = ref

    # Preserve explicitly configured non-secret transport knobs.
    if isinstance(existing, dict):
        provider["enabled"] = _provider_enabled(existing)
        # Preserve stale declarations for explicit review; the loader fences
        # them by connection revision instead of deleting user configuration.
        if "media_json_routes" in existing:
            provider["media_json_routes"] = existing["media_json_routes"]
        if not changed_connection and "hidden_model_ids" in existing:
            provider["hidden_model_ids"] = existing["hidden_model_ids"]
        for key in ("chat_completions_path", "headers", "extra_body", "temperature"):
            if key in existing:
                provider[key] = existing[key]

    if isinstance(existing, dict):
        # Retain user-owned choices for temporarily unlisted models only on the
        # same deployment; never carry them into a different endpoint/account.
        if (str(existing.get("base_url") or "").rstrip("/") == base_url.rstrip("/")
                and str(existing.get("preset_id") or "custom") == preset.id
                and existing.get("unlisted_model_preferences")):
            provider["unlisted_model_preferences"] = existing["unlisted_model_preferences"]
        providers[providers.index(existing)] = provider
    else:
        providers.append(provider)
    raw["credential_schema_version"] = 1
    raw["model_capability_schema_version"] = 2
    raw["provider_instance_schema_version"] = 1
    raw["provider_product_schema_version"] = 1
    warnings = _repair_default_models(raw)
    _write_raw(raw)
    return _with_repair_warnings(_safe_provider(provider, store), warnings)


@_serialized_config_mutation
def update_provider_credential(
    provider_id: str,
    api_key: str,
    *,
    store: CredentialStore | None = None,
) -> dict[str, Any]:
    store = store or _store()
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    old_ref = str(provider.get("credential_ref") or "").strip()
    ref = old_ref if old_ref and not old_ref.startswith("env:") else provider_credential_ref(provider_id)
    # On a reference change read the currently bound credential, not a stale
    # vault entry at the new reference. Never inherit unrelated secret headers.
    old_value = store.get(old_ref) if old_ref else None
    current = decode_provider_secrets(old_value)
    key_changed = current.api_key != api_key or old_value is None
    ref_changed = old_ref != ref
    routed_identity = None
    if key_changed and provider.get("base_url"):
        preset_id = str(provider.get("preset_id") or "custom")
        saved_base = str(provider["base_url"]).rstrip("/")
        preset = provider_preset(preset_id)
        if preset is not None and official_endpoint_for_preset(preset, saved_base):
            _preset, resolved_base, hint = _prepare_provider_connection(preset_id, saved_base, api_key)
            if resolved_base != saved_base:
                raise ConfigError("新凭据需要不同套餐端点，请通过原有供应商连接设置重新配置 Base URL；未保存密钥。")
            if hint is not None:
                platform, product, profile = hint
                routed_identity = dict(platform_id=platform.id, product_id=product.id,
                                       profile_id=profile.id, entitlement=profile.entitlement,
                                       credential_kind_hint=credential_kind_hint(platform.id, api_key))
            else:
                identity = connection_identity(preset_id, saved_base)
                routed_identity = dict(platform_id=identity.platform_id, product_id=identity.product_id,
                                       profile_id=identity.profile_id, entitlement=identity.entitlement,
                                       credential_kind_hint="unknown")
    if key_changed or ref_changed:
        _require_main_credential_write(ref)
        previous_target = store.get(ref) if ref_changed else old_value
        replacement = encode_provider_secrets(ProviderSecrets(api_key=api_key, headers=current.headers))
        store.set(ref, replacement)
        # A changed reference is a new binding even when the key is unchanged.
        # Never silently reactivate claims after rotating back.
        provider["connection_revision"] = secrets.token_hex(12)
        provider["connection_evidence"] = "unverified"
        provider["credential_ref"] = ref
        provider.pop("api_key", None)
        if routed_identity is not None:
            provider.update(routed_identity)
        try:
            _write_raw(raw)
        except Exception:
            # Config writes are atomic. Restore the preceding vault value if
            # our write is still current; do not overwrite an external edit.
            # This is best-effort compensation, not a two-phase OS-vault commit.
            try:
                if store.get(ref) != replacement:
                    raise CredentialStoreError("credential changed during configuration update")
                if previous_target is None:
                    store.delete(ref)
                else:
                    store.set(ref, previous_target)
            except Exception as exc:
                raise ConfigError("credential/config update could not be rolled back; recheck connection") from exc
            raise
    # Do not rewrite an unchanged legacy vault record: byte-sensitive saved
    # capability bindings must remain valid after a no-op credential edit.
    return _safe_provider(provider, store)


def refresh_provider_models(provider_id: str, *, store: CredentialStore | None = None) -> dict[str, Any]:
    """Perform slow network discovery outside the cross-process config lock."""
    store = store or _store()
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    base_url = str(provider.get("base_url") or "").strip()
    ref = str(provider.get("credential_ref") or "").strip()
    if ref:
        stored = store.get(ref)
        if stored is None:
            raise CredentialStoreError(f"provider {provider_id} credential {ref!r} is not configured")
        secrets = decode_provider_secrets(stored)
    else:
        secrets = ProviderSecrets()
    preset_id = str(provider.get("preset_id") or "custom")
    preset = provider_preset(preset_id) or provider_preset("custom")
    assert preset is not None
    try:
        discovered_id, discovered_name, models = _discover_for_preset(
            preset, base_url, secrets.api_key, refresh_public_metadata=True,
            include_non_agent=True,
        )
    except DiscoveryError as exc:
        if provider.get("connection_evidence") == "inference-response":
            raise DiscoveryError("套餐目录刷新不可用；已保留原连接与模型候选。") from None
        message = str(exc)
        if secrets.api_key:
            message = message.replace(secrets.api_key, "[REDACTED]")
        raise DiscoveryError(message) from exc
    return _commit_refreshed_provider_models(
        provider_id=provider_id, store=store, base_url=base_url,
        credential_ref=ref, preset_id=preset_id,
        discovery_api_key=secrets.api_key,
        discovered_name=discovered_name, models=models,
    )


@_serialized_config_mutation
def _commit_refreshed_provider_models(
    *, provider_id: str, store: CredentialStore, base_url: str,
    credential_ref: str, preset_id: str, discovery_api_key: str,
    discovered_name: str, models: list[DiscoveredModel],
) -> dict[str, Any]:
    """Apply discovered models to the latest provider state, or reject stale discovery."""
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"provider {provider_id!r} was removed during model discovery")
    if (
        str(provider.get("base_url") or "").strip() != base_url
        or str(provider.get("credential_ref") or "").strip() != credential_ref
        or str(provider.get("preset_id") or "custom") != preset_id
    ):
        raise ConfigError("provider configuration changed during model discovery; please retry")
    # A credential update may keep the same reference; old-key discovery must
    # never replace the catalogue for a newly authorized account.
    if credential_ref:
        current_secret = store.get(credential_ref)
        if current_secret is None or decode_provider_secrets(current_secret).api_key != discovery_api_key:
            raise ConfigError("provider credentials changed during model discovery; please retry")
    provider["name"] = str(provider.get("name") or discovered_name)
    provider["manual_model_ids"] = _saved_manual_ids(provider)
    models = _merge_manual_catalogue(models, provider["manual_model_ids"])
    provider["models"] = _preserve_model_thinking_preferences(provider, [_model_dict(model) for model in models])
    provider["metadata_schema_version"] = 7
    warnings = _repair_default_models(raw)
    _write_raw(raw)
    return _with_repair_warnings(_safe_provider(provider, store), warnings)


@_serialized_config_mutation
def register_provider_models(provider_id: str, model_ids: list[str], *,
                             store: CredentialStore | None = None) -> dict[str, Any]:
    """Register a bulk list of exact IDs without guessing capability or making calls.

    This supplements incomplete official/relay/local catalogues; the entered IDs
    stay user-owned across refresh and require separate capability verification.
    """
    if not isinstance(model_ids, list) or not 0 < len(model_ids) <= 300:
        raise ValueError("model_ids must contain 1-300 model IDs")
    if any(not isinstance(mid, str) or not mid.strip() or len(mid.strip()) > 256
           or any(ord(ch) < 32 for ch in mid) for mid in model_ids):
        raise ValueError("model_ids contains an invalid model ID")
    store = store or _store()
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if provider is None:
        raise ConfigError(f"unknown provider {provider_id!r}")
    requested = list(dict.fromkeys(mid.strip() for mid in model_ids))
    manual = list(dict.fromkeys([*_saved_manual_ids(provider), *requested]))
    if len(manual) > 300:
        raise ValueError("too many manually registered models")
    old_rows = provider.get("models") if isinstance(provider.get("models"), list) else []
    existing_ids = {row.get("id") for row in old_rows if isinstance(row, dict)}
    additions = [_model_dict(model) for model in _merge_manual_catalogue([], requested)
                 if model.id not in existing_ids]
    provider["models"] = [*old_rows, *additions]
    provider["manual_model_ids"] = manual
    provider["catalog_status"] = "mixed" if additions else provider.get("catalog_status", "manual")
    warnings = _repair_default_models(raw)
    _write_raw(raw)
    return _with_repair_warnings(_safe_provider(provider, store), warnings)


@_serialized_config_mutation
def set_provider_model_visibility(
    provider_id: str, model_ids: list[str], *, hidden: bool,
    store: CredentialStore | None = None,
) -> dict[str, Any]:
    """Hide/restore selected models without deleting any remote model or secrets.

    All model ids are validated before mutation; concurrent discoveries use the
    same config transaction lock. Hidden ids survive re-discovery but are
    excluded from ACP, routing and the Crew picker at config-load time.
    """
    if not isinstance(hidden, bool):
        raise ValueError("hidden must be a boolean")
    if (not isinstance(model_ids, list) or not model_ids or len(model_ids) > 300
            or any(not isinstance(mid, str) or not mid.strip() for mid in model_ids)):
        raise ValueError("model_ids must be a non-empty array of model ids")
    ids = list(dict.fromkeys(model_ids))
    if len(ids) > 300:
        raise ValueError("too many models")
    store = store or _store()
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    models = provider.get("models") if isinstance(provider.get("models"), list) else []
    discovered = {str(m.get("id") or "") for m in models if isinstance(m, dict)}
    missing = [mid for mid in ids if mid not in discovered]
    if missing:
        raise ConfigError(f"unknown model(s) for provider {provider_id!r}: {', '.join(missing)}")
    current = _hidden_model_ids(provider)
    if hidden:
        current.update(ids)
    else:
        current.difference_update(ids)
    provider["hidden_model_ids"] = sorted(current)
    warnings = _repair_default_models(raw)
    _write_raw(raw)
    return _with_repair_warnings(_safe_provider(provider, store), warnings)


@_serialized_config_mutation
def set_provider_enabled(
    provider_id: str,
    enabled: bool,
    *,
    store: CredentialStore | None = None,
) -> dict[str, Any]:
    """Enable/disable one provider instance without deleting its catalog or key.

    Disabled providers stay visible in management so they can be re-enabled, but
    they are excluded from runtime config, routing and Crew model pickers.
    """
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    store = store or _store()
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    provider["enabled"] = enabled
    _write_raw(raw)
    return _safe_provider(provider, store)


@_serialized_config_mutation
def set_default_model(provider_id: str, model_id: str, *, store: CredentialStore | None = None) -> dict[str, Any]:
    store = store or _store()
    raw = _read_raw()
    provider = _find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    models = provider.get("models") if isinstance(provider.get("models"), list) else []
    if not any(isinstance(m, dict) and str(m.get("id") or "") == model_id for m in models):
        raise ConfigError(f"unknown model {model_id!r} for provider {provider_id!r}")
    selected = next((row for row in _safe_provider(provider, store)["models"] if row["id"] == model_id), None)
    if selected is None:
        raise ConfigError("model is not admitted to the BYOM main model catalogue; use tool configuration for specialists")
    if selected["acp_chat_exclusion"]:
        raise ConfigError("general resource is not currently executable by ACP: " + selected["acp_chat_exclusion"])
    if not _provider_enabled(provider):
        raise ConfigError("cannot set a disabled provider as default; enable it first")
    if model_id in _hidden_model_ids(provider):
        raise ConfigError("cannot set a hidden model as default; restore it first")
    provider["default_model"] = model_id
    raw["default_model"] = f"{provider_id}/{model_id}"
    _write_raw(raw)
    return _safe_provider(provider, store)


@_serialized_config_mutation
def delete_provider(provider_id: str, *, store: CredentialStore | None = None,
                    warnings: list[str] | None = None) -> None:
    """Delete a provider instance.

    ``warnings`` is an optional caller-owned out-parameter: deleting the current
    default provider can force a root-default repair, and that rewrite is
    reported here because this endpoint's response schema carries no warning
    field of its own.
    """
    store = store or _store()
    raw = _read_raw()
    providers = raw.get("providers", [])
    target = _find_provider_row(raw, provider_id)
    if not isinstance(target, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    ref = str(target.get("credential_ref") or "").strip()
    providers.remove(target)
    # Normally each provider instance owns a unique credential reference.  Do
    # not delete a legacy/shared reference if another configured instance still
    # points at it.
    ref_still_used = bool(ref) and any(
        isinstance(row, dict) and str(row.get("credential_ref") or "").strip() == ref
        for row in providers
    )
    if ref and not ref.startswith("env:") and not ref_still_used:
        if ref not in _tool_credential_refs():
            store.delete(ref)
    _repair_default_models(raw, warnings)
    _write_raw(raw)


@_serialized_config_mutation
def clear_provider_configuration(*, store: CredentialStore | None = None) -> dict[str, int]:
    """Remove all configured provider instances and their owned credentials.

    Environment references and tool-layer references are never deleted here.
    Shared legacy main-only references are deleted at most once.
    """
    store = store or _store()
    raw = _read_raw()
    refs = {
        str(row.get("credential_ref") or "").strip()
        for row in raw.get("providers", [])
        if isinstance(row, dict) and str(row.get("credential_ref") or "").strip()
    }
    protected_refs = _tool_credential_refs() if any(not ref.startswith("env:") for ref in refs) else set()
    deleted_credentials = 0
    for ref in sorted(refs):
        if ref.startswith("env:") or ref in protected_refs:
            continue
        try:
            store.delete(ref)
            deleted_credentials += 1
        except CredentialStoreError:
            # A full purge should continue cleaning local metadata even when the
            # OS vault has already lost a reference. The caller can verify that
            # no configured refs remain afterwards.
            pass
    path = config_path()
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        raise ConfigError(f"could not remove {path}: {exc}") from exc
    return {"providers": len([p for p in raw.get("providers", []) if isinstance(p, dict)]), "credentials": deleted_credentials}
