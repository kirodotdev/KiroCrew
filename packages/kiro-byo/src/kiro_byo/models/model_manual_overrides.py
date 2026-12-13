"""Per-field, per-deployment manual capability declarations.

Statements are unverified user facts, not API probe results or active runtime
settings. 0.4.4 consumes only current-deployment statements as router/model
capability inputs; this module never sends an API request or changes mode policy.
"""
from __future__ import annotations

from typing import Any
import json

from ..resource_contracts import ConfigError
from ..credential_store import CredentialStore, CredentialStoreError
from .model_intelligence import (deployment_binding, validate_manual_capability,
                                 resolve_manual_capabilities, MANUAL_CAPABILITY_FIELDS)

_UNREAD_CREDENTIAL = object()


def read_deployment_credential(provider: dict[str, Any], store: CredentialStore) -> str | None:
    """Read one vault record for the whole config transaction."""
    ref = str(provider.get("credential_ref") or "").strip()
    try:
        return store.get(ref) if ref else ""
    except CredentialStoreError as exc:
        raise ConfigError("provider credential unavailable for capability edit") from exc

def bound_manual_capabilities(provider: dict[str, Any], model: dict[str, Any],
                               transport: str, credential_record: str | None,
                               capabilities: dict[str, Any]) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
    """Apply only current-deployment statements to UI preview or runtime input."""
    tasks = list(model.get("task_types") or ["unknown"])
    saved = model.get("manual_capabilities")
    if not isinstance(saved, dict):
        return capabilities, tasks, {"status": "none", "fields": {}}
    records = saved.get("fields")
    if saved.get("schema_version") != 2 or not isinstance(records, dict) or len(records) > len(MANUAL_CAPABILITY_FIELDS):
        return capabilities, tasks, {"status": "invalid", "fields": {}}
    binding = _model_binding(provider, model, transport, credential_record)
    fields: dict[str, Any] = {}
    active: dict[str, Any] = {}
    statuses: dict[str, str] = {}
    for name, record in records.items():
        if not isinstance(record, dict) or name not in MANUAL_CAPABILITY_FIELDS:
            return capabilities, tasks, {"status": "invalid", "fields": {}}
        try:
            value = validate_manual_capability(name, record.get("value"))
        except ValueError:
            return capabilities, tasks, {"status": "invalid", "fields": {}}
        fields[name] = value
        current = binding is not None and record.get("binding") == binding
        statuses[name] = "active" if current else "stale"
        if current:
            active[name] = value
    if active.get("reasoning_supported") is False and (
        active.get("reasoning_can_disable") is True or
        (active.get("effort_requires_thinking") is True and bool(active.get("effort_supported_levels")))
    ):
        return capabilities, tasks, {"status": "invalid", "fields": fields}
    effective, effective_tasks = resolve_manual_capabilities(capabilities, tasks, active)
    status = "mixed" if len(active) != len(fields) and active else (
        "active" if active else "stale" if fields else "none")
    return effective, effective_tasks, {
        "status": status, "fields": fields, "field_status": statuses,
        "sources": {name: "user-declared-unverified" for name in active},
    }


def _model_binding(provider: dict[str, Any], model: dict[str, Any],
                   transport: str, credential_record: str | None) -> str | None:
    # One credential read per provider request; never cache a secret across
    # requests, and never allow an unavailable credential to validate claims.
    if provider.get("credential_ref") and credential_record is None:
        return None
    wire_settings = {key: provider[key] for key in ("chat_completions_path", "headers", "extra_body")
                     if key in provider}
    settings_tag = json.dumps(wire_settings, sort_keys=True, ensure_ascii=False, default=str)
    return deployment_binding(str(provider.get("id") or ""),
                              str(provider.get("base_url") or ""), transport,
                              str(model.get("invocation_target") or model.get("id") or ""),
                              str(provider.get("connection_revision") or "") + ":" +
                              (credential_record or "") + settings_tag)


def _valid_saved_records(saved: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(saved, dict) or saved.get("schema_version") != 2 or not isinstance(saved.get("fields"), dict):
        return {}
    records = saved["fields"]
    return {name: record for name, record in records.items()
            if name in MANUAL_CAPABILITY_FIELDS and isinstance(record, dict)
            and isinstance(record.get("binding"), str)
            and _is_valid_manual_field(name, record.get("value"))}


def _is_valid_manual_field(field: str, value: Any) -> bool:
    try:
        validate_manual_capability(field, value)
    except ValueError:
        return False
    return True


def write_manual_override(provider: dict[str, Any], model_id: str, field: str, *,
                          mode: str, value: Any, store: CredentialStore,
                          public: dict[str, Any]) -> None:
    """Legacy single-field entry point; shares the batch validator and writer."""
    change = {"field": field, "mode": mode}
    if mode == "manual":
        change["value"] = value
    write_manual_overrides(provider, model_id, [change], store=store, public=public)


def write_manual_overrides(provider: dict[str, Any], model_id: str,
                           changes: list[dict[str, Any]], *, store: CredentialStore,
                           public: dict[str, Any], credential_record: Any = _UNREAD_CREDENTIAL) -> None:
    """Validate a complete draft, then commit the selected model once."""
    if not isinstance(changes, list) or not 1 <= len(changes) <= len(MANUAL_CAPABILITY_FIELDS):
        raise ConfigError("invalid capability change batch")
    validated: dict[str, tuple[str, Any]] = {}
    for change in changes:
        if not isinstance(change, dict) or set(change) - {"field", "mode", "value"}:
            raise ConfigError("invalid capability change")
        field, mode = change.get("field"), change.get("mode")
        if not isinstance(field, str) or field not in MANUAL_CAPABILITY_FIELDS or field in validated or mode not in {"auto", "manual"}:
            raise ConfigError("invalid or duplicate capability field")
        if mode == "auto":
            if "value" in change:
                raise ConfigError("automatic capability reset cannot set a value")
            validated[field] = (mode, None)
        else:
            validated[field] = (mode, validate_manual_capability(field, change.get("value")))

    rows = provider.get("models") if isinstance(provider.get("models"), list) else []
    target = next((row for row in rows if isinstance(row, dict) and row.get("id") == model_id), None)
    item = next((row for row in public.get("models", ()) if row.get("id") == model_id), None)
    if target is None:
        raise ConfigError("unknown model for provider")
    if item is None:
        raise ConfigError("model is not available")
    record = (read_deployment_credential(provider, store)
              if credential_record is _UNREAD_CREDENTIAL else credential_record)
    binding = _model_binding(provider, item, item["transport"], record)
    if binding is None:
        raise ConfigError("provider credential unavailable for capability edit")

    records = _valid_saved_records(target.get("manual_capabilities"))
    for field, (mode, value) in validated.items():
        if mode == "auto":
            records.pop(field, None)
        else:
            records[field] = {"value": value, "binding": binding}
    active = {name: row["value"] for name, row in records.items() if row["binding"] == binding}
    if active.get("reasoning_supported") is False and (
        active.get("reasoning_can_disable") is True or
        (active.get("effort_requires_thinking") is True and bool(active.get("effort_supported_levels")))
    ):
        raise ConfigError("manual reasoning claims contradict: unsupported thinking cannot have a switch or thinking-dependent effort")
    if records:
        target["manual_capabilities"] = {"schema_version": 2, "fields": records}
    else:
        target.pop("manual_capabilities", None)
