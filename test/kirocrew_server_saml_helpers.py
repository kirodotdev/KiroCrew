"""A throwaway SAML 2.0 identity provider for the Kiro Crew Server tests.

:class:`SamlIdp` holds a fresh RSA key and a self-signed certificate valid around
the tests' fixed clock, writes its own metadata, reads the ``AuthnRequest`` a
sign-in redirect carries, and builds real responses signed with signxml's
``XMLSigner`` (exclusive canonicalization, RSA-SHA256), as an IdP would. Every
part of a response a check reads can be overridden, so each refusal is reached
with an otherwise valid document.
"""

from __future__ import annotations

import base64
import datetime as dt
import zlib
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from kirocrew_server_helpers import IDP_ISSUER, NOW, PUBLIC_URL, LoopbackFetcher
from lxml import etree

signxml = pytest.importorskip("signxml")

NS_SAML = "urn:oasis:names:tc:SAML:2.0:assertion"
NS_SAMLP = "urn:oasis:names:tc:SAML:2.0:protocol"
NS_MD = "urn:oasis:names:tc:SAML:2.0:metadata"
NS_DS = "http://www.w3.org/2000/09/xmldsig#"
PERSISTENT = "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent"
EMAIL_FORMAT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
IDP_ENTITY = "https://idp.saml.test/entity"
SSO_URL = "https://idp.saml.test/sso?app=crews"
METADATA_URL = IDP_ISSUER + "/saml/metadata"
PROVIDER_ID = "okta"
ACS_URL = f"{PUBLIC_URL}/auth/saml/{PROVIDER_ID}/acs"
SP_ENTITY = f"{PUBLIC_URL}/auth/saml/{PROVIDER_ID}/metadata"


def q(ns: str, local: str) -> str:
    return f"{{{ns}}}{local}"


def instant(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SigningKey:
    """An RSA key and a self-signed certificate valid for a year around ``NOW``."""

    def __init__(self, common_name: str = "idp.saml.test") -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
        start = dt.datetime.fromtimestamp(NOW - 86400, tz=dt.timezone.utc)
        self.cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start)
            .not_valid_after(start + dt.timedelta(days=365))
            .sign(self.key, hashes.SHA256())
        )

    @property
    def cert_pem(self) -> str:
        return self.cert.public_bytes(serialization.Encoding.PEM).decode("ascii")

    @property
    def cert_b64(self) -> str:
        return base64.b64encode(self.cert.public_bytes(serialization.Encoding.DER)).decode()

    def key_pem(self) -> bytes:
        return self.key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )

    def sign(self, element: Any) -> Any:
        signer = signxml.XMLSigner(
            method=signxml.methods.enveloped,
            signature_algorithm="rsa-sha256",
            digest_algorithm="sha256",
            c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#",
        )
        return signer.sign(element, key=self.key_pem(), cert=self.cert_pem)


def parse_authn_request(location: str) -> dict[str, str]:
    """The fields of the ``AuthnRequest`` a redirect to the IdP carries."""
    params = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
    xml = zlib.decompress(base64.b64decode(params["SAMLRequest"]), -15)
    request = etree.fromstring(xml)
    return {
        "id": request.get("ID"),
        "acs": request.get("AssertionConsumerServiceURL"),
        "destination": request.get("Destination"),
        "issuer": request.findtext(q(NS_SAML, "Issuer")),
        "relay_state": params["RelayState"],
        "app": params.get("app", ""),
    }


