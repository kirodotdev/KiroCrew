"""Shared connection record validation for model and tool modules; no registry or discovery."""
from __future__ import annotations
from typing import Any
from ..resource_contracts import ProviderSpec, ModelSpec, ConfigError, _ALLOWED_TRANSPORTS, _require_nonempty_string
from ..provider_catalog import official_endpoint_for_preset
from ..credential_store import (CredentialStore, CredentialStoreError, decode_provider_secrets,
    default_credential_store, is_sensitive_header)
from ..provider_catalog import (provider_preset, migrate_official_base_url, connection_identity, connection_default_transport, restrict_product_model_transport,
    merge_official_model_profile, model_capability_from_row, model_reasoning_fields,
    model_routing_fields, model_routing_from_row, saved_connection_identity)
from ..cardinal.media_contracts import bound_media_json_routes

def _load_model(provider_id: str, provider_name: str, raw: Any, *, native_anthropic: bool = False,
                runtime_capabilities: dict[str, Any] | None = None,
                runtime_task_types: list[str] | None = None,
                active_manual_fields: tuple[str, ...] = (),
                active_profile: tuple[tuple[str, Any], ...] = ()) -> ModelSpec:
    if isinstance(raw, str):
        model_id = _require_nonempty_string(raw, field_name=f"provider {provider_id} model")
        return ModelSpec(provider_id, provider_name, model_id, model_id)
    if not isinstance(raw, dict):
        raise ConfigError(f"provider {provider_id} models must contain strings or objects")
    model_id = _require_nonempty_string(raw.get("id"), field_name=f"provider {provider_id} model.id")
    # A user-set display_name overrides the provider-reported name for all
    # human-facing surfaces (right-bottom picker, Crew panel). The original
    # ``name`` is preserved untouched so clearing display_name restores it, and
    # ``id``/``invocation_target`` are never affected, so wire routing and
    # manual-capability deployment bindings stay intact.
    display_raw = raw.get("display_name")
    name_raw = raw.get("name")
    if isinstance(display_raw, str) and display_raw.strip():
        name = display_raw.strip()
    elif isinstance(name_raw, str) and name_raw.strip():
        name = name_raw.strip()
    else:
        name = model_id

    capabilities = (runtime_capabilities if runtime_capabilities is not None
                    else model_capability_from_row(raw, native_anthropic=native_anthropic))
    reasoning = capabilities["reasoning"]

    model_transport = str(raw.get("transport") or "").strip().lower()
    if model_transport and model_transport not in _ALLOWED_TRANSPORTS:
        raise ConfigError(
            f"provider {provider_id} model {model_id} has unsupported transport {model_transport!r}"
        )

    routing = model_routing_from_row(raw)
    return ModelSpec(
        provider_id,
        provider_name,
        model_id,
        name,
        context_window=capabilities["context_window"],
        max_output_tokens=capabilities["max_output_tokens"],
        input_modalities=tuple(capabilities["input_modalities"]),
        output_modalities=tuple(capabilities["output_modalities"]),
        **model_reasoning_fields(reasoning),
        thinking_preference=(
            str(raw.get("thinking_preference") or "auto").strip().lower()
            if str(raw.get("thinking_preference") or "auto").strip().lower() in {"auto", "on", "off"}
            else "auto"
        ),
        capability_source=str(reasoning["source"] or "provider"),
        tool_use=capabilities["tool_use"],
        transport=model_transport,
        invocation_target=(str(raw.get("invocation_target") or "").strip() or model_id),
        invocation_target_kind=(str(raw.get("invocation_target_kind") or "model").strip().lower() or "model"),
        lifecycle=(str(raw.get("lifecycle") or "active").strip().lower() or "active"),
        catalog_source=(str(raw.get("catalog_source") or raw.get("capability_source") or "provider").strip().lower() or "provider"),
        **model_routing_fields(routing),
        tier=_model_tier(raw),
        manual_tool_override_present=(
            isinstance(raw.get("manual_capabilities"), dict)
            and isinstance(raw["manual_capabilities"].get("fields"), dict)
            and "tool_use" in raw["manual_capabilities"]["fields"]
        ),
        manual_capability_fields=active_manual_fields,
        active_profile=active_profile,
        task_types=tuple(runtime_task_types if runtime_task_types is not None
                         else (raw.get("task_types") if isinstance(raw.get("task_types"), list)
                               else ["unknown"])),
        agent_candidate=raw.get("agent_candidate") if isinstance(raw.get("agent_candidate"), bool) else None,
    )


