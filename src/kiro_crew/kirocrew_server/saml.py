"""SAML 2.0 sign-in: the SP-initiated Web Browser SSO profile, verified strictly.

The request goes out on the HTTP-Redirect binding (:func:`authn_request_url`:
an unsigned ``AuthnRequest``, raw DEFLATE, base64, with a ``RelayState``); the
response comes back on the HTTP-POST binding and :func:`verify_response` decides
whether to believe it. signxml is imported only here and only when a response is
verified, so a server without the ``kirocrew-server-saml`` extra runs fine as long
as no SAML provider is configured (the config reader refuses one without it).

What a response must show before anything in it is read:

* No ``EncryptedAssertion`` (refused with its own reason: decryption is not
  implemented) and exactly one ``Assertion``.
* A signature by one of the IdP's configured certificates, checked by signxml
  against that certificate only (a certificate inside the document is never
  trusted), SHA-1 refused. If the ``Response`` is signed its signature is
  checked; the ``Assertion`` must carry its own signature unless the provider sets
  ``want_assertions_signed`` false and the ``Response`` is signed.
* Everything below is read ONLY from the element signxml returns as signed (the
  verified copy), never from the document that was posted, and that element must
  be the very ``Response`` or ``Assertion`` whose signature was checked. A second,
  unsigned assertion wrapped around or beside the signed one therefore never
  reaches the reader (signature wrapping).
* ``StatusCode`` Success. On a signed ``Response``: ``Destination`` equal to the
  assertion consumer service URL, ``InResponseTo`` equal to the pending request's
  id, and ``Issuer`` (when present) equal to the IdP's entity id.
* On the assertion: ``Issuer`` equal to the IdP's entity id; ``Conditions``
  ``NotBefore``/``NotOnOrAfter`` within ``clock_skew_seconds`` of now; every
  ``AudienceRestriction`` naming this server's SP entity id; a bearer
  ``SubjectConfirmation`` whose ``Recipient`` is the ACS URL, whose
  ``InResponseTo`` is the pending request's id and whose ``NotOnOrAfter`` has not
  passed; a ``NameID`` that is not transient (a member is keyed by it).
* The assertion ``ID`` not seen before (:class:`ReplayCache`), remembered until the
  assertion would be refused as expired anyway.

IdP-initiated sign-in (a response answering no request) is refused: nothing would
bind it to the browser that receives it.
"""

from __future__ import annotations

import base64
import binascii
import calendar
import importlib
import re
import secrets
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlencode, urlsplit, urlunsplit

from lxml import etree

from kiro_crew.kirocrew_server.config import SamlProvider
from kiro_crew.kirocrew_server.oidc import Identity, clean_groups, clean_label
from kiro_crew.kirocrew_server.saml_metadata import (
    BINDING_POST,
    NAMEID_EMAIL,
    NAMEID_TRANSIENT,
    NS_DS,
    NS_SAML,
    NS_SAMLP,
    NS_XENC,
    IdpMetadata,
    SamlError,
    parse_xml,
    q,
)

STATUS_SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
CONFIRMATION_BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
MAX_RESPONSE_CHARS = 512 * 1024
MAX_SUBJECT_CHARS = 255
MAX_REPLAY_ENTRIES = 10000
#: How long a remembered assertion id is kept at most, whatever its own expiry says.
MAX_REPLAY_SECONDS = 24 * 3600
#: Attribute names read when the provider names none, most common first.
DEFAULT_EMAIL_ATTRIBUTES = (
    "email",
    "mail",
    "emailAddress",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
    "urn:oid:0.9.2342.19200300.100.1.3",
)
DEFAULT_NAME_ATTRIBUTES = (
    "displayName",
    "name",
    "http://schemas.microsoft.com/identity/claims/displayname",
    "urn:oid:2.16.840.1.113730.3.1.241",
    "cn",
)
DEFAULT_GROUPS_ATTRIBUTES = (
    "groups",
    "http://schemas.microsoft.com/ws/2008/06/identity/claims/groups",
    "memberOf",
)
_DATETIME_RE = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})?", re.ASCII
)
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def new_request_id() -> str:
    """An ``xs:ID`` for an ``AuthnRequest``: it must not start with a digit."""
    return "_" + secrets.token_hex(20)


