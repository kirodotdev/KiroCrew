"""SAML 2.0 documents that are not a sign-in: the XML parser, IdP metadata, SP metadata.

:func:`parse_xml` is the one way a SAML document from outside becomes a tree: a
document carrying a DTD is refused before lxml sees it, and the parser resolves
no entity and reaches no network, so neither an entity expansion nor an external
fetch can come from a response or a metadata file.

:func:`parse_idp_metadata` reads the three things sign-in needs from an IdP's
metadata: its entity id, its HTTP-Redirect single sign-on URL and its signing
certificates (every ``KeyDescriptor`` whose ``use`` is ``signing`` or absent, so a
key rollover that publishes two certificates keeps working). A metadata document's
own signature is not checked: the document comes from a file the operator placed
or an ``https://`` URL the operator configured, and that channel is the trust.

:func:`sp_metadata` is this server's description of itself for the IdP's admin:
entity id, the assertion consumer service URL (HTTP-POST) and that requests are
unsigned while assertions must be signed.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from lxml import etree

from kiro_crew.relay_client.protocol import is_loopback_host

NS_MD = "urn:oasis:names:tc:SAML:2.0:metadata"
NS_DS = "http://www.w3.org/2000/09/xmldsig#"
NS_SAML = "urn:oasis:names:tc:SAML:2.0:assertion"
NS_SAMLP = "urn:oasis:names:tc:SAML:2.0:protocol"
NS_XENC = "http://www.w3.org/2001/04/xmlenc#"
BINDING_REDIRECT = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"
BINDING_POST = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"
NAMEID_PERSISTENT = "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent"
NAMEID_EMAIL = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
NAMEID_TRANSIENT = "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"
MAX_METADATA_BYTES = 1024 * 1024
MAX_CERTIFICATES = 8


class SamlError(Exception):
    """A SAML step that failed; ``code`` is a short reason safe to show and audit."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


def q(ns: str, local: str) -> str:
    """The Clark-notation tag ``{ns}local`` lxml names elements by."""
    return f"{{{ns}}}{local}"


def parse_xml(data: bytes, *, code: str = "xml_malformed") -> Any:
    """A tree for ``data``, refusing a DTD, entities and anything over the size cap."""
    if len(data) > MAX_METADATA_BYTES:
        raise SamlError(code, "the document is too large")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise SamlError(code, "a SAML document may not carry a DTD")
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )
    try:
        root = etree.fromstring(data, parser=parser)
    except etree.XMLSyntaxError:
        raise SamlError(code, "the document is not well-formed XML") from None
    if root is None or root.getroottree().docinfo.internalDTD is not None:
        raise SamlError(code, "a SAML document may not carry a DTD")
    return root


def sso_url_allowed(url: str) -> bool:
    """An IdP URL the browser may be sent to: https, or http on loopback for a trial."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = parts.hostname or ""
    if not host or parts.username is not None or parts.fragment:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and is_loopback_host(host))


def certificate_pem(text: str) -> str:
    """A PEM certificate from PEM text or bare base64 DER; :class:`SamlError` if neither."""
    body = text.strip()
    try:
        if body.startswith("-----BEGIN"):
            cert = x509.load_pem_x509_certificate(body.encode("ascii"))
        else:
            der = base64.b64decode("".join(body.split()), validate=True)
            cert = x509.load_der_x509_certificate(der)
    except (ValueError, binascii.Error, UnicodeEncodeError):
        raise SamlError("idp_certificate_invalid", "the IdP certificate does not parse") from None
    return cert.public_bytes(Encoding.PEM).decode("ascii")


def certificates_in_pem(text: str) -> tuple[str, ...]:
    """Every certificate in a PEM bundle (one or more ``BEGIN CERTIFICATE`` blocks)."""
    marker = "-----END CERTIFICATE-----"
    blocks = [b + marker for b in text.split(marker) if "-----BEGIN CERTIFICATE-----" in b]
    if not blocks or len(blocks) > MAX_CERTIFICATES:
        raise SamlError("idp_certificate_invalid", "give one to eight PEM certificates")
    return tuple(certificate_pem(b[b.index("-----BEGIN") :]) for b in blocks)


@dataclass(frozen=True)
class IdpMetadata:
    """What sign-in needs to know about one identity provider."""

    entity_id: str
    sso_url: str
    certificates: tuple[str, ...] = field(repr=False)


def _idp_descriptors(root: Any) -> list[Any]:
    if root.tag == q(NS_MD, "EntityDescriptor"):
        entities = [root]
    elif root.tag == q(NS_MD, "EntitiesDescriptor"):
        entities = list(root.iter(q(NS_MD, "EntityDescriptor")))
    else:
        raise SamlError("metadata_invalid", "the document is not SAML metadata")
    return [e for e in entities if e.find(q(NS_MD, "IDPSSODescriptor")) is not None]


def parse_idp_metadata(data: bytes, *, entity_id: str = "") -> IdpMetadata:
    """The IdP ``data`` describes; ``entity_id`` picks one out of an aggregate."""
    root = parse_xml(data, code="metadata_invalid")
    entities = _idp_descriptors(root)
    if entity_id:
        entities = [e for e in entities if e.get("entityID") == entity_id]
    if len(entities) != 1:
        raise SamlError(
            "metadata_invalid",
            "the metadata must describe exactly one identity provider"
            + (f" with entity id {entity_id}" if entity_id else ""),
        )
    entity = entities[0]
    found_id = (entity.get("entityID") or "").strip()
    if not found_id:
        raise SamlError("metadata_invalid", "the identity provider has no entityID")
    descriptor = entity.find(q(NS_MD, "IDPSSODescriptor"))
    sso_url = ""
    for service in descriptor.findall(q(NS_MD, "SingleSignOnService")):
        if service.get("Binding") == BINDING_REDIRECT:
            sso_url = (service.get("Location") or "").strip()
            break
    if not sso_url_allowed(sso_url):
        raise SamlError(
            "metadata_invalid", "the metadata names no https:// HTTP-Redirect sign-on service"
        )
    certs: list[str] = []
    for key in descriptor.findall(q(NS_MD, "KeyDescriptor")):
        if key.get("use") not in (None, "signing"):
            continue
        for node in key.iter(q(NS_DS, "X509Certificate")):
            pem = certificate_pem(node.text or "")
            if pem not in certs:
                certs.append(pem)
    if not certs or len(certs) > MAX_CERTIFICATES:
        raise SamlError("metadata_invalid", "the metadata names no usable signing certificate")
    return IdpMetadata(entity_id=found_id, sso_url=sso_url, certificates=tuple(certs))


def sp_metadata(sp_entity_id: str, acs_url: str, *, want_assertions_signed: bool) -> bytes:
    """This server's SP metadata for one provider, for the IdP admin to import."""
    nsmap = {"md": NS_MD}
    root = etree.Element(q(NS_MD, "EntityDescriptor"), nsmap=nsmap, entityID=sp_entity_id)
    sp = etree.SubElement(
        root,
        q(NS_MD, "SPSSODescriptor"),
        AuthnRequestsSigned="false",
        WantAssertionsSigned="true" if want_assertions_signed else "false",
        protocolSupportEnumeration=NS_SAMLP,
    )
    for name_format in (NAMEID_PERSISTENT, NAMEID_EMAIL):
        etree.SubElement(sp, q(NS_MD, "NameIDFormat")).text = name_format
    etree.SubElement(
        sp,
        q(NS_MD, "AssertionConsumerService"),
        Binding=BINDING_POST,
        Location=acs_url,
        index="0",
        isDefault="true",
    )
    return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8"))
