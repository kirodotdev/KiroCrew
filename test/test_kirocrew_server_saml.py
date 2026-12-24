"""Kiro Crew Server SAML 2.0: response verification, metadata and identity.

Each response is a real document signed by ``kirocrew_server_saml_helpers.SamlIdp``
with a throwaway key; each refusal test changes one thing in an otherwise valid
response, so the refusal is reached by that change alone.
"""

from __future__ import annotations

import base64
import copy
import zlib
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from kirocrew_server_helpers import NOW, Clock
from kirocrew_server_saml_helpers import (
    ACS_URL,
    EMAIL_FORMAT,
    IDP_ENTITY,
    NS_DS,
    NS_SAML,
    NS_SAMLP,
    SP_ENTITY,
    SSO_URL,
    SamlIdp,
    SigningKey,
    encode,
    q,
)
from lxml import etree

from kiro_crew.kirocrew_server.config import SamlProvider
from kiro_crew.kirocrew_server.oidc import admit
from kiro_crew.kirocrew_server.saml import (
    Expected,
    ReplayCache,
    authn_request_url,
    identity_from_assertion,
    parse_instant,
    verify_response,
)
from kiro_crew.kirocrew_server.saml_metadata import (
    IdpMetadata,
    SamlError,
    parse_idp_metadata,
    parse_xml,
    sp_metadata,
)

REQUEST_ID = "_req0001"


def expected_for(saml_idp: SamlIdp, **over: Any) -> Expected:
    fields: dict[str, Any] = {
        "idp": IdpMetadata(IDP_ENTITY, SSO_URL, (saml_idp.signing.cert_pem,)),
        "sp_entity_id": SP_ENTITY,
        "acs_url": ACS_URL,
        "request_id": REQUEST_ID,
        "want_assertions_signed": True,
        "skew": 120.0,
    }
    fields.update(over)
    return Expected(**fields)


def check(idp: SamlIdp, response: Any, clock: Clock, **over: Any) -> Any:
    replays = over.pop("replays", None)
    if replays is None:
        replays = ReplayCache(clock)
    return verify_response(
        encode(response), expected_for(idp, **over), now=clock(), replays=replays
    )


def refused(idp: SamlIdp, response: Any, clock: Clock, code: str, **over: Any) -> None:
    with pytest.raises(SamlError) as info:
        check(idp, response, clock, **over)
    assert info.value.code == code, info.value


# -- what passes -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "sign_response, sign_assertion",
    [(False, True), (True, True), (True, False)],
    ids=["assertion-signed", "both-signed", "response-signed"],
)
def test_a_signed_response_yields_the_assertion(sign_response: bool, sign_assertion: bool) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID, sign_response=sign_response, signed=sign_assertion)
    result = check(idp, response, clock, want_assertions_signed=sign_assertion)
    assert result.name_id == "person-1"
    assert result.issuer == IDP_ENTITY
    assert result.attributes["email"] == ("ada@corp.example",)
    assert result.attributes["groups"] == ("eng",)


def test_a_rolled_certificate_is_found_among_several() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    old = SigningKey("old.idp.test")
    idp_meta = IdpMetadata(IDP_ENTITY, SSO_URL, (old.cert_pem, idp.signing.cert_pem))
    replays = ReplayCache(clock)
    result = verify_response(
        encode(idp.response(REQUEST_ID)),
        expected_for(idp, idp=idp_meta),
        now=clock(),
        replays=replays,
    )
    assert result.name_id == "person-1"


def test_skew_admits_a_response_that_just_expired() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID, lifetime=60)
    clock.now = NOW + 60 + 100
    assert check(idp, response, clock).name_id == "person-1"


# -- signatures ------------------------------------------------------------------------


def test_a_response_signed_by_another_key_is_refused() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    evil = SigningKey("evil.test")
    response = idp.response(REQUEST_ID, assertion=idp.assertion(REQUEST_ID, key=evil))
    refused(idp, response, clock, "signature_invalid")
    signed_by_evil = idp.response(REQUEST_ID, sign_response=True, key=evil)
    refused(idp, signed_by_evil, clock, "signature_invalid")


