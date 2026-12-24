"""The ``server.json`` reader for a SAML 2.0 provider (``"type": "saml"``).

A SAML provider names its identity provider one of three ways, exactly one:

* ``metadata_url``: an ``https://`` URL the server reads the IdP's metadata from
  at sign-in time (cached, so a rolled certificate is picked up without a restart);
* ``metadata_file``: an absolute path to the metadata document, read here;
* inline ``idp_entity_id`` + ``sso_url`` + ``idp_certificate`` (PEM text, or a
  ``file:/path`` to a PEM file), read here.

``idp_entity_id`` may also accompany a metadata source, to pick one IdP out of an
aggregate and to pin the one expected. A file or certificate that does not parse
fails the config, so the server never starts on an IdP it cannot verify.

The SAML extra (``signxml``) is checked here too: a server configured with a SAML
provider and without the extra refuses to start, naming the install command,
instead of failing at the first sign-in.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from kiro_crew.kirocrew_server.config import (
    DEFAULT_SAML_CLOCK_SKEW_SECONDS,
    MAX_SAML_CLOCK_SKEW_SECONDS,
    ConfigError,
    SamlProvider,
    _bool,
    _int,
    _known,
    _strings,
    _text,
    provider_id_of,
)

SAML_EXTRA = "kirocrew-server-saml"
_KEYS = (
    "type",
    "id",
    "name",
    "metadata_url",
    "metadata_file",
    "idp_entity_id",
    "sso_url",
    "idp_certificate",
    "sp_entity_id",
    "email_attribute",
    "name_attribute",
    "groups_attribute",
    "allowed_domains",
    "allowed_groups",
    "admin_groups",
    "want_assertions_signed",
    "clock_skew_seconds",
)
MAX_METADATA_FILE_BYTES = 1024 * 1024


def signxml_available() -> bool:
    return importlib.util.find_spec("signxml") is not None


def missing_extra_message(name: str) -> str:
    from kiro_crew.extras import install_hint

    return (
        f"{name} is a SAML provider, which needs the {SAML_EXTRA} extra: "
        f"{install_hint(SAML_EXTRA)}"
    )


def _read_file(path_text: str, field_name: str) -> bytes:
    path = Path(path_text)
    if not path.is_absolute():
        raise ConfigError(f"{field_name} must be an absolute path")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"{field_name} {path_text!r} is unreadable") from exc
    if len(data) > MAX_METADATA_FILE_BYTES:
        raise ConfigError(f"{field_name} {path_text!r} is larger than 1 MiB")
    return data


def _certificates(value: str, field_name: str) -> tuple[str, ...]:
    from kiro_crew.kirocrew_server.saml_metadata import SamlError, certificates_in_pem

    if value.startswith("file:"):
        try:
            value = _read_file(value[5:], field_name).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfigError(f"{field_name} is not a PEM file") from exc
    try:
        return certificates_in_pem(value)
    except SamlError as exc:
        raise ConfigError(f"{field_name}: {exc}") from None


def _metadata_url(value: str, field_name: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise ConfigError(f"{field_name} does not parse") from exc
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise ConfigError(f"{field_name} must be an https:// URL")
    return value


def saml_provider(data: Mapping[str, Any], name: str) -> SamlProvider:
    """Validate one ``auth.providers`` entry whose ``type`` is ``saml``."""
    _known(data, name, _KEYS)
    provider_id = provider_id_of(data, name)
    if not signxml_available():
        raise ConfigError(missing_extra_message(name))
    # After the check: this module needs lxml, which comes with signxml.
    from kiro_crew.kirocrew_server.saml_metadata import (
        SamlError,
        parse_idp_metadata,
        sso_url_allowed,
    )

    metadata_url = _text(data, "metadata_url", name)
    metadata_file = _text(data, "metadata_file", name, limit=1024)
    entity_id = _text(data, "idp_entity_id", name, limit=1024)
    sso_url = _text(data, "sso_url", name)
    certificate = data.get("idp_certificate", "")
    if not isinstance(certificate, str) or len(certificate) > 64 * 1024:
        raise ConfigError(f"{name}.idp_certificate must be PEM text or a file:/path")
    certificate = certificate.strip()
    inline = bool(sso_url or certificate)
    if sum((bool(metadata_url), bool(metadata_file), inline)) != 1:
        raise ConfigError(
            f"{name} names its identity provider by exactly one of metadata_url, "
            "metadata_file, or idp_entity_id + sso_url + idp_certificate"
        )
    certificates: tuple[str, ...] = ()
    if metadata_url:
        metadata_url = _metadata_url(metadata_url, f"{name}.metadata_url")
    elif metadata_file:
        raw = _read_file(metadata_file, f"{name}.metadata_file")
        try:
            meta = parse_idp_metadata(raw, entity_id=entity_id)
        except SamlError as exc:
            raise ConfigError(f"{name}.metadata_file: {exc}") from None
        entity_id, sso_url, certificates = meta.entity_id, meta.sso_url, meta.certificates
    else:
        if not entity_id or not sso_url or not certificate:
            raise ConfigError(f"{name} needs idp_entity_id, sso_url and idp_certificate together")
        if not sso_url_allowed(sso_url):
            raise ConfigError(f"{name}.sso_url must be https:// (http:// only on loopback)")
        certificates = _certificates(certificate, f"{name}.idp_certificate")
    return SamlProvider(
        id=provider_id,
        name=_text(data, "name", name, default=provider_id, limit=64) or provider_id,
        metadata_url=metadata_url,
        idp_entity_id=entity_id,
        sso_url=sso_url,
        idp_certificates=certificates,
        sp_entity_id=_text(data, "sp_entity_id", name, limit=1024),
        email_attribute=_text(data, "email_attribute", name, limit=256),
        name_attribute=_text(data, "name_attribute", name, limit=256),
        groups_attribute=_text(data, "groups_attribute", name, limit=256),
        allowed_domains=_strings(data, "allowed_domains", name, lower=True),
        allowed_groups=_strings(data, "allowed_groups", name),
        admin_groups=_strings(data, "admin_groups", name),
        want_assertions_signed=_bool(data, "want_assertions_signed", name, True),
        clock_skew_seconds=_int(
            data,
            "clock_skew_seconds",
            name,
            DEFAULT_SAML_CLOCK_SKEW_SECONDS,
            0,
            MAX_SAML_CLOCK_SKEW_SECONDS,
        ),
    )
