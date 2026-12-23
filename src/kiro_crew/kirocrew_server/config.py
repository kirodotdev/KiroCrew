"""The Kiro Crew Server's own config: ``<server home>/server.json``.

The server hosts no Kiro and never reads a Kiro Crew ``config.json``. Its file is
JSON, validated whole at start: :func:`load_config` raises
:class:`ConfigError` naming the field, so a server never starts on a setting it
would misread. Secrets are never inline. A value that is a credential (an OIDC
client secret) is a reference,
``env:NAME`` or ``file:/absolute/path``, resolved by :func:`resolve_secret` when it
is used, so the file can be committed, templated or mounted from a ConfigMap.

The running server's settings are this file merged with what admins saved in
the portal (:mod:`~kiro_crew.kirocrew_server.settings`), read by the same
:func:`parse_config`. A secret typed into the portal is sealed in the database
and named ``vault:<name>``; :func:`parse_config` given a :class:`Vault` turns
such a value into a :class:`VaultRef`, a string that carries the vault it opens
from, so :func:`resolve_secret` opens it wherever the reference travels.
"""

from __future__ import annotations

import contextvars
import copy
import ipaddress
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol, Union
from urllib.parse import urlsplit

from kiro_crew.relay_client.protocol import is_loopback_host

logger = logging.getLogger(__name__)

CONFIG_VERSION = 1
CONFIG_FILE = "server.json"
DEFAULT_HOME = Path("~/.kiro/kirocrew-server")
HOME_ENV = "KIROCREW_SERVER_HOME"

DEFAULT_PORT = 8443
#: ``auth.session_hours`` 0: a sign-in lasts until its person signs out.
SESSION_NEVER_EXPIRES = 0
DEFAULT_SESSION_HOURS = SESSION_NEVER_EXPIRES
MAX_SESSION_HOURS = 24 * 7
#: What a sign-in that never expires is given: the longest a browser keeps a cookie.
NEVER_EXPIRES_SECONDS = 400 * 24 * 3600
MAX_PROVIDERS = 10
DEFAULT_PRODUCT_NAME = "Kiro Crew"

_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_SECRET_REF_RE = re.compile(
    r"(env:[A-Za-z_][A-Za-z0-9_]{0,127}|file:/.{1,1023}|vault:[A-Za-z0-9_.:-]{1,200})"
)
VAULT_PREFIX = "vault:"
#: Joins a provider id and a group name into the key a pool's group member
#: names: two identity providers can each send a group with
#: the same name. :data:`_ID_RE` keeps it out of a provider id, so the first splits.
GROUP_KEY_SEP = ":"


#: The provider ids the server's own sign-ins use. A member id is derived from
#: ``(provider, issuer, subject)``, so a configured provider holding one of these
#: could mint the member id of a local account or a developer sign-in.
LOCAL_PROVIDER_ID = "local"
DEV_PROVIDER_ID = "dev"
RESERVED_PROVIDER_IDS = (LOCAL_PROVIDER_ID, DEV_PROVIDER_ID)


def provider_id_of(data: Mapping[str, Any], name: str) -> str:
    """The ``id`` of the provider ``data`` describes, refused when malformed or reserved."""
    provider_id = _text(data, "id", name)
    if not _ID_RE.fullmatch(provider_id):
        raise ConfigError(f"{name}.id must be lower-case letters, digits, - or _")
    if provider_id in RESERVED_PROVIDER_IDS:
        raise ConfigError(f"{name}.id {provider_id!r} is reserved for the server's own sign-ins")
    return provider_id


def group_key(provider: str, group: str) -> str:
    """The key of ``group`` as ``provider`` sends it."""
    return f"{provider}{GROUP_KEY_SEP}{group}"


class ConfigError(ValueError):
    """A setting the server must not run with; the message names the field."""


class Vault(Protocol):
    """The server's sealed secrets, by name (:class:`~.settings.StoreVault`)."""

    def has(self, name: str) -> bool: ...

    def open(self, name: str) -> str:
        """The plain secret; raises :class:`ConfigError` when it is missing or does not open."""
        ...


class VaultRef(str):
    """A ``vault:<name>`` reference that knows the vault it opens from.

    It is the reference text everywhere a string is read (equality, JSON, the
    reference grammar), so the parts that hand references to
    :func:`resolve_secret` carry it without knowing about vaults.
    """

    _vault: Optional[Vault]

    def __new__(cls, text: str, vault: Optional[Vault] = None) -> "VaultRef":
        ref = super().__new__(cls, text)
        ref._vault = vault
        return ref

    def __str__(self) -> str:
        return self

    def __copy__(self) -> "VaultRef":
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> "VaultRef":
        return self

    @property
    def name(self) -> str:
        return self[len(VAULT_PREFIX) :]


