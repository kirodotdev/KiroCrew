"""Independent tool connections; never fall back to the main model pool."""
from __future__ import annotations

from ... import config as core_config
from ...credential_store import CredentialStore


def load_tool_config(legacy=None, *, resolve_credentials: bool = True,
                     credential_store: CredentialStore | None = None):
    # A caller may supply an explicitly scoped tool snapshot, never a main
    # model config. Production discovery normally loads the independent file.
    if isinstance(legacy, core_config.KiroByoConfig) and legacy.tool_only:
        return legacy
    path = core_config.config_path().parent / "tool_layer" / "providers.json"
    if path.is_symlink() or path.parent.is_symlink():
        raise core_config.ConfigError("tool provider configuration must not be a symlink")
    if not path.exists():
        return core_config.KiroByoConfig(providers=(), mode_pack="", mode_type="", tool_only=True)
    return core_config._load_config_from_path(
        path, credential_store, resolve_credentials=resolve_credentials, tool_only=True,
    )


def export_legacy_tool_config() -> dict:
    """Copy declared non-Agent connections to a new tool file, offline.

    No credential retrieval, no overwrite of existing tool config, no changes
    to main config. Only resource-excluded specialist rows are copied; a general resource
    that the current ACP codec cannot execute is not a specialist.
    Stop Crew before running. Old plaintext credentials must be migrated first.
    """
    from ...models.provider_admin import _read_raw, _write_raw
    from ...models.connection_configuration import _load_provider
    from ...models.model_intelligence import resource_model_exclusion
    from ...state_io import _file_transaction_lock
    from copy import deepcopy

    source = core_config.config_path()
    target = source.parent / "tool_layer" / "providers.json"
    if target.is_symlink() or target.parent.is_symlink():
        raise core_config.ConfigError("tool provider configuration must not be a symlink")
    if not source.is_file():
        return {"exported_providers": 0, "exported_models": 0, "written": False}
    with _file_transaction_lock(source):
        raw = _read_raw(source)
        rows = []
        for record in raw.get("providers", []):
            # Reject legacy plaintext rather than duplicating it.
            candidate = deepcopy(record)
            if not isinstance(candidate, dict):
                raise core_config.ConfigError("each provider must be an object")
            # Keep hidden models hidden in the exported configuration, but
            # classify them as well so no historical specialist is lost.
            visible = deepcopy(candidate)
            visible["hidden_model_ids"] = []
            visible.pop("default_model", None)
            provider = _load_provider(visible, resolve_credentials=False, allow_legacy_plaintext=False)
            ids = {model.model_id for model in provider.models if resource_model_exclusion(model)}
            candidate["models"] = [m for m in candidate.get("models", [])
                                  if (m if isinstance(m, str) else m.get("id")) in ids]
            if not candidate["models"]:
                continue
            candidate.pop("default_model", None)
            candidate["hidden_model_ids"] = [m for m in candidate.get("hidden_model_ids", []) if m in ids]
            rows.append(candidate)
        if not rows:
            return {"exported_providers": 0, "exported_models": 0, "written": False}
        target.parent.mkdir(parents=True, exist_ok=True)
        with _file_transaction_lock(target):
            if target.exists() or target.is_symlink():
                raise core_config.ConfigError("tool configuration already exists; merge manually, no overwrite")
            _write_raw({"credential_schema_version": 1, "providers": rows}, target)
        return {"exported_providers": len(rows), "exported_models": sum(len(r["models"]) for r in rows), "written": True}
