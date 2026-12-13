"""Configuration loading for Kiro BYO.

Provider metadata intentionally lives outside the installed runtime. The
installer records ``KIRO_BYO_HOME`` and the runtime reads
``config/providers.json`` from there. Live secrets are resolved through
``CredentialStore`` and are not part of normal JSON configuration. Updating the
runtime therefore does not overwrite provider metadata or OS-stored credentials.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from .credential_store import CredentialStore
from .paths import app_home
from .policy_packs import PolicyPackError, configured_mode_selection, default_pack, resolve_policy
from .provider_catalog import official_endpoint_for_preset
from .resource_contracts import ConfigError, ModelSpec, ProviderSpec, _ALLOWED_TRANSPORTS, _require_nonempty_string
from .cardinal.reasoning_language import normalize_reasoning_language
from .models.model_intelligence import agent_chat_exclusion, resource_model_exclusion
from .cardinal.cardinal_capability import chat_admission_exclusion
from .cardinal.cardinal_identity import public_model_ids, resolve_identity


def _default_mode_pack_id() -> str:
    try:
        return default_pack().id
    except PolicyPackError:
        return ""


def _default_mode_policy_id() -> str:
    try:
        return default_pack().default_policy
    except PolicyPackError:
        return ""


@dataclass(frozen=True)
class KiroByoConfig:
    providers: tuple[ProviderSpec, ...]
    default_model: str = ""
    mode_pack: str = field(default_factory=_default_mode_pack_id)
    mode_type: str = field(default_factory=_default_mode_policy_id)
    # Presentation language for provider-visible reasoning/thinking. ``auto``
    # follows the current user conversation; this is independent of model
    # Thinking enablement and reasoning-effort controls.
    reasoning_language: str = "auto"
    response_language: str = "auto"
    # When answer language is Auto, a fixed UI language supplies the default
    # for all BYO-authored natural language; explicit per-turn requests win.
    ui_language: str = "auto"
    # Explicit opt-in only. Verified probe evidence never changes Type effort.
    verified_tool_routing: bool = False
    # Metadata-only identity reservations for disabled instances, in saved order.
    identity_catalogue: tuple[ProviderSpec, ...] = ()
    # Exploration is separate from normal evidence-informed scheduling.
    exploration_enabled: bool = False
    # Existing user ceiling, captured with the same catalogue snapshot.
    context_limit: int | None = None
    # Independent tool pool: never a source of Agent candidates.
    tool_only: bool = False
    form_decision_mode: str = "local"
    form_decision_model: str = ""

    @cached_property
    def models(self) -> tuple[ModelSpec, ...]:
        return tuple(model for provider in self.providers for model in provider.models)

    @cached_property
    def _public_model_id_map(self) -> dict[str, str]:
        """Index ACP display ids once per immutable config, not per selection."""
        return public_model_ids(tuple(m for p in (self.identity_catalogue or self.providers) for m in p.models))

    def _public_model_ids(self) -> dict[str, str]:
        """Compatibility view; callers cannot mutate the cached index."""
        return dict(self._public_model_id_map)

    def public_model_id(self, model: ModelSpec) -> str:
        return self._public_model_id_map.get(model.key, model.name)

    @cached_property
    def public_models(self) -> tuple[tuple[str, ModelSpec], ...]:
        ids = self._public_model_id_map
        return tuple((ids.get(model.key, model.name), model)
                     for provider in self.providers for model in provider.models
                     if not chat_admission_exclusion(provider, model))

    def resolve_model(self, key: str) -> tuple[ProviderSpec, ModelSpec] | None:
        return self._resolve_model(key, require_available=True)

    def _resolve_model(self, key: str, *, require_available: bool) -> tuple[ProviderSpec, ModelSpec] | None:
        resolved = self._active_identity(key, allow_raw=True)
        if resolved is None:
            return None
        provider, model = resolved
        exclusion = (chat_admission_exclusion(provider, model) if require_available
                     else agent_chat_exclusion(model))
        return None if exclusion else resolved

    def resolve_catalogue_identity(self, key: str) -> tuple[ProviderSpec, ModelSpec] | None:
        """Resolve a specialist pin before narrowing to a task's eligible models."""
        return self._active_identity(key)

    def _active_identity(self, key: str, *, allow_raw: bool = False) -> tuple[ProviderSpec, ModelSpec] | None:
        resolved = resolve_identity(self.identity_catalogue or self.providers, self._public_model_id_map, key,
                                    raw_allowed=(lambda m: not agent_chat_exclusion(m)) if allow_raw else None,
                                    enabled_provider_ids=frozenset(p.id for p in self.providers))
        if resolved is None:
            return None
        owner, model = resolved
        # A catalogue identity is not execution authority. Return only the
        # exact currently active model object, even for a narrowed config.
        for provider in self.providers:
            if provider.id == owner.id:
                active = provider.model(model.model_id)
                return (provider, active) if active is not None else None
        return None