_ROUTING_TIERS = {"fast", "balanced", "strong"}


def _model_tier(raw: dict) -> str:
    """Legacy singular routing tier; ``''`` when absent/invalid."""
    routing = raw.get("routing")
    value = routing.get("tier") if isinstance(routing, dict) else raw.get("tier")
    text = str(value or "").strip().lower()
    return text if text in _ROUTING_TIERS else ""


def _provider_credentials(
    raw: dict[str, Any], provider_id: str, credential_store: CredentialStore | None,
    *, allow_legacy_plaintext: bool, resolve_credentials: bool,
) -> tuple[str, str, str | None, dict[str, str]]:
    """Validate credential metadata; never touch the vault for catalog-only reads."""
    # Modern releases store live secrets outside providers.json. Legacy plaintext
    # A non-empty legacy ``api_key`` is intentionally rejected during normal
    # runtime loading. ``migrate-credentials`` is the only supported reader of
    # that legacy plaintext field.
    api_key_raw = raw.get("api_key", "")
    if not isinstance(api_key_raw, str):
        raise ConfigError(f"provider {provider_id}.api_key must be a string")
    if api_key_raw and not allow_legacy_plaintext:
        raise ConfigError(
            f"provider {provider_id}.api_key is plaintext; run 'kiro-byo migrate-credentials' "
            "or use the management UI"
        )
    credential_ref_raw = raw.get("credential_ref", "")
    if not isinstance(credential_ref_raw, str):
        raise ConfigError(f"provider {provider_id}.credential_ref must be a string")
    credential_ref = credential_ref_raw.strip()

    secret_headers: dict[str, str] = {}
    credential_record: str | None = ""
    if credential_ref and resolve_credentials:
        try:
            store = credential_store or default_credential_store()
            stored = store.get(credential_ref)
        except CredentialStoreError as exc:
            raise ConfigError(
                f"provider {provider_id} credential {credential_ref!r} could not be read: {exc}"
            ) from exc
        if stored is None:
            raise ConfigError(
                f"provider {provider_id} credential {credential_ref!r} is not configured"
            )
        credential_record = stored
        secrets = decode_provider_secrets(stored)
        api_key_raw = secrets.api_key
        secret_headers = dict(secrets.headers)
    elif credential_ref and not resolve_credentials:
        # Model discovery only needs provider/model metadata. Never touch the OS
        # credential store from the long-lived KiroCrew gateway model-list path.
        api_key_raw = ""
        credential_record = None
    return api_key_raw, credential_ref, credential_record, secret_headers