class SamlIdp:
    """An identity provider that signs what a test asks it to."""

    def __init__(self, clock: Any) -> None:
        self.clock = clock
        self.signing = SigningKey()
        self.counter = 0
        self.metadata_hits = 0

    def metadata(self, *, extra_cert: str = "") -> bytes:
        root = etree.Element(q(NS_MD, "EntityDescriptor"), nsmap={"md": NS_MD, "ds": NS_DS})
        root.set("entityID", IDP_ENTITY)
        idp = etree.SubElement(root, q(NS_MD, "IDPSSODescriptor"))
        idp.set("protocolSupportEnumeration", NS_SAMLP)
        for cert in (self.signing.cert_b64, extra_cert):
            if not cert:
                continue
            key = etree.SubElement(idp, q(NS_MD, "KeyDescriptor"), use="signing")
            data = etree.SubElement(
                etree.SubElement(key, q(NS_DS, "KeyInfo")), q(NS_DS, "X509Data")
            )
            etree.SubElement(data, q(NS_DS, "X509Certificate")).text = cert
        for binding in ("HTTP-POST", "HTTP-Redirect"):
            etree.SubElement(
                idp,
                q(NS_MD, "SingleSignOnService"),
                Binding=f"urn:oasis:names:tc:SAML:2.0:bindings:{binding}",
                Location=SSO_URL,
            )
        return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8"))

    def _id(self, prefix: str) -> str:
        self.counter += 1
        return f"_{prefix}{self.counter:04d}"

    def assertion(
        self,
        request_id: str,
        *,
        assertion_id: str = "",
        issuer: str = IDP_ENTITY,
        name_id: str = "person-1",
        name_id_format: str = PERSISTENT,
        audience: str = SP_ENTITY,
        recipient: str = ACS_URL,
        lifetime: float = 300,
        attributes: Optional[dict[str, list[str]]] = None,
        signed: bool = True,
        key: Optional[SigningKey] = None,
    ) -> Any:
        now = self.clock()
        assertion = etree.Element(
            q(NS_SAML, "Assertion"),
            nsmap={"saml": NS_SAML},
            ID=assertion_id or self._id("a"),
            Version="2.0",
            IssueInstant=instant(now),
        )
        etree.SubElement(assertion, q(NS_SAML, "Issuer")).text = issuer
        if signed:
            etree.SubElement(
                assertion, q(NS_DS, "Signature"), Id="placeholder", nsmap={"ds": NS_DS}
            )
        subject = etree.SubElement(assertion, q(NS_SAML, "Subject"))
        etree.SubElement(subject, q(NS_SAML, "NameID"), Format=name_id_format).text = name_id
        confirmation = etree.SubElement(
            subject,
            q(NS_SAML, "SubjectConfirmation"),
            Method="urn:oasis:names:tc:SAML:2.0:cm:bearer",
        )
        etree.SubElement(
            confirmation,
            q(NS_SAML, "SubjectConfirmationData"),
            InResponseTo=request_id,
            Recipient=recipient,
            NotOnOrAfter=instant(now + lifetime),
        )
        conditions = etree.SubElement(
            assertion,
            q(NS_SAML, "Conditions"),
            NotBefore=instant(now - 30),
            NotOnOrAfter=instant(now + lifetime),
        )
        restriction = etree.SubElement(conditions, q(NS_SAML, "AudienceRestriction"))
        etree.SubElement(restriction, q(NS_SAML, "Audience")).text = audience
        statement = etree.SubElement(assertion, q(NS_SAML, "AttributeStatement"))
        attrs = (
            {"email": ["ada@corp.example"], "displayName": ["Ada Lovelace"], "groups": ["eng"]}
            if attributes is None
            else attributes
        )
        for name, values in attrs.items():
            attribute = etree.SubElement(statement, q(NS_SAML, "Attribute"), Name=name)
            for value in values:
                etree.SubElement(attribute, q(NS_SAML, "AttributeValue")).text = value
        return (key or self.signing).sign(assertion) if signed else assertion

    def response(
        self,
        request_id: str,
        *,
        assertion: Any = None,
        sign_response: bool = False,
        destination: str = ACS_URL,
        status: str = SUCCESS,
        key: Optional[SigningKey] = None,
        **assertion_over: Any,
    ) -> Any:
        response = etree.Element(
            q(NS_SAMLP, "Response"),
            nsmap={"samlp": NS_SAMLP, "saml": NS_SAML},
            ID=self._id("r"),
            Version="2.0",
            IssueInstant=instant(self.clock()),
            Destination=destination,
            InResponseTo=request_id,
        )
        etree.SubElement(response, q(NS_SAML, "Issuer")).text = IDP_ENTITY
        if sign_response:
            etree.SubElement(response, q(NS_DS, "Signature"), Id="placeholder", nsmap={"ds": NS_DS})
        status_el = etree.SubElement(response, q(NS_SAMLP, "Status"))
        etree.SubElement(status_el, q(NS_SAMLP, "StatusCode"), Value=status)
        if status == SUCCESS:
            response.append(
                assertion if assertion is not None else self.assertion(request_id, **assertion_over)
            )
        return (key or self.signing).sign(response) if sign_response else response


def encode(element: Any) -> str:
    raw = element if isinstance(element, bytes) else etree.tostring(element)
    return base64.b64encode(raw).decode("ascii")


def saml_provider_raw(idp: SamlIdp, **over: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "type": "saml",
        "id": PROVIDER_ID,
        "name": "Okta",
        "idp_entity_id": IDP_ENTITY,
        "sso_url": SSO_URL,
        "idp_certificate": idp.signing.cert_pem,
    }
    raw.update(over)
    return {k: v for k, v in raw.items() if v is not None}


@asynccontextmanager
async def metadata_host(idp: SamlIdp) -> AsyncIterator[LoopbackFetcher]:
    """``https://idp.test/saml/metadata`` served on loopback, and the fetcher that reaches it."""

    async def serve(_request: web.Request) -> web.Response:
        idp.metadata_hits += 1
        return web.Response(body=idp.metadata(), content_type="application/samlmetadata+xml")

    app = web.Application()
    app.router.add_get("/saml/metadata", serve)
    client = TestClient(TestServer(app))
    await client.start_server()
    fetcher = LoopbackFetcher(client)
    try:
        yield fetcher
    finally:
        await fetcher.close()
        await client.close()