def home_dir() -> Path:
    """Backward-compatible alias for the portable Kiro BYO home resolver."""

    return app_home()


def config_path() -> Path:
    return home_dir() / "config" / "providers.json"


def read_raw_config(path: Path | None = None) -> dict[str, Any]:
    path = path or config_path()
    if not path.exists():
        try:
            pack = default_pack()
            mode = {"id": pack.id, "type": pack.default_policy}
        except PolicyPackError:
            mode = {"id": "", "type": ""}
        return {"mode": mode, "providers": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"could not read {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("providers.json root must be an object")
    providers = raw.get("providers", [])
    if not isinstance(providers, list):
        raise ConfigError("providers must be an array")
    return raw


def find_provider_row(raw: dict[str, Any], provider_id: str) -> dict[str, Any] | None:
    """Resolve a provider instance without conflating its ID with preset family."""
    return next((row for row in raw.get("providers", [])
                 if isinstance(row, dict) and str(row.get("id") or "") == provider_id), None)


def normalize_context_limit(value: Any) -> int | None:
    """A user ceiling, not a claim about model capability."""
    if value is None or value == 'auto':
        return None
    if type(value) is int:
        limit = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 8:
        limit = int(value)
    else:
        raise ValueError('Context limit must be auto or an integer token count')
    if not 1024 <= limit <= 10_000_000:
        raise ValueError('Context limit must be between 1024 and 10000000 tokens')
    return limit


def effective_context_window(model_window: int | None, user_limit: int | None) -> int | None:
    if user_limit is None:
        return model_window
    return min(model_window, user_limit) if model_window else user_limit



def settings_from_preferences(prefs: dict) -> tuple[str, str]:
    mode = prefs.get("form_decision_mode")
    model = prefs.get("form_decision_model")
    if mode == "ai" and isinstance(model, str) and 0 < len(model) <= 512 and model.strip() and model.strip().lower() != "auto":
        return "ai", model
    return "local", ""


# Historical private entry points retained for compatibility. The optional
# module owns provider decoding and vault access; Core owns shared data types.
def _byom_configuration():
    from .cardinal_modules.catalog import installed
    if not installed("byom"):
        raise ConfigError("BYOM module is not installed")
    from .cardinal_modules.byom import configuration
    return configuration


def _load_model(*args: Any, **kwargs: Any) -> ModelSpec:
    return _byom_configuration()._load_model(*args, **kwargs)


def _provider_models(*args: Any, **kwargs: Any):
    return _byom_configuration()._provider_models(*args, **kwargs)


def _load_provider(
    raw: Any,
    credential_store: CredentialStore | None = None,
    *,
    allow_legacy_plaintext: bool = False,
    resolve_credentials: bool = True,
) -> ProviderSpec:
    return _byom_configuration()._load_provider(
        raw, credential_store, allow_legacy_plaintext=allow_legacy_plaintext,
        resolve_credentials=resolve_credentials)


def _load_config_from_path(
    path: Path,
    credential_store: CredentialStore | None = None,
    *,
    resolve_credentials: bool,
    tool_only: bool = False,
) -> KiroByoConfig:
    if not path.exists():
        return KiroByoConfig(providers=(), mode_pack="", mode_type="", tool_only=True) if tool_only else KiroByoConfig(providers=())
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"could not read {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("providers.json root must be an object")
    from .cardinal_modules.catalog import installed
    byom_installed = installed("byom")
    providers_raw = raw.get("providers", []) if byom_installed or tool_only else []
    if not isinstance(providers_raw, list):
        raise ConfigError("providers must be an array")
    try:
        credential_schema_version = int(raw.get("credential_schema_version") or 0)
    except (TypeError, ValueError):
        raise ConfigError("credential_schema_version must be an integer")
    allow_legacy_plaintext = credential_schema_version < 1 and not tool_only
    if tool_only:
        from .models.connection_configuration import _load_provider as decode_provider
    else:
        decode_provider = _load_provider
    catalogue = []
    active = []
    excluded_models = []
    for row in providers_raw:
        if not isinstance(row, dict):
            raise ConfigError("each provider must be an object")
        enabled = row.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError("provider.enabled must be a boolean")
        resolve_row = resolve_credentials and enabled
        if not tool_only and resolve_row:
            # Legacy tool-only connections may still live in the persisted
            # inventory. Do not let their missing secrets break main inference.
            metadata = decode_provider(row, credential_store,
                                       allow_legacy_plaintext=allow_legacy_plaintext,
                                       resolve_credentials=False)
            if not any(not agent_chat_exclusion(m) for m in metadata.models):
                resolve_row = False
        provider = decode_provider(row, credential_store,
                                  allow_legacy_plaintext=allow_legacy_plaintext,
                                  resolve_credentials=resolve_row)
        if tool_only:
            from dataclasses import replace
            provider = replace(provider, models=tuple(replace(model, agent_candidate=False) for model in provider.models))
        if not tool_only:
            from dataclasses import replace
            retained = tuple(model for model in provider.models if not resource_model_exclusion(model))
            excluded_models.extend(model for model in provider.models if resource_model_exclusion(model))
            provider = replace(provider, models=retained,
                               default_model=provider.default_model if any(
                                   m.model_id == provider.default_model and not agent_chat_exclusion(m) for m in retained) else "")
        catalogue.append(provider)
        if enabled:
            active.append(provider)
    providers = tuple(active)
    ids = [provider.id for provider in catalogue]
    if len(ids) != len(set(ids)):
        raise ConfigError("provider ids must be unique")

    model_keys = [model.key for provider in catalogue for model in provider.models]
    if len(model_keys) != len(set(model_keys)):
        raise ConfigError("provider/model keys must be unique")

    if tool_only:
        # Tool backend configuration is independent of Type plugins and main
        # mode preferences. Do not parse or select a main execution strategy.
        return KiroByoConfig(providers=providers, mode_pack="", mode_type="", tool_only=True,
                             identity_catalogue=tuple(catalogue) if len(catalogue) != len(providers) else ())
    default_raw = raw.get("default_model", "") if byom_installed else ""
    default_model = default_raw.strip() if isinstance(default_raw, str) else ""
    router_raw = raw.get("mode") if isinstance(raw.get("mode"), dict) else {}
    try:
        fallback_pack = default_pack()
    except PolicyPackError as exc:
        raise ConfigError(f"mode router has no usable policy pack: {exc}") from exc
    mode_pack, requested_policy = configured_mode_selection(router_raw, fallback_pack)
    try:
        pack, policy = resolve_policy(mode_pack, requested_policy or (fallback_pack.default_policy if mode_pack == fallback_pack.id else ""))
    except PolicyPackError:
        # If the selected pack exists but policy is omitted, use that pack's own
        # default. Explicit invalid ids still fail closed instead of silently
        # changing the user's execution policy.
        from .policy_packs import get_policy_pack
        selected_pack = get_policy_pack(mode_pack)
        if selected_pack is None:
            # An uninstalled first-party plugin must not prevent Core ACP
            # startup; keep the persisted preference for future reinstallation.
            if mode_pack in {"tiga", "dyna", "gaia"}:
                pack, policy = resolve_policy(fallback_pack.id, fallback_pack.default_policy)
                mode_pack, requested_policy = pack.id, ""
                selected_pack = pack
            else:
                raise ConfigError(f"mode.id {mode_pack!r} is not installed")
        if not selected_pack.enabled:
            raise ConfigError(f"mode.id {mode_pack!r} is not available yet")
        if requested_policy:
            raise ConfigError(f"mode.type {requested_policy!r} is not present in pack {mode_pack!r}")
        pack, policy = resolve_policy(mode_pack, selected_pack.default_policy)
    mode_pack = pack.id
    mode_type = policy.id
    preferences_raw = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
    try:
        context_limit = normalize_context_limit(preferences_raw.get("context_limit"))
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    reasoning_language = normalize_reasoning_language(preferences_raw.get("reasoning_language", "auto"))
    from .cardinal.reasoning_language import normalize_supported_language
    try:
        response_language = normalize_supported_language(preferences_raw.get("response_language", "auto"))
    except ValueError:
        response_language = "auto"
    from .i18n import normalize_ui_language
    try:
        ui_language = normalize_ui_language(preferences_raw.get("ui_language", "auto"))
    except ValueError:
        ui_language = "auto"
    form_decision_mode, form_decision_model = settings_from_preferences(preferences_raw)
    config = KiroByoConfig(
        form_decision_mode=form_decision_mode, form_decision_model=form_decision_model,
        providers=providers,
        default_model=default_model,
        mode_pack=mode_pack,
        mode_type=mode_type,
        reasoning_language=reasoning_language,
        response_language=response_language,
        ui_language=ui_language,
        verified_tool_routing=(preferences_raw.get("verified_tool_routing") is True),
        exploration_enabled=(preferences_raw.get("exploration_enabled") is True),
        context_limit=context_limit,
        tool_only=tool_only,
        identity_catalogue=tuple(catalogue) if len(catalogue) != len(providers) else (),
    )
    # An unavailable saved default is still a valid catalogue reference.
    # Runtime selection falls back to an available model without rewriting it.
    if default_model and config._resolve_model(default_model, require_available=False) is None:
        reserved = resolve_identity(
            catalogue, config._public_model_id_map, default_model,
            raw_allowed=lambda m: not resource_model_exclusion(m),
            enabled_provider_ids=frozenset(p.id for p in providers))
        if reserved and (reserved[0].id not in {p.id for p in providers} or agent_chat_exclusion(reserved[1])):
            from dataclasses import replace
            return replace(config, default_model="")
        if any(default_model in {m.key, m.model_id, m.name} for m in excluded_models):
            from dataclasses import replace
            return replace(config, default_model="")
        raise ConfigError(f"default_model {default_model!r} is not present in providers[].models")
    return config


def load_config(credential_store: CredentialStore | None = None) -> KiroByoConfig:
    """Load runtime configuration and resolve provider credentials."""

    return _load_config_from_path(
        config_path(),
        credential_store,
        resolve_credentials=True,
    )


def load_catalog_config(path: Path | None = None) -> KiroByoConfig:
    """Load provider/model metadata without reading any live credential.

    The KiroCrew dashboard model picker runs inside the long-lived gateway. Model
    discovery must not depend on that process having access to Windows Credential
    Manager/Keychain/Secret Service; it only needs the persisted model catalog.
    An explicit *path* lets the host pass its authoritative app data directory and
    avoids ambient ``KIRO_BYO_HOME`` or import-provenance differences entirely.
    """

    target = Path(path) if path is not None else config_path()
    return _load_config_from_path(
        target,
        None,
        resolve_credentials=False,
    )