def _provider_models(
    raw: dict[str, Any], provider_id: str, provider_name: str,
    preset_id: str, preset: Any, base_url: str, provider_type: str,
    *, resolve_credentials: bool, credential_record: str | None,
) -> tuple[str, tuple[ModelSpec, ...], bool]:
    """Build runtime models with scoped user claims; retain relay wire isolation."""
    models_raw = raw.get("models", [])
    if not isinstance(models_raw, list):
        raise ConfigError(f"provider {provider_id}.models must be an array")
    profiled_models: list[Any] = []
    official_endpoint = official_endpoint_for_preset(preset, base_url)
    # A preset name does not make an arbitrary relay vendor-native. If a saved
    # config points a native preset transport at a non-official endpoint, fail
    # safe to the generic OpenAI-compatible wire contract. This prevents
    # leaking vendor-only fields (or incompatible auth/protocol assumptions) to
    # relays while preserving the user's provider instance and model catalog.
    if (
        preset is not None
        and preset.id != "custom"
        and not official_endpoint
        and provider_type == preset.transport
        and provider_type not in {"openai-compatible", "openai-chat-completions"}
    ):
        provider_type = "openai-compatible"
    for model_row in models_raw:
        if isinstance(model_row, str):
            row = {"id": model_row, "name": model_row}
            profiled_models.append(merge_official_model_profile(preset_id, row) if official_endpoint else row)
        elif isinstance(model_row, dict):
            profiled_models.append(merge_official_model_profile(preset_id, model_row) if official_endpoint else model_row)
        else:
            profiled_models.append(model_row)
    from ..bailian_contract import restrict_connection_model_transport
    profiled_models = [restrict_product_model_transport(preset_id, base_url, restrict_connection_model_transport(base_url, row)) if isinstance(row, dict) else row for row in profiled_models]
    # Runtime, ACP catalogue picker and all Type routing must exclude models
    # explicitly hidden in BYO. Hide is provider-instance-scoped and survives
    # re-discovery; no remote model is deleted.
    hidden_raw = raw.get("hidden_model_ids", [])
    if not isinstance(hidden_raw, list) or any(not isinstance(mid, str) for mid in hidden_raw):
        raise ConfigError(f"provider {provider_id}.hidden_model_ids must be a string array")
    hidden_ids = set(hidden_raw)
    profiled_models = [row for row in profiled_models
                       if not isinstance(row, dict) or str(row.get("id") or "") not in hidden_ids]
    # Runtime and model-card preview must use the same scoped manual resolver.
    # The catalogue-only picker deliberately does not read credentials or
    # activate user claims; this work happens only for actual ACP execution.
    runtime_models: list[ModelSpec] = []
    for model in profiled_models:
        capabilities = None
        tasks = None
        active_fields: tuple[str, ...] = ()
        active_profile: tuple[tuple[str, Any], ...] = ()
        native_anthropic = (
            official_endpoint and provider_type == "anthropic-messages"
            and isinstance(model, dict)
            and str(model.get("transport") or provider_type).strip().lower() == "anthropic-messages"
        )
        if (resolve_credentials and isinstance(model, dict)
                and isinstance(model.get("manual_capabilities"), dict)):
            # Local import avoids the config -> manual_overrides -> config cycle.
            from .model_manual_overrides import bound_manual_capabilities
            transport = str(model.get("transport") or provider_type).strip().lower()
            automatic = model_capability_from_row(model, native_anthropic=native_anthropic)
            capabilities, tasks, manual_state = bound_manual_capabilities(
                raw, model, transport, credential_record, automatic,
            )
            active_fields = tuple(sorted(manual_state.get("sources", {})))
        if resolve_credentials and isinstance(model, dict) and isinstance(model.get("profile_notes"), dict):
            # The drawer uses this exact bound/validated profile projector.
            # Never reuse stale profile fields after a provider/credential change.
            from .model_profile_notes import public_profile
            transport = str(model.get("transport") or provider_type).strip().lower()
            profile = public_profile(raw, model, transport, credential_record)
            active_profile = tuple(sorted(
                (name, value) for name, value in profile["fields"].items()
                if profile["field_status"].get(name) == "active"
            ))
        # Use the same endpoint-scoped wire contract as the adapter and drawer.
        # Keep manual-override binding on the saved transport; only the runtime
        # view changes, so no credentials or deployment records are migrated.
        if isinstance(model, dict):
            from ..bailian_contract import effective_chat_transport, reasoning_contract, project_reasoning
            wire_id = str(model.get("invocation_target") or model.get("id") or "")
            chat_path = str(raw.get("chat_completions_path") or "/chat/completions")
            bound_transport = effective_chat_transport(base_url, chat_path, provider_type,
                str(model.get("transport") or "").strip().lower(), wire_id)
            contract = reasoning_contract(base_url, chat_path, bound_transport, wire_id)
            if contract is not None:
                capabilities = project_reasoning(capabilities if capabilities is not None else
                    model_capability_from_row(model, native_anthropic=native_anthropic), contract)
        runtime_models.append(_load_model(
            provider_id, provider_name, model, native_anthropic=native_anthropic,
            runtime_capabilities=capabilities, runtime_task_types=tasks,
            active_manual_fields=active_fields, active_profile=active_profile,
        ))
    models = tuple(runtime_models)
    return provider_type, models, official_endpoint