def resolve_secret(reference: str) -> str:
    """The secret an ``env:NAME``, ``file:/path`` or ``vault:<name>`` reference names.

    Raises :class:`ConfigError` naming the reference (never the value) when it
    resolves to nothing. A ``vault:`` reference opens only as the
    :class:`VaultRef` the running server's config holds.
    """
    if reference.startswith(VAULT_PREFIX):
        vault = getattr(reference, "_vault", None)
        if vault is None:
            raise ConfigError(
                f"the secret {reference!r} is sealed in the server's database; only the"
                " running server opens it"
            )
        value = vault.open(reference[len(VAULT_PREFIX) :])
    elif reference.startswith("env:"):
        value = os.environ.get(reference[4:], "")
    elif reference.startswith("file:"):
        try:
            value = Path(reference[5:]).read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"the secret file {reference[5:]!r} is unreadable") from exc
    else:
        raise ConfigError("a secret must be an env: or file: reference")
    value = value.strip()
    if not value:
        raise ConfigError(f"the secret {reference!r} is empty")
    return value


@dataclass(frozen=True)
class OidcProvider:
    id: str
    name: str
    issuer: str
    client_id: str
    client_secret: str = field(default="", repr=False)
    scopes: tuple[str, ...] = ("openid", "email", "profile")
    allowed_domains: tuple[str, ...] = ()
    allowed_groups: tuple[str, ...] = ()
    admin_groups: tuple[str, ...] = ()
    groups_claim: str = "groups"
    type: str = "oidc"


DEFAULT_SAML_CLOCK_SKEW_SECONDS = 120
MAX_SAML_CLOCK_SKEW_SECONDS = 600


@dataclass(frozen=True)
class SamlProvider:
    """A SAML 2.0 identity provider (read by :mod:`~kiro_crew.kirocrew_server.config_saml`).

    With ``metadata_url`` the IdP's entity id, single sign-on URL and signing
    certificates come from that document at run time; otherwise the reader filled
    them from ``metadata_file`` or the inline fields. ``sp_entity_id`` empty means
    ``<public_url>/auth/saml/<id>/metadata``.
    """

    id: str
    name: str
    metadata_url: str = ""
    idp_entity_id: str = ""
    sso_url: str = ""
    #: PEM certificates the IdP signs with; more than one during a key rollover.
    idp_certificates: tuple[str, ...] = field(default=(), repr=False)
    sp_entity_id: str = ""
    email_attribute: str = ""
    name_attribute: str = ""
    groups_attribute: str = ""
    allowed_domains: tuple[str, ...] = ()
    allowed_groups: tuple[str, ...] = ()
    admin_groups: tuple[str, ...] = ()
    want_assertions_signed: bool = True
    clock_skew_seconds: int = DEFAULT_SAML_CLOCK_SKEW_SECONDS
    type: str = "saml"


#: One configured identity provider, of either protocol.
Provider = Union[OidcProvider, SamlProvider]
PROVIDER_TYPES = ("oidc", "saml")


@dataclass(frozen=True)
class AuthConfig:
    providers: tuple[Provider, ...] = ()
    admins: tuple[str, ...] = ()
    #: How long a web sign-in lasts; :data:`SESSION_NEVER_EXPIRES` until sign-out.
    session_hours: int = DEFAULT_SESSION_HOURS
    #: A sign-in form that admits any name, for a server on loopback only.
    dev_login: bool = False
    #: Username and password sign-in for the accounts admins create on this server.
    local_login: bool = True

    @property
    def session_seconds(self) -> int:
        """How long a web sign-in and its cookie last."""
        return self.session_hours * 3600 or NEVER_EXPIRES_SECONDS


@dataclass(frozen=True)
class ConnectSettings:
    """``connect`` (:mod:`.config_connect`): where a client sign-in may return to."""

    #: Exact ``https://`` addresses, beyond loopback and the pasted code, a code may go to.
    redirect_uris: tuple[str, ...] = ()


@dataclass(frozen=True)
class ServerConfig:
    home: Path
    public_url: str
    listen_host: str = "127.0.0.1"
    listen_port: int = DEFAULT_PORT
    tls_cert: str = ""
    tls_key: str = ""
    trusted_proxies: tuple[str, ...] = ()
    auth: AuthConfig = AuthConfig()
    connect: ConnectSettings = ConnectSettings()
    #: The decoded document this config was read from, for merging saved settings.
    source: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def public_host(self) -> str:
        return urlsplit(self.public_url).hostname or ""

    @property
    def is_loopback(self) -> bool:
        return is_loopback_host(self.public_host)

    def provider(self, provider_id: str) -> Optional[Provider]:
        return next((p for p in self.auth.providers if p.id == provider_id), None)


# -- readers ---------------------------------------------------------------------------