def test_an_unsigned_response_is_refused() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    refused(idp, idp.response(REQUEST_ID, signed=False), clock, "unsigned")


def test_an_unsigned_assertion_in_a_signed_response_is_refused_by_default() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID, sign_response=True, signed=False)
    refused(idp, response, clock, "assertion_unsigned")


def test_an_edited_assertion_fails_its_digest() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID)
    response.find(f".//{q(NS_SAML, 'NameID')}").text = "someone-else"
    refused(idp, response, clock, "signature_invalid")


def test_an_expired_idp_certificate_is_refused() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    clock.now = NOW + 400 * 86400
    refused(idp, idp.response(REQUEST_ID, lifetime=300), clock, "idp_certificate_expired")


def _wrapped(idp: SamlIdp, *, same_id: bool) -> Any:
    """A response whose top-level assertion is forged and carries the real one's signature."""
    response = idp.response(REQUEST_ID)
    genuine = response.find(q(NS_SAML, "Assertion"))
    response.remove(genuine)
    evil = copy.deepcopy(genuine)
    evil.find(f"{q(NS_SAML, 'Subject')}/{q(NS_SAML, 'NameID')}").text = "admin"
    if not same_id:
        evil.set("ID", "_evil")
    # The genuine assertion rides inside the forged one, where a naive verifier
    # resolves the signature's reference and a naive reader reads the outer one.
    evil.append(genuine)
    response.append(evil)
    return response


@pytest.mark.parametrize("same_id", [False, True], ids=["new-id", "duplicate-id"])
def test_signature_wrapping_is_refused(same_id: bool) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    refused(idp, _wrapped(idp, same_id=same_id), clock, "signature_invalid")


def test_a_second_assertion_beside_the_signed_one_is_refused() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID)
    response.append(idp.assertion(REQUEST_ID, name_id="admin", signed=False))
    refused(idp, response, clock, "assertion_count")


def test_an_assertion_added_to_a_signed_response_breaks_its_signature() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID, sign_response=True)
    response.append(idp.assertion(REQUEST_ID, name_id="admin"))
    refused(idp, response, clock, "signature_invalid")


def test_an_encrypted_assertion_is_refused_with_its_own_reason() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID)
    response.remove(response.find(q(NS_SAML, "Assertion")))
    etree.SubElement(response, q(NS_SAML, "EncryptedAssertion"))
    refused(idp, response, clock, "encrypted_assertion_unsupported")


def test_a_dtd_is_refused_before_parsing() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    body = etree.tostring(idp.response(REQUEST_ID))
    evil = b'<!DOCTYPE r [<!ENTITY x "y">]>' + body
    refused(idp, evil, clock, "response_malformed")
    with pytest.raises(SamlError):
        parse_xml(b"<!DOCTYPE x SYSTEM 'file:///etc/passwd'><x/>")


def test_garbage_is_malformed() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    with pytest.raises(SamlError) as info:
        verify_response("%%%", expected_for(idp), now=clock(), replays=ReplayCache(clock))
    assert info.value.code == "response_malformed"


# -- what the assertion must say -------------------------------------------------------


@pytest.mark.parametrize(
    "over, code",
    [
        ({"audience": "https://other.example/sp"}, "audience_mismatch"),
        ({"issuer": "https://other-idp.example"}, "issuer_mismatch"),
        ({"recipient": "https://other.example/acs"}, "recipient_mismatch"),
        ({"name_id": ""}, "subject_missing"),
        (
            {"name_id_format": "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"},
            "nameid_transient",
        ),
    ],
)
def test_assertion_fields_that_fail_a_check(over: dict[str, Any], code: str) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    refused(idp, idp.response(REQUEST_ID, **over), clock, code)


def test_an_expired_assertion_is_refused() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID, lifetime=60)
    clock.now = NOW + 60 + 121
    refused(idp, response, clock, "assertion_expired")