def _provider_commercial_identity(
    raw: dict[str, Any], preset_id: str, base_url: str, official_endpoint: bool,
) -> tuple[str, str, str, str]:
    """Official endpoint data wins; relays retain user-managed commercial identity."""
    inferred_identity = connection_identity(preset_id, base_url)
    # For a known official Product/Profile endpoint, endpoint metadata is the
    # authoritative commercial identity. Persisted identity fields are merely a
    # cache and may be stale after a user changes region/plan or after a product
    # overlay updates an endpoint. Arbitrary relays keep their explicit saved
    # identity because an unknown URL cannot prove a commercial product.
    if official_endpoint:
        # URL is normally authoritative, except when multiple commercial
        # Products intentionally share the same official inference endpoint.
        # In that ambiguous case preserve only a persisted identity that still
        # validates against the current catalogue/profile URL.
        saved_identity = saved_connection_identity(
            preset_id, base_url, str(raw.get("product_id") or ""), str(raw.get("profile_id") or ""),
        )
        resolved_identity = saved_identity or inferred_identity
        platform_id = resolved_identity.platform_id
        product_id = resolved_identity.product_id
        profile_id = resolved_identity.profile_id
        entitlement = resolved_identity.entitlement
    else:
        platform_id = str(raw.get("platform_id") or inferred_identity.platform_id).strip().lower()
        product_id = str(raw.get("product_id") or inferred_identity.product_id).strip().lower()
        profile_id = str(raw.get("profile_id") or inferred_identity.profile_id).strip().lower()
        entitlement = str(raw.get("entitlement") or inferred_identity.entitlement).strip().lower()
    return platform_id, product_id, profile_id, entitlement