def _obj(raw: object, name: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{name} must be an object")
    return raw


def _known(data: Mapping[str, Any], name: str, keys: tuple[str, ...]) -> None:
    unknown = sorted(set(data) - set(keys))
    if unknown:
        raise ConfigError(f"{name} has unknown keys: {', '.join(unknown)}")


def _text(
    data: Mapping[str, Any], key: str, name: str, default: str = "", limit: int = 2048
) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ConfigError(f"{name}.{key} must be a string")
    value = value.strip()
    if len(value) > limit or any(ord(c) < 32 for c in value):
        raise ConfigError(f"{name}.{key} must be at most {limit} printable characters")
    return value


def _int(data: Mapping[str, Any], key: str, name: str, default: int, low: int, high: int) -> int:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{name}.{key} must be a whole number from {low} to {high}")
    return value


def _bool(data: Mapping[str, Any], key: str, name: str, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{name}.{key} must be true or false")
    return value


def _strings(
    data: Mapping[str, Any], key: str, name: str, *, lower: bool = False
) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigError(f"{name}.{key} must be a list of non-empty strings")
    out = tuple(v.strip().lower() if lower else v.strip() for v in value)
    if len(out) > 256:
        raise ConfigError(f"{name}.{key} holds at most 256 entries")
    return out


def _secret_ref(data: Mapping[str, Any], key: str, name: str, *, required: bool) -> str:
    value = _text(data, key, name)
    if not value:
        if required:
            raise ConfigError(f"{name}.{key} is required")
        return ""
    if not _SECRET_REF_RE.fullmatch(value):
        raise ConfigError(
            f"{name}.{key} must be an env:NAME, file:/path or vault:name reference,"
            " never the secret"
        )
    return _vault_ref(value, f"{name}.{key}")


#: The vault the :func:`parse_config` call in progress opens ``vault:`` names from.
_PARSE_VAULT: contextvars.ContextVar[Optional[Vault]] = contextvars.ContextVar(
    "kirocrew_server_parse_vault", default=None
)


def _vault_ref(value: str, name: str) -> str:
    """``value``, as a :class:`VaultRef` bound to the parse's vault when it is one."""
    if not value.startswith(VAULT_PREFIX):
        return value
    vault = _PARSE_VAULT.get()
    if vault is None:
        return value
    if not vault.has(value[len(VAULT_PREFIX) :]):
        raise ConfigError(f"{name} names a stored secret that does not exist")
    return VaultRef(value, vault)


def _https_url(value: str, name: str, *, allow_loopback_http: bool) -> str:
    try:
        parts = urlsplit(value)
        parts.port  # raises ValueError for a port that is not a number
    except ValueError as exc:
        raise ConfigError(f"{name} does not parse") from exc
    host = parts.hostname or ""
    if (
        not host
        or parts.username is not None
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise ConfigError(f"{name} must be an origin: a scheme, a host and an optional port")
    if parts.scheme == "https" or (
        parts.scheme == "http" and allow_loopback_http and is_loopback_host(host)
    ):
        return f"{parts.scheme}://{parts.netloc.lower()}"
    raise ConfigError(f"{name} must be https:// (http:// only on loopback)")


def _issuer(value: str, name: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise ConfigError(f"{name} does not parse") from exc
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        raise ConfigError(f"{name} must be an https:// issuer URL")
    return value.rstrip("/")


def _provider(raw: object, index: int) -> Provider:
    name = f"auth.providers[{index}]"
    data = _obj(raw, name)
    kind = _text(data, "type", name, default="oidc")
    if kind not in PROVIDER_TYPES:
        raise ConfigError(f"{name}.type must be one of {', '.join(PROVIDER_TYPES)}")
    if kind == "saml":
        from kiro_crew.kirocrew_server.config_saml import saml_provider

        return saml_provider(data, name)
    _known(
        data,
        name,
        (
            "type",
            "id",
            "name",
            "issuer",
            "client_id",
            "client_secret",
            "scopes",
            "allowed_domains",
            "allowed_groups",
            "admin_groups",
            "groups_claim",
        ),
    )
    provider_id = provider_id_of(data, name)
    scopes = _strings(data, "scopes", name) or ("openid", "email", "profile")
    if "openid" not in scopes:
        raise ConfigError(f"{name}.scopes must include openid")
    client_id = _text(data, "client_id", name, limit=512)
    if not client_id:
        raise ConfigError(f"{name}.client_id is required")
    return OidcProvider(
        id=provider_id,
        name=_text(data, "name", name, default=provider_id, limit=64) or provider_id,
        issuer=_issuer(_text(data, "issuer", name), f"{name}.issuer"),
        client_id=client_id,
        client_secret=_secret_ref(data, "client_secret", name, required=False),
        scopes=scopes,
        allowed_domains=_strings(data, "allowed_domains", name, lower=True),
        allowed_groups=_strings(data, "allowed_groups", name),
        admin_groups=_strings(data, "admin_groups", name),
        groups_claim=_text(data, "groups_claim", name, default="groups", limit=128) or "groups",
    )


def _auth(raw: object, *, loopback: bool) -> AuthConfig:
    data = _obj(raw, "auth")
    _known(data, "auth", ("providers", "admins", "session_hours", "dev_login", "local_login"))
    providers_raw = data.get("providers", [])
    if not isinstance(providers_raw, list) or len(providers_raw) > MAX_PROVIDERS:
        raise ConfigError(f"auth.providers must be a list of at most {MAX_PROVIDERS}")
    providers = tuple(_provider(p, i) for i, p in enumerate(providers_raw))
    if len({p.id for p in providers}) != len(providers):
        raise ConfigError("auth.providers ids must be unique")
    dev_login = _bool(data, "dev_login", "auth", False)
    if dev_login and not loopback:
        raise ConfigError("auth.dev_login is only allowed when public_url is a loopback address")
    local_login = _bool(data, "local_login", "auth", True)
    if not providers and not dev_login and not local_login:
        raise ConfigError(
            "auth.providers must name at least one identity provider when local_login is off"
        )
    return AuthConfig(
        providers=providers,
        admins=_strings(data, "admins", "auth", lower=True),
        session_hours=_int(
            data, "session_hours", "auth", DEFAULT_SESSION_HOURS, 0, MAX_SESSION_HOURS
        ),
        dev_login=dev_login,
        local_login=local_login,
    )


def _trusted_proxies(data: Mapping[str, Any]) -> tuple[str, ...]:
    entries = _strings(data, "trusted_proxies", "config")
    for entry in entries:
        try:
            ipaddress.ip_network(entry, strict=False)
        except ValueError as exc:
            raise ConfigError("trusted_proxies entries must be IP addresses or networks") from exc
    return entries


_TOP_KEYS = (
    "version",
    "public_url",
    "listen",
    "tls",
    "trusted_proxies",
    "auth",
    "connect",
)


def parse_config(raw: object, home: Path, *, vault: Optional[Vault] = None) -> ServerConfig:
    """Validate a decoded ``server.json``. Raises :class:`ConfigError`.

    With ``vault``, every ``vault:<name>`` reference must name a stored secret
    and becomes a :class:`VaultRef` that opens from it.
    """
    token = _PARSE_VAULT.set(vault)
    try:
        return _parse(raw, home)
    finally:
        _PARSE_VAULT.reset(token)


def _parse(raw: object, home: Path) -> ServerConfig:
    data = _obj(raw, "config")
    _known(data, "config", _TOP_KEYS)
    if data.get("version", CONFIG_VERSION) != CONFIG_VERSION:
        raise ConfigError(f"version must be {CONFIG_VERSION}")
    public_url = _https_url(
        _text(data, "public_url", "config"), "public_url", allow_loopback_http=True
    )
    listen = _obj(data.get("listen"), "listen")
    _known(listen, "listen", ("host", "port"))
    tls = _obj(data.get("tls"), "tls")
    _known(tls, "tls", ("cert", "key"))
    tls_cert, tls_key = _text(tls, "cert", "tls"), _text(tls, "key", "tls")
    if bool(tls_cert) != bool(tls_key):
        raise ConfigError("tls.cert and tls.key are set together")
    host = urlsplit(public_url).hostname or ""
    auth = _auth(data.get("auth"), loopback=is_loopback_host(host))
    from kiro_crew.kirocrew_server.config_connect import connect_settings

    connect = connect_settings(data.get("connect"))
    return ServerConfig(
        home=home,
        public_url=public_url,
        listen_host=_text(listen, "host", "listen", default="127.0.0.1", limit=255),
        listen_port=_int(listen, "port", "listen", DEFAULT_PORT, 1, 65535),
        tls_cert=tls_cert,
        tls_key=tls_key,
        trusted_proxies=_trusted_proxies(data),
        auth=auth,
        connect=connect,
        source=copy.deepcopy(data),
    )


def server_home(explicit: Optional[str] = None) -> Path:
    """The server's home: ``--home``, else ``$KIROCREW_SERVER_HOME``, else the default."""
    chosen = explicit or os.environ.get(HOME_ENV) or str(DEFAULT_HOME)
    return Path(chosen).expanduser().resolve()


def load_config(home: Path) -> ServerConfig:
    path = home / CONFIG_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"no config at {path}: run kirocrew server init first") from exc
    except OSError as exc:
        raise ConfigError(f"the config at {path} is unreadable") from exc
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ConfigError(f"the config at {path} is not valid JSON") from exc
    return parse_config(raw, home)