def _instant(now: float) -> str:
    return datetime.fromtimestamp(int(now), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_instant(value: Optional[str]) -> Optional[float]:
    """An ``xs:dateTime`` as epoch seconds; ``None`` when absent, :class:`SamlError` if bad."""
    if value is None:
        return None
    match = _DATETIME_RE.fullmatch(value.strip())
    if not match:
        raise SamlError("response_malformed", "a timestamp does not parse")
    year, month, day, hour, minute, second = (int(match.group(i)) for i in range(1, 7))
    fraction = float(match.group(7) or 0)
    offset = 0
    zone = match.group(8)
    if zone and zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        offset = sign * (int(zone[1:3]) * 3600 + int(zone[4:6]) * 60)
    try:
        moment = calendar.timegm((year, month, day, hour, minute, second, 0, 0, 0))
        datetime(year, month, day, hour, minute, second)
    except ValueError:
        raise SamlError("response_malformed", "a timestamp does not parse") from None
    return moment + fraction - offset


def authn_request_url(
    sso_url: str,
    *,
    sp_entity_id: str,
    acs_url: str,
    request_id: str,
    relay_state: str,
    now: float,
) -> str:
    """The IdP URL that starts a sign-in (HTTP-Redirect binding, unsigned request)."""
    request = etree.Element(
        q(NS_SAMLP, "AuthnRequest"),
        nsmap={"samlp": NS_SAMLP, "saml": NS_SAML},
        ID=request_id,
        Version="2.0",
        IssueInstant=_instant(now),
        Destination=sso_url,
        AssertionConsumerServiceURL=acs_url,
        ProtocolBinding=BINDING_POST,
    )
    etree.SubElement(request, q(NS_SAML, "Issuer")).text = sp_entity_id
    etree.SubElement(request, q(NS_SAMLP, "NameIDPolicy"), AllowCreate="true")
    xml = etree.tostring(request)
    deflater = zlib.compressobj(9, zlib.DEFLATED, -15)
    deflated = deflater.compress(xml) + deflater.flush()
    params = urlencode(
        {"SAMLRequest": base64.b64encode(deflated).decode("ascii"), "RelayState": relay_state}
    )
    parts = urlsplit(sso_url)
    query = (parts.query + "&" if parts.query else "") + params
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


# -- replays ---------------------------------------------------------------------------


class ReplayCache:
    """Assertion ids already accepted, each kept until it would be refused as expired.

    Bounded: when full the entry that expires soonest goes first, so a flood of
    valid sign-ins costs memory up to the bound and no more.
    """

    def __init__(self, clock: Callable[[], float], *, limit: int = MAX_REPLAY_ENTRIES) -> None:
        self._clock = clock
        self._limit = limit
        self._seen: OrderedDict[str, float] = OrderedDict()

    def __len__(self) -> int:
        return len(self._seen)

    def remember(self, assertion_id: str, until: float) -> bool:
        """``False`` when ``assertion_id`` was already accepted and has not expired."""
        now = self._clock()
        for key in [k for k, v in self._seen.items() if v <= now]:
            del self._seen[key]
        if assertion_id in self._seen:
            return False
        while len(self._seen) >= self._limit:
            oldest = min(self._seen, key=self._seen.__getitem__)
            del self._seen[oldest]
        self._seen[assertion_id] = min(until, now + MAX_REPLAY_SECONDS)
        return True


# -- verification ----------------------------------------------------------------------


@dataclass(frozen=True)
class VerifiedAssertion:
    """What a verified, checked assertion says; read from the signed subtree only."""

    assertion_id: str
    issuer: str
    name_id: str = field(repr=False)
    name_id_format: str
    attributes: Mapping[str, tuple[str, ...]]
    expires_at: float


@dataclass(frozen=True)
class Expected:
    """What the response must match: this server, this provider, this pending sign-in."""

    idp: IdpMetadata
    sp_entity_id: str
    acs_url: str
    request_id: str
    want_assertions_signed: bool
    skew: float


def _signxml() -> Any:
    try:
        return importlib.import_module("signxml")
    except ImportError:
        raise SamlError(
            "saml_unavailable", "SAML sign-in needs the kirocrew-server-saml extra"
        ) from None


def _verify_signed(element: Any, expected: Expected, now: float) -> Any:
    """The element ``element``'s own enveloped signature covers, as signxml returns it."""
    signxml = _signxml()
    config = signxml.SignatureConfiguration(
        location="./",
        expect_references=1,
        verification_time=datetime.fromtimestamp(now, tz=timezone.utc),
    )
    failure = "signature_invalid"
    for cert in expected.idp.certificates:
        try:
            result = signxml.XMLVerifier().verify(element, x509_cert=cert, expect_config=config)
        except signxml.exceptions.InvalidCertificate:
            failure = "idp_certificate_expired"
            continue
        except (signxml.exceptions.SignXMLException, etree.LxmlError, ValueError):
            continue
        signed = result.signed_xml
        if (
            signed is None
            or signed.tag != element.tag
            or not element.get("ID")
            or signed.get("ID") != element.get("ID")
        ):
            raise SamlError("signature_invalid", "the signature does not cover this element")
        return signed
    raise SamlError(failure)


def _one(parent: Any, tag: str, code: str) -> Any:
    found = parent.findall(tag)
    if len(found) != 1:
        raise SamlError(code)
    return found[0]


def _text_of(element: Optional[Any]) -> str:
    return (element.text or "").strip() if element is not None else ""


def _status_ok(response: Any) -> None:
    code = response.find(f"{q(NS_SAMLP, 'Status')}/{q(NS_SAMLP, 'StatusCode')}")
    value = code.get("Value", "") if code is not None else ""
    if value != STATUS_SUCCESS:
        raise SamlError("idp_status", f"the identity provider answered {value.rpartition(':')[2]}")


def _is_signed(element: Any) -> bool:
    return element.find(q(NS_DS, "Signature")) is not None


def _trusted_assertion(response: Any, expected: Expected, now: float) -> Any:
    """The one assertion to read, as a verified copy; see the module docstring."""
    if response.tag != q(NS_SAMLP, "Response"):
        raise SamlError("response_malformed", "the document is not a SAML Response")
    if any(
        True for _ in response.iter(q(NS_SAML, "EncryptedAssertion"), q(NS_XENC, "EncryptedData"))
    ):
        raise SamlError("encrypted_assertion_unsupported")
    _status_ok(response)
    if _is_signed(response):
        verified = _verify_signed(response, expected, now)
        _status_ok(verified)
        destination = verified.get("Destination")
        if destination != expected.acs_url:
            raise SamlError("destination_mismatch")
        in_response_to = verified.get("InResponseTo") or ""
        if not secrets.compare_digest(in_response_to.encode(), expected.request_id.encode()):
            raise SamlError("in_response_to_mismatch")
        issuer = verified.find(q(NS_SAML, "Issuer"))
        if issuer is not None and _text_of(issuer) != expected.idp.entity_id:
            raise SamlError("issuer_mismatch")
        assertion = _one(verified, q(NS_SAML, "Assertion"), "assertion_count")
        if _is_signed(assertion):
            return _verify_signed(assertion, expected, now)
        if expected.want_assertions_signed:
            raise SamlError("assertion_unsigned")
        return assertion
    assertion = _one(response, q(NS_SAML, "Assertion"), "assertion_count")
    if not _is_signed(assertion):
        raise SamlError("unsigned")
    return _verify_signed(assertion, expected, now)


def _check_conditions(assertion: Any, expected: Expected, now: float) -> None:
    conditions = _one(assertion, q(NS_SAML, "Conditions"), "conditions_missing")
    not_before = parse_instant(conditions.get("NotBefore"))
    not_on_or_after = parse_instant(conditions.get("NotOnOrAfter"))
    if not_before is not None and not_before > now + expected.skew:
        raise SamlError("assertion_not_yet_valid")
    if not_on_or_after is not None and not_on_or_after <= now - expected.skew:
        raise SamlError("assertion_expired")
    restrictions = conditions.findall(q(NS_SAML, "AudienceRestriction"))
    if not restrictions:
        raise SamlError("audience_mismatch")
    for restriction in restrictions:
        audiences = [_text_of(a) for a in restriction.findall(q(NS_SAML, "Audience"))]
        if expected.sp_entity_id not in audiences:
            raise SamlError("audience_mismatch")


def _confirmed_until(subject: Any, expected: Expected, now: float) -> float:
    """When the bearer confirmation that names this sign-in stops being valid."""
    reason = "subject_confirmation_invalid"
    for confirmation in subject.findall(q(NS_SAML, "SubjectConfirmation")):
        if confirmation.get("Method") != CONFIRMATION_BEARER:
            continue
        data = confirmation.find(q(NS_SAML, "SubjectConfirmationData"))
        if data is None:
            continue
        in_response_to = data.get("InResponseTo") or ""
        if not secrets.compare_digest(in_response_to.encode(), expected.request_id.encode()):
            reason = "in_response_to_mismatch"
            continue
        if data.get("Recipient") != expected.acs_url:
            reason = "recipient_mismatch"
            continue
        until = parse_instant(data.get("NotOnOrAfter"))
        not_before = parse_instant(data.get("NotBefore"))
        if until is None or until <= now - expected.skew:
            reason = "assertion_expired"
            continue
        if not_before is not None and not_before > now + expected.skew:
            reason = "assertion_not_yet_valid"
            continue
        return until + expected.skew
    raise SamlError(reason)


def _attributes(assertion: Any) -> dict[str, tuple[str, ...]]:
    out: dict[str, list[str]] = {}
    for statement in assertion.findall(q(NS_SAML, "AttributeStatement")):
        for attribute in statement.findall(q(NS_SAML, "Attribute")):
            name = attribute.get("Name") or ""
            values = out.setdefault(name, [])
            for value in attribute.findall(q(NS_SAML, "AttributeValue")):
                text = "".join(value.itertext()).strip()
                if text and len(values) < 512:
                    values.append(text)
    return {k: tuple(v) for k, v in out.items() if k}


def verify_response(
    encoded: str, expected: Expected, *, now: float, replays: ReplayCache
) -> VerifiedAssertion:
    """The assertion a posted ``SAMLResponse`` carries, after every check above."""
    if not encoded or len(encoded) > MAX_RESPONSE_CHARS:
        raise SamlError("response_malformed")
    try:
        xml = base64.b64decode("".join(encoded.split()), validate=True)
    except (binascii.Error, ValueError):
        raise SamlError("response_malformed") from None
    response = parse_xml(xml, code="response_malformed")
    assertion = _trusted_assertion(response, expected, now)
    if assertion.get("Version") != "2.0" or not assertion.get("ID"):
        raise SamlError("response_malformed")
    if _text_of(assertion.find(q(NS_SAML, "Issuer"))) != expected.idp.entity_id:
        raise SamlError("issuer_mismatch")
    _check_conditions(assertion, expected, now)
    subject = _one(assertion, q(NS_SAML, "Subject"), "subject_missing")
    name_id = subject.find(q(NS_SAML, "NameID"))
    name_id_text = _text_of(name_id)
    if not name_id_text or len(name_id_text) > MAX_SUBJECT_CHARS:
        raise SamlError("subject_missing")
    name_format = name_id.get("Format") or ""
    if name_format == NAMEID_TRANSIENT:
        raise SamlError("nameid_transient")
    until = _confirmed_until(subject, expected, now)
    if not replays.remember(assertion.get("ID"), until):
        raise SamlError("assertion_replayed")
    return VerifiedAssertion(
        assertion_id=assertion.get("ID"),
        issuer=expected.idp.entity_id,
        name_id=name_id_text,
        name_id_format=name_format,
        attributes=_attributes(assertion),
        expires_at=until,
    )


# -- the person ------------------------------------------------------------------------


def _first(attributes: Mapping[str, tuple[str, ...]], names: tuple[str, ...]) -> str:
    for name in names:
        values = attributes.get(name)
        if values:
            return values[0]
    return ""


def identity_from_assertion(assertion: VerifiedAssertion, provider: SamlProvider) -> Identity:
    """The person a verified assertion names.

    The email comes from ``email_attribute`` (or the common attribute names when
    none is set), else from a NameID of the email format. It counts as verified:
    the assertion is signed by the organization's own directory, configured by the
    operator, which is the authority on its people's addresses; an IdP whose email
    attribute users may edit freely should admit by ``allowed_groups`` instead.
    """
    attrs = assertion.attributes
    email_names = (
        (provider.email_attribute,) if provider.email_attribute else DEFAULT_EMAIL_ATTRIBUTES
    )
    email = clean_label(_first(attrs, email_names)).lower()
    if not email and assertion.name_id_format == NAMEID_EMAIL:
        email = clean_label(assertion.name_id).lower()
    if not _EMAIL_RE.fullmatch(email):
        email = ""
    name_names = (provider.name_attribute,) if provider.name_attribute else DEFAULT_NAME_ATTRIBUTES
    group_names = (
        (provider.groups_attribute,) if provider.groups_attribute else DEFAULT_GROUPS_ATTRIBUTES
    )
    groups: list[str] = []
    for name in group_names:
        groups.extend(attrs.get(name, ()))
    return Identity(
        subject=assertion.name_id,
        email=email,
        email_verified=bool(email),
        name=clean_label(_first(attrs, name_names)) or email,
        groups=clean_groups(groups),
    )