def _load_provider(
    raw: Any,
    credential_store: CredentialStore | None = None,
    *,
    allow_legacy_plaintext: bool = False,
    resolve_credentials: bool = True,
) -> ProviderSpec:
    if not isinstance(raw, dict):
        raise ConfigError("each provider must be an object")
    provider_id = _require_nonempty_string(raw.get("id"), field_name="provider.id")
    if "/" in provider_id:
        raise ConfigError(f"provider.id may not contain '/': {provider_id}")
    provider_name_raw = raw.get("name")
    provider_name = (
        provider_name_raw.strip()
        if isinstance(provider_name_raw, str) and provider_name_raw.strip()
        else provider_id
    )
    preset_raw = raw.get("preset_id", "custom")
    preset_id = preset_raw.strip() if isinstance(preset_raw, str) and preset_raw.strip() else "custom"
    provider_type = str(raw.get("type") or "openai-compatible").strip().lower()
    if provider_type not in _ALLOWED_TRANSPORTS:
        raise ConfigError(
            f"provider {provider_id} has unsupported type {provider_type!r}; "
            "install a matching Kiro BYO transport adapter"
        )
    base_url = _require_nonempty_string(raw.get("base_url"), field_name=f"provider {provider_id}.base_url")

    # Upgrade only verified first-party endpoints to the installed native wire
    # adapter. Historical endpoint aliases are catalogue data, so config loading
    # does not contain provider-brand branches. Relays remain compatible-mode.
    preset = provider_preset(preset_id)
    if preset is not None and preset.id != "custom" and official_endpoint_for_preset(preset, base_url):
        if provider_type in {"openai-compatible", "openai-chat-completions", preset.transport}:
            base_url = migrate_official_base_url(preset, base_url)
            provider_type = connection_default_transport(preset, base_url)
    api_key_raw, credential_ref, credential_record, secret_headers = _provider_credentials(
        raw, provider_id, credential_store, allow_legacy_plaintext=allow_legacy_plaintext,
        resolve_credentials=resolve_credentials,
    )

    provider_type, models, official_endpoint = _provider_models(
        raw, provider_id, provider_name, preset_id, preset, base_url,
        provider_type, resolve_credentials=resolve_credentials,
        credential_record=credential_record,
    )

    default_model_raw = raw.get("default_model", "")
    default_model = default_model_raw.strip() if isinstance(default_model_raw, str) else ""
    if default_model and all(model.model_id != default_model for model in models):
        raise ConfigError(
            f"provider {provider_id}.default_model {default_model!r} is not present in its models list"
        )

    timeout_raw = raw.get("timeout_seconds", 120)
    try:
        timeout_seconds = float(timeout_raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"provider {provider_id}.timeout_seconds must be a number") from exc
    if timeout_seconds <= 0:
        raise ConfigError(f"provider {provider_id}.timeout_seconds must be > 0")

    stream_raw = raw.get("stream", True)
    if not isinstance(stream_raw, bool):
        raise ConfigError(f"provider {provider_id}.stream must be true or false")
    stream = stream_raw
    path_raw = raw.get("chat_completions_path", "/chat/completions")
    chat_completions_path = _require_nonempty_string(
        path_raw, field_name=f"provider {provider_id}.chat_completions_path"
    )

    headers_raw = raw.get("headers", {})
    if not isinstance(headers_raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in headers_raw.items()
    ):
        raise ConfigError(f"provider {provider_id}.headers must be a string-to-string object")
    secret_header_names = [name for name in headers_raw if is_sensitive_header(name)]
    if secret_header_names and not allow_legacy_plaintext:
        raise ConfigError(
            f"provider {provider_id}.headers contains sensitive plaintext header(s): "
            + ", ".join(secret_header_names)
            + "; run 'kiro-byo migrate-credentials' or use the management UI"
        )

    extra_body_raw = raw.get("extra_body", {})
    if not isinstance(extra_body_raw, dict):
        raise ConfigError(f"provider {provider_id}.extra_body must be an object")

    temperature: float | None = None
    if raw.get("temperature") is not None:
        try:
            temperature = float(raw["temperature"])
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"provider {provider_id}.temperature must be a number or null") from exc

    # Secret headers stored in the credential backend intentionally win over
    # same-named plaintext headers so a stale config cannot override a rotated
    # token.
    resolved_headers = dict(headers_raw)
    resolved_headers.update(secret_headers)

    platform_id, product_id, profile_id, entitlement = _provider_commercial_identity(
        raw, preset_id, base_url, official_endpoint,
    )

    revision = str(raw.get("connection_revision") or "")
    media_json_routes, media_json_route_state = bound_media_json_routes(raw.get("media_json_routes"), revision)

    return ProviderSpec(
        id=provider_id,
        name=provider_name,
        type=provider_type,
        base_url=base_url.rstrip("/"),
        api_key=api_key_raw,
        models=models,
        credential_ref=credential_ref,
        default_model=default_model,
        timeout_seconds=timeout_seconds,
        stream=stream,
        chat_completions_path=chat_completions_path,
        headers=resolved_headers,
        extra_body=dict(extra_body_raw),
        temperature=temperature,
        preset_id=preset_id,
        platform_id=platform_id,
        product_id=product_id,
        profile_id=profile_id,
        entitlement=entitlement,
        connection_revision=revision,
        media_json_routes=media_json_routes,
        media_json_route_state=media_json_route_state,
    )