def test_an_assertion_from_the_future_is_refused() -> None:
    clock = Clock(NOW + 3600)
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID)
    clock.now = NOW
    refused(idp, response, clock, "assertion_not_yet_valid")


def test_a_response_to_another_request_is_refused() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    refused(idp, idp.response("_someone_elses"), clock, "in_response_to_mismatch")
    refused(
        idp,
        idp.response("_someone_elses", sign_response=True),
        clock,
        "in_response_to_mismatch",
    )


def test_a_signed_response_for_another_destination_is_refused() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID, sign_response=True, destination="https://x.test/acs")
    refused(idp, response, clock, "destination_mismatch")


def test_an_idp_failure_status_is_refused() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID, status="urn:oasis:names:tc:SAML:2.0:status:Requester")
    refused(idp, response, clock, "idp_status")


def test_a_replayed_assertion_is_refused() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    response = idp.response(REQUEST_ID)
    replays = ReplayCache(clock)
    check(idp, response, clock, replays=replays)
    refused(idp, response, clock, "assertion_replayed", replays=replays)


def test_the_replay_cache_forgets_expired_ids_and_stays_bounded() -> None:
    clock = Clock()
    cache = ReplayCache(clock, limit=2)
    assert cache.remember("a", NOW + 10)
    assert not cache.remember("a", NOW + 10)
    clock.now = NOW + 11
    assert cache.remember("a", NOW + 100)
    assert cache.remember("b", NOW + 50)
    assert cache.remember("c", NOW + 200)
    assert len(cache) == 2
    assert cache.remember("b", NOW + 50)  # the soonest to expire went first


def test_instants_parse_with_fractions_and_offsets() -> None:
    assert parse_instant("2027-01-15T08:00:00Z") == parse_instant("2027-01-15T09:00:00+01:00")
    assert parse_instant("2027-01-15T08:00:00.250Z") == parse_instant("2027-01-15T08:00:00Z") + 0.25
    assert parse_instant(None) is None
    with pytest.raises(SamlError):
        parse_instant("2027-13-45T99:00:00Z")


# -- the request and metadata ----------------------------------------------------------


def test_the_authn_request_keeps_the_sso_query_and_names_this_server() -> None:
    url = authn_request_url(
        SSO_URL,
        sp_entity_id=SP_ENTITY,
        acs_url=ACS_URL,
        request_id=REQUEST_ID,
        relay_state="relay-1",
        now=NOW,
    )
    params = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert params["app"] == "crews" and params["RelayState"] == "relay-1"
    request = etree.fromstring(zlib.decompress(base64.b64decode(params["SAMLRequest"]), -15))
    assert request.tag == q(NS_SAMLP, "AuthnRequest")
    assert request.get("ID") == REQUEST_ID
    assert request.get("AssertionConsumerServiceURL") == ACS_URL
    assert request.get("Destination") == SSO_URL
    assert request.findtext(q(NS_SAML, "Issuer")) == SP_ENTITY


def test_idp_metadata_reads_entity_sso_and_signing_certificates() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    other = SigningKey("next.idp.test")
    meta = parse_idp_metadata(idp.metadata(extra_cert=other.cert_b64))
    assert meta.entity_id == IDP_ENTITY
    assert meta.sso_url == SSO_URL
    assert meta.certificates == (idp.signing.cert_pem, other.cert_pem)
    with pytest.raises(SamlError):
        parse_idp_metadata(idp.metadata(), entity_id="https://not-this-one")


def test_an_aggregate_needs_an_entity_id_to_pick_one() -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    one = idp.metadata().split(b"?>", 1)[1]
    aggregate = (
        b'<md:EntitiesDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata">'
        + one
        + one.replace(IDP_ENTITY.encode(), b"https://second.idp.test")
        + b"</md:EntitiesDescriptor>"
    )
    with pytest.raises(SamlError):
        parse_idp_metadata(aggregate)
    assert parse_idp_metadata(aggregate, entity_id=IDP_ENTITY).entity_id == IDP_ENTITY


