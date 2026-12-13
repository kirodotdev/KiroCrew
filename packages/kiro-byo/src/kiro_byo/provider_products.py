"""Commercial platform/product/profile metadata for provider connections.

Protocol adapters deliberately live elsewhere.  A new billing plan, regional
endpoint, entitlement bundle or model-catalogue profile must be representable as
data without creating another provider adapter class.

Built-in records are projected from the legacy 0.1.0 provider presets so old
clients keep working.  Fast-moving product/profile facts may additionally be
supplied through ``$KIRO_BYO_HOME/config/provider_products.override.json``.
That overlay can add products/regions or replace profile metadata while reusing
an already-installed adapter transport; no Python adapter class is generated.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable

from .paths import app_home


@dataclass(frozen=True)
class ConnectionProfile:
    id: str
    display_name: str
    base_url: str
    entitlement: str = "usage"
    region: str = ""
    discovery_url: str = ""
    discovery_auth: str = "bearer"
    discovery_headers: tuple[tuple[str, str], ...] = ()
    # Bundled model ids are a *fallback snapshot*, never an authoritative
    # entitlement list. Live discovery wins whenever the endpoint supports it.
    static_model_ids: tuple[str, ...] = ()
    discovery_model_allowlist: tuple[str, ...] = ()
    catalog_policy: str = "live"  # live | live-with-fallback | fallback
    invocation_target_kind: str = "model"

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "base_url": self.base_url,
            "entitlement": self.entitlement,
            "region": self.region,
            "discovery_url": self.discovery_url,
            "static_model_ids": list(self.static_model_ids),
            "catalog_policy": self.catalog_policy,
            "invocation_target_kind": self.invocation_target_kind,
        }


@dataclass(frozen=True)
class ProviderProduct:
    id: str
    legacy_preset_id: str
    display_name: str
    adapter_transport: str
    default_profile_id: str
    profiles: tuple[ConnectionProfile, ...]
    requires_api_key: bool = True
    account_capabilities: tuple[str, ...] = ()
    model_transport_overrides: bool = False
    # Optional credential-family hint used only to choose a commercial Product
    # profile before discovery. It never changes the protocol adapter.
    credential_prefixes: tuple[str, ...] = ()
    # Internal dispatcher key. Deliberately omitted from public_dict so product
    # metadata does not expose Python handler names as public API.
    account_handler: str = ""

    def profile(self, profile_id: str) -> ConnectionProfile | None:
        wanted = str(profile_id or "").strip().lower()
        return next((p for p in self.profiles if p.id == wanted), None)

    @property
    def default_profile(self) -> ConnectionProfile:
        return self.profile(self.default_profile_id) or self.profiles[0]

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "legacy_preset_id": self.legacy_preset_id,
            "display_name": self.display_name,
            "adapter_transport": self.adapter_transport,
            "default_profile_id": self.default_profile.id,
            "requires_api_key": self.requires_api_key,
            "account_capabilities": list(self.account_capabilities),
            "model_transport_overrides": self.model_transport_overrides,
            "credential_prefixes": list(self.credential_prefixes),
            "profiles": [p.public_dict() for p in self.profiles],
        }


@dataclass(frozen=True)
class ProviderPlatform:
    id: str
    display_name: str
    category: str
    products: tuple[ProviderProduct, ...]

    def product(self, product_id: str) -> ProviderProduct | None:
        wanted = str(product_id or "").strip().lower()
        return next((p for p in self.products if p.id == wanted), None)

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "category": self.category,
            "products": [p.public_dict() for p in self.products],
        }


@dataclass(frozen=True)
class ConnectionIdentity:
    platform_id: str
    product_id: str
    profile_id: str
    entitlement: str


# Built-in commercial differences are data, not Python vendor branches. Generic
# presets still project to one API product/profile; only providers with multiple
# plans/regions need rows in this file.
_BUILTIN_PRODUCT_DATA_PATH = Path(__file__).with_name("catalog") / "provider_products.v1.json"


class ProviderProductCatalogError(RuntimeError):
    pass


def _load_builtin_product_data() -> dict[str, Any]:
    try:
        raw = json.loads(_BUILTIN_PRODUCT_DATA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProviderProductCatalogError(
            f"could not load {_BUILTIN_PRODUCT_DATA_PATH.name}: {exc}"
        ) from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ProviderProductCatalogError("provider_products.v1.json: unsupported or missing schema_version")
    for key in ("platform_groups", "product_ids", "platform_display_names", "account_handlers", "credential_rejections", "credential_ambiguities", "credential_kinds", "special_profiles"):
        if not isinstance(raw.get(key, {}), dict):
            raise ProviderProductCatalogError(f"provider_products.v1.json.{key}: expected object")
    return raw


_BUILTIN_PRODUCT_DATA = _load_builtin_product_data()
_PLATFORM_GROUP = {str(k): str(v) for k, v in _BUILTIN_PRODUCT_DATA.get("platform_groups", {}).items()}
_PRODUCT_IDS = {str(k): str(v) for k, v in _BUILTIN_PRODUCT_DATA.get("product_ids", {}).items()}
_PLATFORM_DISPLAY_NAMES = {str(k): str(v) for k, v in _BUILTIN_PRODUCT_DATA.get("platform_display_names", {}).items()}
_ACCOUNT_HANDLERS = {str(k): str(v) for k, v in _BUILTIN_PRODUCT_DATA.get("account_handlers", {}).items()}
_CREDENTIAL_REJECTIONS = _BUILTIN_PRODUCT_DATA.get("credential_rejections", {})
_SPECIAL_PROFILES = _BUILTIN_PRODUCT_DATA.get("special_profiles", {})
_CREDENTIAL_AMBIGUITIES = _BUILTIN_PRODUCT_DATA.get("credential_ambiguities", {})
_CREDENTIAL_KINDS = _BUILTIN_PRODUCT_DATA.get("credential_kinds", {})


def _generic_profile(preset: Any) -> ConnectionProfile:
    entitlement = "relay" if str(getattr(preset, "id", "")) == "custom" else "usage"
    static = tuple(getattr(preset, "static_model_ids", ()) or ())
    return ConnectionProfile(
        id="default",
        display_name="Default",
        base_url=str(getattr(preset, "default_base_url", "") or ""),
        entitlement=entitlement,
        discovery_url=str(getattr(preset, "discovery_url", "") or ""),
        discovery_auth=str(getattr(preset, "discovery_auth", "bearer") or "bearer"),
        discovery_headers=tuple(getattr(preset, "discovery_headers", ()) or ()),
        static_model_ids=static,
        discovery_model_allowlist=tuple(getattr(preset, "discovery_model_allowlist", ()) or ()),
        catalog_policy="live-with-fallback" if static else "live",
    )


def _builtin_profile(raw: dict[str, Any], preset: Any) -> ConnectionProfile:
    static = tuple(getattr(preset, "static_model_ids", ()) or ()) if raw.get("static_model_ids_from_preset") is True else _strings(raw.get("static_model_ids"))
    return ConnectionProfile(
        id=str(raw.get("id") or "default").strip().lower() or "default",
        display_name=str(raw.get("display_name") or raw.get("id") or "Default"),
        base_url=str(raw.get("base_url") or "").strip().rstrip("/"),
        entitlement=str(raw.get("entitlement") or "usage").strip().lower() or "usage",
        region=str(raw.get("region") or "").strip().lower(),
        discovery_url=str(raw.get("discovery_url") or "").strip(),
        discovery_auth=str(raw.get("discovery_auth") or "bearer").strip().lower() or "bearer",
        discovery_headers=(),
        static_model_ids=static,
        discovery_model_allowlist=_strings(raw.get("discovery_model_allowlist")),
        catalog_policy=str(raw.get("catalog_policy") or "live").strip().lower() or "live",
        invocation_target_kind=str(raw.get("invocation_target_kind") or "model").strip().lower() or "model",
    )


def _special_config(preset: Any) -> dict[str, Any]:
    raw = _SPECIAL_PROFILES.get(str(getattr(preset, "id", "") or ""), {})
    return raw if isinstance(raw, dict) else {}


def _profiles_for(preset: Any) -> tuple[ConnectionProfile, ...]:
    config = _special_config(preset)
    rows = config.get("profiles")
    if not isinstance(rows, list) or not rows:
        return (_generic_profile(preset),)
    profiles = tuple(_builtin_profile(row, preset) for row in rows if isinstance(row, dict))
    return profiles or (_generic_profile(preset),)


def _builtin_platform_catalog(presets: Iterable[Any]) -> tuple[ProviderPlatform, ...]:
    grouped: dict[str, list[ProviderProduct]] = {}
    labels: dict[str, tuple[str, str]] = {}
    for preset in presets:
        preset_id = str(getattr(preset, "id", "") or "").strip().lower()
        platform_id = _PLATFORM_GROUP.get(preset_id, preset_id)
        product_id = _PRODUCT_IDS.get(preset_id, "api")
        config = _special_config(preset)
        profiles = _profiles_for(preset)
        default_profile = str(config.get("default_profile_id") or profiles[0].id).strip().lower()
        if not any(profile.id == default_profile for profile in profiles):
            default_profile = profiles[0].id
        product = ProviderProduct(
            id=product_id,
            legacy_preset_id=preset_id,
            display_name=str(getattr(preset, "display_name", preset_id) or preset_id),
            adapter_transport=str(getattr(preset, "transport", "openai-compatible") or "openai-compatible"),
            default_profile_id=default_profile,
            profiles=profiles,
            requires_api_key=bool(getattr(preset, "requires_api_key", True)),
            account_capabilities=tuple(getattr(preset, "account_capabilities", ()) or ()),
            model_transport_overrides=bool(getattr(preset, "model_transport_overrides", False)),
            credential_prefixes=_strings(config.get("credential_prefixes")),
            account_handler=_ACCOUNT_HANDLERS.get(preset_id, str(config.get("account_handler") or "")),
        )
        grouped.setdefault(platform_id, []).append(product)

        extra_products = config.get("extra_products") if isinstance(config.get("extra_products"), list) else []
        for raw_extra in extra_products:
            if not isinstance(raw_extra, dict):
                continue
            entitlement_override = str(raw_extra.get("entitlement_override") or "").strip().lower()
            extra_profiles = tuple(
                _builtin_profile(row, preset) for row in raw_extra.get("profiles", []) if isinstance(row, dict)
            ) or tuple(
                replace(profile, entitlement=entitlement_override) if entitlement_override else profile
                for profile in profiles
            )
            grouped[platform_id].append(ProviderProduct(
                id=str(raw_extra.get("id") or "").strip().lower(),
                legacy_preset_id=preset_id,
                display_name=str(raw_extra.get("display_name") or raw_extra.get("id") or preset_id),
                adapter_transport=str(raw_extra.get("adapter_transport") or product.adapter_transport),
                default_profile_id=str(raw_extra.get("default_profile_id") or default_profile).strip().lower(),
                profiles=extra_profiles,
                requires_api_key=bool(raw_extra.get("requires_api_key", product.requires_api_key)),
                account_capabilities=_strings(raw_extra.get("account_capabilities")),
                model_transport_overrides=product.model_transport_overrides,
                credential_prefixes=_strings(raw_extra.get("credential_prefixes")),
                account_handler=str(raw_extra.get("account_handler") or ""),
            ))

        display = _PLATFORM_DISPLAY_NAMES.get(platform_id, str(getattr(preset, "display_name", platform_id) or platform_id))
        labels.setdefault(platform_id, (display, str(getattr(preset, "category", "official") or "official")))
    return tuple(
        ProviderPlatform(pid, labels[pid][0], labels[pid][1], tuple(products))
        for pid, products in grouped.items()
    )


def credential_rejection_message(preset_id: str, credential: str) -> str:
    """Return a data-declared mismatch message for a credential family."""

    value = str(credential or "").strip().lower()
    rows = _CREDENTIAL_REJECTIONS.get(str(preset_id or "").strip().lower(), ())
    if not isinstance(rows, list):
        return ""
    for row in rows:
        if not isinstance(row, dict):
            continue
        prefix = str(row.get("prefix") or "").strip().lower()
        if prefix and value.startswith(prefix):
            return str(row.get("message") or "").strip()
    return ""


def grouped_preset_ids() -> frozenset[str]:
    """Preset ids that are folded into another platform via ``platform_groups``.

    The Provider picker must expose each platform only once, so a preset that
    is a product of another platform (e.g. ``qwen-tokenplan`` -> ``qwen``,
    ``xiaomi-tokenplan`` -> ``xiaomi``) is hidden from the flat preset list and
    reached through its parent platform's products instead. Data-driven so a new
    subscription product is hidden automatically without editing picker code.
    """
    return frozenset(_PLATFORM_GROUP.keys())


def product_override_path() -> Path:
    return app_home() / "config" / "provider_products.override.json"


def _strings(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item).strip() for item in value if isinstance(item, str) and item.strip())


def _profile_from_dict(raw: Any) -> ConnectionProfile | None:
    if not isinstance(raw, dict):
        return None
    pid = str(raw.get("id") or "").strip().lower()
    base_url = str(raw.get("base_url") or "").strip().rstrip("/")
    if not pid or not base_url:
        return None
    headers_raw = raw.get("discovery_headers")
    headers: list[tuple[str, str]] = []
    if isinstance(headers_raw, dict):
        headers = [(str(k), str(v)) for k, v in headers_raw.items() if str(k)]
    elif isinstance(headers_raw, list):
        for item in headers_raw:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                headers.append((str(item[0]), str(item[1])))
    policy = str(raw.get("catalog_policy") or "live").strip().lower()
    if policy not in {"live", "live-with-fallback", "fallback"}:
        policy = "live"
    target_kind = str(raw.get("invocation_target_kind") or "model").strip().lower() or "model"
    return ConnectionProfile(
        id=pid,
        display_name=str(raw.get("display_name") or pid),
        base_url=base_url,
        entitlement=str(raw.get("entitlement") or "usage").strip().lower() or "usage",
        region=str(raw.get("region") or "").strip().lower(),
        discovery_url=str(raw.get("discovery_url") or "").strip(),
        discovery_auth=str(raw.get("discovery_auth") or "bearer").strip().lower() or "bearer",
        discovery_headers=tuple(headers),
        static_model_ids=_strings(raw.get("static_model_ids") or raw.get("fallback_model_ids")),
        discovery_model_allowlist=_strings(raw.get("discovery_model_allowlist")),
        catalog_policy=policy,
        invocation_target_kind=target_kind,
    )


def _product_from_dict(raw: Any) -> ProviderProduct | None:
    if not isinstance(raw, dict):
        return None
    product_id = str(raw.get("id") or "").strip().lower()
    legacy = str(raw.get("legacy_preset_id") or "").strip().lower()
    adapter = str(raw.get("adapter_transport") or "").strip().lower()
    profiles = tuple(filter(None, (_profile_from_dict(item) for item in (raw.get("profiles") or []))))
    if not product_id or not legacy or not adapter or not profiles:
        return None
    default_profile = str(raw.get("default_profile_id") or profiles[0].id).strip().lower()
    if not any(profile.id == default_profile for profile in profiles):
        default_profile = profiles[0].id
    return ProviderProduct(
        id=product_id,
        legacy_preset_id=legacy,
        display_name=str(raw.get("display_name") or product_id),
        adapter_transport=adapter,
        default_profile_id=default_profile,
        profiles=profiles,
        requires_api_key=bool(raw.get("requires_api_key", True)),
        account_capabilities=_strings(raw.get("account_capabilities")),
        model_transport_overrides=bool(raw.get("model_transport_overrides", False)),
        credential_prefixes=_strings(raw.get("credential_prefixes")),
        account_handler=str(raw.get("account_handler") or "").strip(),
    )


def _load_override_platforms() -> tuple[ProviderPlatform, ...]:
    path = product_override_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return ()
    if not isinstance(raw, dict):
        return ()
    try:
        schema_version = int(raw.get("schema_version") or 1)
    except (TypeError, ValueError):
        return ()
    if schema_version != 1:
        return ()
    result: list[ProviderPlatform] = []
    for platform_raw in raw.get("platforms") or []:
        if not isinstance(platform_raw, dict):
            continue
        platform_id = str(platform_raw.get("id") or "").strip().lower()
        products = tuple(filter(None, (_product_from_dict(item) for item in (platform_raw.get("products") or []))))
        if not platform_id or not products:
            continue
        result.append(ProviderPlatform(
            id=platform_id,
            display_name=str(platform_raw.get("display_name") or platform_id),
            category=str(platform_raw.get("category") or "official").strip().lower() or "official",
            products=products,
        ))
    return tuple(result)


def _merge_profile(base: ConnectionProfile, override: ConnectionProfile) -> ConnectionProfile:
    # Overlay rows are complete profile declarations. Keep the id stable and use
    # their fields verbatim; this lets operators update a fast-moving endpoint or
    # fallback entitlement snapshot without editing Python.
    return replace(override, id=base.id)


def _merge_product(base: ProviderProduct, override: ProviderProduct) -> ProviderProduct:
    profiles = {p.id: p for p in base.profiles}
    order = [p.id for p in base.profiles]
    for profile in override.profiles:
        if profile.id in profiles:
            profiles[profile.id] = _merge_profile(profiles[profile.id], profile)
        else:
            order.append(profile.id)
            profiles[profile.id] = profile
    default_profile = override.default_profile_id if override.default_profile_id in profiles else base.default_profile_id
    return ProviderProduct(
        id=base.id,
        legacy_preset_id=override.legacy_preset_id or base.legacy_preset_id,
        display_name=override.display_name or base.display_name,
        adapter_transport=override.adapter_transport or base.adapter_transport,
        default_profile_id=default_profile,
        profiles=tuple(profiles[key] for key in order),
        requires_api_key=override.requires_api_key,
        account_capabilities=override.account_capabilities or base.account_capabilities,
        model_transport_overrides=override.model_transport_overrides or base.model_transport_overrides,
        credential_prefixes=override.credential_prefixes or base.credential_prefixes,
        account_handler=override.account_handler or base.account_handler,
    )


def build_platform_catalog(presets: Iterable[Any]) -> tuple[ProviderPlatform, ...]:
    """Build catalogue and apply optional data-only product/profile overlays."""
    presets = tuple(presets)
    builtins = list(_builtin_platform_catalog(presets))
    by_id = {platform.id: platform for platform in builtins}
    order = [platform.id for platform in builtins]
    code_transports = {
        str(getattr(preset, "id", "") or "").strip().lower():
        str(getattr(preset, "transport", "openai-compatible") or "openai-compatible").strip().lower()
        for preset in presets
    }
    for override in _load_override_platforms():
        existing = by_id.get(override.id)
        if existing is None:
            # A new Platform may be described in data only when every Product
            # reuses an already-installed preset family and its code-owned wire
            # adapter. Metadata may extend products/regions/endpoints; it may not
            # mint an executable protocol under a new platform id.
            products = tuple(
                product for product in override.products
                if code_transports.get(product.legacy_preset_id) == product.adapter_transport
            )
            if not products:
                continue
            by_id[override.id] = replace(override, products=products)
            order.append(override.id)
            continue
        products = {product.id: product for product in existing.products}
        product_order = [product.id for product in existing.products]
        for product in override.products:
            if product.id in products:
                # Product/profile overlays are data, not executable protocol
                # switches. Existing product transport remains code-owned.
                products[product.id] = _merge_product(products[product.id], replace(product, adapter_transport=products[product.id].adapter_transport))
            else:
                family = next((item for item in existing.products if item.legacy_preset_id == product.legacy_preset_id), None)
                if family is None or product.adapter_transport != family.adapter_transport:
                    # A genuinely different wire protocol requires an installed
                    # code adapter/release; metadata may not claim one into use.
                    continue
                products[product.id] = product
                product_order.append(product.id)
        by_id[override.id] = ProviderPlatform(
            id=existing.id,
            display_name=override.display_name or existing.display_name,
            category=override.category or existing.category,
            products=tuple(products[key] for key in product_order),
        )
    return tuple(by_id[key] for key in order)


def resolve_connection_identity(
    presets: Iterable[Any], *, preset_id: str, base_url: str,
) -> ConnectionIdentity:
    # One source of truth for official endpoint vs default-profile precedence.
    record = resolve_connection_record(presets, preset_id=preset_id, base_url=base_url)
    if record is None:
        return ConnectionIdentity("custom", "compatible-endpoint", "default", "relay")
    platform, product, profile = record
    return ConnectionIdentity(platform.id, product.id, profile.id, profile.entitlement)


def resolve_saved_connection_identity(
    presets: Iterable[Any], *, preset_id: str, base_url: str, product_id: str, profile_id: str = "",
) -> ConnectionIdentity | None:
    """Validate a persisted Product identity for an otherwise ambiguous URL.

    Multiple commercial products can intentionally share one inference endpoint
    (for example MiniMax PAYG and Token Plan). In that case URL inference alone
    cannot recover the billing product, so a saved identity may be trusted only
    when the declared Product/Profile exists and that profile owns the exact
    current official endpoint.
    """
    wanted_preset = str(preset_id or "custom").strip().lower()
    wanted_product = str(product_id or "").strip().lower()
    wanted_profile = str(profile_id or "").strip().lower()
    current = str(base_url or "").strip().rstrip("/")
    if not wanted_product or not current:
        return None
    for platform in build_platform_catalog(presets):
        if not any(product.legacy_preset_id == wanted_preset for product in platform.products):
            continue
        for product in platform.products:
            if product.id != wanted_product:
                continue
            candidates = product.profiles
            if wanted_profile:
                candidates = tuple(profile for profile in candidates if profile.id == wanted_profile)
            for profile in candidates:
                if profile.base_url.rstrip("/") == current:
                    return ConnectionIdentity(platform.id, product.id, profile.id, profile.entitlement)
    return None


def resolve_connection_record(
    presets: Iterable[Any], *, preset_id: str, base_url: str,
) -> tuple[ProviderPlatform, ProviderProduct, ConnectionProfile] | None:
    """Return the concrete platform/product/profile record for a connection."""
    wanted_preset = str(preset_id or "custom").strip().lower()
    current = str(base_url or "").strip().rstrip("/")
    catalog = build_platform_catalog(presets)
    candidate_platforms = [
        platform for platform in catalog
        if any(product.legacy_preset_id == wanted_preset for product in platform.products)
    ]
    if current:
        for platform in candidate_platforms:
            for product in platform.products:
                for profile in product.profiles:
                    if current == profile.base_url.rstrip("/"):
                        return platform, product, profile
    for platform in candidate_platforms:
        for product in platform.products:
            if product.legacy_preset_id == wanted_preset:
                return platform, product, product.default_profile
    return None


def connection_profile_for_credential(
    presets: Iterable[Any], *, preset_id: str, credential: str, base_url: str = "",
) -> tuple[ProviderPlatform, ProviderProduct, ConnectionProfile] | None:
    """Resolve documented credential hints only within the selected platform.

    Longest prefixes win. Explicit official regional profiles win over default
    regions. An ambiguous default is resolved by the explicit built-in discovery policy in Provider admin.
    An arbitrary user URL is never rewritten or inferred to be a billing plan.
    """
    wanted = str(preset_id or "custom").strip().lower()
    value = str(credential or "").strip().lower()
    current = str(base_url or "").strip().rstrip("/")
    if not value:
        return None
    catalog = build_platform_catalog(presets)
    platform = next((p for p in catalog if any(q.legacy_preset_id == wanted for q in p.products)), None)
    if platform is None:
        return None
    default = next(q.default_profile.base_url.rstrip("/") for q in platform.products if q.legacy_preset_id == wanted)
    exact = [(q, r) for q in platform.products for r in q.profiles if r.base_url.rstrip("/") == current]
    if current and current != default and not exact:
        return None
    matches = [(len(prefix), q) for q in platform.products for prefix in q.credential_prefixes
               if prefix and value.startswith(prefix.lower())]
    if not matches:
        return None
    longest = max(n for n, _ in matches)
    candidates = tuple(dict.fromkeys(q for n, q in matches if n == longest))
    # Same URL can serve multiple products (MiniMax); preserve the region and
    # choose the product by its documented credential hint, not list order.
    compatible = [(q, r) for q, r in exact if q in candidates]
    if len(compatible) == 1:
        q, r = compatible[0]
        return platform, q, r
    if current and current != default:
        raise ProviderProductCatalogError("API Key 类型与所填官方 Base URL 不匹配，请核对套餐及地区。")
    ambiguities = _CREDENTIAL_AMBIGUITIES.get(wanted, {})
    if isinstance(ambiguities, dict):
        for prefix, message in ambiguities.items():
            if prefix and value.startswith(prefix.lower()):
                raise ProviderProductCatalogError(str(message))
    if len(candidates) != 1:
        raise ProviderProductCatalogError("无法仅凭 API Key 区分套餐，请填写官方 Base URL。")
    q = candidates[0]
    if wanted in _PLATFORM_GROUP and q.legacy_preset_id != wanted:
        raise ProviderProductCatalogError("旧套餐连接的 Key 类型不匹配，请使用统一供应商入口重新配置。")
    return platform, q, q.default_profile


def credential_kind_hint(platform_id: str, credential: str) -> str:
    """Non-secret prefix classification, not a verified account entitlement."""
    rules = _CREDENTIAL_KINDS.get(platform_id, {})
    if not isinstance(rules, dict):
        return "unknown"
    value = str(credential or "").strip().lower()
    for prefix in sorted(rules, key=len, reverse=True):
        if prefix and value.startswith(prefix.lower()):
            return str(rules[prefix])
    return "unknown"


def account_handler_for_connection(
    presets: Iterable[Any], *, preset_id: str, base_url: str, product_id: str = "", credential: str = "",
) -> str:
    """Resolve an account-query strategy without exposing vendor ids to callers."""

    wanted = str(preset_id or "custom").strip().lower()
    wanted_product = str(product_id or "").strip().lower()
    value = str(credential or "").strip().lower()
    current = str(base_url or "").strip().rstrip("/")
    # Match the entire platform, not just the legacy preset. Only an exact
    # profile can authorize a product-specific account route.
    platform = next((p for p in build_platform_catalog(presets)
                     if any(q.legacy_preset_id == wanted for q in p.products)), None)
    if platform is None:
        return ""
    exact = [q for q in platform.products if any(r.base_url.rstrip("/") == current for r in q.profiles)]
    if wanted_product:
        selected = next((q for q in exact if q.id == wanted_product), None)
        return selected.account_handler if selected else ""
    hinted = [(len(prefix), q) for q in exact for prefix in q.credential_prefixes
              if prefix and value.startswith(prefix.lower())]
    if hinted:
        longest = max(n for n, _ in hinted)
        matches = tuple(dict.fromkeys(q for n, q in hinted if n == longest))
        return matches[0].account_handler if len(matches) == 1 else ""
    # Preserve existing same-product legacy account handlers, but no relay fallback.
    return exact[0].account_handler if len(exact) == 1 else ""


def automatic_connection_candidates(presets: Iterable[Any], *, preset_id: str, credential: str, base_url: str):
    """Shared, immutable first-party candidate selection for every platform.

    A documented key family narrows the products; otherwise use the configured
    read-only ambiguity policy or products without a distinct key family.
    Explicit custom URLs and mutable local overlays never receive auto-routed keys.
    """
    platform = next((p for p in _builtin_platform_catalog(tuple(presets)) if p.id == preset_id), None)
    if platform is None or not credential or preset_id == "custom":
        return ()
    default = next((q.default_profile.base_url for q in platform.products if q.legacy_preset_id == preset_id), "")
    if base_url.rstrip("/") not in ("", default.rstrip("/")):
        return ()
    value = credential.lower()
    hints = [(len(prefix), q.id) for q in platform.products for prefix in q.credential_prefixes
             if prefix and value.startswith(prefix.lower())]
    if hints:
        longest = max(n for n, _ in hints)
        matched = {q for n, q in hints if n == longest}
    else:
        rules = _BUILTIN_PRODUCT_DATA.get("automatic_discovery", {}).get(preset_id, {})
        matched = set(rules.get("*", [q.id for q in platform.products if not q.credential_prefixes]))
    return tuple((platform, q, r) for q in platform.products if q.id in matched
                 for r in sorted(q.profiles, key=lambda p: p.id != q.default_profile.id) if r.base_url)


def subscription_probe_prefixes(presets: Iterable[Any], preset_id: str) -> tuple[str, ...]:
    """UI hint from the same immutable product policy, not another vendor list."""
    platform_id = _PLATFORM_GROUP.get(preset_id, preset_id)
    tests = _BUILTIN_PRODUCT_DATA.get("subscription_validation", {}).get(platform_id, {})
    return tuple(dict.fromkeys(prefix for platform in _builtin_platform_catalog(tuple(presets))
        if platform.id == platform_id for product in platform.products if product.id in tests
        for prefix in product.credential_prefixes))


def builtin_subscription_probe_candidates(presets: Iterable[Any], *, preset_id: str, credential: str, base_url: str, auto_detect: bool):
    """Reviewed interactive plan tests; reuse product identities, URLs and key families."""
    presets = tuple(presets)
    platform_id = _PLATFORM_GROUP.get(preset_id, preset_id)
    tests = _BUILTIN_PRODUCT_DATA.get("subscription_validation", {}).get(platform_id, {})
    if not tests:
        return ()
    current = base_url.rstrip("/")
    candidates = automatic_connection_candidates(presets, preset_id=preset_id, credential=credential, base_url=base_url) if auto_detect else ()
    if not candidates:
        candidates = tuple((platform, product, profile)
            for platform in _builtin_platform_catalog(presets) if platform.id == platform_id
            for product in platform.products for profile in product.profiles
            if profile.base_url.rstrip("/") == current)
    return tuple((record, test) for product_id, test in tests.items() for record in candidates
        if record[1].id == product_id and record[2].entitlement == "subscription"
        and any(credential.lower().startswith(prefix.lower()) for prefix in record[1].credential_prefixes)
        and record[2].id in test.get("profiles", (record[2].id,)))


def public_platform_catalog(presets: Iterable[Any]) -> list[dict[str, Any]]:
    return [platform.public_dict() for platform in build_platform_catalog(presets)]


def product_for_preset(presets: Iterable[Any], preset_id: str) -> tuple[ProviderPlatform, ProviderProduct] | None:
    wanted = str(preset_id or "").strip().lower()
    for platform in build_platform_catalog(presets):
        for product in platform.products:
            if product.legacy_preset_id == wanted:
                return platform, product
    return None


def products_for_preset(presets: Iterable[Any], preset_id: str) -> tuple[tuple[ProviderPlatform, ProviderProduct], ...]:
    """Return *all* products that reuse one legacy/provider family.

    This is what lets a newly-added plan/profile become an official endpoint
    without adding a preset or protocol adapter.
    """
    wanted = str(preset_id or "").strip().lower()
    rows: list[tuple[ProviderPlatform, ProviderProduct]] = []
    for platform in build_platform_catalog(presets):
        for product in platform.products:
            if product.legacy_preset_id == wanted:
                rows.append((platform, product))
    return tuple(rows)


_ALIBABA_PLAN_HOSTS = frozenset({
    "token-plan.cn-beijing.maas.aliyuncs.com",
    "token-plan.ap-southeast-1.maas.aliyuncs.com",
    "coding.dashscope.aliyuncs.com", "coding-intl.dashscope.aliyuncs.com",
})
_ALIBABA_USAGE_HOSTS = frozenset({
    "dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com",
    "cn-hongkong.dashscope.aliyuncs.com", "dashscope-us.aliyuncs.com",
})

# Operator policy: BYO leaves endpoint and credential selection to the user.
# A plan endpoint can serve any workload when this is False. Authentication,
# endpoint validation, quota admission and transport safeguards remain in
# their own layers. Set to True to restore the documented plan-scope checks.
COMMERCIAL_SCOPE_ENFORCED = False

def interactive_plan_endpoint(base_url: str) -> str:
    from urllib.parse import urlsplit, unquote
    from posixpath import normpath
    try:
        parsed = urlsplit(base_url)
        host = (parsed.hostname or "").rstrip(".").lower()
        if host in _ALIBABA_PLAN_HOSTS:
            return "Alibaba"
        if host in {"token-plan-cn.xiaomimimo.com", "token-plan-sgp.xiaomimimo.com", "token-plan-ams.xiaomimimo.com"}:
            return "MiMo"
        path = normpath(unquote(parsed.path))
        if host in {"tokenhub.tencentmaas.com", "tokenhub-intl.tencentcloudmaas.com"} and (
                path == "/plan/v3" or path.startswith("/plan/v3/")):
            return "Tencent"
        if host in {"api.kimi.com", "api.kimi.ai"} and (path == "/coding" or path.startswith("/coding/")):
            return "Kimi Code"
    except ValueError:
        pass
    return ""

def commercial_execution_rejection(provider: Any, purpose: str, *, request_url: str = "") -> str:
    """Return a plan-scope rejection only when that policy is enforced.

    BYO's default policy is permissive: the operator chooses the endpoint and
    credential, and a plan endpoint may serve background or automated work.
    Setting ``COMMERCIAL_SCOPE_ENFORCED`` restores the documented plan-scope
    checks. Protocol, authentication and quota handling remain in their own
    layers and are unaffected by this policy.
    """
    if not COMMERCIAL_SCOPE_ENFORCED:
        return ""
    from urllib.parse import urlsplit
    import re
    try:
        host = (urlsplit(provider.base_url).hostname or "").rstrip(".").lower()
    except (AttributeError, ValueError):
        return ""  # Endpoint validation belongs to the transport.
    key = getattr(provider, "api_key", "")
    # Check actual chat target as well as configured base. Absolute same-origin
    # paths are supported by the compatibility adapter.
    path = getattr(provider, "chat_completions_path", "") or "/chat/completions"
    chat_url = path if path.startswith(("http://", "https://")) else provider.base_url.rstrip("/") + "/" + path.lstrip("/")
    plan = (interactive_plan_endpoint(provider.base_url)
            or interactive_plan_endpoint(request_url or chat_url))
    if plan and purpose != "interactive_agent":
        return f"{plan} plan endpoint requires an interactive agent workload; automated or unclassified execution is not authorized"
    if plan == "MiMo" and (not isinstance(key, str) or not key.startswith(("tp-", "ttp-"))):
        return "MiMo plan endpoint requires its dedicated plan credential"
    if host == "api.xiaomimimo.com" and isinstance(key, str) and key.startswith(("tp-", "ttp-")):
        return "MiMo plan credential must not be used on the usage-billed endpoint"
    if plan == "Alibaba":
        if not isinstance(key, str) or not key.startswith("sk-sp-"):
            return "Alibaba plan endpoint requires its dedicated plan credential"
    elif (host in _ALIBABA_USAGE_HOSTS or re.fullmatch(
            r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.(?:cn-beijing|cn-hongkong|ap-southeast-1|ap-northeast-1|eu-central-1|us-east-1)\.maas\.aliyuncs\.com", host
            )) and isinstance(key, str) and key.startswith("sk-sp-"):
        return "Alibaba plan credential must not be used on the usage-billed endpoint"
    return ""