@pytest.mark.parametrize(
    "mutate",
    [
        lambda xml: xml.replace(b"HTTP-Redirect", b"SOAP"),
        lambda xml: xml.replace(b"https://idp.saml.test/sso", b"http://idp.saml.test/sso"),
        lambda xml: xml.replace(b'use="signing"', b'use="encryption"'),
        lambda xml: b"<x/>",
    ],
    ids=["no-redirect-binding", "http-sso", "no-signing-key", "not-metadata"],
)
def test_unusable_metadata_is_refused(mutate: Any) -> None:
    clock = Clock()
    with pytest.raises(SamlError) as info:
        parse_idp_metadata(mutate(SamlIdp(clock).metadata()))
    assert info.value.code == "metadata_invalid"


def test_sp_metadata_names_the_acs_and_the_signing_wish() -> None:
    root = etree.fromstring(sp_metadata(SP_ENTITY, ACS_URL, want_assertions_signed=True))
    sp = root.find("{urn:oasis:names:tc:SAML:2.0:metadata}SPSSODescriptor")
    acs = sp.find("{urn:oasis:names:tc:SAML:2.0:metadata}AssertionConsumerService")
    assert root.get("entityID") == SP_ENTITY
    assert sp.get("WantAssertionsSigned") == "true"
    assert acs.get("Location") == ACS_URL
    assert acs.get("Binding").endswith("HTTP-POST")
    assert root.find(f".//{q(NS_DS, 'Signature')}") is None


# -- the person ------------------------------------------------------------------------


def _provider(**over: Any) -> SamlProvider:
    fields: dict[str, Any] = {"id": "okta", "name": "Okta"}
    fields.update(over)
    return SamlProvider(**fields)


def _assertion(clock: Clock, **over: Any) -> Any:
    idp = SamlIdp(clock)
    return check(idp, idp.response(REQUEST_ID, **over), clock)


def test_identity_reads_the_common_attributes() -> None:
    clock = Clock()
    identity = identity_from_assertion(_assertion(clock), _provider())
    assert identity.subject == "person-1"
    assert identity.email == "ada@corp.example" and identity.email_verified
    assert identity.name == "Ada Lovelace"
    assert identity.groups == ("eng",)


def test_identity_reads_only_the_configured_attributes() -> None:
    clock = Clock()
    assertion = _assertion(
        clock,
        attributes={
            "email": ["wrong@corp.example"],
            "mail": ["ada@corp.example"],
            "roles": ["ops", "ops", "eng"],
            "full": ["Ada L."],
        },
    )
    provider = _provider(email_attribute="mail", groups_attribute="roles", name_attribute="full")
    identity = identity_from_assertion(assertion, provider)
    assert identity.email == "ada@corp.example"
    assert identity.groups == ("ops", "eng")
    assert identity.name == "Ada L."


def test_an_email_format_name_id_supplies_the_email() -> None:
    clock = Clock()
    assertion = _assertion(
        clock, name_id="Grace@Corp.Example", name_id_format=EMAIL_FORMAT, attributes={}
    )
    identity = identity_from_assertion(assertion, _provider())
    assert identity.email == "grace@corp.example"


def test_admission_is_shared_with_oidc() -> None:
    clock = Clock()
    no_email = identity_from_assertion(_assertion(clock, attributes={}), _provider())
    assert no_email.email == "" and not no_email.email_verified
    gated = _provider(allowed_domains=("corp.example",))
    assert admit(gated, no_email, ()).reason == "email_unverified"
    stranger = identity_from_assertion(
        _assertion(clock, attributes={"email": ["eve@evil.example"]}), _provider()
    )
    assert admit(gated, stranger, ()).reason == "domain_not_allowed"
    ada = identity_from_assertion(_assertion(clock), _provider())
    assert admit(gated, ada, ()).admitted
    assert admit(_provider(admin_groups=("eng",)), ada, ()).admin
    assert admit(_provider(allowed_groups=("ops",)), ada, ()).reason == "group_not_allowed"
